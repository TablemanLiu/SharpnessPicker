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
class ProcessWorker(QThread):
    progress = pyqtSignal(int, int, str); finished = pyqtSignal(list); error = pyqtSignal(str)
    def __init__(self, picker, files, cs, cancel, manual_center=None, max_workers=4, detect_mode=0, use_exif=True,
                 denoise_mode=0, denoise_strength=5,
                 iso_auto=False, iso_threshold=800, parent=None):
        super().__init__(parent)
        self._picker = picker; self._files = files; self._cs = cs
        self._cancel = cancel; self._mc = manual_center; self._mw = max_workers; self._dm = detect_mode; self._ue = use_exif
        self._dnm = denoise_mode; self._dns = denoise_strength
        self._iso_a = iso_auto; self._iso_t = iso_threshold
    def run(self):
        try:
            r = self._picker.process_files(self._files,
                progress_callback=lambda c, t, f: self.progress.emit(c, t, f),
                cancel_flag=self._cancel.is_set, crop_size=self._cs, manual_center=self._mc,
                max_workers=self._mw, detect_mode=self._dm, use_exif=self._ue,
                denoise_mode=self._dnm, denoise_strength=self._dns,
                iso_auto=self._iso_a, iso_threshold=self._iso_t)
            if not self._cancel.is_set(): self.finished.emit(r)
        except Exception:
            import traceback; self.error.emit(traceback.format_exc())


class PhashWorker(QThread):
    progress = pyqtSignal(int, int)   # current, total
    finished = pyqtSignal(list)       # groups
    error = pyqtSignal(str)

    def __init__(self, files, threshold, batch_size=50, et_path=None, parent=None):
        super().__init__(parent)
        self._files = files
        self._threshold = threshold
        self._batch_size = batch_size
        self._et_path = et_path
        self._cancel = threading.Event()

    def cancel(self):
        self._cancel.set()

    def run(self):
        try:
            # 读取 EXIF DateTimeOriginal 并按时间排序
            files = self._files
            if self._et_path:
                import subprocess, json, datetime
                time_map = {}
                try:
                    for i in range(0, len(files), 200):
                        if self._cancel.is_set(): return
                        chunk = files[i:i+200]
                        r = subprocess.run([self._et_path, '-json', '-DateTimeOriginal'] + chunk,
                                           capture_output=True, text=True, timeout=120,
                                           stdin=subprocess.DEVNULL,
                                           creationflags=subprocess.CREATE_NO_WINDOW)
                        for entry in json.loads(r.stdout):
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
            hashes = []
            n = len(files)
            self._files = files  # 保存排序后的文件列表供外部使用
            for i, f in enumerate(files):
                if self._cancel.is_set():
                    return
                h = phash(f)
                hashes.append(0 if h is None else h)
                self.progress.emit(i + 1, n)
            groups = [[self._files[0]]]
            for i in range(1, n):
                if self._cancel.is_set():
                    return
                dist = hamming_distance(hashes[i], hashes[i - 1])
                if dist >= self._threshold or len(groups[-1]) >= self._batch_size:
                    groups.append([]) if len(groups[-1]) >= 1 else groups[-1].clear()
                groups[-1].append(self._files[i])
            self.finished.emit(groups)
        except Exception:
            import traceback; self.error.emit(traceback.format_exc())


# ═══════════════════════════════════════════════════════════════════════
# 手动框选对话框
# ═══════════════════════════════════════════════════════════════════════

