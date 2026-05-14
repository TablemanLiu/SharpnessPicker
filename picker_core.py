import sys, os, time, json, shutil, threading, base64, io
os.environ['QWIDGETS_TIPS'] = '0'
import numpy as np
from pathlib import Path
from PIL import Image as PILImage

try:
    import rawpy; RAWPY_AVAILABLE = True
except ImportError:
    RAWPY_AVAILABLE = False

from PyQt5.QtGui import QPixmap, QImage
from PyQt5.QtCore import Qt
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

    def _grid_search_refine(self, rgb, coarse_center, refine_step=50, refine_range=200, sample_size=150):
        """在粗网格结果周围精细搜索"""
        h, w = rgb.shape[:2]
        cx, cy = coarse_center
        best_score, best_center = -1, coarse_center
        half = sample_size // 2
        x_start = max(half, cx - refine_range)
        x_end = min(w - half, cx + refine_range)
        y_start = max(half, cy - refine_range)
        y_end = min(h - half, cy + refine_range)
        for y in range(y_start, y_end, refine_step):
            for x in range(x_start, x_end, refine_step):
                region = rgb[y - half:y + half, x - half:x + half]
                score = self.calculate_sharpness(region)
                if score > best_score: best_score, best_center = score, (x, y)
        return best_center

    def _full_image_sharpness(self, rgb):
        """对整图计算拉普拉斯方差，返回 (分数, 图像中心)"""
        h, w = rgb.shape[:2]
        score = self.calculate_sharpness(rgb)
        return score, (w // 2, h // 2)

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

    def _process_one(self, file_path, manual_center, crop_size, grid_mode=0, use_exif=True):
        """grid_mode: 0=粗网格, 1=整图方差, 2=粗网格→精细搜索"""
        try:
            et = self._run_exiftool(file_path) if use_exif else None
            exif_ok = False
            focus_point = manual_center if manual_center else (self._exiftool_focus(file_path, et_data=et) if use_exif else None)
            exif_ok = (focus_point is not None)
            rgb = self._load_rgb(file_path) if (exif_ok is False or grid_mode == 1) else None

            if grid_mode == 1:
                # 整图方差：不依赖焦点，直接对全图评分
                sharpness, focus_point = self._full_image_sharpness(rgb)
                region = rgb  # 整图为 region
            else:
                if not exif_ok:
                    focus_point = self._grid_search_sharpest(file_path, rgb=rgb)
                    if grid_mode == 2:
                        focus_point = self._grid_search_refine(rgb, focus_point)
                    rgb = None  # extract_focus_region 会重新加载
                region = self.extract_focus_region(file_path, focus_point, size=crop_size, rgb=rgb)
                sharpness = self.calculate_sharpness(region)

            exif_info = self._exiftool_meta(file_path, et_data=et)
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
                      cancel_flag=None, crop_size=600, max_workers=4, grid_mode=0, use_exif=True):
        from concurrent.futures import ThreadPoolExecutor, as_completed
        self.results = []
        if not file_paths: return self.results
        n = len(file_paths); done = [0]
        with ThreadPoolExecutor(max_workers=max(min(max_workers, n), 1)) as ex:
            futs = {ex.submit(self._process_one, p, manual_center, crop_size, grid_mode, use_exif): p for p in file_paths}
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

