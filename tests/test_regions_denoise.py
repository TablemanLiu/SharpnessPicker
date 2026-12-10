"""区域裁切与降噪：边界、拷贝语义、各模式不崩。"""

import numpy as np

from sharpnesspicker.domain import denoise
from sharpnesspicker.domain.regions import center_square, crop_focus_region


def _rgb(h=300, w=400):
    return np.random.default_rng(0).integers(0, 255, (h, w, 3), dtype=np.uint8)


def test_crop_returns_requested_size():
    region = crop_focus_region(_rgb(), (200, 150), 100)
    assert region.shape == (100, 100, 3)


def test_crop_is_copy_not_view():
    rgb = _rgb()
    region = crop_focus_region(rgb, (200, 150), 100)
    region[0, 0, 0] = 255
    assert not np.array_equal(region, rgb[100:200, 150:250])


def test_crop_pads_at_corner():
    region = crop_focus_region(_rgb(), (0, 0), 100)
    assert region.shape == (100, 100, 3)
    # 对焦点在左上角：原图内容落在左上 50×50，其余补零
    assert region[99, 99].tolist() == [0, 0, 0]
    assert region[0, 0].tolist() != [0, 0, 0]


def test_center_square_matches_min_side():
    square = center_square(_rgb(300, 400))
    assert square.shape == (300, 300, 3)


def test_denoise_off_is_identity():
    rgb = _rgb(64, 64)
    assert denoise.denoise_region(rgb, denoise.NOISE_OFF, 50) is rgb


def test_all_denoise_modes_run():
    rgb = _rgb(80, 80)
    for mode in (denoise.NOISE_BILATERAL, denoise.NOISE_GUIDED,
                 denoise.NOISE_WAVELET_GUIDED, denoise.NOISE_NLM):
        out = denoise.denoise_region(rgb, mode, 30)
        assert out.shape == rgb.shape
        assert out.dtype == np.uint8


def test_wavelet_handles_odd_size():
    channel = np.random.default_rng(1).random((33, 33)).astype(np.float32) * 255
    out = denoise.wavelet_denoise(channel, 5.0)
    assert out.shape == channel.shape
