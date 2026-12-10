"""全分辨率图片缓存（2GB 上限）+ 后台预热线程。

模块级单例是有意为之：缓存要为所有页面共享，且必须在窗口生命周期内常驻。
"""
from __future__ import annotations

import threading

from PyQt5.QtGui import QImage

from ..core.logging import get_logger
from ..infra.imageio import load_image_rgb

log = get_logger(__name__)


_full_res_cache: dict[str, QImage] = {}
_full_res_size = 0
_FULL_RES_MAX = 2 * 1024 * 1024 * 1024
_full_res_lock = threading.Lock()
_full_res_stop = threading.Event()

def _cache_get(path):
    with _full_res_lock:
        return _full_res_cache.get(path)

def _cache_put(path, img):
    global _full_res_size
    sz = img.width() * img.height() * 3
    with _full_res_lock:
        if path in _full_res_cache:
            return
        _full_res_cache[path] = img
        _full_res_size += sz
        while _full_res_size > _FULL_RES_MAX and len(_full_res_cache) > 1:
            k, v = next(iter(_full_res_cache.items()))
            _full_res_size -= v.width() * v.height() * 3
            del _full_res_cache[k]

def _cache_evict(path) -> None:
    """删除某张图的缓存（文件被删/移走时调用）。"""
    global _full_res_size
    with _full_res_lock:
        img = _full_res_cache.pop(path, None)
        if img is not None:
            _full_res_size -= img.width() * img.height() * 3


def _cache_full():
    with _full_res_lock:
        return _full_res_size >= _FULL_RES_MAX

def _start_preload_thread(paths):
    """后台 daemon 线程：逐张解码存入 LRU 缓存，满 2GB 自动退出"""
    _full_res_stop.clear()
    def _run():
        for p in paths:
            if _full_res_stop.is_set() or _cache_full():
                break
            if _cache_get(p) is not None:
                continue
            try:
                rgb = load_image_rgb(p)
                if rgb is not None:
                    h, w = rgb.shape[:2]
                    img = QImage(rgb.data, w, h, w * 3, QImage.Format_RGB888).copy()
                    _cache_put(p, img)
            except Exception:
                pass
    t = threading.Thread(target=_run, daemon=True)
    t.start()
