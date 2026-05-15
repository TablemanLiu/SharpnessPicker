# SharpnessPicker

Windows 桌面工具，从同一场景拍摄的多张照片中自动挑选最清晰的一张。

通过 ExifTool 读取相机对焦点 → 裁切对焦点周围区域 → Laplacian 方差评分 → 排名输出。

## 功能

- **自动评分** — 基于 Laplacian 方差的清晰度算法，对每张照片独立评分排名
- **整图方差** — 直接对全图评分，无需对焦点，兼容任何相机
- **手动框选** — 处理前弹出框选界面，由你亲自指定对焦区域
- **强制不使用EXIF** — 可设置跳过 ExifTool，仅用所选检测模式
- **RAW 支持** — ARW / CR2 / NEF / RAF / DNG，通过 rawpy 解码
- **自动分组** — pHash 感知哈希 + 拍摄时间，自动将相似照片分到同一组
- **并发处理** — 多线程批量处理，可调并发数
- **批量管理** — 追加照片 / 合并组 / 移出此组 / 全部仅保留最清晰
- **可撤销** — 回收站模式支持一键还原，「仅保留最清晰」按钮可变为「撤销删除」
- **全尺寸预览** — 滚轮缩放、拖拽平移、整图/裁切切换
- **EXIF 参数显示** — 查看光圈、快门、ISO、焦距等拍摄信息
- **拖拽排序** — 手动调整排名，「仅保留最清晰」按此顺序执行
- **持久化** — 批次和缩略图自动保存，重启后恢复
- **Fluent Design** — Windows 11 风格界面，支持深色/浅色主题、云母效果

## 截图

（待补充）

## 系统要求

- Windows 10 / 11
- Python 3.10+
- [ExifTool](https://exiftool.org/)（可选，仅手动框选模式和EXIF信息显示时需要）

## 安装与运行

```bash
# 安装依赖
pip install numpy rawpy pillow PyQt5 PyQt-Fluent-Widgets

# 运行
python picker_main.py
```

## 快速使用

1. **拖入照片** — 将照片拖入窗口，或点击「选择照片文件」
2. **自动扫描** — 点击「自动扫描相似照片」选择文件夹，程序自动分组处理
3. **查看排名** — 结果按清晰度排列，第一名自动标记为冠军
4. **拖拽调整** — 如对排名不满意，拖拽卡片调整顺序
5. **保留最清晰** — 点击「仅保留最清晰」，其余照片自动移走
6. **撤销** — 执行后按钮变为「撤销删除」，点击即可还原

## 打包成独立 EXE

```powershell
pip install pyinstaller
pyinstaller --onefile --windowed --name SharpnessPicker ^
  --collect-all qfluentwidgets ^
  --collect-all rawpy ^
  --exclude-module scipy ^
  --exclude-module matplotlib ^
  --exclude-module cv2 ^
  --exclude-module PIL.ImageFilter ^
  --strip ^
  --add-data "icon;icon" ^
  --add-data "audio;audio" ^
  --icon icon\SharpnessPicker.ico ^
  picker_main.py
```

EXE 生成在 `dist\SharpnessPicker.exe`，体积约 68 MB。

> 如果使用 EXE 版本，需将 `exiftool.exe` 放在 EXE 同目录下，或下载 [ExifTool](https://exiftool.org/) 放入 `exiftool-13.58_64/` 子目录（打包时会自动包含）。

## 数据文件

程序启动后在 `data/` 目录下生成：

| 文件 | 说明 |
|------|------|
| `data/settings.json` | 主题、裁切尺寸、检测模式、并发数、输出模式、通知等设置 |
| `data/batches/index.json` | 批次索引（元数据、冠军缩略图） |
| `data/batches/b_*.json` | 各批次独立结果文件（排名、清晰度分数、EXIF 信息） |

## 支持格式

- JPEG (`.jpg`, `.jpeg`)
- PNG (`.png`)
- RAW: Sony ARW, Canon CR2/CR3, Nikon NEF, Fuji RAF, Adobe DNG

## 清晰度评分原理

支持两种评分模式，在设置中切换：

- **整图方差**：直接对整张照片做 3×3 Laplacian 核卷积 → 方差计算，无需对焦点，兼容任何相机
- **手动框选**：处理前弹出框选界面，由你亲自指定对焦区域（默认 600×600），程序裁切该区域后评分

分数越高表示边缘越锐利、照片越清晰。

## 依赖

| 库 | 用途 |
|----|------|
| PyQt5 | Qt5 Python 绑定（PyQt-Fluent-Widgets） |
| qfluentwidgets | Fluent Design 组件库 |
| numpy | Laplacian 清晰度计算（手写 3×3 核） |
| pillow | 图片加载、缩放、缩略图 |
| rawpy | RAW 文件解码（可选） |
| ExifTool | 相机对焦点解析（可选，外部 exe） |
| pyinstaller | EXE 打包（开发依赖） |

## 许可证

GPL v3
