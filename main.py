"""兼容入口：python main.py

源码运行请用 `python -m sharpnesspicker`（或 pip 安装后的 sharpnesspicker 命令）。
保留本文件是因为 PyInstaller 的 spec 与习惯用法都指向 main.py。
"""

from sharpnesspicker.__main__ import main

if __name__ == "__main__":
    raise SystemExit(main())
