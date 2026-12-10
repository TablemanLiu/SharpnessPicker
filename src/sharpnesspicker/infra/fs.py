"""文件移动：把非最佳照片挪到「待删除」目录 / 回收站 / 自定义目录。"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from ..core.logging import get_logger
from .recycle import move_to_recycle_bin

log = get_logger(__name__)

TRASH_DIR_NAME = "待删除"

OUTPUT_TRASH_DIR = 0   # 移到原图旁边的「待删除」文件夹
OUTPUT_RECYCLE = 1     # 移到 Windows 回收站
OUTPUT_CUSTOM = 2      # 移到用户指定目录


def move_kept_out(results: list[dict], output_mode: int = OUTPUT_TRASH_DIR,
                  custom_path: str | None = None, keep_n: int = 1) -> tuple[int, list[tuple[str, str]]]:
    """保留前 keep_n 张，其余按 output_mode 移走。

    返回 (移动数量, [(原始路径, 目标路径)])；回收站模式下目标路径等于原始路径。
    """
    if not results or keep_n < 1:
        return 0, []
    keep_n = min(keep_n, len(results))
    best_path = results[0]["path"]
    moved: list[tuple[str, str]] = []

    if output_mode == OUTPUT_CUSTOM and custom_path:
        os.makedirs(custom_path, exist_ok=True)

    for result in results[keep_n:]:
        src = result["path"]
        if not os.path.exists(src):
            continue
        try:
            if output_mode == OUTPUT_RECYCLE:
                if move_to_recycle_bin(src):
                    moved.append((src, src))
                else:
                    log.warning("移入回收站失败: %s", src)
            elif output_mode == OUTPUT_CUSTOM and custom_path:
                dst = os.path.join(custom_path, result["name"])
                if os.path.exists(dst):
                    stem, ext = os.path.splitext(result["name"])
                    dst = os.path.join(custom_path, f"{stem}_1{ext}")
                shutil.move(src, dst)
                moved.append((src, dst))
            else:
                trash_dir = Path(best_path).parent / TRASH_DIR_NAME
                trash_dir.mkdir(exist_ok=True)
                if os.path.dirname(src) != os.path.dirname(best_path):
                    sub = trash_dir / Path(src).parent.name
                    sub.mkdir(exist_ok=True)
                    dst = str(sub / result["name"])
                else:
                    dst = str(trash_dir / result["name"])
                shutil.move(src, dst)
                moved.append((src, dst))
        except OSError:
            log.warning("移动失败，已跳过: %s", src, exc_info=True)

    return len(moved), moved
