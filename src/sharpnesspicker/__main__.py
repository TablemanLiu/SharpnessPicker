"""程序入口：python -m sharpnesspicker（或 pip 安装后的 sharpnesspicker 命令）。

启动顺序有讲究：
1. 先初始化日志与崩溃兜底——后面任何一步炸了都能在 data/logs/app.log 里查到；
2. 再做旧数据迁移（原实现放在模块导入时执行，属于副作用）；
3. 最后创建 QApplication 与主窗口。
"""

from __future__ import annotations

import shutil
import sys

from PyQt5.QtCore import QTimer
from PyQt5.QtGui import QKeySequence
from PyQt5.QtWidgets import QApplication, QShortcut

from .core.logging import get_logger, install_excepthooks, setup_logging
from .core.paths import app_dir, batches_dir
from .core.settings import load_settings, save_settings
from .infra.storage import migrate_legacy_batches, save_batches
from .ui.app_settings import apply_settings, collect_settings
from .ui.main_window import MainWindow
from .ui.theme import configure_high_dpi, apply_theme

log = get_logger(__name__)

AUTOSAVE_INTERVAL_MS = 30_000


def _install_shortcuts(window) -> None:
    """键盘快捷键：批次切换、预览、删除、撤销、刷新、立即保存。"""
    bindings = [
        ("Ctrl+Up", lambda: window._on_nav_batch(-1)),
        ("Ctrl+Down", lambda: window._on_nav_batch(1)),
        ("Ctrl+Shift+F", lambda: window._dash.select_btn.click()),
        ("Ctrl+F", lambda: window._preview_current_champion()),
        ("Delete", lambda: window._delete_selected_photo()),
        ("Ctrl+Z", lambda: window._undo_last()),
        ("F5", lambda: window.all_batches_page.refresh()),
        ("Ctrl+S", lambda: save_settings(collect_settings(window))),
    ]
    for sequence, slot in bindings:
        QShortcut(QKeySequence(sequence), window).activated.connect(slot)


def _start_autosave(window) -> QTimer:
    """每 30 秒自动保存；「关闭即清空」模式下不落盘。"""
    timer = QTimer(window)

    def _tick():
        if window._cleanup_card.comboBox.currentIndex() != 0:
            save_batches(window._bm, dirty_only=True)  # 只序列化有改动的批次

    timer.timeout.connect(_tick)
    timer.start(AUTOSAVE_INTERVAL_MS)
    return timer


def _persist_on_quit(window) -> None:
    """退出时按清理策略处理批次，并保存设置。"""
    cleanup = window._cleanup_card.comboBox.currentIndex()
    if cleanup == 0:  # 关闭程序即清空历史
        for batch_id in list(window._bm.order):
            window._bm.remove(batch_id)
        target = batches_dir()
        if target.exists():
            try:
                shutil.rmtree(target)
            except OSError:
                log.warning("清理批次目录失败: %s", target, exc_info=True)
    else:
        save_batches(window._bm)
    save_settings(collect_settings(window))


def main() -> int:
    setup_logging()
    install_excepthooks()
    log.info("启动 SharpnessPicker，数据目录: %s", app_dir())

    migrate_legacy_batches()
    settings = load_settings()

    configure_high_dpi()
    from .ui.theme import warn_if_not_isolated

    app = QApplication(sys.argv)
    apply_theme(app, settings.get("theme", "auto"))
    warn_if_not_isolated()

    window = MainWindow()
    window._settings = settings
    window.show()

    _install_shortcuts(window)
    apply_settings(app, window, settings)
    _start_autosave(window)
    app.aboutToQuit.connect(lambda: _persist_on_quit(window))

    return app.exec_()


if __name__ == "__main__":
    raise SystemExit(main())
