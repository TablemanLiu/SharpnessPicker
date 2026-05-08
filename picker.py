import os
import sys
import cv2
import numpy as np
import webbrowser
from pathlib import Path
from datetime import datetime
import shutil
from tkinter import filedialog, messagebox
import tkinter as tk
import threading
import customtkinter as ctk
from tkinterdnd2 import DND_FILES
import tkinterdnd2.TkinterDnD as _tkdnd
from PIL import Image as PILImage

# 尝试导入RAW处理库
try:
    import rawpy
    RAWPY_AVAILABLE = True
except ImportError:
    RAWPY_AVAILABLE = False

class RawSharpnessPicker:
    def __init__(self):
        self.results = []
        
    def _get_focus_point(self, image_path, manual_center=None, grid_step=400, sample_size=150):
        """获取对焦点：手动 > ExifTool FocusLocation > 网格采样"""
        if manual_center is not None:
            return manual_center

        fp = self._exiftool_focus(image_path)
        if fp is not None:
            return fp

        return self._grid_search_sharpest(image_path, grid_step, sample_size)

    def _exiftool_focus(self, image_path):
        """用 ExifTool 读取 FocusLocation 字段（像素坐标）"""
        try:
            import subprocess, json, tempfile
            exif = r'C:\Users\WarpSpeed10\AppData\Local\Programs\ExifTool\ExifTool.exe'
            if not os.path.exists(exif):
                return None
            # 拷贝到临时路径避免 Unicode/LongPath 问题
            sfx = Path(image_path).suffix
            with tempfile.NamedTemporaryFile(suffix=sfx, delete=False) as tmp:
                tmp_path = tmp.name
            shutil.copy2(image_path, tmp_path)
            r = subprocess.run([exif, '-json', tmp_path], capture_output=True, text=True, timeout=30)
            os.unlink(tmp_path)
            d = json.loads(r.stdout)[0]
            fl = d.get('FocusLocation')
            if fl and isinstance(fl, str):
                parts = fl.strip().split()
                if len(parts) >= 4:
                    # Sony A7C2: raw_w, raw_h, focus_x, focus_y
                    rw, rh, fx, fy = int(parts[0]), int(parts[1]), int(parts[2]), int(parts[3])
                    if 0 < fx < rw and 0 < fy < rh:
                        return (fx, fy)
                    if 0 < fy < rw and 0 < fx < rh:
                        return (fy, fx)
            return None
        except Exception:
            return None

    def _try_read_focus_point(self, image_path):
        """读取焦点元数据（ExifTool + exifread，供报告参考）"""
        result = {}
        try:
            import subprocess, json
            exif = r'C:\Users\WarpSpeed10\AppData\Local\Programs\ExifTool\ExifTool.exe'
            if os.path.exists(exif):
                r = subprocess.run([exif, '-json', image_path], capture_output=True, text=True, timeout=30)
                d = json.loads(r.stdout)[0]
                for k in ['FocusLocation', 'FocusFrameSize', 'AFPointSelected']:
                    if k in d:
                        result[k] = d[k]
        except Exception:
            pass
        try:
            import exifread
            with open(image_path, 'rb') as f:
                tags = exifread.process_file(f, details=True)
            img_w, img_h = self._get_exif_dimensions(tags)
            for tn, lb in [('MakerNote Tag 0x2037', 'Tag2037'),
                            ('MakerNote Tag 0x202A', 'Tag202A')]:
                t = tags.get(tn)
                if t and len(t.values) >= 6:
                    x = t.values[0] + t.values[1] * 256
                    y = t.values[2] + t.values[3] * 256
                    if 0 < x < img_w * 2 and 0 < y < img_h * 2:
                        result[lb] = (x, y)
        except Exception:
            pass
        return result if result else None

    def _get_exif_dimensions(self, tags):
        """从 EXIF 获取图像尺寸"""
        # 优先使用索尼标签 0xB02B (宽, 高)
        size_tag = tags.get('MakerNote Tag 0xB02B')
        if size_tag is not None and len(size_tag.values) >= 2:
            return (size_tag.values[0], size_tag.values[1])
        return (6000, 4000)

    def _grid_search_sharpest(self, image_path, grid_step=400, sample_size=150):
        """网格采样：去噪后均匀采样，找到最清晰的区域中心"""
        ext = Path(image_path).suffix.lower()

        if ext in ['.arw', '.raf', '.cr2', '.cr3', '.nef', '.dng'] and RAWPY_AVAILABLE:
            with rawpy.imread(image_path) as raw:
                rgb = raw.postprocess(use_camera_wb=True, half_size=False, output_bps=8)
        else:
            rgb = cv2.imread(image_path)
            if rgb is None:
                raise ValueError(f"无法读取图像: {image_path}")
            rgb = cv2.cvtColor(rgb, cv2.COLOR_BGR2RGB)

        # 轻度去噪：减弱噪点对 Laplacian 评分的干扰
        rgb = cv2.bilateralFilter(rgb, d=5, sigmaColor=20, sigmaSpace=20)

        h, w = rgb.shape[:2]
        best_score = -1
        best_center = (w // 2, h // 2)

        half = sample_size // 2
        for y in range(half, h - half, grid_step):
            for x in range(half, w - half, grid_step):
                region = rgb[y-half:y+half, x-half:x+half]
                score = self.calculate_sharpness(region)
                if score > best_score:
                    best_score = score
                    best_center = (x, y)

        return best_center
    
    def extract_focus_region(self, image_path, focus_point, size=400):
        """提取对焦点周围区域"""
        try:
            ext = Path(image_path).suffix.lower()
            
            if ext in ['.arw', '.raf', '.cr2', '.cr3', '.nef', '.dng'] and RAWPY_AVAILABLE:
                with rawpy.imread(image_path) as raw:
                    rgb = raw.postprocess(use_camera_wb=True, half_size=False, output_bps=8)
            else:
                rgb = cv2.imread(image_path)
                if rgb is None:
                    return None
                rgb = cv2.cvtColor(rgb, cv2.COLOR_BGR2RGB)
            
            h, w = rgb.shape[:2]
            x, y = focus_point
            x = max(0, min(x, w-1))
            y = max(0, min(y, h-1))
            
            left = max(0, x - size//2)
            right = min(w, x + size//2)
            top = max(0, y - size//2)
            bottom = min(h, y + size//2)
            
            region = rgb[top:bottom, left:right]
            
            if region.shape[0] < size or region.shape[1] < size:
                padded = np.zeros((size, size, 3), dtype=np.uint8)
                padded[:region.shape[0], :region.shape[1]] = region
                region = padded
            
            return region
        except Exception as e:
            print(f"提取区域失败 {image_path}: {e}")
            return None
    
    def calculate_sharpness(self, image_region):
        """计算清晰度（先轻度去噪再 Laplacian）"""
        if image_region is None:
            return 0
        gray = cv2.cvtColor(image_region, cv2.COLOR_RGB2GRAY)
        denoised = cv2.bilateralFilter(gray, d=3, sigmaColor=15, sigmaSpace=15)
        laplacian = cv2.Laplacian(denoised, cv2.CV_64F)
        return float(laplacian.var())
    
    def process_files(self, file_paths, progress_callback=None, manual_center=None, cancel_flag=None, crop_size=400):
        """处理多个文件（每张图独立读取对焦点，裁剪评分排序）"""
        self.results = []

        for i, file_path in enumerate(file_paths):
            if cancel_flag and cancel_flag():
                break
            if progress_callback:
                progress_callback(i, len(file_paths), os.path.basename(file_path))

            focus_point = self._get_focus_point(file_path, manual_center=manual_center)
            exif_info = self._try_read_focus_point(file_path)
            region = self.extract_focus_region(file_path, focus_point, size=crop_size)
            sharpness = self.calculate_sharpness(region)

            self.results.append({
                'path': file_path,
                'name': os.path.basename(file_path),
                'focus_point': focus_point,
                'exif_info': exif_info or {},
                'sharpness': sharpness,
                'region': region
            })

        self.results.sort(key=lambda x: x['sharpness'], reverse=True)
        return self.results
    
    def generate_html_report(self, output_dir, focus_mode="auto"):
        """生成HTML报告 - MongoDB深色主题"""
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        report_dir = os.path.join(output_dir, f"sharpness_report_{timestamp}")
        os.makedirs(report_dir, exist_ok=True)

        crops_dir = os.path.join(report_dir, "crops")
        os.makedirs(crops_dir, exist_ok=True)

        crop_files = []
        for i, result in enumerate(self.results):
            large = cv2.resize(result['region'], (800, 800), interpolation=cv2.INTER_NEAREST)
            crop_name = f"{i+1:02d}_{Path(result['name']).stem}_focus.jpg"
            crop_path = os.path.join(crops_dir, crop_name)
            _, buf = cv2.imencode('.jpg', cv2.cvtColor(large, cv2.COLOR_RGB2BGR))
            with open(crop_path, 'wb') as f:
                f.write(buf.tobytes())
            crop_files.append(crop_path)

        focus_label = "手动框选" if focus_mode == "manual" else "自动检测(网格采样)"

        html = f"""<!DOCTYPE html>
<html><head><meta charset="UTF-8"><title>清晰度筛选报告</title>
<style>
* {{ margin:0; padding:0; box-sizing:border-box; }}
body {{ font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','Microsoft YaHei',sans-serif;
       background:#121214; padding:40px 20px; color:#e8e8ea; }}
.container {{ max-width:1400px; margin:0 auto; }}

.champion {{ background:#1a1a1e; border-radius:16px; padding:30px; margin-bottom:40px;
             border:1px solid #2a2a2e; }}
.champion-badge {{ display:inline-block; background:#00ed64; color:#121214;
                  padding:6px 16px; border-radius:20px; font-size:13px; font-weight:700;
                  letter-spacing:0.5px; margin-bottom:20px; }}
.champion-preview {{ margin-top:20px; }}
.champion-preview img {{ width:100%; max-width:800px; border-radius:12px;
                         display:block; margin:0 auto; }}
.champion-info {{ margin-top:20px; text-align:center; }}
.champion-name {{ font-size:20px; font-weight:600; color:#e8e8ea; margin-bottom:6px; }}
.champion-score {{ font-size:17px; color:#00ed64; font-weight:600; }}
.champion-focus {{ font-size:12px; color:#88889a; margin-top:4px; }}

.ranking-section {{ background:#1a1a1e; border-radius:16px; padding:30px; border:1px solid #2a2a2e; }}
.ranking-section h2 {{ font-size:20px; margin-bottom:24px; color:#e8e8ea; font-weight:500; }}
.ranking-grid {{ display:grid; grid-template-columns:repeat(auto-fill,minmax(300px,1fr)); gap:20px; }}

.ranking-card {{ background:#121214; border-radius:12px; padding:18px; border:1px solid #2a2a2e;
                 transition:transform .15s; }}
.ranking-card:hover {{ transform:translateY(-3px); }}

.rank-number {{ display:inline-block; width:32px; height:32px; background:#2a2a2e;
               border-radius:8px; text-align:center; line-height:32px; font-weight:700;
               font-size:14px; color:#88889a; margin-bottom:12px; }}
.rank-1 {{ background:#00ed64 !important; color:#121214 !important; }}
.rank-2 {{ background:#88889a !important; color:#121214 !important; }}
.rank-3 {{ background:#cd7f32 !important; color:#fff !important; }}

.ranking-card img {{ width:100%; aspect-ratio:1/1; object-fit:cover; border-radius:10px;
                     margin-bottom:12px; background:#2a2a2e; }}
.ranking-card .filename {{ font-size:13px; font-weight:500; color:#e8e8ea; margin-bottom:6px;
                           word-break:break-all; }}
.ranking-card .score {{ font-size:14px; font-weight:600; color:#00ed64; }}
.ranking-card .sp {{ font-size:11px; color:#88889a; margin-top:3px; }}

.info-box {{ background:#1a1a1e; border-radius:12px; padding:18px; margin-top:24px;
             font-size:12px; color:#88889a; border-left:3px solid #00ed64; }}
.info-box strong {{ color:#e8e8ea; }}
@media (max-width:768px) {{ .ranking-grid {{ grid-template-columns:1fr; }} body {{ padding:20px 15px; }} }}
</style></head><body>
<div class="container">
<div class="champion">
<div class="champion-badge">🏆 冠军 · 最清晰照片</div>
<div class="champion-preview"><img src="crops/{os.path.basename(crop_files[0])}" alt="冠军"></div>
<div class="champion-info">
<div class="champion-name">{self.results[0]['name']}</div>
<div class="champion-score">清晰度 {self.results[0]['sharpness']:.1f}</div>
<div class="champion-focus">裁剪中心 ({self.results[0]['focus_point'][0]}, {self.results[0]['focus_point'][1]})</div>"""

        if self.results[0].get('exif_info'):
            ei = self.results[0]['exif_info']
            for k in ['FocusLocation', 'FocusFrameSize']:
                if k in ei:
                    html += f'<div class="champion-focus">{k}: {ei[k]}</div>'

        html += """</div></div>

<div class="ranking-section">
<h2>📸 完整排名 · 共 """ + str(len(self.results)) + """ 张</h2>
<div class="ranking-grid">"""

        for i, r in enumerate(self.results):
            rc = "rank-1" if i==0 else ("rank-2" if i==1 else ("rank-3" if i==2 else ""))
            html += f"""
<div class="ranking-card">
<div class="rank-number {rc}">#{i+1}</div>
<img src="crops/{os.path.basename(crop_files[i])}" alt="{r['name']}">
<div class="filename">{r['name']}</div>
<div class="score">清晰度 {r['sharpness']:.1f}</div>
<div class="sp">网格 ({r['focus_point'][0]}, {r['focus_point'][1]})</div>"""
            if r.get('exif_info'):
                ei = r['exif_info']
                for k in ['FocusLocation', 'FocusFrameSize']:
                    if k in ei:
                        html += f"""<div class="sp">{k}: {ei[k]}</div>"""
            html += "</div>"

        html += f"""
</div>
<div class="info-box">
<strong>📖 说明</strong><br>
• 每张照片显示比对区域的 400×400 像素截图（已放大）<br>
• 清晰度基于 Laplacian 方差，数值越高边缘越锐利<br>
• 裁剪中心 = 网格采样坐标（最清晰区域）；EXIF 值来自相机 Tag 0x2037（取景器坐标参考，非像素坐标）<br>
• 背景 #001e2b · 配色 MongoDB 设计系统<br>
• {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
</div></div></div></body></html>"""

        report_path = os.path.join(report_dir, "report.html")
        with open(report_path, 'w', encoding='utf-8') as f:
            f.write(html)
        return report_path

    def keep_sharpest_only(self):
        """将非最清晰的照片移到待删除文件夹"""
        if not self.results:
            return 0

        best_path = self.results[0]['path']
        best_dir = os.path.dirname(best_path)
        trash_dir = os.path.join(best_dir, "待删除")
        os.makedirs(trash_dir, exist_ok=True)

        count = 0
        for result in self.results[1:]:
            src = result['path']
            if os.path.dirname(src) != best_dir:
                sub_dir = os.path.join(trash_dir, os.path.basename(os.path.dirname(src)))
                os.makedirs(sub_dir, exist_ok=True)
                shutil.move(src, os.path.join(sub_dir, result['name']))
            else:
                shutil.move(src, os.path.join(trash_dir, result['name']))
            count += 1

        return count


class ModernGUI:
    # 深色模式配色
    GREEN = "#00ed64"
    GREEN_HOVER = "#00b545"
    DANGER = "#e63946"
    DANGER_HOVER = "#c1121f"
    BG_DARK = "#121214"       # 背景
    CARD_DARK = "#1a1a1e"     # 卡片/控件
    BORDER_DARK = "#2a2a2e"   # 边框分割线
    TEXT_PRI = "#e8e8ea"      # 主文字
    TEXT_SEC = "#88889a"      # 次要文字
    TEXT_MUTED = "#5a5a6a"    # 浅色文字
    ACCENT_LINE = "#00ed64"   # 绿色装饰条

    def __init__(self):
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("green")

        self.root = ctk.CTk()
        self.root.title("清晰度筛选器")
        self.root.geometry("800x600")
        self.root.minsize(700, 500)

        # 初始化拖拽支持（必须用 _require 设 auto_path）
        try:
            _tkdnd._require(self.root)
            self._dnd_ok = True
        except Exception:
            self._dnd_ok = False

        self.manual_region_mode = False
        self.manual_center = None
        self.cancel_flag = False
        self.crop_size = tk.IntVar(value=400)
        self._preview_win = None

        self.center_window()
        self.create_widgets()
        self.picker = RawSharpnessPicker()
        self.selected_files = []

    def center_window(self):
        self.root.update_idletasks()
        w, h = 800, 600
        x = (self.root.winfo_screenwidth() - w) // 2
        y = (self.root.winfo_screenheight() - h) // 2
        self.root.geometry(f"{w}x{h}+{x}+{y}")

    # ── 拖拽事件 ──
    def on_drop(self, event):
        raw = event.data
        import re
        # Windows DND_FILES 可能: {path} {path} 或 "path" "path" 或 path path
        files = re.findall(r'\{(.*?)\}', raw)
        if not files:
            files = re.findall(r'"([^"]*)"', raw)
        if not files:
            files = raw.split()
        # 清理空格前缀
        files = [f.strip() for f in files if f.strip()]
        valid = [f for f in files if os.path.exists(f)]
        if valid:
            self.process_files(valid)
        else:
            messagebox.showwarning("提示", "请拖拽有效的图片文件")

    def on_drag_enter(self, event):
        self.drop_frame.config(bg="#2a4a3c")
        for ch in self.drop_inner.winfo_children():
            if isinstance(ch, (tk.Label, tk.Frame)):
                ch.config(bg="#2a4a3c")
        self.drop_inner.config(bg="#2a4a3c")
        return event.action

    def on_drag_leave(self, event):
        self.drop_frame.config(bg=self.CARD_DARK)
        for ch in self.drop_inner.winfo_children():
            if isinstance(ch, (tk.Label, tk.Frame)):
                ch.config(bg=self.CARD_DARK)
        self.drop_inner.config(bg=self.CARD_DARK)
        return event.action

    # ── 界面构建 ──
    def create_widgets(self):
        F = ("Microsoft YaHei", 11)
        main = ctk.CTkFrame(self.root, fg_color=self.BG_DARK, corner_radius=0)
        main.pack(fill="both", expand=True)
        ctk.CTkFrame(main, fg_color=self.ACCENT_LINE, height=3, corner_radius=0).pack(fill="x")

        self.view_container = ctk.CTkFrame(main, fg_color=self.BG_DARK, corner_radius=0)
        self.view_container.pack(fill="both", expand=True)

        # ── 主界面（居中布局）──
        self.main_view = ctk.CTkFrame(self.view_container, fg_color=self.BG_DARK, corner_radius=0)
        self.main_view.pack(fill="both", expand=True)

        center = ctk.CTkFrame(self.main_view, fg_color=self.BG_DARK, corner_radius=0)
        center.place(relx=0.5, rely=0.5, anchor="center", relwidth=0.8)

        ctk.CTkLabel(center, text="SharpnessPicker", font=("Microsoft YaHei", 22, "bold"),
                     text_color=self.TEXT_PRI).pack()
        ctk.CTkLabel(center, text="从多张相似照片中自动挑选最清晰的一张",
                     font=("Microsoft YaHei", 10), text_color=self.TEXT_SEC).pack(pady=(2, 16))

        # 拖拽区
        drop = ctk.CTkFrame(center, fg_color=self.CARD_DARK, corner_radius=10, border_width=1,
                            border_color=self.BORDER_DARK)
        drop.pack(fill="x", pady=(0, 14))
        drop.configure(height=120)
        drop.pack_propagate(False)
        self.drop_frame = tk.Frame(drop, bg=self.CARD_DARK, highlightthickness=0)
        self.drop_frame.place(relx=0.5, rely=0.5, anchor="center")
        self.drop_inner = tk.Frame(self.drop_frame, bg=self.CARD_DARK)
        self.drop_inner.pack()
        tk.Label(self.drop_inner, text="📸", font=("Segoe UI", 28),
                 bg=self.CARD_DARK, fg=self.TEXT_MUTED).pack(pady=(0, 2))
        tk.Label(self.drop_inner, text="拖拽照片到此处  或  点击下方按钮选择",
                 font=("Microsoft YaHei", 11), bg=self.CARD_DARK, fg=self.TEXT_SEC).pack()
        tk.Label(self.drop_inner, text="JPG / PNG / RAW",
                 font=("Microsoft YaHei", 8), bg=self.CARD_DARK, fg=self.TEXT_MUTED).pack(pady=(4, 0))
        if self._dnd_ok:
            self.drop_frame.drop_target_register(DND_FILES)
            self.drop_frame.dnd_bind("<<Drop>>", self.on_drop)
            self.drop_frame.dnd_bind("<<DropEnter>>", self.on_drag_enter)
            self.drop_frame.dnd_bind("<<DropLeave>>", self.on_drag_leave)

        # 裁切滑条
        sf = ctk.CTkFrame(center, fg_color=self.BG_DARK, corner_radius=0)
        sf.pack(fill="x", pady=(0, 8))
        ctk.CTkLabel(sf, text="裁切区域", font=F, text_color=self.TEXT_SEC).pack(side="left", padx=(0, 10))
        self.crop_slider = ctk.CTkSlider(sf, from_=100, to=1000, variable=self.crop_size,
                                          width=160, button_color=self.GREEN, progress_color=self.GREEN)
        self.crop_slider.pack(side="left", padx=(0, 10))
        self.crop_label = ctk.CTkLabel(sf, text="400x400", font=F, text_color=self.TEXT_PRI, width=55)
        self.crop_label.pack(side="left")
        self.crop_size.trace_add("write", lambda *a: self.crop_label.configure(
            text=f"{self.crop_size.get()}x{self.crop_size.get()}"))

        self.manual_var = ctk.BooleanVar(value=False)
        ctk.CTkSwitch(center, text="手动框选比对区域", variable=self.manual_var,
                      font=("Microsoft YaHei", 10), progress_color=self.GREEN,
                      button_color=self.GREEN, button_hover_color=self.GREEN_HOVER).pack(pady=(0, 12))

        self.select_btn = ctk.CTkButton(center, text="📁 选择照片文件", command=self.select_files,
                                         font=("Microsoft YaHei", 13),
                                         fg_color=self.GREEN, text_color="#001e2b",
                                         hover_color=self.GREEN_HOVER,
                                         corner_radius=25, height=42, width=240)
        self.select_btn.pack(pady=(0, 8))
        self.keep_btn = ctk.CTkButton(center, text="🗑️ 仅保留最清晰", command=self.on_keep_sharpest_only,
                                       font=("Microsoft YaHei", 13),
                                       fg_color=self.DANGER, text_color="white",
                                       hover_color=self.DANGER_HOVER,
                                       corner_radius=25, height=42, width=240, state="disabled")
        self.keep_btn.pack()

        self.report_view = ctk.CTkFrame(self.view_container, fg_color=self.BG_DARK, corner_radius=0)

        self.progress_frame = ctk.CTkFrame(main, fg_color=self.BG_DARK, corner_radius=0)
        self.progress_bar = ctk.CTkProgressBar(self.progress_frame, width=400,
                                                fg_color=self.BORDER_DARK, progress_color=self.GREEN)
        self.progress_bar.set(0)
        self.progress_label = ctk.CTkLabel(self.progress_frame, text="",
                                           font=("Microsoft YaHei", 9), text_color=self.TEXT_SEC)
        self.cancel_btn = ctk.CTkButton(self.progress_frame, text="✕ 取消处理", command=self.on_cancel,
                                         font=("Microsoft YaHei", 10),
                                         fg_color=self.DANGER, text_color="white",
                                         hover_color=self.DANGER_HOVER,
                                         corner_radius=8, width=90, height=30)

        bottom = ctk.CTkFrame(main, fg_color=self.BG_DARK, corner_radius=0)
        bottom.pack(side="bottom", fill="x")
        ctk.CTkButton(bottom, text="关于", command=self.show_about,
                      font=("Microsoft YaHei", 9), fg_color="transparent",
                      text_color=self.TEXT_MUTED, hover_color=self.CARD_DARK,
                      corner_radius=8, width=60, height=28).pack(side="right")
        self.status_label = ctk.CTkLabel(bottom, text="✅ 就绪",
                                         font=("Microsoft YaHei", 10), text_color=self.TEXT_SEC)
        self.status_label.pack(side="left")

    def select_files(self):
        files = filedialog.askopenfilenames(
            title="选择照片",
            filetypes=[
                ("所有支持格式", "*.jpg *.jpeg *.png *.arw *.cr2 *.nef *.raf *.dng"),
                ("JPEG图片", "*.jpg *.jpeg"), ("PNG图片", "*.png"),
                ("RAW文件", "*.arw *.cr2 *.nef *.raf *.dng"), ("所有文件", "*.*")])
        if files:
            self.process_files(list(files))

    def _select_region_manually(self, image_path):
        """Canvas 全图选择器：拖拽画正方形，确认后返回中心坐标"""
        img = self._load_full_image(image_path)
        if img is None:
            messagebox.showerror("错误", "无法读取图片进行框选")
            return None
        h, w = img.shape[:2]
        pil_img = PILImage.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB))

        win = tk.Toplevel(self.root)
        win.title(f"框选比对区域 - {os.path.basename(image_path)}")
        win.state("zoomed")
        win.configure(bg=self.BG_DARK)
        cvs = tk.Canvas(win, bg=self.BG_DARK, highlightthickness=0)
        cvs.pack(fill="both", expand=True)

        bar = tk.Frame(win, bg=self.BG_DARK)
        bar.pack(fill="x", padx=10, pady=4)
        info_var = tk.StringVar(value="拖拽画框（强制正方形） | ESC 取消 | Enter 确认")
        tk.Label(bar, textvariable=info_var, bg=self.BG_DARK, fg=self.TEXT_SEC,
                 font=("Microsoft YaHei", 10)).pack(side="left")
        tk.Button(bar, text="确认选择", command=win.destroy,
                  bg=self.GREEN, fg="#001e2b", relief="flat", padx=16, pady=4,
                  font=("Microsoft YaHei", 10, "bold"), cursor="hand2").pack(side="right", padx=4)
        tk.Button(bar, text="取消", command=lambda: [setattr(win, '_result', None), win.destroy()],
                  bg=self.DANGER, fg="white", relief="flat", padx=12, pady=4,
                  font=("Microsoft YaHei", 10)).pack(side="right", padx=4)

        scale = min(cvs_sw := 1200 / w, cvs_sh := 800 / h, 1.0)
        # use a container-like approach for scale
        fit_scale = 1.0
        ox = oy = 0.0

        x1 = y1 = x2 = y2 = -1
        dragging = False
        win._result = None

        from PIL import ImageTk as PILImageTk

        def fit():
            nonlocal fit_scale, ox, oy
            cw, ch = cvs.winfo_width(), cvs.winfo_height()
            if cw < 10 or ch < 10:
                return
            fit_scale = min(cw / w, ch / h, 1.0)
            ox = int((cw - w * fit_scale) / 2)
            oy = int((ch - h * fit_scale) / 2)

        def render():
            cvs.delete("all")
            cw, ch = cvs.winfo_width(), cvs.winfo_height()
            if cw < 10 or ch < 10:
                return
            sw, sh = int(w * fit_scale), int(h * fit_scale)
            if sw < 1 or sh < 1:
                return
            rsz = pil_img.resize((sw, sh), PILImage.Resampling.NEAREST)
            self._ms_photo = PILImageTk.PhotoImage(rsz)
            cvs.create_image(ox, oy, image=self._ms_photo, anchor="nw")
            if x1 >= 0:
                rx1, ry1 = ox + x1 * fit_scale, oy + y1 * fit_scale
                rx2, ry2 = ox + x2 * fit_scale, oy + y2 * fit_scale
                cvs.create_rectangle(rx1, ry1, rx2, ry2, outline="#00ed64", width=2)
                size_px = abs(x2 - x1)
                info_var.set(f"正方形 {size_px}x{size_px} px | ESC 取消 | Enter 确认")

        def on_press(event):
            nonlocal dragging, x1, y1, x2, y2
            x1 = y1 = x2 = y2 = max(0, int((event.x - ox) / fit_scale))
            dragging = True
            on_drag(event)

        def on_drag(event):
            nonlocal x2, y2
            if not dragging:
                return
            rx = max(0, min(w - 1, int((event.x - ox) / fit_scale)))
            ry = max(0, min(h - 1, int((event.y - oy) / fit_scale)))
            # 正方形约束：取最大边长
            side = max(abs(rx - x1), abs(ry - y1))
            x2 = x1 + side if rx >= x1 else x1 - side
            y2 = y1 + side if ry >= y1 else y1 - side
            x2 = max(0, min(w - 1, x2))
            y2 = max(0, min(h - 1, y2))
            render()

        def on_release(event):
            nonlocal dragging
            dragging = False
            on_drag(event)

        def on_scroll(event):
            nonlocal fit_scale
            zf = 1.1 if event.delta > 0 else 0.9
            fit_scale = max(0.02, min(fit_scale * zf, 10))
            render()

        def on_enter(event=None):
            if x1 >= 0 and abs(x2 - x1) >= 10:
                cx = (x1 + x2) // 2
                cy = (y1 + y2) // 2
                win._result = (cx, cy)
            win.destroy()

        cvs.bind("<ButtonPress-1>", on_press)
        cvs.bind("<B1-Motion>", on_drag)
        cvs.bind("<ButtonRelease-1>", on_release)
        cvs.bind("<MouseWheel>", on_scroll)
        win.bind("<Escape>", lambda e: [setattr(win, '_result', None), win.destroy()])
        win.bind("<Return>", on_enter)

        win.after(200, lambda: [fit(), render()])
        cvs.wait_window(win)
        return win._result

    def process_files(self, file_paths):
        if not file_paths:
            return
        supported = [f for f in file_paths
                     if any(f.lower().endswith(ext) for ext in
                            ['.jpg', '.jpeg', '.png', '.arw', '.cr2', '.nef', '.raf', '.dng'])]
        if not supported:
            messagebox.showerror("错误", "没有找到支持的图片格式！")
            return
        manual_center = None
        if self.manual_var.get():
            self.status_label.configure(text="框选比对区域...")
            manual_center = self._select_region_manually(supported[0])
            if manual_center is None:
                self.status_label.configure(text="已取消手动框选，使用自动检测")
            else:
                self.status_label.configure(text=f"已选定区域 ({manual_center[0]}, {manual_center[1]})")

        self.cancel_flag = False
        self.progress_frame.pack(pady=(10, 0))
        self.progress_bar.pack(pady=(0, 6))
        self.cancel_btn.pack(pady=(0, 6))
        self.progress_label.pack()
        self.status_label.configure(text=f"正在处理 {len(supported)} 张照片...")

        def update_progress(current, total, filename):
            self.progress_bar.set(current / total)
            name = filename if len(filename) <= 40 else filename[:37] + "..."
            self.progress_label.configure(text=f"处理中: {name}")
            self.root.update_idletasks()

        def process():
            try:
                results = self.picker.process_files(supported, update_progress,
                                                     manual_center=manual_center,
                                                     cancel_flag=lambda: self.cancel_flag,
                                                     crop_size=self.crop_size.get())
                if self.cancel_flag:
                    self.root.after(0, lambda: self.on_cancel_done())
                    return
                self.root.after(0, lambda: self.on_process_complete(results))
            except Exception:
                import traceback
                self.root.after(0, lambda: self.on_process_error(traceback.format_exc()))
        threading.Thread(target=process, daemon=True).start()

    def on_cancel(self):
        self.cancel_flag = True
        self.cancel_btn.configure(state="disabled", text="取消中...")
        self.status_label.configure(text="正在取消...")

    def on_cancel_done(self):
        self.progress_frame.pack_forget()
        self.progress_bar.set(0)
        self.cancel_btn.configure(state="normal", text="取消")
        self.status_label.configure(text="已取消处理")
        self.keep_btn.configure(state="disabled")

    def on_process_complete(self, results):
        self.progress_frame.pack_forget()
        self.progress_bar.set(0)
        self.status_label.configure(text=f"完成！最清晰: {results[0]['name']}")
        self.show_report_view(results)

    def on_process_error(self, error_msg):
        self.progress_frame.pack_forget()
        self.progress_bar.set(0)
        self.status_label.configure(text="处理失败")
        messagebox.showerror("错误", f"处理过程中出错:\n{error_msg[:500]}")

    def on_keep_sharpest_only(self):
        if not messagebox.askyesno("确认", "确定要将其他照片移到「待删除」文件夹？"):
            return
        count = self.picker.keep_sharpest_only()
        if count > 0:
            self.status_label.configure(text=f"已移动 {count} 张照片到「待删除」文件夹")
            self.keep_btn.configure(state="disabled")
            messagebox.showinfo("完成", f"已移动 {count} 张照片到「待删除」文件夹")

    def show_about(self):
        messagebox.showinfo("关于", """SharpnessPicker v5.0

从多张相似照片中自动挑选最清晰的一张

支持格式：JPEG / PNG / RAW (ARW,CR2,NEF,RAF,DNG)

1. 拖拽或点击选择照片
2. 可选手动框选比对区域
3. 自动检测焦点 (ExifTool FocusLocation)
4. 查看排名报告
5. 点击仅保留最清晰自动整理

技术：ExifTool + 网格采样 + Laplacian 方差""")

    def show_main_view(self):
        self.report_view.pack_forget()
        self.main_view.pack(fill="both", expand=True)

    def show_report_view(self, results):
        cs = self.crop_size.get()
        self.main_view.pack_forget()
        for w in self.report_view.winfo_children():
            w.destroy()
        rv = self.report_view
        rv.pack(fill="both", expand=True, padx=20, pady=12)

        thumb_px = [160]

        top = ctk.CTkFrame(rv, fg_color=self.BG_DARK, corner_radius=0)
        top.pack(fill="x", pady=(0, 6))
        ctk.CTkLabel(top, text=f"📸 排名 · 共 {len(results)} 张 · 滚轮缩放",
                     font=("Microsoft YaHei", 12), text_color=self.TEXT_PRI).pack(side="left")
        self.thumb_label = ctk.CTkLabel(top, text="", font=("Microsoft YaHei", 9), text_color=self.TEXT_SEC)
        self.thumb_label.pack(side="left", padx=10)

        body = ctk.CTkFrame(rv, fg_color=self.BG_DARK, corner_radius=0)
        body.pack(fill="both", expand=True)

        def build_grid(*_):
            for w in body.winfo_children():
                w.destroy()
            bw, bh = body.winfo_width(), body.winfo_height()
            if bw < 20 or bh < 20:
                return
            # 根据窗口大小自动算最佳缩略图尺寸
            cols = max(2, bw // 340)
            rows = max(1, bh // 280)
            px = min(300, (bw - 40) // cols, (bh - 40) // rows)
            px = max(100, px)
            thumb_px[0] = px
            self.thumb_label.configure(text=f"{px}px")

            gf = ctk.CTkFrame(body, fg_color=self.BG_DARK, corner_radius=0)
            gf.place(relx=0.5, rely=0.5, anchor="center")
            for idx, r in enumerate(results):
                row, col = idx // cols, idx % cols
                if col >= cols:
                    break
                card = ctk.CTkFrame(gf, fg_color=self.CARD_DARK, corner_radius=8)
                card.grid(row=row, column=col, padx=5, pady=5, sticky="n")
                nc = [self.GREEN, "#a8b3bc", "#cd7f32"][idx] if idx < 3 else self.TEXT_SEC
                ctk.CTkLabel(card, text=f"#{idx+1}", font=("Microsoft YaHei", 11, "bold"),
                             text_color=nc).pack(pady=(6, 2))
                t = self._region_to_ctk(r.get('region'), px)
                tl = ctk.CTkLabel(card, image=t, text="")
                tl.image = t; tl.pack(padx=6)
                tl.bind("<Button-1>",
                        lambda e, p=r['path'], fp=r['focus_point']: self._open_full_image(p, fp, cs))
                ctk.CTkLabel(card, text=r['name'], font=("Microsoft YaHei", 8),
                             text_color=self.TEXT_SEC, wraplength=px).pack(pady=(2, 0))
                ctk.CTkLabel(card, text=f"{r['sharpness']:.1f}",
                             font=("Microsoft YaHei", 10, "bold"), text_color=self.GREEN).pack()
                ei = r.get('exif_info', {})
                loc = ei.get('FocusLocation', '')
                if loc:
                    ctk.CTkLabel(card, text=f"焦点: {loc}", font=("Microsoft YaHei", 7),
                                 text_color=self.TEXT_MUTED).pack(pady=(0, 4))

        def on_scroll_resize(event):
            delta = 20 if event.delta > 0 else -20
            thumb_px[0] = max(80, min(360, thumb_px[0] + delta))
            build_grid()
        body.bind("<MouseWheel>", on_scroll_resize)
        body.bind("<Configure>", lambda e: build_grid())
        build_grid()

        br = ctk.CTkFrame(rv, fg_color=self.BG_DARK, corner_radius=0)
        br.pack(pady=6)
        ctk.CTkButton(br, text="◀ 返回", command=self.show_main_view,
                      font=("Microsoft YaHei", 10), fg_color="transparent",
                      text_color=self.TEXT_SEC, hover_color=self.CARD_DARK,
                      corner_radius=8, width=80).pack(side="left", padx=5)
        self.keep_btn.pack_forget()
        self.keep_btn = ctk.CTkButton(br, text="🗑️ 仅保留最清晰", command=self.on_keep_sharpest_only,
                                       font=("Microsoft YaHei", 12),
                                       fg_color=self.DANGER, text_color="white",
                                       hover_color=self.DANGER_HOVER,
                                       corner_radius=25, height=40, width=220, state="normal")
        self.keep_btn.pack(side="left", padx=5)

        # 清理全局绑定
        try:
            self.root.unbind_all("<MouseWheel>")
        except Exception:
            pass

    def _region_to_ctk(self, region, size):
        if region is None:
            arr = np.zeros((size, size, 3), dtype=np.uint8)
        else:
            h, w = region.shape[:2]
            arr = cv2.resize(region, (size, size)) if h != size or w != size else region
        return ctk.CTkImage(PILImage.fromarray(arr), size=(size, size))

    def _load_full_image(self, image_path):
        ext = Path(image_path).suffix.lower()
        if ext in ['.arw', '.raf', '.cr2', '.cr3', '.nef', '.dng'] and RAWPY_AVAILABLE:
            import rawpy
            with rawpy.imread(image_path) as raw:
                return cv2.cvtColor(raw.postprocess(use_camera_wb=True, half_size=False, output_bps=8),
                                    cv2.COLOR_RGB2BGR)
        return cv2.imread(image_path)

    def _open_full_image(self, image_path, focus_point, crop_size):
        """Canvas预览：可见区域渲染 + 快捷缩放按钮 + 鼠标中心缩放"""
        img = self._load_full_image(image_path)
        if img is None:
            return
        h, w = img.shape[:2]
        fx, fy = int(focus_point[0]), int(focus_point[1])
        fx = max(0, min(fx, w - 1))
        fy = max(0, min(fy, h - 1))
        pil_img = PILImage.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB))

        if self._preview_win and self._preview_win.winfo_exists():
            self._preview_win.destroy()
        self._preview_win = tk.Toplevel(self.root)
        win = self._preview_win
        win.title(f"SharpnessPicker - {os.path.basename(image_path)}")
        win.state("zoomed")
        win.configure(bg=self.BG_DARK)
        cvs = tk.Canvas(win, bg=self.BG_DARK, highlightthickness=0)
        cvs.pack(fill="both", expand=True)

        bar = tk.Frame(win, bg=self.BG_DARK)
        bar.pack(fill="x", padx=10, pady=4)
        zoom_var = tk.StringVar(value="fit")
        tk.Label(bar, textvariable=zoom_var, bg=self.BG_DARK, fg=self.TEXT_SEC,
                 font=("Microsoft YaHei", 10)).pack(side="left")
        bf = tk.Frame(bar, bg=self.BG_DARK)
        bf.pack(side="left", padx=16)
        for label, tgt in [("整图", "fit"), ("裁切处", "crop")]:
            b = tk.Button(bf, text=label, bg=self.CARD_DARK, fg=self.TEXT_PRI,
                          activebackground=self.BORDER_DARK,
                          relief="flat", padx=10, pady=2,
                          font=("Microsoft YaHei", 9), cursor="hand2")
            b.pack(side="left", padx=3)
            b.bind("<Button-1>", lambda e, t=tgt: set_target(t))
        tk.Label(bar, text="滚轮缩放 | 拖拽平移 | ESC关闭", bg=self.BG_DARK,
                 fg=self.TEXT_MUTED, font=("Microsoft YaHei", 9)).pack(side="right")

        scale = 1.0
        ox = oy = 0.0
        dragging = False
        dx0 = dy0 = 0

        from PIL import ImageTk as PILImageTk

        def set_target(tgt):
            nonlocal scale, ox, oy
            cw, ch = cvs.winfo_width(), cvs.winfo_height()
            if cw < 10 or ch < 10:
                return
            if tgt == "fit":
                scale = min(cw / w, ch / h, 1.0)
                ox = int((cw - w * scale) / 2)
                oy = int((ch - h * scale) / 2)
            else:
                scale = cw / (crop_size * 2.5)
                ox = int(cw / 2 - fx * scale)
                oy = int(ch / 2 - fy * scale)
            render()

        def render():
            cvs.delete("all")
            cw, ch = cvs.winfo_width(), cvs.winfo_height()
            if cw < 10 or ch < 10:
                return
            # 仅渲染可见区域
            x1 = max(0, int(-ox / scale))
            y1 = max(0, int(-oy / scale))
            x2 = min(w, int((-ox + cw) / scale) + 1)
            y2 = min(h, int((-oy + ch) / scale) + 1)
            if x2 <= x1 or y2 <= y1:
                return
            crop = pil_img.crop((x1, y1, x2, y2))
            dw, dh = int((x2 - x1) * scale), int((y2 - y1) * scale)
            if dw < 1 or dh < 1:
                return
            rsz = crop.resize((dw, dh), PILImage.Resampling.NEAREST)
            self._tk_photo = PILImageTk.PhotoImage(rsz)
            dx = int(x1 * scale + ox)
            dy = int(y1 * scale + oy)
            cvs.create_image(dx, dy, image=self._tk_photo, anchor="nw")
            mx = int(fx * scale + ox)
            my = int(fy * scale + oy)
            cvs.create_oval(mx - 8, my - 8, mx + 8, my + 8, outline="#00ed64", width=2)
            cr = int(crop_size * scale)
            cvs.create_rectangle(mx - cr, my - cr, mx + cr, my + cr, outline="#00ed64", width=1)
            zoom_var.set(f"{int(scale * 100)}%")

        def on_press(event):
            nonlocal dragging, dx0, dy0
            dragging = True; dx0, dy0 = event.x, event.y

        def on_release(event):
            nonlocal dragging
            dragging = False

        def on_drag(event):
            nonlocal ox, oy, dx0, dy0
            if dragging:
                ox += event.x - dx0; oy += event.y - dy0
                dx0, dy0 = event.x, event.y; render()

        def on_scroll(event):
            nonlocal scale, ox, oy
            zf = 1.15 if event.delta > 0 else 0.87
            ns = max(0.02, min(scale * zf, 30))
            cx = (event.x - ox) / scale
            cy = (event.y - oy) / scale
            ox = event.x - cx * ns
            oy = event.y - cy * ns
            scale = ns
            render()

        cvs.bind("<ButtonPress-1>", on_press)
        cvs.bind("<B1-Motion>", on_drag)
        cvs.bind("<ButtonRelease-1>", on_release)
        cvs.bind("<MouseWheel>", on_scroll)
        win.bind("<Escape>", lambda e: win.destroy())
        win.after(200, lambda: set_target("fit"))
        win.focus_force()

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    # 检查依赖
    if not RAWPY_AVAILABLE:
        print("⚠️ 提示: rawpy未安装，RAW文件支持将受限")
        print("   如需完整RAW支持，请运行: pip install rawpy")
    
    app = ModernGUI()
    app.run()