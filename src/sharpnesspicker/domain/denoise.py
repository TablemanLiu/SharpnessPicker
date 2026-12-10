"""降噪：双边 / 导向滤波 / Haar 小波软阈值 / NLM 四种模式。

mode: 0=不降噪 1=双边 2=导向 3=小波+导向 4=NLM；strength: 0-100
"""

from __future__ import annotations

import cv2
import numpy as np

NOISE_OFF = 0
NOISE_BILATERAL = 1
NOISE_GUIDED = 2
NOISE_WAVELET_GUIDED = 3
NOISE_NLM = 4

_LUMA = (0.2989, 0.5870, 0.1140)


def wavelet_denoise(channel: np.ndarray, threshold: float) -> np.ndarray:
    """单通道 2D Haar 小波软阈值降噪。"""
    h, w = channel.shape
    if h < 2 or w < 2:
        return channel
    h2, w2 = h - h % 2, w - w % 2
    ch2 = channel[:h2, :w2]

    # 前向 Haar DWT
    ll = (ch2[0::2, 0::2] + ch2[0::2, 1::2] + ch2[1::2, 0::2] + ch2[1::2, 1::2]) * 0.25
    lh = (ch2[0::2, 0::2] + ch2[1::2, 0::2] - ch2[0::2, 1::2] - ch2[1::2, 1::2]) * 0.25
    hl = (ch2[0::2, 0::2] - ch2[1::2, 0::2] + ch2[0::2, 1::2] - ch2[1::2, 1::2]) * 0.25
    hh = (ch2[0::2, 0::2] - ch2[1::2, 0::2] - ch2[0::2, 1::2] + ch2[1::2, 1::2]) * 0.25

    # 软阈值
    lh = np.maximum(0, np.abs(lh) - threshold) * np.sign(lh)
    hl = np.maximum(0, np.abs(hl) - threshold) * np.sign(hl)
    hh = np.maximum(0, np.abs(hh) - threshold) * np.sign(hh)

    # 逆 Haar DWT
    recon = np.zeros((h2, w2), dtype=np.float32)
    recon[0::2, 0::2] = ll + lh + hl + hh
    recon[0::2, 1::2] = ll - lh + hl - hh
    recon[1::2, 0::2] = ll + lh - hl - hh
    recon[1::2, 1::2] = ll - lh - hl + hh

    if recon.shape != (h, w):  # 奇数尺寸：补回最后一行/列
        result = np.zeros((h, w), dtype=np.float32)
        result[:h2, :w2] = recon
        result[:h2, w2:] = recon[:, -1:]
        result[h2:, :w2] = recon[-1:, :]
        result[h2:, w2:] = recon[-1, -1]
        return result
    return recon


def guided_filter(gray: np.ndarray, img: np.ndarray, radius: int, eps: float) -> np.ndarray:
    """以 gray 为引导图对 RGB img 做导向滤波（逐通道）。"""
    out = np.zeros_like(img)
    for c in range(3):
        m_i = cv2.boxFilter(gray, -1, (radius, radius))
        m_p = cv2.boxFilter(img[:, :, c], -1, (radius, radius))
        m_ip = cv2.boxFilter(gray * img[:, :, c], -1, (radius, radius))
        m_ii = cv2.boxFilter(gray * gray, -1, (radius, radius))
        cov = m_ip - m_i * m_p
        var = m_ii - m_i * m_i
        a = cov / (var + eps)
        b = m_p - a * m_i
        out[:, :, c] = cv2.boxFilter(a, -1, (radius, radius)) * gray + \
            cv2.boxFilter(b, -1, (radius, radius))
    return np.clip(out, 0, 255).astype(np.uint8)


def _luma(f: np.ndarray) -> np.ndarray:
    return _LUMA[0] * f[:, :, 0] + _LUMA[1] * f[:, :, 1] + _LUMA[2] * f[:, :, 2]


def denoise_region(region: np.ndarray, mode: int, strength: int) -> np.ndarray:
    """按模式对裁切区域降噪，返回新的 uint8 数组。"""
    if mode == NOISE_OFF or strength <= 0:
        return region

    if mode == NOISE_BILATERAL:
        d = max(3, strength // 4 * 2 + 1)
        return cv2.bilateralFilter(region, d, max(1, strength * 2), max(1, strength // 10))

    if mode == NOISE_GUIDED:
        r = max(3, strength // 10 * 2 + 1)
        f = region.astype(np.float32)
        return guided_filter(_luma(f), f, r, max(10, strength ** 2))

    if mode == NOISE_WAVELET_GUIDED:
        threshold = max(1, strength * 0.8)
        f = region.astype(np.float32)
        filtered = np.zeros_like(f)
        for c in range(3):
            filtered[:, :, c] = wavelet_denoise(f[:, :, c], threshold)
        r = max(3, strength // 15 * 2 + 1)
        return guided_filter(_luma(filtered), filtered, r, max(10, strength * strength))

    if mode == NOISE_NLM:
        h = max(1, strength * 0.5)
        return cv2.fastNlMeansDenoisingColored(region, None, h, h, 7, 21)

    return region
