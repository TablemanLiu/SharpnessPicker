# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 运行与开发

```bash
# 安装依赖
pip install opencv-python numpy rawpy pillow exifread customtkinter

# 运行程序
python picker.py

# 打包成独立 EXE
pip install pyinstaller
pyinstaller --onefile --windowed --name SharpnessPicker picker.py
```

打包后的 EXE 在 `dist/SharpnessPicker.exe`，可直接双击运行，无需 Python 环境。

### 打包注意事项
- `--onefile` 生成单个 EXE，首次启动稍慢（自解压）
- `--windowed` 禁止控制台窗口（纯 GUI 模式）
- 如需自定义图标：`--icon=icon.ico`
- 打包前确认所有依赖已安装，PyInstaller 会自动收集
- 如果打包后运行报错，尝试加 `--collect-all customtkinter`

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
- `generate_html_report()` — 生成 HTML 报告
- `keep_sharpest_only()` — 将除第一名外的照片移动到 `待删除` 文件夹

### ModernGUI（CustomTkinter 界面层）
- 基于 CustomTkinter，使用 MongoDB 设计系统色彩（绿色主色调 #00ed64）
- 按钮选择照片文件 → 后台线程处理 + 进度条 → 完成后弹出 HTML 报告
- 不支持拖拽（装饰性拖拽区仅作视觉提示）

## 关键依赖

| 库 | 用途 |
|---|---|
| opencv-python | 图像读取、Laplacian 计算、resize |
| numpy | 数组操作 |
| rawpy | RAW 文件解码（ARW/CR2/NEF/RAF/DNG） |
| pillow | 图片预览备用 |
| exifread | EXIF 解析，读取索尼对焦点（Tag 0x202A） |
| customtkinter | 现代化 GUI（基于 tkinter 的扩展） |
| pyinstaller | 打包 EXE（开发依赖） |

## 常见修改点

- **界面样式** — `ModernGUI.create_widgets()`，使用 CustomTkinter 组件
- **MongoDB 色彩** — `ModernGUI` 类开头的颜色常量（GREEN, INK, BG 等）
- **清晰度算法** — `RawSharpnessPicker.calculate_sharpness()`
- **报告模板** — `RawSharpnessPicker.generate_html_report()` 中的 HTML 字符串
- **新相机对焦点支持** — `RawSharpnessPicker._try_read_focus_point()` 添加新品牌的 EXIF 标签解析
- **网格采样参数** — `RawSharpnessPicker._grid_search_sharpest()` 的 grid_step 和 sample_size
