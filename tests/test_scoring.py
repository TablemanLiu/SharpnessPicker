"""清晰度评分的性质测试：只依赖 numpy/cv2，不需要 Qt。"""

import cv2
import numpy as np

from sharpnesspicker.domain.scoring import full_image_score, tenengrad_score


def _pattern(size=240, blur=False):
    """高对比棋盘格 + 固定噪声，作为「清晰图」样本。"""
    y, x = np.mgrid[0:size, 0:size]
    checker = (((x // 8) + (y // 8)) % 2).astype(np.uint8) * 255
    rgb = np.dstack([checker] * 3)
    if blur:
        rgb = cv2.GaussianBlur(rgb, (21, 21), 0)
    return rgb


def test_sharp_beats_blurred():
    assert tenengrad_score(_pattern()) > tenengrad_score(_pattern(blur=True))


def test_flat_image_scores_zero():
    flat = np.full((120, 120, 3), 128, dtype=np.uint8)
    assert tenengrad_score(flat) == 0.0


def test_none_returns_zero():
    assert tenengrad_score(None) == 0.0


def test_full_image_score_returns_center():
    rgb = _pattern(160)
    score, center = full_image_score(rgb)
    assert score > 0
    assert center == (80, 80)
