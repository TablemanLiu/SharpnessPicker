"""清晰度评分：Tenengrad（Sobel 梯度能量）。

注意：历史文档里写的「Laplacian 方差」与实现不符，实际算法是 Sobel 梯度平方和，
对焦准、边缘锐的照片得分更高，且对曝光总体呈正相关。纯 numpy/cv2，无 Qt。
"""

from __future__ import annotations

import cv2
import numpy as np


def tenengrad_score(region: np.ndarray | None) -> float:
    """对 RGB 裁切区域算梯度能量。float32 足够且比 float64 省一半临时缓冲。"""
    if region is None:
        return 0.0
    gray = cv2.cvtColor(region, cv2.COLOR_RGB2GRAY).astype(np.float32)
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    return float(np.sum(gx.astype(np.float64) ** 2 + gy.astype(np.float64) ** 2))


def full_image_score(rgb: np.ndarray) -> tuple[float, tuple[int, int]]:
    """整图评分（无法确定对焦点时的兜底模式），返回 (分数, 图像中心)。"""
    h, w = rgb.shape[:2]
    return tenengrad_score(rgb), (w // 2, h // 2)
