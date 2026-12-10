from __future__ import annotations

import os
import shutil

import numpy as np
from PIL import Image as PILImage
from PyQt5.QtCore import (
    QEvent,
    QMimeData,
    QPoint,
    Qt,
    QTimer,
    pyqtSignal,
)
from PyQt5.QtGui import QDrag, QImage, QPixmap
from PyQt5.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    BodyLabel,
    CaptionLabel,
    CardWidget,
    InfoBar,
    InfoBarPosition,
    PrimarySplitPushButton,
    PushButton,
    RoundMenu,
    ScrollArea,
    StrongBodyLabel,
    SubtitleLabel,
    TitleLabel,
    TogglePushButton,
    isDarkTheme,
)
from qfluentwidgets import FluentIcon as FI

from ..core.logging import get_logger
from ..infra.imageio import load_thumb
from ..infra.recycle import move_to_recycle_bin
from ..infra.storage import load_batch_results
from .preview_cache import _cache_evict, _full_res_stop, _start_preload_thread
from .preview_dialog import FullPreviewDialog

log = get_logger(__name__)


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
                arr = load_thumb(path, thumb_px, result)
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
        _cache_evict(path)
        # 按输出模式移动文件
        mode = RankingPage._delete_output_mode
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


