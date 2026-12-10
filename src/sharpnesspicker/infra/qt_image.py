"""numpy → QPixmap 的桥接（Qt 依赖集中在此，领域层不碰）。"""

from __future__ import annotations

import numpy as np
from PIL import Image as PILImage
from PyQt5.QtGui import QImage, QPixmap


def region_to_pixmap(region: np.ndarray, size: int) -> QPixmap:
    """numpy 区域数组 → 缩放 → QPixmap。"""
    arr = np.array(PILImage.fromarray(region).resize((size, size), PILImage.Resampling.NEAREST))
    h, w = arr.shape[:2]
    # QImage 只接受 bytes-like，PyQt5 存根不接受 memoryview；data 实际可用
    image = QImage(arr.data, w, h, w * 3, QImage.Format_RGB888)  # type: ignore[call-overload]
    return QPixmap.fromImage(image.copy())
