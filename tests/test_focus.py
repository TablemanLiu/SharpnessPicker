"""对焦点解析：用固定 EXIF 字典验证各厂商换算规则。"""

from sharpnesspicker.domain.focus import extract_meta, focus_point_from_exif

SONY = {"FocusLocation": "6000 4000 3000 2000"}
CANON = {
    "ImageWidth": 6000, "ImageHeight": 4000,
    "AFAreaXPositions": "100 200 300", "AFAreaYPositions": "-50 -100 -150",
    "AFPointsInFocus": "2",
}
NIKON = {
    "ImageWidth": 6000, "ImageHeight": 4000,
    "AFImageWidth": 4000, "AFImageHeight": 2666,
    "AFAreaXPosition": 100, "AFAreaYPosition": 200,
}
OLYMPUS = {"ImageWidth": 6000, "ImageHeight": 4000, "FocusPosition": "1200 800"}
ROTATED = {
    "ImageWidth": 6000, "ImageHeight": 4000, "Orientation": "Rotate 90 CW",
    "AFAreaXPositions": "0 500", "AFAreaYPositions": "0 -300",
    "AFPointsInFocus": "2",
}


def test_sony_focus_location():
    assert focus_point_from_exif(SONY) == (3000, 2000)


def test_canon_center_plus_offset():
    # 中心 (3000, 2000) + 选中点 (200, -100)
    assert focus_point_from_exif(CANON) == (3200, 1900)


def test_nikon_af_image_offset():
    # pad = ((6000-4000)//2, (4000-2666)//2) = (1000, 667)
    assert focus_point_from_exif(NIKON) == (1100, 867)


def test_olympus_xy_string():
    assert focus_point_from_exif(OLYMPUS) == (1200, 800)


def test_rotated_canon_swaps_axes():
    x, y = focus_point_from_exif(ROTATED)
    assert x < 4000 and y < 6000  # 旋转后落在竖幅尺寸内


def test_missing_data_returns_none():
    assert focus_point_from_exif(None) is None
    assert focus_point_from_exif({}) is None


def test_swapped_axes_in_focus_location():
    # x 超出宽度、y 落在宽度内 → 说明宽高写反，应当交换
    assert focus_point_from_exif({"FocusLocation": "4000 6000 5000 2000"}) == (2000, 5000)


def test_extract_meta_filters_keys():
    meta = extract_meta({"ISO": 400, "FNumber": 1.8, "Unknown": "x"})
    assert meta == {"ISO": 400, "FNumber": 1.8}


def test_size_probe_used_when_exif_has_no_size():
    canon_no_size = {k: v for k, v in CANON.items() if not k.startswith("Image")}
    point = focus_point_from_exif(canon_no_size, size_probe=lambda: (6000, 4000))
    assert point == (3200, 1900)
