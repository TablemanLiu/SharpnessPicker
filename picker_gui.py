import sys, os, time, json, shutil, threading, base64, io
os.environ['QWIDGETS_TIPS'] = '0'
import numpy as np
from pathlib import Path
from PIL import Image as PILImage

try:
    import rawpy; RAWPY_AVAILABLE = True
except ImportError:
    RAWPY_AVAILABLE = False

from PyQt5.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
    QStackedWidget, QFrame, QLabel, QFileDialog, QPushButton,
    QGraphicsView, QGraphicsScene, QDialog, QScrollArea, QComboBox, QSplitter
)
from PyQt5.QtCore import (
    Qt, pyqtSignal, QThread, QTimer, QMimeData, QPoint, QSize, QRect, QRectF, QEvent
)
from PyQt5.QtGui import (
    QPixmap, QImage, QDrag, QColor, QFont, QIcon, QPen, QPalette
)

from qfluentwidgets import (
    PushButton, PrimaryPushButton, PrimarySplitPushButton, CardWidget, Slider, ProgressBar, ScrollArea,
    InfoBar, InfoBarPosition, setTheme, Theme, FluentIcon as FI,
    TitleLabel, BodyLabel, CaptionLabel, StrongBodyLabel, SubtitleLabel,
    SwitchButton, setThemeColor, MSFluentWindow, NavigationItemPosition, MSFluentTitleBar,
    SettingCardGroup, SwitchSettingCard, ComboBoxSettingCard, RangeSettingCard,
    HyperlinkCard, RoundMenu, Action, isDarkTheme, LineEdit, ComboBox, TogglePushButton,
    SegmentedWidget,
)

from qfluentwidgets.common.config import OptionsConfigItem, RangeConfigItem, ConfigItem, OptionsValidator, RangeValidator

from picker_core import (_load_thumb_fast, _has_thumb, region_to_pixmap,
    base64_to_region, load_image_rgb,
)
from picker_models import load_batch_results

# ── LRU 全分辨率图片缓存（线程安全，2GB 上限） ──
_full_res_cache = {}
_full_res_size = 0
_FULL_RES_MAX = 2 * 1024 * 1024 * 1024
_full_res_lock = threading.Lock()
_full_res_stop = threading.Event()

def _cache_get(path):
    with _full_res_lock:
        return _full_res_cache.get(path)

def _cache_put(path, img):
    global _full_res_size
    sz = img.width() * img.height() * 3
    with _full_res_lock:
        if path in _full_res_cache:
            return
        _full_res_cache[path] = img
        _full_res_size += sz
        while _full_res_size > _FULL_RES_MAX and len(_full_res_cache) > 1:
            k, v = next(iter(_full_res_cache.items()))
            _full_res_size -= v.width() * v.height() * 3
            del _full_res_cache[k]

def _cache_full():
    with _full_res_lock:
        return _full_res_size >= _FULL_RES_MAX

def _start_preload_thread(paths):
    """后台 daemon 线程：逐张解码存入 LRU 缓存，满 2GB 自动退出"""
    import traceback
    _full_res_stop.clear()
    def _run():
        from picker_core import load_image_rgb
        for p in paths:
            if _full_res_stop.is_set() or _cache_full():
                break
            if _cache_get(p) is not None:
                continue
            try:
                rgb = load_image_rgb(p)
                if rgb is not None:
                    h, w = rgb.shape[:2]
                    img = QImage(rgb.data, w, h, w * 3, QImage.Format_RGB888).copy()
                    _cache_put(p, img)
            except Exception:
                pass
    t = threading.Thread(target=_run, daemon=True)
    t.start()
    return t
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
        from PyQt5.QtWidgets import QShortcut
        from PyQt5.QtGui import QKeySequence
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
            from picker_core import move_to_recycle_bin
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
        from picker_core import restore_from_recycle_bin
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


# ═══════════════════════════════════════════════════════════════════════
# 排名卡片
# ═══════════════════════════════════════════════════════════════════════

class RankingCard(CardWidget):
    clicked = pyqtSignal(int)
    orderChanged = pyqtSignal()

    def __init__(self, idx, result, thumb_px, results_ref, parent=None, use_full_thumb=False, batch_label=None):
        super().__init__(parent)
        self.idx = idx
        self.result = result
        self.results_ref = results_ref
        self._batch_label = batch_label
        self._drag_start = None

        self.setAcceptDrops(True)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._on_context_menu)
        self.setFixedSize(thumb_px + 20, thumb_px + 128)

        view = QVBoxLayout(self)
        view.setContentsMargins(6, 8, 6, 10)
        view.setSpacing(4)

        colors = {0: "#00ed64", 1: "#a8b3bc", 2: "#cd7f32"}
        rank = SubtitleLabel(f"#{idx + 1}")
        rank.setStyleSheet(f"color: {colors.get(idx, '#88889a')};")
        view.addWidget(rank)

        rt = result.get('region')
        path = result.get('path', '')
        file_missing = not os.path.exists(path) if path else False

        if use_full_thumb and not file_missing and not result.get('error'):
            try:
                arr = _load_thumb_fast(path, thumb_px, result)
                if arr is not None and arr.size > 0:
                    self._arr = arr
                else:
                    self._arr = np.zeros((thumb_px, thumb_px, 3), dtype=np.uint8)
            except Exception:
                self._arr = np.zeros((thumb_px, thumb_px, 3), dtype=np.uint8)
        elif rt is not None:
            self._arr = np.array(PILImage.fromarray(rt).resize((thumb_px, thumb_px), PILImage.Resampling.NEAREST))
        else:
            self._arr = np.zeros((thumb_px, thumb_px, 3), dtype=np.uint8)

        self._img_lbl = QLabel()
        self._img_lbl.setFixedSize(thumb_px, thumb_px)
        self._img_lbl.setScaledContents(True)
        self._img_lbl.setStyleSheet("border-radius: 6px;")

        if result.get('error'):
            self._img_lbl.setText("❌\n加载失败")
            self._img_lbl.setAlignment(Qt.AlignCenter)
            self._img_lbl.setStyleSheet("border-radius: 6px; background: #2a0a0a; color: #e63946; font-size: 12px;")
        elif file_missing:
            self._img_lbl.setText("📁\n文件已移动")
            self._img_lbl.setAlignment(Qt.AlignCenter)
            self._img_lbl.setStyleSheet("border-radius: 6px; background: #1a1a1e; color: #666; font-size: 12px;")
        else:
            h, w, c = self._arr.shape
            pix = QPixmap.fromImage(QImage(self._arr.data, w, h, w * 3, QImage.Format_RGB888).copy())
            self._img_lbl.setPixmap(pix)
        view.addWidget(self._img_lbl, alignment=Qt.AlignCenter)

        name = BodyLabel(result['name'])
        name.setWordWrap(True)
        name.setMaximumHeight(34)
        view.addWidget(name)

        if result.get('error'):
            score = StrongBodyLabel("加载失败")
            score.setStyleSheet("color: #e63946;")
        else:
            sharp = result['sharpness']
            if self.results_ref and sharp > 0:
                _max_s = max(r.get('sharpness', 0) for r in self.results_ref)
                pct = sharp / _max_s * 100 if _max_s > 0 else 0
                score = StrongBodyLabel(f"清晰度 {pct:.1f}%")
            else:
                score = StrongBodyLabel(f"清晰度 {sharp:.1f}")
            score.setStyleSheet("color: #00ed64;")
        view.addWidget(score)

        ei = result.get('exif_info', {})
        fp = result['focus_point']
        if result.get('full_image_scan'):
            ls = "整图清晰度"
        elif self._batch_label:
            ls = self._batch_label
        else:
                loc = ei.get('FocusLocation', '')
                exif_success = result.get('exif_success', False)
                if loc and isinstance(loc, str) and len(loc.strip().split()) >= 4:
                    parts = loc.strip().split()
                    ls = f"焦点 EXIF ({parts[2]},{parts[3]})"
                elif ei.get('AFAreaXPosition') or ei.get('AFAreaYPosition'):
                    ls = f"焦点 EXIF ({fp[0]},{fp[1]})"
                elif ei.get('FocusPosition'):
                    ls = f"焦点 EXIF ({fp[0]},{fp[1]})"
                elif exif_success:
                    ls = f"EXIF ({fp[0]},{fp[1]})"
                elif ei.get('AFPointsInFocus'):
                    afp = str(ei['AFPointsInFocus'])
                    ls = f"网格 ({fp[0]},{fp[1]})"
                else:
                    ls = f"⚠ EXIF失败 ({fp[0]},{fp[1]})"
        fl = CaptionLabel(ls)
        view.addWidget(fl)

        # EXIF 拍摄参数（光圈/快门/ISO）
        self._exif_lbl = None
        if RankingPage._show_exif:
            parts = []
            fno = ei.get('FNumber')
            if fno: parts.append(f"F{fno}")
            et = ei.get('ExposureTime')
            if et:
                try:
                    val = float(str(et).split()[0])
                    if val >= 1: parts.append(f"{val}s")
                    else: parts.append(f"1/{int(1/val)}")
                except: parts.append(f"{et}s")
            iso = ei.get('ISO')
            if iso: parts.append(f"ISO{iso}")
            fl2 = ei.get('FocalLength')
            if fl2:
                try: parts.append(f"{int(float(str(fl2).split()[0]))}mm")
                except: parts.append(f"{fl2}")
            if parts:
                self._exif_lbl = CaptionLabel('  '.join(parts))
                view.addWidget(self._exif_lbl)

        # 拖拽指示器 (竖线)
        self.drop_indicator = QFrame(self)
        self.drop_indicator.setFrameShape(QFrame.VLine)
        self.drop_indicator.setStyleSheet("background: #00ed64; border: none;")
        self.drop_indicator.setFixedWidth(3)
        self.drop_indicator.hide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.drop_indicator.setGeometry(0, 0, 3, self.height())

    def _show_indicator(self, on_left=True):
        if on_left:
            self.drop_indicator.setGeometry(0, 0, 3, self.height())
        else:
            self.drop_indicator.setGeometry(self.width() - 3, 0, 3, self.height())
        self.drop_indicator.show()

    def _hide_indicator(self):
        self.drop_indicator.hide()

    def _on_context_menu(self, pos):
        menu = RoundMenu(parent=self)
        path = self.result.get('path', '')
        if path:
            a1 = Action(FI.FOLDER, "在资源管理器中定位")
            a1.triggered.connect(lambda: self._open_in_explorer(path))
            menu.addAction(a1)
            a2 = Action(FI.REMOVE, "移出此组")
            a2.triggered.connect(self._remove_from_group)
            menu.addAction(a2)
            menu.addSeparator()
            a3 = Action(FI.DELETE, "删除此照片")
            a3.triggered.connect(lambda: self._delete_this(path))
            menu.addAction(a3)
            menu.addSeparator()
            a4 = Action(FI.SYNC, "重新框选")
            a4.triggered.connect(self._refocus)
            menu.addAction(a4)
        menu.exec_(self.mapToGlobal(pos))

    def _open_in_explorer(self, path):
        import subprocess
        subprocess.Popen(['explorer', '/select,', os.path.normpath(path)])

    def _remove_from_group(self):
        path = self.result.get('path', '')
        self.results_ref.remove(self.result)
        if path:
            # 沿父级链找到 RankingPage，发射 fileRemoved 信号
            p = self.parent()
            while p and not hasattr(p, 'fileRemoved'):
                p = p.parent()
            if p and hasattr(p, 'fileRemoved'):
                p.fileRemoved.emit(path)
        QTimer.singleShot(0, self.orderChanged.emit)

    def _delete_this(self, path):
        if not os.path.exists(path):
            InfoBar.warning("提示", "文件已不存在", duration=2000, parent=self.window(), position=InfoBarPosition.TOP)
            return
        from picker_gui import _full_res_cache
        _full_res_cache.pop(path, None)
        # 按输出模式移动文件
        mode = RankingPage._delete_output_mode
        if mode == 1:
            from picker_core import move_to_recycle_bin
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
        self.results_ref.remove(self.result)
        QTimer.singleShot(0, self.orderChanged.emit)
        QTimer.singleShot(100, lambda: InfoBar.success(
            "已删除", f"已删除: {os.path.basename(path)}",
            duration=2000, parent=self.window(), position=InfoBarPosition.TOP))

    def _refocus(self):
        path = self.result.get('path', '')
        if not path:
            return
        p = self.parent()
        while p and not hasattr(p, 'refocusRequested'):
            p = p.parent()
        if p and hasattr(p, 'refocusRequested'):
            p.refocusRequested.emit(path)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag_start = event.pos()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.LeftButton and self._drag_start is not None:
            if (event.pos() - self._drag_start).manhattanLength() > 10:
                drag = QDrag(self)
                mime = QMimeData()
                mime.setText(str(self.idx))
                drag.setMimeData(mime)

                grab = self.grab().scaled(
                    int(self.width() * 0.8), int(self.height() * 0.8),
                    Qt.KeepAspectRatio, Qt.SmoothTransformation
                )
                drag.setPixmap(grab)
                drag.setHotSpot(QPoint(grab.width() // 2, grab.height() // 2))

                self._drag_start = None
                drag.exec_(Qt.MoveAction)

    def dragEnterEvent(self, event):
        if event.mimeData().hasText():
            try:
                src_idx = int(event.mimeData().text())
            except ValueError:
                return
            if src_idx != self.idx:
                event.acceptProposedAction()
                pos = event.pos().x()
                self._show_indicator(on_left=(pos < self.width() / 2))
            else:
                event.ignore()

    def dragMoveEvent(self, event):
        if event.mimeData().hasText():
            try:
                src_idx = int(event.mimeData().text())
            except ValueError:
                return
            if src_idx != self.idx:
                event.acceptProposedAction()
                pos = event.pos().x()
                self._show_indicator(on_left=(pos < self.width() / 2))
            else:
                event.ignore()

    def dragLeaveEvent(self, event):
        self._hide_indicator()

    def dropEvent(self, event):
        self._hide_indicator()
        if not event.mimeData().hasText():
            return
        try:
            src_idx = int(event.mimeData().text())
        except ValueError:
            return
        dst_idx = self.idx

        if src_idx == dst_idx:
            return

        pos = event.pos().x()
        insert_before = pos < self.width() / 2

        if insert_before:
            target_idx = dst_idx
        else:
            target_idx = dst_idx + 1

        if src_idx < target_idx:
            target_idx -= 1

        results = self.results_ref
        if 0 <= src_idx < len(results) and 0 <= target_idx <= len(results):
            item = results.pop(src_idx)
            results.insert(target_idx, item)
            self.orderChanged.emit()

        event.acceptProposedAction()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self._drag_start is not None:
            if (event.pos() - self._drag_start).manhattanLength() <= 5:
                self.clicked.emit(self.idx)
        self._drag_start = None


# ═══════════════════════════════════════════════════════════════════════
# 排名页面
# ═══════════════════════════════════════════════════════════════════════

class RankingPage(QFrame):
    backRequested = pyqtSignal()
    keepRequested = pyqtSignal(int)  # 保留前几张
    reprocessRequested = pyqtSignal()
    clearRequested = pyqtSignal()
    addPhotosRequested = pyqtSignal()
    filesDropped = pyqtSignal(list)
    newBatchFromDrop = pyqtSignal(list)
    fileRemoved = pyqtSignal(str)
    refocusRequested = pyqtSignal(str)
    _delete_output_mode = 0  # 0=待删除文件夹 1=回收站
    _user_cols = 0  # 0=auto, >0=用户手动设置的全局列数
    _wheel_accum = 0  # 滚轮累积量，用于平滑步进
    _thumb_mode = 0  # 0=裁切, 1=原图, 2=原图+裁切（全部历史原图，排名裁切）
    _show_exif = False  # 是否显示 EXIF 拍摄参数

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("RankingPage")
        self.setAcceptDrops(True)
        self.results = []; self._thumb_px = 280
        self._cards = []; self._selected_idx = -1
        self._cols = RankingPage._user_cols or 3
        self._setup_ui()

    def _setup_ui(self):

        layout = QVBoxLayout(self); layout.setContentsMargins(24, 16, 24, 16); layout.setSpacing(12)
        bar = QHBoxLayout(); bar.setSpacing(8)
        self.top_lbl = TitleLabel("排名")
        bar.addWidget(self.top_lbl); bar.addStretch()

        self.exif_btn = TogglePushButton("EXIF")
        self.exif_btn.setChecked(RankingPage._show_exif)
        self.exif_btn.clicked.connect(self._toggle_exif)
        bar.addWidget(self.exif_btn)
        self.add_photos_btn = PushButton("追加照片");self.add_photos_btn.setIcon(FI.ADD.icon())
        self.add_photos_btn.clicked.connect(self.addPhotosRequested.emit)
        bar.addWidget(self.add_photos_btn)
        self.reprocess_btn = PushButton("重新框选"); self.reprocess_btn.setIcon(FI.SYNC.icon())
        self.reprocess_btn.clicked.connect(self.reprocessRequested.emit)
        bar.addWidget(self.reprocess_btn)
        self.clear_btn = PushButton("清除此组图"); self.clear_btn.setIcon(FI.DELETE.icon())
        self.clear_btn.clicked.connect(self.clearRequested.emit)
        bar.addWidget(self.clear_btn)
        self._keep_n = 1
        self.keep_btn = PrimarySplitPushButton("仅保留最清晰")

        self.keep_btn.button.setMaximumHeight(34)
        self.keep_btn.dropButton.setMaximumHeight(34)
        self.keep_menu = RoundMenu(parent=self)
        for i in range(1, 6):
            act = Action(f"保留前 {i} 张", triggered=lambda checked, n=i: self._set_keep_n(n))
            self.keep_menu.addAction(act)
        self.keep_btn.setFlyout(self.keep_menu)
        self.keep_btn.clicked.connect(lambda: self.keepRequested.emit(self._keep_n))
        bar.addWidget(self.keep_btn)

        layout.addLayout(bar)
        hint = CaptionLabel("拖拽卡片排序 · 点击图片预览 · Ctrl+滚轮切列数"); layout.addWidget(hint)

        # ── 拖放选择条（拖入照片时显示） ──
        self._drop_bar = QFrame(self)
        self._drop_bar.setVisible(False)
        self._drop_bar.setFixedHeight(200)
        _db_layout = QHBoxLayout(self._drop_bar)
        _db_layout.setContentsMargins(0, 0, 0, 0)
        _db_layout.setSpacing(12)
        self._zone_new = QFrame(self._drop_bar)
        _znl = QVBoxLayout(self._zone_new); _znl.setAlignment(Qt.AlignCenter)
        _hl_new = QHBoxLayout(); _hl_new.setAlignment(Qt.AlignCenter); _hl_new.setSpacing(8)
        _ico_new = QLabel(); _ico_new.setPixmap(FI.FOLDER.icon().pixmap(24, 24))
        _lbl_new = QLabel("新建照片组"); _lbl_new.setStyleSheet(f"font-size: 20px; font-weight: bold; background: transparent; color: {'white' if isDarkTheme() else 'black'};")
        _hl_new.addWidget(_ico_new); _hl_new.addWidget(_lbl_new)
        _znl.addLayout(_hl_new)
        _db_layout.addWidget(self._zone_new)
        self._zone_add = QFrame(self._drop_bar)
        _zal = QVBoxLayout(self._zone_add); _zal.setAlignment(Qt.AlignCenter)
        _hl_add = QHBoxLayout(); _hl_add.setAlignment(Qt.AlignCenter); _hl_add.setSpacing(8)
        _ico_add = QLabel(); _ico_add.setPixmap(FI.ADD_TO.icon().pixmap(24, 24))
        _lbl_add = QLabel("增加到当前组"); _lbl_add.setStyleSheet(f"font-size: 20px; font-weight: bold; background: transparent; color: {'white' if isDarkTheme() else 'black'};")
        _hl_add.addWidget(_ico_add); _hl_add.addWidget(_lbl_add)
        _zal.addLayout(_hl_add)
        _db_layout.addWidget(self._zone_add)
        layout.addWidget(self._drop_bar)

        self.scroll = ScrollArea(); self.scroll.setWidgetResizable(True)
        self.scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")
        self.grid_widget = QWidget()
        self.grid_widget.setStyleSheet("background: transparent;")
        self.grid_layout = QGridLayout(self.grid_widget); self.grid_layout.setSpacing(12)
        self.grid_layout.setContentsMargins(0, 0, 0, 0); self.grid_layout.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.scroll.setWidget(self.grid_widget); layout.addWidget(self.scroll)
        # 拦截滚轮事件，防止 ScrollArea 上下滚动
        self.scroll.viewport().installEventFilter(self)

    def show_processing(self, batch_label=None):
        self._processing = True
        self._processing_label = batch_label
        self._expect_total = 0
        self.results = []
        for c in self._cards: c.setParent(None)
        self._cards.clear()
        while self.grid_layout.count():
            item = self.grid_layout.takeAt(0)
            if item.widget(): item.widget().setParent(None)
        self.top_lbl.setText("排名 · 处理中...")
        self._thumb_px = max(self._thumb_px, 140)

    def add_result_card(self, result):
        """处理过程中逐张上屏（首图完成即可见，无需等整组结束）"""
        if not getattr(self, '_processing', False) or result is None:
            return
        self.results.append(result)
        if self._expect_total:
            self.top_lbl.setText(f"排名 · 处理中 {len(self.results)}/{self._expect_total}")
        bw = max(300, self.scroll.viewport().width() if self.scroll.viewport() else 800)
        cols = max(1, self._cols or 3)
        self._thumb_px = max(140, (bw - (cols - 1) * 12) // cols - 36)
        idx = len(self.results) - 1
        # 处理中用裁切区域缩略图（即时可得）；完成后 set_results 再按需升级
        card = RankingCard(idx, result, self._thumb_px, self.results,
                           use_full_thumb=False, batch_label=self._processing_label)
        card.clicked.connect(self._on_preview)
        self._cards.append(card)
        self.grid_layout.addWidget(card, idx // cols, idx % cols)

    def set_results(self, results):
        self._processing = False
        self.results = results; self._cols = self._auto_cols(); self._build_grid()
        self._update_keep_btn()
        self._trigger_preload()
        if hasattr(self, 'batch') and self.batch:
            self.batch.picker.results = self.results

    def _trigger_preload(self):
        paths = [r['path'] for r in self.results if os.path.exists(r.get('path', ''))]
        if paths:
            _full_res_stop.set()          # 停掉旧线程
            _start_preload_thread(paths)  # 启动新线程

    def _toggle_exif(self, checked):
        RankingPage._show_exif = checked
        if self.results:
            self._build_grid()

    def _set_keep_n(self, n):
        self._keep_n = n
        self.keep_btn.setText(f"仅保留前 {n} 张")

    def _update_keep_btn(self):
        b = getattr(self, 'batch', None)
        kept = getattr(b, 'kept', False)
        if kept:
            self.keep_btn.setText("撤销删除")
            self.keep_btn.setEnabled(True)
        else:
            self.keep_btn.setText(f"仅保留前 {self._keep_n} 张")
            self.keep_btn.setEnabled(True)

    _DROP_ZONE_BG = "QFrame { background: rgba(255,255,255,6%); border-radius: 8px; }"
    _DROP_ZONE_HL = "QFrame { background: rgba(0,237,100,25%); border-radius: 8px; }"

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            self._drop_bar.setVisible(True)

    def dragMoveEvent(self, event):
        pos = event.pos()
        mid = self._drop_bar.width() // 2
        if pos.x() < mid:
            self._zone_new.setStyleSheet(self._DROP_ZONE_HL)
            self._zone_add.setStyleSheet(self._DROP_ZONE_BG)
        else:
            self._zone_new.setStyleSheet(self._DROP_ZONE_BG)
            self._zone_add.setStyleSheet(self._DROP_ZONE_HL)

    def dragLeaveEvent(self, event):
        self._drop_bar.setVisible(False)
        self._zone_new.setStyleSheet(self._DROP_ZONE_BG)
        self._zone_add.setStyleSheet(self._DROP_ZONE_BG)

    def dropEvent(self, event):
        self._drop_bar.setVisible(False)
        files = [u.toLocalFile() for u in event.mimeData().urls()
                 if u.toLocalFile().lower().endswith(('.jpg', '.jpeg', '.png', '.arw', '.cr2', '.nef', '.raf', '.dng'))]
        if not files:
            return
        mid = self._drop_bar.width() // 2
        if event.pos().x() < mid:
            self.newBatchFromDrop.emit(files)
        else:
            self.filesDropped.emit(files)

    def showEvent(self, event):
        super().showEvent(event)
        self.exif_btn.setChecked(RankingPage._show_exif)
        # 按需加载该批次的完整结果
        if not self.results and self.batch and self.batch.status == "done":
            load_batch_results(self.batch)
            self.set_results(self.batch.results)
            self._last_exif_state = RankingPage._show_exif
            return
        if self.results:
            new_cols = self._auto_cols()
            old_showing = getattr(self, '_last_exif_state', None)
            if new_cols != self._cols or old_showing != RankingPage._show_exif:
                self._cols = new_cols
                self._last_exif_state = RankingPage._show_exif
                self._build_grid()

    def _auto_cols(self):
        if RankingPage._user_cols > 0:
            return RankingPage._user_cols
        w = self.scroll.viewport().width() if self.scroll.viewport() else 800
        if w < 500: return 1
        if w < 800: return 2
        if w < 1200: return 3
        if w < 1700: return 4
        return 5

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Wheel and event.modifiers() & Qt.ControlModifier:
            event.accept()
            self.wheelEvent(event)
            return True
        return super().eventFilter(obj, event)

    def _build_grid(self):
        if not self.results: return
        n = len(self.results); cols = self._cols
        for c in self._cards: c.setParent(None)
        self._cards.clear()
        while self.grid_layout.count():
            item = self.grid_layout.takeAt(0)
            if item.widget(): item.widget().setParent(None)
        bw = max(300, self.scroll.viewport().width() if self.scroll.viewport() else 800)
        self._thumb_px = max(140, (bw - (cols - 1) * 12) // cols - 36)
        r0 = self.results[0]; self.top_lbl.setText(f"排名 · {n} 张 · 冠军: {r0['name']}")
        batch_label = "手动框选" if (hasattr(self, 'batch') and self.batch and self.batch.manual_center) else None
        for idx, r in enumerate(self.results):
            card = RankingCard(idx, r, self._thumb_px, self.results, use_full_thumb=RankingPage._thumb_mode == 1,
                               batch_label=batch_label)
            card.clicked.connect(self._on_preview); card.orderChanged.connect(self._build_grid)
            self._cards.append(card); self.grid_layout.addWidget(card, idx // cols, idx % cols)
            if idx % 4 == 0:  # 每 4 张卡处理一次事件，防止鼠标转圈
                QApplication.processEvents()

    def _on_preview(self, idx):
        self._selected_idx = idx
        r = self.results[idx]
        paths = [res['path'] for res in self.results]
        dlg = FullPreviewDialog(r['path'], r['focus_point'], r.get('crop_size', 600), self,
                                all_paths=paths, results=self.results)
        dlg.exec_()
        if dlg.deleted_paths:
            for p in dlg.deleted_paths:
                self.results[:] = [r for r in self.results if r.get('path') != p]
            self._build_grid()

    def wheelEvent(self, event):
        if event.modifiers() & Qt.ControlModifier:
            if RankingPage._user_cols <= 0:
                RankingPage._user_cols = self._cols

            # 使用累积量平滑缩放，滚动约 3 格才切换 1 列
            RankingPage._wheel_accum += event.angleDelta().y()
            if abs(RankingPage._wheel_accum) >= 360:
                delta = -1 if RankingPage._wheel_accum > 0 else 1
                RankingPage._user_cols = max(1, min(10, RankingPage._user_cols + delta))
                RankingPage._wheel_accum = 0
                self._cols = RankingPage._user_cols
                self._build_grid()
        # 普通滚轮不触发滚动（已由 eventFilter 拦截）

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self.results or RankingPage._user_cols > 0:
            return
        new_cols = self._auto_cols()
        if new_cols != self._cols:
            self._cols = new_cols
            self._build_grid()


# ═══════════════════════════════════════════════════════════════════════
# 主页（Dashboard）
# ═══════════════════════════════════════════════════════════════════════

class DashboardPage(QFrame):
    processRequested = pyqtSignal(list)
    folderSelected = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("DashboardPage")
        self._crop_size = 600
        self._setup_ui()

    def _setup_ui(self):
        layout = QVBoxLayout(self); layout.setAlignment(Qt.AlignCenter); layout.setSpacing(0)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addStretch()  # 顶部弹簧

        # 统一卡片容器
        self._main_card = CardWidget()
        card = self._main_card
        cl = QVBoxLayout(card); cl.setSpacing(16); cl.setContentsMargins(36, 28, 36, 24)
        card.setMinimumWidth(400); card.setMinimumHeight(300)

        cl.addWidget(TitleLabel("SharpnessPicker"), alignment=Qt.AlignCenter)
        cl.addWidget(BodyLabel("从多张相似照片中自动挑选最清晰的一张"), alignment=Qt.AlignCenter)

        # 拖拽区（唯一天空变化的区域）
        self.drop = CardWidget(); self.drop.setAcceptDrops(True)
        self.drop.setMinimumHeight(140)
        dl = QVBoxLayout(self.drop); dl.setAlignment(Qt.AlignCenter); dl.setSpacing(8)
        self._drop_icon = BodyLabel("📷")
        self._drop_icon.setStyleSheet("font-size: 56px;")

        dl.addWidget(self._drop_icon, alignment=Qt.AlignCenter)
        dl.addWidget(BodyLabel("拖拽照片或点击下方按钮"), alignment=Qt.AlignCenter)
        self.drop.dragEnterEvent = lambda e: e.acceptProposedAction() if e.mimeData().hasUrls() else None
        self.drop.dropEvent = lambda e: self._drop(e)
        cl.addWidget(self.drop, 1)  # stretch=1 使拖拽区随卡片高度变化

        # 裁切 + 对焦
        cr = QHBoxLayout(); cr.setSpacing(16)
        cr.addWidget(BodyLabel("裁切区域"))
        self.crop_slider = Slider(Qt.Horizontal); self.crop_slider.setRange(50, 2000); self.crop_slider.setValue(800)
        self.crop_slider.valueChanged.connect(lambda v: (
            setattr(self, '_crop_size', v), self.crop_lbl.setText(f"{v}×{v}")))
        cr.addWidget(self.crop_slider); self.crop_lbl = BodyLabel("800×800"); self.crop_lbl.setFixedWidth(80); cr.addWidget(self.crop_lbl)
        cl.addLayout(cr)
        # 检测模式选择
        fr = QHBoxLayout(); fr.setSpacing(12)
        fr.addStretch(); fr.addWidget(BodyLabel("检测模式"))
        self._detect_combo = ComboBox()
        self._detect_combo.addItems(["在对焦点采样", "手动框选"])
        self._detect_combo.setMinimumWidth(160)
        fr.addWidget(self._detect_combo); fr.addStretch()
        cl.addLayout(fr)

        # 按钮
        br = QHBoxLayout(); br.setAlignment(Qt.AlignCenter); br.setSpacing(16)
        self.select_btn = PrimaryPushButton("📁 选择照片文件"); self.select_btn.setMinimumWidth(200)
        self.select_btn.clicked.connect(self._select); br.addWidget(self.select_btn)
        self.folder_btn = PushButton("📂 自动扫描相似照片")
        self.folder_btn.clicked.connect(self._select_folder); br.addWidget(self.folder_btn)
        self.cancel_btn = PushButton("取消处理"); self.cancel_btn.setIcon(FI.CANCEL.icon()); self.cancel_btn.setVisible(False); self.cancel_btn.setMinimumWidth(140)
        br.addWidget(self.cancel_btn); cl.addLayout(br)

        # 进度
        self.progress = ProgressBar(); self.progress.setVisible(False)
        cl.addWidget(self.progress)
        self.progress_lbl = BodyLabel(""); self.progress_lbl.setVisible(False); self.progress_lbl.setAlignment(Qt.AlignCenter)
        cl.addWidget(self.progress_lbl)
        self.scanning_lbl = BodyLabel(""); self.scanning_lbl.setVisible(False); self.scanning_lbl.setAlignment(Qt.AlignCenter)
        self.scanning_lbl.setStyleSheet("color: #88889a;")
        cl.addWidget(self.scanning_lbl)

        layout.addWidget(card, alignment=Qt.AlignCenter)
        layout.addSpacing(8)
        from PyQt5.QtWidgets import QGraphicsOpacityEffect  # 放在文件顶部导入区

        fmt = CaptionLabel("支持 JPG · PNG · ARW · CR2 · NEF · RAF · DNG 格式")
        fmt.setStyleSheet("color: #88889a;")  # 灰色，不用 alpha
        opacity_effect = QGraphicsOpacityEffect()
        opacity_effect.setOpacity(0.4)  # 40% 不透明
        fmt.setGraphicsEffect(opacity_effect)
        layout.addWidget(fmt, alignment=Qt.AlignCenter)
        layout.addStretch()  # 底部弹簧

    def showEvent(self, event):
        super().showEvent(event)
        # 强制在显示时触发布局刷新，解决启动时图标没有变大的问题
        QTimer.singleShot(0, lambda: self.resizeEvent(None))

    def resizeEvent(self, event):
        if event:
            super().resizeEvent(event)
        w = max(400, int(self.width() * 0.6))
        h = max(300, int(self.width() * 0.42))
        self._main_card.setFixedWidth(w)
        self._main_card.setMinimumHeight(h)
        self.drop.setMinimumHeight(max(120, int(h * 0.35)))
        self._drop_icon.setStyleSheet(f"font-size: {max(40, int(h * 0.18))}px;")

    def _drop(self, e):
        files = [u.toLocalFile() for u in e.mimeData().urls()
                 if u.toLocalFile().lower().endswith(('.jpg', '.jpeg', '.png', '.arw', '.cr2', '.nef', '.raf', '.dng'))]
        if files: self.processRequested.emit(files)

    def _select(self):
        files, _ = QFileDialog.getOpenFileNames(self, "选择照片", "",
            "所有支持格式 (*.jpg *.jpeg *.png *.arw *.cr2 *.nef *.raf *.dng);;JPEG (*.jpg *.jpeg);;PNG (*.png);;RAW (*.arw *.cr2 *.nef *.raf *.dng);;所有文件 (*.*)")
        if files: self.processRequested.emit(files)

    def _select_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "选择包含照片的文件夹")
        if folder:
            self.folderSelected.emit(folder)

    def set_processing(self, active):
        self.select_btn.setVisible(not active); self.cancel_btn.setVisible(active)
        self.folder_btn.setVisible(not active)
        self.progress.setVisible(active); self.progress_lbl.setVisible(active)
        if active:
            self.cancel_btn.setEnabled(True); self.cancel_btn.setText("取消处理")
        else:
            self.progress.setValue(0); self.progress_lbl.setText("")

    def set_progress(self, cur, tot, fn):
        self.progress.setValue(int(cur / tot * 100))
        self.progress_lbl.setText(f"处理中: {fn if len(fn) <= 40 else fn[:37] + '...'}")

    @property
    def crop_size(self): return self._crop_size


# ═══════════════════════════════════════════════════════════════════════
# 全部批次页面
# ═══════════════════════════════════════════════════════════════════════

class AllBatchesPage(QFrame):
    batchSelected = pyqtSignal(str)
    keepAllRequested = pyqtSignal()
    clearAllRequested = pyqtSignal()
    mergeRequested = pyqtSignal(list)

    def __init__(self, batch_manager, parent=None):
        super().__init__(parent)
        self.setObjectName("AllBatchesPage")
        self._bm = batch_manager
        self._card_w = 180
        self._user_cols = 0  # 0=auto
        self._rebuild_timer = None
        layout = QVBoxLayout(self); layout.setContentsMargins(24, 16, 24, 16); layout.setSpacing(12)

        # 标题栏 + 按钮
        bar = QHBoxLayout()
        _tl = TitleLabel("全部历史")
        bar.addWidget(_tl)
        bar.addStretch()

        self._merge_btn = TogglePushButton("合并组"); self._merge_btn.setIcon(FI.CHECKBOX.icon())
        self._merge_btn._set_text = self._merge_btn.setText
        def _set_text_with_icon(t):
            self._merge_btn._set_text(t)
            if t == "合并组":
                self._merge_btn.setIcon(FI.CHECKBOX.icon())
            else:
                self._merge_btn.setIcon(QIcon())
        self._merge_btn.setText = _set_text_with_icon
        self._merge_btn.clicked.connect(self._toggle_merge_mode)
        bar.addWidget(self._merge_btn)
        self._clear_btn = PushButton("清除所有历史"); self._clear_btn.setIcon(FI.DELETE.icon())
        self._clear_btn.clicked.connect(self.clearAllRequested.emit)
        bar.addWidget(self._clear_btn)
        self._keep_all_btn = PrimaryPushButton("全部仅保留最清晰")
        self._keep_all_btn.clicked.connect(self.keepAllRequested.emit)
        bar.addWidget(self._keep_all_btn)

        layout.addLayout(bar)
        self._merge_mode = False
        self._selected = set()

        self.scroll = ScrollArea(); self.scroll.setWidgetResizable(True)
        self.scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")
        self._container = QWidget()
        self._container.setStyleSheet("background: transparent;")
        self._grid = QGridLayout(self._container)
        self._grid.setSpacing(12); self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self._empty_lbl = CaptionLabel("暂无处理历史，拖入照片开始使用")
        self._empty_lbl.setAlignment(Qt.AlignCenter)
        self._grid.addWidget(self._empty_lbl, 0, 0)
        self.scroll.setWidget(self._container); layout.addWidget(self.scroll)
        # 拦截 scrollarea 的滚轮，支持 Ctrl+滚轮切列数
        self.scroll.viewport().installEventFilter(self)

    def _auto_cols(self):
        if self._user_cols > 0:
            return self._user_cols
        w = self.scroll.viewport().width() if self.scroll.viewport() else 800
        if w < 250: return 1
        return max(1, (w + 12) // (self._card_w + 12))
    def _set_cols(self, n):
        self._user_cols = max(1, min(10, n))

    def _thumb(self, batch, size):
        thumb = QLabel(); thumb.setFixedSize(size, size); thumb.setScaledContents(True)
        thumb.setAlignment(Qt.AlignCenter)
        # 完整原图缩略图模式：用冠军照片的完整原图缩略图
        mode = RankingPage._thumb_mode
        if mode >= 1 and batch.status == "done":
            path = batch.results[0].get('path', '') if batch.results else ''
            # 仅当缩略图已在缓存中才使用；未命中交给后台预热线程，
            # 避免在界面线程同步解码 RAW/解析大 JSON 造成卡顿
            if path and os.path.exists(path) and _has_thumb(path, size):
                arr = _load_thumb_fast(path, size, batch.results[0] if batch.results else None)
                if arr is not None and arr.size > 0:
                    h, w, c = arr.shape
                    pix = QPixmap.fromImage(QImage(arr.data, w, h, w * 3, QImage.Format_RGB888).copy())
                    thumb.setPixmap(pix)
                    thumb.setStyleSheet("border-radius: 8px;")
                    return thumb
        if batch.thumbnail is not None:
            thumb.setPixmap(batch.thumbnail)
            thumb.setStyleSheet("border-radius: 8px;")
            return thumb
        colors = {"done": "#0a2a0a", "processing": "#2a2a0a", "error": "#2a0a0a", "pending": "#1a1a1e"}
        icons = {"done": "✅", "processing": "🔄", "error": "❌", "pending": "⏳"}
        if batch.status == "done" and getattr(batch, 'kept', False):
            thumb.setText("🗑️")
            thumb.setStyleSheet("background: #2a1a0a; border-radius: 8px; font-size: 32px;")
        else:
            thumb.setText(icons.get(batch.status, "📷"))
            thumb.setStyleSheet(f"background: {colors.get(batch.status, '#1a1a1e')}; border-radius: 8px; font-size: 32px;")
        return thumb

    def _toggle_merge_mode(self):
        # TogglePushButton 每次点击都会自动切换 checked 状态，
        # 所以第二次点击（确认）时 isChecked() 已经是 False
        if not self._merge_btn.isChecked():
            if self._merge_mode and len(self._selected) >= 2:
                # 确认合并
                self.mergeRequested.emit(list(self._selected))
                self._merge_mode = False
                self._selected.clear()
                self._merge_btn.setText("合并组")
                self.refresh()
                return
            # 取消选择
            self._merge_mode = False
            self._selected.clear()
            self._merge_btn.setText("合并组")
            self.refresh()
            return
        if len(self._bm.all_batches()) < 2:
            self._merge_btn.setChecked(False)
            InfoBar.warning("提示", "至少需要 2 个批次才能合并", duration=2000, parent=self, position=InfoBarPosition.TOP)
            return
        # 进入选择模式
        self._merge_mode = True
        self._selected.clear()
        self._merge_btn.setText("请多选照片")

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Wheel and event.modifiers() & Qt.ControlModifier:
            event.accept()
            self.wheelEvent(event)
            return True
        return super().eventFilter(obj, event)

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self.refresh)

    def refresh(self):
        while self._grid.count():
            item = self._grid.takeAt(0)
            w = item.widget()
            if w and w is not self._empty_lbl:
                w.deleteLater()
        batches = self._bm.all_batches()
        self._empty_lbl.setVisible(len(batches) == 0)
        if not batches:
            self._grid.addWidget(self._empty_lbl, 0, 0)
            return
        cols = self._auto_cols()
        if self._user_cols > 0:
            vw = self.scroll.viewport().width() if self.scroll.viewport() else 800
            self._card_w = max(140, (vw - (cols - 1) * 12 - 24) // cols)
        thumb_s = max(80, self._card_w - 40)
        for i, b in enumerate(batches):
            card = CardWidget(); card.setFixedSize(self._card_w, self._card_w + 54)
            cv = QVBoxLayout(card); cv.setContentsMargins(18, 18, 18, 8); cv.setSpacing(4)
            icons = {"done": "✅", "processing": "🔄", "error": "❌", "pending": "⏳"}
            cv.addWidget(self._thumb(b, thumb_s), alignment=Qt.AlignCenter)
            icon = "🗑️" if (b.status == "done" and getattr(b, 'kept', False)) else icons.get(b.status, '📷')
            cv.addWidget(StrongBodyLabel(f"{icon} {b.name}"))
            cv.addWidget(CaptionLabel(f"{len(b.files)} 张 · {time.strftime('%H:%M', time.localtime(b.timestamp))}"))
            if b.status == "done" and b.results:
                cv.addWidget(CaptionLabel(f"冠军: {b.results[0]['name'][:20]}"))
            elif b.status == "done" and getattr(b, 'champion', ''):
                cv.addWidget(CaptionLabel(f"冠军: {b.champion[:20]}"))
            elif b.status == "error":
                cv.addWidget(CaptionLabel(b.error_msg[:40]))
            def _on_card_click(e, bid=b.id, card=card):
                if self._merge_mode:
                    if bid in self._selected:
                        self._selected.discard(bid)
                        card.setStyleSheet("")
                    else:
                        self._selected.add(bid)
                        card.setStyleSheet("CardWidget { border: 2px solid #00ed64; }")
                    self._merge_btn.setText(f"确认合并 ({len(self._selected)}组)" if self._selected else "请多选照片")
                elif self._bm.get(bid) is not None:
                    self.batchSelected.emit(bid)
            card.mousePressEvent = _on_card_click
            card.mouseReleaseEvent = lambda e: None  # 阻止 CardWidget.clicked(int) 签名不匹配崩溃
            self._grid.addWidget(card, i // cols, i % cols)

    def wheelEvent(self, event):
        if event.modifiers() & Qt.ControlModifier:
            delta = -1 if event.angleDelta().y() > 0 else 1  # 滚轮上=放大(列数减), 下=缩小(列数加)
            if self._user_cols <= 0:
                self._user_cols = self._auto_cols()
            self._user_cols = max(1, min(10, self._user_cols + delta))
            self.refresh()
        else:
            super().wheelEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._rebuild_timer is not None:
            self.killTimer(self._rebuild_timer)
        self._rebuild_timer = self.startTimer(150)

    def timerEvent(self, event):
        if self._rebuild_timer is not None:
            self.killTimer(self._rebuild_timer)
            self._rebuild_timer = None
        self.refresh()


# ═══════════════════════════════════════════════════════════════════════
# 主窗口
# ═══════════════════════════════════════════════════════════════════════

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

