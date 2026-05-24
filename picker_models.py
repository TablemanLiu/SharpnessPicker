import sys, os, time, json, shutil, threading, base64, io
os.environ['QWIDGETS_TIPS'] = '0'
import numpy as np
from pathlib import Path
from PIL import Image as PILImage

try:
    import rawpy; RAWPY_AVAILABLE = True
except ImportError:
    RAWPY_AVAILABLE = False

from PyQt5.QtWidgets import QApplication
from picker_core import (RawSharpnessPicker, region_to_base64,
    base64_to_region, region_to_pixmap, move_to_recycle_bin,
)
from picker_workers import ProcessWorker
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
        self._cancel = threading.Event()
        self._worker = None

    def start(self, progress_cb, done_cb, error_cb, max_workers=4, detect_mode=0, use_exif=True,
              denoise_mode=0, denoise_strength=5,
              iso_auto=False, iso_threshold=800,
              align_ref=None, align_ref_path=None):
        self.status = "processing"
        self._cancel.clear()
        # 安全清理旧线程，防止 QThread: Destroyed while thread is still running
        if self._worker and self._worker.isRunning():
            self._cancel.set()
            self._worker.quit()
            if not self._worker.wait(3000):
                self._worker.terminate()
                self._worker.wait()
            self._worker.deleteLater()
        self._worker = ProcessWorker(self.picker, self.files, self.crop_size,
                                     self._cancel, self.manual_center, max_workers, detect_mode, use_exif,
                                     denoise_mode, denoise_strength,
                                     iso_auto, iso_threshold,
                                     align_ref=align_ref, align_ref_path=align_ref_path)
        self._worker.progress.connect(progress_cb)
        self._worker.finished.connect(lambda r: self._on_done(r, done_cb))
        self._worker.error.connect(lambda m: self._on_error(m, error_cb))
        self._worker.start()

    def _on_done(self, results, callback):
        self.results = results; self.status = "done"
        if self._worker:
            self._worker.wait(1000)
            self._worker.deleteLater()
            self._worker = None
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
        self.error_msg = msg; self.status = "error"
        if self._worker:
            self._worker.wait(1000)
            self._worker.deleteLater()
            self._worker = None
        callback(self.id, msg)

    def cancel(self):
        self._cancel.set()
        if self._worker:
            if self._worker.isRunning():
                self._worker.quit()
                if not self._worker.wait(3000):
                    self._worker.terminate()
                    self._worker.wait()
            self._worker.deleteLater()
            self._worker = None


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
        # 结果留空，点进排名页时按需加载
        info.results = []
        info.picker.results = []
        self.batches[bid] = info
        self.order.append(bid)
        return info

    def all_batches(self):
        return [self.batches[bid] for bid in self.order if bid in self.batches]


def _app_dir():
    """打包后 JSON 文件写入 EXE 同目录，开发时写入脚本同目录"""
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def _data_dir():
    """data/ 子目录，用于持久化文件"""
    d = os.path.join(_app_dir(), "data")
    os.makedirs(d, exist_ok=True)
    return d

def _batches_dir():
    """data/batches/ 目录，用于按批持久化"""
    d = os.path.join(_data_dir(), "batches")
    os.makedirs(d, exist_ok=True)
    return d

SETTINGS_FILE = os.path.join(_data_dir(), "settings.json")
BATCHES_FILE = os.path.join(_data_dir(), "batches.json")  # 保留兼容，但不再使用

def load_settings():
    try:
        if os.path.exists(SETTINGS_FILE):
            with open(SETTINGS_FILE, 'r', encoding='utf-8') as f:
                return json.load(f)
    except Exception:
        pass
    return {}

def save_settings(data):
    try:
        with open(SETTINGS_FILE, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


# 迁移旧 batches.json → 新格式
_old_batches = os.path.join(_data_dir(), "batches.json")
if os.path.exists(_old_batches) and not os.path.exists(os.path.join(_batches_dir(), "index.json")):
    try:
        with open(_old_batches, 'r', encoding='utf-8') as f:
            _old_data = json.load(f)
        if _old_data:
            # 构建临时 BatchManager 来复用 save_batches
            class _TmpBM:
                def all_batches(self):
                    return []
            _fake = _TmpBM()
            # 直接手动写
            _idx = []
            for _b in _old_data:
                _bfile = os.path.join(_batches_dir(), f"b_{_b['id']}.json")
                _results = _b.get('results', [])
                try:
                    with open(_bfile, 'w', encoding='utf-8') as _f:
                        json.dump({'id': _b['id'], 'results': _results}, _f, ensure_ascii=False)
                except Exception:
                    pass
                _idx.append({
                    'id': _b['id'], 'name': _b['name'], 'files': _b['files'],
                    'crop_size': _b.get('crop_size', 600),
                    'manual_center': _b.get('manual_center'),
                    'status': _b.get('status', 'done'), 'timestamp': _b.get('timestamp', 0),
                    'error_msg': _b.get('error_msg', ''), 'kept': _b.get('kept', False),
                    'thumb': (_results[0].get('thumb', '') if _results else ''),
                })
            with open(os.path.join(_batches_dir(), "index.json"), 'w', encoding='utf-8') as _f:
                json.dump(_idx, _f, ensure_ascii=False, indent=2)
        os.remove(_old_batches)
    except Exception:
        pass



def _close_warning(win):
    try:
        w = getattr(win, '_scan_warning', None)
        if w is None:
            return
        win._scan_warning = None
        w.hide()
        w.close()
    except RuntimeError:
        pass
    try:
        del win._scan_warning
    except AttributeError:
        pass

def save_batches(bm):
    """写入索引 + 各批次的独立结果文件"""
    bdir = _batches_dir()
    index = []
    for b in bm.all_batches():
        if not b.results:
            load_batch_results(b)
        if not b.results:
            continue
        results_data = []
        for r in b.results:
            entry = {
                'path': r['path'], 'name': r['name'],
                'focus_point': list(r['focus_point']) if r.get('focus_point') else [0, 0],
                'sharpness': r.get('sharpness', 0),
                'crop_size': r.get('crop_size', 600),
                'exif_success': r.get('exif_success', False),
                'exif_info': r.get('exif_info', {}),
            }
            rt = r.get('region')
            if rt is not None:
                try:
                    entry['thumb'] = region_to_base64(rt)
                except Exception:
                    pass
            ft = r.get('full_thumb')
            if ft:
                entry['full_thumb'] = ft
            results_data.append(entry)
        try:
            with open(os.path.join(bdir, f"b_{b.id}.json"), 'w', encoding='utf-8') as f:
                json.dump({'id': b.id, 'results': results_data}, f, ensure_ascii=False)
        except Exception:
            pass
        thumb_b64 = results_data[0].get('thumb', '') if results_data else ''
        champion = results_data[0].get('name', '') if results_data else ''
        index.append({
            'id': b.id, 'name': b.name, 'files': b.files,
            'crop_size': b.crop_size,
            'manual_center': list(b.manual_center) if b.manual_center else None,
            'status': b.status, 'timestamp': b.timestamp,
            'error_msg': b.error_msg, 'kept': b.kept,
            'thumb': thumb_b64,
            'champion': champion,
        })
    # 清理已被移除批次的旧文件
    try:
        active = {f"b_{b.id}.json" for b in bm.all_batches()}
        for fname in os.listdir(bdir):
            if fname.startswith("b_") and fname not in active:
                os.remove(os.path.join(bdir, fname))
    except Exception:
        pass
    try:
        with open(os.path.join(bdir, "index.json"), 'w', encoding='utf-8') as f:
            json.dump(index, f, ensure_ascii=False, indent=2)
    except Exception:
        pass

def load_batches():
    """读取索引，不含结果数据"""
    index_path = os.path.join(_batches_dir(), "index.json")
    try:
        if os.path.exists(index_path):
            with open(index_path, 'r', encoding='utf-8') as f:
                return json.load(f)
    except Exception:
        pass
    return []

def load_batch_results(info):
    """从独立结果文件加载批次完整结果（按需调用）"""
    bfile = os.path.join(_batches_dir(), f"b_{info.id}.json")
    try:
        with open(bfile, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except Exception:
        return info.results
    results = []
    for r in data.get('results', []):
        region = base64_to_region(r.get('thumb', '')) if r.get('thumb') else None
        entry = {
            'path': r['path'], 'name': r['name'],
            'focus_point': tuple(r['focus_point']) if r.get('focus_point') else (0, 0),
            'sharpness': r.get('sharpness', 0),
            'crop_size': r.get('crop_size', 600),
            'region': region, 'exif_success': r.get('exif_success', False),
            'exif_info': r.get('exif_info', {}),
        }
        ft = r.get('full_thumb')
        if ft:
            entry['full_thumb'] = ft
        results.append(entry)
    info.results = results
    info.picker.results = results
    if results and results[0].get('region') is not None:
        info.thumbnail = region_to_pixmap(results[0]['region'], 100)
    return results


