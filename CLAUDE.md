# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 运行与开发

```bash
# 安装依赖
pip install numpy rawpy pillow PySide6 PySide6-Fluent-Widgets

# 运行程序（主版本）
python picker_new.py

# 旧版（CustomTkinter，不再维护）
python picker.py

# 打包成独立 EXE
pip install pyinstaller
pyinstaller --onefile --windowed --name SharpnessPicker ^
  --collect-all qfluentwidgets ^
  --collect-all rawpy ^
  --add-data "icon.png;." ^
  --add-data "audio;audio" ^
  --icon icon.ico ^
  picker_new.py
```

打包后的 EXE 在 `dist/SharpnessPicker.exe`。EXE 体积约 **80-120 MB**（PySide6 占主要体积）。

### 打包注意事项
- `--onefile` 生成单个 EXE，首次启动稍慢（自解压）
- `--windowed` 禁止控制台窗口（纯 GUI 模式）
- `--icon=icon.ico` 设置 EXE 图标（需先从 icon.png 转换）
- `--collect-all qfluentwidgets` 确保 Fluent 主题资源打包完整
- `--add-data "audio;audio"` 打包自定义通知音效目录
- **ExifTool**：不是 Python 包，需单独下载 `exiftool.exe` 放到 EXE 同目录，或在系统 PATH 中。程序会自动搜索 PATH → 常见安装路径。找不到则回退到网格采样

## 项目概述

Windows 桌面工具，从同一场景拍摄的多张照片中自动挑选最清晰的一张。核心思路：通过 ExifTool 读取索尼 MakerNote 对焦点 → 裁剪对焦点周围 600×600px 区域 → Laplacian 方差评分 → 排名输出。每张图独立使用自己的对焦点。

## 代码架构

主文件 `picker_new.py`（~1800 行），基于 PySide6 + qfluentwidgets（Windows 11 Fluent Design）。

### RawSharpnessPicker（核心算法层）
- `_exiftool_focus()` — 通过 ExifTool 读取索尼 MakerNote 对焦点坐标
- `_grid_search_sharpest()` — 网格采样法（步长400, 样本150px）搜索最清晰区域（EXIF 读取失败的兜底）
- `extract_focus_region()` — 裁剪对焦点周围正方形区域
- `calculate_sharpness()` — Laplacian 方差计算（手写 3×3 numpy 核，带噪声阈值过滤）
- `process_files()` — ThreadPoolExecutor 批量处理，每张图独立读取对焦点
- `keep_sharpest_only()` — 将除第一名外的照片移走（支持待删除文件夹 / 回收站 / 自定义路径三种模式）

### GUI 层
- `MainWindow(MSFluentWindow)` — Qt 导航壳：Dashboard、全部历史、排名页、设置、帮助
- `DashboardPage` — 文件选择（按钮 + 拖拽）、裁切滑块、手动/自动对焦开关、进度条
- `AllBatchesPage` — 批次历史网格，Ctrl+滚轮调大小，按钮：全部仅保留最清晰 / 清除历史
- `RankingPage` — 可拖拽排序的 RankingCard 网格，Ctrl+滚轮调列数（全局共享）
- `RankingCard(CardWidget)` — 单张结果卡片：排名徽章、裁剪缩略图、文件名、清晰度分数、右键菜单
- `FullPreviewDialog` — 全尺寸预览：滚轮缩放、拖拽平移、整图/裁切按钮
- `ManualSelectDialog` — 手动框选对焦区域
- `ProcessWorker(QThread)` — 后台处理线程，信号：progress / finished / error
- `BatchInfo` / `BatchManager` — 批次状态管理与 JSON 持久化

## 关键依赖

| 库 | 用途 |
|---|---|
| PySide6 | Qt6 Python 绑定 |
| qfluentwidgets | Fluent Design 组件库 |
| numpy | Laplacian 清晰度计算（手写 3×3 核） |
| pillow | 图片加载/缩放/缩略图 |
| rawpy | RAW 文件解码（ARW/CR2/NEF/RAF/DNG），可选 |
| ExifTool（外部 .exe） | 索尼 MakerNote 对焦点解析（可选，找不到则用网格采样兜底） |
| pyinstaller | 打包 EXE（开发依赖） |

## 持久化文件

| 文件 | 内容 |
|---|---|
| `settings.json` | 主题、裁切尺寸、手动对焦、跳转、并发数、输出模式、通知、清理策略 |
| `batches.json` | 批次元数据 + base64 缩略图（最多保留 30 个批次） |

## 完成前必做

- **语法检查**：每次修改后运行 `python -c "import py_compile; py_compile.compile('picker_new.py', doraise=True)"`
- **导入检查**：确认 import 语句覆盖所有使用的符号
- **实际运行**：修改 GUI 代码后必须 `python picker_new.py` 实测
- **不要声称完成**：除非已验证语法通过 + 无遗漏的 import 或变量引用
