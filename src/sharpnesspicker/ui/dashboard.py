from __future__ import annotations

from PyQt5.QtCore import (
    Qt,
    QTimer,
    pyqtSignal,
)
from PyQt5.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QVBoxLayout,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    ComboBox,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    Slider,
    TitleLabel,
)
from qfluentwidgets import (
    FluentIcon as FI,
)

from ..core.logging import get_logger

log = get_logger(__name__)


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


