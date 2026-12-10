"""冒烟测试：导入全部模块 + 构建主窗口（离屏渲染，不弹窗）。"""

import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

t0 = time.time()
import sharpnesspicker  # noqa: E402
from sharpnesspicker.app import batching, pipeline, service, workers  # noqa: E402
from sharpnesspicker.core import constants, logging as sp_log, paths, settings  # noqa: E402
from sharpnesspicker.domain import align, denoise, focus, grouping, regions, scoring  # noqa: E402
from sharpnesspicker.infra import exiftool, fs, imageio, memory, qt_image, recycle, storage  # noqa: E402
from sharpnesspicker.ui import (  # noqa: E402
    app_settings, batches_page, dashboard, main_window, manual_dialog, notify,
    preview_cache, preview_dialog, ranking, theme,
)

sp_log.setup_logging(level=10)
print(f"[1/3] 导入完成 {time.time() - t0:.1f}s  版本={sharpnesspicker.__version__}")

from PyQt5.QtWidgets import QApplication  # noqa: E402

theme.configure_high_dpi()
app = QApplication([])
theme.apply_theme(app, "dark")

t1 = time.time()
window = main_window.MainWindow()
print(f"[2/3] MainWindow 构建成功 {time.time() - t1:.1f}s")
print(f"      导航页={len(window._batch_pages)}  仪表盘={type(window._dash).__name__}")

app_settings.apply_settings(app, window, settings.load_settings())
print("[3/3] 设置回填成功")
window.close()
print("SMOKE OK")
