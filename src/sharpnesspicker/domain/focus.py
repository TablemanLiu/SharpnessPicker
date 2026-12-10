"""对焦点解析：把各厂商的 EXIF/MakerNote 字段换算成整图像的像素坐标。

纯函数，不读文件、不碰 Qt —— 需要的图像尺寸由调用方传入或通过 size_probe 提供，
因此可以用固定的 EXIF 字典直接做单元测试。
"""

from __future__ import annotations

from typing import Callable

Point = tuple[int, int]

_META_KEYS = [
    "FocusLocation", "FocusFrameSize", "AFPointSelected",
    "AFAreaXPosition", "AFAreaYPosition", "FocusPosition",
    "AFImageWidth", "AFImageHeight", "AFPointsInFocus",
    "FNumber", "ExposureTime", "ISO", "FocalLength",
    "AFPointSelected", "AFAreaMode", "AFAreaXPos", "AFAreaYPos",
    "AFXPosition", "AFYPosition", "AFAreaXPositions", "AFAreaYPositions",
    "AFPointsSelected",
    "AFAreaXPosition", "AFAreaYPosition",
]


def focus_point_from_exif(et_data: dict | None, image_size: tuple[int, int] | None = None,
                          size_probe: Callable[[], tuple[int, int] | None] | None = None) -> Point | None:
    """把 EXIF/MakerNote 字典换算成整图像素坐标 (x, y)；无法确定时返回 None。

    image_size: 调用方已知的图像尺寸 (宽, 高)
    size_probe: 懒加载尺寸的回调（避免为了取尺寸而强制解码）
    """
    d = et_data
    if not d:
        return None

    # Sony: FocusLocation = "imageWidth imageHeight focusX focusY" (Tag 0x202a)
    fl = d.get('FocusLocation')
    if fl and isinstance(fl, str):
        parts = fl.strip().split()
        if len(parts) >= 4:
            rw, rh, fx, fy = int(parts[0]), int(parts[1]), int(parts[2]), int(parts[3])
            if 0 < fx < rw and 0 < fy < rh: return (fx, fy)
            if 0 < fy < rw and 0 < fx < rh: return (fy, fx)

    # 获取图像尺寸（用 ImageWidth，偏移量基于整图中心）
    iw = int(float(str(d.get('ImageWidth',
             d.get('AFImageWidth', d.get('SourceImageWidth', 0))))))
    ih = int(float(str(d.get('ImageHeight',
             d.get('AFImageHeight', d.get('SourceImageHeight', 0))))))
    if iw <= 0 or ih <= 0:
        size = image_size
        if size is None and size_probe is not None:
            size = size_probe()
        if size:
            iw, ih = int(size[0]), int(size[1])

    # Nikon: AF 绝对坐标，以 AF 图像左上角为原点
    # 用法: finalXY = AFAreaXY + padXY, 其中 pad = (整图 - AF图) / 2
    afw = int(float(str(d.get('AFImageWidth', 0))))
    afh = int(float(str(d.get('AFImageHeight', 0))))
    nkx = d.get('AFAreaXPosition')
    nky = d.get('AFAreaYPosition')
    if nkx is not None and nky is not None and afw > 0 and afh > 0:
        try:
            nkx, nky = int(float(str(nkx))), int(float(str(nky)))
            padx = (iw - afw) // 2
            pady = (ih - afh) // 2
            fx = nkx + padx
            fy = nky + pady
            if 0 < fx < iw and 0 < fy < ih:
                return (fx, fy)
        except (ValueError, TypeError, AttributeError):
            pass

    # Canon: 偏移量是像素值，以图像中心为原点 (X向右, Y向下为正)
    # 用法: FocusXY = CenterXY + OffsetXY
    afx_arr = d.get('AFAreaXPositions', '')
    afy_arr = d.get('AFAreaYPositions', '')
    if afx_arr and afy_arr and iw > 0 and ih > 0:
        try:
            xs = list(map(int, afx_arr.split()))
            ys = list(map(int, afy_arr.split()))
            n_pts = min(len(xs), len(ys))
            # 获取合焦的点索引（AFPointsInFocus 为1-based）
            af_focus = d.get('AFPointsInFocus', '')
            focus_idx = []
            if isinstance(af_focus, int):
                if af_focus >= 1: focus_idx = [af_focus - 1]
            elif isinstance(af_focus, str) and af_focus.strip():
                focus_idx = [int(x) - 1 for x in af_focus.replace(',', ' ').split() if x.strip().isdigit()]
            # 单点模式回退到 AFPointsSelected
            if not focus_idx:
                af_sel = d.get('AFPointsSelected', '')
                if isinstance(af_sel, int):
                    if af_sel >= 1: focus_idx = [af_sel - 1]
                elif isinstance(af_sel, str) and af_sel.strip():
                    focus_idx = [int(x) - 1 for x in af_sel.replace(',', ' ').split() if x.strip().isdigit()]
            # Flexizone Single: 值为0但数据在索引0（ValidAFPoints=1）
            if not focus_idx and xs and (xs[0] != 0 or ys[0] != 0):
                focus_idx = [0]
            # 从 AFAreaXPositions 取偏移量（像素），加图像中心得最终坐标
            sx = [xs[i] for i in focus_idx if 0 <= i < n_pts]
            sy = [ys[i] for i in focus_idx if 0 <= i < n_pts]
            if sx and sy:
                sx.sort(); sy.sort()
                cx, cy = sx[len(sx)//2], sy[len(sy)//2]
                fx = iw // 2 + cx
                fy = ih // 2 + cy
                # 对齐 rawpy.postprocess auto_rotate
                orient = d.get('Orientation', '')
                if '90 CW' in orient:
                    fx, fy = fy, iw - 1 - fx
                    if 0 < fx < ih and 0 < fy < iw:
                        return (fx, fy)
                elif 0 < fx < iw and 0 < fy < ih:
                    return (fx, fy)
        except Exception:
            pass

    # Olympus / OM System / 部分松下: 可能是 "x y" 字符串形式
    for tag in ['FocusPosition', 'PictureFocusPoint', 'AFPointPosition']:
        v = d.get(tag)
        if v and isinstance(v, str):
            parts = v.strip().split()
            if len(parts) >= 2:
                try:
                    fx, fy = int(float(parts[0])), int(float(parts[1]))
                    if fx > 0 and fy > 0:
                        return (fx, fy)
                except ValueError:
                    continue
            if len(parts) >= 4:
                try:
                    rw, rh, fx, fy = int(parts[0]), int(parts[1]), int(parts[2]), int(parts[3])
                    if 0 < fx < rw and 0 < fy < rh: return (fx, fy)
                except ValueError:
                    pass

    return None


def extract_meta(et_data: dict | None) -> dict:
    """挑出需要在界面上展示的拍摄参数与对焦字段。"""
    if not et_data:
        return {}
    return {k: et_data[k] for k in _META_KEYS if k in et_data}
