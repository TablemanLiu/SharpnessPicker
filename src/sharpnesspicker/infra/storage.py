"""批次持久化：data/batches/index.json（索引）+ b_<id>.json（各批结果）。

设计要点：索引与结果分开存，结果按需加载，定时自动保存时只重写脏批次，
避免每 30 秒对所有照片重新做一次 JPEG 编码。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

from ..core.logging import get_logger
from ..core.paths import batches_dir, ensure_dir
from .imageio import base64_to_region, region_to_base64
from .qt_image import region_to_pixmap

if TYPE_CHECKING:  # 仅用于类型标注，避免 infra → app 的运行时依赖
    from ..app.batching import BatchInfo, BatchManager

log = get_logger(__name__)

INDEX_NAME = "index.json"
RESULT_PREFIX = "b_"
LEGACY_NAME = "batches.json"


# ── 迁移 ──────────────────────────────────────────────────────
def migrate_legacy_batches() -> bool:
    """把旧版单文件 batches.json 拆成「索引 + 每批一个文件」。

    原本在模块导入时执行（导入即有磁盘写入），现在由入口显式调用。
    返回是否发生了迁移。
    """
    data_dir = batches_dir().parent
    legacy = data_dir / LEGACY_NAME
    index_path = batches_dir() / INDEX_NAME
    if not legacy.is_file() or index_path.exists():
        return False
    try:
        old = json.loads(legacy.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        log.warning("旧 batches.json 无法解析，跳过迁移", exc_info=True)
        return False
    if not old:
        return False

    ensure_dir(batches_dir())
    index = []
    for batch in old:
        results = batch.get("results", [])
        try:
            (batches_dir() / f"{RESULT_PREFIX}{batch['id']}.json").write_text(
                json.dumps({"id": batch["id"], "results": results}, ensure_ascii=False),
                encoding="utf-8")
        except (OSError, KeyError):
            log.warning("迁移批次 %s 失败", batch.get("id"), exc_info=True)
        index.append({
            "id": batch["id"], "name": batch["name"], "files": batch["files"],
            "crop_size": batch.get("crop_size", 600),
            "manual_center": batch.get("manual_center"),
            "status": batch.get("status", "done"), "timestamp": batch.get("timestamp", 0),
            "error_msg": batch.get("error_msg", ""), "kept": batch.get("kept", False),
            "thumb": (results[0].get("thumb", "") if results else ""),
        })
    try:
        index_path.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
        legacy.unlink()
    except OSError:
        log.warning("写入迁移索引失败", exc_info=True)
        return False
    log.info("已迁移旧批次数据：%d 个批次", len(index))
    return True


# ── 写入 ──────────────────────────────────────────────────────
def _serialize_result(result: dict) -> dict:
    entry = {
        "path": result["path"], "name": result["name"],
        "focus_point": list(result["focus_point"]) if result.get("focus_point") else [0, 0],
        "sharpness": result.get("sharpness", 0),
        "crop_size": result.get("crop_size", 600),
        "exif_success": result.get("exif_success", False),
        "exif_info": result.get("exif_info", {}),
    }
    region = result.get("region")
    if region is not None:
        try:
            entry["thumb"] = region_to_base64(region)
        except (ValueError, OSError):
            log.warning("缩略图编码失败: %s", result.get("name"), exc_info=True)
    if result.get("full_thumb"):
        entry["full_thumb"] = result["full_thumb"]
    return entry


def save_batches(bm: "BatchManager", dirty_only: bool = False) -> None:
    """写入索引 + 各批次结果文件。

    dirty_only=True（定时自动保存）时只重新序列化有改动的批次：未改动的
    批次直接复用缓存的索引条目；结果未加载到内存的懒加载批次不会被强行载入。
    """
    bdir = ensure_dir(batches_dir())
    index: list[dict] = []

    for batch in bm.all_batches():
        filename = f"{RESULT_PREFIX}{batch.id}.json"
        entry = getattr(batch, "_idx_entry", None)

        if batch.results:
            stale = dirty_only and not getattr(batch, "_dirty", False) and entry is not None
            if not stale:
                results_data = [_serialize_result(r) for r in batch.results]
                try:
                    (bdir / filename).write_text(
                        json.dumps({"id": batch.id, "results": results_data}, ensure_ascii=False),
                        encoding="utf-8")
                except OSError:
                    log.warning("写入批次结果失败: %s", batch.id, exc_info=True)
                entry = {
                    "id": batch.id, "name": batch.name, "files": batch.files,
                    "crop_size": batch.crop_size,
                    "manual_center": list(batch.manual_center) if batch.manual_center else None,
                    "status": batch.status, "timestamp": batch.timestamp,
                    "error_msg": batch.error_msg, "kept": batch.kept,
                    "thumb": results_data[0].get("thumb", "") if results_data else "",
                    "champion": results_data[0].get("name", "") if results_data else "",
                }
                batch._idx_entry = entry
                batch._dirty = False
            assert entry is not None  # 上面的分支保证了这一点
            index.append(entry)
        elif entry is not None:
            # 结果尚未载入内存：磁盘文件已是最新，只同步状态字段
            if getattr(batch, "_dirty", False):
                entry.update({
                    "status": batch.status, "timestamp": batch.timestamp,
                    "error_msg": batch.error_msg, "kept": batch.kept,
                })
                batch._dirty = False
            index.append(entry)

    active = {f"{RESULT_PREFIX}{b.id}.json" for b in bm.all_batches()}
    try:
        for stale_file in bdir.iterdir():
            if stale_file.name.startswith(RESULT_PREFIX) and stale_file.name not in active:
                stale_file.unlink()
    except OSError:
        log.warning("清理过期批次文件失败", exc_info=True)

    try:
        (bdir / INDEX_NAME).write_text(
            json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        log.error("写入批次索引失败", exc_info=True)


# ── 读取 ──────────────────────────────────────────────────────
def load_batch_index() -> list[dict]:
    """读取索引（不含结果数据）。"""
    path = batches_dir() / INDEX_NAME
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
    except (OSError, ValueError):
        log.warning("读取批次索引失败", exc_info=True)
    return []


def load_batch_results(info: "BatchInfo") -> list[dict]:
    """从独立结果文件加载某个批次的完整结果（按需调用）。"""
    path = batches_dir() / f"{RESULT_PREFIX}{info.id}.json"
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        log.warning("读取批次结果失败: %s", info.id, exc_info=True)
        return info.results

    results: list[dict] = []
    for raw in data.get("results", []):
        region = base64_to_region(raw["thumb"]) if raw.get("thumb") else None
        entry = {
            "path": raw["path"], "name": raw["name"],
            "focus_point": tuple(raw["focus_point"]) if raw.get("focus_point") else (0, 0),
            "sharpness": raw.get("sharpness", 0),
            "crop_size": raw.get("crop_size", 600),
            "region": region, "exif_success": raw.get("exif_success", False),
            "exif_info": raw.get("exif_info", {}),
        }
        if raw.get("full_thumb"):
            entry["full_thumb"] = raw["full_thumb"]
        results.append(entry)

    info.results = results
    info.picker.results = results
    if results and results[0].get("region") is not None:
        info.thumbnail = region_to_pixmap(results[0]["region"], 100)
    return results
