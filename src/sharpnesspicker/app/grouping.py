"""pHash 分组的应用层封装：组合「读像素」与「算哈希」。"""

from __future__ import annotations

from ..core.logging import get_logger
from ..domain.grouping import hamming_distance, phash_from_gray
from ..infra.imageio import load_gray_32

log = get_logger(__name__)

__all__ = ["phash", "hamming_distance"]


def phash(path) -> int | None:
    """算一张照片的感知哈希；解码失败返回 None。"""
    return phash_from_gray(load_gray_32(path))
