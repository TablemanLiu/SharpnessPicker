"""ProcessingParams：不可变、可派生、能接旧 dict。"""

from sharpnesspicker.app.params import ProcessingParams


def test_defaults():
    params = ProcessingParams()
    assert params.crop_size > 0
    assert params.detect_mode == 0
    assert params.manual_center is None


def test_overridden_returns_new_instance():
    base = ProcessingParams(crop_size=600, detect_mode=1)
    changed = base.overridden(crop_size=800)
    assert changed is not base
    assert changed.crop_size == 800
    assert base.crop_size == 600          # 原对象不受影响
    assert changed.detect_mode == 1


def test_without_alignment_clears_ref():
    base = ProcessingParams(align_ref=object(), align_ref_path="a.jpg")
    assert base.without_alignment().align_ref is None
    assert base.align_ref is not None      # 原对象保留
    # 本来就没有参考区域时原样返回同一个对象，省一次分配
    empty = ProcessingParams()
    assert empty.without_alignment() is empty


def test_to_dict_drops_runtime_fields():
    data = ProcessingParams(align_ref=object(), et_cache={"a": 1}).to_dict()
    assert "align_ref" not in data
    assert "et_cache" not in data
    assert data["crop_size"] == 600


def test_from_mapping_accepts_dict_and_ignores_unknown():
    params = ProcessingParams.from_mapping({"crop_size": 800, "obsolete_key": 1})
    assert params.crop_size == 800


def test_from_mapping_normalizes_manual_center():
    params = ProcessingParams.from_mapping({"manual_center": [100, 200]})
    assert params.manual_center == (100, 200)


def test_from_mapping_passthrough():
    original = ProcessingParams(crop_size=500)
    assert ProcessingParams.from_mapping(original) is original
