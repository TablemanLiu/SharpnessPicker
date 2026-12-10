from __future__ import annotations

import os
import shutil
import threading
import time

from PyQt5.QtCore import (
    QEvent, Qt, QTimer, pyqtSignal,
)
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import (
    QApplication, QDialog, QFileDialog, QFrame, QHBoxLayout, QVBoxLayout, QWidget,
)
from qfluentwidgets import (
    BodyLabel, ComboBoxSettingCard, FluentIcon as FI,
    HyperlinkCard, LineEdit, MSFluentTitleBar, NavigationInterface,
    NavigationItemPosition, PushButton, RangeSettingCard, ScrollArea,
    SettingCardGroup, SubtitleLabel, SwitchSettingCard, Theme, TitleLabel, setTheme,
)
from qfluentwidgets.common.config import (
    ConfigItem, OptionsConfigItem, OptionsValidator, RangeConfigItem, RangeValidator,
)
from qfluentwidgets.window.fluent_window import FluentWindowBase

from ..app.batching import BatchManager
from ..app.pipeline import RawSharpnessPicker
from ..app.service import CancellationToken, ProcessingService, build_align_primer
from ..app.workers import PhashWorker
from ..core.logging import get_logger
from ..infra.qt_image import region_to_pixmap
from ..infra.recycle import restore_from_recycle_bin
from ..infra.storage import load_batch_results
from .batches_page import AllBatchesPage
from .dashboard import DashboardPage
from .manual_dialog import ManualSelectDialog
from .notify import _close_warning, _notify
from .preview_dialog import FullPreviewDialog
from .ranking import RankingPage

log = get_logger(__name__)


class MainWindow(FluentWindowBase):
    _scan_group_done = pyqtSignal(int, int)  # done, total, 线程安全地更新 UI
    _warm_tick = pyqtSignal()  # 缩略图后台预热进度，驱动历史页增量刷新

    def __init__(self):
        super().__init__()
        self.setTitleBar(MSFluentTitleBar(self))
        self.navigationInterface = NavigationInterface(self, collapsible=True, showReturnButton=True)
        # NavigationInterface 默认带 WA_TranslucentBackground，全屏切换时 Mica 缓存残留导致两层渲染
        self.navigationInterface.setAttribute(Qt.WA_TranslucentBackground, False)

        # Layout: navigation (y=0) | content (y=48, below title bar)
        self.widgetLayout = QHBoxLayout()
        self.hBoxLayout.addWidget(self.navigationInterface)
        self.hBoxLayout.addLayout(self.widgetLayout, 1)
        self.widgetLayout.addWidget(self.stackedWidget)
        self.widgetLayout.setContentsMargins(0, 48, 0, 0)

        self.navigationInterface.displayModeChanged.connect(self.titleBar.raise_)
        self.titleBar.raise_()

        self.setWindowTitle("SharpnessPicker")
        self.resize(1100, 760); self.setMinimumSize(700, 500)
        self.setAcceptDrops(True)
        self.stackedWidget.setStyleSheet("background: transparent;")

        # Enable collapse/expand (starts collapsed by default)
        self.navigationInterface.setCollapsible(True)
        self.navigationInterface.setExpandWidth(200)
        self.navigationInterface.setMinimumExpandWidth(0)
        icon_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icon", "SharpnessPicker.ico")
        if os.path.exists(icon_path):
            self.setWindowIcon(QIcon(icon_path))

        self._bm = BatchManager()
        self._batch_pages = {}
        self._current_batch_id = None
        self._last_undo = None
        self._scan_tick_lock = threading.Lock()

        self._setup_navigation()
        self._setup_pages()
        self.navigationInterface.setCurrentItem(self.dashboard_page.objectName())
        self._scan_group_done.connect(self._on_scan_group_done)
        self._warm_tick.connect(self.all_batches_page.refresh)

    def _on_scan_file_tick(self):
        """工作线程回调：文件完成计数（线程安全），发信号到 GUI 线程"""
        with self._scan_tick_lock:
            self._scan_files_done += 1
            done = self._scan_files_done
        self._scan_group_done.emit(done, self._scan_files_total)

    def _on_scan_group_done(self, done, total):
        """主线程安全地更新扫描进度（按文件计数）"""
        if total <= 0:
            return
        self._dash.scanning_lbl.setText(f"处理进度: {done}/{total}")
        self._dash.set_progress(done, total, '')
        if done >= total:
            self._finish_scan_processing()

    def _finish_scan_processing(self):
        self._scan_active = False
        cancelled = bool(getattr(self, '_scan_token', None) and self._scan_token.cancelled())
        self._dash.set_processing(False)
        log.debug("[计时] 文件夹扫描处理完成: %.2f 秒", time.time() - self._folder_start_t)
        self._dash.folder_btn.setEnabled(True)
        _close_warning(self)
        if cancelled or not getattr(self, '_valid_groups', None):
            return
        self._batch_queue = list(enumerate(self._valid_groups))
        self._start_create_batches(len(self._valid_groups))

    def resizeEvent(self, e):
        self.titleBar.move(48, 0)
        self.titleBar.resize(self.width() - 48, self.titleBar.height())

    def addSubInterface(self, interface, icon, text, position=NavigationItemPosition.TOP,
                        selectedIcon=None, isTransparent=False):
        """添加子页面到导航"""
        if not interface.objectName():
            raise ValueError("The object name of `interface` can't be empty string.")
        interface.setProperty("isStackedTransparent", isTransparent)
        self.stackedWidget.addWidget(interface)
        routeKey = interface.objectName()
        item = self.navigationInterface.addItem(
            routeKey=routeKey, icon=icon, text=text,
            onClick=lambda: self.switchTo(interface),
            position=position, tooltip=text,
        )
        if self.stackedWidget.count() == 1:
            self.stackedWidget.currentChanged.connect(self._onCurrentInterfaceChanged)
            self.navigationInterface.setCurrentItem(routeKey)
            from qfluentwidgets.common.router import qrouter
            qrouter.setDefaultRouteKey(self.stackedWidget, routeKey)
        self._updateStackedBackground()
        return item

    def removeInterface(self, interface, isDelete=False):
        self.navigationInterface.removeWidget(interface.objectName())
        self.stackedWidget.removeWidget(interface)
        interface.hide()
        if isDelete:
            interface.deleteLater()

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == QEvent.WindowStateChange:
            old = e.oldState()
            new = self.windowState()
            # 全屏和最大化都会触发 eventFilter 锁死导航宽度，切换后必须修正
            fs = bool(old & Qt.WindowFullScreen) != bool(new & Qt.WindowFullScreen)
            mx = bool(old & Qt.WindowMaximized) != bool(new & Qt.WindowMaximized)
            if fs or mx:
                QTimer.singleShot(0, self._release_nav_width)

    def _release_nav_width(self):
        """全屏/最大化切换后修正导航宽度，消除 eventFilter 锁死的中间态约束"""
        ni = self.navigationInterface
        correct = ni.panel.width()
        if ni.width() != correct:
            ni.setFixedWidth(correct)
            self.hBoxLayout.activate()

    def _update_batch_nav_arrows(self):
        show = len(self._bm.order) > 3
        if hasattr(self, '_nav_prev') and self._nav_prev:
            self._nav_prev.setVisible(show)
            self._nav_prev.setEnabled(show)
        if hasattr(self, '_nav_next') and self._nav_next:
            self._nav_next.setVisible(show)
            self._nav_next.setEnabled(show)

    def _setup_navigation(self):
        nav = self.navigationInterface

        # TOP: Dashboard + All Batches
        self.dashboard_page = QFrame(); self.dashboard_page.setObjectName("dashboard")
        self.addSubInterface(self.dashboard_page, FI.HOME, "快速开始", position=NavigationItemPosition.TOP)

        self.all_batches_page = AllBatchesPage(self._bm)
        self.all_batches_page.setObjectName("allBatches")
        self.addSubInterface(self.all_batches_page, FI.FOLDER, "全部历史", position=NavigationItemPosition.TOP)
        self.all_batches_page.batchSelected.connect(self._on_batch_selected)
        self.all_batches_page.keepAllRequested.connect(self._on_keep_all_batches)
        self.all_batches_page.clearAllRequested.connect(self._on_clear_all_batches)
        self.all_batches_page.mergeRequested.connect(self._on_merge_batches)

        # 侧边栏上下箭头
        self._nav_prev = nav.addItem("_prev_batch", FI.UP,"上一组", lambda: self._on_nav_batch(-1),
                                     NavigationItemPosition.TOP)
        self._nav_next = nav.addItem("_next_batch", FI.DOWN, "下一组", lambda: self._on_nav_batch(1),
                                     NavigationItemPosition.BOTTOM)
        self._nav_prev.setVisible(False)
        self._nav_next.setVisible(False)

        # BOTTOM: Settings, About, Help
        self.settings_page = QFrame(); self.settings_page.setObjectName("settings")
        self.addSubInterface(self.settings_page, FI.SETTING, "设置", position=NavigationItemPosition.BOTTOM)

        self.help_page = QFrame(); self.help_page.setObjectName("help")
        self.addSubInterface(self.help_page, FI.HELP, "帮助", position=NavigationItemPosition.BOTTOM)

        self.about_page = QFrame(); self.about_page.setObjectName("about")
        self.addSubInterface(self.about_page, FI.INFO, "关于", position=NavigationItemPosition.BOTTOM)

    def _setup_pages(self):
        # Dashboard
        dash = DashboardPage()
        dash.processRequested.connect(self._on_new_batch)
        dash.folderSelected.connect(self._on_folder_selected)
        dash.cancel_btn.clicked.connect(self._on_cancel_current)
        dash_layout = QVBoxLayout(self.dashboard_page); dash_layout.setContentsMargins(0, 0, 0, 0)
        dash_layout.addWidget(dash)
        self._dash = dash
        # All Batches page will refresh when shown
        # Settings page - 用 ScrollArea 包裹
        settings_scroll = ScrollArea()
        settings_scroll.setWidgetResizable(True)
        settings_scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")
        settings_inner = QWidget()
        settings_inner.setStyleSheet("background: transparent;")
        sl = QVBoxLayout(settings_inner); sl.setContentsMargins(24, 20, 24, 20); sl.setSpacing(16)
        settings_scroll.setWidget(settings_inner)
        
        outer = QVBoxLayout(self.settings_page); outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(settings_scroll)

        _tl = TitleLabel("设置")
        sl.addWidget(_tl)
        sl.addSpacing(4)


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
            RangeConfigItem("Processing", "CropSize", 800, RangeValidator(50, 2000)),
            FI.ZOOM, "默认裁切尺寸", "800×800 像素", settings_inner)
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
            ConfigItem("Processing", "JumpToRanking", False), settings_inner)
        processing_group.addSettingCard(self._jump_card)
        # _focus_card 已移除（功能由 _detect_card 替代）
        processing_group.addSettingCard(self._crop_card)
        cpu_max = max(16, os.cpu_count() or 4)
        workers = [str(i) for i in range(1, cpu_max + 1)]
        self._workers_card = ComboBoxSettingCard(
            OptionsConfigItem("Processing", "Workers", "8", OptionsValidator(workers)),
            FI.SPEED_HIGH, "并发任务数", "同时处理的照片数量（越高越快但占内存）——大胆点，直接拉满",
            workers, settings_inner)
        processing_group.addSettingCard(self._workers_card)
        self._dynamic_thread_card = SwitchSettingCard(
            FI.SPEED_HIGH, "内存自适应 · 当前: 8 线程",
            "关闭后按设定的并发数运行，不因内存不足自动减线",
            ConfigItem("Processing", "DynamicThreads", True), settings_inner)
        self._dynamic_thread_card.switchButton.checkedChanged.connect(
            lambda v: ProcessingService.instance().configure(dynamic=v))
        processing_group.addSettingCard(self._dynamic_thread_card)
        detect_opts = ["整图清晰度", "手动框选"]
        self._detect_card = ComboBoxSettingCard(
            OptionsConfigItem("Processing", "DetectMode", "整图清晰度", OptionsValidator(detect_opts)),
            FI.SEARCH, "备选检测模式", "整图清晰度：对全图整体清晰度评分；手动框选：弹窗手动选焦点",
            detect_opts, settings_inner)
        processing_group.addSettingCard(self._detect_card)
        self._no_exif_card = SwitchSettingCard(
            FI.ZOOM, "强制不使用EXIF焦点",
            "开启后完全忽略EXIF对焦点，仅用备选检测模式检测",
            ConfigItem("Processing", "ForceNoExif", False), settings_inner)
        processing_group.addSettingCard(self._no_exif_card)
        self._align_card = SwitchSettingCard(
            FI.SYNC, "手动框选模式校正偏移",
            "对手动框选的区域进行模式匹配，去除晃动带来的偏差，保证内容一致；关闭后不对手动框选进行偏移校正，适合三脚架固定拍摄",
            ConfigItem("Processing", "AutoAlign", True), settings_inner)
        processing_group.addSettingCard(self._align_card)
        self._align_auto_card = SwitchSettingCard(
            FI.SYNC, "在对焦点采样模式校正偏移",
            "对EXIF对焦点采样的区域进行模式匹配，去除晃动带来的偏差；关闭后不进行偏移校正",
            ConfigItem("Processing", "AutoAlignAuto", True), settings_inner)
        processing_group.addSettingCard(self._align_auto_card)
        sl.addWidget(processing_group)
        # 仪表盘检测模式与设置页同步
        self._dash._detect_combo.currentIndexChanged.connect(
            lambda i: self._detect_card.comboBox.setCurrentIndex(i))
        self._detect_card.comboBox.currentIndexChanged.connect(
            lambda i: self._dash._detect_combo.setCurrentIndex(i))

        # ── 降噪 ──
        denoise_group = SettingCardGroup("降噪", settings_inner)
        self._iso_denoise_card = SwitchSettingCard(
            FI.SETTING, "ISO自动降噪（总开关）",
            "关闭时所有降噪关闭；开启后仅 ISO 超过阈值时降噪。注：具体数值十分影响清晰度判定，无脑的话推荐不开启！",
            ConfigItem("Denoise", "ISOAuto", False), settings_inner)
        denoise_group.addSettingCard(self._iso_denoise_card)
        self._denoise_card = ComboBoxSettingCard(
            OptionsConfigItem("Denoise", "Mode", "双边滤波", OptionsValidator(["无", "双边滤波", "导向滤波", "小波+导向", "NLM"])),
            FI.EDIT, "降噪滤波", "选择降噪算法类型（仅 ISO 自动降噪开启且超过阈值时生效）",
            ["无", "双边滤波", "导向滤波", "小波+导向", "NLM"], settings_inner)
        denoise_group.addSettingCard(self._denoise_card)
        self._denoise_strength_card = RangeSettingCard(
            RangeConfigItem("Denoise", "Strength", 30, RangeValidator(0, 100)),
            FI.ZOOM, "降噪程度", "ISO 超过阈值时使用的降噪强度", settings_inner)
        self._denoise_strength_card.slider.valueChanged.connect(
            lambda v: self._denoise_strength_card.contentLabel.setText(f"{v}"))
        denoise_group.addSettingCard(self._denoise_strength_card)
        self._iso_threshold_card = RangeSettingCard(
            RangeConfigItem("Denoise", "ISOThreshold", 2000, RangeValidator(100, 8000)),
            FI.SEARCH, "ISO阈值", "ISO 超过此值时触发降噪，低于此值不降噪", settings_inner)
        denoise_group.addSettingCard(self._iso_threshold_card)
        sl.addWidget(denoise_group)

        # ── 分组 ──
        grouping_group = SettingCardGroup("分组", settings_inner)
        self._phash_threshold_card = RangeSettingCard(
            RangeConfigItem("Grouping", "PhashThreshold", 20, RangeValidator(1, 30)),
            FI.SEARCH, "pHash 相似度阈值",
            "自动扫描相似照片时的依据，值越小越严格（1=近乎相同, 30=很宽松）",
            settings_inner)
        grouping_group.addSettingCard(self._phash_threshold_card)
        thumb_opts = ["裁切区域", "完整原图", "原图+裁切（默认）"]
        self._thumb_full_card = ComboBoxSettingCard(
            OptionsConfigItem("Display", "ThumbMode", "原图+裁切（默认）", OptionsValidator(thumb_opts)),
            FI.PHOTO, "缩略图模式",
            "裁切区域 - 对焦裁切区域；完整原图 - 原图（裁切成正方形显示）；原图+裁切 - 全部历史界面为原图，排名界面为裁切",
            thumb_opts, settings_inner)
        grouping_group.addSettingCard(self._thumb_full_card)
        self._recursive_card = SwitchSettingCard(
            FI.FOLDER, "扫描子文件夹",
            "开启后自动扫描相似照片时遍历子文件夹，关闭则仅扫描顶层",
            ConfigItem("Scanning", "Recursive", True), settings_inner)
        grouping_group.addSettingCard(self._recursive_card)
        sl.addWidget(grouping_group)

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
        self._output_path_edit = LineEdit(self)
        self._output_path_edit.setText("未选择")
        self._output_path_edit.setReadOnly(True)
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
            OptionsConfigItem("Storage", "Cleanup", "手动清空", OptionsValidator(cleanups)),
            FI.DELETE, "自动清理", "暂存结果的保留策略", cleanups, settings_inner)
        storage_group.addSettingCard(self._cleanup_card)
        sl.addWidget(storage_group)
        sl.addStretch()

        # About page
        
        al = QVBoxLayout(self.about_page); al.setContentsMargins(24, 16, 24, 16); al.setSpacing(12)
        _tl = TitleLabel("关于 SharpnessPicker")
        al.addWidget(_tl)
        al.addWidget(BodyLabel("从多张相似照片中自动挑选最清晰的一张。"))
        al.addWidget(HyperlinkCard(
            "https://github.com/TablemanLiu/SharpnessPicker",
            "GitHub 仓库", FI.LINK, "查看源代码与更新", parent=self.about_page))
        al.addStretch()

        # Help page — 用 ScrollArea 包裹，小窗口时不裁剪
        help_scroll = ScrollArea()
        help_scroll.setWidgetResizable(True)
        help_scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")
        help_inner = QWidget()
        help_inner.setStyleSheet("background: transparent;")
        hl = QVBoxLayout(help_inner); hl.setContentsMargins(32, 20, 32, 20); hl.setSpacing(12)
        help_scroll.setWidget(help_inner)

        outer_hl = QVBoxLayout(self.help_page); outer_hl.setContentsMargins(0, 0, 0, 0)
        outer_hl.addWidget(help_scroll)

        hl.addWidget(TitleLabel("操作指南"))
        hl.addSpacing(8)

        sections = [
            ("快速上手", [
                "将照片拖入窗口任意界面即可开始处理，无需跳转到特定页面。",
                "支持 JPG · PNG · ARW · CR2 · NEF · RAF · DNG 格式。",
                "点击「自动扫描相似照片」选择文件夹，程序自动按时间和相似度分组，批量处理。",
                "快捷键 Ctrl+Shift+F 选择照片文件，Ctrl+F 打开文件夹扫描。",
                "拖入照片到排名页时，可选「新建照片组」或「增加到此组」。",
            ]),
            ("排名界面", [
                "结果按清晰度从高到低排列，最清晰的为冠军。",
                "Ctrl+滚轮 —— 调整每行卡片列数。",
                "拖拽卡片 —— 手动调整排序，Ctrl+Z 可撤销删除操作。",
                "点击裁切区域图片 —— 打开全尺寸预览（滚轮缩放，拖拽平移，整图/裁切切换）。",
                "预览界面支持「对比」模式，左右并排显示两张图片，缩放平移同步。",
                "右键卡片 —— 在资源管理器中定位 / 移出此组 / 删除此照片 / 重新框选。",
                "Delete 键 —— 删除最后点击预览的照片。",
                "EXIF 按钮 —— 切换显示光圈、快门、ISO 等拍摄参数。",
                "「仅保留最清晰」支持选择保留前 1~5 张，执行后按钮变为「撤销删除」。",
                "追加照片 —— 向当前批次添加新照片（自动去重，只处理新增的）。",
            ]),
            ("检测模式", [
                "在对焦点采样 —— 读取 EXIF 对焦点坐标，裁切该区域评分；EXIF 失败时自动切换备选模式。",
                "备选检测模式 —— 可设为整图清晰度（全图网格采样评分）或手动框选（弹窗选焦点）。",
                "偏移校正 —— 对连拍序列启用模板匹配对齐，去除机震偏移；自动对焦和手动框选有独立开关。",
                "强制不使用EXIF焦点 —— 完全跳过 ExifTool，仅用备选检测模式。",
            ]),
            ("降噪与评分", [
                "降噪滤波 —— 在清晰度计算前对裁切区域降噪，可选双边/导向/小波+导向/NLM。",
                "ISO 自动降噪（默认关闭）—— 开启后仅当照片 ISO 超过阈值时自动应用降噪。",
                "评分算法 —— Tenengrad（Sobel 梯度能量），对焦越准确评分越高。",
            ]),
            ("批量管理", [
                "全部历史 —— 浏览所有已处理的批次，Ctrl+滚轮切换列数。",
                "侧边栏「上一组/下一组」—— 批次超过 3 组时自动显示，循环切换。",
                "合并组 —— 选中多个批次合并为一个，文件去重、结果合并重排。",
                "仅保留最清晰 —— 可设置保留前 1~5 张，其余移至回收站/待删除文件夹。",
                "清除所有历史 —— 将所有批次信息清空（不影响原始文件）。",
            ]),
            ("自动扫描", [
                "选择文件夹后，程序先按拍摄时间排序，再按 pHash 感知哈希滑动窗口式分组。",
                "滑动窗口机制 —— 每张照片与前 N 张比较，只要与窗口内任意一张相似即归组，避免失焦帧打断连拍分组。",
                "pHash 相似度阈值可在设置中调整（默认 20，越小越严格）。",
                "扫描子文件夹 —— 设置中可开启/关闭递归遍历。",
            ]),
            ("快捷键", [
                "Ctrl+F —— 预览当前批次的冠军照片。",
                "Ctrl+Shift+F —— 选择照片文件创建新批次。",
                "Delete —— 删除最后点击预览的照片。",
                "Ctrl+Z —— 撤销删除照片或「仅保留最清晰」操作。",
                "Ctrl+S —— 立即保存所有设置。",
                "F5 —— 刷新全部历史页面。",
                "Ctrl+↑/↓ —— 切换到上一组/下一组批次（含循环）。",
                "ESC —— 关闭预览对话框/取消当前操作。",
            ]),
            ("设置说明", [
                "裁切尺寸 —— 裁切评分的正方形区域大小。",
                "检测模式 —— 在对焦点采样（EXIF）或手动框选（手动选焦点）。",
                "备选检测模式 —— EXIF 失败时使用整图清晰度或手动框选兜底。",
                "偏移校正 —— 自动对焦和手动框选各有独立开关，开启后对连拍序列做模板匹配对齐。",
                "并发任务数 —— 同时处理的照片数，结合内存自适应调控。",
                "内存自适应 —— 根据可用物理内存自动限制 RAW 解码并发数。",
                "降噪滤波 —— 选择降噪算法类型及强度。",
                "ISO 自动降噪（默认关闭）—— 设定 ISO 阈值，超过时自动启用降噪。",
                "主题模式 —— 深色 / 浅色 / 跟随系统。",
                "侧边栏折叠 —— 点击底部汉堡按钮折叠/展开导航。",
            ]),
        ]
        for title, items in sections:
            hl.addWidget(SubtitleLabel(title))
            hl.addSpacing(2)
            for t in items:
                lbl = BodyLabel(t)
                lbl.setWordWrap(True)
                hl.addWidget(lbl)
            hl.addSpacing(10)

        hl.addStretch()

    def _add_batch_nav(self, batch_id, name, defer_add=False):
        page = QWidget(); page.setObjectName(batch_id)
        ranking = RankingPage()
        ranking.keepRequested.connect(lambda n: self._on_keep_batch(batch_id, keep_n=n))
        ranking.reprocessRequested.connect(lambda: self._on_reprocess_batch(batch_id))
        ranking.clearRequested.connect(lambda: self._on_clear_batch(batch_id))
        ranking.addPhotosRequested.connect(lambda: self._on_add_photos(batch_id))
        ranking.filesDropped.connect(lambda files: self._on_add_photos_files(batch_id, files))
        ranking.newBatchFromDrop.connect(self._on_new_batch)
        ranking.fileRemoved.connect(lambda path: self._on_remove_batch_file(batch_id, path))
        ranking.refocusRequested.connect(lambda path: self._on_refocus_single(batch_id, path))
        ranking.batch = self._bm.get(batch_id)
        pl = QVBoxLayout(page); pl.setContentsMargins(0, 0, 0, 0); pl.addWidget(ranking)
        self._batch_pages[batch_id] = (page, ranking)
        if defer_add:
            return
        b = self._bm.get(batch_id)
        nav_name = f"{len(b.files)} 张" if b else name
        self.addSubInterface(page, FI.PHOTO, nav_name, position=NavigationItemPosition.SCROLL)
        self._update_batch_nav_arrows()

    def _flush_deferred_navs(self):
        """批量添加延迟的导航项（启动时用，减少布局重算次数）"""
        nav_panel = self.navigationInterface
        nav_panel.setUpdatesEnabled(False)
        for bid, (page, ranking) in list(self._batch_pages.items()):
            if getattr(page, '_nav_added', False):
                continue
            b = self._bm.get(bid)
            nav_name = f"{len(b.files)} 张" if b else "批次"
            self.addSubInterface(page, FI.PHOTO, nav_name, position=NavigationItemPosition.SCROLL)
            page._nav_added = True
        nav_panel.setUpdatesEnabled(True)
        nav_panel.update()
        self._update_batch_nav_arrows()

    def _on_new_batch(self, files):
        supported = [f for f in files if any(f.lower().endswith(e) for e in
            ['.jpg', '.jpeg', '.png', '.arw', '.cr2', '.nef', '.raf', '.dng'])]
        if not supported: _notify('error', "错误","无支持格式", duration=3000, parent=self); return
        name = f"{len(supported)} 张"
        crop = self._dash.crop_size
        manual_center = None

        # 手动框选模式：先弹窗指定焦点，再运算
        if self._detect_card.comboBox.currentIndex() == 1:
            dlg = ManualSelectDialog(supported[0], all_paths=supported, parent=self)
            if dlg.exec_() == QDialog.Accepted and dlg.result():
                cx, cy, side = dlg.result(); manual_center = (cx, cy)
                if side >= 20: crop = side
            else:
                _notify('info', "提示","已取消", duration=2000, parent=self)
                return

        bid = self._bm.create(name, supported, crop)
        batch = self._bm.get(bid); batch.manual_center = manual_center
        self._add_batch_nav(bid, name)
        # 排名页显示处理中（手动框选模式卡片上标注来源）
        if bid in self._batch_pages:
            _, ranking = self._batch_pages[bid]
            ranking.show_processing(batch_label="手动框选" if manual_center else None)
        self._current_batch_id = bid
        self._dash.set_processing(True)
        _batch_start_t = time.time()

        def on_progress(c, t, f):
            self._dash.set_progress(c, t, f)
            if bid in self._batch_pages:
                self._batch_pages[bid][1]._expect_total = t

        def on_file(res):
            # 增量上屏：每完成一张立即插卡
            if res is not None and bid in self._batch_pages:
                _, ranking = self._batch_pages[bid]
                ranking.add_result_card(res)
        def on_done(bid, results):
            self._dash.set_processing(False)
            log.debug("[计时] 批次 %s 处理完成: %.2f 秒", name, time.time() - _batch_start_t)
            b = self._bm.get(bid)
            if bid in self._batch_pages:
                _, ranking = self._batch_pages[bid]; ranking.set_results(results)
            self.all_batches_page.refresh()
            # EXIF 失败提示
            failed = [r for r in results if not r.get('exif_success', True) and not r.get('error')]
            if failed and self._detect_card.comboBox.currentIndex() == 0:
                _notify('warning', "EXIF", f"{len(failed)} 张照片未提取到 EXIF 对焦点，已使用备选方案（见设置）替代",
                               duration=4000, parent=self)
            if failed and self._detect_card.comboBox.currentIndex() == 1:
                from PyQt5.QtCore import QTimer as _Qtimer
                _Qtimer.singleShot(300, lambda: self._on_manual_for_exif_fail(bid, failed))
            if self._jump_card.switchButton.isChecked():
                self._on_batch_selected(bid)
        def on_error(bid, msg):
            self._dash.set_processing(False)
            _notify('error', "错误",f"处理出错: {msg[:200]}", duration=5000, parent=self)
            self.all_batches_page.refresh()

        mw = int(self._workers_card.comboBox.currentText())
        if manual_center:
            detect_mode = 0
        else:
            detect_mode = 0 if self._detect_card.comboBox.currentIndex() == 1 else 1
        use_exif = not self._no_exif_card.switchButton.isChecked()
        dnm = self._denoise_card.comboBox.currentIndex()
        dns = self._denoise_strength_card.slider.value()
        iso_a = self._iso_denoise_card.switchButton.isChecked()
        iso_t = self._iso_threshold_card.slider.value()
        # 偏移校正参考区域由服务的前置作业统一预计算（单一实现）
        want_align = bool(supported) and (
            self._align_card.switchButton.isChecked() if manual_center
            else self._align_auto_card.switchButton.isChecked())
        batch.start(on_progress, on_done, on_error, max_workers=mw,
                    use_exif=use_exif, detect_mode=detect_mode,
                    denoise_mode=dnm, denoise_strength=dns,
                    iso_auto=iso_a, iso_threshold=iso_t,
                    want_align_ref=want_align, on_file=on_file)

    def _on_manual_for_exif_fail(self, bid, failed_results):
        if not failed_results: return
        dlg = ManualSelectDialog(failed_results[0]['path'], parent=self)
        if dlg.exec_() == QDialog.Accepted and dlg.result():
            cx, cy, side = dlg.result()
            b = self._bm.get(bid)
            if b:
                b.manual_center = (cx, cy)
                self._on_reprocess_batch(bid)
        elif len(failed_results) > 1:
            for r in failed_results[1:]:
                dlg = ManualSelectDialog(r['path'], parent=self)
                if dlg.exec_() not in (QDialog.Accepted,) or not dlg.result():
                    break
                cx, cy, side = dlg.result()
                b = self._bm.get(bid)
                if b:
                    b.manual_center = (cx, cy)
                    self._on_reprocess_batch(bid, cx=cx, cy=cy, side=side)
                    break

    def _on_folder_selected(self, folder_path):
        """扫描文件夹, 按 pHash 分组后批量创建批次"""
        exts = ('.jpg', '.jpeg', '.png', '.arw', '.cr2', '.nef', '.raf', '.dng')
        all_files = []
        recursive = self._recursive_card.switchButton.isChecked()
        if recursive:
            for root, _, files in os.walk(folder_path):
                for f in files:
                    if f.lower().endswith(exts):
                        all_files.append(os.path.join(root, f))
        else:
            try:
                for f in os.listdir(folder_path):
                    if f.lower().endswith(exts):
                        all_files.append(os.path.join(folder_path, f))
            except Exception:
                pass
        if not all_files:
            _notify('error', "错误","文件夹中未找到支持的图片格式", duration=3000, parent=self)
            return
        total = len(all_files)
        self._dash.folder_btn.setEnabled(False)
        self._dash.scanning_lbl.setText(f"扫描中... 共发现 {total} 张, 正在分析")
        self._dash.scanning_lbl.setVisible(True)
        QApplication.processEvents()
        if total > 200:
            _notify('warning', "提示",f"共 {total} 张, 可能需要一段时间", duration=4000, parent=self)
            QApplication.processEvents()

                # 获取 ExifTool 路径，传入 PhashWorker 在后台线程读取时间+排序
        picker = RawSharpnessPicker()
        et_path = picker._find_exiftool()
        threshold = self._phash_threshold_card.slider.value()

        # 后台线程 pHash 分组（含 EXIF 排序，显示取消按钮）
        self._scanning_total = total
        self._dash.select_btn.setVisible(False)
        self._dash.folder_btn.setVisible(False)
        self._dash.cancel_btn.setVisible(True)
        self._dash.cancel_btn.setEnabled(True)
        self._dash.cancel_btn.setText("取消扫描")
        if total > 100:
            self._scan_warning = _notify('warning', "提示",f"共 {total} 张照片，处理期间不建议操作界面", duration=-1, parent=self)
        self._dash.scanning_lbl.setText(f"处理 {total} 张...")
        self._phash_worker = PhashWorker(all_files, threshold, batch_size=50, et_path=et_path)
        self._phash_worker.progress.connect(lambda c, t: self._dash.scanning_lbl.setText(
            f"分析进度: {c}/{t}"))
        self._phash_worker.groupsReady.connect(self._on_phash_done)
        self._phash_worker.error.connect(lambda msg: (
            _notify('error', "分析出错",msg[:200], duration=5000, parent=self),
            _close_warning(self),
            self._dash.folder_btn.setVisible(True),
            self._dash.folder_btn.setEnabled(True),
            self._dash.cancel_btn.setVisible(False),
            self._dash.select_btn.setVisible(True),
            self._dash.scanning_lbl.setVisible(False)))
        self._phash_worker.start()

    def _on_phash_done(self, groups):
        """pHash 分组完成，逐组处理（每组分批 Worker + 可选偏移校正）"""
        if getattr(self, '_phash_worker', None):
            self._phash_worker.wait(500)
            self._phash_worker.deleteLater()
            self._phash_worker = None
        total = self._scanning_total
        single = sum(1 for g in groups if len(g) < 2)
        valid = [g for g in groups if len(g) >= 2]
        if hasattr(self, '_scan_warning'):
            try: self._scan_warning.close()
            except RuntimeError: pass
            try: del self._scan_warning
            except AttributeError: pass
        _notify('info', "扫描完成",f"共 {total} 张 → {len(valid)} 组比对" +
                     (f", {single} 张无相似对象已跳过" if single else ""),
                     duration=4000, parent=self)
        QApplication.processEvents()
        if not valid:
            self._dash.scanning_lbl.setVisible(False)
            self._dash.folder_btn.setEnabled(True)
            return

        # 统一提交到全局处理服务：每组一个前置作业（批量EXIF+参考区域预计算），
        # 完成后组内文件自动入队——不再有 Phase1/Phase2 嵌套线程池
        self._valid_groups = valid
        self._group_results = {}
        self._first_bid = None
        n_groups = len(valid)
        self._scan_token = CancellationToken()
        self._scan_active = True
        with self._scan_tick_lock:
            self._scan_files_done = 0
        self._scan_files_total = sum(len(g) for g in valid)
        self._dash.scanning_lbl.setText("准备中...")
        self._dash.scanning_lbl.setVisible(True)
        self._dash.set_processing(True)
        self._dash.set_progress(0, 1, '')
        self._folder_start_t = time.time()
        if n_groups > 5:
            self._scan_warning = _notify('warning', "提示",f"正在处理 {n_groups} 组照片，不建议操作界面", duration=-1, parent=self)
        QApplication.processEvents()
        mw = int(self._workers_card.comboBox.currentText())
        detect_mode = 0 if self._detect_card.comboBox.currentIndex() == 1 else 1
        use_exif = not self._no_exif_card.switchButton.isChecked()
        dnm = self._denoise_card.comboBox.currentIndex()
        dns = self._denoise_strength_card.slider.value()
        iso_a = self._iso_denoise_card.switchButton.isChecked()
        iso_t = self._iso_threshold_card.slider.value()
        crop = self._dash.crop_size
        _align_on = self._align_auto_card.switchButton.isChecked()

        svc = ProcessingService.instance()
        svc.configure(desired=mw)
        base_params = dict(crop_size=crop, detect_mode=detect_mode, use_exif=use_exif,
                           denoise_mode=dnm, denoise_strength=dns,
                           iso_auto=iso_a, iso_threshold=iso_t)
        for idx, group in enumerate(valid):
            primer = build_align_primer(RawSharpnessPicker(), group, None,
                                        crop, use_exif) if _align_on else None

            def _fin(h, results, _idx=idx):
                if not h.token.cancelled():
                    self._group_results[_idx] = results

            svc.submit(group, dict(base_params), token=self._scan_token,
                       primer=primer,
                       on_file_done=lambda h, res, d, t: self._on_scan_file_tick(),
                       on_finished=_fin)

    def _start_create_batches(self, n_groups):
        """偏移校正完成后开始逐帧创建导航"""
        self._dash.scanning_lbl.setText(f"正在创建导航: 0/{n_groups}")
        self._dash.scanning_lbl.setVisible(True)
        if n_groups > 5:
            self._scan_warning = _notify('warning', "提示",f"正在创建 {n_groups} 组导航，不建议操作界面", duration=-1, parent=self)
        QTimer.singleShot(0, self._create_next_batch)

    def _create_next_batch(self):
        """逐帧创建一个批次的导航页，界面不卡顿"""
        if not self._batch_queue:
            self._flush_deferred_navs()
            self._dash.scanning_lbl.setVisible(False)
            self.all_batches_page.refresh()
            _close_warning(self)
            if self._jump_card.switchButton.isChecked() and self._first_bid:
                self._on_batch_selected(self._first_bid)
            return

        idx, group = self._batch_queue.pop(0)
        name = f"{len(group)} 张"
        bid = self._bm.create(name, group, self._dash.crop_size)
        batch = self._bm.get(bid)
        batch.status = "done"
        group_results = sorted(self._group_results.get(idx, []),
                               key=lambda r: r.get('sharpness', 0), reverse=True)
        batch.results = group_results
        batch.picker.results = group_results

        if group_results and group_results[0].get('region') is not None:
            batch.thumbnail = region_to_pixmap(group_results[0]['region'], 100)
        self._add_batch_nav(bid, name, defer_add=True)
        if bid in self._batch_pages:
            _, ranking = self._batch_pages[bid]
            ranking.set_results(group_results)
        QApplication.processEvents()
        if self._first_bid is None:
            self._first_bid = bid

        done = len(self._valid_groups) - len(self._batch_queue)
        self._dash.scanning_lbl.setText(f"正在创建导航: {done}/{len(self._valid_groups)}")
        QTimer.singleShot(0, self._create_next_batch)

    def _on_cancel_current(self):
        # 取消 pHash 扫描阶段
        if getattr(self, '_phash_worker', None) and self._phash_worker.isRunning():
            self._phash_worker.cancel()
            self._phash_worker.wait(3000)
            self._dash.scanning_lbl.setVisible(False)
            self._dash.folder_btn.setVisible(True)
            self._dash.folder_btn.setEnabled(True)
            self._dash.cancel_btn.setVisible(False)
            self._dash.select_btn.setVisible(True)
            if hasattr(self, '_scan_warning'):
                try: self._scan_warning.close()
                except RuntimeError: pass
                try: del self._scan_warning
                except AttributeError: pass
            _notify('info', "已取消","已取消扫描", duration=2000, parent=self)
            return
        # 取消扫描后的统一服务批处理阶段
        if getattr(self, '_scan_active', False):
            self._scan_active = False
            if getattr(self, '_scan_token', None):
                self._scan_token.cancel()  # 各作业在阶段边界毫秒级退出
            self._dash.set_processing(False)
            self._dash.folder_btn.setVisible(True)
            self._dash.folder_btn.setEnabled(True)
            self._dash.scanning_lbl.setVisible(False)
            _close_warning(self)
            _notify('info', "已取消","已取消处理", duration=2000, parent=self)
            return
        # 取消单批次处理阶段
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
                b._dirty = True
            self.switchTo(self.dashboard_page)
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
                import winsound
                winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC)
            except Exception:
                try:
                    import winsound
                    winsound.PlaySound("SystemDefault", winsound.SND_ALIAS | winsound.SND_ASYNC)
                except Exception:
                    pass

    def _on_output_changed(self, idx):
        self._output_path_widget.setVisible(idx == 2)  # 2 = 自定义路径
        RankingPage._delete_output_mode = idx
        FullPreviewDialog._output_mode = idx

    def _on_browse_output_path(self):
        path = QFileDialog.getExistingDirectory(self, "选择目标文件夹")
        if path:
            self._output_path_edit.setText(path)

    def _on_batch_selected(self, batch_id):
        if getattr(self, '_suppress_batch_switch', False):
            return
        self._current_batch_id = batch_id
        if batch_id in self._batch_pages:
            page, ranking = self._batch_pages[batch_id]
            self.switchTo(page)

    def _on_reprocess_batch(self, batch_id, cx=None, cy=None, side=None):
        b = self._bm.get(batch_id)
        if not b or b.status == 'processing':
            _notify('warning', "提示","批次正在处理中，无法重新框选", duration=2000, parent=self)
            return
        if cx is None:
            dlg = ManualSelectDialog(b.files[0], all_paths=b.files, parent=self)
            if dlg.exec_() != QDialog.Accepted or not dlg.result():
                return
            cx, cy, side = dlg.result()
        b.manual_center = (cx, cy)
        if side and side >= 20:
            b.crop_size = side

        self._current_batch_id = batch_id
        if batch_id in self._batch_pages:
            _, ranking = self._batch_pages[batch_id]
            ranking.show_processing(batch_label="手动框选" if b.manual_center else None)

        self._dash.set_processing(True)

        def on_progress(c, t, f):
            self._dash.set_progress(c, t, f)
            if batch_id in self._batch_pages:
                self._batch_pages[batch_id][1]._expect_total = t

        def on_file(res):
            if res is not None and batch_id in self._batch_pages:
                _, ranking = self._batch_pages[batch_id]
                ranking.add_result_card(res)

        def on_done(bid, results):
            self._dash.set_processing(False)
            if bid in self._batch_pages:
                _, ranking = self._batch_pages[bid]
                ranking.set_results(results)
            self.all_batches_page.refresh()
            if self._jump_card.switchButton.isChecked():
                self._on_batch_selected(bid)

        def on_error(bid, msg):
            self._dash.set_processing(False)
            _notify('error', "错误",f"处理出错: {msg[:200]}", duration=5000, parent=self)
            self.all_batches_page.refresh()

        mw = int(self._workers_card.comboBox.currentText())
        dnm = self._denoise_card.comboBox.currentIndex()
        dns = self._denoise_strength_card.slider.value()
        iso_a = self._iso_denoise_card.switchButton.isChecked()
        iso_t = self._iso_threshold_card.slider.value()
        _re_t = time.time()
        # Patch on_done to add timing
        _orig_done = on_done
        def _timed_done(bid, results):
            log.debug("[计时] 重新批处理完成: %.2f 秒", time.time() - _re_t)
            _orig_done(bid, results)
        detect_mode = 0 if self._detect_card.comboBox.currentIndex() == 1 else 1
        use_exif = not self._no_exif_card.switchButton.isChecked()
        # 偏移校正参考区域由服务的前置作业统一预计算（单一实现）
        want_align = bool(b.files) and (
            self._align_card.switchButton.isChecked() if b.manual_center
            else self._align_auto_card.switchButton.isChecked())
        b.start(on_progress, _timed_done, on_error, max_workers=mw,
                detect_mode=detect_mode, use_exif=use_exif,
                denoise_mode=dnm, denoise_strength=dns,
                iso_auto=iso_a, iso_threshold=iso_t,
                want_align_ref=want_align, on_file=on_file)

    def _output_config(self):
        """读取当前输出模式配置"""
        mode = self._output_card.comboBox.currentIndex()
        path = self._output_path_edit.text() if mode == 2 else None
        if mode == 2 and (not path or path == '未选择'):
            return 0, None
        return mode, path

    def _on_remove_batch_file(self, batch_id, path):
        """移出此组时同步从 batch.files 中移除，确保后续可重新添加"""
        b = self._bm.get(batch_id)
        if not b:
            return
        b.files = [f for f in b.files if f != path]
        b.results = [r for r in b.results if r.get('path') != path]
        b._dirty = True
        if batch_id in self._batch_pages:
            _, ranking = self._batch_pages[batch_id]
            ranking.set_results(b.results)
        self.all_batches_page.refresh()
        self._last_undo = ('delete', batch_id, path)

    def _undo_last(self):
        """Ctrl+Z：撤销上一次操作"""
        if not self._last_undo:
            return
        action = self._last_undo[0]
        if action == 'delete':
            _, bid, path = self._last_undo
            b = self._bm.get(bid)
            # 先还原文件（回收站 → 原位 或 待删除 → 原位）
            if not os.path.exists(path):
                if not restore_from_recycle_bin(path):
                    # 回收站失败，检查待删除目录
                    trash = os.path.join(os.path.dirname(path), "待删除", os.path.basename(path))
                    if os.path.exists(trash):
                        shutil.move(trash, path)
            if b and path not in b.files:
                b.files.append(path)
                b._dirty = True
                if b.results:
                    picker = RawSharpnessPicker()
                    new = picker.process_files([path], crop_size=b.crop_size, max_workers=1,
                                                use_exif=not self._no_exif_card.switchButton.isChecked())
                    if new:
                        nr = new[0]; b.results.append(nr)
                        b.results.sort(key=lambda r: r.get('sharpness', 0), reverse=True)
                        b.picker.results = b.results
                        if bid in self._batch_pages:
                            _, ranking = self._batch_pages[bid]
                            ranking.set_results(b.results)
                        self.all_batches_page.refresh()
                _notify('success', "撤销",f"已还原", duration=2000, parent=self)
        elif action == 'keep':
            self._undo_keep(self._last_undo[1])
        self._last_undo = None

    def _on_refocus_single(self, batch_id, path):
        """单张重新框选：更新批次焦点后整体重处理"""
        b = self._bm.get(batch_id)
        if not b or not os.path.exists(path):
            return
        if b.status == 'processing':
            _notify('warning', "提示","批次正在处理中，无法重新框选", duration=2000, parent=self)
            return
        # 找到该图原有的焦点位置作为选框初始位置
        cur_center = None
        for r in b.results:
            if r['path'] == path:
                fp = r.get('focus_point')
                if fp and len(fp) == 2:
                    cur_center = (int(fp[0]), int(fp[1]))
                break
        dlg = ManualSelectDialog(path, parent=self, fixed_size=b.crop_size, center=cur_center)
        if dlg.exec_() != QDialog.Accepted or not dlg.result():
            return
        cx, cy, _ = dlg.result()
        # 重新框选走异步批次重算，结果由 _on_reprocess_batch 的回调刷新到排名页；
        # 原实现在此处还有一段 `nr = new[0]` 的同步收尾代码（new 从未定义），
        # 一执行就抛 NameError，且与异步结果相互覆盖，已删除。
        self._on_reprocess_batch(batch_id, cx=cx, cy=cy)
        _notify('success', "已提交", f"正在重新框选: {os.path.basename(path)}",
                duration=2000, parent=self)

    def _add_new_files_to_batch(self, batch_id, supported):
        """通用：去重、处理、更新排名"""
        b = self._bm.get(batch_id)
        if not b: return
        existing = set(os.path.normpath(f) for f in b.files)
        new_files = [f for f in supported if os.path.normpath(f) not in existing]
        if not new_files:
            _notify('info', "提示","选择的照片已在批次中", duration=2000, parent=self)
            return
        new_files = [os.path.normpath(f) for f in new_files]
        b.files.extend(new_files); b.kept = False; b._dirty = True
        old_results = list(b.results)
        picker = RawSharpnessPicker()
        detect_mode = 0 if self._detect_card.comboBox.currentIndex() == 1 else 1
        use_exif = not self._no_exif_card.switchButton.isChecked()
        dnm = self._denoise_card.comboBox.currentIndex()
        dns = self._denoise_strength_card.slider.value()
        iso_a = self._iso_denoise_card.switchButton.isChecked()
        iso_t = self._iso_threshold_card.slider.value()
        new_results = picker.process_files(new_files, crop_size=b.crop_size,
                                            manual_center=b.manual_center,
                                            max_workers=int(self._workers_card.comboBox.currentText()),
                                            detect_mode=detect_mode, use_exif=use_exif,
                                            denoise_mode=dnm, denoise_strength=dns,
                    iso_auto=iso_a, iso_threshold=iso_t)
        all_results = old_results + new_results
        all_results.sort(key=lambda r: r.get('sharpness', 0), reverse=True)
        b.results = all_results; b.picker.results = all_results
        b.status = "done"
        if batch_id in self._batch_pages:
            _, ranking = self._batch_pages[batch_id]
            ranking.set_results(all_results)
        self.all_batches_page.refresh()
        _notify('success', "完成",f"已追加 {len(new_files)} 张照片", duration=3000, parent=self)

    def _on_add_photos(self, batch_id):
        b = self._bm.get(batch_id)
        if not b or b.status == 'processing':
            _notify('warning', "提示","批次正在处理中", duration=2000, parent=self)
            return
        files, _ = QFileDialog.getOpenFileNames(self, "选择要追加的照片", "",
            "所有支持格式 (*.jpg *.jpeg *.png *.arw *.cr2 *.nef *.raf *.dng);;JPEG (*.jpg *.jpeg);;PNG (*.png);;RAW (*.arw *.cr2 *.nef *.raf *.dng);;所有文件 (*.*)")
        if not files:
            return
        supported = [f for f in files if any(f.lower().endswith(e) for e in
            ('.jpg', '.jpeg', '.png', '.arw', '.cr2', '.nef', '.raf', '.dng'))]
        if not supported:
            _notify('warning', "提示","无支持格式", duration=2000, parent=self)
            return
        self._add_new_files_to_batch(batch_id, supported)

    def _on_add_photos_files(self, batch_id, files):
        b = self._bm.get(batch_id)
        if not b or b.status == 'processing':
            _notify('warning', "提示","批次正在处理中", duration=2000, parent=self)
            return
        supported = [f for f in files if any(f.lower().endswith(e) for e in
            ('.jpg', '.jpeg', '.png', '.arw', '.cr2', '.nef', '.raf', '.dng'))]
        if not supported:
            _notify('warning', "提示","无支持格式", duration=2000, parent=self)
            return
        self._add_new_files_to_batch(batch_id, supported)

    def _on_keep_batch(self, batch_id, keep_n=1):
        b = self._bm.get(batch_id)
        if not b: return
        # 检查是否为撤销操作
        ranking = self._batch_pages.get(batch_id, (None, None))[1]
        if ranking and ranking.keep_btn.text() == "撤销删除":
            self._undo_keep(batch_id)
            return
        mode, path = self._output_config()
        labels = {0: "待删除文件夹", 1: "回收站", 2: path or "自定义路径"}
        n, moved = b.picker.keep_sharpest_only(output_mode=mode, custom_path=path, keep_n=keep_n)
        if n:
            b.kept = True
            b._undo_moved = moved  # [(src, dst), ...]
            b._dirty = True
            self._last_undo = ('keep', batch_id)
            if batch_id in self._batch_pages:
                _, ranking = self._batch_pages[batch_id]; ranking._update_keep_btn()
                ranking.set_results(b.results)
            _notify('success', "完成",f"已舍弃 {n} 张", duration=3000, parent=self)
        else: _notify('warning', "提示","无照片需移动", duration=2000, parent=self)

    def _undo_keep(self, batch_id):
        """还原已移动的照片，按钮恢复为「仅保留最清晰」"""
        b = self._bm.get(batch_id)
        if not b: return
        pairs = getattr(b, '_undo_moved', [])
        ok = 0
        for src, dst in pairs:
            if src == dst:  # 回收站模式
                if restore_from_recycle_bin(src):
                    ok += 1
            else:
                try:
                    shutil.move(dst, src)
                    ok += 1
                except Exception:
                    pass
        if ok:
            b.kept = False
            b._undo_moved = []
            b._dirty = True
            if batch_id in self._batch_pages:
                _, ranking = self._batch_pages[batch_id]; ranking._update_keep_btn()
            _notify('success', "撤销",f"已还原 {ok} 张", duration=3000, parent=self)
        else: _notify('warning', "提示","还原失败，请手动恢复", duration=5000, parent=self)

    def _on_clear_batch(self, batch_id):
        b = self._bm.get(batch_id)
        if not b: return
        # 正在处理时先取消再清除
        if b.status == 'processing':
            self._dash.set_processing(False)
            b._cancel.set()
        # 如果当前正在看此批次，切到全部历史页面
        is_current = (self.stackedWidget.currentWidget() == self._batch_pages.get(batch_id, (None, None))[0])
        self._bm.remove(batch_id)
        if batch_id in self._batch_pages:
            page, _ = self._batch_pages.pop(batch_id)
            self.removeInterface(page)
        if is_current:
            self.switchTo(self.all_batches_page)
        self.all_batches_page.refresh()
        self._update_batch_nav_arrows()
        _notify('success', "完成","已清除此组图", duration=2000, parent=self)

    def _on_merge_batches(self, selected):
        if len(selected) < 2:
            return
        all_files, all_results = [], []
        seen_files = set(); seen_results = set()
        for bid in selected:
            b = self._bm.get(bid)
            if not b:
                continue
            if not b.results:
                load_batch_results(b)
            for f in b.files:
                if f not in seen_files:
                    all_files.append(f)
                    seen_files.add(f)
            for r in b.results:
                if r['path'] not in seen_results:
                    all_results.append(r)
                    seen_results.add(r['path'])
        all_results.sort(key=lambda r: r.get('sharpness', 0), reverse=True)
        name = f"{len(all_files)} 张"
        new_bid = self._bm.create(name, all_files, self._dash.crop_size)
        batch = self._bm.get(new_bid)
        batch.results = all_results
        batch.status = "done"
        if all_results and all_results[0].get('region') is not None:
            batch.thumbnail = region_to_pixmap(all_results[0]['region'], 100)
        # 合并后只操作数据，导航页下个事件循环再重建
        for bid in selected:
            if bid in self._batch_pages:
                page, _ = self._batch_pages.pop(bid)
                page.hide()
                self.removeInterface(page)
            self._bm.remove(bid)
        self._suppress_batch_switch = True
        from PyQt5.QtCore import QTimer
        n_batches = len(selected); n_files = len(all_files)
        QTimer.singleShot(0, lambda: self._finish_merge(new_bid, name, all_results, n_batches, n_files))

    def _finish_merge(self, new_bid, name, all_results, n_batches, n_files):
        """合并的 UI 收尾工作（延迟执行，避免导航切换闪烁）"""
        self._add_batch_nav(new_bid, name)
        if new_bid in self._batch_pages:
            _, ranking = self._batch_pages[new_bid]
            ranking.set_results(all_results)
        self.all_batches_page.refresh()
        self._suppress_batch_switch = False
        _notify('success', "完成",f"已合并 {n_batches} 个批次 ({n_files} 张)", duration=3000, parent=self)

    def _on_keep_all_batches(self):
        mode, path = self._output_config()
        labels = {0: "待删除文件夹", 1: "回收站", 2: path or "自定义路径"}
        total = 0
        for b in self._bm.all_batches():
            if b.status == 'done' and not b.kept:
                if not b.results:
                    load_batch_results(b)
                n, _ = b.picker.keep_sharpest_only(output_mode=mode, custom_path=path)
                total += n
        if total:
            _notify('success', "完成",f"共移动 {total} 张到「{labels.get(mode, '待删除')}」", duration=3000, parent=self)
        else:
            _notify('warning', "提示","无可处理的批次", duration=2000, parent=self)

    def _on_nav_batch(self, direction):
        order = self._bm.order
        if not order or not self._batch_pages:
            return
        # 从当前可见页面反查 batch_id
        current = None
        cur_page = self.stackedWidget.currentWidget()
        for bid, (page, _) in self._batch_pages.items():
            if page is cur_page:
                current = bid
                break
        if current is None or current not in order:
            current = order[0] if direction > 0 else order[-1]
        idx = order.index(current)
        new_idx = (idx + direction) % len(order)
        self._on_batch_selected(order[new_idx])

    def _current_ranking_page(self):
        cp = self.stackedWidget.currentWidget()
        for _, (page, ranking) in self._batch_pages.items():
            if page is cp:
                return ranking
        return None

    def _preview_current_champion(self):
        r = self._current_ranking_page()
        if r and r.results:
            r._on_preview(0)

    def _delete_selected_photo(self):
        r = self._current_ranking_page()
        if not r or not hasattr(r, '_selected_idx') or r._selected_idx < 0:
            return
        idx = r._selected_idx
        if idx < len(r.results):
            f = r.results[idx]['path']
            r.fileRemoved.emit(f)

    def _on_clear_all_batches(self):
        count = len(self._bm.order)
        if count == 0:
            _notify('warning', "提示","历史已为空", duration=2000, parent=self)
            return
        # 先切走，再删导航项
        self.switchTo(self.dashboard_page)
        skipped = 0
        for bid in list(self._bm.order):
            b = self._bm.get(bid)
            if b and b.status == 'processing':
                skipped += 1
                continue
            self._bm.remove(bid)
        for bid, (page, _) in list(self._batch_pages.items()):
            if bid not in self._bm.batches:
                self.removeInterface(page)
                del self._batch_pages[bid]
        self.all_batches_page.refresh()
        self._update_batch_nav_arrows()
        msg = f"已清除 {count - skipped} 个批次"
        if skipped:
            msg += f"，{skipped} 个处理中被跳过"
        _notify('success', "完成",msg, duration=3000, parent=self)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls(): e.acceptProposedAction()

    def dropEvent(self, e):
        files = [u.toLocalFile() for u in e.mimeData().urls()
                 if u.toLocalFile().lower().endswith(('.jpg', '.jpeg', '.png', '.arw', '.cr2', '.nef', '.raf', '.dng'))]
        if files: self._on_new_batch(files)


# ═══════════════════════════════════════════════════════════════════════
# 后台线程
# ═══════════════════════════════════════════════════════════════════════

def _reload_thumbs(win, mode):
    """切换缩略图模式时重新加载所有页面（mode: 0=裁切, 1=原图, 2=原图+裁切）"""
    RankingPage._thumb_mode = mode
    labels = {0: "裁切区域", 1: "完整原图缩略图", 2: "原图+裁切"}
    n = sum(1 for _, r in win._batch_pages.values() if r.results)
    if n > 0:
        from PyQt5.QtWidgets import QApplication
        _notify('info', "缩略图模式",f"已切换至「{labels.get(mode, '')}」", duration=2000, parent=win)
        QApplication.processEvents()
        for bid, (page, ranking) in win._batch_pages.items():
            if ranking.results:
                ranking._build_grid()
            QApplication.processEvents()
    win.all_batches_page.refresh()

