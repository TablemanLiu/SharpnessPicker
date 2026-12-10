"""兼容入口：python main.py

源码运行推荐 `python -m sharpnesspicker`（或 pip 安装后的 sharpnesspicker 命令）。
保留本文件是因为 PyInstaller 的 spec 与习惯用法都指向 main.py；未执行
`pip install -e .` 时代码会自动把 src/ 加入搜索路径。
"""

import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parent / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from sharpnesspicker.__main__ import main  # noqa: E402  (必须在 sys.path 调整之后)

if __name__ == "__main__":
    raise SystemExit(main())
