from __future__ import annotations

import os
import shutil
from pathlib import Path

import numpy as np
from PIL import Image as PILImage
from PyQt5.QtCore import (
    QRectF,
    Qt,
    QTimer,
)
from PyQt5.QtGui import QColor, QFont, QImage, QPen, QPixmap
from PyQt5.QtWidgets import (
    QApplication,
    QDialog,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    MSFluentTitleBar,
    PushButton,
    SegmentedWidget,
    TogglePushButton,
    isDarkTheme,
)
from qfluentwidgets import (
    FluentIcon as FI,
)

from ..core.logging import get_logger
from ..infra.imageio import (
    RAWPY_AVAILABLE,
)
from ..infra.recycle import move_to_recycle_bin, restore_from_recycle_bin
from .preview_cache import _cache_get, _cache_put

log = get_logger(__name__)


class FullPreviewDialog(QDialog):
    _compare_memory = False  # 跨实例记忆对比模式状态
    _output_mode = 0  # 0=待删除文件夹 1=回收站

    def __init__(self, image_path, focus_point=(0, 0), crop_size=600, parent=None, all_paths=None, results=None):
        super().__init__(parent)
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Window)
        self.setWindowModality(Qt.ApplicationModal)
        # 手动管理标题栏（不用 FramelessDialog 的 setTitleBar 和 Mica 效果）
        title_bar = MSFluentTitleBar(self)
        title_bar.setFixedHeight(35)
        title_bar.setDoubleClickEnabled(False)
        title_bar.raise_()
        self._title_bar = title_bar
        self.setWindowTitle("图片预览")
        self._fp = focus_point; self._cs = crop_size; self._zf = False

        self._paths = all_paths or []
        self._results = results
        self._left_idx = 0
        self._right_idx = 1
        self._compare = FullPreviewDialog._compare_memory  # 对比模式
        self._syncing = False
        self._sync_enabled = True
        self._last_deleted = None
        self.deleted_paths = []
        if self._paths and image_path in self._paths:
            self._left_idx = self._paths.index(image_path)

        self.setAttribute(Qt.WA_TranslucentBackground, False)
        self.setStyleSheet(f"FullPreviewDialog {{ background: {'#1a1a1a' if isDarkTheme() else '#f0f0f0'}; border: none; }}")

        screen = QApplication.primaryScreen()
        if screen:
            self.resize(screen.availableGeometry().size())
        else:
            self.resize(1200, 800)

        layout = QVBoxLayout(self); layout.setContentsMargins(0, 35, 0, 0); layout.setSpacing(0)

        # ── 左右两个视图 ──
        _vs = "border: none; background: transparent;"
        self.view = QGraphicsView()
        self.view.setStyleSheet(_vs); self.view.setDragMode(QGraphicsView.ScrollHandDrag)
        self.view.setTransformationAnchor(QGraphicsView.AnchorViewCenter)
        self._scene = QGraphicsScene(self); self.view.setScene(self._scene)

        self._right_view = QGraphicsView()
        self._right_view.setStyleSheet(_vs); self._right_view.setDragMode(QGraphicsView.ScrollHandDrag)
        self._right_view.setTransformationAnchor(QGraphicsView.AnchorViewCenter)
        self._right_scene = QGraphicsScene(self); self._right_view.setScene(self._right_scene)
        self._right_view.hide()

        self._view_container = QWidget()
        self._container_layout = QHBoxLayout(self._view_container)
        self._container_layout.setContentsMargins(0, 0, 0, 0)
        self._container_layout.setSpacing(4)
        self._container_layout.addWidget(self.view)
        layout.addWidget(self._view_container)

        # ── 左右导航箭头 ──
        _nav = "QPushButton { border: none; } QPushButton:hover { color: #00ed64; border-radius: 12px; background: rgba(0,0,0,30%); }"

        def _mk_nav(icon, cb):
            b = QPushButton(self); b.setIcon(icon.icon())
            b.setFixedSize(60, 100); b.setStyleSheet(_nav); b.clicked.connect(cb); return b

        self._prev_btn = _mk_nav(FI.CARE_LEFT_SOLID, self._prev)
        self._next_btn = _mk_nav(FI.CARE_RIGHT_SOLID, self._next)
        self._prev_btn.raise_(); self._next_btn.raise_()
        # 右侧箭头（对比模式使用）
        self._rprev_btn = _mk_nav(FI.CARE_LEFT_SOLID, self._rprev)
        self._rnext_btn = _mk_nav(FI.CARE_RIGHT_SOLID, self._rnext)
        self._rprev_btn.hide(); self._rnext_btn.hide()
        self._rprev_btn.raise_(); self._rnext_btn.raise_()
        # 文件名标签
        _fs = "color: white; font-size: 13px; padding: 4px 10px; background: rgba(0,0,0,40%); border-radius: 4px;"
        self._left_lbl = CaptionLabel("", self); self._left_lbl.setStyleSheet(_fs); self._left_lbl.raise_()
        self._right_lbl = CaptionLabel("", self); self._right_lbl.setStyleSheet(_fs); self._right_lbl.hide()

        # ── 底部按钮栏 ──
        self._load_current()
        bar = QHBoxLayout(); bar.setContentsMargins(8, 4, 8, 4); bar.setSpacing(8)
        self._mode = "fit"
        bar.addStretch()
        self._zoom_seg = SegmentedWidget(self)
        self._zoom_seg.addItem("fit", "整图", lambda: self._zoom("fit"))
        self._zoom_seg.addItem("crop", "裁切处", lambda: self._zoom("crop"))
        self._zoom_seg.setCurrentItem("fit")
        self._zoom_seg.setFixedWidth(140)
        bar.addWidget(self._zoom_seg)
        self._btn_compare = TogglePushButton("双图对比", self)
        self._btn_compare.toggled.connect(self._toggle_compare)
        bar.addWidget(self._btn_compare)
        self._btn_sync = TogglePushButton("联动", self)
        self._btn_sync.setChecked(self._sync_enabled)
        self._btn_sync.toggled.connect(lambda v: setattr(self, '_sync_enabled', v))
        self._btn_sync.hide()
        bar.addWidget(self._btn_sync)
        self._btn_del = PushButton("删除", self)
        self._btn_del.clicked.connect(self._delete_current)
        bar.addWidget(self._btn_del)
        self._btn_del_left = PushButton("删除左", self)
        self._btn_del_left.clicked.connect(lambda: self._delete_side(False))
        self._btn_del_left.hide()
        bar.addWidget(self._btn_del_left)
        self._btn_del_right = PushButton("删除右", self)
        self._btn_del_right.clicked.connect(lambda: self._delete_side(True))
        self._btn_del_right.hide()
        bar.addWidget(self._btn_del_right)
        # 对比模式初始状态同步（必须在所有按钮创建后）
        self._btn_compare.setChecked(self._compare)
        bar.addWidget(CaptionLabel("滚轮缩放 · 拖拽平移 · ESC 关闭"))
        bar.addStretch(); layout.addLayout(bar)

        self.view.wheelEvent = lambda e: self._wheel_zoom(e, self.view)
        self._right_view.wheelEvent = lambda e: self._wheel_zoom(e, self._right_view)
        self.view.horizontalScrollBar().valueChanged.connect(self._on_scroll)
        self.view.verticalScrollBar().valueChanged.connect(self._on_scroll)
        self._right_view.horizontalScrollBar().valueChanged.connect(self._on_scroll)
        self._right_view.verticalScrollBar().valueChanged.connect(self._on_scroll)
        title_bar.raise_()
        if self._compare:
            QTimer.singleShot(0, lambda: self._toggle_compare(True))
        # Ctrl+Z 撤销删除（需在 self._paths 就绪后才添加）
        from PyQt5.QtGui import QKeySequence
        from PyQt5.QtWidgets import QShortcut
        _z = QShortcut(QKeySequence("Ctrl+Z"), self)
        _z.activated.connect(self._undo_delete)

    def _toggle_compare(self, checked):
        self._compare = checked
        FullPreviewDialog._compare_memory = checked
        self._rprev_btn.setVisible(checked)
        self._rnext_btn.setVisible(checked)
        self._right_lbl.setVisible(checked)
        self._btn_del.setVisible(not checked)
        self._btn_del_left.setVisible(checked)
        self._btn_del_right.setVisible(checked)
        self._btn_sync.setVisible(checked)
        if checked:
            self._right_idx = min(self._left_idx + 1, len(self._paths) - 1)
            self._container_layout.addWidget(self._right_view)
            self._container_layout.setStretch(0, 1)
            self._container_layout.setStretch(1, 1)
            self._right_view.show()
            self._load_right()
        else:
            self._container_layout.removeWidget(self._right_view)
            self._right_view.hide()
        self._load_current()

    def _load_side(self, scene, view, idx, fp, cs):
        scene.clear()
        path = self._paths[idx] if self._paths and 0 <= idx < len(self._paths) else ''
        if not path or not os.path.exists(path):
            t = scene.addText("📁 文件已移动或删除\n无法预览")
            if t:
                t.setFont(QFont("Segoe UI", 20))
                t.setDefaultTextColor(QColor("#ddd" if isDarkTheme() else "#333"))
            return
        img = _cache_get(path) or self._load_image(path)
        if img:
            pix = QPixmap.fromImage(img)
            scene.addPixmap(pix)
            scene.setSceneRect(QRectF(pix.rect()))
            # 绘制裁切指示框
            fx, fy = fp; half = cs // 2; pw, ph = pix.width(), pix.height()
            x1, y1 = max(0, fx - half), max(0, fy - half)
            x2, y2 = min(pw, fx + half), min(ph, fy + half)
            pen = QPen(QColor("#00ed64"), 2); pen.setStyle(Qt.DashLine)
            scene.addRect(x1, y1, x2 - x1, y2 - y1, pen)
            self._zf = False
            # 对比模式下同步另一侧的缩放状态
            other = None
            if self._compare:
                other = self._right_view if view is self.view else self.view
            if other and other.isVisible() and not other.transform().isIdentity():
                view.setTransform(other.transform())
                view.horizontalScrollBar().setValue(other.horizontalScrollBar().value())
                view.verticalScrollBar().setValue(other.verticalScrollBar().value())
            else:
                QTimer.singleShot(0, lambda v=view, s=scene: v.fitInView(s.sceneRect(), Qt.KeepAspectRatio))

    def _set_labels(self):
        if self._paths:
            self._left_lbl.setText(os.path.basename(self._paths[self._left_idx]))
            self._left_lbl.adjustSize()
            self._left_lbl.move(14, 42)
            if self._compare and self._right_idx < len(self._paths):
                self._right_lbl.setText(os.path.basename(self._paths[self._right_idx]))
                self._right_lbl.adjustSize()
                self._right_lbl.move(self.width() // 2 + 14, 42)

    def _load_current(self):
        self._cs = 600; self._fp = (0, 0)
        if self._results and self._left_idx < len(self._results):
            r = self._results[self._left_idx]
            self._fp = r.get('focus_point', (0, 0))
            self._cs = r.get('crop_size', 600)
        self._load_side(self._scene, self.view, self._left_idx, self._fp, self._cs)
        self._update_nav_btns()
        self._set_labels()
        self.setWindowTitle("图片预览")

    def _load_right(self):
        if not self._compare: return
        fp = self._fp; cs = self._cs
        if self._results and self._right_idx < len(self._results):
            r = self._results[self._right_idx]
            fp = r.get('focus_point', (0, 0))
            cs = r.get('crop_size', 600)
        self._load_side(self._right_scene, self._right_view, self._right_idx, fp, cs)
        self._update_nav_btns()
        self._set_labels()

    def _update_nav_btns(self):
        self._prev_btn.setVisible(0 < self._left_idx)
        self._next_btn.setVisible(self._left_idx < len(self._paths) - 1)
        self._rprev_btn.setVisible(self._compare and self._right_idx > 0)
        self._rnext_btn.setVisible(self._compare and self._right_idx < len(self._paths) - 1)
        y = self.height() // 2 - 50
        if self._compare:
            hw = self.width() // 2
            self._prev_btn.move(10, y)
            self._next_btn.move(hw - 70, y)
            self._rprev_btn.move(hw + 10, y)
            self._rnext_btn.move(self.width() - 70, y)
        else:
            self._prev_btn.move(10, y)
            self._next_btn.move(self.width() - 70, y)

    def _prev(self):
        if self._left_idx > 0:
            self._left_idx -= 1
            self._load_current()

    def _next(self):
        if self._left_idx < len(self._paths) - 1:
            self._left_idx += 1
            self._load_current()

    def _rprev(self):
        if self._right_idx > 0:
            self._right_idx -= 1
            self._load_right()

    def _rnext(self):
        if self._right_idx < len(self._paths) - 1:
            self._right_idx += 1
            self._load_right()

    def _delete_path(self, idx):
        """删除指定索引的照片，按输出模式移动，记录撤销信息"""
        path = self._paths[idx] if 0 <= idx < len(self._paths) else ''
        if not path or not os.path.exists(path):
            return idx
        mode = FullPreviewDialog._output_mode
        if mode == 1:
            try: move_to_recycle_bin(path)
            except: pass
        else:
            trash_dir = os.path.join(os.path.dirname(path), "待删除")
            os.makedirs(trash_dir, exist_ok=True)
            dst = os.path.join(trash_dir, os.path.basename(path))
            if os.path.exists(dst):
                import time
                base, ext = os.path.splitext(os.path.basename(path))
                dst = os.path.join(trash_dir, f"{base}_{int(time.time())}{ext}")
            try: shutil.move(path, dst)
            except: pass
        self.deleted_paths.append(path)
        self._last_deleted = (path, idx)
        self._paths.pop(idx)
        if self._results and idx < len(self._results):
            self._results.pop(idx)
        return idx

    def _delete_current(self):
        if not self._paths:
            self.close()
            return
        self._delete_path(self._left_idx)
        if not self._paths:
            self.close()
            return
        self._left_idx = min(self._left_idx, len(self._paths) - 1)
        self._load_current()

    def _delete_side(self, is_right):
        if not self._paths:
            self.close()
            return
        idx = self._right_idx if is_right else self._left_idx
        self._delete_path(idx)
        if not self._paths:
            self.close()
            return
        if is_right:
            self._right_idx = min(self._right_idx, len(self._paths) - 1)
            self._load_right()
        else:
            self._left_idx = min(self._left_idx, len(self._paths) - 1)
            self._load_current()

    def _undo_delete(self):
        if not self._last_deleted:
            return
        path, idx = self._last_deleted
        self._last_deleted = None
        if not os.path.exists(path):
            restore_from_recycle_bin(path)
        if not os.path.exists(path):
            return
        self._paths.insert(min(idx, len(self._paths)), path)
        if hasattr(self, '_results') and self._results is not None:
            self._results.append({'path': path})
        self._left_idx = min(self._left_idx, idx)
        self._right_idx = min(self._right_idx, len(self._paths) - 1)
        self._load_current()
        if self._compare:
            self._load_right()

    def _wheel_zoom(self, event, source):
        factor = 1.15 if event.angleDelta().y() > 0 else 0.87
        old_pos = source.mapToScene(event.pos())
        source.scale(factor, factor)
        # 修正偏移：将缩放前的场景坐标保持回鼠标位置
        new_pos = source.mapFromScene(old_pos)
        delta = event.pos() - new_pos
        source.horizontalScrollBar().setValue(
            source.horizontalScrollBar().value() - delta.x())
        source.verticalScrollBar().setValue(
            source.verticalScrollBar().value() - delta.y())
        if self._sync_enabled and self._compare:
            target = self._right_view if source is self.view else self.view
            target.setTransform(source.transform())
            tc = target.mapFromScene(old_pos)
            tdelta = event.pos() - tc
            target.horizontalScrollBar().setValue(
                target.horizontalScrollBar().value() - tdelta.x())
            target.verticalScrollBar().setValue(
                target.verticalScrollBar().value() - tdelta.y())

    def _on_scroll(self):
        if self._syncing or not self._compare or not self._sync_enabled:
            return
        self._syncing = True
        # 左→右或右→左同步
        if self.sender() in (self.view.horizontalScrollBar(), self.view.verticalScrollBar()):
            self._right_view.horizontalScrollBar().setValue(self.view.horizontalScrollBar().value())
            self._right_view.verticalScrollBar().setValue(self.view.verticalScrollBar().value())
        else:
            self.view.horizontalScrollBar().setValue(self._right_view.horizontalScrollBar().value())
            self.view.verticalScrollBar().setValue(self._right_view.verticalScrollBar().value())
        self._syncing = False

    def _load_image(self, image_path):
        try:
            ext = Path(image_path).suffix.lower()
            if ext in ['.arw', '.raf', '.cr2', '.cr3', '.nef', '.dng'] and RAWPY_AVAILABLE:
                import rawpy
                with rawpy.imread(image_path) as raw:
                    rgb = raw.postprocess(use_camera_wb=True, half_size=False, output_bps=8)
            else:
                pil = PILImage.open(image_path)
                try:
                    from PIL import ImageOps
                    t = ImageOps.exif_transpose(pil)
                    if t is not None: pil = t
                except Exception:
                    pass
                rgb = np.array(pil.convert('RGB'))
            h, w, c = rgb.shape
            qimg = QImage(rgb.data, w, h, w * 3, QImage.Format_RGB888).copy()
            _cache_put(image_path, qimg)
            return qimg
        except Exception: return None

    def _draw_crop_indicator(self):
        fx, fy = self._fp; half = self._cs // 2
        h, w = self._pix.height(), self._pix.width()
        x1, y1 = max(0, fx - half), max(0, fy - half)
        x2, y2 = min(w, fx + half), min(h, fy + half)
        pen = QPen(QColor("#00ed64"), 2); pen.setStyle(Qt.DashLine)
        self._scene.addRect(x1, y1, x2 - x1, y2 - y1, pen)

    def _update_zoom_btns(self):
        self._zoom_seg.setCurrentItem(self._mode)

    def _zoom(self, mode):
        self._mode = mode
        views = [(self.view, self._scene)]
        if self._compare:
            views.append((self._right_view, self._right_scene))
        for v, s in views:
            if mode == "fit":
                v.fitInView(s.sceneRect(), Qt.KeepAspectRatio)
            else:
                fx, fy = self._fp; half = max(self._cs // 2, 200)
                # 取左侧图像的尺寸
                h = s.sceneRect().height()
                w = s.sceneRect().width()
                rect = QRectF(max(0, fx - half), max(0, fy - half),
                             min(w, fx + half) - max(0, fx - half),
                             min(h, fy + half) - max(0, fy - half))
                v.fitInView(rect, Qt.KeepAspectRatio)
        self._update_zoom_btns()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if hasattr(self, '_title_bar'):
            tb = self._title_bar
            tb.move(0, 0)
            tb.resize(self.width(), tb.height())
        # 位置箭头按钮
        if hasattr(self, '_prev_btn'):
            h2 = self.height() // 2 - 50
            self._prev_btn.move(10, h2)
            self._next_btn.move(self.width() - 70, h2)
            self._rprev_btn.move(self.width() // 2 - 90, h2)
            self._rnext_btn.move(self.width() // 2 + 30, h2)
        # 文件名标签
        if hasattr(self, '_left_lbl'):
            self._left_lbl.move(14, 42)
            self._right_lbl.move(self.width() // 2 + 14, 42)


