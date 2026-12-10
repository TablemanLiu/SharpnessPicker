"""集中登记的常量，避免 600 / 800 / 10 这类数字散落在各处。"""

from __future__ import annotations

# 支持解码的 RAW 后缀（rawpy 缺失时自动降级为 PIL）
RAW_EXTENSIONS: frozenset[str] = frozenset(
    {".arw", ".raf", ".cr2", ".cr3", ".nef", ".dng"}
)

# 裁切区域边长（像素），也是「对焦点周围多大范围」的默认值
DEFAULT_CROP_SIZE = 600

# ISO 自适应降噪的默认阈值：低于该 ISO 视为不需要降噪
DEFAULT_ISO_THRESHOLD = 800

# 处理并发数上限
MAX_CONCURRENCY = 64
DEFAULT_CONCURRENCY = 8

# 每份解码许可的内存预算（MB），用于按可用内存做比例准入
DECODE_BUDGET_MB = 350

# pHash 分组：汉明距离阈值与单组上限
PHASH_THRESHOLD = 10
PHASH_MAX_GROUP = 30

# 偏移校正：模板匹配的可信度下限，低于此值沿用原始对焦点
ALIGN_MIN_CONFIDENCE = 0.25
ALIGN_MAX_SIDE = 2000

# 界面：批次历史保留上限、缩略图尺寸
MAX_BATCHES = 30
THUMB_SIZE = 100
DISK_THUMB_SIZE = 300
