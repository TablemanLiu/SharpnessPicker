"""区域裁切：以对焦点为中心取出正方形区域。"""

from __future__ import annotations

import numpy as np


def crop_focus_region(rgb: np.ndarray, point: tuple[int, int], size: int) -> np.ndarray:
    """以 point 为中心裁出 size×size 区域；越界部分补零，边缘拉伸到整尺寸。

    返回的一定是新数组（copy）：切片视图会引用整幅解码原图的缓冲区，
    结果列表持有 region 期间，每张照片的完整解码内存都无法释放。
    """
    h, w = rgb.shape[:2]
    x, y = point
    x, y = max(0, min(int(x), w - 1)), max(0, min(int(y), h - 1))
    left, right = max(0, x - size // 2), min(w, x + size // 2)
    top, bottom = max(0, y - size // 2), min(h, y + size // 2)
    region = rgb[top:bottom, left:right]
    if region.shape[0] < size or region.shape[1] < size:
        padded = np.zeros((size, size, 3), dtype=np.uint8)
        padded[: region.shape[0], : region.shape[1]] = region
        region = padded
    return region.copy()


def center_square(rgb: np.ndarray) -> np.ndarray:
    """取整图中央的最大正方形（整图模式的缩略图来源）。"""
    h, w = rgb.shape[:2]
    side = min(h, w)
    top = (h - side) // 2
    left = (w - side) // 2
    return rgb[top:top + side, left:left + side].copy()
