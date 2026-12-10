# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 运行与开发

```bash
# 安装（含开发依赖）
pip install -e ".[dev]"

# 首次运行前拉取 ExifTool（35MB，不入 git）
python scripts/fetch_exiftool.py

# 运行
python -m sharpnesspicker        # 或：python main.py
sharpnesspicker                  # pip 安装后的 GUI 入口

# 质量检查
ruff check src
mypy                             # 配置在 pyproject.toml
pytest
python scripts/smoke_test.py     # 离屏构建主窗口，验证导入与启动链路

# 打包
pyinstaller SharpnessPicker.spec
```

打包产物：`dist/SharpnessPicker.exe`，约 115 MB。spec 的 `Analysis` 指向 `main.py`，
并通过 `pathex=['src']` 解析包路径。

## 项目概述

Windows 桌面工具，从同一场景拍摄的多张照片中自动挑选最清晰的一张。
流程：ExifTool 读对焦点 → 裁切对焦点周围 600×600 → Tenengrad（Sobel 梯度能量）评分 → 排名。

注意：早期 README/文档写的「Laplacian 方差」与实现不符，实现是 Sobel 梯度平方和。

## 目录结构

```
src/sharpnesspicker/
├── __main__.py          入口：日志 → 数据迁移 → QApplication → 快捷键 → 自动保存
├── core/                无业务依赖的基础设施
│   ├── paths.py         app/data/logs 路径（frozen 与源码两种模式）
│   ├── settings.py      settings.json 读写
│   ├── logging.py       滚动日志 + sys/threading excepthook
│   └── constants.py     裁切尺寸、ISO 阈值、并发上限、pHash 参数
├── domain/              纯算法，禁止 import PyQt5（可脱离 GUI 单测）
│   ├── scoring.py       Tenengrad 评分 / 整图评分
│   ├── regions.py       对焦点裁切、中心正方形
│   ├── denoise.py       双边 / 导向 / 小波 / NLM
│   ├── align.py         模板匹配偏移校正
│   ├── focus.py         Sony/Canon/Nikon/Olympus 焦点换算 + 元数据筛选
│   └── grouping.py      pHash 与汉明距离
├── infra/               外部依赖的适配层
│   ├── exiftool.py      可执行文件定位、常驻会话（惰性启动）、批量读取
│   ├── imageio.py       RAW/PIL 解码、base64 缩略图、内存缩略图缓存
│   ├── recycle.py       SHFileOperationW 回收站
│   ├── fs.py            移出非最佳照片（待删除目录/回收站/自定义）
│   ├── storage.py       批次持久化 + 旧格式迁移
│   ├── memory.py        可用内存查询
│   └── qt_image.py      numpy → QPixmap
├── app/                 用例编排
│   ├── params.py        ProcessingParams：一次作业的全部参数（不可变）
│   ├── pipeline.py      RawSharpnessPicker 门面 + 单张处理流程
│   ├── service.py       全局线程池、CancellationToken、前置作业
│   ├── batching.py      BatchInfo / BatchManager（Qt 信号桥）
│   ├── workers.py       PhashWorker
│   └── grouping.py      phash(path) 组合层
└── ui/                  Qt 界面
    ├── main_window.py   MainWindow（导航壳 + 批次编排）
    ├── dashboard.py / ranking.py / batches_page.py
    ├── preview_dialog.py / manual_dialog.py
    ├── preview_cache.py 全分辨率图片缓存 + 预热线程
    ├── app_settings.py  界面状态 ↔ JSON 的唯一映射（collect/apply）
    ├── theme.py         高 DPI、字体缩放、滚动条样式、图标
    └── notify.py        InfoBar 通知
```

依赖方向只允许自上而下：`ui → app → domain / infra → core`。
`domain/` 里出现 `from PyQt5` 就是设计事故（CI 靠单测能否离屏运行来间接约束）。

界面控件 → 处理参数只在 `MainWindow._params_from_ui()` 一处发生，返回
`app.params.ProcessingParams`（frozen dataclass）。新增设置项时改这一处 +
`BatchInfo.start` 的调用即可，不要在各方法里重新读控件拼 dict。

## 关键设计

- **ProcessingService**：全局唯一线程池，单批/文件夹扫描/追加/重新框选全部以文件级作业提交；
  `CancellationToken` 贯穿 EXIF→解码→对齐→降噪边界，取消是毫秒级协作式（不 terminate）。
- **前置作业（primer）**：`build_align_primer()` 批量读整组 EXIF 并预计算偏移校正参考区域，
  完成后自动提交组内其余文件，替代旧版两段式线程池。
- **内存自适应**：`DynamicSemaphore` 按「可用内存 ÷ 解码预算」动态调整解码许可，
  在提交/取任务时事件驱动刷新，无常驻监控线程。
- **批次持久化**：`data/batches/index.json` + 每批一个 `b_<id>.json`；定时保存只写脏批次。
- **日志**：`data/logs/app.log`（3×1MB 滚动）。窗口化 EXE 没有控制台，排查问题先看这里。

## 持久化文件

| 文件 | 内容 |
| --- | --- |
| `data/settings.json` | 主题、裁切尺寸、并发数、输出模式、降噪、通知、清理策略 |
| `data/batches/index.json` | 批次索引（含 base64 缩略图），最多 30 个 |
| `data/batches/b_<id>.json` | 各批次完整结果，按需加载 |
| `data/logs/app.log` | 运行日志 |

## 完成前必做

- `ruff check src` 通过（含导入顺序与 F401）
- `mypy` 通过（core/domain/infra 要求完整标注）
- `pytest` 通过（含端到端 `tests/test_pipeline.py`）
- 改了 UI 就 `python scripts/smoke_test.py`；改完窗口相关代码建议再真机 `python -m sharpnesspicker` 跑一次
- 不要声称完成，除非上面三项都验证过
