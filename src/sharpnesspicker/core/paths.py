"""路径解析：打包后写入 EXE 同目录，源码运行时写入仓库根目录。

本模块不产生任何副作用——需要目录存在时由调用方显式 ensure_dir()。
"""

from __future__ import annotations

import sys
from pathlib import Path


def _is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def _project_root() -> Path:
    """源码运行时定位仓库根（向上找 pyproject.toml）。装成 wheel 时退回 cwd。"""
    for parent in Path(__file__).resolve().parents:
        if (parent / "pyproject.toml").is_file():
            return parent
    return Path.cwd()


def app_dir() -> Path:
    """可写根目录：打包后是 exe 所在目录，开发时是仓库根。"""
    if _is_frozen():
        return Path(sys.executable).resolve().parent
    return _project_root()


def resource_dir() -> Path:
    """只读资源根：打包后是 PyInstaller 解压目录，开发时是仓库根。"""
    if _is_frozen() and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    return _project_root()


def data_dir() -> Path:
    return app_dir() / "data"


def batches_dir() -> Path:
    return data_dir() / "batches"


def logs_dir() -> Path:
    return data_dir() / "logs"


def settings_file() -> Path:
    return data_dir() / "settings.json"


def ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path
