import sys, os, time, json, shutil, threading
os.environ['QWIDGETS_TIPS'] = '0'
import numpy as np
from pathlib import Path
from PIL import Image as PILImage

from PySide6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
    QStackedWidget, QFrame, QLabel, QFileDialog, QPushButton,
    QGraphicsView, QGraphicsScene, QDialog, QScrollArea, QComboBox
)
from PySide6.QtCore import (
    Qt, Signal, QThread, QTimer, QMimeData, QPoint, QSize, QRect, QEvent
)
from PySide6.QtGui import (
    QPixmap, QImage, QDrag, QColor, QFont, QIcon, QPen, QPalette
)

from qfluentwidgets import (
    PushButton, PrimaryPushButton, CardWidget, Slider, ProgressBar, ScrollArea,
    InfoBar, InfoBarPosition, setTheme, Theme, FluentIcon as FI,
    TitleLabel, BodyLabel, CaptionLabel, StrongBodyLabel, SubtitleLabel,
    SwitchButton, setThemeColor, MSFluentWindow, NavigationItemPosition,
    SettingCardGroup, SwitchSettingCard, ComboBoxSettingCard, RangeSettingCard,
    HyperlinkCard
)
from qfluentwidgets.common.config import OptionsConfigItem, RangeConfigItem, ConfigItem, OptionsValidator, RangeValidator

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
            r = subprocess.run([exif, '-json', image_path], capture_output=True, text=True, timeout=30)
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
            futs = {ex.submit(self._process_one, p, manual_center, crop_size): p for p in file_paths}
            for fut in as_completed(futs):
                if cancel_flag and cancel_flag(): ex.shutdown(wait=False, cancel_futures=True); break
                r = fut.result(); self.results.append(r); done[0] += 1
                if progress_callback: progress_callback(done[0], n, r['name'])
        self.results.sort(key=lambda x: x['sharpness'], reverse=True)
        return self.results

    def keep_sharpest_only(self):
        if not self.results: return 0
        best_path = self.results[0]['path']; best_dir = os.path.dirname(best_path)
        trash_dir = os.path.join(best_dir, "待删除"); os.makedirs(trash_dir, exist_ok=True)
        count = 0
        for result in self.results[1:]:
            src = result['path']
            if os.path.dirname(src) != best_dir:
                sub_dir = os.path.join(trash_dir, os.path.basename(os.path.dirname(src)))
                os.makedirs(sub_dir, exist_ok=True)
                shutil.move(src, os.path.join(sub_dir, result['name']))
            else: shutil.move(src, os.path.join(trash_dir, result['name']))
            count += 1
        return count


# ═══════════════════════════════════════════════════════════════════════
# 批次管理器
# ═══════════════════════════════════════════════════════════════════════

class BatchInfo:
    """单个批次的状态"""
    def __init__(self, batch_id, name, files, crop_size=400):
        self.id = batch_id
        self.name = name
        self.files = files
        self.crop_size = crop_size
        self.manual_center = None
        self.status = "pending"  # pending / processing / done / error
        self.thumbnail = None
        self.results = []
        self.picker = RawSharpnessPicker()
        self.timestamp = time.time()
        self.error_msg = ""
        self._cancel = threading.Event()
        self._worker = None

    def start(self, progress_cb, done_cb, error_cb):
        self.status = "processing"
        self._cancel.clear()
        self._worker = ProcessWorker(self.picker, self.files, self.crop_size,
                                     self._cancel, self.manual_center)
        self._worker.progress.connect(progress_cb)
        self._worker.finished.connect(lambda r: self._on_done(r, done_cb))
        self._worker.error.connect(lambda m: self._on_error(m, error_cb))
        self._worker.start()

    def _on_done(self, results, callback):
        self.results = results; self.status = "done"
        self._worker = None
        if results and results[0].get('region') is not None:
            rt = results[0]['region']
            arr = np.array(PILImage.fromarray(rt).resize((100, 100), PILImage.Resampling.NEAREST))
            h, w, c = arr.shape
            self.thumbnail = QPixmap.fromImage(
                QImage(arr.data, w, h, w * 3, QImage.Format_RGB888).copy())
        else:
            self.thumbnail = None
        callback(self.id, results)
        app = QApplication.instance()
        if app and app.property('notify_enabled') == True:
            try:
                path = app.property('notify_sound_path')
                if path and os.path.exists(path):
                    from PySide6.QtMultimedia import QSoundEffect
                    from PySide6.QtCore import QUrl
                    eff = QSoundEffect()
                    eff.setSource(QUrl.fromLocalFile(path))
                    eff.setVolume(0.5)
                    eff.play()
                else:
                    import winsound
                    winsound.PlaySound("SystemDefault", winsound.SND_ALIAS | winsound.SND_ASYNC)
            except Exception:
                QApplication.beep()

    def _on_error(self, msg, callback):
        self.error_msg = msg; self.status = "error"
        self._worker = None
        callback(self.id, msg)

    def cancel(self):
        self._cancel.set()


class BatchManager:
    def __init__(self):
        self.batches = {}  # id -> BatchInfo
        self._id_counter = 0
        self.order = []  # ordered batch ids

    def create(self, name, files, crop_size=400):
        self._id_counter += 1
        bid = f"batch_{self._id_counter}"
        info = BatchInfo(bid, name, files, crop_size)
        self.batches[bid] = info
        self.order.append(bid)
        return bid

    def get(self, batch_id):
        return self.batches.get(batch_id)

    def remove(self, batch_id):
        if batch_id in self.batches:
            self.batches[batch_id].cancel()
            del self.batches[batch_id]
            self.order.remove(batch_id)

    def all_batches(self):
        return [self.batches[bid] for bid in self.order if bid in self.batches]


# ═══════════════════════════════════════════════════════════════════════
# 全尺寸预览
# ═══════════════════════════════════════════════════════════════════════

class FullPreviewDialog(QDialog):
    def __init__(self, image_path, focus_point=(0, 0), crop_size=400, parent=None):
        super().__init__(parent)
        self._fp = focus_point; self._cs = crop_size
        self.setWindowTitle(f"预览 - {os.path.basename(image_path)}")
        self.resize(1200, 800)
        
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
            self._scene.addPixmap(self._pix); self._scene.setSceneRect(self._pix.rect())
            self._draw_crop_indicator()
        bar = QHBoxLayout(); bar.setContentsMargins(8, 4, 8, 4); bar.setSpacing(8)
        self._mode = "fit"
        bar.addStretch()
        self._btn_fit = PushButton("整图")
        self._btn_fit.clicked.connect(lambda: self._zoom("fit")); bar.addWidget(self._btn_fit)
        self._btn_crop = PushButton("裁切处")
        self._btn_crop.clicked.connect(lambda: self._zoom("crop")); bar.addWidget(self._btn_crop)
        self._update_zoom_btns()
        bar.addWidget(CaptionLabel("滚轮缩放 · 拖拽平移 · ESC 关闭"))
        bar.addStretch(); layout.addLayout(bar)
        self.setWindowState(Qt.WindowMaximized)
        self._fitted = False
        self.view.wheelEvent = self._wheel_zoom

    def _wheel_zoom(self, event):
        self.view.scale(*(1.15 if event.angleDelta().y() > 0 else 0.87 for _ in range(2)))

    def showEvent(self, event):
        super().showEvent(event)
        if not self._fitted and self._img_loaded:
            self._fitted = True
            QTimer.singleShot(50, lambda: self.view.fitInView(self._scene.sceneRect(), Qt.KeepAspectRatio))

    def _load_image(self, image_path):
        try:
            ext = Path(image_path).suffix.lower()
            if ext in ['.arw', '.raf', '.cr2', '.cr3', '.nef', '.dng'] and RAWPY_AVAILABLE:
                import rawpy
                with rawpy.imread(image_path) as raw:
                    rgb = raw.postprocess(use_camera_wb=True, half_size=False, output_bps=8)
            else: rgb = np.array(PILImage.open(image_path).convert('RGB'))
            self._img_data = rgb; h, w, c = rgb.shape
            return QImage(rgb.data, w, h, w * 3, QImage.Format_RGB888).copy()
        except Exception: return None

    def _draw_crop_indicator(self):
        fx, fy = self._fp; half = self._cs // 2
        h, w = self._pix.height(), self._pix.width()
        x1, y1 = max(0, fx - half), max(0, fy - half)
        x2, y2 = min(w, fx + half), min(h, fy + half)
        pen = QPen(QColor("#00ed64"), 2); pen.setStyle(Qt.DashLine)
        self._scene.addRect(x1, y1, x2 - x1, y2 - y1, pen)

    def _update_zoom_btns(self):
        if self._mode == "fit":
            self._btn_fit.setText("✓ 整图")
            self._btn_crop.setText("裁切处")
        else:
            self._btn_fit.setText("整图")
            self._btn_crop.setText("✓ 裁切处")

    def _zoom(self, mode):
        self._mode = mode
        if mode == "fit":
            self.view.fitInView(self._scene.sceneRect(), Qt.KeepAspectRatio)
        else:
            fx, fy = self._fp; half = max(self._cs // 2, 200)
            h, w = self._pix.height(), self._pix.width()
            rect = QRect(max(0, fx - half), max(0, fy - half),
                         min(w, fx + half) - max(0, fx - half),
                         min(h, fy + half) - max(0, fy - half))
            self.view.fitInView(rect, Qt.KeepAspectRatio)
        self._update_zoom_btns()


# ═══════════════════════════════════════════════════════════════════════
# 排名卡片
# ═══════════════════════════════════════════════════════════════════════

class RankingCard(CardWidget):
    clicked = Signal(int)
    orderChanged = Signal()

    def __init__(self, idx, result, thumb_px, results_ref, parent=None):
        super().__init__(parent)
        self.idx = idx
        self.result = result
        self.results_ref = results_ref
        self._drag_start = None

        self.setAcceptDrops(True)
        self.setFixedWidth(thumb_px + 20)

        view = QVBoxLayout(self)
        view.setContentsMargins(6, 8, 6, 10)
        view.setSpacing(4)

        colors = {0: "#00ed64", 1: "#a8b3bc", 2: "#cd7f32"}
        rank = SubtitleLabel(f"#{idx + 1}")
        rank.setStyleSheet(f"color: {colors.get(idx, '#88889a')};")
        view.addWidget(rank)

        rt = result.get('region')
        if rt is not None:
            self._arr = np.array(PILImage.fromarray(rt).resize((thumb_px, thumb_px), PILImage.Resampling.NEAREST))
        else:
            self._arr = np.zeros((thumb_px, thumb_px, 3), dtype=np.uint8)
        h, w, c = self._arr.shape
        pix = QPixmap.fromImage(QImage(self._arr.data, w, h, w * 3, QImage.Format_RGB888).copy())
        self._img_lbl = QLabel()
        self._img_lbl.setPixmap(pix)
        self._img_lbl.setFixedSize(thumb_px, thumb_px)
        self._img_lbl.setScaledContents(True)
        self._img_lbl.setStyleSheet("border-radius: 6px;")
        view.addWidget(self._img_lbl, alignment=Qt.AlignCenter)

        name = BodyLabel(result['name'])
        name.setWordWrap(True)
        name.setMaximumHeight(34)
        view.addWidget(name)

        score = StrongBodyLabel(f"清晰度 {result['sharpness']:.1f}")
        score.setStyleSheet("color: #00ed64;")
        view.addWidget(score)

        ei = result.get('exif_info', {})
        loc = ei.get('FocusLocation', '')
        fp = result['focus_point']
        if loc and isinstance(loc, str) and len(loc.strip().split()) >= 4:
            parts = loc.strip().split()
            ls = f"焦点 ({parts[2]},{parts[3]})"
        else:
            ls = f"网格 ({fp[0]},{fp[1]})"
        fl = CaptionLabel(ls)
        view.addWidget(fl)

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
                drag.exec(Qt.MoveAction)

    def dragEnterEvent(self, event):
        if event.mimeData().hasText():
            src_idx = int(event.mimeData().text())
            if src_idx != self.idx:
                event.acceptProposedAction()
                pos = event.position().x()
                self._show_indicator(on_left=(pos < self.width() / 2))
            else:
                event.ignore()

    def dragMoveEvent(self, event):
        if event.mimeData().hasText():
            src_idx = int(event.mimeData().text())
            if src_idx != self.idx:
                event.acceptProposedAction()
                pos = event.position().x()
                self._show_indicator(on_left=(pos < self.width() / 2))
            else:
                event.ignore()

    def dragLeaveEvent(self, event):
        self._hide_indicator()

    def dropEvent(self, event):
        self._hide_indicator()
        if not event.mimeData().hasText():
            return

        src_idx = int(event.mimeData().text())
        dst_idx = self.idx

        if src_idx == dst_idx:
            return

        pos = event.position().x()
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
                return
        self._drag_start = None
        super().mouseReleaseEvent(event)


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
        
        layout = QVBoxLayout(self); layout.setContentsMargins(24, 16, 24, 16); layout.setSpacing(12)
        bar = QHBoxLayout()
        self.top_lbl = TitleLabel("📸 排名"); bar.addWidget(self.top_lbl); bar.addStretch()
        self.keep_btn = PushButton("🗑️ 仅保留最清晰")
        self.keep_btn.setFixedHeight(36)  # 调高一点
        self.keep_btn.setStyleSheet("""
            PushButton {
                background-color: #e63946;

            }
            PushButton:hover {
                background-color: #c1121f;
            }
            PushButton:pressed {
                background-color: #9a1a26;
            }
        """)
        self.keep_btn.clicked.connect(self.keepRequested.emit)
        bar.addWidget(self.keep_btn); layout.addLayout(bar)
        hint = CaptionLabel("拖拽卡片排序 · 点击图片预览 · Ctrl+滚轮切列数"); layout.addWidget(hint)
        self.scroll = ScrollArea(); self.scroll.setWidgetResizable(True)
        self.scroll.setStyleSheet("QScrollArea { border: none; }")
        self.grid_widget = QWidget()
        self.grid_layout = QGridLayout(self.grid_widget); self.grid_layout.setSpacing(12)
        self.grid_layout.setContentsMargins(0, 0, 0, 0); self.grid_layout.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.scroll.setWidget(self.grid_widget); layout.addWidget(self.scroll)

    def show_processing(self):
        self.results = []
        for c in self._cards: c.setParent(None)
        self._cards.clear()
        while self.grid_layout.count():
            item = self.grid_layout.takeAt(0)
            if item.widget(): item.widget().setParent(None)
        self.top_lbl.setText("📸 排名 · 处理中...")

    def set_results(self, results):
        self.results = results; self._cols = self._auto_cols(); self._build_grid()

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
        r0 = self.results[0]; self.top_lbl.setText(f"📸 排名 · {n} 张 · 冠军: {r0['name']}")
        for idx, r in enumerate(self.results):
            card = RankingCard(idx, r, self._thumb_px, self.results)
            card.clicked.connect(self._on_preview); card.orderChanged.connect(self._build_grid)
            self._cards.append(card); self.grid_layout.addWidget(card, idx // cols, idx % cols)

    def _on_preview(self, idx):
        r = self.results[idx]; FullPreviewDialog(r['path'], r['focus_point'], r.get('crop_size', 400), self).exec()

    def wheelEvent(self, event):
        if event.modifiers() & Qt.ControlModifier:
            self._cols = max(1, min(10, self._cols + (-1 if event.angleDelta().y() > 0 else 1))); self._build_grid()
        else: super().wheelEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._rebuild_timer is not None: self.killTimer(self._rebuild_timer)
        self._rebuild_timer = self.startTimer(150)

    def timerEvent(self, event):
        if self._rebuild_timer is not None: self.killTimer(self._rebuild_timer); self._rebuild_timer = None
        self._cols = self._auto_cols(); self._build_grid()


# ═══════════════════════════════════════════════════════════════════════
# 主页（Dashboard）
# ═══════════════════════════════════════════════════════════════════════

class DashboardPage(QWidget):
    processRequested = Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._crop_size = 400; self._manual = False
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
        self.crop_slider = Slider(Qt.Horizontal); self.crop_slider.setRange(50, 2000); self.crop_slider.setValue(400)
        self.crop_slider.valueChanged.connect(lambda v: (
            setattr(self, '_crop_size', v), self.crop_lbl.setText(f"{v}×{v}")))
        cr.addWidget(self.crop_slider); self.crop_lbl = BodyLabel("400×400"); self.crop_lbl.setFixedWidth(80); cr.addWidget(self.crop_lbl)
        cl.addLayout(cr)
        mr = QHBoxLayout(); mr.setSpacing(12)
        mr.addWidget(BodyLabel("对焦点检测"))
        self.manual_switch = SwitchButton(); self.manual_switch.setOnText("手动"); self.manual_switch.setOffText("自动")
        self.manual_switch.checkedChanged.connect(lambda v: setattr(self, '_manual', v))
        mr.addWidget(self.manual_switch); mr.addStretch(); cl.addLayout(mr)

        # 按钮
        br = QHBoxLayout(); br.setAlignment(Qt.AlignCenter); br.setSpacing(16)
        self.select_btn = PrimaryPushButton("📁 选择照片文件"); self.select_btn.setMinimumWidth(240)
        self.select_btn.clicked.connect(self._select); br.addWidget(self.select_btn)
        self.cancel_btn = PushButton("✕ 取消处理"); self.cancel_btn.setVisible(False); self.cancel_btn.setMinimumWidth(140)
        br.addWidget(self.cancel_btn); cl.addLayout(br)

        # 进度
        self.progress = ProgressBar(); self.progress.setVisible(False)
        cl.addWidget(self.progress)
        self.progress_lbl = BodyLabel(""); self.progress_lbl.setVisible(False); self.progress_lbl.setAlignment(Qt.AlignCenter)
        cl.addWidget(self.progress_lbl)

        layout.addWidget(card, alignment=Qt.AlignCenter)
        layout.addSpacing(8)
        fmt = CaptionLabel("支持 JPG · PNG · ARW · CR2 · NEF · RAF · DNG 格式")
        fmt.setStyleSheet("color: rgba(136,136,154,0.4);")
        layout.addWidget(fmt, alignment=Qt.AlignCenter)
        layout.addStretch()  # 底部弹簧

    def resizeEvent(self, event):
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

    def set_processing(self, active):
        self.select_btn.setVisible(not active); self.cancel_btn.setVisible(active)
        self.progress.setVisible(active); self.progress_lbl.setVisible(active)
        if active:
            self.cancel_btn.setEnabled(True); self.cancel_btn.setText("✕ 取消处理")
        else:
            self.progress.setValue(0); self.progress_lbl.setText("")

    def set_progress(self, cur, tot, fn):
        self.progress.setValue(int(cur / tot * 100))
        self.progress_lbl.setText(f"处理中: {fn if len(fn) <= 40 else fn[:37] + '...'}")

    @property
    def crop_size(self): return self._crop_size
    @property
    def manual(self): return self._manual


# ═══════════════════════════════════════════════════════════════════════
# 全部批次页面
# ═══════════════════════════════════════════════════════════════════════

class AllBatchesPage(QWidget):
    batchSelected = Signal(str)

    def __init__(self, batch_manager, parent=None):
        super().__init__(parent)
        self._bm = batch_manager
        self._card_w = 180  # 基准卡片宽度, Ctrl+滚轮 调整
        self._rebuild_timer = None
        layout = QVBoxLayout(self); layout.setContentsMargins(24, 16, 24, 16); layout.setSpacing(12)
        layout.addWidget(TitleLabel("📂 全部历史 · Ctrl+滚轮 调整大小"))
        self.scroll = ScrollArea(); self.scroll.setWidgetResizable(True)
        self.scroll.setStyleSheet("QScrollArea { border: none; }")
        self._container = QWidget()
        self._grid = QGridLayout(self._container)
        self._grid.setSpacing(12); self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self._empty_lbl = CaptionLabel("暂无处理历史，拖入照片开始使用")
        self._empty_lbl.setAlignment(Qt.AlignCenter)
        self._grid.addWidget(self._empty_lbl, 0, 0)
        self.scroll.setWidget(self._container); layout.addWidget(self.scroll)

    def _auto_cols(self):
        w = self.scroll.viewport().width() if self.scroll.viewport() else 800
        if w < 250: return 1
        return max(1, (w + 12) // (self._card_w + 12))

    def _thumb(self, batch, size):
        thumb = QLabel(); thumb.setFixedSize(size, size); thumb.setScaledContents(True)
        thumb.setAlignment(Qt.AlignCenter)
        if batch.thumbnail is not None:
            thumb.setPixmap(batch.thumbnail)
            thumb.setStyleSheet("border-radius: 8px;")
            return thumb
        colors = {"done": "#0a2a0a", "processing": "#2a2a0a", "error": "#2a0a0a", "pending": "#1a1a1e"}
        icons = {"done": "✅", "processing": "🔄", "error": "❌", "pending": "⏳"}
        thumb.setText(icons.get(batch.status, "📷"))
        thumb.setStyleSheet(f"background: {colors.get(batch.status, '#1a1a1e')}; border-radius: 8px; font-size: 32px;")
        return thumb

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self.refresh)

    def refresh(self):
        while self._grid.count():
            item = self._grid.takeAt(0)
            w = item.widget()
            if w and w is not self._empty_lbl:
                w.setParent(None)
        batches = self._bm.all_batches()
        self._empty_lbl.setVisible(len(batches) == 0)
        if not batches:
            self._grid.addWidget(self._empty_lbl, 0, 0)
            return
        cols = self._auto_cols()
        thumb_s = max(60, self._card_w - 80)
        for i, b in enumerate(batches):
            card = CardWidget(); card.setFixedSize(self._card_w, self._card_w + 20)
            cv = QVBoxLayout(card); cv.setContentsMargins(6, 6, 6, 6); cv.setSpacing(3)
            icons = {"done": "✅", "processing": "🔄", "error": "❌", "pending": "⏳"}
            cv.addWidget(self._thumb(b, thumb_s), alignment=Qt.AlignCenter)
            cv.addWidget(StrongBodyLabel(f"{icons.get(b.status, '❓')} {b.name}"))
            cv.addWidget(CaptionLabel(f"{len(b.files)} 张 · {time.strftime('%H:%M', time.localtime(b.timestamp))}"))
            if b.status == "done" and b.results:
                cv.addWidget(CaptionLabel(f"冠军: {b.results[0]['name'][:20]} · {b.results[0]['sharpness']:.1f}"))
            elif b.status == "error":
                cv.addWidget(CaptionLabel(b.error_msg[:40]))
            card.mousePressEvent = lambda e, bid=b.id: self.batchSelected.emit(bid)
            self._grid.addWidget(card, i // cols, i % cols)

    def wheelEvent(self, event):
        if event.modifiers() & Qt.ControlModifier:
            self._card_w = max(120, min(320, self._card_w + (-10 if event.angleDelta().y() > 0 else 10)))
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

class MainWindow(MSFluentWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("SharpnessPicker")
        self.resize(1100, 760); self.setMinimumSize(700, 500)
        self.setAcceptDrops(True)
        self.is_mica_enabled = True
        self.setMicaEffectEnabled(True)
        self.setStyleSheet("background: transparent;")
        self.stackedWidget.setStyleSheet("background: transparent;")
        icon_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icon.png")
        if os.path.exists(icon_path):
            self.setWindowIcon(QIcon(icon_path))

        self._bm = BatchManager()
        self._batch_pages = {}  # batch_id -> RankingPage
        self._current_batch_id = None

        self._setup_navigation()
        self._setup_pages()

        # 从持久化设置同步到 DashboardPage
        crop_val = self._crop_card.configItem.value
        self._dash.crop_slider.setValue(crop_val)
        self._dash._crop_size = crop_val
        self._dash.crop_lbl.setText(f"{crop_val}×{crop_val}")
        manual_val = self._manual_cfg.value
        self._dash.manual_switch.setChecked(manual_val)
        self._dash._manual = manual_val

        self.navigationInterface.setCurrentItem(self.dashboard_page.objectName())

    def _setup_navigation(self):
        nav = self.navigationInterface

        # TOP: Dashboard + All Batches
        self.dashboard_page = QWidget(); self.dashboard_page.setObjectName("dashboard")
        self.addSubInterface(self.dashboard_page, FI.HOME, "快速开始", position=NavigationItemPosition.TOP)

        self.all_batches_page = AllBatchesPage(self._bm)
        self.all_batches_page.setObjectName("allBatches")
        self.addSubInterface(self.all_batches_page, FI.FOLDER, "全部历史", position=NavigationItemPosition.TOP)
        self.all_batches_page.batchSelected.connect(self._on_batch_selected)

        # BOTTOM: Settings, About, Help
        self.settings_page = QWidget(); self.settings_page.setObjectName("settings")
        self.addSubInterface(self.settings_page, FI.SETTING, "设置", position=NavigationItemPosition.BOTTOM)

        self.help_page = QWidget(); self.help_page.setObjectName("help")
        self.addSubInterface(self.help_page, FI.HELP, "帮助", position=NavigationItemPosition.BOTTOM)

        self.about_page = QWidget(); self.about_page.setObjectName("about")
        self.addSubInterface(self.about_page, FI.INFO, "关于", position=NavigationItemPosition.BOTTOM)

    def _setup_pages(self):
        # Dashboard
        dash = DashboardPage()
        dash.processRequested.connect(self._on_new_batch)
        dash.cancel_btn.clicked.connect(self._on_cancel_current)
        dash_layout = QVBoxLayout(self.dashboard_page); dash_layout.setContentsMargins(0, 0, 0, 0)
        dash_layout.addWidget(dash)
        self._dash = dash
        # All Batches page will refresh when shown
        # Settings page - 用 ScrollArea 包裹
        settings_scroll = ScrollArea()
        settings_scroll.setWidgetResizable(True)
        settings_scroll.setStyleSheet("QScrollArea { border: none; }")
        settings_inner = QWidget()
        sl = QVBoxLayout(settings_inner); sl.setContentsMargins(24, 20, 24, 20); sl.setSpacing(16)
        settings_scroll.setWidget(settings_inner)
        
        outer = QVBoxLayout(self.settings_page); outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(settings_scroll)

        sl.addWidget(TitleLabel("⚙️ 设置"))
        sl.addSpacing(4)

        import winsound

        # ── 外观 ──
        themes = ["深色", "浅色", "跟随系统"]
        appearance_group = SettingCardGroup("外观", settings_inner)
        self._theme_card = ComboBoxSettingCard(
            OptionsConfigItem("Appearance", "Theme", "跟随系统", OptionsValidator(themes)),
            FI.BRUSH, "主题模式", "选择深色、浅色或跟随系统", themes, settings_inner)
        self._theme_card.comboBox.setCurrentIndex(2)  # 默认跟随系统
        self._theme_card.comboBox.currentIndexChanged.connect(self._on_theme_changed)
        appearance_group.addSettingCard(self._theme_card)
        self._mica_card = SwitchSettingCard(
            FI.BRUSH, "云母效果", "启用 Windows 11 半透明背景材质",
            ConfigItem("Appearance", "Mica", True), settings_inner)
        self._mica_card.switchButton.setChecked(True)  # 默认开启
        self._mica_card.switchButton.checkedChanged.connect(self._on_mica_toggled)
        appearance_group.addSettingCard(self._mica_card)
        sl.addWidget(appearance_group)

        # ── 处理 ──
        processing_group = SettingCardGroup("处理", settings_inner)
        self._crop_card = RangeSettingCard(
            RangeConfigItem("Processing", "CropSize", 400, RangeValidator(50, 2000)),
            FI.ZOOM, "默认裁切尺寸", "400×400 像素", settings_inner)
        self._crop_card.slider.valueChanged.connect(
            lambda v: self._crop_card.contentLabel.setText(f"{v}×{v} 像素"))
        self._crop_card.slider.valueChanged.connect(
            lambda v: (self._dash.crop_slider.setValue(v),
                       setattr(self._dash, '_crop_size', v),
                       self._dash.crop_lbl.setText(f"{v}×{v}")))
        self._dash.crop_slider.valueChanged.connect(
            lambda v: self._crop_card.slider.setValue(v))
        self._jump_card = SwitchSettingCard(
            FI.SEND, "处理后跳转",
            "图片处理完成后自动跳转到排名界面（关闭则停留在当前页面）",
            ConfigItem("Processing", "JumpToRanking", True), settings_inner)
        processing_group.addSettingCard(self._jump_card)
        self._manual_cfg = ConfigItem("Processing", "ManualFocus", False)
        self._manual_focus_card = SwitchSettingCard(
            FI.VIEW, "手动对焦", "开启后处理前弹窗手动框选对焦区域",
            self._manual_cfg, settings_inner)
        self._manual_focus_card.switchButton.checkedChanged.connect(
            lambda v: (setattr(self._dash, '_manual', v),
                       self._dash.manual_switch.setChecked(v)))
        self._dash.manual_switch.checkedChanged.connect(
            lambda v: self._manual_focus_card.switchButton.setChecked(v))
        processing_group.addSettingCard(self._manual_focus_card)
        processing_group.addSettingCard(self._crop_card)
        workers = ["1", "2", "3", "4"]
        self._workers_card = ComboBoxSettingCard(
            OptionsConfigItem("Processing", "Workers", "4", OptionsValidator(workers)),
            FI.SPEED_HIGH, "并发任务数", "同时处理的照片数量（越高越快但占内存）",
            workers, settings_inner)
        processing_group.addSettingCard(self._workers_card)
        sl.addWidget(processing_group)

        # ── 输出 ──
        outputs = ["移到「待删除」文件夹", "移到回收站", "自定义路径..."]
        output_group = SettingCardGroup("输出", settings_inner)
        self._output_card = ComboBoxSettingCard(
            OptionsConfigItem("Output", "Mode", "移到「待删除」文件夹", OptionsValidator(outputs)),
            FI.SAVE, "「仅保留最清晰」行为", "执行时如何处理其他照片", outputs, settings_inner)
        self._output_card.comboBox.currentIndexChanged.connect(self._on_output_changed)
        output_group.addSettingCard(self._output_card)
        self._output_path_row = QHBoxLayout()
        self._output_path_lbl = BodyLabel("自定义路径")
        self._output_path_edit = QLabel("未选择")
        self._output_path_edit.setStyleSheet("background: palette(base); border-radius: 4px; padding: 4px 8px;")
        self._output_path_btn = PushButton("浏览...")
        self._output_path_btn.clicked.connect(self._on_browse_output_path)
        self._output_path_row.addWidget(self._output_path_lbl)
        self._output_path_row.addWidget(self._output_path_edit, 1)
        self._output_path_row.addWidget(self._output_path_btn)
        self._output_path_widget = QWidget()
        self._output_path_widget.setLayout(self._output_path_row)
        self._output_path_widget.setVisible(False)
        sl.addWidget(output_group)
        sl.addWidget(self._output_path_widget)

        # ── 通知 ──
        notify_group = SettingCardGroup("通知", settings_inner)
        self._notify_card = SwitchSettingCard(
            FI.MESSAGE, "任务完成通知", "后台任务处理完毕时播放音效",
            ConfigItem("Notify", "Enabled", False), settings_inner)
        self._notify_card.switchButton.checkedChanged.connect(
            lambda v: QApplication.instance().setProperty('notify_enabled', v))
        notify_group.addSettingCard(self._notify_card)

        # 扫描 audio/notification-sound 目录
        sound_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                 "audio", "notification-sound")
        sound_files = []
        if os.path.isdir(sound_dir):
            for f in sorted(os.listdir(sound_dir)):
                if f.lower().endswith(('.wav', '.mp3', '.flac', '.ogg')):
                    sound_files.append(os.path.join(sound_dir, f))
        sounds = ["系统默认"] + [os.path.splitext(os.path.basename(p))[0] for p in sound_files]
        self._sound_paths = [None] + sound_files  # None = 系统默认

        self._sound_card = ComboBoxSettingCard(
            OptionsConfigItem("Notify", "Sound", "系统默认", OptionsValidator(sounds)),
            FI.VOLUME, "通知音效",
            f"系统默认响声 + {len(sound_files)} 个自定义音效" if sound_files else "将音效文件放入 audio/notification-sound/",
            sounds, settings_inner)
        self._sound_card.comboBox.currentIndexChanged.connect(self._on_sound_changed)
        notify_group.addSettingCard(self._sound_card)
        sl.addWidget(notify_group)

        # ── 存储 ──
        cleanups = ["关闭程序即清空", "保留 24 小时", "手动清空"]
        storage_group = SettingCardGroup("存储", settings_inner)
        self._cleanup_card = ComboBoxSettingCard(
            OptionsConfigItem("Storage", "Cleanup", "关闭程序即清空", OptionsValidator(cleanups)),
            FI.DELETE, "自动清理", "暂存结果的保留策略", cleanups, settings_inner)
        storage_group.addSettingCard(self._cleanup_card)
        sl.addWidget(storage_group)
        sl.addStretch()

        # About page
        
        al = QVBoxLayout(self.about_page); al.setContentsMargins(24, 16, 24, 16); al.setSpacing(12)
        al.addWidget(TitleLabel("ℹ️ 关于 SharpnessPicker"))
        al.addWidget(BodyLabel("从多张相似照片中自动挑选最清晰的一张。"))
        al.addWidget(CaptionLabel("依赖: numpy, pillow, PySide6, qfluentwidgets" + (" + rawpy" if RAWPY_AVAILABLE else "")))
        al.addWidget(HyperlinkCard(
            "https://github.com/N0mad49/SharpnessPicker",
            "GitHub 仓库", FI.LINK, "查看源代码与更新", parent=self.about_page))
        al.addStretch()

        # Help page
        
        hl = QVBoxLayout(self.help_page); hl.setContentsMargins(24, 16, 24, 16); hl.setSpacing(12)
        hl.addWidget(TitleLabel("❓ 操作提示"))
        for t in [
            "拖拽照片到首页或点击按钮选择文件",
            "支持 JPEG / PNG / ARW / CR2 / NEF / RAF / DNG 格式",
            "对焦点：默认读取 EXIF，可开启手动框选",
            "Ctrl+滚轮 切换排名列数",
            "拖拽排名卡片调整顺序",
            "点击排名图片打开全尺寸预览",
            "仅保留最清晰：将其他照片移到「待删除」文件夹",
            "多个批次可同时处理，在左侧导航栏切换",
        ]:
            hl.addWidget(BodyLabel(f"  {t}"))
        hl.addStretch()

    def _add_batch_nav(self, batch_id, name):
        page = QWidget(); page.setObjectName(batch_id)
        ranking = RankingPage()
        ranking.keepRequested.connect(lambda: self._on_keep_batch(batch_id))
        pl = QVBoxLayout(page); pl.setContentsMargins(0, 0, 0, 0); pl.addWidget(ranking)
        self.addSubInterface(page, FI.PHOTO, name, position=NavigationItemPosition.SCROLL)
        self._batch_pages[batch_id] = (page, ranking)

    def _update_batch_nav_name(self, batch_id, name, status):
        pass  # 动态更新导航项文本在 FluentWindow 中暂无简单 API，通过重建实现
        # 状态通过 AllBatchesPage 体现

    def _on_new_batch(self, files):
        supported = [f for f in files if any(f.lower().endswith(e) for e in
            ['.jpg', '.jpeg', '.png', '.arw', '.cr2', '.nef', '.raf', '.dng'])]
        if not supported: InfoBar.error("错误", "无支持格式", duration=3000, parent=self); return
        name = f"{len(supported)} 张"
        crop = self._dash.crop_size; manual = self._dash.manual
        manual_center = None
        if manual:
            dlg = ManualSelectDialog(supported[0], all_paths=supported, parent=self)
            if dlg.exec() == QDialog.Accepted and dlg.result():
                cx, cy, side = dlg.result(); manual_center = (cx, cy)
                if side >= 20: crop = side
            else: InfoBar.info("提示", "已取消手动框选", duration=2000, parent=self); self._dash.manual_switch.setChecked(False); return

        bid = self._bm.create(name, supported, crop)
        batch = self._bm.get(bid); batch.manual_center = manual_center
        self._add_batch_nav(bid, name)
        # 排名页显示处理中
        if bid in self._batch_pages:
            _, ranking = self._batch_pages[bid]
            ranking.show_processing()
        self._current_batch_id = bid
        self._dash.set_processing(True)

        def on_progress(c, t, f): self._dash.set_progress(c, t, f)
        def on_done(bid, results):
            self._dash.set_processing(False)
            b = self._bm.get(bid); self._update_batch_nav_name(bid, b.name, "done")
            if bid in self._batch_pages:
                _, ranking = self._batch_pages[bid]; ranking.set_results(results)
            self.all_batches_page.refresh()
            if self._jump_card.switchButton.isChecked():
                self._on_batch_selected(bid)
        def on_error(bid, msg):
            self._dash.set_processing(False)
            self._update_batch_nav_name(bid, self._bm.get(bid).name, "error")
            InfoBar.error("错误", f"处理出错: {msg[:200]}", duration=5000, parent=self)
            self.all_batches_page.refresh()

        batch.start(on_progress, on_done, on_error)

    def _on_cancel_current(self):
        self._dash.set_processing(False)
        self._dash.cancel_btn.setVisible(False)
        self._dash.select_btn.setVisible(True)
        bid = self._current_batch_id
        if bid:
            b = self._bm.get(bid)
            if b:
                b._cancel.set()
                b.status = "error"
                b.error_msg = "用户取消"
            self._bm.remove(bid)
            if bid in self._batch_pages:
                page, _ = self._batch_pages.pop(bid)
                self.removeInterface(page)
            self.all_batches_page.refresh()
        self._current_batch_id = None

    def _on_theme_changed(self, idx):
        theme_map = {0: Theme.DARK, 1: Theme.LIGHT, 2: Theme.AUTO}
        setTheme(theme_map.get(idx, Theme.AUTO))

    def _on_mica_toggled(self, enabled):
        self.is_mica_enabled = enabled
        if not enabled:
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
            self.style().polish(self)
        self.setMicaEffectEnabled(enabled)

    def _on_sound_changed(self, idx):
        path = self._sound_paths[idx]
        QApplication.instance().setProperty('notify_sound_path', path)
        if path:  # 预览播放
            try:
                from PySide6.QtMultimedia import QSoundEffect
                from PySide6.QtCore import QUrl
                eff = QSoundEffect()
                eff.setSource(QUrl.fromLocalFile(path))
                eff.setVolume(0.5)
                eff.play()
            except Exception:
                import winsound
                winsound.PlaySound("SystemDefault", winsound.SND_ALIAS | winsound.SND_ASYNC)

    def _on_output_changed(self, idx):
        self._output_path_widget.setVisible(idx == 2)  # 2 = 自定义路径

    def _on_browse_output_path(self):
        path = QFileDialog.getExistingDirectory(self, "选择目标文件夹")
        if path:
            self._output_path_edit.setText(path)
            self._output_path_edit.setStyleSheet("background: palette(base); border-radius: 4px; padding: 4px 8px;")

    def _on_batch_selected(self, batch_id):
        if batch_id in self._batch_pages:
            page, ranking = self._batch_pages[batch_id]
            self.switchTo(page)

    def _on_keep_batch(self, batch_id):
        b = self._bm.get(batch_id)
        if not b: return
        n = b.picker.keep_sharpest_only()
        if n: InfoBar.success("完成", f"已移动 {n} 张到「待删除」", duration=3000, parent=self)
        else: InfoBar.warning("提示", "无照片需移动", duration=2000, parent=self)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls(): e.acceptProposedAction()

    def dropEvent(self, e):
        files = [u.toLocalFile() for u in e.mimeData().urls()
                 if u.toLocalFile().lower().endswith(('.jpg', '.jpeg', '.png', '.arw', '.cr2', '.nef', '.raf', '.dng'))]
        if files: self._on_new_batch(files)


# ═══════════════════════════════════════════════════════════════════════
# 后台线程
# ═══════════════════════════════════════════════════════════════════════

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
                cancel_flag=self._cancel.is_set, crop_size=self._cs, manual_center=self._mc)
            if not self._cancel.is_set(): self.finished.emit(r)
        except Exception:
            import traceback; self.error.emit(traceback.format_exc())


# ═══════════════════════════════════════════════════════════════════════
# 手动框选对话框
# ═══════════════════════════════════════════════════════════════════════

class ManualSelectDialog(QDialog):
    def __init__(self, image_path, all_paths=None, rgb=None, parent=None):
        super().__init__(parent)
        self._zoomed = False
        self._paths = all_paths or [image_path]
        self._path_idx = self._paths.index(image_path) if image_path in self._paths else 0
        self._cur_path = image_path
        self._result = None; self._sx = self._sy = self._ex = self._ey = -1
        self._ox = self._oy = 0; self._scale = 1.0
        rgb = self._load_img(image_path)
        self._img_data = rgb; self._h, self._w, _ = rgb.shape
        qimg = QImage(rgb.data, self._w, self._h, self._w * 3, QImage.Format_RGB888).copy()
        self._pix = QPixmap.fromImage(qimg)
        self.setWindowTitle(f"框选比对区域 - {os.path.basename(image_path)}")
        self.setWindowFlags(Qt.Window | Qt.WindowCloseButtonHint | Qt.WindowMaximizeButtonHint)
        layout = QVBoxLayout(self); layout.setContentsMargins(0, 0, 0, 0); layout.setSpacing(0)
        self.view = QGraphicsView(); self.view.setStyleSheet("border: none;")
        self.view.setDragMode(QGraphicsView.NoDrag)
        self.view.setTransformationAnchor(QGraphicsView.AnchorUnderMouse); self.view.setMouseTracking(True)
        self._scene = QGraphicsScene(self); self.view.setScene(self._scene)
        self._scene.addPixmap(self._pix); self._scene.setSceneRect(0, 0, self._w, self._h)
        layout.addWidget(self.view)
        QTimer.singleShot(0, lambda: self.view.fitInView(self._scene.sceneRect(), Qt.KeepAspectRatio))
        bar = QHBoxLayout(); bar.setContentsMargins(12, 6, 12, 6); bar.setSpacing(8)
        self._info = CaptionLabel("按住鼠标左键拖拽画出正方形框选区域")
        bar.addWidget(self._info); bar.addStretch()
        if len(self._paths) > 1:
            next_btn = PushButton("使用下一张"); next_btn.clicked.connect(self._next_image); bar.addWidget(next_btn)
        confirm = PrimaryPushButton("确认"); confirm.clicked.connect(self._on_confirm); bar.addWidget(confirm)
        cancel_btn = PushButton("取消"); cancel_btn.clicked.connect(self.reject); bar.addWidget(cancel_btn)
        layout.addLayout(bar)
        self.view.mousePressEvent = self._press
        self.view.mouseMoveEvent = self._move
        self.view.mouseReleaseEvent = self._release
        self.view.wheelEvent = self._zoom
        self.setWindowState(Qt.WindowMaximized)

    def _load_img(self, path):
        ext = Path(path).suffix.lower()
        if ext in ['.arw', '.raf', '.cr2', '.cr3', '.nef', '.dng'] and RAWPY_AVAILABLE:
            import rawpy
            with rawpy.imread(path) as raw:
                return raw.postprocess(use_camera_wb=True, half_size=False, output_bps=8)
        return np.array(PILImage.open(path).convert('RGB'))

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
            self._info.setText(f"正方形 {side}×{side} px · 滚轮缩放 · 点击确认")

    def _press(self, event):
        if event.button() == Qt.LeftButton:
            self._sx, self._sy = self._to_img(event.position().toPoint()); self._ex, self._ey = self._sx, self._sy; self._render_rect()

    def _move(self, event):
        if event.buttons() & Qt.LeftButton and self._sx >= 0:
            self._ex, self._ey = self._to_img(event.position().toPoint())
            dx, dy = self._ex - self._sx, self._ey - self._sy; side = max(abs(dx), abs(dy))
            self._ex = self._sx + (side if dx >= 0 else -side); self._ey = self._sy + (side if dy >= 0 else -side)
            self._ex = max(0, min(self._w - 1, self._ex)); self._ey = max(0, min(self._h - 1, self._ey)); self._render_rect()

    def _release(self, event): pass

    def _zoom(self, event):
        self._zoomed = True; self.view.scale(*(1.15 if event.angleDelta().y() > 0 else 0.87 for _ in range(2)))

    def _next_image(self):
        self._path_idx = (self._path_idx + 1) % len(self._paths); self._cur_path = self._paths[self._path_idx]; self._reload()

    def _reload(self):
        rgb = self._load_img(self._cur_path); self._img_data = rgb; self._h, self._w, _ = rgb.shape
        qimg = QImage(rgb.data, self._w, self._h, self._w * 3, QImage.Format_RGB888).copy()
        self._pix = QPixmap.fromImage(qimg); self._scene.clear(); self._scene.addPixmap(self._pix)
        self._scene.setSceneRect(0, 0, self._w, self._h); self._sx = self._sy = self._ex = self._ey = -1
        self._zoomed = False; self.view.fitInView(self._scene.sceneRect(), Qt.KeepAspectRatio)
        self.setWindowTitle(f"框选比对区域 - {os.path.basename(self._cur_path)}")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, '_zoomed') and not self._zoomed:
            self.view.fitInView(self._scene.sceneRect(), Qt.KeepAspectRatio)

    def _on_confirm(self):
        if self._sx >= 0 and max(abs(self._ex - self._sx), abs(self._ey - self._sy)) >= 10:
            cx = (self._sx + self._ex) // 2; cy = (self._sy + self._ey) // 2
            side = max(abs(self._ex - self._sx), abs(self._ey - self._sy)); self._result = (cx, cy, side)
        self.accept()

    def result(self): return self._result


# ═══════════════════════════════════════════════════════════════════════

SETTINGS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "settings.json")

def load_settings():
    try:
        if os.path.exists(SETTINGS_FILE):
            with open(SETTINGS_FILE, 'r', encoding='utf-8') as f:
                return json.load(f)
    except Exception:
        pass
    return {}

def save_settings(data):
    try:
        with open(SETTINGS_FILE, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def main():
    settings = load_settings()
    theme_str = settings.get('theme', 'auto')
    theme_map = {'dark': Theme.DARK, 'light': Theme.LIGHT, 'auto': Theme.AUTO}
    start_theme = theme_map.get(theme_str, Theme.AUTO)

    app = QApplication(sys.argv)
    app.setStyleSheet("""
        QComboBox QAbstractItemView { background: palette(base); border: none; }
        QScrollBar:vertical { width: 8px; background: transparent; border: none; margin: 0; }
        QScrollBar::handle:vertical { background: #3a3a3e; border-radius: 4px; min-height: 30px; }
        QScrollBar::handle:vertical:hover { background: #5a5a5e; }
        QScrollBar::sub-line:vertical, QScrollBar::add-line:vertical { height: 0px; border: none; }
        QScrollBar::sub-page:vertical, QScrollBar::add-page:vertical { background: transparent; }
        QScrollBar:horizontal { height: 8px; background: transparent; border: none; }
        QScrollBar::handle:horizontal { background: #3a3a3e; border-radius: 4px; min-width: 30px; }
        QScrollBar::handle:horizontal:hover { background: #5a5a5e; }
        QScrollBar::sub-line:horizontal, QScrollBar::add-line:horizontal { width: 0px; border: none; }
        QScrollBar::sub-page:horizontal, QScrollBar::add-page:horizontal { background: transparent; }
    """)
    icon_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icon.png")
    if os.path.exists(icon_path): app.setWindowIcon(QIcon(icon_path))
    setTheme(start_theme); setThemeColor("#00ed64")

    # 开发者工具：Ctrl+Shift+D 切换组件名显示
    from PySide6.QtCore import QObject as QObj
    _tip = QLabel()
    _tip.setWindowFlags(Qt.ToolTip | Qt.FramelessWindowHint)
    _tip.setStyleSheet("background: #00ed64; color: #000; font-size: 11px; padding: 2px 8px; border-radius: 4px;")
    _tip.setVisible(False)
    _on = [False]

    class _DevFilter(QObj):
        def eventFilter(self, obj, event):
            if not _on[0]:
                return False
            if event.type() == QEvent.Type.Enter:
                name = f"{type(obj).__name__}"
                n = obj.objectName()
                if n: name += f"#{n}"
                _tip.setText(name); _tip.adjustSize()
                g = obj.window().geometry() if obj.window() else QRect(0, 0, 0, 0)
                _tip.move(g.right() - _tip.width() - 8, g.top() + 8)
                _tip.setVisible(True)
            elif event.type() == QEvent.Type.Leave:
                _tip.setVisible(False)
            return False

    _df = _DevFilter()
    app.installEventFilter(_df)

    def _toggle():
        _on[0] = not _on[0]
        if not _on[0]: _tip.setVisible(False)

    from PySide6.QtGui import QShortcut, QKeySequence
    window = MainWindow()
    window._settings = settings  # 传递设置给窗口
    window.show()
    QShortcut(QKeySequence("Ctrl+Shift+D"), window).activated.connect(_toggle)

    # 应用保存的主题
    theme_idx = {'dark': 0, 'light': 1, 'auto': 2}.get(theme_str, 2)
    window._theme_card.comboBox.setCurrentIndex(theme_idx)
    # 应用 Mica 设置
    mica = settings.get('mica', True)
    window._mica_card.switchButton.setChecked(mica)

    # 退出时保存
    def on_quit():
        s = {
            'theme': {0: 'dark', 1: 'light', 2: 'auto'}.get(
                window._theme_card.comboBox.currentIndex(), 'auto'),
            'mica': window._mica_card.switchButton.isChecked(),
        }
        save_settings(s)
    app.aboutToQuit.connect(on_quit)

    sys.exit(app.exec())

if __name__ == "__main__":
    main()
