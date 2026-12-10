"""统一的 InfoBar 通知与临时提示条的生命周期管理。"""

from __future__ import annotations

from typing import Literal

from qfluentwidgets import InfoBar, InfoBarPosition

from ..core.logging import get_logger

log = get_logger(__name__)

Level = Literal["info", "success", "warning", "error"]

_CLASSES = {
    "info": InfoBar.info,
    "success": InfoBar.success,
    "warning": InfoBar.warning,
    "error": InfoBar.error,
}


def _notify(level: Level, title: str, content: str, parent=None, duration: int = 2000):
    """统一通知，位置固定在 TOP，返回 InfoBar 实例。"""
    return _CLASSES[level](title, content, duration=duration, parent=parent, position=InfoBarPosition.TOP)


def _close_warning(win) -> None:
    """关闭主窗口上挂着的常驻提示条（扫描完成/取消时调用）。"""
    bar = getattr(win, "_scan_warning", None)
    if bar is None:
        return
    win._scan_warning = None
    try:
        bar.hide()
        bar.close()
    except RuntimeError:  # 底层 C++ 对象已释放
        log.debug("提示条已随窗口销毁", exc_info=True)
