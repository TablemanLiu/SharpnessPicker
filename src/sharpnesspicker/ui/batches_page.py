from __future__ import annotations

import os
import time

from PyQt5.QtCore import (
    QEvent,
    Qt,
    QTimer,
    pyqtSignal,
)
from PyQt5.QtGui import QIcon, QImage, QPixmap
from PyQt5.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    CardWidget,
    InfoBar,
    InfoBarPosition,
    PrimaryPushButton,
    PushButton,
    ScrollArea,
    StrongBodyLabel,
    TitleLabel,
    TogglePushButton,
)
from qfluentwidgets import (
    FluentIcon as FI,
)

from ..core.logging import get_logger
from ..infra.imageio import has_thumb, load_thumb
from .ranking import RankingPage

log = get_logger(__name__)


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
            if path and os.path.exists(path) and has_thumb(path, size):
                arr = load_thumb(path, size, batch.results[0] if batch.results else None)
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


