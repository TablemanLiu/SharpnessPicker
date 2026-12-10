"""SharpnessPicker —— 从同一场景的多张照片中挑选最清晰的一张。"""

import os

# 必须在 qfluentwidgets 首次导入前设置，否则开始菜单会弹出组件提示
os.environ.setdefault("QWIDGETS_TIPS", "0")

__version__ = "1.0.0"
__all__ = ["__version__"]
