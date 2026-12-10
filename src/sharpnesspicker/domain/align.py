"""偏移校正：用参考区域在降采样后的整图上做模板匹配，修正相机移动/手抖。"""

from __future__ import annotations

import cv2
import numpy as np

from ..core.constants import ALIGN_MAX_SIDE, ALIGN_MIN_CONFIDENCE
from ..core.logging import get_logger

log = get_logger(__name__)


def match_offset(ref_region: np.ndarray, rgb: np.ndarray,
                 target_center: tuple[int, int]) -> tuple[tuple[int, int], bool]:
    """把 target_center 校正到参考区域在 rgb 中的实际位置。

    返回 (新中心, 是否可信)。可信度不足时原样返回 target_center。
    """
    cx, cy = target_center
    if ref_region is None or rgb is None:
        return target_center, False
    try:
        h, w = rgb.shape[:2]
        scale = min(ALIGN_MAX_SIDE / w, ALIGN_MAX_SIDE / h, 1.0)
        if scale < 1:
            small = cv2.resize(rgb, None, fx=scale, fy=scale)
            ref = cv2.resize(ref_region, None, fx=scale, fy=scale)
        else:
            small, ref = rgb, ref_region
        gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
        ref_gray = cv2.cvtColor(ref, cv2.COLOR_RGB2GRAY)
        heat = cv2.matchTemplate(gray, ref_gray, cv2.TM_CCOEFF_NORMED)
        _, confidence, _, loc = cv2.minMaxLoc(heat)
        if scale < 1:
            del small
        if confidence > ALIGN_MIN_CONFIDENCE:
            new_cx = (loc[0] + ref.shape[1] // 2) / scale
            new_cy = (loc[1] + ref.shape[0] // 2) / scale
            return (cx + int(new_cx - cx), cy + int(new_cy - cy)), True
        log.debug("模板匹配置信度不足 %.3f，沿用原对焦点", confidence)
    except (cv2.error, ValueError, MemoryError):
        log.warning("模板匹配失败，沿用原对焦点", exc_info=True)
    return target_center, False
