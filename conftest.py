"""让 pytest 在未执行 `pip install -e .` 时也能直接跑。

正式流程仍是 `pip install -e .`；这里只是给「clone 下来直接 pytest」兜底。
"""

import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent / "src"
if SRC.is_dir() and str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
