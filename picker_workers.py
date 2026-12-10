import sys, os, time, json, shutil, threading, base64, io
os.environ['QWIDGETS_TIPS'] = '0'
import numpy as np
from pathlib import Path
from PIL import Image as PILImage

from PyQt5.QtCore import Qt, pyqtSignal, QThread

try:
    import rawpy; RAWPY_AVAILABLE = True
except ImportError:
    RAWPY_AVAILABLE = False

from picker_core import RawSharpnessPicker, phash, hamming_distance


class PhashWorker(QThread):
    progress = pyqtSignal(int, int)   # current, total
    groupsReady = pyqtSignal(list)    # groups（不叫 finished：避免遮蔽 QThread 内置信号）
    error = pyqtSignal(str)

    def __init__(self, files, threshold, batch_size=50, et_path=None, parent=None, window_size=1):
        super().__init__(parent)
        self._files = files
        self._threshold = threshold
        self._batch_size = batch_size
        self._et_path = et_path
        self._window_size = window_size
        self._cancel = threading.Event()

    def cancel(self):
        self._cancel.set()

    def run(self):
        try:
            # 读取 EXIF DateTimeOriginal 并按时间排序
            files = self._files
            if self._et_path:
                import datetime
                from picker_core import _ET_SESSION
                time_map = {}
                try:
                    CH = 400  # 常驻会话单次查询文件数上限
                    for i in range(0, len(files), CH):
                        if self._cancel.is_set(): return
                        data = _ET_SESSION.read_json(
                            ['-json', '-DateTimeOriginal'] + files[i:i+CH], timeout=120)
                        if not data:
                            continue
                        for entry in data:
                            ts = entry.get('DateTimeOriginal', '')
                            if ts:
                                try:
                                    time_map[entry['SourceFile']] = datetime.datetime.strptime(
                                        ts, '%Y:%m:%d %H:%M:%S').timestamp()
                                except Exception:
                                    pass
                except Exception:
                    pass
                if time_map:
                    files = sorted(files, key=lambda fp: time_map.get(fp) if fp in time_map else os.path.getmtime(fp))
            hashes = [0] * len(files)
            n = len(files)
            self._files = files  # 保存排序后的文件列表供外部使用
            from concurrent.futures import ThreadPoolExecutor, as_completed
            done_n = 0
            with ThreadPoolExecutor(max_workers=min(8, max(1, n // 4))) as _phash_pool:
                _futs = {_phash_pool.submit(phash, f): i for i, f in enumerate(files)}
                for _fut in as_completed(_futs):
                    if self._cancel.is_set():
                        _phash_pool.shutdown(wait=False, cancel_futures=True)
                        return
                    i = _futs[_fut]
                    h = _fut.result()
                    hashes[i] = 0 if h is None else h
                    done_n += 1
                    self.progress.emit(done_n, n)
            groups = [[self._files[0]]]
            # 文件索引 → 所属 group（用于滑动窗口匹配）
            _file_group = {self._files[0]: 0}
            for i in range(1, n):
                if self._cancel.is_set():
                    return
                matched = -1
                start = max(0, i - self._window_size)
                for j in range(i - 1, start - 1, -1):  # 从近到远检查
                    if hamming_distance(hashes[i], hashes[j]) < self._threshold:
                        matched = _file_group.get(self._files[j], -1)
                        break
                if matched >= 0 and len(groups[matched]) < self._batch_size:
                    groups[matched].append(self._files[i])
                    _file_group[self._files[i]] = matched
                else:
                    groups.append([self._files[i]])
                    _file_group[self._files[i]] = len(groups) - 1
            self.groupsReady.emit(groups)
        except Exception:
            import traceback; self.error.emit(traceback.format_exc())

