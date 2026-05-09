# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 运行与开发

```bash
# 安装依赖（已移除 opencv，用 pillow+numpy 替代）
pip install numpy rawpy pillow exifread customtkinter tkinterdnd2

# 运行程序
python picker.py

# 打包成独立 EXE（需 ExifTool 在 PATH 或放在 EXE 同目录）
pip install pyinstaller
pyinstaller --onefile --windowed --name SharpnessPicker picker.py
```

打包后的 EXE 在 `dist/SharpnessPicker.exe`。EXE 体积约 **35-50 MB**（对比原来 120-150 MB）。

### 打包注意事项
- `--onefile` 生成单个 EXE，首次启动稍慢（自解压）
- `--windowed` 禁止控制台窗口（纯 GUI 模式）
- 如需自定义图标：`--icon=icon.ico`
- `--collect-all customtkinter` 和 `--collect-all rawpy` 可解决打包后运行报错
- **ExifTool**：不是 Python 包，需单独下载 `exiftool.exe` 放到 EXE 同目录，或在系统 PATH 中。程序会自动搜索 PATH → 常见安装路径。找不到则回退到网格采样

## 项目概述

Windows 桌面工具，从同一场景拍摄的多张照片中自动挑选最清晰的一张。核心思路：读取 EXIF 对焦点（索尼 Tag 0x202A）→ 提取 400×400 区域 → Laplacian 方差评分 → 排序输出 HTML 报告。每张图独立使用自己的对焦点。

## 代码架构

整个项目为**单文件** `picker.py`，包含两个类：

### RawSharpnessPicker（核心算法层）
- `_get_focus_point()` — 获取对焦点：优先 exifread 读取索尼 Tag 0x202A，失败则网格采样
- `_try_read_focus_point()` — 用 exifread 解析索尼 MakerNote 获取真实对焦点坐标
- `_grid_search_sharpest()` — 网格采样法（步长400, 样本150px）搜索最清晰区域（EXIF 读取失败的兜底）
- `extract_focus_region()` — 裁剪对焦点周围 400×400px 区域
- `calculate_sharpness()` — Laplacian 方差计算，值越大越清晰
- `process_files()` — 批量处理，每张图独立读取对焦点，裁剪同尺寸区域评分排序
- `keep_sharpest_only()` — 将除第一名外的照片移动到 `待删除` 文件夹

### ModernGUI（CustomTkinter 界面层）
- 基于 CustomTkinter，使用 MongoDB 设计系统色彩（绿色主色调 #00ed64）
- 按钮选择照片文件 → 后台线程处理 + 进度条 → 完成后在内置视图中展示排名
- `show_report_view()` — 内置排名视图，用 CustomTkinter 组件渲染网格，支持 Ctrl+滚轮缩放和窗口自适应
- 支持拖拽照片到窗口

## 关键依赖

| 库 | 用途 |
|---|---|
| pillow | 图像读取（替代了 opencv imread） |
| numpy | 数组操作、Laplacian 方差计算（手写 3×3 核，替代了 opencv Laplacian） |
| rawpy | RAW 文件解码（ARW/CR2/NEF/RAF/DNG），可选 |
| exifread | EXIF 解析，读取索尼对焦点 |
| customtkinter | 现代化 GUI（基于 tkinter 的扩展） |
| tkinterdnd2 | 拖拽文件到窗口 |
| ExifTool（外部 .exe） | 索尼 MakerNote 对焦点解析（可选，找不到则用网格采样兜底） |
| pyinstaller | 打包 EXE（开发依赖） |

## 完成前必做

- **语法检查**：每次修改 `picker.py` 后必须运行 `python -c "import py_compile; py_compile.compile('picker.py', doraise=True)"` 确认无语法错误
- **导入检查**：如果用到了原有方法里的局部 import（如 `import PIL.ImageTk as PILImageTk`），重写时不能遗漏
- **实际运行**：修改 GUI 代码后应提醒用户实际运行 `python picker.py` 测试，而不是只看代码
- **不要声称完成**：除非已验证语法通过 + 无遗漏的 import 或变量引用

## 常见修改点

- **界面样式** — `ModernGUI.create_widgets()`，使用 CustomTkinter 组件
- **MongoDB 色彩** — `ModernGUI` 类开头的颜色常量（GREEN, INK, BG 等）
- **清晰度算法** — `RawSharpnessPicker.calculate_sharpness()`（numpy 手写 Laplacian 3×3 核，非 OpenCV）
- **GUI 内置排名视图** — `ModernGUI.show_report_view()` 用 CustomTkinter 在窗口内渲染排名网格（Ctrl+滚轮缩放）。**这是用户实际看到的排名界面。**
- **新相机对焦点支持** — `RawSharpnessPicker._try_read_focus_point()` 添加新品牌的 EXIF 标签解析
- **网格采样参数** — `RawSharpnessPicker._grid_search_sharpest()` 的 grid_step 和 sample_size
