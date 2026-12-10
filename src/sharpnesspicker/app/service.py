# -*- coding: utf-8 -*-
"""统一后台处理服务。

全局唯一的线程池：单批处理、文件夹扫描、追加照片、重新框选等所有入口
都以「文件级作业」的形式提交到这里，彻底消除嵌套线程池与类级全局状态
互相覆盖的问题。

设计要点：
- CancellationToken 贯穿解码/对齐/降噪等阶段边界，取消响应为毫秒级；
- primer（前置作业）机制统一了原先散落三处的「参考区域预计算」逻辑，
  并在完成后自动提交组内其余文件（替代旧版 Phase1/Phase2 两段式池）；
- 内存自适应改为事件驱动：提交/取任务时按需刷新许可数，删除常驻轮询线程。
"""
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from ..core.constants import MAX_CONCURRENCY
from ..core.logging import get_logger
from ..infra.imageio import load_image_rgb
from .params import ProcessingParams
from .pipeline import RawSharpnessPicker

log = get_logger(__name__)


class CancellationToken:
    """协作式取消令牌。兼容 threading.Event 的 set()/is_set() 用法。"""

    def __init__(self):
        self._ev = threading.Event()

    def cancel(self): self._ev.set()
    def cancelled(self): return self._ev.is_set()
    def set(self): self._ev.set()
    def is_set(self): return self._ev.is_set()
    def clear(self): self._ev.clear()


def build_align_primer(picker, files, manual_center, crop_size, use_exif):
    """构造「参考区域预计算」前置作业，返回 () -> (align_ref, ref_path, et_cache)。

    单一实现，替代主窗口里三段重复逻辑：
    - 手动框选：用第一张图按焦点裁出参考区域；
    - 自动对焦：批量读 EXIF，取前 3 张中焦点区最清晰的一张作参考。
    同时顺带完成整组的 ExifTool 批量读取（一次子进程读全组）。
    """
    def _prime():
        et_cache = {}
        try:
            et_cache = picker._run_exiftool_batch(files)
        except Exception:
            et_cache = {}
        align_ref = None; align_ref_path = None
        try:
            if manual_center:
                rgb = load_image_rgb(files[0])
                if rgb is not None:
                    h, w = rgb.shape[:2]
                    cx = max(0, min(int(manual_center[0]), w - 1))
                    cy = max(0, min(int(manual_center[1]), h - 1))
                    half = crop_size // 2
                    align_ref = rgb[max(0, cy - half):min(h, cy + half),
                                    max(0, cx - half):min(w, cx + half)].copy()
                    align_ref_path = files[0]
                    del rgb
            else:
                best_score = 50
                for p in files[:3]:
                    try:
                        fp = picker._exiftool_focus(p, et_data=et_cache.get(p))
                        if not fp or len(fp) != 2:
                            continue
                        rgb = load_image_rgb(p)
                        if rgb is None:
                            continue
                        h, w = rgb.shape[:2]
                        cx = max(0, min(int(fp[0]), w - 1))
                        cy = max(0, min(int(fp[1]), h - 1))
                        half = crop_size // 2
                        ref = rgb[max(0, cy - half):min(h, cy + half),
                                  max(0, cx - half):min(w, cx + half)].copy()
                        del rgb
                        sc = picker.calculate_sharpness(ref)
                        if sc > best_score:
                            best_score = sc; align_ref = ref; align_ref_path = p
                    except Exception:
                        continue
        except Exception as e:
            log.exception("参考预计算异常: %s", e)
        return align_ref, align_ref_path, et_cache
    return _prime


class BatchHandle:
    """一次提交（一个批次或一个扫描组）的句柄：进度计数、结果收集与终排。"""

    def __init__(self, service, files, params, token,
                 primer=None, on_file_done=None, on_finished=None, on_error=None):
        self.service = service
        self.files = list(files)
        self.params = ProcessingParams.from_mapping(params)
        self.token = token
        self.picker = RawSharpnessPicker()
        self.results = []
        self.total = len(files)
        self.done_count = 0
        self.failed_count = 0
        self._lock = threading.Lock()
        self._remaining = set(self.files)
        self._primer = primer
        self._primer_done = primer is None
        self._submitted_all = False
        self._finishing = False
        self._cb_file = on_file_done
        self._cb_fin = on_finished
        self._cb_err = on_error

    # ── 内部流程 ──
    def _apply_overrides(self, path) -> ProcessingParams:
        # 参考图自身不参与偏移校正（保持旧语义：path != align_ref_path 才对齐）
        if self.params.align_ref_path == path:
            return self.params.without_alignment()
        return self.params

    def _submit_rest(self):
        with self._lock:
            if self._submitted_all:
                return
            self._submitted_all = True
        cancelled = False
        for f in self.files:
            if self.token.cancelled():
                cancelled = True
                break
            self.service._submit_file(self, f)
        if cancelled:
            self.abort()

    def _run_primer_then_submit(self):
        try:
            ref, ref_path, et_cache = self._primer()
            with self._lock:
                changes = {}
                if ref is not None:
                    changes['align_ref'] = ref
                    changes['align_ref_path'] = ref_path
                if et_cache:
                    changes['et_cache'] = et_cache
                if changes:
                    self.params = self.params.overridden(**changes)
        except Exception as e:
            log.exception("前置作业失败: %s", e)
        self._submit_rest()

    def _on_job_done(self, path, result):
        with self._lock:
            self._remaining.discard(path)
            if result is not None:
                self.results.append(result)
                if result.get('sharpness', 0) < 0:
                    self.failed_count += 1
            else:
                self.failed_count += 1  # 被取消跳过
            self.done_count += 1
            done = self.done_count
            finished = not self._remaining
        if self._cb_file:
            try:
                self._cb_file(self, result, done, self.total)
            except Exception:
                pass
        if finished:
            self._finalize()

    def _finalize(self):
        with self._lock:
            if self._finishing:
                return
            self._finishing = True
        ok = [r for r in self.results if r.get('sharpness', 0) >= 0]
        fail = [r for r in self.results if r.get('sharpness', 0) < 0]
        ok.sort(key=lambda x: x['sharpness'], reverse=True)
        self.results = ok + fail
        if self._cb_fin:
            try:
                self._cb_fin(self, self.results)
            except Exception:
                pass

    # ── 对外 ──
    def abort(self):
        """立即结束：未完成的文件视为放弃（用于取消）。"""
        with self._lock:
            self._remaining.clear()
        self._finalize()


class ProcessingService:
    """全局唯一实例：所有照片处理作业的唯一入口。"""

    _inst = None
    _ilock = threading.Lock()

    @classmethod
    def instance(cls):
        with cls._ilock:
            if cls._inst is None:
                cls._inst = cls()
            return cls._inst

    def __init__(self):
        self._desired = 8
        self._pool = None
        self._pool_lock = threading.Lock()
        self._last_refresh = 0.0
        self._new_executor()

    # ── 池管理 ──
    def _new_executor(self):
        n = min(MAX_CONCURRENCY, max(2, self._desired))
        self._pool = ThreadPoolExecutor(max_workers=n, thread_name_prefix="sp")

    def configure(self, desired=None, dynamic=None):
        """更新用户并发数 / 内存自适应开关（池按需换新，旧池自然排空）。"""
        if desired is not None:
            desired = max(1, int(desired))
            if desired != self._desired:
                self._desired = desired
                with self._pool_lock:
                    old = self._pool
                    self._new_executor()
                    if old:
                        old.shutdown(wait=False)
        if dynamic is not None:
            RawSharpnessPicker._dynamic_mode = bool(dynamic)
        RawSharpnessPicker._max_desired = self._desired
        self.refresh_limits(force=True)

    def refresh_limits(self, force=False):
        """按当前可用内存刷新解码许可（事件驱动，替代常驻监控线程）。"""
        now = time.monotonic()
        if not force and now - self._last_refresh < 1.0:
            return
        self._last_refresh = now
        try:
            cls = RawSharpnessPicker
            n = cls._max_desired
            if cls._dynamic_mode:
                # 比例准入：每份解码许可按预算扣减可用内存（预算覆盖 RAW 解码
                # 峰值 + 对齐/降噪中间缓冲），比旧版固定阈值台阶更平滑
                budget = max(150, int(getattr(cls, '_DECODE_BUDGET_MB', 350)))
                n = max(1, min(cls._max_desired, cls._avail_memory_mb() // budget))
            cls._raw_sema.set_permits(n)
            cls._current_permits = n
        except Exception:
            pass

    # ── 提交 ──
    def submit(self, files, params, token=None, primer=None,
               on_file_done=None, on_finished=None, on_error=None):
        """提交一组文件级作业。

        primer: 可选前置作业（如参考区域预计算），完成前组内文件不入队。
        on_file_done(handle, result|None, done, total)：工作线程回调。
        on_finished(handle, sorted_results)：全部结束后回调（含取消）。
        """
        token = token or CancellationToken()
        self.refresh_limits()
        h = BatchHandle(self, files, params, token,
                        primer, on_file_done, on_finished, on_error)
        if not h.files:
            h.abort()
            return h
        if h._primer_done:
            h._submit_rest()
        else:
            self._submit_call(h._run_primer_then_submit)
        return h

    # ── 同步兼容入口（供撤销/追加等旧调用方使用）──
    def process_files_sync(self, picker, file_paths, params: ProcessingParams,
                           max_workers=4, cancel_flag=None, progress_callback=None):
        prev_desired = self._desired
        self.configure(desired=max_workers)
        try:
            token = CancellationToken()
            done_ev = threading.Event()
            box: dict[str, object] = {'results': [], 'handle': None}

            def _fin(h, results):
                box['results'] = results
                done_ev.set()

            def _file(h, res, done, total):
                if progress_callback and res is not None:
                    progress_callback(done, total, res.get('name', ''))

            h = self.submit(file_paths, params, token=token,
                            on_file_done=_file, on_finished=_fin)
            box['handle'] = h
            while not done_ev.wait(0.15):
                if cancel_flag and cancel_flag():
                    token.cancel()
                    h.abort()
                    done_ev.wait(1.0)
                    break
            results = box['results']
            assert isinstance(results, list)
            picker.results = results
            return results
        finally:
            self.configure(desired=prev_desired)

    # ── 内部 ──
    def _submit_file(self, h, path):
        self.refresh_limits()
        self._submit_call(self._run_job, h, path, h._apply_overrides(path))

    def _submit_call(self, fn, *args):
        try:
            self._pool.submit(fn, *args)
        except RuntimeError:
            pass  # 解释器退出中，静默丢弃

    def _run_job(self, h, path, params: ProcessingParams):
        if h.token.cancelled():
            h._on_job_done(path, None)
            return
        try:
            res = h.picker._process_one(
                path,
                manual_center=params.manual_center,
                crop_size=params.crop_size,
                detect_mode=params.detect_mode,
                use_exif=params.use_exif,
                denoise_mode=params.denoise_mode,
                denoise_strength=params.denoise_strength,
                iso_auto=params.iso_auto,
                iso_threshold=params.iso_threshold,
                align_ref=params.align_ref,
                et_cache=params.et_cache,
                token=h.token)
            h._on_job_done(path, res)
        except Exception:
            log.exception("单张作业异常: %s", path)
            h._on_job_done(path, {
                'path': path, 'name': os.path.basename(path),
                'focus_point': (0, 0), 'exif_info': {},
                'sharpness': -1, 'region': None,
                'crop_size': params.crop_size, 'error': True})
