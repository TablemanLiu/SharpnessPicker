# SharpnessPicker 项目状态

## 路径
- 代码：`D:\ProgramData\Github\SharpnessPicker\picker.py`
- 测试文件：`test/DSC08511-08516.ARW`（6张，两组焦点）
- ExifTool：`C:\Users\WarpSpeed10\AppData\Local\Programs\ExifTool\ExifTool.exe`
- Git：`D:\ProgramData\Github\SharpnessPicker\.git`（GitHub Desktop 管理）

## 已完成

### 核心算法
- ExifTool FocusLocation 读取对焦点（Tag 0x202A/0x2037 不可靠，FocusLocation 可靠）
- 降噪：全图 bilateralFilter(d=5, sigma=20) → 网格采样找焦点 → 裁剪 → 灰度 Laplacian 评分
- 单次 RAW 解码：`_load_rgb(image_path, as_bgr=False)` 复用
- ExifTool 一次调用合并：`_run_exiftool()` → `_exiftool_focus(et_data=)` + `_exiftool_meta(et_data=)`
- 并行处理：`ThreadPoolExecutor(max_workers=4)`
- RGB 缓存：`_rgb_cache` 供预览复用
- 死代码已清理：`_get_focus_point`、`_load_full_image` 已删除
- `calculate_sharpness` 已去多余 bilateralFilter

### 交互
- 裁切尺寸滑条 50-2000，默认 400
- 手动框选：Canvas 全图选择器 → 拖拽正方形，返回 `(cx, cy, side)` 覆盖裁切尺寸
- 取消处理按钮
- DND 拖拽在 drop_frame（tk.Frame 撑满 drop 区）
- 居中主界面布局：`center.place(relx=0.5, rely=0.5, anchor="center", relwidth=0.8)`

### 预览
- 全图预览：tkinter Canvas → 可见区域渲染 → 缩放拖拽
- 焦点绿色标记 + 裁切框
- `[整图]` `[裁切处]` 快捷缩放按钮
- 预览复用缓存 RGB

### 深色模式
- BG_DARK=#121214, CARD_DARK=#1a1a1e, BORDER_DARK=#2a2a2e
- GREEN=#00ed64 绿色点缀

## 已知未修问题

### 报告缩略图布局（最新 bug）
`show_report_view` 中 `px = (root.winfo_width() - 100) // 3`，但用户说"空隙太多，图片太小"。怀疑 `root.winfo_width()` 在全屏时返回的不是实际物理宽度。需要验证。

### 报告缩略图非正方形
改用 `tk.Label` + `PIL.ImageTk.PhotoImage` 后用户反馈仍有裁切。怀疑 `_region_to_ctk` 或 `extract_focus_region` 返回的非正方形。

### Ctrl+滚轮在报告界面失效
`scroll.bind("<MouseWheel>", on_scroll, add="+")` 中 `event.state & 0x4` 可能不匹配。

### DND 拖拽区域
只有 drop_frame 区域能拖入，视觉框外不行。用户希望整窗口都是投放区。

### 手动框选正方形边缘
碰到边时可能变形为长方形。

## 架构

### RawSharpnessPicker
- `_run_exiftool(path)` → JSON dict
- `_exiftool_focus(path, et_data)` → (x,y) or None
- `_exiftool_meta(path, et_data)` → dict{FocusLocation,FocusFrameSize}
- `_load_rgb(path, as_bgr=False)` → RGB/BGR array
- `_grid_search_sharpest(path, rgb=None)` → (x,y)
- `extract_focus_region(path, focus_point, size, rgb=None)` → region array
- `calculate_sharpness(region)` → float
- `_process_one(path, manual_center, crop_size)` → result dict
- `process_files(paths, progress_callback, manual_center, cancel_flag, crop_size)` → sorted results

### ModernGUI
- `create_widgets()` - 主界面 + 报告界面 + 进度/状态栏
- `show_report_view(results)` - 填充报告视图
- `_open_full_image(path, focus_point, crop_size)` - Canvas 全图预览
- `_select_region_manually(path)` - 框选窗口 → (cx,cy,side)
- `process_files(paths)` - 触发处理 + 线程管理

## 依赖
```
opencv-python numpy rawpy pillow exifread customtkinter
tkinterdnd2 (含 tkdnd DLL)
PIL (pillow)
```

## 打包计划（待办，见 DISTRIBUTION.md）
- `--onedir` 便携版
- ExifTool 路径自动发现（当前硬编码）
- GitHub Actions 构建发布
- 应用内更新检查（只需换 picker.py）
