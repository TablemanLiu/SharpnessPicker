"""用户设置的读写（settings.json）。"""

from __future__ import annotations

import json
from typing import Any

from .paths import ensure_dir, settings_file


def load_settings() -> dict[str, Any]:
    """读取设置；文件缺失或损坏时返回空字典，不抛异常。"""
    path = settings_file()
    try:
        if path.is_file():
            with path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        pass
    return {}


def save_settings(data: dict[str, Any]) -> bool:
    """写回设置；成功返回 True。"""
    path = settings_file()
    try:
        ensure_dir(path.parent)
        with path.open("w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        return True
    except OSError:
        return False
