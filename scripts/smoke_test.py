"""冒烟测试：导入全部模块 + 构建主窗口（离屏渲染，不弹窗）。

用法：python scripts/smoke_test.py
"""

import importlib
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
SRC = Path(__file__).resolve().parent.parent / "src"
if SRC.is_dir():
    sys.path.insert(0, str(SRC))

MODULES = [
    "sharpnesspicker",
    # core
    "sharpnesspicker.core.constants", "sharpnesspicker.core.logging",
    "sharpnesspicker.core.paths", "sharpnesspicker.core.settings",
    # domain
    "sharpnesspicker.domain.align", "sharpnesspicker.domain.denoise",
    "sharpnesspicker.domain.focus", "sharpnesspicker.domain.grouping",
    "sharpnesspicker.domain.regions", "sharpnesspicker.domain.scoring",
    # infra
    "sharpnesspicker.infra.exiftool", "sharpnesspicker.infra.fs",
    "sharpnesspicker.infra.imageio", "sharpnesspicker.infra.memory",
    "sharpnesspicker.infra.qt_image", "sharpnesspicker.infra.recycle",
    "sharpnesspicker.infra.storage",
    # app
    "sharpnesspicker.app.batching", "sharpnesspicker.app.concurrency",
    "sharpnesspicker.app.grouping", "sharpnesspicker.app.params",
    "sharpnesspicker.app.pipeline", "sharpnesspicker.app.service",
    "sharpnesspicker.app.workers",
    # ui
    "sharpnesspicker.ui.app_settings", "sharpnesspicker.ui.batches_page",
    "sharpnesspicker.ui.dashboard", "sharpnesspicker.ui.main_window",
    "sharpnesspicker.ui.manual_dialog", "sharpnesspicker.ui.notify",
    "sharpnesspicker.ui.preview_cache", "sharpnesspicker.ui.preview_dialog",
    "sharpnesspicker.ui.ranking", "sharpnesspicker.ui.theme",
]


def main() -> int:
    from sharpnesspicker.core.logging import setup_logging

    setup_logging()
    started = time.time()
    for name in MODULES:
        importlib.import_module(name)
    print(f"[1/3] 导入 {len(MODULES)} 个模块完成 {time.time() - started:.1f}s")

    from PyQt5.QtWidgets import QApplication

    from sharpnesspicker.core.settings import load_settings
    from sharpnesspicker.ui.app_settings import apply_settings
    from sharpnesspicker.ui.main_window import MainWindow
    from sharpnesspicker.ui.theme import apply_theme, configure_high_dpi

    configure_high_dpi()
    app = QApplication([])
    apply_theme(app, "dark")

    started = time.time()
    window = MainWindow()
    print(f"[2/3] MainWindow 构建成功 {time.time() - started:.1f}s")
    print(f"      已恢复批次页={len(window._batch_pages)}")

    apply_settings(app, window, load_settings())
    print("[3/3] 设置回填成功")
    window.close()
    print("SMOKE OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
