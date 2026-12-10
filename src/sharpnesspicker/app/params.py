"""一次处理作业的参数集合。

原来是到处传 dict 字面量（键名靠记忆、拼错要到运行时才炸）。这里改成 frozen
dataclass：字段有名字、有类型、有默认值，跨线程传递时天然不可变。
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

from ..core.constants import DEFAULT_CROP_SIZE, DEFAULT_ISO_THRESHOLD

DETECT_MANUAL = 0        # 手动框选对焦区域
DETECT_FULL_IMAGE = 1    # 整图清晰度（无对焦点时兜底）


@dataclass(frozen=True, slots=True)
class ProcessingParams:
    """一次批处理作业的全部输入参数。"""

    crop_size: int = DEFAULT_CROP_SIZE
    manual_center: tuple[int, int] | None = None
    detect_mode: int = DETECT_MANUAL
    use_exif: bool = True
    denoise_mode: int = 0
    denoise_strength: int = 5
    iso_auto: bool = False
    iso_threshold: int = DEFAULT_ISO_THRESHOLD
    # 运行期才有值：前置作业算出的参考区域与 EXIF 缓存，不参与持久化
    align_ref: Any = field(default=None, repr=False)
    align_ref_path: str | None = None
    et_cache: dict | None = field(default=None, repr=False)

    # ── 派生 ──────────────────────────────────────────────
    def overridden(self, **changes) -> ProcessingParams:
        """复制一份并替换若干字段（不可变，线程间共享安全）。"""
        return replace(self, **changes)

    def without_alignment(self) -> ProcessingParams:
        """参考图自身不参与偏移校正。"""
        if self.align_ref is None:
            return self
        return replace(self, align_ref=None)

    def to_dict(self) -> dict[str, Any]:
        """仅导出可持久化 / 可日志的字段。

        显式列举而不是 asdict()：后者会深拷贝 align_ref 指向的大图像数组。
        """
        return {
            "crop_size": self.crop_size,
            "manual_center": self.manual_center,
            "detect_mode": self.detect_mode,
            "use_exif": self.use_exif,
            "denoise_mode": self.denoise_mode,
            "denoise_strength": self.denoise_strength,
            "iso_auto": self.iso_auto,
            "iso_threshold": self.iso_threshold,
            "align_ref_path": self.align_ref_path,
        }

    # ── 兼容 ──────────────────────────────────────────────
    @classmethod
    def from_mapping(cls, mapping: dict[str, Any] | ProcessingParams) -> ProcessingParams:
        """把旧的 dict 参数转成 ProcessingParams（多余的键忽略）。"""
        if isinstance(mapping, ProcessingParams):
            return mapping
        known = {f.name for f in cls.__dataclass_fields__.values()}
        clean = {k: v for k, v in (mapping or {}).items() if k in known}
        if clean.get("manual_center") is not None:
            clean["manual_center"] = tuple(clean["manual_center"])
        return cls(**clean)
