# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 运行与开发

```bash
# 安装依赖
pip install numpy rawpy pillow PyQt5 PyQt-Fluent-Widgets

# 运行程序（主版本）
python picker_main.py

# 旧版（CustomTkinter，不再维护）
python picker.py

# 快速打包（首次需运行完整命令生成本地 spec 文件）
pyinstaller SharpnessPicker.spec

# 完整打包命令（首次或修改 spec 后）
pip install pyinstaller
pyinstaller --onefile --windowed --name SharpnessPicker ^
  --collect-all qfluentwidgets ^
  --collect-all rawpy ^
  --exclude-module scipy ^
  --exclude-module matplotlib ^
  --strip ^
  --add-data "icon;icon" ^
  --add-data "audio;audio" ^
  --add-data "exiftool-13.58_64;exiftool-13.58_64" ^
  --icon icon\SharpnessPicker.ico ^
  picker_main.py
```

打包后的 EXE 在 `dist\SharpnessPicker.exe`，体积约 **68 MB**。

### EXE 内含文件清单

打包进 `SharpnessPicker.exe` 内部（自解压）：
| 类别           | 内容                                                                   |
| -------------- | ---------------------------------------------------------------------- |
| Python 运行时  | python313.dll, 标准库 (base_library.zip)                               |
| PyQt5          | Qt5Core, Qt5Gui, Qt5Widgets, Qt5Multimedia, Qt5Network, Qt5Svg, Qt5Xml |
| qfluentwidgets | Fluent 主题资源、图标、组件                                            |
| 图像处理       | numpy, pillow, rawpy (`_rawpy.pyd`, 各相机模板), opencv-python-headless |
| 资源文件       | `icon.png`, `audio/` 目录下的通知音效                                  |

**打包时被排除的大型无关库**：scipy（15MB）、matplotlib（15MB）— 本项目不需要它们。

### ExifTool 处理方式

整个 `exiftool-13.58_64/` 文件夹通过 `--add-data "exiftool-13.58_64;exiftool-13.58_64"` 打包进 EXE，
运行时 PyInstaller 自解压到临时目录，`_find_exiftool()` 自动在临时目录下搜索 `exiftool(-k).exe`。

### 打包注意事项
- `--onefile` 生成单个 EXE，首次启动稍慢（自解压）
- `--windowed` 禁止控制台窗口（纯 GUI 模式），子进程（exiftool）加 `CREATE_NO_WINDOW` 也不闪现黑框
- `--collect-all qfluentwidgets` 确保 Fluent 主题资源打包完整
- `--add-data "audio;audio"` 打包自定义通知音效目录
- `--add-data "exiftool-13.58_64;exiftool-13.58_64"` 打包 ExifTool 完整文件夹
- `--strip` 去除调试符号可缩小体积 ~5%
- `--exclude-module scipy matplotlib` 排除无关大型库可减体积 ~50%

## 项目概述

Windows 桌面工具，从同一场景拍摄的多张照片中自动挑选最清晰的一张。核心思路：通过 ExifTool 读取索尼 MakerNote 对焦点 → 裁剪对焦点周围 600×600px 区域 → Laplacian 方差评分 → 排名输出。每张图独立使用自己的对焦点。

## 代码架构

主文件 `picker_main.py`（~2100 行），基于 PyQt5 + PyQt-Fluent-Widgets（Windows 11 Fluent Design）。

### RawSharpnessPicker（核心算法层）
- `_exiftool_focus()` — 通过 ExifTool 读取索尼 MakerNote 对焦点坐标
- `_full_image_sharpness()` — 全图 Laplacian 方差（整图清晰度模式的兜底）
- `extract_focus_region()` — 裁剪对焦点周围正方形区域
- `calculate_sharpness()` — Laplacian 方差计算（手写 3×3 numpy 核，带噪声阈值过滤）
- `process_files()` — 同步兼容入口，内部委托给全局 ProcessingService
- `keep_sharpest_only()` — 将除第一名外的照片移走（支持待删除文件夹 / 回收站 / 自定义路径三种模式）

### ProcessingService（统一调度层，picker_service.py）
- 全局唯一线程池：单批 / 文件夹扫描 / 追加照片 / 重新框选全部以文件级作业提交至此
- `CancellationToken` — 贯穿 EXIF→解码→对齐→降噪各阶段边界，毫秒级协作取消（无 terminate）
- `build_align_primer()` — 前置作业：批量读整组 EXIF + 预计算偏移校正参考区域（单一实现）
- `ExifToolSession`（core 层）— `-stay_open` 常驻进程，stdin 流式查询；崩溃自愈、缺失时退回一次性子进程
- 内存自适应事件驱动：提交/取任务时按比例准入（`_DECODE_BUDGET_MB` 每许可内存预算）刷新解码许可，无常驻监控线程

### GUI 层
- `MainWindow(MSFluentWindow)` — Qt 导航壳：Dashboard、全部历史、排名页、设置、帮助
- `DashboardPage` — 文件选择（按钮 + 拖拽）、裁切滑块、手动/自动对焦开关、进度条
- `AllBatchesPage` — 批次历史网格，Ctrl+滚轮调大小，按钮：全部仅保留最清晰 / 清除历史
- `RankingPage` — 可拖拽排序的 RankingCard 网格；处理中逐卡增量上屏（`add_result_card`）
- `RankingCard(CardWidget)` — 单张结果卡片：排名徽章、裁剪缩略图、文件名、清晰度分数、右键菜单
- `FullPreviewDialog` — 全尺寸预览：滚轮缩放、拖拽平移、整图/裁切按钮
- `ManualSelectDialog` — 手动框选对焦区域
- `_BatchSignals(QObject)` — 批次信号桥：工作线程回调 → GUI 线程排队信号（models 层）
- `PhashWorker(QThread)` — pHash 分组 + EXIF 时间排序（信号 groupsReady/progress/error）
- `BatchInfo` / `BatchManager` — 批次状态管理与 JSON 持久化

## 关键依赖

| 库                    | 用途                                                      |
| --------------------- | --------------------------------------------------------- |
| PyQt5                 | Qt5 Python 绑定（PyQt-Fluent-Widgets）                    |
| qfluentwidgets        | Fluent Design 组件库                                      |
| numpy                 | Laplacian 清晰度计算（手写 3×3 核）                       |
| pillow                | 图片加载/缩放/缩略图                                      |
| rawpy                 | RAW 文件解码（ARW/CR2/NEF/RAF/DNG），可选                 |
| ExifTool（外部 .exe） | 索尼 MakerNote 对焦点解析（可选，找不到则用网格采样兜底） |
| pyinstaller           | 打包 EXE（开发依赖）                                      |

## 持久化文件

| 文件            | 内容                                                             |
| --------------- | ---------------------------------------------------------------- |
| `settings.json` | 主题、裁切尺寸、手动对焦、跳转、并发数、输出模式、通知、清理策略 |
| `batches.json`  | 批次元数据 + base64 缩略图（最多保留 30 个批次）                 |

## 完成前必做

- **语法检查**：每次修改后运行 `python -c "import py_compile; py_compile.compile('picker_main.py', doraise=True)"`
- **导入检查**：确认 import 语句覆盖所有使用的符号
- **实际运行**：修改 GUI 代码后必须 `python picker_main.py` 实测
- **不要声称完成**：除非已验证语法通过 + 无遗漏的 import 或变量引用
