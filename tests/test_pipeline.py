"""端到端：用临时图片跑完整处理管线（不需要 Qt、不需要 ExifTool）。"""

import numpy as np
import pytest
from PIL import Image

from sharpnesspicker.app.params import ProcessingParams
from sharpnesspicker.app.pipeline import RawSharpnessPicker


@pytest.fixture()
def photo_pair(tmp_path):
    """同一构图的两张图：一张清晰、一张模糊。"""
    rng = np.random.default_rng(7)
    y, x = np.mgrid[0:360, 0:360]
    checker = (((x // 6) + (y // 6)) % 2).astype(np.uint8) * 255
    base = np.dstack([checker, checker[::-1], checker]).astype(np.uint8)

    sharp = tmp_path / "sharp.png"
    blurred = tmp_path / "blur.png"
    Image.fromarray(base).save(sharp)

    blurred_arr = base.astype(np.float32)
    for _ in range(6):  # 用盒式均值反复模糊，避免依赖 cv2 的滤波参数
        blurred_arr = (blurred_arr + np.roll(blurred_arr, 1, 0)
                       + np.roll(blurred_arr, 1, 1) + np.roll(blurred_arr, 1, (0, 1))) / 4
    Image.fromarray(blurred_arr.astype(np.uint8)).save(blurred)
    return [str(sharp), str(blurred)]


def test_process_files_ranks_sharp_first(photo_pair):
    picker = RawSharpnessPicker()
    params = ProcessingParams(crop_size=200, detect_mode=1, use_exif=False)
    results = picker.process_files(photo_pair, params, max_workers=2)

    assert len(results) == 2
    names = [r["name"] for r in results]
    assert names[0] == "sharp.png"          # 结果已按清晰度降序
    assert results[0]["sharpness"] > results[1]["sharpness"]
    # 整图模式（detect_mode=1）的缩略区域是整图中央最大正方形，不受 crop_size 影响
    assert results[0]["region"].shape == (360, 360, 3)


def test_missing_exiftool_degrades_gracefully(photo_pair):
    """use_exif=True 但没有 ExifTool 时，走整图模式而不是抛异常。"""
    picker = RawSharpnessPicker()
    params = ProcessingParams(crop_size=120, detect_mode=1, use_exif=True)
    results = picker.process_files(photo_pair[:1], params, max_workers=1)
    assert results and results[0]["sharpness"] >= 0
    assert results[0]["exif_success"] is False


def test_unreadable_file_marks_error(tmp_path):
    broken = tmp_path / "broken.png"
    broken.write_bytes(b"not an image")
    picker = RawSharpnessPicker()
    params = ProcessingParams(detect_mode=1, use_exif=False)
    results = picker.process_files([str(broken)], params)
    assert results[0]["sharpness"] < 0
    assert results[0].get("error") is True
