from __future__ import annotations

import os
from pathlib import Path

import numpy as np
from PIL import Image as PILImage
from PyQt5.QtCore import (
    Qt,
    QTimer,
)
from PyQt5.QtGui import QColor, QImage, QPen, QPixmap
from PyQt5.QtWidgets import (
    QApplication,
    QDialog,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QVBoxLayout,
)
from qfluentwidgets import (
    CaptionLabel,
    MSFluentTitleBar,
    PrimaryPushButton,
    PushButton,
    isDarkTheme,
)

from ..core.logging import get_logger
from ..infra.imageio import (
    RAWPY_AVAILABLE,
)

log = get_logger(__name__)


class ManualSelectDialog(QDialog):
    def __init__(self, image_path, all_paths=None, rgb=None, parent=None, fixed_size=None, center=None):
        super().__init__(parent)
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Window)
        self.setWindowModality(Qt.ApplicationModal)

        title_bar = MSFluentTitleBar(self)
        title_bar.setFixedHeight(35)
        title_bar.setDoubleClickEnabled(False)
        self.setWindowTitle(f"框选比对区域 - {os.path.basename(image_path)}")

        self.setAttribute(Qt.WA_TranslucentBackground, False)
        bg_color = "#1a1a1a" if isDarkTheme() else "#f0f0f0"
        self.setStyleSheet(f"ManualSelectDialog {{ background: {bg_color}; border: none; }}")

        self._zoomed = False
        self._paths = all_paths or [image_path]
        self._path_idx = self._paths.index(image_path) if image_path in self._paths else 0
        self._cur_path = image_path
        self._result = None
        self._fixed_size = fixed_size
        self._drag_ox = self._drag_oy = 0  # 拖动偏移量（固定尺寸模式）
        self._sx = self._sy = self._ex = self._ey = -1

        rgb = self._load_img(image_path)
        self._h, self._w, _ = rgb.shape
        qimg = QImage(rgb.data, self._w, self._h, self._w * 3, QImage.Format_RGB888).copy()
        self._pix = QPixmap.fromImage(qimg)

        screen = QApplication.primaryScreen()
        if screen:
            self.resize(screen.availableGeometry().size())
        else:
            self.resize(1000, 700)

        # 固定尺寸模式：在指定位置（或中心）预画选框
        if fixed_size:
            half = fixed_size // 2
            if center and len(center) == 2:
                cx, cy = int(center[0]), int(center[1])
            else:
                cx, cy = self._w // 2, self._h // 2
            self._sx = max(0, cx - half)
            self._sy = max(0, cy - half)
            self._ex = min(self._w - 1, cx + half)
            self._ey = min(self._h - 1, cy + half)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(title_bar)
        self.view = QGraphicsView()
        self.view.setStyleSheet("border: none; background: transparent;")
        self.view.setDragMode(QGraphicsView.NoDrag)
        self.view.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.view.setMouseTracking(True)
        self._scene = QGraphicsScene(self)
        self.view.setScene(self._scene)
        self._scene.addPixmap(self._pix)
        self._scene.setSceneRect(0, 0, self._w, self._h)
        layout.addWidget(self.view)
        QTimer.singleShot(0, lambda: self.view.fitInView(self._scene.sceneRect(), Qt.KeepAspectRatio))
        bar = QHBoxLayout()
        bar.setContentsMargins(8, 4, 8, 4)
        bar.setSpacing(8)
        bar.addStretch()
        if fixed_size:
            self._info = CaptionLabel("拖拽移动框选区域（不可缩放）")
        else:
            self._info = CaptionLabel("按住鼠标左键拖拽画出正方形框选区域（建议在较清晰的一张框选）")
        bar.addWidget(self._info)
        if len(self._paths) > 1:
            next_btn = PushButton("使用下一张")
            next_btn.clicked.connect(self._next_image)
            bar.addWidget(next_btn)
        confirm = PrimaryPushButton("确认")
        confirm.clicked.connect(self._on_confirm)
        bar.addWidget(confirm)
        cancel_btn = PushButton("取消")
        cancel_btn.clicked.connect(self.reject)
        bar.addWidget(cancel_btn)
        bar.addStretch()
        layout.addLayout(bar)
        title_bar.raise_()
        if fixed_size:
            self._render_rect()
        self.view.mousePressEvent = self._press
        self.view.mouseMoveEvent = self._move
        self.view.mouseReleaseEvent = self._release
        self.view.wheelEvent = self._zoom



    def _load_img(self, path):
        ext = Path(path).suffix.lower()
        if ext in ['.arw', '.raf', '.cr2', '.cr3', '.nef', '.dng'] and RAWPY_AVAILABLE:
            import rawpy
            with rawpy.imread(path) as raw:
                return raw.postprocess(use_camera_wb=True, half_size=False, output_bps=8)
        pil = PILImage.open(path)
        try:
            from PIL import ImageOps
            transposed = ImageOps.exif_transpose(pil)
            if transposed is not None: pil = transposed
        except Exception:
            pass
        return np.array(pil.convert('RGB'))

    def _to_img(self, pt):
        sp = self.view.mapToScene(pt)
        return max(0, min(self._w - 1, int(sp.x()))), max(0, min(self._h - 1, int(sp.y())))

    def _render_rect(self):
        self._scene.clear(); self._scene.addPixmap(self._pix)
        if self._sx >= 0 and self._ex >= 0:
            x1, y1 = min(self._sx, self._ex), min(self._sy, self._ey)
            x2, y2 = max(self._sx, self._ex), max(self._sy, self._ey)
            pen = QPen(QColor("#00ed64"), 6); self._scene.addRect(x1, y1, x2 - x1, y2 - y1, pen)
            side = max(abs(self._ex - self._sx), abs(self._ey - self._sy))
            if self._fixed_size:
                self._info.setText(f"框选 {side}×{side} px · 拖拽移动 · 滚轮缩放")
            else:
                self._info.setText(f"正方形 {side}×{side} px · 滚轮缩放 · 点击确认")

    def _press(self, event):
        if event.button() == Qt.LeftButton:
            if self._fixed_size and self._sx >= 0:
                # 固定尺寸模式：记录拖拽偏移
                mx, my = self._to_img(event.pos())
                self._drag_ox = mx - self._sx
                self._drag_oy = my - self._sy
            else:
                self._sx, self._sy = self._to_img(event.pos())
                self._ex, self._ey = self._sx, self._sy
                self._render_rect()

    def _move(self, event):
        if event.buttons() & Qt.LeftButton and self._sx >= 0:
            if self._fixed_size:
                mx, my = self._to_img(event.pos())
                side = self._fixed_size
                nx = mx - self._drag_ox
                ny = my - self._drag_oy
                # 限制在图像范围内
                nx = max(0, min(self._w - side, nx))
                ny = max(0, min(self._h - side, ny))
                self._sx, self._sy = nx, ny
                self._ex, self._ey = nx + side, ny + side
                self._render_rect()
            else:
                self._ex, self._ey = self._to_img(event.pos())
                dx, dy = self._ex - self._sx, self._ey - self._sy; side = max(abs(dx), abs(dy))
                self._ex = self._sx + (side if dx >= 0 else -side); self._ey = self._sy + (side if dy >= 0 else -side)
                self._ex = max(0, min(self._w - 1, self._ex)); self._ey = max(0, min(self._h - 1, self._ey)); self._render_rect()
        QGraphicsView.mouseMoveEvent(self.view, event)

    def _release(self, event): pass

    def _zoom(self, event):
        self.view.scale(*(1.15 if event.angleDelta().y() > 0 else 0.87 for _ in range(2)))
        self._zoomed = True

    def _next_image(self):
        self._path_idx = (self._path_idx + 1) % len(self._paths); self._cur_path = self._paths[self._path_idx]; self._reload()

    def _reload(self):
        rgb = self._load_img(self._cur_path); self._h, self._w, _ = rgb.shape
        qimg = QImage(rgb.data, self._w, self._h, self._w * 3, QImage.Format_RGB888).copy()
        self._pix = QPixmap.fromImage(qimg); self._scene.clear(); self._scene.addPixmap(self._pix)
        self._scene.setSceneRect(0, 0, self._w, self._h)
        if self._fixed_size:
            half = self._fixed_size // 2
            cx, cy = self._w // 2, self._h // 2
            self._sx = max(0, cx - half); self._sy = max(0, cy - half)
            self._ex = min(self._w - 1, cx + half); self._ey = min(self._h - 1, cy + half)
        else:
            self._sx = self._sy = self._ex = self._ey = -1
        self._zoomed = False; self.view.fitInView(self._scene.sceneRect(), Qt.KeepAspectRatio)
        if self._fixed_size:
            self._render_rect()
        self.setWindowTitle(f"框选比对区域 - {os.path.basename(self._cur_path)}")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, '_zoomed') and not self._zoomed:
            self.view.fitInView(self._scene.sceneRect(), Qt.KeepAspectRatio)

    def _on_confirm(self):
        if self._fixed_size:
            cx = (self._sx + self._ex) // 2; cy = (self._sy + self._ey) // 2
            self._result = (cx, cy, self._fixed_size)
        elif self._sx >= 0 and max(abs(self._ex - self._sx), abs(self._ey - self._sy)) >= 10:
            cx = (self._sx + self._ex) // 2; cy = (self._sy + self._ey) // 2
            side = max(abs(self._ex - self._sx), abs(self._ey - self._sy)); self._result = (cx, cy, side)
        self.accept()

    def result(self): return self._result


# ═══════════════════════════════════════════════════════════════════════

