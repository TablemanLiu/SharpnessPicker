import sys, os, time, json, shutil, threading, base64, io
os.environ['QWIDGETS_TIPS'] = '0'
import numpy as np
from pathlib import Path
from PIL import Image as PILImage

from PyQt5.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
    QStackedWidget, QFrame, QLabel, QFileDialog, QPushButton,
    QGraphicsView, QGraphicsScene, QDialog, QScrollArea, QComboBox
)
from PyQt5.QtCore import (
    Qt, pyqtSignal, QThread, QTimer, QMimeData, QPoint, QSize, QRect, QRectF, QEvent
)
from PyQt5.QtGui import (
    QPixmap, QImage, QDrag, QColor, QFont, QIcon, QPen, QPalette
)

from qfluentwidgets import (
    PushButton, PrimaryPushButton, CardWidget, Slider, ProgressBar, ScrollArea,
    InfoBar, InfoBarPosition, setTheme, Theme, FluentIcon as FI,
    TitleLabel, BodyLabel, CaptionLabel, StrongBodyLabel, SubtitleLabel,
    SwitchButton, setThemeColor, MSFluentWindow, NavigationItemPosition, MSFluentTitleBar,
    SettingCardGroup, SwitchSettingCard, ComboBoxSettingCard, RangeSettingCard,
    HyperlinkCard, RoundMenu, Action, isDarkTheme, LineEdit, ComboBox, TogglePushButton
)
from qframelesswindow import FramelessDialog
from qfluentwidgets.common.config import OptionsConfigItem, RangeConfigItem, ConfigItem, OptionsValidator, RangeValidator

try:
    import rawpy; RAWPY_AVAILABLE = True
except ImportError:
    RAWPY_AVAILABLE = False

# ═══════════════════════════════════════════════════════════════════════
# 图像加载辅助函数（RAW + PIL 通用）
# ═══════════════════════════════════════════════════════════════════════

def load_image_rgb(image_path):
    """加载任意图片为 RGB numpy 数组, RAW 用 rawpy, 常规用 PIL"""
    ext = Path(image_path).suffix.lower()
    if ext in ['.arw', '.raf', '.cr2', '.cr3', '.nef', '.dng'] and RAWPY_AVAILABLE:
        with rawpy.imread(image_path) as raw:
            return raw.postprocess(use_camera_wb=True, half_size=False, output_bps=8)
    else:
        pil = PILImage.open(image_path)
        try:
            from PIL import ImageOps
            transposed = ImageOps.exif_transpose(pil)
            if transposed is not None:
                pil = transposed
        except Exception:
            pass
        return np.array(pil.convert('RGB'))

def region_to_pixmap(region, size):
    """numpy 区域数组 → 缩放 → QPixmap"""
    arr = np.array(PILImage.fromarray(region).resize((size, size), PILImage.Resampling.NEAREST))
    h, w, c = arr.shape
    return QPixmap.fromImage(QImage(arr.data, w, h, w * 3, QImage.Format_RGB888).copy())

_thumb_cache = {}
_CACHE_SIZE = 300  # 磁盘缓存固定尺寸

def _load_thumb_fast(path, size, result=None):
    """加载图片为裁切方形的缩略图，RAW 用嵌入式 JPEG 加速（~10x），两级缓存"""
    key = (path, size)
    if key in _thumb_cache:
        return _thumb_cache[key]
    # 磁盘缓存（从 result 中读取）
    if result and result.get('full_thumb'):
        arr = base64_to_region(result['full_thumb'])
        if arr is not None and arr.size > 0:
            if arr.shape[0] != size:
                arr = np.array(PILImage.fromarray(arr).resize((size, size), PILImage.Resampling.NEAREST))
            _thumb_cache[key] = arr
            return arr
    ext = Path(path).suffix.lower()
    if ext in ('.arw', '.raf', '.cr2', '.cr3', '.nef', '.dng') and RAWPY_AVAILABLE:
        try:
            with rawpy.imread(path) as raw:
                try:
                    thumb = raw.extract_thumb()
                    pil = PILImage.open(io.BytesIO(thumb.data))
                except Exception:
                    rgb = raw.postprocess(use_camera_wb=True, half_size=True, output_bps=8)
                    pil = PILImage.fromarray(rgb)
        except Exception:
            _thumb_cache[key] = None; return None
    else:
        try:
            pil = PILImage.open(path)
        except Exception:
            _thumb_cache[key] = None; return None
    from PIL import ImageOps
    try:
        transposed = ImageOps.exif_transpose(pil)
        if transposed is not None:
            pil = transposed
    except Exception:
        pass
    pil = pil.convert('RGB')
    # 居中裁切方形 → resize 到磁盘缓存尺寸
    w, h = pil.size
    side = min(w, h)
    left = (w - side) // 2; top = (h - side) // 2
    cropped = pil.crop((left, top, left + side, top + side))
    arr = np.array(cropped.resize((_CACHE_SIZE, _CACHE_SIZE), PILImage.Resampling.LANCZOS))
    # 写入磁盘缓存
    if result:
        result['full_thumb'] = region_to_base64(arr, _CACHE_SIZE)
    # resize 到请求尺寸
    if _CACHE_SIZE != size:
        arr = np.array(PILImage.fromarray(arr).resize((size, size), PILImage.Resampling.NEAREST))
    if len(_thumb_cache) > 200:
        _thumb_cache.clear()
    _thumb_cache[key] = arr
    return arr

def region_to_base64(region, size=400):
    """numpy 区域数组 → 缩放 → JPEG → base64 字符串"""
    buf = io.BytesIO()
    PILImage.fromarray(region).resize((size, size), PILImage.Resampling.LANCZOS).save(buf, 'JPEG', quality=92)
    return base64.b64encode(buf.getvalue()).decode('ascii')

def base64_to_region(b64):
    """base64 字符串 → numpy RGB 数组, 失败返回 None"""
    try:
        img = PILImage.open(io.BytesIO(base64.b64decode(b64))).convert('RGB')
        return np.array(img)
    except Exception:
        return None

def restore_from_recycle_bin(file_path):
    """从回收站还原文件到原位置, 成功返回 True"""
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", wintypes.USHORT),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", wintypes.LPVOID),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]
    FO_RESTORE = 6
    FOF_ALLOWUNDO = 0x40
    FOF_NOCONFIRMATION = 0x10
    FOF_SILENT = 0x4
    FOF_NOERRORUI = 0x400
    pFrom = file_path + ''
    op = SHFILEOPSTRUCTW()
    op.wFunc = FO_RESTORE
    op.pFrom = pFrom
    op.fFlags = FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
    try:
        return ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) == 0
    except Exception:
        return False

def move_to_recycle_bin(file_path):
    """将文件移动到 Windows 回收站, 成功返回 True"""
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", wintypes.USHORT),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", wintypes.LPVOID),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    FO_DELETE = 3
    FOF_ALLOWUNDO = 0x40
    FOF_NOCONFIRMATION = 0x10
    FOF_SILENT = 0x4
    FOF_NOERRORUI = 0x400

    pFrom = file_path + '\0\0'
    op = SHFILEOPSTRUCTW()
    op.wFunc = FO_DELETE
    op.pFrom = pFrom
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI

    try:
        return ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) == 0
    except Exception:
        return False

def _build_dct_matrix(n):
    """DCT-II 变换矩阵, 缓存复用"""
    r = np.zeros((n, n), dtype=np.float64)
    for k in range(n):
        for i in range(n):
            r[k, i] = np.cos(np.pi * k * (2 * i + 1) / (2 * n))
    r[0, :] *= np.sqrt(1.0 / n)
    r[1:, :] *= np.sqrt(2.0 / n)
    return r

_DCT_32 = None

def _load_phash_pixels(image_path):
    """加载 32×32 灰度像素用于 pHash (RAW 用 rawpy 缩略图, 常规用 PIL)"""
    ext = Path(image_path).suffix.lower()
    if ext in ('.arw', '.raf', '.cr2', '.cr3', '.nef', '.dng') and RAWPY_AVAILABLE:
        try:
            with rawpy.imread(image_path) as raw:
                # 用 rawpy 嵌入式 JPEG 缩略图, 比完整解码快 10 倍
                try:
                    thumb = raw.extract_thumb()
                    pil = PILImage.open(io.BytesIO(thumb.data)).convert('L')
                except Exception:
                    rgb = raw.postprocess(use_camera_wb=True, half_size=True, output_bps=8)
                    pil = PILImage.fromarray(rgb).convert('L')
        except Exception:
            return None
    else:
        try:
            pil = PILImage.open(image_path)
            try:
                from PIL import ImageOps
                t = ImageOps.exif_transpose(pil)
                if t is not None: pil = t
            except Exception:
                pass
            pil = pil.convert('L')
        except Exception:
            return None
    try:
        return np.array(pil.resize((32, 32), PILImage.Resampling.LANCZOS), dtype=np.float64)
    except Exception:
        return None

def phash(image_path, hash_size=8):
    """DCT 感知哈希, 返回 64bit hash, 失败返回 None"""
    global _DCT_32
    pixels = _load_phash_pixels(image_path)
    if pixels is None:
        return None
    if _DCT_32 is None:
        _DCT_32 = _build_dct_matrix(32)
    dct = _DCT_32 @ pixels @ _DCT_32.T
    low = dct[:hash_size, :hash_size]
    med = np.median(low)
    bits = (low > med).flatten()
    return sum(bits[i] << i for i in range(len(bits)))

def hamming_distance(h1, h2):
    return (h1 ^ h2).bit_count()

def group_photos_by_phash(files, batch_size=30, threshold=10):
    """按链式 pHash 相似度分组, 每组不超过 batch_size 张"""
    if not files:
        return []
    hashes = []
    for f in files:
        h = phash(f)
        if h is None:
            h = 0
        hashes.append(h)
    groups = [[files[0]]]
    for i in range(1, len(files)):
        dist = hamming_distance(hashes[i], hashes[i - 1])
        if dist >= threshold or len(groups[-1]) >= batch_size:
            if len(groups[-1]) >= 1:
                groups.append([])
            else:
                groups[-1] = []
        groups[-1].append(files[i])
    return groups

# ═══════════════════════════════════════════════════════════════════════
# 算法层
# ═══════════════════════════════════════════════════════════════════════

class RawSharpnessPicker:
    def __init__(self):
        self.results = []

    def _find_exiftool(self):
        # 1) PyInstaller --onefile 解压目录（打包进 EXE 内的）
        if getattr(sys, 'frozen', False) and hasattr(sys, '_MEIPASS'):
            meipass = sys._MEIPASS
            for exe_name in ['exiftool.exe', 'exiftool(-k).exe']:
                exe = os.path.join(meipass, exe_name)
                if os.path.exists(exe):
                    return exe
            # 子目录（——add-data "exiftool-13.58_64;exiftool-13.58_64"）
            for entry in os.listdir(meipass):
                sub = os.path.join(meipass, entry)
                if os.path.isdir(sub):
                    for exe_name in ['exiftool.exe', 'exiftool(-k).exe']:
                        exe = os.path.join(sub, exe_name)
                        if os.path.exists(exe):
                            return exe
        # 2) 程序同目录
        d = os.path.dirname(sys.executable if getattr(sys, 'frozen', False) else os.path.abspath(__file__))
        for exe_name in ['exiftool.exe', 'exiftool(-k).exe']:
            local = os.path.join(d, exe_name)
            if os.path.exists(local):
                return local
        # 3) 程序同目录的子目录
        if os.path.isdir(d):
            for entry in os.listdir(d):
                sub = os.path.join(d, entry)
                if os.path.isdir(sub):
                    for exe_name in ['exiftool.exe', 'exiftool(-k).exe']:
                        exe = os.path.join(sub, exe_name)
                        if os.path.exists(exe):
                            return exe
        return None

    def _run_exiftool(self, image_path):
        try:
            import subprocess, json
            exif = self._find_exiftool()
            if not exif: return None
            r = subprocess.run([exif, '-json', image_path], capture_output=True, text=True,
                               timeout=30, stdin=subprocess.DEVNULL,
                               creationflags=subprocess.CREATE_NO_WINDOW)
            return json.loads(r.stdout)[0]
        except Exception: return None

    def _exiftool_focus(self, image_path, et_data=None):
        d = et_data if et_data is not None else self._run_exiftool(image_path)
        if d is None: return None

        # Sony: FocusLocation = "imageWidth imageHeight focusX focusY" (Tag 0x202a)
        fl = d.get('FocusLocation')
        if fl and isinstance(fl, str):
            parts = fl.strip().split()
            if len(parts) >= 4:
                rw, rh, fx, fy = int(parts[0]), int(parts[1]), int(parts[2]), int(parts[3])
                if 0 < fx < rw and 0 < fy < rh: return (fx, fy)
                if 0 < fy < rw and 0 < fx < rh: return (fy, fx)

        # 获取图像尺寸（用 ImageWidth，偏移量基于整图中心）
        iw = int(float(str(d.get('ImageWidth',
                 d.get('AFImageWidth', d.get('SourceImageWidth', 0))))))
        ih = int(float(str(d.get('ImageHeight',
                 d.get('AFImageHeight', d.get('SourceImageHeight', 0))))))
        if iw <= 0 or ih <= 0:
            try:
                from PIL import Image as _PILImg
                with _PILImg.open(image_path) as _pi:
                    iw, ih = _pi.size
            except Exception:
                pass

        # Nikon: AF 绝对坐标，以 AF 图像左上角为原点
        # 用法: finalXY = AFAreaXY + padXY, 其中 pad = (整图 - AF图) / 2
        afw = int(float(str(d.get('AFImageWidth', 0))))
        afh = int(float(str(d.get('AFImageHeight', 0))))
        nkx = d.get('AFAreaXPosition')
        nky = d.get('AFAreaYPosition')
        if nkx is not None and nky is not None and afw > 0 and afh > 0:
            try:
                nkx, nky = int(float(str(nkx))), int(float(str(nky)))
                padx = (iw - afw) // 2
                pady = (ih - afh) // 2
                fx = nkx + padx
                fy = nky + pady
                if 0 < fx < iw and 0 < fy < ih:
                    return (fx, fy)
            except (ValueError, TypeError, AttributeError):
                pass

        # Canon: 偏移量是像素值，以图像中心为原点 (X向右, Y向下为正)
        # 用法: FocusXY = CenterXY + OffsetXY
        afx_arr = d.get('AFAreaXPositions', '')
        afy_arr = d.get('AFAreaYPositions', '')
        if afx_arr and afy_arr and iw > 0 and ih > 0:
            try:
                xs = list(map(int, afx_arr.split()))
                ys = list(map(int, afy_arr.split()))
                n_pts = min(len(xs), len(ys))
                # 获取合焦的点索引（AFPointsInFocus 为1-based）
                af_focus = d.get('AFPointsInFocus', '')
                focus_idx = []
                if isinstance(af_focus, int):
                    if af_focus >= 1: focus_idx = [af_focus - 1]
                elif isinstance(af_focus, str) and af_focus.strip():
                    focus_idx = [int(x) - 1 for x in af_focus.replace(',', ' ').split() if x.strip().isdigit()]
                # 单点模式回退到 AFPointsSelected
                if not focus_idx:
                    af_sel = d.get('AFPointsSelected', '')
                    if isinstance(af_sel, int):
                        if af_sel >= 1: focus_idx = [af_sel - 1]
                    elif isinstance(af_sel, str) and af_sel.strip():
                        focus_idx = [int(x) - 1 for x in af_sel.replace(',', ' ').split() if x.strip().isdigit()]
                # Flexizone Single: 值为0但数据在索引0（ValidAFPoints=1）
                if not focus_idx and xs and (xs[0] != 0 or ys[0] != 0):
                    focus_idx = [0]
                # 从 AFAreaXPositions 取偏移量（像素），加图像中心得最终坐标
                sx = [xs[i] for i in focus_idx if 0 <= i < n_pts]
                sy = [ys[i] for i in focus_idx if 0 <= i < n_pts]
                if sx and sy:
                    sx.sort(); sy.sort()
                    cx, cy = sx[len(sx)//2], sy[len(sy)//2]
                    fx = iw // 2 + cx
                    fy = ih // 2 + cy
                    # 对齐 rawpy.postprocess auto_rotate
                    orient = d.get('Orientation', '')
                    if '90 CW' in orient:
                        fx, fy = fy, iw - 1 - fx
                        if 0 < fx < ih and 0 < fy < iw:
                            return (fx, fy)
                    elif 0 < fx < iw and 0 < fy < ih:
                        return (fx, fy)
            except Exception:
                pass

        # Olympus / OM System / 部分松下: 可能是 "x y" 字符串形式
        for tag in ['FocusPosition', 'PictureFocusPoint', 'AFPointPosition']:
            v = d.get(tag)
            if v and isinstance(v, str):
                parts = v.strip().split()
                if len(parts) >= 2:
                    try:
                        fx, fy = int(float(parts[0])), int(float(parts[1]))
                        if fx > 0 and fy > 0:
                            return (fx, fy)
                    except ValueError:
                        continue
                if len(parts) >= 4:
                    try:
                        rw, rh, fx, fy = int(parts[0]), int(parts[1]), int(parts[2]), int(parts[3])
                        if 0 < fx < rw and 0 < fy < rh: return (fx, fy)
                    except ValueError:
                        pass

        return None

    def _exiftool_meta(self, image_path, et_data=None):
        d = et_data if et_data is not None else self._run_exiftool(image_path)
        result = {}
        if d is None: return result
        for k in ['FocusLocation', 'FocusFrameSize', 'AFPointSelected',
                  'AFAreaXPosition', 'AFAreaYPosition', 'FocusPosition',
                  'AFImageWidth', 'AFImageHeight', 'AFPointsInFocus',
                  'FNumber', 'ExposureTime', 'ISO', 'FocalLength',
                  'AFPointSelected', 'AFAreaMode', 'AFAreaXPos', 'AFAreaYPos',
                  'AFXPosition', 'AFYPosition', 'AFAreaXPositions', 'AFAreaYPositions',
                  'AFPointsSelected',
                  'AFAreaXPosition', 'AFAreaYPosition']:
            if k in d: result[k] = d[k]
        return result

    def _load_rgb(self, image_path, as_bgr=False):
        rgb = load_image_rgb(image_path)
        return rgb[:, :, ::-1].copy() if as_bgr else rgb

    def _grid_search_sharpest(self, image_path=None, grid_step=400, sample_size=150, rgb=None):
        if rgb is None: rgb = self._load_rgb(image_path)
        h, w = rgb.shape[:2]
        best_score, best_center = -1, (w // 2, h // 2)
        half = sample_size // 2
        for y in range(half, h - half, grid_step):
            for x in range(half, w - half, grid_step):
                region = rgb[y - half:y + half, x - half:x + half]
                score = self.calculate_sharpness(region)
                if score > best_score: best_score, best_center = score, (x, y)
        return best_center

    def extract_focus_region(self, image_path=None, focus_point=None, size=600, rgb=None):
        try:
            if rgb is None: rgb = self._load_rgb(image_path)
            h, w = rgb.shape[:2]
            x, y = focus_point
            x, y = max(0, min(x, w - 1)), max(0, min(y, h - 1))
            left, right = max(0, x - size // 2), min(w, x + size // 2)
            top, bottom = max(0, y - size // 2), min(h, y + size // 2)
            region = rgb[top:bottom, left:right]
            if region.shape[0] < size or region.shape[1] < size:
                padded = np.zeros((size, size, 3), dtype=np.uint8)
                padded[:region.shape[0], :region.shape[1]] = region
                region = padded
            return region
        except Exception as e:
            print(f"提取区域失败 {image_path}: {e}")
            return None

    def calculate_sharpness(self, image_region):
        if image_region is None: return 0
        f = image_region.astype(np.float64)
        gray = 0.2989 * f[:, :, 0] + 0.5870 * f[:, :, 1] + 0.1140 * f[:, :, 2]
        lap = np.zeros_like(gray)
        lap[1:-1, 1:-1] = (gray[:-2, 1:-1] + gray[2:, 1:-1] +
                            gray[1:-1, :-2] + gray[1:-1, 2:] - 4 * gray[1:-1, 1:-1])
        lap_abs = np.abs(lap[1:-1, 1:-1])
        threshold = lap_abs.mean() + lap_abs.std()
        strong = lap_abs[lap_abs >= threshold]
        return float(strong.var()) if len(strong) >= 20 else 0.0

    def _process_one(self, file_path, manual_center, crop_size):
        try:
            et = self._run_exiftool(file_path)
            exif_ok = False
            focus_point = manual_center if manual_center else self._exiftool_focus(file_path, et_data=et)
            if focus_point is not None:
                exif_ok = True
            need_grid = (focus_point is None)
            rgb = self._load_rgb(file_path) if need_grid else None
            if need_grid: focus_point = self._grid_search_sharpest(file_path, rgb=rgb)
            exif_info = self._exiftool_meta(file_path, et_data=et)
            region = self.extract_focus_region(file_path, focus_point, size=crop_size, rgb=rgb)
            sharpness = self.calculate_sharpness(region)
            return {'path': file_path, 'name': os.path.basename(file_path),
                    'focus_point': focus_point, 'exif_info': exif_info,
                    'sharpness': sharpness, 'region': region,
                    'crop_size': crop_size, 'exif_success': exif_ok}
        except Exception:
            return {'path': file_path, 'name': os.path.basename(file_path),
                    'focus_point': (0, 0), 'exif_info': {},
                    'sharpness': -1, 'region': None,
                    'crop_size': crop_size, 'error': True}

    def process_files(self, file_paths, progress_callback=None, manual_center=None,
                      cancel_flag=None, crop_size=600, max_workers=4):
        from concurrent.futures import ThreadPoolExecutor, as_completed
        self.results = []
        if not file_paths: return self.results
        n = len(file_paths); done = [0]
        with ThreadPoolExecutor(max_workers=max(min(max_workers, n), 1)) as ex:
            futs = {ex.submit(self._process_one, p, manual_center, crop_size): p for p in file_paths}
            for fut in as_completed(futs):
                if cancel_flag and cancel_flag(): ex.shutdown(wait=False, cancel_futures=True); break
                r = fut.result(); self.results.append(r); done[0] += 1
                if progress_callback: progress_callback(done[0], n, r['name'])
        # 成功的结果按清晰度降序排列，失败的结果（sharpness=-1）排在最后
        ok = [r for r in self.results if r.get('sharpness', 0) >= 0]
        fail = [r for r in self.results if r.get('sharpness', 0) < 0]
        ok.sort(key=lambda x: x['sharpness'], reverse=True)
        self.results = ok + fail
        return self.results

    def keep_sharpest_only(self, output_mode=0, custom_path=None):
        """output_mode: 0=待删除文件夹, 1=回收站, 2=自定义路径
        返回 (移动数量, [(原始路径, 目标路径)])"""
        if not self.results: return (0, [])
        best_path = self.results[0]['path']
        count = 0; moved = []
        if output_mode == 2 and custom_path:
            os.makedirs(custom_path, exist_ok=True)
        for result in self.results[1:]:
            src = result['path']
            if not os.path.exists(src):
                continue
            try:
                if output_mode == 1:
                    if move_to_recycle_bin(src):
                        count += 1; moved.append((src, src))  # 回收站还原也用原路径
                elif output_mode == 2 and custom_path:
                    dst = os.path.join(custom_path, result['name'])
                    if os.path.exists(dst):
                        base, ext = os.path.splitext(result['name'])
                        dst = os.path.join(custom_path, f"{base}_1{ext}")
                    shutil.move(src, dst)
                    count += 1; moved.append((src, dst))
                else:  # 0 或默认：待删除文件夹
                    best_dir = os.path.dirname(best_path)
                    trash_dir = os.path.join(best_dir, "待删除"); os.makedirs(trash_dir, exist_ok=True)
                    if os.path.dirname(src) != best_dir:
                        sub_dir = os.path.join(trash_dir, os.path.basename(os.path.dirname(src)))
                        os.makedirs(sub_dir, exist_ok=True)
                        dst = os.path.join(sub_dir, result['name'])
                    else:
                        dst = os.path.join(trash_dir, result['name'])
                    shutil.move(src, dst)
                    count += 1; moved.append((src, dst))
            except Exception:
                continue
        return (count, moved)


# ═══════════════════════════════════════════════════════════════════════
# 批次管理器
# ═══════════════════════════════════════════════════════════════════════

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

    def start(self, progress_cb, done_cb, error_cb, max_workers=4):
        self.status = "processing"
        self._cancel.clear()
        self._worker = ProcessWorker(self.picker, self.files, self.crop_size,
                                     self._cancel, self.manual_center, max_workers)
        self._worker.progress.connect(progress_cb)
        self._worker.finished.connect(lambda r: self._on_done(r, done_cb))
        self._worker.error.connect(lambda m: self._on_error(m, error_cb))
        self._worker.start()

    def _on_done(self, results, callback):
        self.results = results; self.status = "done"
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
        self._worker = None
        callback(self.id, msg)

    def cancel(self):
        self._cancel.set()
        if self._worker and self._worker.isRunning():
            self._worker.wait(3000)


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


# ═══════════════════════════════════════════════════════════════════════
# 全尺寸预览
# ═══════════════════════════════════════════════════════════════════════

class FullPreviewDialog(FramelessDialog):
    def __init__(self, image_path, focus_point=(0, 0), crop_size=600, parent=None):
        super().__init__(parent)
        title_bar = MSFluentTitleBar(self)
        title_bar.setFixedHeight(35)
        title_bar.maxBtn.hide()
        title_bar.maxBtn.setDisabled(True)
        title_bar.minBtn.hide()
        title_bar.minBtn.setDisabled(True)
        title_bar.setDoubleClickEnabled(False)
        self.setTitleBar(title_bar)
        self.setWindowTitle(f"预览 - {os.path.basename(image_path)}")
        self._fp = focus_point; self._cs = crop_size

        is_mica = True
        if parent and hasattr(parent.window(), "is_mica_enabled"):
            is_mica = parent.window().is_mica_enabled
        if is_mica:
            self.windowEffect.setMicaEffect(self.winId(), isDarkMode=isDarkTheme())
            self.setStyleSheet("FullPreviewDialog { background: transparent; border: none; }")
        else:
            self.setAttribute(Qt.WA_TranslucentBackground, False)
            self.setStyleSheet(f"FullPreviewDialog {{ background: {'#1a1a1a' if isDarkTheme() else '#f0f0f0'}; border: none; }}")

        screen = QApplication.primaryScreen()
        if screen:
            self.resize(screen.availableGeometry().size())
        else:
            self.resize(1200, 800)

        layout = QVBoxLayout(self); layout.setContentsMargins(0, 35, 0, 0); layout.setSpacing(0)
        self.view = QGraphicsView()
        self.view.setStyleSheet("border: none; background: transparent;")
        self.view.setDragMode(QGraphicsView.ScrollHandDrag)
        self.view.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        layout.addWidget(self.view)
        self._scene = QGraphicsScene(self); self.view.setScene(self._scene)
        if not os.path.exists(image_path):
            self._img_loaded = False
            t = self._scene.addText("📁 文件已移动或删除\n无法预览")
            if t: t.setFont(QFont("Segoe UI", 20))
        else:
            img = self._load_image(image_path)
            self._img_loaded = img is not None
            if self._img_loaded:
                self._pix = QPixmap.fromImage(img)
                self._scene.addPixmap(self._pix)
                self._scene.setSceneRect(QRectF(self._pix.rect()))
                self._draw_crop_indicator()
                QTimer.singleShot(0, lambda: self.view.fitInView(self._scene.sceneRect(), Qt.KeepAspectRatio))
            else:
                t = self._scene.addText("无法加载图片\n文件格式不支持或已损坏")
                if t: t.setFont(QFont("Segoe UI", 20))
        bar = QHBoxLayout(); bar.setContentsMargins(8, 4, 8, 4); bar.setSpacing(8)
        self._mode = "fit"
        bar.addStretch()
        self._btn_fit = PushButton("整图")
        self._btn_fit.clicked.connect(lambda: self._zoom("fit")); bar.addWidget(self._btn_fit)
        self._btn_crop = PushButton("裁切处")
        self._btn_crop.clicked.connect(lambda: self._zoom("crop")); bar.addWidget(self._btn_crop)
        self._update_zoom_btns()
        bar.addWidget(CaptionLabel("滚轮缩放 · 拖拽平移 · ESC 关闭"))
        bar.addStretch(); layout.addLayout(bar)
        self.view.wheelEvent = self._wheel_zoom
        title_bar.raise_()  # 确保标题栏在最顶层

    def _wheel_zoom(self, event):
        self.view.scale(*(1.15 if event.angleDelta().y() > 0 else 0.87 for _ in range(2)))

    def _load_image(self, image_path):
        try:
            ext = Path(image_path).suffix.lower()
            if ext in ['.arw', '.raf', '.cr2', '.cr3', '.nef', '.dng'] and RAWPY_AVAILABLE:
                import rawpy
                with rawpy.imread(image_path) as raw:
                    rgb = raw.postprocess(use_camera_wb=True, half_size=False, output_bps=8)
            else:
                pil = PILImage.open(image_path)
                try:
                    from PIL import ImageOps
                    t = ImageOps.exif_transpose(pil)
                    if t is not None: pil = t
                except Exception:
                    pass
                rgb = np.array(pil.convert('RGB'))
            self._img_data = rgb; h, w, c = rgb.shape
            return QImage(rgb.data, w, h, w * 3, QImage.Format_RGB888).copy()
        except Exception: return None

    def _draw_crop_indicator(self):
        fx, fy = self._fp; half = self._cs // 2
        h, w = self._pix.height(), self._pix.width()
        x1, y1 = max(0, fx - half), max(0, fy - half)
        x2, y2 = min(w, fx + half), min(h, fy + half)
        pen = QPen(QColor("#00ed64"), 2); pen.setStyle(Qt.DashLine)
        self._scene.addRect(x1, y1, x2 - x1, y2 - y1, pen)

    def _update_zoom_btns(self):
        if self._mode == "fit":
            self._btn_fit.setText("✓ 整图")
            self._btn_crop.setText("裁切处")
        else:
            self._btn_fit.setText("整图")
            self._btn_crop.setText("✓ 裁切处")

    def _zoom(self, mode):
        self._mode = mode
        if mode == "fit":
            self.view.fitInView(self._scene.sceneRect(), Qt.KeepAspectRatio)
        else:
            fx, fy = self._fp; half = max(self._cs // 2, 200)
            h, w = self._pix.height(), self._pix.width()
            rect = QRectF(max(0, fx - half), max(0, fy - half),
                         min(w, fx + half) - max(0, fx - half),
                         min(h, fy + half) - max(0, fy - half))
            self.view.fitInView(rect, Qt.KeepAspectRatio)
        self._update_zoom_btns()


# ═══════════════════════════════════════════════════════════════════════
# 排名卡片
# ═══════════════════════════════════════════════════════════════════════

class RankingCard(CardWidget):
    clicked = pyqtSignal(int)
    orderChanged = pyqtSignal()

    def __init__(self, idx, result, thumb_px, results_ref, parent=None, use_full_thumb=False):
        super().__init__(parent)
        self.idx = idx
        self.result = result
        self.results_ref = results_ref
        self._drag_start = None

        self.setAcceptDrops(True)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._on_context_menu)
        self.setFixedSize(thumb_px + 20, thumb_px + 128)

        view = QVBoxLayout(self)
        view.setContentsMargins(6, 8, 6, 10)
        view.setSpacing(4)

        colors = {0: "#00ed64", 1: "#a8b3bc", 2: "#cd7f32"}
        rank = SubtitleLabel(f"#{idx + 1}")
        rank.setStyleSheet(f"color: {colors.get(idx, '#88889a')};")
        view.addWidget(rank)

        rt = result.get('region')
        path = result.get('path', '')
        file_missing = not os.path.exists(path) if path else False

        if use_full_thumb and not file_missing and not result.get('error'):
            try:
                arr = _load_thumb_fast(path, thumb_px, result)
                if arr is not None and arr.size > 0:
                    self._arr = arr
                else:
                    self._arr = np.zeros((thumb_px, thumb_px, 3), dtype=np.uint8)
            except Exception:
                self._arr = np.zeros((thumb_px, thumb_px, 3), dtype=np.uint8)
        elif rt is not None:
            self._arr = np.array(PILImage.fromarray(rt).resize((thumb_px, thumb_px), PILImage.Resampling.NEAREST))
        else:
            self._arr = np.zeros((thumb_px, thumb_px, 3), dtype=np.uint8)

        self._img_lbl = QLabel()
        self._img_lbl.setFixedSize(thumb_px, thumb_px)
        self._img_lbl.setScaledContents(True)
        self._img_lbl.setStyleSheet("border-radius: 6px;")

        if result.get('error'):
            self._img_lbl.setText("❌\n加载失败")
            self._img_lbl.setAlignment(Qt.AlignCenter)
            self._img_lbl.setStyleSheet("border-radius: 6px; background: #2a0a0a; color: #e63946; font-size: 12px;")
        elif file_missing:
            self._img_lbl.setText("📁\n文件已移动")
            self._img_lbl.setAlignment(Qt.AlignCenter)
            self._img_lbl.setStyleSheet("border-radius: 6px; background: #1a1a1e; color: #666; font-size: 12px;")
        else:
            h, w, c = self._arr.shape
            pix = QPixmap.fromImage(QImage(self._arr.data, w, h, w * 3, QImage.Format_RGB888).copy())
            self._img_lbl.setPixmap(pix)
        view.addWidget(self._img_lbl, alignment=Qt.AlignCenter)

        name = BodyLabel(result['name'])
        name.setWordWrap(True)
        name.setMaximumHeight(34)
        view.addWidget(name)

        if result.get('error'):
            score = StrongBodyLabel("加载失败")
            score.setStyleSheet("color: #e63946;")
        else:
            score = StrongBodyLabel(f"清晰度 {result['sharpness']:.1f}")
            score.setStyleSheet("color: #00ed64;")
        view.addWidget(score)

        ei = result.get('exif_info', {})
        fp = result['focus_point']
        loc = ei.get('FocusLocation', '')
        exif_success = result.get('exif_success', False)
        if loc and isinstance(loc, str) and len(loc.strip().split()) >= 4:
            parts = loc.strip().split()
            ls = f"焦点 EXIF ({parts[2]},{parts[3]})"
        elif ei.get('AFAreaXPosition') or ei.get('AFAreaYPosition'):
            ls = f"焦点 EXIF ({fp[0]},{fp[1]})"
        elif ei.get('FocusPosition'):
            ls = f"焦点 EXIF ({fp[0]},{fp[1]})"
        elif exif_success:
            ls = f"EXIF ({fp[0]},{fp[1]})"
        elif ei.get('AFPointsInFocus'):
            afp = str(ei['AFPointsInFocus'])
            ls = f"网格 ({fp[0]},{fp[1]})"
        else:
            ls = f"⚠ EXIF失败 ({fp[0]},{fp[1]})"
        fl = CaptionLabel(ls)
        view.addWidget(fl)

        # EXIF 拍摄参数（光圈/快门/ISO）
        self._exif_lbl = None
        if RankingPage._show_exif:
            parts = []
            fno = ei.get('FNumber')
            if fno: parts.append(f"F{fno}")
            et = ei.get('ExposureTime')
            if et:
                try:
                    val = float(str(et).split()[0])
                    if val >= 1: parts.append(f"{val}s")
                    else: parts.append(f"1/{int(1/val)}")
                except: parts.append(f"{et}s")
            iso = ei.get('ISO')
            if iso: parts.append(f"ISO{iso}")
            fl2 = ei.get('FocalLength')
            if fl2:
                try: parts.append(f"{int(float(str(fl2).split()[0]))}mm")
                except: parts.append(f"{fl2}")
            if parts:
                self._exif_lbl = CaptionLabel('  '.join(parts))
                view.addWidget(self._exif_lbl)

        # 拖拽指示器 (竖线)
        self.drop_indicator = QFrame(self)
        self.drop_indicator.setFrameShape(QFrame.VLine)
        self.drop_indicator.setStyleSheet("background: #00ed64; border: none;")
        self.drop_indicator.setFixedWidth(3)
        self.drop_indicator.hide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.drop_indicator.setGeometry(0, 0, 3, self.height())

    def _show_indicator(self, on_left=True):
        if on_left:
            self.drop_indicator.setGeometry(0, 0, 3, self.height())
        else:
            self.drop_indicator.setGeometry(self.width() - 3, 0, 3, self.height())
        self.drop_indicator.show()

    def _hide_indicator(self):
        self.drop_indicator.hide()

    def _on_context_menu(self, pos):
        menu = RoundMenu(parent=self)
        path = self.result.get('path', '')
        if path:
            a1 = Action(FI.FOLDER, "在资源管理器中定位")
            a1.triggered.connect(lambda: self._open_in_explorer(path))
            menu.addAction(a1)
            a2 = Action(FI.REMOVE, "移出此组")
            a2.triggered.connect(self._remove_from_group)
            menu.addAction(a2)
            menu.addSeparator()
            a3 = Action(FI.DELETE, "删除此照片")
            a3.triggered.connect(lambda: self._delete_this(path))
            menu.addAction(a3)
        menu.exec_(self.mapToGlobal(pos))

    def _open_in_explorer(self, path):
        import subprocess
        subprocess.Popen(['explorer', '/select,', os.path.normpath(path)])

    def _remove_from_group(self):
        path = self.result.get('path', '')
        self.results_ref.remove(self.result)
        if path:
            # 沿父级链找到 RankingPage，发射 fileRemoved 信号
            p = self.parent()
            while p and not hasattr(p, 'fileRemoved'):
                p = p.parent()
            if p and hasattr(p, 'fileRemoved'):
                p.fileRemoved.emit(path)
        QTimer.singleShot(0, self.orderChanged.emit)

    def _delete_this(self, path):
        if not os.path.exists(path):
            InfoBar.warning("提示", "文件已不存在", duration=2000, parent=self.window())
            return
        trash_dir = os.path.join(os.path.dirname(path), "待删除")
        os.makedirs(trash_dir, exist_ok=True)
        dst = os.path.join(trash_dir, os.path.basename(path))
        if os.path.exists(dst):
            base, ext = os.path.splitext(os.path.basename(path))
            dst = os.path.join(trash_dir, f"{base}_1{ext}")
        shutil.move(path, dst)
        self.results_ref.remove(self.result)
        QTimer.singleShot(0, self.orderChanged.emit)
        QTimer.singleShot(100, lambda: InfoBar.success(
            "已删除", f"已移至待删除: {os.path.basename(path)}",
            duration=2000, parent=self.window()))

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag_start = event.pos()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.LeftButton and self._drag_start is not None:
            if (event.pos() - self._drag_start).manhattanLength() > 10:
                drag = QDrag(self)
                mime = QMimeData()
                mime.setText(str(self.idx))
                drag.setMimeData(mime)

                grab = self.grab().scaled(
                    int(self.width() * 0.8), int(self.height() * 0.8),
                    Qt.KeepAspectRatio, Qt.SmoothTransformation
                )
                drag.setPixmap(grab)
                drag.setHotSpot(QPoint(grab.width() // 2, grab.height() // 2))

                self._drag_start = None
                drag.exec_(Qt.MoveAction)

    def dragEnterEvent(self, event):
        if event.mimeData().hasText():
            try:
                src_idx = int(event.mimeData().text())
            except ValueError:
                return
            if src_idx != self.idx:
                event.acceptProposedAction()
                pos = event.pos().x()
                self._show_indicator(on_left=(pos < self.width() / 2))
            else:
                event.ignore()

    def dragMoveEvent(self, event):
        if event.mimeData().hasText():
            try:
                src_idx = int(event.mimeData().text())
            except ValueError:
                return
            if src_idx != self.idx:
                event.acceptProposedAction()
                pos = event.pos().x()
                self._show_indicator(on_left=(pos < self.width() / 2))
            else:
                event.ignore()

    def dragLeaveEvent(self, event):
        self._hide_indicator()

    def dropEvent(self, event):
        self._hide_indicator()
        if not event.mimeData().hasText():
            return
        try:
            src_idx = int(event.mimeData().text())
        except ValueError:
            return
        dst_idx = self.idx

        if src_idx == dst_idx:
            return

        pos = event.pos().x()
        insert_before = pos < self.width() / 2

        if insert_before:
            target_idx = dst_idx
        else:
            target_idx = dst_idx + 1

        if src_idx < target_idx:
            target_idx -= 1

        results = self.results_ref
        if 0 <= src_idx < len(results) and 0 <= target_idx <= len(results):
            item = results.pop(src_idx)
            results.insert(target_idx, item)
            self.orderChanged.emit()

        event.acceptProposedAction()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self._drag_start is not None:
            if (event.pos() - self._drag_start).manhattanLength() <= 5:
                self.clicked.emit(self.idx)
        self._drag_start = None


# ═══════════════════════════════════════════════════════════════════════
# 排名页面
# ═══════════════════════════════════════════════════════════════════════

class RankingPage(QFrame):
    backRequested = pyqtSignal()
    keepRequested = pyqtSignal()
    reprocessRequested = pyqtSignal()
    clearRequested = pyqtSignal()
    addPhotosRequested = pyqtSignal()
    filesDropped = pyqtSignal(list)
    fileRemoved = pyqtSignal(str)
    _user_cols = 0  # 0=auto, >0=用户手动设置的全局列数
    _wheel_accum = 0  # 滚轮累积量，用于平滑步进
    _thumb_mode = 0  # 0=裁切, 1=原图, 2=原图+裁切（全部历史原图，排名裁切）
    _show_exif = False  # 是否显示 EXIF 拍摄参数

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("RankingPage")
        self.setAcceptDrops(True)
        self.results = []; self._thumb_px = 280
        self._cards = []
        self._cols = RankingPage._user_cols or 3
        self._setup_ui()

    def _setup_ui(self):

        layout = QVBoxLayout(self); layout.setContentsMargins(24, 16, 24, 16); layout.setSpacing(12)
        bar = QHBoxLayout(); bar.setSpacing(8)
        self.top_lbl = TitleLabel("排名")
        bar.addWidget(self.top_lbl); bar.addStretch()

        self.exif_btn = TogglePushButton("EXIF")
        self.exif_btn.setChecked(RankingPage._show_exif)
        self.exif_btn.clicked.connect(self._toggle_exif)
        bar.addWidget(self.exif_btn)
        self.add_photos_btn = PushButton("追加照片");self.add_photos_btn.setIcon(FI.ADD.icon())
        self.add_photos_btn.clicked.connect(self.addPhotosRequested.emit)
        bar.addWidget(self.add_photos_btn)
        self.reprocess_btn = PushButton("重新框选"); self.reprocess_btn.setIcon(FI.SYNC.icon())
        self.reprocess_btn.clicked.connect(self.reprocessRequested.emit)
        bar.addWidget(self.reprocess_btn)
        self.clear_btn = PushButton("清除此组图"); self.clear_btn.setIcon(FI.DELETE.icon())
        self.clear_btn.clicked.connect(self.clearRequested.emit)
        bar.addWidget(self.clear_btn)
        self.keep_btn = PrimaryPushButton("仅保留最清晰")
        self.keep_btn.setFixedHeight(36)
        self.keep_btn.clicked.connect(self.keepRequested.emit)
        bar.addWidget(self.keep_btn)

        layout.addLayout(bar)
        hint = CaptionLabel("拖拽卡片排序 · 点击图片预览 · Ctrl+滚轮切列数"); layout.addWidget(hint)
        self.scroll = ScrollArea(); self.scroll.setWidgetResizable(True)
        self.scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")
        self.grid_widget = QWidget()
        self.grid_widget.setStyleSheet("background: transparent;")
        self.grid_layout = QGridLayout(self.grid_widget); self.grid_layout.setSpacing(12)
        self.grid_layout.setContentsMargins(0, 0, 0, 0); self.grid_layout.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.scroll.setWidget(self.grid_widget); layout.addWidget(self.scroll)
        # 拦截滚轮事件，防止 ScrollArea 上下滚动
        self.scroll.viewport().installEventFilter(self)

    def show_processing(self):
        self.results = []
        for c in self._cards: c.setParent(None)
        self._cards.clear()
        while self.grid_layout.count():
            item = self.grid_layout.takeAt(0)
            if item.widget(): item.widget().setParent(None)
        self.top_lbl.setText("排名 · 处理中...")

    def set_results(self, results):
        self.results = results; self._cols = self._auto_cols(); self._build_grid()
        self._update_keep_btn()

    def _toggle_exif(self, checked):
        RankingPage._show_exif = checked
        if self.results:
            self._build_grid()

    def _update_keep_btn(self):
        b = getattr(self, 'batch', None)
        kept = getattr(b, 'kept', False)
        if kept:
            self.keep_btn.setText("撤销删除")
            self.keep_btn.setEnabled(True)
        else:
            self.keep_btn.setText("仅保留最清晰")
            self.keep_btn.setEnabled(True)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        files = [u.toLocalFile() for u in event.mimeData().urls()
                 if u.toLocalFile().lower().endswith(('.jpg', '.jpeg', '.png', '.arw', '.cr2', '.nef', '.raf', '.dng'))]
        if files:
            self.filesDropped.emit(files)

    def showEvent(self, event):
        super().showEvent(event)
        self.exif_btn.setChecked(RankingPage._show_exif)
        # 按需加载该批次的完整结果
        if not self.results and self.batch and self.batch.status == "done":
            load_batch_results(self.batch)
            self.set_results(self.batch.results)
            self._last_exif_state = RankingPage._show_exif
            return
        if self.results:
            new_cols = self._auto_cols()
            old_showing = getattr(self, '_last_exif_state', None)
            if new_cols != self._cols or old_showing != RankingPage._show_exif:
                self._cols = new_cols
                self._last_exif_state = RankingPage._show_exif
                self._build_grid()

    def _auto_cols(self):
        if RankingPage._user_cols > 0:
            return RankingPage._user_cols
        w = self.scroll.viewport().width() if self.scroll.viewport() else 800
        if w < 500: return 1
        if w < 800: return 2
        if w < 1200: return 3
        if w < 1700: return 4
        return 5

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Wheel and event.modifiers() & Qt.ControlModifier:
            event.accept()
            self.wheelEvent(event)
            return True
        return super().eventFilter(obj, event)

    def _build_grid(self):
        if not self.results: return
        n = len(self.results); cols = self._cols
        for c in self._cards: c.setParent(None)
        self._cards.clear()
        while self.grid_layout.count():
            item = self.grid_layout.takeAt(0)
            if item.widget(): item.widget().setParent(None)
        bw = max(300, self.scroll.viewport().width() if self.scroll.viewport() else 800)
        self._thumb_px = max(140, (bw - (cols - 1) * 12) // cols - 36)
        r0 = self.results[0]; self.top_lbl.setText(f"排名 · {n} 张 · 冠军: {r0['name']}")
        for idx, r in enumerate(self.results):
            card = RankingCard(idx, r, self._thumb_px, self.results, use_full_thumb=RankingPage._thumb_mode == 1)
            card.clicked.connect(self._on_preview); card.orderChanged.connect(self._build_grid)
            self._cards.append(card); self.grid_layout.addWidget(card, idx // cols, idx % cols)

    def _on_preview(self, idx):
        r = self.results[idx]; FullPreviewDialog(r['path'], r['focus_point'], r.get('crop_size', 600), self).exec_()

    def wheelEvent(self, event):
        if event.modifiers() & Qt.ControlModifier:
            if RankingPage._user_cols <= 0:
                RankingPage._user_cols = self._cols

            # 使用累积量平滑缩放，滚动约 3 格才切换 1 列
            RankingPage._wheel_accum += event.angleDelta().y()
            if abs(RankingPage._wheel_accum) >= 360:
                delta = -1 if RankingPage._wheel_accum > 0 else 1
                RankingPage._user_cols = max(1, min(10, RankingPage._user_cols + delta))
                RankingPage._wheel_accum = 0
                self._cols = RankingPage._user_cols
                self._build_grid()
        # 普通滚轮不触发滚动（已由 eventFilter 拦截）

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self.results or RankingPage._user_cols > 0:
            return
        new_cols = self._auto_cols()
        if new_cols != self._cols:
            self._cols = new_cols
            self._build_grid()


# ═══════════════════════════════════════════════════════════════════════
# 主页（Dashboard）
# ═══════════════════════════════════════════════════════════════════════

class DashboardPage(QFrame):
    processRequested = pyqtSignal(list)
    folderSelected = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("DashboardPage")
        self._crop_size = 600; self._manual = False
        self._setup_ui()

    def _setup_ui(self):
        layout = QVBoxLayout(self); layout.setAlignment(Qt.AlignCenter); layout.setSpacing(0)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addStretch()  # 顶部弹簧

        # 统一卡片容器
        self._main_card = CardWidget()
        card = self._main_card
        cl = QVBoxLayout(card); cl.setSpacing(16); cl.setContentsMargins(36, 28, 36, 24)
        card.setMinimumWidth(400); card.setMinimumHeight(300)

        cl.addWidget(TitleLabel("SharpnessPicker"), alignment=Qt.AlignCenter)
        cl.addWidget(BodyLabel("从多张相似照片中自动挑选最清晰的一张"), alignment=Qt.AlignCenter)

        # 拖拽区（唯一天空变化的区域）
        self.drop = CardWidget(); self.drop.setAcceptDrops(True)
        self.drop.setMinimumHeight(140)
        dl = QVBoxLayout(self.drop); dl.setAlignment(Qt.AlignCenter); dl.setSpacing(8)
        self._drop_icon = BodyLabel("📷")
        self._drop_icon.setStyleSheet("font-size: 56px;")

        dl.addWidget(self._drop_icon, alignment=Qt.AlignCenter)
        dl.addWidget(BodyLabel("拖拽照片或点击下方按钮"), alignment=Qt.AlignCenter)
        self.drop.dragEnterEvent = lambda e: e.acceptProposedAction() if e.mimeData().hasUrls() else None
        self.drop.dropEvent = lambda e: self._drop(e)
        cl.addWidget(self.drop, 1)  # stretch=1 使拖拽区随卡片高度变化

        # 裁切 + 对焦
        cr = QHBoxLayout(); cr.setSpacing(16)
        cr.addWidget(BodyLabel("裁切区域"))
        self.crop_slider = Slider(Qt.Horizontal); self.crop_slider.setRange(50, 2000); self.crop_slider.setValue(600)
        self.crop_slider.valueChanged.connect(lambda v: (
            setattr(self, '_crop_size', v), self.crop_lbl.setText(f"{v}×{v}")))
        cr.addWidget(self.crop_slider); self.crop_lbl = BodyLabel("600×600"); self.crop_lbl.setFixedWidth(80); cr.addWidget(self.crop_lbl)
        cl.addLayout(cr)
        mr = QHBoxLayout(); mr.setSpacing(12)
        mr.addWidget(BodyLabel("对焦点检测"))
        self.focus_combo = ComboBox()
        self.focus_combo.addItems(["自动检测（推荐）", "手动框选"])
        self.focus_combo.setMinimumWidth(180)
        self.focus_combo.currentIndexChanged.connect(lambda i: setattr(self, '_manual', i == 1))
        mr.addWidget(self.focus_combo); mr.addStretch(); cl.addLayout(mr)

        # 按钮
        br = QHBoxLayout(); br.setAlignment(Qt.AlignCenter); br.setSpacing(16)
        self.select_btn = PrimaryPushButton("📁 选择照片文件"); self.select_btn.setMinimumWidth(200)
        self.select_btn.clicked.connect(self._select); br.addWidget(self.select_btn)
        self.folder_btn = PushButton("📂 自动扫描相似照片")
        self.folder_btn.clicked.connect(self._select_folder); br.addWidget(self.folder_btn)
        self.cancel_btn = PushButton("取消处理"); self.cancel_btn.setIcon(FI.CANCEL.icon()); self.cancel_btn.setVisible(False); self.cancel_btn.setMinimumWidth(140)
        br.addWidget(self.cancel_btn); cl.addLayout(br)

        # 进度
        self.progress = ProgressBar(); self.progress.setVisible(False)
        cl.addWidget(self.progress)
        self.progress_lbl = BodyLabel(""); self.progress_lbl.setVisible(False); self.progress_lbl.setAlignment(Qt.AlignCenter)
        cl.addWidget(self.progress_lbl)
        self.scanning_lbl = BodyLabel(""); self.scanning_lbl.setVisible(False); self.scanning_lbl.setAlignment(Qt.AlignCenter)
        self.scanning_lbl.setStyleSheet("color: #88889a;")
        cl.addWidget(self.scanning_lbl)

        layout.addWidget(card, alignment=Qt.AlignCenter)
        layout.addSpacing(8)
        from PyQt5.QtWidgets import QGraphicsOpacityEffect  # 放在文件顶部导入区

        fmt = CaptionLabel("支持 JPG · PNG · ARW · CR2 · NEF · RAF · DNG 格式")
        fmt.setStyleSheet("color: #88889a;")  # 灰色，不用 alpha
        opacity_effect = QGraphicsOpacityEffect()
        opacity_effect.setOpacity(0.4)  # 40% 不透明
        fmt.setGraphicsEffect(opacity_effect)
        layout.addWidget(fmt, alignment=Qt.AlignCenter)
        layout.addStretch()  # 底部弹簧

    def showEvent(self, event):
        super().showEvent(event)
        # 强制在显示时触发布局刷新，解决启动时图标没有变大的问题
        QTimer.singleShot(0, lambda: self.resizeEvent(None))

    def resizeEvent(self, event):
        if event:
            super().resizeEvent(event)
        w = max(400, int(self.width() * 0.6))
        h = max(300, int(self.width() * 0.42))
        self._main_card.setFixedWidth(w)
        self._main_card.setMinimumHeight(h)
        self.drop.setMinimumHeight(max(120, int(h * 0.35)))
        self._drop_icon.setStyleSheet(f"font-size: {max(40, int(h * 0.18))}px;")

    def _drop(self, e):
        files = [u.toLocalFile() for u in e.mimeData().urls()
                 if u.toLocalFile().lower().endswith(('.jpg', '.jpeg', '.png', '.arw', '.cr2', '.nef', '.raf', '.dng'))]
        if files: self.processRequested.emit(files)

    def _select(self):
        files, _ = QFileDialog.getOpenFileNames(self, "选择照片", "",
            "所有支持格式 (*.jpg *.jpeg *.png *.arw *.cr2 *.nef *.raf *.dng);;JPEG (*.jpg *.jpeg);;PNG (*.png);;RAW (*.arw *.cr2 *.nef *.raf *.dng);;所有文件 (*.*)")
        if files: self.processRequested.emit(files)

    def _select_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "选择包含照片的文件夹")
        if folder:
            self.folderSelected.emit(folder)

    def set_processing(self, active):
        self.select_btn.setVisible(not active); self.cancel_btn.setVisible(active)
        self.folder_btn.setVisible(not active)
        self.progress.setVisible(active); self.progress_lbl.setVisible(active)
        if active:
            self.cancel_btn.setEnabled(True); self.cancel_btn.setText("取消处理")
        else:
            self.progress.setValue(0); self.progress_lbl.setText("")

    def set_progress(self, cur, tot, fn):
        self.progress.setValue(int(cur / tot * 100))
        self.progress_lbl.setText(f"处理中: {fn if len(fn) <= 40 else fn[:37] + '...'}")

    @property
    def crop_size(self): return self._crop_size
    @property
    def manual(self): return self._manual


# ═══════════════════════════════════════════════════════════════════════
# 全部批次页面
# ═══════════════════════════════════════════════════════════════════════

class AllBatchesPage(QFrame):
    batchSelected = pyqtSignal(str)
    keepAllRequested = pyqtSignal()
    clearAllRequested = pyqtSignal()
    mergeRequested = pyqtSignal(list)

    def __init__(self, batch_manager, parent=None):
        super().__init__(parent)
        self.setObjectName("AllBatchesPage")
        self._bm = batch_manager
        self._card_w = 180
        self._user_cols = 0  # 0=auto
        self._rebuild_timer = None
        layout = QVBoxLayout(self); layout.setContentsMargins(24, 16, 24, 16); layout.setSpacing(12)

        # 标题栏 + 按钮
        bar = QHBoxLayout()
        _tl = TitleLabel("全部历史")
        bar.addWidget(_tl)
        bar.addStretch()

        self._merge_btn = TogglePushButton("合并组"); self._merge_btn.setIcon(FI.CHECKBOX.icon())
        self._merge_btn._set_text = self._merge_btn.setText
        def _set_text_with_icon(t):
            self._merge_btn._set_text(t)
            if t == "合并组":
                self._merge_btn.setIcon(FI.CHECKBOX.icon())
            else:
                self._merge_btn.setIcon(QIcon())
        self._merge_btn.setText = _set_text_with_icon
        self._merge_btn.clicked.connect(self._toggle_merge_mode)
        bar.addWidget(self._merge_btn)
        self._clear_btn = PushButton("清除所有历史"); self._clear_btn.setIcon(FI.DELETE.icon())
        self._clear_btn.clicked.connect(self.clearAllRequested.emit)
        bar.addWidget(self._clear_btn)
        self._keep_all_btn = PrimaryPushButton("全部仅保留最清晰")
        self._keep_all_btn.clicked.connect(self.keepAllRequested.emit)
        bar.addWidget(self._keep_all_btn)

        layout.addLayout(bar)
        self._merge_mode = False
        self._selected = set()

        self.scroll = ScrollArea(); self.scroll.setWidgetResizable(True)
        self.scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")
        self._container = QWidget()
        self._container.setStyleSheet("background: transparent;")
        self._grid = QGridLayout(self._container)
        self._grid.setSpacing(12); self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self._empty_lbl = CaptionLabel("暂无处理历史，拖入照片开始使用")
        self._empty_lbl.setAlignment(Qt.AlignCenter)
        self._grid.addWidget(self._empty_lbl, 0, 0)
        self.scroll.setWidget(self._container); layout.addWidget(self.scroll)
        # 拦截 scrollarea 的滚轮，支持 Ctrl+滚轮切列数
        self.scroll.viewport().installEventFilter(self)

    def _auto_cols(self):
        if self._user_cols > 0:
            return self._user_cols
        w = self.scroll.viewport().width() if self.scroll.viewport() else 800
        if w < 250: return 1
        return max(1, (w + 12) // (self._card_w + 12))
    def _set_cols(self, n):
        self._user_cols = max(1, min(10, n))

    def _thumb(self, batch, size):
        thumb = QLabel(); thumb.setFixedSize(size, size); thumb.setScaledContents(True)
        thumb.setAlignment(Qt.AlignCenter)
        # 完整原图缩略图模式：用冠军照片的完整原图缩略图
        mode = RankingPage._thumb_mode
        if mode >= 1 and batch.status == "done":
            # 原图模式：获取首张照片路径
            path = None
            if batch.results:
                path = batch.results[0].get('path', '')
            else:
                # 从批次文件懒加载首张路径
                try:
                    bfile = os.path.join(_batches_dir(), f"b_{batch.id}.json")
                    with open(bfile, 'r', encoding='utf-8') as f:
                        bdata = json.load(f)
                    if bdata.get('results'):
                        path = bdata['results'][0].get('path', '')
                except Exception:
                    pass
            if path and os.path.exists(path):
                arr = _load_thumb_fast(path, size, batch.results[0] if batch.results else None)
                if arr is not None and arr.size > 0:
                    h, w, c = arr.shape
                    pix = QPixmap.fromImage(QImage(arr.data, w, h, w * 3, QImage.Format_RGB888).copy())
                    thumb.setPixmap(pix)
                    thumb.setStyleSheet("border-radius: 8px;")
                    return thumb
        if batch.thumbnail is not None:
            thumb.setPixmap(batch.thumbnail)
            thumb.setStyleSheet("border-radius: 8px;")
            return thumb
        colors = {"done": "#0a2a0a", "processing": "#2a2a0a", "error": "#2a0a0a", "pending": "#1a1a1e"}
        icons = {"done": "✅", "processing": "🔄", "error": "❌", "pending": "⏳"}
        thumb.setText(icons.get(batch.status, "📷"))
        thumb.setStyleSheet(f"background: {colors.get(batch.status, '#1a1a1e')}; border-radius: 8px; font-size: 32px;")
        return thumb

    def _toggle_merge_mode(self):
        # TogglePushButton 每次点击都会自动切换 checked 状态，
        # 所以第二次点击（确认）时 isChecked() 已经是 False
        if not self._merge_btn.isChecked():
            if self._merge_mode and len(self._selected) >= 2:
                # 确认合并
                self.mergeRequested.emit(list(self._selected))
                self._merge_mode = False
                self._selected.clear()
                self._merge_btn.setText("合并组")
                self.refresh()
                return
            # 取消选择
            self._merge_mode = False
            self._selected.clear()
            self._merge_btn.setText("合并组")
            self.refresh()
            return
        if len(self._bm.all_batches()) < 2:
            self._merge_btn.setChecked(False)
            InfoBar.warning("提示", "至少需要 2 个批次才能合并", duration=2000, parent=self)
            return
        # 进入选择模式
        self._merge_mode = True
        self._selected.clear()
        self._merge_btn.setText("请多选照片")

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Wheel and event.modifiers() & Qt.ControlModifier:
            event.accept()
            self.wheelEvent(event)
            return True
        return super().eventFilter(obj, event)

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self.refresh)

    def refresh(self):
        while self._grid.count():
            item = self._grid.takeAt(0)
            w = item.widget()
            if w and w is not self._empty_lbl:
                w.deleteLater()
        batches = self._bm.all_batches()
        self._empty_lbl.setVisible(len(batches) == 0)
        if not batches:
            self._grid.addWidget(self._empty_lbl, 0, 0)
            return
        cols = self._auto_cols()
        if self._user_cols > 0:
            vw = self.scroll.viewport().width() if self.scroll.viewport() else 800
            self._card_w = max(140, (vw - (cols - 1) * 12 - 24) // cols)
        thumb_s = max(80, self._card_w - 40)
        for i, b in enumerate(batches):
            card = CardWidget(); card.setFixedSize(self._card_w, self._card_w + 54)
            cv = QVBoxLayout(card); cv.setContentsMargins(18, 18, 18, 8); cv.setSpacing(4)
            icons = {"done": "✅", "processing": "🔄", "error": "❌", "pending": "⏳"}
            cv.addWidget(self._thumb(b, thumb_s), alignment=Qt.AlignCenter)
            cv.addWidget(StrongBodyLabel(f"{icons.get(b.status, '📷')} {b.name}"))
            cv.addWidget(CaptionLabel(f"{len(b.files)} 张 · {time.strftime('%H:%M', time.localtime(b.timestamp))}"))
            if b.status == "done" and b.results:
                cv.addWidget(CaptionLabel(f"冠军: {b.results[0]['name'][:20]}"))
            elif b.status == "done" and getattr(b, 'champion', ''):
                cv.addWidget(CaptionLabel(f"冠军: {b.champion[:20]}"))
            elif b.status == "error":
                cv.addWidget(CaptionLabel(b.error_msg[:40]))
            def _on_card_click(e, bid=b.id, card=card):
                if self._merge_mode:
                    if bid in self._selected:
                        self._selected.discard(bid)
                        card.setStyleSheet("")
                    else:
                        self._selected.add(bid)
                        card.setStyleSheet("CardWidget { border: 2px solid #00ed64; }")
                    self._merge_btn.setText(f"确认合并 ({len(self._selected)}组)" if self._selected else "请多选照片")
                elif self._bm.get(bid) is not None:
                    self.batchSelected.emit(bid)
            card.mousePressEvent = _on_card_click
            card.mouseReleaseEvent = lambda e: None  # 阻止 CardWidget.clicked(int) 签名不匹配崩溃
            self._grid.addWidget(card, i // cols, i % cols)

    def wheelEvent(self, event):
        if event.modifiers() & Qt.ControlModifier:
            delta = -1 if event.angleDelta().y() > 0 else 1  # 滚轮上=放大(列数减), 下=缩小(列数加)
            if self._user_cols <= 0:
                self._user_cols = self._auto_cols()
            self._user_cols = max(1, min(10, self._user_cols + delta))
            self.refresh()
        else:
            super().wheelEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._rebuild_timer is not None:
            self.killTimer(self._rebuild_timer)
        self._rebuild_timer = self.startTimer(150)

    def timerEvent(self, event):
        if self._rebuild_timer is not None:
            self.killTimer(self._rebuild_timer)
            self._rebuild_timer = None
        self.refresh()


# ═══════════════════════════════════════════════════════════════════════
# 主窗口
# ═══════════════════════════════════════════════════════════════════════

class MainWindow(MSFluentWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("SharpnessPicker")
        self.resize(1100, 760); self.setMinimumSize(700, 500)
        self.setAcceptDrops(True)
        self.is_mica_enabled = True
        self.setMicaEffectEnabled(True)
        # 移除强制样式，依靠 MSFluentWindow 的原生主题支持
        self.stackedWidget.setStyleSheet("background: transparent;")
        icon_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icon", "SharpnessPicker.ico")
        if os.path.exists(icon_path):
            self.setWindowIcon(QIcon(icon_path))

        self._bm = BatchManager()
        self._batch_pages = {}  # batch_id -> RankingPage
        self._current_batch_id = None

        self._setup_navigation()
        self._setup_pages()
        self.navigationInterface.setCurrentItem(self.dashboard_page.objectName())

    def _setup_navigation(self):
        nav = self.navigationInterface

        # TOP: Dashboard + All Batches
        self.dashboard_page = QFrame(); self.dashboard_page.setObjectName("dashboard")
        self.addSubInterface(self.dashboard_page, FI.HOME, "快速开始", position=NavigationItemPosition.TOP)

        self.all_batches_page = AllBatchesPage(self._bm)
        self.all_batches_page.setObjectName("allBatches")
        self.addSubInterface(self.all_batches_page, FI.FOLDER, "全部历史", position=NavigationItemPosition.TOP)
        self.all_batches_page.batchSelected.connect(self._on_batch_selected)
        self.all_batches_page.keepAllRequested.connect(self._on_keep_all_batches)
        self.all_batches_page.clearAllRequested.connect(self._on_clear_all_batches)
        self.all_batches_page.mergeRequested.connect(self._on_merge_batches)

        # BOTTOM: Settings, About, Help
        self.settings_page = QFrame(); self.settings_page.setObjectName("settings")
        self.addSubInterface(self.settings_page, FI.SETTING, "设置", position=NavigationItemPosition.BOTTOM)

        self.help_page = QFrame(); self.help_page.setObjectName("help")
        self.addSubInterface(self.help_page, FI.HELP, "帮助", position=NavigationItemPosition.BOTTOM)

        self.about_page = QFrame(); self.about_page.setObjectName("about")
        self.addSubInterface(self.about_page, FI.INFO, "关于", position=NavigationItemPosition.BOTTOM)

    def _setup_pages(self):
        # Dashboard
        dash = DashboardPage()
        dash.processRequested.connect(self._on_new_batch)
        dash.folderSelected.connect(self._on_folder_selected)
        dash.cancel_btn.clicked.connect(self._on_cancel_current)
        dash_layout = QVBoxLayout(self.dashboard_page); dash_layout.setContentsMargins(0, 0, 0, 0)
        dash_layout.addWidget(dash)
        self._dash = dash
        # All Batches page will refresh when shown
        # Settings page - 用 ScrollArea 包裹
        settings_scroll = ScrollArea()
        settings_scroll.setWidgetResizable(True)
        settings_scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")
        settings_inner = QWidget()
        settings_inner.setStyleSheet("background: transparent;")
        sl = QVBoxLayout(settings_inner); sl.setContentsMargins(24, 20, 24, 20); sl.setSpacing(16)
        settings_scroll.setWidget(settings_inner)
        
        outer = QVBoxLayout(self.settings_page); outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(settings_scroll)

        _tl = TitleLabel("设置")
        sl.addWidget(_tl)
        sl.addSpacing(4)

        import winsound

        # ── 外观 ──
        themes = ["深色", "浅色", "跟随系统"]
        appearance_group = SettingCardGroup("外观", settings_inner)
        self._theme_card = ComboBoxSettingCard(
            OptionsConfigItem("Appearance", "Theme", "跟随系统", OptionsValidator(themes)),
            FI.BRUSH, "主题模式", "选择深色、浅色或跟随系统", themes, settings_inner)
        self._theme_card.comboBox.setCurrentIndex(2)  # 默认跟随系统
        self._theme_card.comboBox.currentIndexChanged.connect(self._on_theme_changed)
        appearance_group.addSettingCard(self._theme_card)
        self._mica_card = SwitchSettingCard(
            FI.BRUSH, "云母效果", "启用 Windows 11 半透明背景材质",
            ConfigItem("Appearance", "Mica", True), settings_inner)
        self._mica_card.switchButton.setChecked(True)  # 默认开启
        self._mica_card.switchButton.checkedChanged.connect(self._on_mica_toggled)
        appearance_group.addSettingCard(self._mica_card)
        sl.addWidget(appearance_group)

        # ── 处理 ──
        processing_group = SettingCardGroup("处理", settings_inner)
        self._crop_card = RangeSettingCard(
            RangeConfigItem("Processing", "CropSize", 600, RangeValidator(50, 2000)),
            FI.ZOOM, "默认裁切尺寸", "600×600 像素", settings_inner)
        self._crop_card.slider.valueChanged.connect(
            lambda v: self._crop_card.contentLabel.setText(f"{v}×{v} 像素"))
        self._crop_card.slider.valueChanged.connect(
            lambda v: (self._dash.crop_slider.setValue(v),
                       setattr(self._dash, '_crop_size', v),
                       self._dash.crop_lbl.setText(f"{v}×{v}")))
        self._dash.crop_slider.valueChanged.connect(
            lambda v: self._crop_card.slider.setValue(v))
        self._jump_card = SwitchSettingCard(
            FI.SEND, "处理后跳转",
            "图片处理完成后自动跳转到排名界面（关闭则停留在当前页面）",
            ConfigItem("Processing", "JumpToRanking", False), settings_inner)
        processing_group.addSettingCard(self._jump_card)
        focus_opts = ["自动检测（推荐）", "手动框选"]
        self._focus_card = ComboBoxSettingCard(
            OptionsConfigItem("Processing", "FocusMode", "自动检测（推荐）", OptionsValidator(focus_opts)),
            FI.VIEW, "对焦点检测", "自动检测失败时回退到网格搜索；或选择手动框选定位",
            focus_opts, settings_inner)
        self._focus_card.comboBox.currentIndexChanged.connect(
            lambda i: (setattr(self._dash, '_manual', i == 1),
                       self._dash.focus_combo.setCurrentIndex(i)))
        self._dash.focus_combo.currentIndexChanged.connect(
            lambda i: self._focus_card.comboBox.setCurrentIndex(i))
        processing_group.addSettingCard(self._focus_card)
        processing_group.addSettingCard(self._crop_card)
        cpu_max = max(16, os.cpu_count() or 4)
        workers = [str(i) for i in range(1, cpu_max + 1)]
        self._workers_card = ComboBoxSettingCard(
            OptionsConfigItem("Processing", "Workers", "8", OptionsValidator(workers)),
            FI.SPEED_HIGH, "并发任务数", "同时处理的照片数量（越高越快但占内存）",
            workers, settings_inner)
        processing_group.addSettingCard(self._workers_card)
        exif_opts = ["自动网格搜索", "手动框选"]
        self._exif_fail_card = ComboBoxSettingCard(
            OptionsConfigItem("Processing", "ExifFallback", "自动网格搜索", OptionsValidator(exif_opts)),
            FI.SEARCH, "EXIF 提取失败时", "自动用网格搜索定位；或改为手动框选并重新处理",
            exif_opts, settings_inner)
        processing_group.addSettingCard(self._exif_fail_card)
        sl.addWidget(processing_group)

        # ── 分组 ──
        grouping_group = SettingCardGroup("分组", settings_inner)
        self._phash_threshold_card = RangeSettingCard(
            RangeConfigItem("Grouping", "PhashThreshold", 20, RangeValidator(1, 30)),
            FI.SEARCH, "pHash 相似度阈值",
            "自动扫描相似照片时的依据，值越小越严格（1=近乎相同, 30=很宽松）",
            settings_inner)
        grouping_group.addSettingCard(self._phash_threshold_card)
        thumb_opts = ["裁切区域", "完整原图", "原图+裁切（默认）"]
        self._thumb_full_card = ComboBoxSettingCard(
            OptionsConfigItem("Display", "ThumbMode", "原图+裁切（默认）", OptionsValidator(thumb_opts)),
            FI.PHOTO, "缩略图模式",
            "裁切区域 - 对焦裁切区域；完整原图 - 原图（裁切成正方形显示）；原图+裁切 - 全部历史界面为原图，排名界面为裁切",
            thumb_opts, settings_inner)
        grouping_group.addSettingCard(self._thumb_full_card)
        self._recursive_card = SwitchSettingCard(
            FI.FOLDER, "扫描子文件夹",
            "开启后自动扫描相似照片时遍历子文件夹，关闭则仅扫描顶层",
            ConfigItem("Scanning", "Recursive", True), settings_inner)
        grouping_group.addSettingCard(self._recursive_card)
        sl.addWidget(grouping_group)

        # ── 输出 ──
        outputs = ["移到「待删除」文件夹", "移到回收站", "自定义路径..."]
        output_group = SettingCardGroup("输出", settings_inner)
        self._output_card = ComboBoxSettingCard(
            OptionsConfigItem("Output", "Mode", "移到「待删除」文件夹", OptionsValidator(outputs)),
            FI.SAVE, "「仅保留最清晰」行为", "执行时如何处理其他照片", outputs, settings_inner)
        self._output_card.comboBox.currentIndexChanged.connect(self._on_output_changed)
        output_group.addSettingCard(self._output_card)
        self._output_path_row = QHBoxLayout()
        self._output_path_lbl = BodyLabel("自定义路径")
        self._output_path_edit = LineEdit(self)
        self._output_path_edit.setText("未选择")
        self._output_path_edit.setReadOnly(True)
        self._output_path_btn = PushButton("浏览...")
        self._output_path_btn.clicked.connect(self._on_browse_output_path)
        self._output_path_row.addWidget(self._output_path_lbl)
        self._output_path_row.addWidget(self._output_path_edit, 1)
        self._output_path_row.addWidget(self._output_path_btn)
        self._output_path_widget = QWidget()
        self._output_path_widget.setLayout(self._output_path_row)
        self._output_path_widget.setVisible(False)
        sl.addWidget(output_group)
        sl.addWidget(self._output_path_widget)

        # ── 通知 ──
        notify_group = SettingCardGroup("通知", settings_inner)
        self._notify_card = SwitchSettingCard(
            FI.MESSAGE, "任务完成通知", "后台任务处理完毕时播放音效",
            ConfigItem("Notify", "Enabled", False), settings_inner)
        self._notify_card.switchButton.checkedChanged.connect(
            lambda v: QApplication.instance().setProperty('notify_enabled', v))
        notify_group.addSettingCard(self._notify_card)

        # 扫描 audio/notification-sound 目录
        sound_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                 "audio", "notification-sound")
        sound_files = []
        if os.path.isdir(sound_dir):
            for f in sorted(os.listdir(sound_dir)):
                if f.lower().endswith(('.wav', '.mp3', '.flac', '.ogg')):
                    sound_files.append(os.path.join(sound_dir, f))
        sounds = ["系统默认"] + [os.path.splitext(os.path.basename(p))[0] for p in sound_files]
        self._sound_paths = [None] + sound_files  # None = 系统默认

        self._sound_card = ComboBoxSettingCard(
            OptionsConfigItem("Notify", "Sound", "系统默认", OptionsValidator(sounds)),
            FI.VOLUME, "通知音效",
            f"系统默认响声 + {len(sound_files)} 个自定义音效" if sound_files else "将音效文件放入 audio/notification-sound/",
            sounds, settings_inner)
        self._sound_card.comboBox.currentIndexChanged.connect(self._on_sound_changed)
        notify_group.addSettingCard(self._sound_card)
        sl.addWidget(notify_group)

        # ── 存储 ──
        cleanups = ["关闭程序即清空", "保留 24 小时", "手动清空"]
        storage_group = SettingCardGroup("存储", settings_inner)
        self._cleanup_card = ComboBoxSettingCard(
            OptionsConfigItem("Storage", "Cleanup", "关闭程序即清空", OptionsValidator(cleanups)),
            FI.DELETE, "自动清理", "暂存结果的保留策略", cleanups, settings_inner)
        storage_group.addSettingCard(self._cleanup_card)
        sl.addWidget(storage_group)
        sl.addStretch()

        # About page
        
        al = QVBoxLayout(self.about_page); al.setContentsMargins(24, 16, 24, 16); al.setSpacing(12)
        _tl = TitleLabel("关于 SharpnessPicker")
        al.addWidget(_tl)
        al.addWidget(BodyLabel("从多张相似照片中自动挑选最清晰的一张。"))
        al.addWidget(HyperlinkCard(
            "https://github.com/N0mad49/SharpnessPicker",
            "GitHub 仓库", FI.LINK, "查看源代码与更新", parent=self.about_page))
        al.addStretch()

        # Help page — 用 ScrollArea 包裹，小窗口时不裁剪
        help_scroll = ScrollArea()
        help_scroll.setWidgetResizable(True)
        help_scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")
        help_inner = QWidget()
        help_inner.setStyleSheet("background: transparent;")
        hl = QVBoxLayout(help_inner); hl.setContentsMargins(32, 20, 32, 20); hl.setSpacing(12)
        help_scroll.setWidget(help_inner)

        outer_hl = QVBoxLayout(self.help_page); outer_hl.setContentsMargins(0, 0, 0, 0)
        outer_hl.addWidget(help_scroll)

        hl.addWidget(TitleLabel("操作指南"))
        hl.addSpacing(8)

        sections = [
            ("快速上手", [
                "将照片拖入窗口任意界面即可开始处理，无需跳转到特定页面。",
                "支持 JPG · PNG · ARW · CR2 · NEF · RAF · DNG 格式。",
                "点击「自动扫描相似照片」选择文件夹，程序自动按时间和相似度分组，批量处理。",
            ]),
            ("排名界面", [
                "结果按清晰度从高到低排列，最清晰的为冠军。",
                "Ctrl + 滚轮 —— 调整每行卡片列数。",
                "拖拽卡片 —— 手动调整排序，「仅保留最清晰」按此顺序执行（保留第一名）。",
                "点击裁切区域图片 —— 打开全尺寸预览（滚轮缩放，拖拽平移，整图/裁切切换）。",
                "右键卡片 —— 在资源管理器中定位 / 移出此组 / 删除此照片。",
                "EXIF 按钮 —— 切换显示光圈、快门、ISO 等拍摄参数。",
                "「仅保留最清晰」执行后按钮变为「撤销删除」，可一键还原。",
                "追加照片 —— 向当前批次添加新照片（自动去重，只处理新增的）。",
            ]),
            ("对焦点检测", [
                "自动模式通过 ExifTool 读取索尼相机 MakerNote 中的对焦点坐标。",
                "ExifTool 需单独安装并放在系统 PATH 或程序同目录下。",
                "由于不同机型 EXIF 格式存在差异，对焦点检测可能不准确，请自行判断结果是否合理。",
                "对焦点读取失败时自动回退到网格采样法搜索最清晰区域。",
                "可从设置中开启「手动对焦」，由你亲自框选对焦区域。",
            ]),
            ("裁切区域", [
                "默认裁切尺寸 600×600 像素，可在首页滑块或设置中调整。",
                "裁切区域越大 Laplacian 方差计算范围越广（但也更慢）。",
            ]),
            ("批量管理", [
                "全部历史 —— 浏览所有已处理的批次，Ctrl+滚轮切换列数。",
                "合并组 —— 选中多个批次合并为一个，文件去重、结果合并重排。",
                "全部仅保留最清晰 —— 对所有已完成的批次执行保留最清晰操作。",
                "清除所有历史 —— 将所有批次信息清空（不影响原始文件）。",
            ]),
            ("自动扫描", [
                "选择文件夹后，程序先按拍摄时间排序，再按 pHash 感知哈希链式分组。",
                "pHash 相似度阈值可在设置中调整（默认 20，越小越严格）。",
                "扫描子文件夹 —— 设置中可开启/关闭递归遍历。",
            ]),
            ("设置说明", [
                "裁切尺寸 —— Laplacian 评分的采样区域大小。",
                "EXIF 失败时 —— 自动网格搜索或手动框选。",
                "并发任务数 —— 同时处理的照片数，建议不超过 CPU 核心数。",
                "仅保留最清晰行为 —— 移到「待删除」文件夹 / 回收站 / 自定义路径。",
                "主题模式 —— 深色 / 浅色 / 跟随系统。",
                "云母效果 —— Windows 11 半透明背景材质。",
                "通知音效 —— 任务完成时播放提示音。",
                "自动清理 —— 关闭程序即清空 / 保留 24 小时 / 手动清空。",
            ]),
        ]
        for title, items in sections:
            hl.addWidget(SubtitleLabel(title))
            hl.addSpacing(2)
            for t in items:
                lbl = BodyLabel(t)
                lbl.setWordWrap(True)
                hl.addWidget(lbl)
            hl.addSpacing(10)

        hl.addStretch()

    def _add_batch_nav(self, batch_id, name):
        page = QWidget(); page.setObjectName(batch_id)
        ranking = RankingPage()
        ranking.keepRequested.connect(lambda: self._on_keep_batch(batch_id))
        ranking.reprocessRequested.connect(lambda: self._on_reprocess_batch(batch_id))
        ranking.clearRequested.connect(lambda: self._on_clear_batch(batch_id))
        ranking.addPhotosRequested.connect(lambda: self._on_add_photos(batch_id))
        ranking.filesDropped.connect(lambda files: self._on_add_photos_files(batch_id, files))
        ranking.fileRemoved.connect(lambda path: self._on_remove_batch_file(batch_id, path))
        ranking.batch = self._bm.get(batch_id)  # 让 RankingPage 能访问 batch 状态
        pl = QVBoxLayout(page); pl.setContentsMargins(0, 0, 0, 0); pl.addWidget(ranking)
        b = self._bm.get(batch_id)
        nav_name = f"{len(b.files)} 张" if b else name
        self.addSubInterface(page, FI.PHOTO, nav_name, position=NavigationItemPosition.SCROLL)
        self._batch_pages[batch_id] = (page, ranking)

    def _update_batch_nav_name(self, batch_id, name, status):
        pass  # 动态更新导航项文本在 FluentWindow 中暂无简单 API，通过重建实现
        # 状态通过 AllBatchesPage 体现

    def _on_new_batch(self, files):
        supported = [f for f in files if any(f.lower().endswith(e) for e in
            ['.jpg', '.jpeg', '.png', '.arw', '.cr2', '.nef', '.raf', '.dng'])]
        if not supported: InfoBar.error("错误", "无支持格式", duration=3000, parent=self); return
        name = f"{len(supported)} 张"
        crop = self._dash.crop_size; manual = self._dash.manual
        manual_center = None
        if manual:
            dlg = ManualSelectDialog(supported[0], all_paths=supported, parent=self)
            if dlg.exec_() == QDialog.Accepted and dlg.result():
                cx, cy, side = dlg.result(); manual_center = (cx, cy)
                if side >= 20: crop = side
            else: InfoBar.info("提示", "已取消手动框选", duration=2000, parent=self); self._dash.focus_combo.setCurrentIndex(0); return

        bid = self._bm.create(name, supported, crop)
        batch = self._bm.get(bid); batch.manual_center = manual_center
        self._add_batch_nav(bid, name)
        # 排名页显示处理中
        if bid in self._batch_pages:
            _, ranking = self._batch_pages[bid]
            ranking.show_processing()
        self._current_batch_id = bid
        self._dash.set_processing(True)

        def on_progress(c, t, f): self._dash.set_progress(c, t, f)
        def on_done(bid, results):
            self._dash.set_processing(False)
            b = self._bm.get(bid); self._update_batch_nav_name(bid, b.name, "done")
            if bid in self._batch_pages:
                _, ranking = self._batch_pages[bid]; ranking.set_results(results)
            self.all_batches_page.refresh()
            # EXIF 失败提示
            failed = [r for r in results if not r.get('exif_success', True) and not r.get('error')]
            if failed and self._exif_fail_card.comboBox.currentIndex() == 0:
                InfoBar.warning("EXIF", f"{len(failed)} 张照片未提取到 EXIF 对焦点，已使用网格搜索替代",
                               duration=4000, parent=self)
            if failed and self._exif_fail_card.comboBox.currentIndex() == 1:
                from PyQt5.QtCore import QTimer as _Qtimer
                _Qtimer.singleShot(300, lambda: self._on_manual_for_exif_fail(bid, failed))
            if self._jump_card.switchButton.isChecked():
                self._on_batch_selected(bid)
        def on_error(bid, msg):
            self._dash.set_processing(False)
            self._update_batch_nav_name(bid, self._bm.get(bid).name, "error")
            InfoBar.error("错误", f"处理出错: {msg[:200]}", duration=5000, parent=self)
            self.all_batches_page.refresh()

        mw = int(self._workers_card.comboBox.currentText())
        batch.start(on_progress, on_done, on_error, max_workers=mw)

    def _on_manual_for_exif_fail(self, bid, failed_results):
        if not failed_results: return
        dlg = ManualSelectDialog(failed_results[0]['path'], parent=self)
        if dlg.exec_() == QDialog.Accepted and dlg.result():
            cx, cy = dlg.result()
            b = self._bm.get(bid)
            if b:
                b.manual_center = (cx, cy)
                self._on_reprocess_batch(bid)
        elif len(failed_results) > 1:
            for r in failed_results[1:]:
                dlg = ManualSelectDialog(r['path'], parent=self)
                if dlg.exec_() not in (QDialog.Accepted,) or not dlg.result():
                    break
                cx, cy = dlg.result()
                b = self._bm.get(bid)
                if b:
                    b.manual_center = (cx, cy)
                    self._on_reprocess_batch(bid)
                    break

    def _on_folder_selected(self, folder_path):
        """扫描文件夹, 按 pHash 分组后批量创建批次"""
        exts = ('.jpg', '.jpeg', '.png', '.arw', '.cr2', '.nef', '.raf', '.dng')
        all_files = []
        recursive = self._recursive_card.switchButton.isChecked()
        if recursive:
            for root, _, files in os.walk(folder_path):
                for f in files:
                    if f.lower().endswith(exts):
                        all_files.append(os.path.join(root, f))
        else:
            try:
                for f in os.listdir(folder_path):
                    if f.lower().endswith(exts):
                        all_files.append(os.path.join(folder_path, f))
            except Exception:
                pass
        if not all_files:
            InfoBar.error("错误", "文件夹中未找到支持的图片格式", duration=3000, parent=self)
            return
        total = len(all_files)
        self._dash.folder_btn.setEnabled(False)
        self._dash.scanning_lbl.setText(f"扫描中... 共发现 {total} 张, 正在分析")
        self._dash.scanning_lbl.setVisible(True)
        QApplication.processEvents()
        if total > 200:
            InfoBar.warning("提示", f"共 {total} 张, 可能需要一段时间", duration=4000, parent=self)
            QApplication.processEvents()

                # 获取 ExifTool 路径，传入 PhashWorker 在后台线程读取时间+排序
        picker = RawSharpnessPicker()
        et_path = picker._find_exiftool()
        threshold = self._phash_threshold_card.slider.value()

        # 后台线程 pHash 分组（含 EXIF 排序，显示取消按钮）
        self._scanning_total = total
        self._dash.select_btn.setVisible(False)
        self._dash.folder_btn.setVisible(False)
        self._dash.cancel_btn.setVisible(True)
        self._dash.cancel_btn.setEnabled(True)
        self._dash.cancel_btn.setText("取消扫描")
        if total > 100:
            self._scan_warning = InfoBar.warning("提示", f"共 {total} 张照片，处理期间不建议操作界面", duration=-1, parent=self)
        self._dash.scanning_lbl.setText(f"处理 {total} 张...")
        self._phash_worker = PhashWorker(all_files, threshold, batch_size=50, et_path=et_path)
        self._phash_worker.progress.connect(lambda c, t: self._dash.scanning_lbl.setText(
            f"分析进度: {c}/{t}"))
        self._phash_worker.finished.connect(self._on_phash_done)
        self._phash_worker.error.connect(lambda msg: (
            InfoBar.error("分析出错", msg[:200], duration=5000, parent=self),
            _close_warning(self),
            self._dash.folder_btn.setVisible(True),
            self._dash.folder_btn.setEnabled(True),
            self._dash.cancel_btn.setVisible(False),
            self._dash.select_btn.setVisible(True),
            self._dash.scanning_lbl.setVisible(False)))
        self._phash_worker.start()

    def _on_phash_done(self, groups):
        """pHash 分组完成，所有文件合并成一个 Worker 处理"""
        total = self._scanning_total
        single = sum(1 for g in groups if len(g) < 2)
        valid = [g for g in groups if len(g) >= 2]
        if hasattr(self, '_scan_warning'):
            try: self._scan_warning.close()
            except RuntimeError: pass
            try: del self._scan_warning
            except AttributeError: pass
        InfoBar.info("扫描完成", f"共 {total} 张 → {len(valid)} 组比对" +
                     (f", {single} 张无相似对象已跳过" if single else ""),
                     duration=4000, parent=self)
        QApplication.processEvents()
        if not valid:
            self._dash.scanning_lbl.setVisible(False)
            self._dash.folder_btn.setEnabled(True)
            return

        # 收集所有文件，记录文件→组索引映射
        all_files = []
        file_to_group = {}
        for idx, group in enumerate(valid):
            for f in group:
                file_to_group[f] = idx
                all_files.append(f)

        # 单 Worker 处理全部文件
        self._group_map = file_to_group
        self._valid_groups = valid
        if len(all_files) > 30:
            self._scan_warning = InfoBar.warning("提示", "处理大量照片中，不建议操作界面", duration=-1, parent=self)
        self._dash.scanning_lbl.setText(f"处理中: 0/{len(all_files)}")
        self._dash.set_processing(True)
        crop = self._dash.crop_size
        picker = RawSharpnessPicker()
        cancel_flag = threading.Event()
        mw = int(self._workers_card.comboBox.currentText())
        self._scan_worker = ProcessWorker(picker, all_files, crop, cancel_flag,
                                           max_workers=mw)
        self._scan_worker.progress.connect(lambda c, t, f: self._dash.set_progress(c, t, f))
        self._scan_worker.progress.connect(lambda c, t, f: self._dash.scanning_lbl.setText(
            f"处理中: {c}/{t}"))
        self._scan_worker.finished.connect(self._on_scan_worker_done)
        self._scan_worker.error.connect(lambda msg: (
            InfoBar.error("处理出错", msg[:200], duration=5000, parent=self),
            _close_warning(self),
            self._dash.set_processing(False),
            self._dash.folder_btn.setEnabled(True),
            self._dash.scanning_lbl.setVisible(False)))
        self._scan_worker.start()

    def _on_scan_worker_done(self, results):
        """单 Worker 完成，按原分组拆分并创建批次（延迟逐帧创建）"""
        self._dash.set_processing(False)
        self._dash.folder_btn.setEnabled(True)
        _close_warning(self)

        # 按文件→组映射拆分结果
        grouped = {}
        for r in results:
            idx = self._group_map.get(r['path'])
            if idx is not None:
                grouped.setdefault(idx, []).append(r)

        self._grouped_results = grouped
        self._batch_queue = list(enumerate(self._valid_groups))
        self._first_bid = None
        n_groups = len(self._valid_groups)
        self._dash.scanning_lbl.setText(f"正在创建导航: 0/{n_groups}")
        self._dash.scanning_lbl.setVisible(True)
        if n_groups > 5:
            self._scan_warning = InfoBar.warning("提示", f"正在创建 {n_groups} 组导航，不建议操作界面", duration=-1, parent=self)
        QTimer.singleShot(0, self._create_next_batch)

    def _create_next_batch(self):
        """逐帧创建一个批次的导航页，界面不卡顿"""
        if not self._batch_queue:
            self._dash.scanning_lbl.setVisible(False)
            self.all_batches_page.refresh()
            _close_warning(self)
            if self._jump_card.switchButton.isChecked() and self._first_bid:
                self._on_batch_selected(self._first_bid)
            return

        idx, group = self._batch_queue.pop(0)
        name = f"{len(group)} 张"
        bid = self._bm.create(name, group, self._dash.crop_size)
        batch = self._bm.get(bid)
        batch.status = "done"
        group_results = sorted(self._grouped_results.get(idx, []),
                               key=lambda r: r.get('sharpness', 0), reverse=True)
        batch.results = group_results
        batch.picker.results = group_results  # 同步给 picker，keep_sharpest_only 依赖它
        if group_results and group_results[0].get('region') is not None:
            batch.thumbnail = region_to_pixmap(group_results[0]['region'], 100)
        self._add_batch_nav(bid, name)
        if bid in self._batch_pages:
            _, ranking = self._batch_pages[bid]
            ranking.set_results(group_results)
        if self._first_bid is None:
            self._first_bid = bid

        done = len(self._valid_groups) - len(self._batch_queue)
        self._dash.scanning_lbl.setText(f"正在创建导航: {done}/{len(self._valid_groups)}")
        QTimer.singleShot(0, self._create_next_batch)

    def _on_cancel_current(self):
        # 取消 pHash 扫描阶段
        if getattr(self, '_phash_worker', None) and self._phash_worker.isRunning():
            self._phash_worker.cancel()
            self._phash_worker.wait(3000)
            self._dash.scanning_lbl.setVisible(False)
            self._dash.folder_btn.setVisible(True)
            self._dash.folder_btn.setEnabled(True)
            self._dash.cancel_btn.setVisible(False)
            self._dash.select_btn.setVisible(True)
            if hasattr(self, '_scan_warning'):
                try: self._scan_warning.close()
                except RuntimeError: pass
                try: del self._scan_warning
                except AttributeError: pass
            InfoBar.info("已取消", "已取消扫描", duration=2000, parent=self)
            return
        # 取消单 Worker 处理阶段（扫描后的批处理）
        if getattr(self, '_scan_worker', None) and self._scan_worker.isRunning():
            self._scan_worker._cancel.set()
            self._scan_worker.wait(3000)
            self._dash.set_processing(False)
            self._dash.folder_btn.setVisible(True)
            self._dash.folder_btn.setEnabled(True)
            self._dash.scanning_lbl.setVisible(False)
            if hasattr(self, '_scan_warning'):
                try: self._scan_warning.close()
                except RuntimeError: pass
                try: del self._scan_warning
                except AttributeError: pass
            InfoBar.info("已取消", "已取消处理", duration=2000, parent=self)
            return
        # 取消单批次处理阶段
        self._dash.set_processing(False)
        self._dash.cancel_btn.setVisible(False)
        self._dash.select_btn.setVisible(True)
        bid = self._current_batch_id
        if bid:
            b = self._bm.get(bid)
            if b:
                b._cancel.set()
                b.status = "error"
                b.error_msg = "用户取消"
            self.switchTo(self.dashboard_page)
            self._bm.remove(bid)
            if bid in self._batch_pages:
                page, _ = self._batch_pages.pop(bid)
                self.removeInterface(page)
            self.all_batches_page.refresh()
        self._current_batch_id = None

    def _on_theme_changed(self, idx):
        theme_map = {0: Theme.DARK, 1: Theme.LIGHT, 2: Theme.AUTO}
        setTheme(theme_map.get(idx, Theme.AUTO))

    def _on_mica_toggled(self, enabled):
        self.is_mica_enabled = enabled
        if not enabled:
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
            self.style().polish(self)
        self.setMicaEffectEnabled(enabled)

    def _on_sound_changed(self, idx):
        path = self._sound_paths[idx]
        QApplication.instance().setProperty('notify_sound_path', path)
        if path:  # 预览播放
            try:
                import winsound
                winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC)
            except Exception:
                try:
                    import winsound
                    winsound.PlaySound("SystemDefault", winsound.SND_ALIAS | winsound.SND_ASYNC)
                except Exception:
                    pass

    def _on_output_changed(self, idx):
        self._output_path_widget.setVisible(idx == 2)  # 2 = 自定义路径

    def _on_browse_output_path(self):
        path = QFileDialog.getExistingDirectory(self, "选择目标文件夹")
        if path:
            self._output_path_edit.setText(path)

    def _on_batch_selected(self, batch_id):
        if getattr(self, '_suppress_batch_switch', False):
            return
        if batch_id in self._batch_pages:
            page, ranking = self._batch_pages[batch_id]
            self.switchTo(page)

    def _on_reprocess_batch(self, batch_id):
        b = self._bm.get(batch_id)
        if not b or b.status == 'processing':
            InfoBar.warning("提示", "批次正在处理中，无法重新框选", duration=2000, parent=self)
            return
        dlg = ManualSelectDialog(b.files[0], all_paths=b.files, parent=self)
        if dlg.exec_() != QDialog.Accepted or not dlg.result():
            return
        cx, cy, side = dlg.result()
        b.manual_center = (cx, cy)
        if side >= 20:
            b.crop_size = side

        self._current_batch_id = batch_id
        if batch_id in self._batch_pages:
            _, ranking = self._batch_pages[batch_id]
            ranking.show_processing()

        self._dash.set_processing(True)

        def on_progress(c, t, f):
            self._dash.set_progress(c, t, f)

        def on_done(bid, results):
            self._dash.set_processing(False)
            self._update_batch_nav_name(bid, b.name, "done")
            if bid in self._batch_pages:
                _, ranking = self._batch_pages[bid]
                ranking.set_results(results)
            self.all_batches_page.refresh()
            if self._jump_card.switchButton.isChecked():
                self._on_batch_selected(bid)

        def on_error(bid, msg):
            self._dash.set_processing(False)
            InfoBar.error("错误", f"处理出错: {msg[:200]}", duration=5000, parent=self)
            self.all_batches_page.refresh()

        mw = int(self._workers_card.comboBox.currentText())
        b.start(on_progress, on_done, on_error, max_workers=mw)

    def _output_config(self):
        """读取当前输出模式配置"""
        mode = self._output_card.comboBox.currentIndex()
        path = self._output_path_edit.text() if mode == 2 else None
        if mode == 2 and (not path or path == '未选择'):
            return 0, None
        return mode, path

    def _on_remove_batch_file(self, batch_id, path):
        """移出此组时同步从 batch.files 中移除，确保后续可重新添加"""
        b = self._bm.get(batch_id)
        if b and path in b.files:
            b.files.remove(path)

    def _on_add_photos(self, batch_id):
        b = self._bm.get(batch_id)
        if not b or b.status == 'processing':
            InfoBar.warning("提示", "批次正在处理中", duration=2000, parent=self)
            return
        files, _ = QFileDialog.getOpenFileNames(self, "选择要追加的照片", "",
            "所有支持格式 (*.jpg *.jpeg *.png *.arw *.cr2 *.nef *.raf *.dng);;JPEG (*.jpg *.jpeg);;PNG (*.png);;RAW (*.arw *.cr2 *.nef *.raf *.dng);;所有文件 (*.*)")
        if not files:
            return
        supported = [f for f in files if any(f.lower().endswith(e) for e in
            ('.jpg', '.jpeg', '.png', '.arw', '.cr2', '.nef', '.raf', '.dng'))]
        if not supported:
            InfoBar.warning("提示", "无支持格式", duration=2000, parent=self)
            return
        # 去重：统一路径分隔符后比较
        existing = set(os.path.normpath(f) for f in b.files)
        new_files = [f for f in supported if os.path.normpath(f) not in existing]
        if not new_files:
            InfoBar.info("提示", "选择的照片已在批次中", duration=2000, parent=self)
            return
        new_files = [os.path.normpath(f) for f in new_files]
        b.files.extend(new_files)
        b.kept = False
        # 只处理新增的照片
        old_results = list(b.results)
        picker = RawSharpnessPicker()
        new_results = picker.process_files(new_files, crop_size=b.crop_size,
                                            manual_center=b.manual_center,
                                            max_workers=int(self._workers_card.comboBox.currentText()))
        all_results = old_results + new_results
        all_results.sort(key=lambda r: r.get('sharpness', 0), reverse=True)
        b.results = all_results; b.picker.results = all_results
        b.status = "done"
        if batch_id in self._batch_pages:
            _, ranking = self._batch_pages[batch_id]
            ranking.set_results(all_results)
        self.all_batches_page.refresh()
        InfoBar.success("完成", f"已追加 {len(new_files)} 张照片", duration=3000, parent=self)

    def _on_add_photos_files(self, batch_id, files):
        b = self._bm.get(batch_id)
        if not b or b.status == 'processing':
            InfoBar.warning("提示", "批次正在处理中", duration=2000, parent=self)
            return
        supported = [f for f in files if any(f.lower().endswith(e) for e in
            ('.jpg', '.jpeg', '.png', '.arw', '.cr2', '.nef', '.raf', '.dng'))]
        if not supported:
            InfoBar.warning("提示", "无支持格式", duration=2000, parent=self)
            return
        # 去重：统一路径分隔符后比较
        existing = set(os.path.normpath(f) for f in b.files)
        new_files = [f for f in supported if os.path.normpath(f) not in existing]
        if not new_files:
            InfoBar.info("提示", "选择的照片已在批次中", duration=2000, parent=self)
            return
        new_files = [os.path.normpath(f) for f in new_files]
        b.files.extend(new_files)
        b.kept = False
        # 只处理新增的照片
        old_results = list(b.results)
        picker = RawSharpnessPicker()
        new_results = picker.process_files(new_files, crop_size=b.crop_size,
                                            manual_center=b.manual_center,
                                            max_workers=int(self._workers_card.comboBox.currentText()))
        all_results = old_results + new_results
        all_results.sort(key=lambda r: r.get('sharpness', 0), reverse=True)
        b.results = all_results; b.picker.results = all_results
        b.status = "done"
        if batch_id in self._batch_pages:
            _, ranking = self._batch_pages[batch_id]
            ranking.set_results(all_results)
        self.all_batches_page.refresh()
        InfoBar.success("完成", f"已追加 {len(new_files)} 张照片", duration=3000, parent=self)

    def _on_keep_batch(self, batch_id):
        b = self._bm.get(batch_id)
        if not b: return
        # 检查是否为撤销操作
        ranking = self._batch_pages.get(batch_id, (None, None))[1]
        if ranking and ranking.keep_btn.text() == "撤销删除":
            self._undo_keep(batch_id)
            return
        mode, path = self._output_config()
        labels = {0: "待删除文件夹", 1: "回收站", 2: path or "自定义路径"}
        n, moved = b.picker.keep_sharpest_only(output_mode=mode, custom_path=path)
        if n:
            b.kept = True
            b._undo_moved = moved  # [(src, dst), ...]
            if batch_id in self._batch_pages:
                _, ranking = self._batch_pages[batch_id]; ranking._update_keep_btn()
            InfoBar.success("完成", f"已舍弃 {n} 张", duration=3000, parent=self)
        else: InfoBar.warning("提示", "无照片需移动", duration=2000, parent=self)

    def _undo_keep(self, batch_id):
        """还原已移动的照片，按钮恢复为「仅保留最清晰」"""
        b = self._bm.get(batch_id)
        if not b: return
        pairs = getattr(b, '_undo_moved', [])
        ok = 0
        for src, dst in pairs:
            if src == dst:  # 回收站模式
                if restore_from_recycle_bin(src):
                    ok += 1
            else:
                try:
                    shutil.move(dst, src)
                    ok += 1
                except Exception:
                    pass
        if ok:
            b.kept = False
            b._undo_moved = []
            if batch_id in self._batch_pages:
                _, ranking = self._batch_pages[batch_id]; ranking._update_keep_btn()
            InfoBar.success("撤销", f"已还原 {ok} 张", duration=3000, parent=self)
        else: InfoBar.warning("提示", "还原失败，请手动恢复", duration=5000, parent=self)

    def _on_clear_batch(self, batch_id):
        b = self._bm.get(batch_id)
        if not b: return
        # 正在处理时先取消再清除
        if b.status == 'processing':
            self._dash.set_processing(False)
            b._cancel.set()
        self.switchTo(self.dashboard_page)
        self._bm.remove(batch_id)
        if batch_id in self._batch_pages:
            page, _ = self._batch_pages.pop(batch_id)
            self.removeInterface(page)
        self.all_batches_page.refresh()
        InfoBar.success("完成", "已清除此组图", duration=2000, parent=self)

    def _on_merge_batches(self, selected):
        if len(selected) < 2:
            return
        all_files, all_results = [], []
        seen_files = set(); seen_results = set()
        for bid in selected:
            b = self._bm.get(bid)
            if not b:
                continue
            if not b.results:
                load_batch_results(b)
            for f in b.files:
                if f not in seen_files:
                    all_files.append(f)
                    seen_files.add(f)
            for r in b.results:
                if r['path'] not in seen_results:
                    all_results.append(r)
                    seen_results.add(r['path'])
        all_results.sort(key=lambda r: r.get('sharpness', 0), reverse=True)
        name = f"{len(all_files)} 张"
        new_bid = self._bm.create(name, all_files, self._dash.crop_size)
        batch = self._bm.get(new_bid)
        batch.results = all_results
        batch.status = "done"
        if all_results and all_results[0].get('region') is not None:
            batch.thumbnail = region_to_pixmap(all_results[0]['region'], 100)
        # 合并后只操作数据，导航页下个事件循环再重建
        for bid in selected:
            if bid in self._batch_pages:
                page, _ = self._batch_pages.pop(bid)
                page.hide()
                self.removeInterface(page)
            self._bm.remove(bid)
        self._suppress_batch_switch = True
        from PyQt5.QtCore import QTimer
        n_batches = len(selected); n_files = len(all_files)
        QTimer.singleShot(0, lambda: self._finish_merge(new_bid, name, all_results, n_batches, n_files))

    def _finish_merge(self, new_bid, name, all_results, n_batches, n_files):
        """合并的 UI 收尾工作（延迟执行，避免导航切换闪烁）"""
        self._add_batch_nav(new_bid, name)
        if new_bid in self._batch_pages:
            _, ranking = self._batch_pages[new_bid]
            ranking.set_results(all_results)
        self.all_batches_page.refresh()
        self._suppress_batch_switch = False
        InfoBar.success("完成", f"已合并 {n_batches} 个批次 ({n_files} 张)", duration=3000, parent=self)

    def _on_keep_all_batches(self):
        mode, path = self._output_config()
        labels = {0: "待删除文件夹", 1: "回收站", 2: path or "自定义路径"}
        total = 0
        for b in self._bm.all_batches():
            if b.status == 'done':
                if not b.results:
                    load_batch_results(b)
                n, _ = b.picker.keep_sharpest_only(output_mode=mode, custom_path=path)
                total += n
        if total:
            InfoBar.success("完成", f"共移动 {total} 张到「{labels.get(mode, '待删除')}」", duration=3000, parent=self)
        else:
            InfoBar.warning("提示", "无可处理的批次", duration=2000, parent=self)

    def _on_clear_all_batches(self):
        count = len(self._bm.order)
        if count == 0:
            InfoBar.warning("提示", "历史已为空", duration=2000, parent=self)
            return
        # 先切走，再删导航项
        self.switchTo(self.dashboard_page)
        skipped = 0
        for bid in list(self._bm.order):
            b = self._bm.get(bid)
            if b and b.status == 'processing':
                skipped += 1
                continue
            self._bm.remove(bid)
        for bid, (page, _) in list(self._batch_pages.items()):
            if bid not in self._bm.batches:
                self.removeInterface(page)
                del self._batch_pages[bid]
        self.all_batches_page.refresh()
        msg = f"已清除 {count - skipped} 个批次"
        if skipped:
            msg += f"，{skipped} 个处理中被跳过"
        InfoBar.success("完成", msg, duration=3000, parent=self)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls(): e.acceptProposedAction()

    def dropEvent(self, e):
        files = [u.toLocalFile() for u in e.mimeData().urls()
                 if u.toLocalFile().lower().endswith(('.jpg', '.jpeg', '.png', '.arw', '.cr2', '.nef', '.raf', '.dng'))]
        if files: self._on_new_batch(files)


# ═══════════════════════════════════════════════════════════════════════
# 后台线程
# ═══════════════════════════════════════════════════════════════════════

class ProcessWorker(QThread):
    progress = pyqtSignal(int, int, str); finished = pyqtSignal(list); error = pyqtSignal(str)
    def __init__(self, picker, files, cs, cancel, manual_center=None, max_workers=4, parent=None):
        super().__init__(parent)
        self._picker = picker; self._files = files; self._cs = cs
        self._cancel = cancel; self._mc = manual_center; self._mw = max_workers
    def run(self):
        try:
            r = self._picker.process_files(self._files,
                progress_callback=lambda c, t, f: self.progress.emit(c, t, f),
                cancel_flag=self._cancel.is_set, crop_size=self._cs, manual_center=self._mc,
                max_workers=self._mw)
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

class ManualSelectDialog(FramelessDialog):
    def __init__(self, image_path, all_paths=None, rgb=None, parent=None):
        super().__init__(parent)

        title_bar = MSFluentTitleBar(self)
        title_bar.setFixedHeight(35)
        title_bar.maxBtn.hide()
        title_bar.maxBtn.setDisabled(True)
        title_bar.minBtn.hide()
        title_bar.minBtn.setDisabled(True)
        title_bar.setDoubleClickEnabled(False)
        self.setTitleBar(title_bar)
        self.setWindowTitle(f"框选比对区域 - {os.path.basename(image_path)}")

        is_mica = True
        if parent and hasattr(parent.window(), "is_mica_enabled"):
            is_mica = parent.window().is_mica_enabled

        if is_mica:
            self.windowEffect.setMicaEffect(self.winId(), isDarkMode=isDarkTheme())
            self.setStyleSheet("ManualSelectDialog { background: transparent; border: none; }")
        else:
            self.setAttribute(Qt.WA_TranslucentBackground, False)
            bg_color = "#1a1a1a" if isDarkTheme() else "#f0f0f0"
            self.setStyleSheet(f"ManualSelectDialog {{ background: {bg_color}; border: none; }}")

        self._zoomed = False
        self._paths = all_paths or [image_path]
        self._path_idx = self._paths.index(image_path) if image_path in self._paths else 0
        self._cur_path = image_path
        self._result = None
        self._sx = self._sy = self._ex = self._ey = -1
        self._ox = self._oy = 0
        self._scale = 1.0

        rgb = self._load_img(image_path)
        self._img_data = rgb
        self._h, self._w, _ = rgb.shape
        qimg = QImage(rgb.data, self._w, self._h, self._w * 3, QImage.Format_RGB888).copy()
        self._pix = QPixmap.fromImage(qimg)

        screen = QApplication.primaryScreen()
        if screen:
            self.resize(screen.availableGeometry().size())
        else:
            self.resize(1000, 700)


        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)  # 顶部边距为0
        layout.setSpacing(0)
        layout.addWidget(title_bar)  # 显式添加标题栏到布局
        self.view = QGraphicsView()
        self.view.setStyleSheet("border: none; background: transparent;")
        self.view.setDragMode(QGraphicsView.NoDrag)
        self.view.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.view.setMouseTracking(True)
        self._scene = QGraphicsScene(self)
        self.view.setScene(self._scene)
        self._scene.addPixmap(self._pix)
        self._scene.setSceneRect(0, 0, self._w, self._h)
        layout.addWidget(self.view)
        QTimer.singleShot(0, lambda: self.view.fitInView(self._scene.sceneRect(), Qt.KeepAspectRatio))
        bar = QHBoxLayout()
        bar.setContentsMargins(8, 4, 8, 4)
        bar.setSpacing(8)
        bar.addStretch()
        self._info = CaptionLabel("按住鼠标左键拖拽画出正方形框选区域")
        bar.addWidget(self._info)
        if len(self._paths) > 1:
            next_btn = PushButton("使用下一张")
            next_btn.clicked.connect(self._next_image)
            bar.addWidget(next_btn)
        confirm = PrimaryPushButton("确认")
        confirm.clicked.connect(self._on_confirm)
        bar.addWidget(confirm)
        cancel_btn = PushButton("取消")
        cancel_btn.clicked.connect(self.reject)
        bar.addWidget(cancel_btn)
        bar.addStretch()
        layout.addLayout(bar)
        title_bar.raise_()
        self.view.mousePressEvent = self._press
        self.view.mouseMoveEvent = self._move
        self.view.mouseReleaseEvent = self._release
        self.view.wheelEvent = self._zoom



    def _load_img(self, path):
        ext = Path(path).suffix.lower()
        if ext in ['.arw', '.raf', '.cr2', '.cr3', '.nef', '.dng'] and RAWPY_AVAILABLE:
            import rawpy
            with rawpy.imread(path) as raw:
                return raw.postprocess(use_camera_wb=True, half_size=False, output_bps=8)
        return np.array(PILImage.open(path).convert('RGB'))

    def _to_img(self, pt):
        sp = self.view.mapToScene(pt)
        return max(0, min(self._w - 1, int(sp.x()))), max(0, min(self._h - 1, int(sp.y())))

    def _render_rect(self):
        self._scene.clear(); self._scene.addPixmap(self._pix)
        if self._sx >= 0 and self._ex >= 0:
            x1, y1 = min(self._sx, self._ex), min(self._sy, self._ey)
            x2, y2 = max(self._sx, self._ex), max(self._sy, self._ey)
            pen = QPen(QColor("#00ed64"), 6); self._scene.addRect(x1, y1, x2 - x1, y2 - y1, pen)
            side = max(abs(self._ex - self._sx), abs(self._ey - self._sy))
            self._info.setText(f"正方形 {side}×{side} px · 滚轮缩放 · 点击确认")

    def _press(self, event):
        if event.button() == Qt.LeftButton:
            self._sx, self._sy = self._to_img(event.pos()); self._ex, self._ey = self._sx, self._sy; self._render_rect()

    def _move(self, event):
        if event.buttons() & Qt.LeftButton and self._sx >= 0:
            self._ex, self._ey = self._to_img(event.pos())
            dx, dy = self._ex - self._sx, self._ey - self._sy; side = max(abs(dx), abs(dy))
            self._ex = self._sx + (side if dx >= 0 else -side); self._ey = self._sy + (side if dy >= 0 else -side)
            self._ex = max(0, min(self._w - 1, self._ex)); self._ey = max(0, min(self._h - 1, self._ey)); self._render_rect()
        QGraphicsView.mouseMoveEvent(self.view, event)  # 让 viewport 跟踪鼠标位置，AnchorUnderMouse 才能正确工作

    def _release(self, event): pass

    def _zoom(self, event):
        self.view.scale(*(1.15 if event.angleDelta().y() > 0 else 0.87 for _ in range(2)))
        self._zoomed = True

    def _next_image(self):
        self._path_idx = (self._path_idx + 1) % len(self._paths); self._cur_path = self._paths[self._path_idx]; self._reload()

    def _reload(self):
        rgb = self._load_img(self._cur_path); self._img_data = rgb; self._h, self._w, _ = rgb.shape
        qimg = QImage(rgb.data, self._w, self._h, self._w * 3, QImage.Format_RGB888).copy()
        self._pix = QPixmap.fromImage(qimg); self._scene.clear(); self._scene.addPixmap(self._pix)
        self._scene.setSceneRect(0, 0, self._w, self._h); self._sx = self._sy = self._ex = self._ey = -1
        self._zoomed = False; self.view.fitInView(self._scene.sceneRect(), Qt.KeepAspectRatio)
        self.setWindowTitle(f"框选比对区域 - {os.path.basename(self._cur_path)}")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, '_zoomed') and not self._zoomed:
            self.view.fitInView(self._scene.sceneRect(), Qt.KeepAspectRatio)

    def _on_confirm(self):
        if self._sx >= 0 and max(abs(self._ex - self._sx), abs(self._ey - self._sy)) >= 10:
            cx = (self._sx + self._ex) // 2; cy = (self._sy + self._ey) // 2
            side = max(abs(self._ex - self._sx), abs(self._ey - self._sy)); self._result = (cx, cy, side)
        self.accept()

    def result(self): return self._result


# ═══════════════════════════════════════════════════════════════════════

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
        if hasattr(win, "_scan_warning"):
            win._scan_warning.close()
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


def _reload_thumbs(win, mode):
    """切换缩略图模式时重新加载所有页面（mode: 0=裁切, 1=原图, 2=原图+裁切）"""
    RankingPage._thumb_mode = mode
    labels = {0: "裁切区域", 1: "完整原图缩略图", 2: "原图+裁切"}
    n = sum(1 for _, r in win._batch_pages.values() if r.results)
    if n > 0:
        from PyQt5.QtWidgets import QApplication
        InfoBar.info("缩略图模式", f"已切换至「{labels.get(mode, '')}」", duration=2000, parent=win)
        QApplication.processEvents()
        for bid, (page, ranking) in win._batch_pages.items():
            if ranking.results:
                ranking._build_grid()
            QApplication.processEvents()
    win.all_batches_page.refresh()

def main():
    settings = load_settings()
    theme_str = settings.get('theme', 'auto')
    theme_map = {'dark': Theme.DARK, 'light': Theme.LIGHT, 'auto': Theme.AUTO}
    start_theme = theme_map.get(theme_str, Theme.AUTO)

    # 启用高 DPI 缩放
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)

    app = QApplication(sys.argv)
    # 按屏幕 DPI 缩放字体，2K/4K 屏不会太小
    screen = app.primaryScreen()
    if screen:
        dpi = screen.logicalDotsPerInch()
        scale = max(1.0, dpi / 96.0)
        font = app.font()
        font.setPointSizeF(font.pointSizeF() * scale)
        app.setFont(font)
    app.setStyleSheet("""
        QComboBox QAbstractItemView { background: palette(window); border: none; outline: none; }
        QScrollBar:vertical { width: 8px; background: transparent; border: none; margin: 0; }
        QScrollBar::handle:vertical { background: #3a3a3e; border-radius: 4px; min-height: 30px; }
        QScrollBar::handle:vertical:hover { background: #5a5a5e; }
        QScrollBar::sub-line:vertical, QScrollBar::add-line:vertical { height: 0px; border: none; }
        QScrollBar::sub-page:vertical, QScrollBar::add-page:vertical { background: transparent; }
        QScrollBar:horizontal { height: 8px; background: transparent; border: none; }
        QScrollBar::handle:horizontal { background: #3a3a3e; border-radius: 4px; min-width: 30px; }
        QScrollBar::handle:horizontal:hover { background: #5a5a5e; }
        QScrollBar::sub-line:horizontal, QScrollBar::add-line:horizontal { width: 0px; border: none; }
        QScrollBar::sub-page:horizontal, QScrollBar::add-page:horizontal { background: transparent; }
    """)
    icon_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icon", "SharpnessPicker.ico")
    if os.path.exists(icon_path): app.setWindowIcon(QIcon(icon_path))
    setTheme(start_theme); setThemeColor("#00ed64")

    # 开发者工具：Ctrl+Shift+D 切换组件名显示
    from PyQt5.QtCore import QObject as QObj
    _tip = QLabel()
    _tip.setWindowFlags(Qt.ToolTip | Qt.FramelessWindowHint)
    _tip.setStyleSheet("background: #00ed64; color: #000; font-size: 11px; padding: 2px 8px; border-radius: 4px;")
    _tip.setVisible(False)
    _on = [False]

    class _DevFilter(QObj):
        def eventFilter(self, obj, event):
            if not _on[0]:
                return False
            if event.type() == QEvent.Enter:
                name = f"{type(obj).__name__}"
                n = obj.objectName()
                if n: name += f"#{n}"
                _tip.setText(name); _tip.adjustSize()
                g = obj.window().geometry() if obj.window() else QRect(0, 0, 0, 0)
                _tip.move(g.right() - _tip.width() - 8, g.top() + 8)
                _tip.setVisible(True)
            elif event.type() == QEvent.Leave:
                _tip.setVisible(False)
            return False

    _df = _DevFilter()
    app.installEventFilter(_df)

    def _toggle():
        _on[0] = not _on[0]
        if not _on[0]: _tip.setVisible(False)

    from PyQt5.QtWidgets import QShortcut
    from PyQt5.QtGui import QKeySequence
    window = MainWindow()
    window._settings = settings  # 传递设置给窗口
    window.show()
    QShortcut(QKeySequence("Ctrl+Shift+D"), window).activated.connect(_toggle)

    # 应用保存的主题
    theme_idx = {'dark': 0, 'light': 1, 'auto': 2}.get(theme_str, 2)
    window._theme_card.comboBox.setCurrentIndex(theme_idx)

    # ── 从 JSON 恢复所有设置 ──
    mica = settings.get('mica', True)
    window._mica_card.switchButton.setChecked(mica)

    crop_saved = settings.get('crop_size', 600)
    window._crop_card.slider.setValue(crop_saved)
    window._dash.crop_slider.setValue(crop_saved)
    window._dash._crop_size = crop_saved
    window._dash.crop_lbl.setText(f"{crop_saved}×{crop_saved}")

    focus_idx = 1 if settings.get('manual_focus', False) else 0
    window._focus_card.comboBox.setCurrentIndex(focus_idx)
    window._dash.focus_combo.setCurrentIndex(focus_idx)
    window._dash._manual = (focus_idx == 1)

    jump_saved = settings.get('jump', True)
    window._jump_card.switchButton.setChecked(jump_saved)

    workers_saved = settings.get('workers', '4')
    idx_w = max(0, window._workers_card.comboBox.findText(workers_saved))
    window._workers_card.comboBox.setCurrentIndex(idx_w)

    output_mode = settings.get('output_mode', 0)
    window._output_card.comboBox.setCurrentIndex(output_mode)
    window._output_path_widget.setVisible(output_mode == 2)

    output_path = settings.get('output_path', '未选择')
    window._output_path_edit.setText(output_path)

    sound_idx = settings.get('sound_idx', 0)
    window._sound_card.comboBox.setCurrentIndex(min(sound_idx, window._sound_card.comboBox.count() - 1))

    cleanup_idx = settings.get('cleanup', 0)
    window._cleanup_card.comboBox.setCurrentIndex(cleanup_idx)

    notify_saved = settings.get('notify', False)
    window._notify_card.switchButton.setChecked(notify_saved)
    app.setProperty('notify_enabled', notify_saved)

    # ── 分组设置（在批次恢复之后才触发完整原图缩略图加载） ──
    phash_threshold = settings.get('phash_threshold', 10)
    window._phash_threshold_card.slider.setValue(phash_threshold)

    # ── 恢复保存的批次 ──
    if cleanup_idx != 0:  # 非「关闭即清空」模式才恢复
        saved = load_batches()
        now = time.time()
        for bd in saved:
            if cleanup_idx == 1 and now - bd.get('timestamp', 0) > 86400:
                continue  # 保留 24 小时: 跳过过期批次
            info = window._bm.restore_batch(bd)
            window._add_batch_nav(info.id, info.name)

    # ── 完整原图缩略图模式 ──
    thumb_idx = settings.get('thumb_full', 0)
    RankingPage._thumb_mode = thumb_idx
    window._thumb_full_card.comboBox.setCurrentIndex(thumb_idx)
    window._thumb_full_card.comboBox.currentIndexChanged.connect(
        lambda idx: _reload_thumbs(window, idx))
    recursive_saved = settings.get('recursive', True)
    window._recursive_card.switchButton.setChecked(recursive_saved)

    # ── 退出时保存 + 清理 ──
    def on_quit():
        ci = window._cleanup_card.comboBox.currentIndex()
        if ci == 0:  # 关闭程序即清空
            for bid in list(window._bm.order):
                window._bm.remove(bid)
            try:
                bdir = _batches_dir()
                if os.path.exists(bdir):
                    import shutil
                    shutil.rmtree(bdir)
            except Exception:
                pass
        else:
            save_batches(window._bm)

        s = {
            'theme': {0: 'dark', 1: 'light', 2: 'auto'}.get(
                window._theme_card.comboBox.currentIndex(), 'auto'),
            'mica': window._mica_card.switchButton.isChecked(),
            'crop_size': window._crop_card.slider.value(),
            'manual_focus': window._focus_card.comboBox.currentIndex() == 1,
            'jump': window._jump_card.switchButton.isChecked(),
            'workers': window._workers_card.comboBox.currentText(),
            'output_mode': window._output_card.comboBox.currentIndex(),
            'output_path': window._output_path_edit.text(),
            'sound_idx': window._sound_card.comboBox.currentIndex(),
            'cleanup': ci,
            'notify': window._notify_card.switchButton.isChecked(),
            'phash_threshold': window._phash_threshold_card.slider.value(),
            'thumb_full': window._thumb_full_card.comboBox.currentIndex(),
            'recursive': window._recursive_card.switchButton.isChecked(),
        }
        save_settings(s)
    app.aboutToQuit.connect(on_quit)

    sys.exit(app.exec_())

if __name__ == "__main__":
    main()