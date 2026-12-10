"""窗口外观：高 DPI、字体缩放、全局滚动条样式与任务栏图标。

注意：高 DPI 相关属性必须在 QApplication 创建之前设置，因此拆成
configure_high_dpi() 与 apply_theme() 两个阶段。
"""

from __future__ import annotations

import sys

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import QApplication
from qfluentwidgets import Theme, setTheme, setThemeColor

from ..core.logging import get_logger
from ..core.paths import resource_dir

log = get_logger(__name__)

ACCENT_COLOR = "#00ed64"
ICON_NAME = "SharpnessPicker.ico"

THEME_MAP = {"dark": Theme.DARK, "light": Theme.LIGHT, "auto": Theme.AUTO}
THEME_INDEX = {"dark": 0, "light": 1, "auto": 2}

_SCROLLBAR_QSS = """
    QComboBox QAbstractItemView { background: palette(window); border: none; outline: none; }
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
"""


def configure_high_dpi() -> None:
    """必须在创建 QApplication 之前调用。"""
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_UseHighDpiPixmaps, True)


def resolve_theme(name: str) -> Theme:
    return THEME_MAP.get(name, Theme.AUTO)


def apply_theme(app: QApplication, theme_name: str) -> None:
    """应用主题色、按 DPI 缩放字体、统一滚动条样式、设置窗口图标。"""
    setTheme(resolve_theme(theme_name))
    setThemeColor(ACCENT_COLOR)

    screen = app.primaryScreen()
    if screen:  # 2K/4K 屏上字号不至于太小
        scale = max(1.0, screen.logicalDotsPerInch() / 96.0)
        font = app.font()
        font.setPointSizeF(font.pointSizeF() * scale)
        app.setFont(font)

    app.setStyleSheet(_SCROLLBAR_QSS)

    icon_path = resource_dir() / "icon" / ICON_NAME
    if icon_path.is_file():
        app.setWindowIcon(QIcon(str(icon_path)))
    else:
        log.warning("图标缺失: %s", icon_path)


def warn_if_not_isolated() -> None:
    """打包版提示：EXE 最好放在单独目录，避免与照片混在一起。"""
    if not getattr(sys, "frozen", False):
        return
    exe_dir = resource_dir()
    allowed = {"data", "icon", "audio", "exiftool-13.58_64", "__pycache__"}
    try:
        extras = [name for name in exe_dir.iterdir()
                  if name.name not in allowed and name.suffix.lower() != ".exe"]
    except OSError:
        return
    if not extras:
        return
    from qfluentwidgets import Dialog

    dialog = Dialog("建议", "将本 exe 文件放在单独的文件夹中运行", None)
    dialog.yesButton.setText("知道了")
    dialog.cancelButton.hide()
    dialog.exec_()
