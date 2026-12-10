"""单张照片处理管线：EXIF → 解码 → 偏移校正 → 裁切 → 降噪 → 评分。

这一层只做「编排」，具体算法在 domain/，IO 在 infra/。保留 RawSharpnessPicker
这个门面是为了让既有调用点（服务层、批次管理器）零改动。
"""

from __future__ import annotations

import os
import time

from PIL import Image as PILImage

from ..core.constants import DECODE_BUDGET_MB, DEFAULT_CONCURRENCY, DEFAULT_CROP_SIZE
from ..core.logging import get_logger
from ..domain import align as align_mod
from ..domain import denoise as denoise_mod
from ..domain import focus as focus_mod
from ..domain import regions as regions_mod
from ..domain import scoring as scoring_mod
from ..infra import exiftool, fs, memory
from ..infra.imageio import load_image_rgb
from .concurrency import DynamicSemaphore

log = get_logger(__name__)


def image_size(path) -> tuple[int, int] | None:
    """只读文件头拿尺寸，不触发整幅解码。"""
    try:
        with PILImage.open(path) as pil:
            return pil.size
    except (OSError, ValueError):
        return None


class RawSharpnessPicker:
    """一组照片的处理器：持有批次结果，提供单张 / 批量处理入口。"""

    # 解码准入：并发数与内存预算（服务层会动态调整）
    _raw_sema = DynamicSemaphore(DEFAULT_CONCURRENCY)
    _max_desired = DEFAULT_CONCURRENCY
    _dynamic_mode = True
    _current_permits = DEFAULT_CONCURRENCY
    _DECODE_BUDGET_MB = DECODE_BUDGET_MB

    def __init__(self):
        self.results: list[dict] = []

    # ── EXIF ──────────────────────────────────────────────
    def _find_exiftool(self):
        return exiftool.find_exiftool_path()

    def _run_exiftool(self, image_path):
        return exiftool.read_metadata(image_path)

    def _run_exiftool_batch(self, paths):
        return exiftool.read_metadata_batch(paths)

    def _exiftool_focus(self, image_path, et_data=None):
        data = et_data if et_data is not None else self._run_exiftool(image_path)
        return focus_mod.focus_point_from_exif(data, size_probe=lambda: image_size(image_path))

    def _exiftool_meta(self, image_path, et_data=None):
        data = et_data if et_data is not None else self._run_exiftool(image_path)
        return focus_mod.extract_meta(data)

    # ── 并发与解码 ────────────────────────────────────────
    @staticmethod
    def _avail_memory_mb() -> int:
        return memory.available_memory_mb()

    @classmethod
    def _update_max_desired(cls, n: int) -> None:
        cls._max_desired = max(1, n)

    def _load_rgb(self, image_path, as_bgr: bool = False):
        self._raw_sema.acquire()
        try:
            rgb = load_image_rgb(image_path)
            return rgb[:, :, ::-1].copy() if as_bgr else rgb
        finally:
            self._raw_sema.release()

    # ── 评分与裁切 ────────────────────────────────────────
    def _full_image_sharpness(self, rgb):
        return scoring_mod.full_image_score(rgb)

    def extract_focus_region(self, image_path=None, focus_point=None, size=DEFAULT_CROP_SIZE, rgb=None):
        try:
            if rgb is None:
                rgb = self._load_rgb(image_path)
            region = regions_mod.crop_focus_region(rgb, focus_point, size)
            del rgb
            return region
        except (ValueError, MemoryError, OSError):
            log.exception("提取区域失败: %s", image_path)
            return None

    def calculate_sharpness(self, image_region) -> float:
        return scoring_mod.tenengrad_score(image_region)

    def _denoise(self, region, mode, strength):
        return denoise_mod.denoise_region(region, mode, strength)

    def align_center(self, ref_region, target_path, target_center, crop_size, rgb=None):
        """以参考区域做全图模板匹配，返回 (校正后焦点, rgb 或 None)。

        rgb 由调用方传入时复用（避免重复解码）；未传入时此处负责解码并释放。
        """
        own_rgb = rgb is None
        if own_rgb:
            try:
                rgb = self._load_rgb(target_path)
            except (OSError, MemoryError):
                log.exception("对齐时解码失败: %s", target_path)
                return target_center, None
        if rgb is None:
            return target_center, None
        new_center, ok = align_mod.match_offset(ref_region, rgb, target_center)
        if own_rgb:
            del rgb
            return new_center, None
        return new_center, rgb

    def _process_one(self, file_path, manual_center, crop_size, detect_mode=0, use_exif=True,
                     denoise_mode=0, denoise_strength=5,
                     iso_auto=False, iso_threshold=800,
                     align_ref=None, et_cache=None, preloaded_rgb=None, token=None):
        """detect_mode: 0=手动框选(弹框选对话框), 1=整图清晰度(全图方差兜底)
        et_cache: {path: dict} 预读 EXIF 缓存；preloaded_rgb: 外部已解码 RGB
        token: CancellationToken，各阶段边界检查，取消时返回 None"""
        def _cancelled():
            return token is not None and token.is_set()

        if _cancelled():
            return None
        _t0 = time.time()
        try:
            et = None
            if use_exif:
                if et_cache is not None:
                    et = et_cache.get(file_path)
                else:
                    et = self._run_exiftool(file_path)
            if _cancelled():
                return None
            _t_exif = time.time()
            focus_point = manual_center if manual_center else (self._exiftool_focus(file_path, et_data=et) if use_exif else None)
            exif_ok = (focus_point is not None)

            _own_rgb = preloaded_rgb is None
            rgb = preloaded_rgb if preloaded_rgb is not None else self._load_rgb(file_path)
            if _cancelled():
                del rgb
                return None
            _t_decode = time.time()

            if align_ref is not None and focus_point is not None and rgb is not None:
                focus_point, rgb = self.align_center(align_ref, file_path, focus_point, crop_size, rgb=rgb)
            if _cancelled():
                if _own_rgb and rgb is not None:
                    del rgb
                return None
            _t_align = time.time()

            eff_mode = denoise_mode if (iso_auto and et) else 0
            eff_strength = denoise_strength
            if eff_mode > 0:
                try:
                    iso_val = et.get('ISO', '')
                    if iso_val:
                        iso = int(float(str(iso_val)))
                        if iso <= iso_threshold:
                            eff_mode = 0
                except Exception:
                    eff_mode = 0

            if exif_ok:
                region = self.extract_focus_region(file_path, focus_point, size=crop_size, rgb=rgb)
                if _cancelled():
                    if _own_rgb and rgb is not None:
                        del rgb
                    return None
                if eff_mode > 0:
                    region = self._denoise(region, eff_mode, eff_strength)
                sharpness = self.calculate_sharpness(region)
            elif detect_mode == 1:
                if _cancelled():
                    if _own_rgb and rgb is not None:
                        del rgb
                    return None
                sharpness, focus_point = self._full_image_sharpness(rgb)
                h, w = rgb.shape[:2]
                side = min(h, w)
                top = (h - side) // 2; left = (w - side) // 2
                # 必须拷贝：切片视图会让整幅解码原图随结果常驻内存
                region = rgb[top:top + side, left:left + side].copy()
                exif_info = self._exiftool_meta(file_path, et_data=et)
                del rgb
                return {'path': file_path, 'name': os.path.basename(file_path),
                        'focus_point': focus_point, 'exif_info': exif_info,
                        'sharpness': sharpness, 'region': region,
                        'crop_size': crop_size, 'exif_success': exif_ok,
                        'full_image_scan': True}
            else:
                focus_point = (0, 0); region = None; sharpness = 0

            exif_info = self._exiftool_meta(file_path, et_data=et)
            _t_meta = time.time()
            if _own_rgb and rgb is not None:
                del rgb
            _total = time.time() - _t0
            if _total > 1.0:
                _tag = "对齐" if align_ref is not None else ""
                log.debug("[计时%s] %s: EXIF=%.2fs 解码=%.2fs 对齐=%.2fs 裁切评分=%.2fs 总计=%.2fs",
                          _tag, os.path.basename(file_path), _t_exif - _t0, _t_decode - _t_exif,
                          _t_align - _t_decode, _t_meta - _t_align, _total)
            return {'path': file_path, 'name': os.path.basename(file_path),
                    'focus_point': focus_point, 'exif_info': exif_info,
                    'sharpness': sharpness, 'region': region,
                    'crop_size': crop_size, 'exif_success': exif_ok}
        except Exception:
            log.exception("处理失败: %s", file_path)
            return {'path': file_path, 'name': os.path.basename(file_path),
                    'focus_point': (0, 0), 'exif_info': {},
                    'sharpness': -1, 'region': None,
                    'crop_size': crop_size, 'error': True}
    def process_files(self, file_paths, progress_callback=None, manual_center=None,
                      cancel_flag=None, crop_size=600, max_workers=4, detect_mode=0, use_exif=True,
                      denoise_mode=0, denoise_strength=5,
                      iso_auto=False, iso_threshold=800,
                      align_ref=None, align_ref_path=None,
                      et_cache=None):
        """同步兼容入口：委托给全局 ProcessingService 统一调度。"""
        from .service import ProcessingService
        svc = ProcessingService.instance()
        params = dict(crop_size=crop_size, manual_center=manual_center,
                      detect_mode=detect_mode, use_exif=use_exif,
                      denoise_mode=denoise_mode, denoise_strength=denoise_strength,
                      iso_auto=iso_auto, iso_threshold=iso_threshold)
        if align_ref is not None:
            params['align_ref'] = align_ref
            params['align_ref_path'] = align_ref_path
        if et_cache:
            params['et_cache'] = et_cache
        return svc.process_files_sync(self, file_paths, max_workers=max_workers,
                                      cancel_flag=cancel_flag,
                                      progress_callback=progress_callback, **params)

    def keep_sharpest_only(self, output_mode=0, custom_path=None, keep_n=1):
        """保留前 keep_n 张，其余按 output_mode 移走（见 infra.fs）。"""
        count, moved = fs.move_kept_out(self.results, output_mode, custom_path, keep_n)
        return count, moved
