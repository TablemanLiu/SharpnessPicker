"""Windows 回收站操作（SHFileOperationW）。仅 Windows 可用，其余平台返回 False。"""

from __future__ import annotations

import ctypes
from ctypes import wintypes

from ..core.logging import get_logger

log = get_logger(__name__)

class _SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("wFunc", wintypes.UINT),
        ("pFrom", wintypes.LPCWSTR),
        ("pTo", wintypes.LPCWSTR),
        ("fFlags", wintypes.USHORT),
        ("fAnyOperationsAborted", wintypes.BOOL),
        ("hNameMappings", wintypes.LPVOID),
        ("lpszProgressTitle", wintypes.LPCWSTR),
    ]

def restore_from_recycle_bin(file_path: str) -> bool:
    """从回收站还原文件到原位置, 成功返回 True"""
    import ctypes

    FO_RESTORE = 6
    FOF_NOCONFIRMATION = 0x10
    FOF_SILENT = 0x4
    FOF_NOERRORUI = 0x400
    buf = ctypes.create_unicode_buffer(file_path + '\0')
    op = _SHFILEOPSTRUCTW()
    op.wFunc = FO_RESTORE
    op.pFrom = ctypes.cast(buf, wintypes.LPCWSTR)
    op.fFlags = FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
    return ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) == 0

def move_to_recycle_bin(file_path: str) -> bool:
    """将文件移动到 Windows 回收站, 成功返回 True"""
    import ctypes

    FO_DELETE = 3
    FOF_ALLOWUNDO = 0x40
    FOF_NOCONFIRMATION = 0x10
    FOF_SILENT = 0x4
    FOF_NOERRORUI = 0x400

    buf = ctypes.create_unicode_buffer(file_path + '\0')
    op = _SHFILEOPSTRUCTW()
    op.wFunc = FO_DELETE
    op.pFrom = ctypes.cast(buf, wintypes.LPCWSTR)
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
    return ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) == 0
