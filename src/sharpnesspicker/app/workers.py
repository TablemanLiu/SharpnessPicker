"""后台 pHash 工作线程：按拍摄时间排序 → 算哈希 → 滑动窗口分组。"""

from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

from PyQt5.QtCore import QThread, pyqtSignal

from ..core.constants import PHASH_MAX_GROUP, PHASH_THRESHOLD
from ..core.logging import get_logger
from ..infra.exiftool import read_capture_times
from .grouping import hamming_distance, phash

log = get_logger(__name__)


class PhashWorker(QThread):
    progress = pyqtSignal(int, int)    # current, total
    groupsReady = pyqtSignal(list)     # 不叫 finished：避免遮蔽 QThread 内置信号
    error = pyqtSignal(str)

    def __init__(self, files, threshold: int = PHASH_THRESHOLD,
                 batch_size: int = PHASH_MAX_GROUP, et_path=None, parent=None,
                 window_size: int = 1):
        super().__init__(parent)
        self._files = list(files)
        self._threshold = threshold
        self._batch_size = batch_size
        self._et_path = et_path
        self._window_size = window_size
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    # ── 内部步骤 ──────────────────────────────────────────
    def _order_by_capture_time(self, files: list[str]) -> list[str]:
        """有 ExifTool 时按 DateTimeOriginal 排序，缺失项用文件修改时间兜底。"""
        if not self._et_path:
            return files
        time_map = read_capture_times(files)
        if not time_map:
            return files
        return sorted(files, key=lambda fp: time_map.get(fp) or os.path.getmtime(fp))

    def _compute_hashes(self, files: list[str]) -> list[int] | None:
        hashes = [0] * len(files)
        n = len(files)
        done = 0
        with ThreadPoolExecutor(max_workers=min(8, max(1, n // 4))) as pool:
            futures = {pool.submit(phash, f): i for i, f in enumerate(files)}
            for future in as_completed(futures):
                if self._cancel.is_set():
                    pool.shutdown(wait=False, cancel_futures=True)
                    return None
                value = future.result()
                hashes[futures[future]] = 0 if value is None else value
                done += 1
                self.progress.emit(done, n)
        return hashes

    def _group(self, files: list[str], hashes: list[int]) -> list[list[str]] | None:
        """滑动窗口匹配：只看前 window_size 张，距离小于阈值即并入同组。

        取消时返回 None（不发出半成品分组）。
        """
        groups: list[list[str]] = [[files[0]]]
        owner = {files[0]: 0}
        for i in range(1, len(files)):
            if self._cancel.is_set():
                return None
            matched = -1
            for j in range(i - 1, max(0, i - self._window_size) - 1, -1):
                if hamming_distance(hashes[i], hashes[j]) < self._threshold:
                    matched = owner.get(files[j], -1)
                    break
            if matched >= 0 and len(groups[matched]) < self._batch_size:
                groups[matched].append(files[i])
                owner[files[i]] = matched
            else:
                groups.append([files[i]])
                owner[files[i]] = len(groups) - 1
        return groups

    # ── QThread ───────────────────────────────────────────
    def run(self):
        try:
            files = self._order_by_capture_time(self._files)
            if not files:
                self.groupsReady.emit([])
                return
            hashes = self._compute_hashes(files)
            if hashes is None:  # 已取消
                return
            self._files = files  # 保存排序后的列表供外部使用
            groups = self._group(files, hashes)
            if groups is not None:
                self.groupsReady.emit(groups)
        except Exception:
            log.exception("pHash 分组失败")
            import traceback

            self.error.emit(traceback.format_exc())
