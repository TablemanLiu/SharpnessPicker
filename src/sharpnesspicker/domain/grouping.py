"""感知哈希（pHash）：只做纯计算，像素由调用方提供。

原 picker_core 里的 group_photos_by_phash 已无任何调用点（PhashWorker 用的是
滑动窗口分组），重构时删除，避免两份分组逻辑各自演化。
"""

from __future__ import annotations

import numpy as np

_HASH_SIZE = 8


def _dct_matrix(n: int) -> np.ndarray:
    """DCT-II 变换矩阵。"""
    mat = np.zeros((n, n), dtype=np.float64)
    for k in range(n):
        for i in range(n):
            mat[k, i] = np.cos(np.pi * k * (2 * i + 1) / (2 * n))
    mat[0, :] *= np.sqrt(1.0 / n)
    mat[1:, :] *= np.sqrt(2.0 / n)
    return mat


_DCT_32: np.ndarray | None = None


def phash_from_gray(pixels: np.ndarray | None, hash_size: int = _HASH_SIZE) -> int | None:
    """32×32 灰度像素 → DCT 感知哈希（整数）。pixels 为 None 时返回 None。"""
    global _DCT_32
    if pixels is None:
        return None
    if _DCT_32 is None:
        _DCT_32 = _dct_matrix(32)
    dct = _DCT_32 @ pixels @ _DCT_32.T
    low = dct[:hash_size, :hash_size]
    bits = (low > np.median(low)).flatten()
    return sum(int(bits[i]) << i for i in range(len(bits)))


def hamming_distance(h1: int, h2: int) -> int:
    return (h1 ^ h2).bit_count()
