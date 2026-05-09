import sys, os
os.environ['QWIDGETS_TIPS'] = '0'
import numpy as np, shutil, threading
from pathlib import Path
from PIL import Image as PILImage

from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QGridLayout, QScrollArea, QStackedWidget, QFrame, QLabel,
    QFileDialog, QGraphicsView, QGraphicsScene, QDialog, QSizePolicy, QSpacerItem
)
from PySide6.QtCore import Qt, Signal, QThread, QTimer, QMimeData, QPoint, QSize, QRect
from PySide6.QtGui import QPixmap, QImage, QDrag, QColor, QPalette, QFont, QIcon, QPen

from qfluentwidgets import (
    PushButton, PrimaryPushButton, CardWidget, Slider, ProgressBar, ScrollArea,
    InfoBar, InfoBarPosition, setTheme, Theme, FluentIcon as FI,
    TitleLabel, BodyLabel, CaptionLabel, StrongBodyLabel, SubtitleLabel,
    SwitchButton, setThemeColor
)

try:
    import rawpy; RAWPY_AVAILABLE = True
except ImportError:
    RAWPY_AVAILABLE = False

# ═══════════════════════════════════════════════════════════════════════
# 算法层
# ═══════════════════════════════════════════════════════════════════════

class RawSharpnessPicker:
    def __init__(self):
        self.results = []
        self._rgb_cache = (None, None)

    def _find_exiftool(self):
        found = shutil.which('exiftool') or shutil.which('exiftool.exe')
        if found and os.path.exists(found): return found
        for p in [os.path.expandvars(v) for v in [
            r'%LOCALAPPDATA%\Programs\ExifTool\ExifTool.exe',
            r'%ProgramFiles%\ExifTool\ExifTool.exe',
            r'%ProgramFiles(x86)%\ExifTool\ExifTool.exe',
        ]] + [r'C:\Program Files\ExifTool\ExifTool.exe',
              r'C:\Program Files (x86)\ExifTool\ExifTool.exe']:
            if os.path.exists(p): return p
        if getattr(sys, 'frozen', False):
            local = os.path.join(os.path.dirname(sys.executable), 'exiftool.exe')
            if os.path.exists(local): return local
        return None

    def _run_exiftool(self, image_path):
        try:
            import subprocess, json
            exif = self._find_exiftool()
            if not exif: return None
            r = subprocess.run([exif, '-json', image_path],
                               capture_output=True, text=True, timeout=30)
            return json.loads(r.stdout)[0]
        except Exception: return None

    def _exiftool_focus(self, image_path, et_data=None):
        d = et_data if et_data is not None else self._run_exiftool(image_path)
        if d is None: return None
        fl = d.get('FocusLocation')
        if fl and isinstance(fl, str):
            parts = fl.strip().split()
            if len(parts) >= 4:
                rw, rh, fx, fy = int(parts[0]), int(parts[1]), int(parts[2]), int(parts[3])
                if 0 < fx < rw and 0 < fy < rh: return (fx, fy)
                if 0 < fy < rw and 0 < fx < rh: return (fy, fx)
        return None

    def _exiftool_meta(self, image_path, et_data=None):
        d = et_data if et_data is not None else self._run_exiftool(image_path)
        result = {}
        if d is None: return result
        for k in ['FocusLocation', 'FocusFrameSize', 'AFPointSelected']:
            if k in d: result[k] = d[k]
        return result

    def _load_rgb(self, image_path, as_bgr=False):
        ext = Path(image_path).suffix.lower()
        if ext in ['.arw', '.raf', '.cr2', '.cr3', '.nef', '.dng'] and RAWPY_AVAILABLE:
            with rawpy.imread(image_path) as raw:
                rgb = raw.postprocess(use_camera_wb=True, half_size=False, output_bps=8)
        else:
            pil = PILImage.open(image_path).convert('RGB')
            rgb = np.array(pil)
        return rgb[:, :, ::-1].copy() if as_bgr else rgb

    def _grid_search_sharpest(self, image_path=None, grid_step=400, sample_size=150, rgb=None):
        if rgb is None: rgb = self._load_rgb(image_path)
        h, w = rgb.shape[:2]
        best_score, best_center = -1, (w // 2, h // 2)
        half = sample_size // 2
        for y in range(half, h - half, grid_step):
            for x in range(half, w - half, grid_step):
                region = rgb[y - half:y + half, x - half:x + half]
                score = self.calculate_sharpness(region)
                if score > best_score: best_score, best_center = score, (x, y)
        return best_center

    def extract_focus_region(self, image_path=None, focus_point=None, size=400, rgb=None):
        try:
            if rgb is None: rgb = self._load_rgb(image_path)
            h, w = rgb.shape[:2]
            x, y = focus_point
            x, y = max(0, min(x, w - 1)), max(0, min(y, h - 1))
            left, right = max(0, x - size // 2), min(w, x + size // 2)
            top, bottom = max(0, y - size // 2), min(h, y + size // 2)
            region = rgb[top:bottom, left:right]
            if region.shape[0] < size or region.shape[1] < size:
                padded = np.zeros((size, size, 3), dtype=np.uint8)
                padded[:region.shape[0], :region.shape[1]] = region
                region = padded
            return region
        except Exception as e:
            print(f"提取区域失败 {image_path}: {e}")
            return None

    def calculate_sharpness(self, image_region):
        if image_region is None: return 0
        f = image_region.astype(np.float64)
        gray = 0.2989 * f[:, :, 0] + 0.5870 * f[:, :, 1] + 0.1140 * f[:, :, 2]
        lap = np.zeros_like(gray)
        lap[1:-1, 1:-1] = (gray[:-2, 1:-1] + gray[2:, 1:-1] +
                            gray[1:-1, :-2] + gray[1:-1, 2:] - 4 * gray[1:-1, 1:-1])
        lap_abs = np.abs(lap[1:-1, 1:-1])
        threshold = lap_abs.mean() + lap_abs.std()
        strong = lap_abs[lap_abs >= threshold]
        return float(strong.var()) if len(strong) >= 20 else 0.0

    def _process_one(self, file_path, manual_center, crop_size):
        et = self._run_exiftool(file_path)
        focus_point = manual_center if manual_center else self._exiftool_focus(file_path, et_data=et)
        need_grid = (focus_point is None)
        rgb = self._load_rgb(file_path) if need_grid else None
        if need_grid: focus_point = self._grid_search_sharpest(file_path, rgb=rgb)
        if rgb is not None: self._rgb_cache = (file_path, rgb)
        exif_info = self._exiftool_meta(file_path, et_data=et)
        region = self.extract_focus_region(file_path, focus_point, size=crop_size, rgb=rgb)
        sharpness = self.calculate_sharpness(region)
        return {'path': file_path, 'name': os.path.basename(file_path),
                'focus_point': focus_point, 'exif_info': exif_info,
                'sharpness': sharpness, 'region': region}

    def process_files(self, file_paths, progress_callback=None, manual_center=None,
                      cancel_flag=None, crop_size=400):
        from concurrent.futures import ThreadPoolExecutor, as_completed
        self.results = []
        if not file_paths: return self.results
        n = len(file_paths); done = [0]
        with ThreadPoolExecutor(max_workers=min(4, n)) as ex:
            futs = {ex.submit(self._process_one, p, manual_center, crop_size): p
                    for p in file_paths}
            for fut in as_completed(futs):
                if cancel_flag and cancel_flag():
                    ex.shutdown(wait=False, cancel_futures=True); break
                r = fut.result(); self.results.append(r); done[0] += 1
                if progress_callback: progress_callback(done[0], n, r['name'])
        self.results.sort(key=lambda x: x['sharpness'], reverse=True)
        return self.results

    def keep_sharpest_only(self):
        if not self.results: return 0
        best_path = self.results[0]['path']
        best_dir = os.path.dirname(best_path)
        trash_dir = os.path.join(best_dir, "待删除")
        os.makedirs(trash_dir, exist_ok=True)
        count = 0
        for result in self.results[1:]:
            src = result['path']
            if os.path.dirname(src) != best_dir:
                sub_dir = os.path.join(trash_dir, os.path.basename(os.path.dirname(src)))
                os.makedirs(sub_dir, exist_ok=True)
                shutil.move(src, os.path.join(sub_dir, result['name']))
            else:
                shutil.move(src, os.path.join(trash_dir, result['name']))
            count += 1
        return count


# ═══════════════════════════════════════════════════════════════════════
# 全尺寸预览
# ═══════════════════════════════════════════════════════════════════════

class FullPreviewDialog(QDialog):
    def __init__(self, image_path, focus_point=(0, 0), crop_size=400, parent=None):
        super().__init__(parent)
        self._fp = focus_point; self._cs = crop_size
        self.setWindowTitle(f"预览 - {os.path.basename(image_path)}")
        self.resize(1200, 800)
        self.setStyleSheet("background: #121214;")
        self.setWindowFlags(Qt.Window | Qt.WindowCloseButtonHint | Qt.WindowMaximizeButtonHint)
        layout = QVBoxLayout(self); layout.setContentsMargins(0, 0, 0, 0); layout.setSpacing(0)
        self.view = QGraphicsView()
        self.view.setStyleSheet("border: none; background: #000;")
        self.view.setDragMode(QGraphicsView.ScrollHandDrag)
        self.view.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        layout.addWidget(self.view)
        self._scene = QGraphicsScene(self); self.view.setScene(self._scene)
        img = self._load_image(image_path)
        self._img_loaded = img is not None
        if self._img_loaded:
            self._pix = QPixmap.fromImage(img)
            self._scene.addPixmap(self._pix)
            self._scene.setSceneRect(self._pix.rect())
            self._draw_crop_indicator()
        # 底部栏
        bar = QHBoxLayout(); bar.setContentsMargins(8, 4, 8, 4); bar.setSpacing(8)
        self._mode_lbl = CaptionLabel("整图"); self._mode_lbl.setStyleSheet("color: #888;")
        bar.addStretch(); bar.addWidget(self._mode_lbl)
        btn_fit = PushButton("整图"); btn_fit.clicked.connect(lambda: self._zoom("fit"))
        bar.addWidget(btn_fit)
        btn_crop = PushButton("裁切处"); btn_crop.clicked.connect(lambda: self._zoom("crop"))
        bar.addWidget(btn_crop)
        bar.addWidget(CaptionLabel("滚轮缩放 · 拖拽平移 · ESC 关闭"))
        bar.addStretch(); layout.addLayout(bar)
        self.setWindowState(Qt.WindowMaximized)
        if self._img_loaded:
            QTimer.singleShot(0, lambda: self.view.fitInView(
                self._scene.sceneRect(), Qt.KeepAspectRatio))

    def _load_image(self, image_path):
        try:
            ext = Path(image_path).suffix.lower()
            if ext in ['.arw', '.raf', '.cr2', '.cr3', '.nef', '.dng'] and RAWPY_AVAILABLE:
                import rawpy
                with rawpy.imread(image_path) as raw:
                    rgb = raw.postprocess(use_camera_wb=True, half_size=False, output_bps=8)
            else:
                rgb = np.array(PILImage.open(image_path).convert('RGB'))
            self._img_data = rgb; h, w, c = rgb.shape
            return QImage(rgb.data, w, h, w * 3, QImage.Format_RGB888).copy()
        except Exception: return None

    def _draw_crop_indicator(self):
        fx, fy = self._fp; half = self._cs // 2
        h = self._pix.height(); w = self._pix.width()
        x1, y1 = max(0, fx - half), max(0, fy - half)
        x2, y2 = min(w, fx + half), min(h, fy + half)
        pen = QPen(QColor("#00ed64"), 2); pen.setStyle(Qt.DashLine)
        self._scene.addRect(x1, y1, x2 - x1, y2 - y1, pen)

    def _zoom(self, mode):
        if mode == "fit":
            self.view.fitInView(self._scene.sceneRect(), Qt.KeepAspectRatio)
        else:
            fx, fy = self._fp; half = max(self._cs // 2, 200)
            h, w = self._pix.height(), self._pix.width()
            rect = QRect(max(0, fx - half), max(0, fy - half),
                         min(w, fx + half) - max(0, fx - half),
                         min(h, fy + half) - max(0, fy - half))
            self.view.fitInView(rect, Qt.KeepAspectRatio)
        self._mode_lbl.setText(mode)

    def wheelEvent(self, event):
        if event.modifiers() & Qt.ControlModifier:
            self.view.scale(*(1.15 if event.angleDelta().y() > 0 else 0.87 for _ in range(2)))
        else:
            super().wheelEvent(event)


# ═══════════════════════════════════════════════════════════════════════
# 排名卡片
# ═══════════════════════════════════════════════════════════════════════

class RankingCard(CardWidget):
    clicked = Signal(int)
    orderChanged = Signal()

    def __init__(self, idx, result, thumb_px, results_ref, parent=None):
        super().__init__(parent)
        self.idx = idx; self.result = result; self.results_ref = results_ref
        self._drag_start = None
        self.setAcceptDrops(True)
        self.setFixedWidth(thumb_px + 20)

        view = QVBoxLayout(self)
        view.setContentsMargins(6, 8, 6, 10); view.setSpacing(4)

        # 排名号
        rc = {0: "#00ed64", 1: "#a8b3bc", 2: "#cd7f32"}.get(idx, "#88889a")
        rank = SubtitleLabel(f"#{idx + 1}")
        rank.setStyleSheet(f"color: {rc};")
        view.addWidget(rank)

        # 图片
        rt = result.get('region')
        if rt is not None:
            self._arr = np.array(PILImage.fromarray(rt).resize(
                (thumb_px, thumb_px), PILImage.Resampling.NEAREST))
        else:
            self._arr = np.zeros((thumb_px, thumb_px, 3), dtype=np.uint8)
        h, w, c = self._arr.shape
        pix = QPixmap.fromImage(QImage(self._arr.data, w, h, w * 3, QImage.Format_RGB888).copy())
        self._img_lbl = QLabel()
        self._img_lbl.setPixmap(pix); self._img_lbl.setFixedSize(thumb_px, thumb_px)
        self._img_lbl.setScaledContents(True)
        self._img_lbl.setStyleSheet("border-radius: 6px;")
        view.addWidget(self._img_lbl, alignment=Qt.AlignCenter)

        name = BodyLabel(result['name'])
        name.setWordWrap(True); name.setMaximumHeight(34)
        view.addWidget(name)

        score = StrongBodyLabel(f"清晰度 {result['sharpness']:.1f}")
        score.setStyleSheet("color: #00ed64;")
        view.addWidget(score)

        ei = result.get('exif_info', {}); loc = ei.get('FocusLocation', '')
        fp = result['focus_point']
        ls = f"焦点 ({loc.strip().split()[2]},{loc.strip().split()[3]})" if (loc and isinstance(loc, str) and len(loc.strip().split()) >= 4) else f"网格 ({fp[0]},{fp[1]})"
        fl = CaptionLabel(ls); fl.setStyleSheet("color: #88889a;")
        view.addWidget(fl)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag_start = event.position().toPoint()

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.LeftButton and self._drag_start is not None:
            if (event.position().toPoint() - self._drag_start).manhattanLength() > 10:
                drag = QDrag(self); mime = QMimeData(); mime.setText(str(self.idx))
                drag.setMimeData(mime)
                grab = self.grab().scaled(int(self.width() * 1.05),
                                          int(self.height() * 1.05),
                                          Qt.KeepAspectRatio, Qt.SmoothTransformation)
                drag.setPixmap(grab)
                drag.setHotSpot(QPoint(grab.width() // 2, grab.height() // 2))
                drag.exec(Qt.MoveAction)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self._drag_start is not None:
            if (event.position().toPoint() - self._drag_start).manhattanLength() <= 5:
                self.clicked.emit(self.idx)
        self._drag_start = None

    def dragEnterEvent(self, event):
        if event.mimeData().hasText():
            event.acceptProposedAction()
            self.setStyleSheet("RankingCard { border-left: 5px solid #00ed64; }")

    def dragLeaveEvent(self, event):
        self.setStyleSheet("")

    def dropEvent(self, event):
        src, dst = int(event.mimeData().text()), self.idx
        if src != dst:
            r = self.results_ref; r[src], r[dst] = r[dst], r[src]
            self.orderChanged.emit()
        event.setDropAction(Qt.MoveAction); event.accept()
        self.setStyleSheet("")


# ═══════════════════════════════════════════════════════════════════════
# 排名页面
# ═══════════════════════════════════════════════════════════════════════

class RankingPage(QWidget):
    backRequested = Signal()
    keepRequested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.results = []; self._cols = 3; self._thumb_px = 280
        self._cards = []; self._rebuild_timer = None
        self._setup_ui()

    def _setup_ui(self):
        self.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 16, 24, 16); layout.setSpacing(12)

        bar = QHBoxLayout()
        self.top_lbl = SubtitleLabel("📸 排名")
        bar.addWidget(self.top_lbl); bar.addStretch()
        back = PushButton("◀ 返回")
        back.clicked.connect(self.backRequested.emit); bar.addWidget(back)
        self.keep_btn = PushButton("🗑️ 仅保留最清晰")
        self.keep_btn.clicked.connect(self.keepRequested.emit)
        self.keep_btn.setStyleSheet("""
            QPushButton { background: #e63946; color: white; border-radius: 20px;
                          font-size: 13px; padding: 10px 24px; border: none;
                          font-weight: bold; }
            QPushButton:hover { background: #c1121f; }
        """)
        bar.addWidget(self.keep_btn)
        layout.addLayout(bar)

        hint = CaptionLabel("拖拽卡片排序 · 点击图片预览 · Ctrl+滚轮切列数")
        hint.setStyleSheet("color: #5a5a6a;")
        layout.addWidget(hint)

        self.scroll = ScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setStyleSheet("""
            QScrollArea { border: none; background: transparent; }
            QScrollBar:vertical {
                width: 8px; background: transparent; margin: 0;
            }
            QScrollBar::handle:vertical {
                background: #3a3a3e; border-radius: 4px; min-height: 30px;
            }
            QScrollBar::handle:vertical:hover {
                background: #5a5a5e;
            }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
                height: 0px;
            }
            QScrollBar:horizontal {
                height: 8px; background: transparent;
            }
            QScrollBar::handle:horizontal {
                background: #3a3a3e; border-radius: 4px; min-width: 30px;
            }
            QScrollBar::handle:horizontal:hover {
                background: #5a5a5e;
            }
            QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
                width: 0px;
            }
        """)
        self.grid_widget = QWidget()
        self.grid_widget.setStyleSheet("background: transparent;")
        self.grid_layout = QGridLayout(self.grid_widget)
        self.grid_layout.setSpacing(12); self.grid_layout.setContentsMargins(0, 0, 0, 0)
        self.grid_layout.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.scroll.setWidget(self.grid_widget)
        layout.addWidget(self.scroll)

    def set_results(self, results):
        self.results = results
        self._cols = self._auto_cols(); self._build_grid()

    def _auto_cols(self):
        w = self.scroll.viewport().width() if self.scroll.viewport() else 800
        if w < 500: return 1
        if w < 800: return 2
        if w < 1200: return 3
        if w < 1700: return 4
        return 5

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

        r0 = self.results[0]
        self.top_lbl.setText(f"📸 排名 · {n} 张 · {cols}列 · 冠军: {r0['name']} · {r0['sharpness']:.1f}")

        for idx, r in enumerate(self.results):
            card = RankingCard(idx, r, self._thumb_px, self.results)
            card.clicked.connect(self._on_preview)
            card.orderChanged.connect(self._build_grid)
            self._cards.append(card)
            self.grid_layout.addWidget(card, idx // cols, idx % cols)

    def _on_preview(self, idx):
        r = self.results[idx]
        FullPreviewDialog(r['path'], r['focus_point'],
                          r.get('crop_size', 400), self).exec()

    def wheelEvent(self, event):
        if event.modifiers() & Qt.ControlModifier:
            self._cols = max(1, min(10, self._cols + (-1 if event.angleDelta().y() > 0 else 1)))
            self._build_grid()
        else:
            super().wheelEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._rebuild_timer is not None: self.killTimer(self._rebuild_timer)
        self._rebuild_timer = self.startTimer(150)

    def timerEvent(self, event):
        if self._rebuild_timer is not None:
            self.killTimer(self._rebuild_timer); self._rebuild_timer = None
        self._cols = self._auto_cols(); self._build_grid()


# ═══════════════════════════════════════════════════════════════════════
# 手动框选对话框
# ═══════════════════════════════════════════════════════════════════════

class ManualSelectDialog(QDialog):
    def __init__(self, image_path, all_paths=None, rgb=None, parent=None):
        super().__init__(parent)
        self._paths = all_paths or [image_path]
        self._path_idx = self._paths.index(image_path) if image_path in self._paths else 0
        self._cur_path = image_path
        self._result = None
        self._sx = self._sy = self._ex = self._ey = -1
        self._ox = self._oy = 0; self._scale = 1.0

        if rgb is None:
            ext = Path(image_path).suffix.lower()
            if ext in ['.arw', '.raf', '.cr2', '.cr3', '.nef', '.dng'] and RAWPY_AVAILABLE:
                import rawpy
                with rawpy.imread(image_path) as raw:
                    rgb = raw.postprocess(use_camera_wb=True, half_size=False, output_bps=8)
            else:
                rgb = np.array(PILImage.open(image_path).convert('RGB'))
        self._img_data = rgb
        self._h, self._w, _ = rgb.shape
        qimg = QImage(rgb.data, self._w, self._h, self._w * 3, QImage.Format_RGB888).copy()
        self._pix = QPixmap.fromImage(qimg)

        self.setWindowTitle(f"框选比对区域 - {os.path.basename(image_path)}")
        self.resize(1400, 900)
        self.setWindowFlags(Qt.Window | Qt.WindowCloseButtonHint | Qt.WindowMaximizeButtonHint)
        self.setWindowState(Qt.WindowMaximized)

        layout = QVBoxLayout(self); layout.setContentsMargins(0, 0, 0, 0); layout.setSpacing(0)

        # 画布
        self.view = QGraphicsView()
        self.view.setStyleSheet("border: none; background: #121214;")
        self.view.setDragMode(QGraphicsView.NoDrag)
        self.view.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.view.setMouseTracking(True)
        self._scene = QGraphicsScene(self); self.view.setScene(self._scene)
        self._scene.addPixmap(self._pix)
        self._scene.setSceneRect(0, 0, self._w, self._h)
        layout.addWidget(self.view)
        QTimer.singleShot(0, lambda: self.view.fitInView(
            self._scene.sceneRect(), Qt.KeepAspectRatio))

        # 底部栏
        bar = QHBoxLayout(); bar.setContentsMargins(12, 6, 12, 6); bar.setSpacing(8)
        self._info = BodyLabel("按住鼠标左键拖拽画出正方形框选区域")
        self._info.setStyleSheet("color: #88889a;")
        bar.addWidget(self._info); bar.addStretch()
        if len(self._paths) > 1:
            next_btn = PushButton("下一张")
            next_btn.clicked.connect(self._next_image); bar.addWidget(next_btn)
        confirm = PrimaryPushButton("确认")
        confirm.clicked.connect(self._on_confirm); bar.addWidget(confirm)
        cancel_btn = PushButton("取消")
        cancel_btn.clicked.connect(self.reject); bar.addWidget(cancel_btn)
        layout.addLayout(bar)

        # 绑定事件
        self._zoomed = False
        self.view.mousePressEvent = self._press
        self.view.mouseMoveEvent = self._move
        self.view.mouseReleaseEvent = self._release
        self.view.wheelEvent = self._zoom

    def _to_img(self, pt):
        sp = self.view.mapToScene(pt)
        return max(0, min(self._w - 1, int(sp.x()))), max(0, min(self._h - 1, int(sp.y())))

    def _render_rect(self):
        # 清除旧矩形
        for item in list(self._scene.items()):
            if isinstance(item, QGraphicsView) or item == self._scene.items()[0]:
                continue
        # 简化：清除所有后重新添加 pixmap + rect
        self._scene.clear()
        self._scene.addPixmap(self._pix)
        if self._sx >= 0 and self._ex >= 0:
            x1, y1 = min(self._sx, self._ex), min(self._sy, self._ey)
            x2, y2 = max(self._sx, self._ex), max(self._sy, self._ey)
            pen = QPen(QColor("#00ed64"), 4)
            self._scene.addRect(x1, y1, x2 - x1, y2 - y1, pen)
            side = max(abs(self._ex - self._sx), abs(self._ey - self._sy))
            self._info.setText(f"正方形 {side}×{side} px · 滚轮缩放 · 点击确认")

    def _press(self, event):
        if event.button() == Qt.LeftButton:
            self._sx, self._sy = self._to_img(event.position().toPoint())
            self._ex, self._ey = self._sx, self._sy
            self._render_rect()

    def _move(self, event):
        if event.buttons() & Qt.LeftButton and self._sx >= 0:
            self._ex, self._ey = self._to_img(event.position().toPoint())
            dx, dy = self._ex - self._sx, self._ey - self._sy
            side = max(abs(dx), abs(dy))
            self._ex = self._sx + (side if dx >= 0 else -side)
            self._ey = self._sy + (side if dy >= 0 else -side)
            self._ex = max(0, min(self._w - 1, self._ex))
            self._ey = max(0, min(self._h - 1, self._ey))
            self._render_rect()

    def _release(self, event):
        pass

    def _zoom(self, event):
        self._zoomed = True
        self.view.scale(*(1.15 if event.angleDelta().y() > 0 else 0.87 for _ in range(2)))

    def _next_image(self):
        self._path_idx = (self._path_idx + 1) % len(self._paths)
        self._cur_path = self._paths[self._path_idx]
        self._reload_image()

    def _reload_image(self):
        ext = Path(self._cur_path).suffix.lower()
        if ext in ['.arw', '.raf', '.cr2', '.cr3', '.nef', '.dng'] and RAWPY_AVAILABLE:
            import rawpy
            with rawpy.imread(self._cur_path) as raw:
                rgb = raw.postprocess(use_camera_wb=True, half_size=False, output_bps=8)
        else:
            rgb = np.array(PILImage.open(self._cur_path).convert('RGB'))
        self._img_data = rgb; self._h, self._w, _ = rgb.shape
        qimg = QImage(rgb.data, self._w, self._h, self._w * 3, QImage.Format_RGB888).copy()
        self._pix = QPixmap.fromImage(qimg)
        self._scene.clear(); self._scene.addPixmap(self._pix)
        self._scene.setSceneRect(0, 0, self._w, self._h)
        self._sx = self._sy = self._ex = self._ey = -1
        self._zoomed = False
        self.view.fitInView(self._scene.sceneRect(), Qt.KeepAspectRatio)
        self.setWindowTitle(f"框选比对区域 - {os.path.basename(self._cur_path)}")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self._zoomed:
            self.view.fitInView(self._scene.sceneRect(), Qt.KeepAspectRatio)

    def _on_confirm(self):
        if self._sx >= 0 and max(abs(self._ex - self._sx), abs(self._ey - self._sy)) >= 10:
            cx = (self._sx + self._ex) // 2
            cy = (self._sy + self._ey) // 2
            side = max(abs(self._ex - self._sx), abs(self._ey - self._sy))
            self._result = (cx, cy, side)
        self.accept()

    def result(self):
        return self._result


# ═══════════════════════════════════════════════════════════════════════
# 主页
# ═══════════════════════════════════════════════════════════════════════

class MainPage(QWidget):
    processRequested = Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._crop_size = 400
        self._manual = False
        self._setup_ui()

    def _setup_ui(self):
        self.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignCenter); layout.setSpacing(20)
        layout.setContentsMargins(60, 48, 60, 48)

        # ── 标题区 ──
        title = TitleLabel("SharpnessPicker")
        title.setStyleSheet("font-size: 28px;")
        layout.addWidget(title, alignment=Qt.AlignCenter)
        layout.addWidget(BodyLabel("从多张相似照片中自动挑选最清晰的一张"),
                         alignment=Qt.AlignCenter)
        layout.addSpacing(4)

        # ── 拖拽区（CardWidget）──
        self.drop = CardWidget()
        self.drop.setAcceptDrops(True); self.drop.setMinimumHeight(160); self.drop.setMaximumWidth(600)
        dl = QVBoxLayout(self.drop); dl.setAlignment(Qt.AlignCenter); dl.setSpacing(10)
        icon_lbl = BodyLabel("📸"); icon_lbl.setStyleSheet("font-size: 36px;")
        dl.addWidget(icon_lbl, alignment=Qt.AlignCenter)
        dl.addWidget(BodyLabel("拖拽照片到此处，或点击下方按钮选择文件"),
                     alignment=Qt.AlignCenter)
        dl.addWidget(CaptionLabel("支持 JPG · PNG · ARW · CR2 · NEF · RAF · DNG"),
                     alignment=Qt.AlignCenter)
        self.drop.dragEnterEvent = self._drag_enter
        self.drop.dragLeaveEvent = self._drag_leave
        self.drop.dropEvent = self._drop
        layout.addWidget(self.drop, alignment=Qt.AlignCenter)

        # ── 设置区（CardWidget 包裹）──
        settings_card = CardWidget()
        settings_card.setMaximumWidth(600)
        sl = QVBoxLayout(settings_card); sl.setSpacing(14)
        sl.setContentsMargins(20, 16, 20, 16)

        # 裁切滑块
        cr = QHBoxLayout(); cr.setSpacing(12)
        cr.addWidget(BodyLabel("裁切区域"))
        self.crop_slider = Slider(Qt.Horizontal)
        self.crop_slider.setRange(50, 2000); self.crop_slider.setValue(400)
        self.crop_slider.valueChanged.connect(lambda v: (setattr(self, '_crop_size', v),
                                               self.crop_lbl.setText(f"{v}×{v}")))
        cr.addWidget(self.crop_slider)
        self.crop_lbl = BodyLabel("400×400"); self.crop_lbl.setFixedWidth(70)
        cr.addWidget(self.crop_lbl)
        sl.addLayout(cr)

        # 手动框选开关
        mr = QHBoxLayout(); mr.setSpacing(12)
        mr.addWidget(BodyLabel("对焦点检测"))
        self.manual_switch = SwitchButton()
        self.manual_switch.setOnText("手动")
        self.manual_switch.setOffText("自动")
        self.manual_switch.checkedChanged.connect(lambda v: setattr(self, '_manual', v))
        mr.addWidget(self.manual_switch); mr.addStretch()
        sl.addLayout(mr)

        layout.addWidget(settings_card, alignment=Qt.AlignCenter)

        # ── 按钮 ──
        br = QHBoxLayout(); br.setAlignment(Qt.AlignCenter); br.setSpacing(16)
        self.select_btn = PrimaryPushButton("📁 选择照片文件")
        self.select_btn.setMinimumWidth(240)
        self.select_btn.clicked.connect(self._select); br.addWidget(self.select_btn)
        self.cancel_btn = PushButton("✕ 取消处理")
        self.cancel_btn.setVisible(False); self.cancel_btn.setMinimumWidth(120)
        br.addWidget(self.cancel_btn)
        layout.addLayout(br)

        # ── 进度 ──
        self.progress = ProgressBar(); self.progress.setVisible(False)
        self.progress.setMaximumWidth(600)
        layout.addWidget(self.progress, alignment=Qt.AlignCenter)
        self.progress_lbl = BodyLabel(""); self.progress_lbl.setVisible(False)
        self.progress_lbl.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.progress_lbl)
        layout.addStretch()

    def _drag_enter(self, e):
        if e.mimeData().hasUrls(): e.acceptProposedAction()

    def _drag_leave(self, e): pass

    def _drop(self, e):
        files = [u.toLocalFile() for u in e.mimeData().urls()
                 if u.toLocalFile().lower().endswith(
                     ('.jpg', '.jpeg', '.png', '.arw', '.cr2', '.nef', '.raf', '.dng'))]
        if files: self.processRequested.emit(files)

    def _select(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, "选择照片", "",
            "所有支持格式 (*.jpg *.jpeg *.png *.arw *.cr2 *.nef *.raf *.dng);;"
            "JPEG (*.jpg *.jpeg);;PNG (*.png);;RAW (*.arw *.cr2 *.nef *.raf *.dng);;所有文件 (*.*)")
        if files: self.processRequested.emit(files)

    def set_processing(self, active):
        self.select_btn.setVisible(not active)
        self.cancel_btn.setVisible(active)
        self.progress.setVisible(active)
        self.progress_lbl.setVisible(active)
        if not active: self.progress.setValue(0); self.progress_lbl.setText("")

    def set_progress(self, cur, tot, fn):
        self.progress.setValue(int(cur / tot * 100))
        self.progress_lbl.setText(f"处理中: {fn if len(fn) <= 40 else fn[:37] + '...'}")

    @property
    def crop_size(self): return self._crop_size


# ═══════════════════════════════════════════════════════════════════════
# 主窗口
# ═══════════════════════════════════════════════════════════════════════

def _enable_mica(window):
    """Windows 11 云母效果"""
    try:
        import ctypes
        hwnd = int(window.winId())
        DWMWA_SYSTEMBACKDROP_TYPE = 38
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            hwnd, DWMWA_SYSTEMBACKDROP_TYPE,
            ctypes.byref(ctypes.c_int(2)), ctypes.sizeof(ctypes.c_int))
    except Exception:
        pass

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("SharpnessPicker")
        self.resize(1000, 720); self.setMinimumSize(500, 400)
        self.setAcceptDrops(True)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setStyleSheet("""
            QMainWindow { background: transparent; }
            QStackedWidget { background: transparent; }
        """)
        self.picker = RawSharpnessPicker()

    def showEvent(self, event):
        super().showEvent(event)
        _enable_mica(self)
        self._cancel_event = threading.Event(); self._worker = None

        self.stack = QStackedWidget(); self.setCentralWidget(self.stack)
        self.main_page = MainPage()
        self.main_page.processRequested.connect(self._process)
        self.main_page.cancel_btn.clicked.connect(self._cancel)
        self.stack.addWidget(self.main_page)
        self.rank_page = RankingPage()
        self.rank_page.backRequested.connect(lambda: self.stack.setCurrentWidget(self.main_page))
        self.rank_page.keepRequested.connect(self._keep)
        self.stack.addWidget(self.rank_page)

    def _process(self, files):
        supported = [f for f in files
                     if any(f.lower().endswith(e) for e in
                            ['.jpg', '.jpeg', '.png', '.arw', '.cr2', '.nef', '.raf', '.dng'])]
        if not supported:
            InfoBar.error("错误", "没有找到支持的图片格式！", duration=3000, parent=self); return

        # 手动框选模式
        manual_center = None
        crop = self.main_page.crop_size
        if self.main_page._manual:
            dlg = ManualSelectDialog(supported[0], all_paths=supported, parent=self)
            if dlg.exec() == QDialog.Accepted and dlg.result():
                cx, cy, side = dlg.result()
                manual_center = (cx, cy)
                if side >= 20:
                    crop = side
                    InfoBar.info("已选定", f"手动框选区域 {side}×{side}px",
                                 duration=2000, parent=self)
            else:
                InfoBar.info("提示", "已取消手动框选，使用自动检测",
                             duration=2000, parent=self)
                self.main_page._manual = False
                self.main_page.manual_switch.setChecked(False)

        self._cancel_event.clear(); self.main_page.set_processing(True)
        self._worker = ProcessWorker(self.picker, supported, crop, self._cancel_event,
                                     manual_center)
        self._worker.progress.connect(self.main_page.set_progress)
        self._worker.finished.connect(self._done)
        self._worker.error.connect(self._error)
        self._worker.start()

    def _cancel(self):
        self._cancel_event.set()
        self.main_page.cancel_btn.setEnabled(False); self.main_page.cancel_btn.setText("取消中...")

    def _done(self, results):
        self.main_page.set_processing(False)
        if self._worker:
            self._worker.quit(); self._worker.wait(2000)
            self._worker = None
        if self._cancel_event.is_set():
            InfoBar.info("已取消", "处理已取消", duration=2000, parent=self); return
        if not results:
            InfoBar.warning("提示", "处理结果为空", duration=3000, parent=self); return
        self.rank_page.set_results(results)
        self.stack.setCurrentWidget(self.rank_page)

    def _error(self, msg):
        self.main_page.set_processing(False)
        InfoBar.error("错误", f"处理出错:\n{msg[:300]}", duration=5000, parent=self)

    def _keep(self):
        n = self.picker.keep_sharpest_only()
        if n:
            InfoBar.success("完成", f"已移动 {n} 张照片到「待删除」", duration=3000, parent=self)
            if len(self.picker.results) > 1: self.rank_page.set_results(self.picker.results)
        else:
            InfoBar.warning("提示", "没有照片需要移动", duration=2000, parent=self)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls(): e.acceptProposedAction()

    def dropEvent(self, e):
        files = [u.toLocalFile() for u in e.mimeData().urls()
                 if u.toLocalFile().lower().endswith(
                     ('.jpg', '.jpeg', '.png', '.arw', '.cr2', '.nef', '.raf', '.dng'))]
        if files: self._process(files)


class ProcessWorker(QThread):
    progress = Signal(int, int, str); finished = Signal(list); error = Signal(str)
    def __init__(self, picker, files, cs, cancel, manual_center=None, parent=None):
        super().__init__(parent)
        self._picker = picker; self._files = files; self._cs = cs
        self._cancel = cancel; self._mc = manual_center
    def run(self):
        try:
            r = self._picker.process_files(self._files,
                progress_callback=lambda c, t, f: self.progress.emit(c, t, f),
                cancel_flag=self._cancel.is_set, crop_size=self._cs,
                manual_center=self._mc)
            if not self._cancel.is_set(): self.finished.emit(r)
        except Exception:
            import traceback; self.error.emit(traceback.format_exc())


# ═══════════════════════════════════════════════════════════════════════

def main():
    app = QApplication(sys.argv)
    app.setStyleSheet("""
        QScrollBar:vertical { width: 8px; background: transparent; margin: 0; }
        QScrollBar::handle:vertical { background: #3a3a3e; border-radius: 4px; min-height: 30px; }
        QScrollBar::handle:vertical:hover { background: #5a5a5e; }
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
        QScrollBar:horizontal { height: 8px; background: transparent; }
        QScrollBar::handle:horizontal { background: #3a3a3e; border-radius: 4px; min-width: 30px; }
        QScrollBar::handle:horizontal:hover { background: #5a5a5e; }
        QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0px; }
    """)
    icon_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icon.png")
    if os.path.exists(icon_path):
        app.setWindowIcon(QIcon(icon_path))

    setTheme(Theme.DARK); setThemeColor("#00ed64")
    app.setStyle("Fusion")
    font = QFont("Microsoft YaHei UI", 10); app.setFont(font)
    window = MainWindow()
    if os.path.exists(icon_path):
        window.setWindowIcon(QIcon(icon_path))
    window.show()
    sys.exit(app.exec())

if __name__ == "__main__":
    main()
