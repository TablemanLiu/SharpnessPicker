import sys, os, time, json, shutil, threading, base64, io, ctypes, atexit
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
import cv2
from ctypes import wintypes

class _SHFILEOPSTRUCTW(ctypes.Structure):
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
_thumb_lock = threading.Lock()
_CACHE_SIZE = 300  # 磁盘缓存固定尺寸

def _has_thumb(path, size):
    """缩略图是否已在内存缓存中（不触发解码，供界面线程快速判断）"""
    with _thumb_lock:
        return (path, size) in _thumb_cache

def _cache_store(key, arr):
    """线程安全地写入缩略图缓存（带分段清理）"""
    with _thumb_lock:
        if len(_thumb_cache) > 1000:
            for k in list(_thumb_cache.keys())[:250]:
                del _thumb_cache[k]
        _thumb_cache[key] = arr

def _load_thumb_fast(path, size, result=None):
    """加载图片为裁切方形的缩略图，RAW 用嵌入式 JPEG 加速（~10x），两级缓存。
    慢速解码在锁外进行：后台预热线程工作时不会阻塞界面线程的缓存查询。"""
    key = (path, size)
    with _thumb_lock:
        if key in _thumb_cache:
            return _thumb_cache[key]
    # 磁盘缓存（从 result 中读取）
    if result and result.get('full_thumb'):
        arr = base64_to_region(result['full_thumb'])
        if arr is not None and arr.size > 0:
            # 确保是正方形（旧缓存可能保存了完整原图，未裁切）
            h, w = arr.shape[:2]
            if h != w:
                side = min(h, w)
                top = (h - side) // 2; left = (w - side) // 2
                arr = arr[top:top + side, left:left + side]
            if arr.shape[0] != size:
                arr = np.array(PILImage.fromarray(arr).resize((size, size), PILImage.Resampling.NEAREST))
            _cache_store(key, arr)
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
            _cache_store(key, None); return None
    else:
        try:
            pil = PILImage.open(path)
        except Exception:
            _cache_store(key, None); return None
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
    _cache_store(key, arr)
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

    FO_RESTORE = 6
    FOF_NOCONFIRMATION = 0x10
    FOF_SILENT = 0x4
    FOF_NOERRORUI = 0x400
    buf = ctypes.create_unicode_buffer(file_path + '\0')
    op = _SHFILEOPSTRUCTW()
    op.wFunc = FO_RESTORE
    op.pFrom = ctypes.cast(buf, wintypes.LPCWSTR)
    op.fFlags = FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
    return ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) == 0

def move_to_recycle_bin(file_path):
    """将文件移动到 Windows 回收站, 成功返回 True"""
    import ctypes

    FO_DELETE = 3
    FOF_ALLOWUNDO = 0x40
    FOF_NOCONFIRMATION = 0x10
    FOF_SILENT = 0x4
    FOF_NOERRORUI = 0x400

    buf = ctypes.create_unicode_buffer(file_path + '\0')
    op = _SHFILEOPSTRUCTW()
    op.wFunc = FO_DELETE
    op.pFrom = ctypes.cast(buf, wintypes.LPCWSTR)
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
    return ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) == 0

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
# ExifTool 常驻会话
# ═══════════════════════════════════════════════════════════════════════

def _find_exiftool_path():
    """定位 exiftool 可执行文件（EXE 解压目录 / 程序目录 / 子目录）"""
    if getattr(sys, 'frozen', False) and hasattr(sys, '_MEIPASS'):
        meipass = sys._MEIPASS
        for exe_name in ['exiftool.exe', 'exiftool(-k).exe']:
            exe = os.path.join(meipass, exe_name)
            if os.path.exists(exe):
                return exe
        for entry in os.listdir(meipass):
            sub = os.path.join(meipass, entry)
            if os.path.isdir(sub):
                for exe_name in ['exiftool.exe', 'exiftool(-k).exe']:
                    exe = os.path.join(sub, exe_name)
                    if os.path.exists(exe):
                        return exe
    d = os.path.dirname(sys.executable if getattr(sys, 'frozen', False) else os.path.abspath(__file__))
    for exe_name in ['exiftool.exe', 'exiftool(-k).exe']:
        local = os.path.join(d, exe_name)
        if os.path.exists(local):
            return local
    if os.path.isdir(d):
        for entry in os.listdir(d):
            sub = os.path.join(d, entry)
            if os.path.isdir(sub):
                for exe_name in ['exiftool.exe', 'exiftool(-k).exe']:
                    exe = os.path.join(sub, exe_name)
                    if os.path.exists(exe):
                        return exe
    return None

_EXIFTOOL_PATH = None  # 定位结果缓存，避免反复扫目录


class ExifToolSession:
    """常驻 ExifTool 进程（-stay_open 模式），线程安全。

    相比每张/每批 spawn 一次子进程（Windows 约 50~150ms/次），
    常驻会话把 EXIF 读取变成一次 stdin 往返。响应超时或进程崩溃时
    自动重启并重试一次；彻底失败由调用方退回一次性子进程兜底。
    """
    def __init__(self):
        self._lock = threading.RLock()
        self._proc = None
        self._lines = None

    def _spawn(self):
        global _EXIFTOOL_PATH
        if not _EXIFTOOL_PATH:
            _EXIFTOOL_PATH = _find_exiftool_path()
        if not _EXIFTOOL_PATH:
            return False
        import subprocess, queue as _q
        try:
            self._proc = subprocess.Popen(
                [_EXIFTOOL_PATH, '-stay_open', 'True', '-@', '-'],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True, encoding='utf-8',
                errors='replace',
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except Exception:
            self._proc = None
            return False
        # charset=utf8：保证中文等非 ASCII 路径经 stdin 参数传递不乱码
        self._lines = _q.Queue()
        t = threading.Thread(target=self._pump, daemon=True)
        t.start()
        return True

    def _pump(self):
        """后台线程：持续把 stdout 行灌入队列，供带超时的同步读取"""
        try:
            for line in self._proc.stdout:
                self._lines.put(line.rstrip('\r\n'))
        except Exception:
            pass
        finally:
            self._lines.put(None)  # EOF 标记

    def _alive(self):
        return self._proc is not None and self._proc.poll() is None

    def _kill(self):
        try:
            if self._proc is not None and self._proc.poll() is None:
                self._proc.kill()
        except Exception:
            pass
        self._proc = None

    def read_json(self, args, timeout=60.0):
        """发送一条查询（如 ['-json', path1, path2...]），返回解析后的列表。

        失败返回 None（调用方自行兜底）；查询成功但无条目返回 []。
        """
        with self._lock:
            for attempt in range(2):  # 首次失败 → 重启 → 重试一次
                if not self._alive() and not self._spawn():
                    return None
                try:
                    w = self._proc.stdin
                    w.write('-charset\nfilename=utf8\n')  # 中文等非 ASCII 路径
                    for a in args:
                        w.write(str(a) + '\n')
                    w.write('-execute\n')
                    w.flush()
                    out = []
                    deadline = time.monotonic() + timeout
                    while True:
                        remain = deadline - time.monotonic()
                        if remain <= 0:
                            raise TimeoutError('exiftool 响应超时')
                        line = self._lines.get(timeout=remain)
                        if line is None:
                            raise IOError('exiftool 进程已退出')
                        if line.strip() == '{ready}':
                            break
                        out.append(line)
                    text = '\n'.join(out).strip()
                    return json.loads(text) if text else []
                except Exception:
                    self._kill()
            return None

    def close(self):
        with self._lock:
            try:
                if self._alive():
                    self._proc.stdin.write('-stay_open\nFalse\n')
                    self._proc.stdin.flush()
                    self._proc.wait(timeout=2)
            except Exception:
                pass
            self._kill()


_ET_SESSION = ExifToolSession()
atexit.register(_ET_SESSION.close)


# ═══════════════════════════════════════════════════════════════════════
# 算法层
# ═══════════════════════════════════════════════════════════════════════

class RawSharpnessPicker:
    def __init__(self):
        self.results = []

    def _find_exiftool(self):
        return _find_exiftool_path()

    def _run_exiftool(self, image_path):
        # 优先走常驻会话（一次 stdin 往返，无进程创建开销）
        try:
            data = _ET_SESSION.read_json(['-json', image_path], timeout=30)
            if data:
                return data[0]
            if data == []:
                return None  # 会话正常但读不到条目
        except Exception:
            pass
        # 兜底：会话不可用时退回一次性子进程
        try:
            import subprocess, json as _json
            exif = self._find_exiftool()
            if not exif: return None
            r = subprocess.run([exif, '-json', image_path], capture_output=True, text=True,
                               timeout=30, stdin=subprocess.DEVNULL,
                               creationflags=subprocess.CREATE_NO_WINDOW)
            return _json.loads(r.stdout)[0]
        except Exception: return None

    def _run_exiftool_batch(self, paths):
        """批量读取多张照片 EXIF：优先常驻会话（单次往返），失败退回分块子进程"""
        cache = {}
        norm_paths = [os.path.normpath(p) for p in paths]
        CH = 400  # 每条查询的文件数上限（控制单次输出体积）
        all_ok = True
        for i in range(0, len(norm_paths), CH):
            try:
                data = _ET_SESSION.read_json(['-json'] + norm_paths[i:i + CH], timeout=90)
            except Exception:
                data = None
            if data:
                for entry in data:
                    sf = entry.get('SourceFile', '')
                    if sf:
                        cache[os.path.normpath(sf)] = entry
            elif data is None:
                all_ok = False
        if all_ok or cache:
            return cache
        return self._run_exiftool_batch_legacy(norm_paths)

    def _run_exiftool_batch_legacy(self, paths):
        """旧实现兜底：按命令行长度限制分块，每块 spawn 一次进程"""
        try:
            import subprocess, json as _json
            exif = self._find_exiftool()
            if not exif: return {}
            cache = {}
            batch = []
            for p in paths:
                if len(' '.join(batch + [p])) > 7000:
                    r = subprocess.run([exif, '-json'] + batch, capture_output=True, text=True,
                                       timeout=60, stdin=subprocess.DEVNULL,
                                       creationflags=subprocess.CREATE_NO_WINDOW)
                    for entry in _json.loads(r.stdout):
                        cache[os.path.normpath(entry.get('SourceFile', ''))] = entry
                    batch = [p]
                else:
                    batch.append(p)
            if batch:
                r = subprocess.run([exif, '-json'] + batch, capture_output=True, text=True,
                                   timeout=60, stdin=subprocess.DEVNULL,
                                   creationflags=subprocess.CREATE_NO_WINDOW)
                for entry in _json.loads(r.stdout):
                    cache[os.path.normpath(entry.get('SourceFile', ''))] = entry
            return cache
        except Exception:
            return {}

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

    @staticmethod
    def _avail_memory_mb():
        """查询当前可用物理内存 (MB)"""
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]
            mem = MEMORYSTATUSEX()
            mem.dwLength = ctypes.sizeof(mem)
            kernel32.GlobalMemoryStatusEx(ctypes.byref(mem))
            return mem.ullAvailPhys // (1024 * 1024)
        except Exception:
            return 2048

    class _DynamicSema:
        """并发许可数可动态调整的信号量"""
        def __init__(self, initial=8):
            self._cond = threading.Condition()
            self._permits = initial
            self._avail = initial

        def acquire(self):
            with self._cond:
                while self._avail <= 0:
                    self._cond.wait()
                self._avail -= 1

        def release(self):
            with self._cond:
                if self._avail < self._permits:
                    self._avail += 1
                    self._cond.notify(1)

        def set_permits(self, n):
            with self._cond:
                n = max(1, n)
                if n > self._permits:
                    diff = n - self._permits
                    self._avail += diff
                    self._permits = n
                    for _ in range(diff):
                        self._cond.notify(1)
                else:
                    self._permits = n
                    if self._avail > self._permits:
                        self._avail = self._permits

    _raw_sema = _DynamicSema(8)
    _max_desired = 8  # 用户设定的并发数上限，由 ProcessingService 维护
    _dynamic_mode = True  # 是否启用内存自适应调控
    _current_permits = 8  # 当前实际许可数，供 UI 读取
    _DECODE_BUDGET_MB = 350  # 比例准入：每份解码许可的内存预算（MB）

    @classmethod
    def _update_max_desired(cls, n):
        cls._max_desired = max(1, n)

    def _load_rgb(self, image_path, as_bgr=False):
        self._raw_sema.acquire()
        try:
            rgb = load_image_rgb(image_path)
            return rgb[:, :, ::-1].copy() if as_bgr else rgb
        finally:
            self._raw_sema.release()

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
            del rgb
            # 必须拷贝：切片视图会引用整幅解码原图的缓冲区，不拷贝的话
            # 结果列表持有 region 期间，每张照片完整解码的内存无法释放
            return region.copy()
        except Exception as e:
            print(f"提取区域失败 {image_path}: {e}")
            return None

    def calculate_sharpness(self, image_region):
        if image_region is None: return 0
        # Tenengrad：Sobel 梯度能量。float32 足够且比 float64 省一半临时缓冲
        gray = cv2.cvtColor(image_region, cv2.COLOR_RGB2GRAY).astype(np.float32)
        gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
        return float(np.sum(gx.astype(np.float64)**2 + gy.astype(np.float64)**2))

    @staticmethod
    def _wavelet_denoise(ch, threshold):
        """单通道 2D Haar 小波软阈值降噪"""
        h, w = ch.shape
        if h < 2 or w < 2:
            return ch
        h2, w2 = h - h % 2, w - w % 2
        ch2 = ch[:h2, :w2]
        # 前向 Haar DWT
        LL = (ch2[0::2, 0::2] + ch2[0::2, 1::2] + ch2[1::2, 0::2] + ch2[1::2, 1::2]) * 0.25
        LH = (ch2[0::2, 0::2] + ch2[1::2, 0::2] - ch2[0::2, 1::2] - ch2[1::2, 1::2]) * 0.25
        HL = (ch2[0::2, 0::2] - ch2[1::2, 0::2] + ch2[0::2, 1::2] - ch2[1::2, 1::2]) * 0.25
        HH = (ch2[0::2, 0::2] - ch2[1::2, 0::2] - ch2[0::2, 1::2] + ch2[1::2, 1::2]) * 0.25
        # 软阈值
        LH = np.maximum(0, np.abs(LH) - threshold) * np.sign(LH)
        HL = np.maximum(0, np.abs(HL) - threshold) * np.sign(HL)
        HH = np.maximum(0, np.abs(HH) - threshold) * np.sign(HH)
        # 逆 Haar DWT
        recon = np.zeros((h2, w2), dtype=np.float32)
        recon[0::2, 0::2] = LL + LH + HL + HH
        recon[0::2, 1::2] = LL - LH + HL - HH
        recon[1::2, 0::2] = LL + LH - HL - HH
        recon[1::2, 1::2] = LL - LH - HL + HH
        # 若原图奇数尺寸，补回最后一行/列
        if recon.shape != (h, w):
            result = np.zeros((h, w), dtype=np.float32)
            result[:h2, :w2] = recon
            result[:h2, w2:] = recon[:, -1:]   # 补右侧
            result[h2:, :w2] = recon[-1:, :]   # 补底部
            result[h2:, w2:] = recon[-1, -1]   # 补右下角
            return result
        return recon

    @staticmethod
    def _apply_guided(gray, img, r, eps):
        """以 gray 为引导图对 RGB img 做导向滤波"""
        out = np.zeros_like(img)
        for c in range(3):
            mI = cv2.boxFilter(gray, -1, (r, r))
            mp = cv2.boxFilter(img[:,:,c], -1, (r, r))
            mIp = cv2.boxFilter(gray * img[:,:,c], -1, (r, r))
            mII = cv2.boxFilter(gray * gray, -1, (r, r))
            cov = mIp - mI * mp
            var = mII - mI * mI
            a = cov / (var + eps)
            b = mp - a * mI
            ma = cv2.boxFilter(a, -1, (r, r))
            mb = cv2.boxFilter(b, -1, (r, r))
            out[:,:,c] = ma * gray + mb
        return np.clip(out, 0, 255).astype(np.uint8)

    def _denoise(self, region, mode, strength):
        """对裁切区域降噪，mode: 0=无 1=双边 2=导向 3=小波+导向 4=NLM; strength: 0-100"""
        if mode == 0 or strength <= 0:
            return region
        if mode == 1:
            d = max(3, strength // 4 * 2 + 1)
            sc = max(1, strength * 2)
            ss = max(1, strength // 10)
            return cv2.bilateralFilter(region, d, sc, ss)
        elif mode == 2:
            r = max(3, strength // 10 * 2 + 1)
            eps = max(10, strength ** 2)
            f = region.astype(np.float32)
            gray = 0.2989 * f[:,:,0] + 0.5870 * f[:,:,1] + 0.1140 * f[:,:,2]
            return self._apply_guided(gray, f, r, eps)
        elif mode == 3:
            # Haar 小波软阈值 → 导向滤波
            threshold = max(1, strength * 0.8)
            f = region.astype(np.float32)
            out = np.zeros_like(f)
            for c in range(3):
                out[:,:,c] = self._wavelet_denoise(f[:,:,c], threshold)
            r = max(3, strength // 15 * 2 + 1)
            eps = max(10, strength * strength)
            gray = 0.2989 * out[:,:,0] + 0.5870 * out[:,:,1] + 0.1140 * out[:,:,2]
            return self._apply_guided(gray, out, r, eps)
        elif mode == 4:
            h = max(1, strength * 0.5)
            return cv2.fastNlMeansDenoisingColored(region, None, h, h, 7, 21)
        return region

    def align_center(self, ref_region, target_path, target_center, crop_size, rgb=None):
        """全图模板匹配对齐：降采样 → matchTemplate
        若外部已解码 rgb（numpy 数组），传入避免重复解码。
        返回 (校正后焦点, rgb或None) —— rgb 供调用方复用做区域裁切。"""
        cx, cy = target_center
        try:
            _own_rgb = rgb is None
            if _own_rgb:
                rgb = self._load_rgb(target_path)
            if rgb is None:
                return target_center, None
            h, w = rgb.shape[:2]
            scale = min(2000 / w, 2000 / h, 1.0)
            small = cv2.resize(rgb, None, fx=scale, fy=scale) if scale < 1 else rgb
            ref = cv2.resize(ref_region, None, fx=scale, fy=scale) if scale < 1 else ref_region
            sg = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
            rg = cv2.cvtColor(ref, cv2.COLOR_RGB2GRAY)
            tm = cv2.matchTemplate(sg, rg, cv2.TM_CCOEFF_NORMED)
            _, conf, _, loc = cv2.minMaxLoc(tm)
            del small
            if _own_rgb:
                del rgb
                rgb = None
            if conf > 0.25:
                nc_x = (loc[0] + ref.shape[1] // 2) / scale
                nc_y = (loc[1] + ref.shape[0] // 2) / scale
                dx, dy = int(nc_x - cx), int(nc_y - cy)
                return (cx + dx, cy + dy), rgb
        except Exception:
            pass
        return target_center, None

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
                _tag = " 对齐" if align_ref is not None else ""
                print(f"[计时]{_tag} {os.path.basename(file_path)}: "
                      f"EXIF={_t_exif-_t0:.2f}s 解码={_t_decode-_t_exif:.2f}s"
                      f" 对齐={_t_align-_t_decode:.2f}s"
                      f" 裁切评分={_t_meta-_t_align:.2f}s"
                      f" 总计={_total:.2f}s")
            return {'path': file_path, 'name': os.path.basename(file_path),
                    'focus_point': focus_point, 'exif_info': exif_info,
                    'sharpness': sharpness, 'region': region,
                    'crop_size': crop_size, 'exif_success': exif_ok}
        except Exception:
            import traceback; traceback.print_exc()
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
        from picker_service import ProcessingService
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
        """output_mode: 0=待删除文件夹, 1=回收站, 2=自定义路径
        keep_n: 保留前几张（默认 1）
        返回 (移动数量, [(原始路径, 目标路径)])"""
        if not self.results or keep_n < 1: return (0, [])
        keep_n = min(keep_n, len(self.results))
        best_path = self.results[0]['path']
        count = 0; moved = []
        if output_mode == 2 and custom_path:
            os.makedirs(custom_path, exist_ok=True)
        for result in self.results[keep_n:]:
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

