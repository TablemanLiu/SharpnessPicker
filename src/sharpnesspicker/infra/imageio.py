"""图像读取与缩略图缓存（PIL / rawpy / numpy，不依赖 Qt）。"""

from __future__ import annotations

import base64
import io
import threading
from pathlib import Path

import numpy as np
from PIL import Image as PILImage
from PIL import ImageOps

from ..core.constants import DISK_THUMB_SIZE, RAW_EXTENSIONS
from ..core.logging import get_logger

log = get_logger(__name__)

try:  # RAW 支持是可选的
    import rawpy

    RAWPY_AVAILABLE = True
except ImportError:  # pragma: no cover - 取决于安装环境
    rawpy = None
    RAWPY_AVAILABLE = False


def is_raw(path: str | Path) -> bool:
    return Path(path).suffix.lower() in RAW_EXTENSIONS


def load_image_rgb(image_path: str | Path) -> np.ndarray:
    """加载任意图片为 RGB numpy 数组；RAW 走 rawpy，其余走 PIL（含 EXIF 方向纠正）。"""
    if is_raw(image_path) and RAWPY_AVAILABLE:
        with rawpy.imread(str(image_path)) as raw:
            return raw.postprocess(use_camera_wb=True, half_size=False, output_bps=8)
    with PILImage.open(image_path) as pil:
        try:
            transposed = ImageOps.exif_transpose(pil)
            if transposed is not None:
                pil = transposed
        except Exception:
            log.debug("EXIF 方向纠正失败: %s", image_path, exc_info=True)
        return np.array(pil.convert("RGB"))


def load_gray_32(image_path: str | Path) -> np.ndarray | None:
    """加载 32×32 灰度像素用于 pHash；RAW 用嵌入式 JPEG 缩略图（快约 10 倍）。"""
    if is_raw(image_path) and RAWPY_AVAILABLE:
        try:
            with rawpy.imread(str(image_path)) as raw:
                try:
                    thumb = raw.extract_thumb()
                    pil: PILImage.Image = PILImage.open(io.BytesIO(thumb.data)).convert("L")
                except Exception:
                    rgb = raw.postprocess(use_camera_wb=True, half_size=True, output_bps=8)
                    pil = PILImage.fromarray(rgb).convert("L")
        except Exception:
            log.warning("RAW 缩略图解码失败: %s", image_path, exc_info=True)
            return None
    else:
        try:
            with PILImage.open(image_path) as pil:
                try:
                    transposed = ImageOps.exif_transpose(pil)
                    if transposed is not None:
                        pil = transposed
                except Exception:
                    log.debug("EXIF 方向纠正失败: %s", image_path, exc_info=True)
                pil = pil.convert("L")
        except (OSError, ValueError):
            log.warning("图片打不开，pHash 跳过: %s", image_path, exc_info=True)
            return None
    try:
        return np.array(pil.resize((32, 32), PILImage.Resampling.LANCZOS), dtype=np.float64)
    except (ValueError, MemoryError):
        log.warning("pHash 像素缩放失败: %s", image_path, exc_info=True)
        return None


def region_to_base64(region: np.ndarray, size: int = 400) -> str:
    """numpy 区域 → 缩放 → JPEG → base64。"""
    buf = io.BytesIO()
    PILImage.fromarray(region).resize((size, size), PILImage.Resampling.LANCZOS).save(
        buf, "JPEG", quality=92)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def base64_to_region(b64: str) -> np.ndarray | None:
    """base64 → numpy RGB 数组；失败返回 None。"""
    try:
        img = PILImage.open(io.BytesIO(base64.b64decode(b64))).convert("RGB")
        return np.array(img)
    except (ValueError, OSError, MemoryError):
        log.debug("缩略图 base64 解码失败", exc_info=True)
        return None


class ThumbCache:
    """线程安全的缩略图内存缓存，容量满时按批淘汰最旧的条目。"""

    def __init__(self, max_entries: int = 1000, evict: int = 250):
        self._data: dict[tuple[str, int], np.ndarray | None] = {}
        self._lock = threading.Lock()
        self._max = max_entries
        self._evict = evict

    def has(self, path: str | Path, size: int) -> bool:
        with self._lock:
            return (str(path), size) in self._data

    def get(self, path: str | Path, size: int) -> np.ndarray | None | object:
        with self._lock:
            return self._data.get((str(path), size), _MISSING)

    def put(self, path: str | Path, size: int, arr: np.ndarray | None) -> None:
        with self._lock:
            if len(self._data) > self._max:
                for key in list(self._data)[: self._evict]:
                    del self._data[key]
            self._data[(str(path), size)] = arr

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


_MISSING = object()
_thumbs = ThumbCache()


def has_thumb(path: str | Path, size: int) -> bool:
    """缩略图是否已在内存缓存中（不触发解码，供界面线程快速判断）。"""
    return _thumbs.has(path, size)


def load_thumb(path: str | Path, size: int, result: dict | None = None) -> np.ndarray | None:
    """加载图片为居中裁切的正方形缩略图，RAW 用嵌入式 JPEG 加速，两级缓存。

    慢速解码在锁外进行：后台预热线程工作时不会阻塞界面线程的缓存查询。
    传入 result 时顺带把 300px 版本写回 result['full_thumb']（磁盘缓存复用）。
    """
    cached = _thumbs.get(path, size)
    if cached is not _MISSING:
        return cached  # type: ignore[return-value]  # 缓存值要么是数组要么是 None

    if result and result.get("full_thumb"):
        arr = base64_to_region(result["full_thumb"])
        if arr is not None and arr.size > 0:
            h, w = arr.shape[:2]
            if h != w:  # 旧缓存可能存的是未裁切原图
                side = min(h, w)
                arr = arr[(h - side) // 2:(h - side) // 2 + side,
                          (w - side) // 2:(w - side) // 2 + side]
            if arr.shape[0] != size:
                arr = np.array(PILImage.fromarray(arr).resize(
                    (size, size), PILImage.Resampling.NEAREST))
            _thumbs.put(path, size, arr)
            return arr

    pil: PILImage.Image
    if is_raw(path) and RAWPY_AVAILABLE:
        try:
            with rawpy.imread(str(path)) as raw:
                try:
                    thumb = raw.extract_thumb()
                    pil = PILImage.open(io.BytesIO(thumb.data))
                except Exception:
                    rgb = raw.postprocess(use_camera_wb=True, half_size=True, output_bps=8)
                    pil = PILImage.fromarray(rgb)
        except Exception:
            log.warning("缩略图解码失败: %s", path, exc_info=True)
            _thumbs.put(path, size, None)
            return None
    else:
        try:
            pil = PILImage.open(path)
        except (OSError, ValueError):
            log.warning("缩略图打开失败: %s", path, exc_info=True)
            _thumbs.put(path, size, None)
            return None

    try:
        transposed = ImageOps.exif_transpose(pil)
        if transposed is not None:
            pil = transposed
    except Exception:
        log.debug("EXIF 方向纠正失败: %s", path, exc_info=True)

    pil = pil.convert("RGB")
    w, h = pil.size
    side = min(w, h)
    box = ((w - side) // 2, (h - side) // 2, (w - side) // 2 + side, (h - side) // 2 + side)
    arr = np.array(pil.crop(box).resize((DISK_THUMB_SIZE, DISK_THUMB_SIZE),
                                        PILImage.Resampling.LANCZOS))
    if result is not None:
        result["full_thumb"] = region_to_base64(arr, DISK_THUMB_SIZE)
    if DISK_THUMB_SIZE != size:
        arr = np.array(PILImage.fromarray(arr).resize((size, size), PILImage.Resampling.NEAREST))
    _thumbs.put(path, size, arr)
    return arr
