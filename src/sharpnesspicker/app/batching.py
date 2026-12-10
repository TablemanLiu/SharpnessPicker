"""批次状态与调度：一个批次 = 一组照片 + 一次提交 + 一份结果列表。

BatchInfo 会挂到 Qt 信号上（工作线程回调 → GUI 线程），因此本模块依赖 Qt，
但只依赖 QtCore，不碰任何界面控件。
"""

from __future__ import annotations

import os
import time

from PyQt5.QtCore import QObject, pyqtSignal
from PyQt5.QtWidgets import QApplication

from ..core.logging import get_logger
from ..infra.imageio import base64_to_region
from ..infra.qt_image import region_to_pixmap
from .pipeline import RawSharpnessPicker
from .service import CancellationToken, ProcessingService, build_align_primer

log = get_logger(__name__)


class _BatchSignals(QObject):
    """批次信号桥：把工作线程回调转成排队到 GUI 线程的 Qt 信号"""
    progress = pyqtSignal(int, int, str)
    fileDone = pyqtSignal(object)   # 单张结果 dict（增量 UI）
    finished = pyqtSignal(list)
    failed = pyqtSignal(str)


class BatchInfo:
    """单个批次的状态"""
    def __init__(self, batch_id, name, files, crop_size=600):
        self.id = batch_id
        self.name = name
        self.files = files
        self.crop_size = crop_size
        self.manual_center = None
        self.status = "pending"  # pending / processing / done / error
        self.thumbnail = None
        self.results = []
        self.picker = RawSharpnessPicker()
        self.timestamp = time.time()
        self.error_msg = ""
        self.kept = False  # 是否已执行「仅保留最清晰」
        self._dirty = True      # 新批次需要持久化；从磁盘恢复后置 False
        self._idx_entry = None  # 已保存的索引条目缓存（自动保存时复用）
        self._cancel = CancellationToken()
        self._handle = None
        self._sigs = None

    def start(self, progress_cb, done_cb, error_cb, max_workers=4,
              detect_mode=0, use_exif=True,
              denoise_mode=0, denoise_strength=5,
              iso_auto=False, iso_threshold=800,
              want_align_ref=False, on_file=None):
        """提交到全局 ProcessingService（替代旧 ProcessWorker 线程）。

        want_align_ref: 需要偏移校正时，由服务的前置作业预计算参考区域。
        on_file: 每完成一张的增量回调（GUI 线程），用于逐卡上屏。
        """
        self.status = "processing"
        self._cancel.clear()
        if self._sigs is None:
            self._sigs = _BatchSignals()
        s = self._sigs
        for sig in (s.progress, s.fileDone, s.finished, s.failed):
            try: sig.disconnect()
            except TypeError: pass
        s.progress.connect(progress_cb)
        if on_file is not None:
            s.fileDone.connect(on_file)
        s.finished.connect(lambda r: self._on_done(r, done_cb))
        s.failed.connect(lambda m: self._on_error(m, error_cb))

        params = dict(crop_size=self.crop_size, manual_center=self.manual_center,
                      detect_mode=detect_mode, use_exif=use_exif,
                      denoise_mode=denoise_mode, denoise_strength=denoise_strength,
                      iso_auto=iso_auto, iso_threshold=iso_threshold)
        svc = ProcessingService.instance()
        svc.configure(desired=max_workers)
        primer = None
        if want_align_ref:
            primer = build_align_primer(self.picker, self.files,
                                        self.manual_center, self.crop_size, use_exif)

        def _file(h, res, done, total):
            if res is not None:
                s.fileDone.emit(res)
                s.progress.emit(done, total, res.get('name', ''))

        def _fin(h, results):
            s.finished.emit(results)

        self._handle = svc.submit(self.files, params, token=self._cancel,
                                  primer=primer,
                                  on_file_done=_file, on_finished=_fin)

    def _on_done(self, results, callback):
        # 注意：与 ranking 共享同一列表对象（拖拽排序为原地修改，不可拷贝）
        self.results = results; self.status = "done"; self._dirty = True
        self._handle = None
        if results and results[0].get('region') is not None:
            self.thumbnail = region_to_pixmap(results[0]['region'], 100)
        else:
            self.thumbnail = None
        callback(self.id, results)
        app = QApplication.instance()
        if app and app.property('notify_enabled') == True:
            try:
                import winsound
                path = app.property('notify_sound_path')
                if path and os.path.exists(path):
                    winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC)
                else:
                    winsound.PlaySound("SystemDefault", winsound.SND_ALIAS | winsound.SND_ASYNC)
            except Exception:
                try: QApplication.beep()
                except Exception: pass

    def _on_error(self, msg, callback):
        self.error_msg = msg; self.status = "error"; self._dirty = True
        self._handle = None
        callback(self.id, msg)

    def cancel(self):
        """毫秒级协作取消：令牌生效后各阶段边界即退出，无需 terminate。"""
        self._cancel.cancel()
        h = self._handle
        if h is not None:
            h.abort()
        self._handle = None


class BatchManager:
    def __init__(self):
        self.batches = {}  # id -> BatchInfo
        self._id_counter = 0
        self.order = []  # ordered batch ids

    def create(self, name, files, crop_size=600):
        self._id_counter += 1
        bid = f"batch_{self._id_counter}"
        info = BatchInfo(bid, name, files, crop_size)
        self.batches[bid] = info
        self.order.append(bid)
        return bid

    def get(self, batch_id):
        return self.batches.get(batch_id)

    def remove(self, batch_id):
        if batch_id in self.batches:
            self.batches[batch_id].cancel()
            del self.batches[batch_id]
            self.order.remove(batch_id)

    def restore_batch(self, data):
        """从持久化数据恢复批次（不触发处理）"""
        bid = data.get('id', f"batch_{self._id_counter + 1}")
        # 同步计数器，确保新批次 ID 不冲突
        if bid.startswith('batch_'):
            try:
                self._id_counter = max(self._id_counter, int(bid.split('_')[1]))
            except ValueError:
                self._id_counter += 1
        info = BatchInfo(bid, data['name'], data['files'], data.get('crop_size', 600))
        info.status = data.get('status', 'done')
        info.timestamp = data.get('timestamp', time.time())
        info.error_msg = data.get('error_msg', '')
        info.kept = data.get('kept', False)
        info.manual_center = tuple(data['manual_center']) if data.get('manual_center') else None
        # 从索引恢复缩略图（结果按需加载）
        thumb_b64 = data.get('thumb', '')
        if thumb_b64:
            region = base64_to_region(thumb_b64)
            if region is not None:
                info.thumbnail = region_to_pixmap(region, 100)
        info.champion = data.get('champion', '')
        # 从磁盘恢复：无需重写；缓存索引条目供自动保存复用
        info._dirty = False
        info._idx_entry = data
        # 结果留空，点进排名页时按需加载
        info.results = []
        info.picker.results = []
        self.batches[bid] = info
        self.order.append(bid)
        return info

    def all_batches(self):
        return [self.batches[bid] for bid in self.order if bid in self.batches]
