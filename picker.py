import os
import sys
import numpy as np
from pathlib import Path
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
        self._rgb_cache = (None, None)
        
    def _find_exiftool(self):
        """自动搜索 ExifTool 可执行文件"""
        import shutil
        found = shutil.which('exiftool') or shutil.which('exiftool.exe')
        if found and os.path.exists(found):
            return found
        candidates = [
            os.path.expandvars(r'%LOCALAPPDATA%\Programs\ExifTool\ExifTool.exe'),
            os.path.expandvars(r'%ProgramFiles%\ExifTool\ExifTool.exe'),
            os.path.expandvars(r'%ProgramFiles(x86)%\ExifTool\ExifTool.exe'),
            r'C:\Program Files\ExifTool\ExifTool.exe',
            r'C:\Program Files (x86)\ExifTool\ExifTool.exe',
        ]
        for p in candidates:
            if os.path.exists(p):
                return p
        return None

    def _run_exiftool(self, image_path):
        """调一次 ExifTool 返回全量 JSON（避免重复调用）"""
        try:
            import subprocess, json
            exif = self._find_exiftool()
            if not exif:
                return None
            r = subprocess.run([exif, '-json', image_path], capture_output=True, text=True, timeout=30)
            return json.loads(r.stdout)[0]
        except Exception:
            return None
    def _exiftool_focus(self, image_path, et_data=None):
        d = et_data if et_data is not None else self._run_exiftool(image_path)
        if d is None:
            return None
        fl = d.get('FocusLocation')
        if fl and isinstance(fl, str):
            parts = fl.strip().split()
            if len(parts) >= 4:
                rw, rh, fx, fy = int(parts[0]), int(parts[1]), int(parts[2]), int(parts[3])
                if 0 < fx < rw and 0 < fy < rh:
                    return (fx, fy)
                if 0 < fy < rw and 0 < fx < rh:
                    return (fy, fx)
        return None

    def _exiftool_meta(self, image_path, et_data=None):
        d = et_data if et_data is not None else self._run_exiftool(image_path)
        result = {}
        if d is None:
            return result
        for k in ['FocusLocation', 'FocusFrameSize', 'AFPointSelected']:
            if k in d:
                result[k] = d[k]
        return result


    def _load_rgb(self, image_path, as_bgr=False):
        ext = Path(image_path).suffix.lower()
        if ext in ['.arw', '.raf', '.cr2', '.cr3', '.nef', '.dng'] and RAWPY_AVAILABLE:
            with rawpy.imread(image_path) as raw:
                rgb = raw.postprocess(use_camera_wb=True, half_size=False, output_bps=8)
        else:
            pil = PILImage.open(image_path).convert('RGB')
            rgb = np.array(pil)
        return rgb[:, :, ::-1].copy() if as_bgr else rgb

    def _grid_search_sharpest(self, image_path=None, grid_step=400, sample_size=150, rgb=None):
        """网格采样（接受预加载 rgb 避免重复解码）"""
        if rgb is None:
            rgb = self._load_rgb(image_path)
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

    def extract_focus_region(self, image_path=None, focus_point=None, size=400, rgb=None):
        """提取对焦点周围区域（预加载 rgb 避免重复解码）"""
        try:
            if rgb is None:
                rgb = self._load_rgb(image_path)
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
        """阈值化 Laplacian 方差。
        噪声产生均匀的弱 Laplacian 响应，真正边缘产生局部强响应。
        只统计超过 mean+std 阈值的像素，排除噪声干扰。"""
        if image_region is None:
            return 0
        f = image_region.astype(np.float64)
        gray = 0.2989 * f[:, :, 0] + 0.5870 * f[:, :, 1] + 0.1140 * f[:, :, 2]

        lap = np.zeros_like(gray)
        lap[1:-1, 1:-1] = (gray[:-2, 1:-1] + gray[2:, 1:-1] +
                            gray[1:-1, :-2] + gray[1:-1, 2:] -
                            4 * gray[1:-1, 1:-1])

        lap_abs = np.abs(lap[1:-1, 1:-1])
        threshold = lap_abs.mean() + lap_abs.std()
        strong = lap_abs[lap_abs >= threshold]
        if len(strong) < 20:
            return 0.0
        return float(strong.var())
    
    def _process_one(self, file_path, manual_center, crop_size):
        et = self._run_exiftool(file_path)
        focus_point = manual_center if manual_center else self._exiftool_focus(file_path, et_data=et)
        need_grid = (focus_point is None)
        rgb = self._load_rgb(file_path) if need_grid else None
        if need_grid:
            focus_point = self._grid_search_sharpest(file_path, rgb=rgb)
        # 缓存 rgb 供预览复用
        if rgb is not None:
            self._rgb_cache = (file_path, rgb)
        exif_info = self._exiftool_meta(file_path, et_data=et)
        region = self.extract_focus_region(file_path, focus_point, size=crop_size, rgb=rgb)
        sharpness = self.calculate_sharpness(region)
        return {
            'path': file_path, 'name': os.path.basename(file_path),
            'focus_point': focus_point, 'exif_info': exif_info,
            'sharpness': sharpness, 'region': region
        }

    def process_files(self, file_paths, progress_callback=None, manual_center=None, cancel_flag=None, crop_size=400):
        from concurrent.futures import ThreadPoolExecutor, as_completed
        self.results = []
        if not file_paths:
            return self.results
        n = len(file_paths); done = [0]
        with ThreadPoolExecutor(max_workers=min(4, n)) as ex:
            futs = {ex.submit(self._process_one, p, manual_center, crop_size): p for p in file_paths}
            for fut in as_completed(futs):
                if cancel_flag and cancel_flag():
                    ex.shutdown(wait=False, cancel_futures=True); break
                r = fut.result()
                self.results.append(r); done[0] += 1
                if progress_callback:
                    progress_callback(done[0], n, r['name'])
        self.results.sort(key=lambda x: x['sharpness'], reverse=True)
        return self.results
    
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

        self.manual_center = None
        self._cancel_event = threading.Event()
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

    def on_dnd_enter_full(self, event):
        self.dnd_overlay.configure(bg=self.GREEN)
        return event.action

    def on_dnd_leave_full(self, event):
        self.dnd_overlay.configure(bg=self.BG_DARK)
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
                     font=("Microsoft YaHei", 11), text_color=self.TEXT_SEC).pack(pady=(2, 12))

        # 拖拽区
        drop = ctk.CTkFrame(center, fg_color=self.CARD_DARK, corner_radius=10, border_width=1,
                            border_color=self.BORDER_DARK)
        drop.pack(fill="x", ipady=40, pady=(0, 10))
        self.drop_frame = tk.Frame(drop, bg=self.CARD_DARK, highlightthickness=0)
        self.drop_frame.place(relx=0, rely=0, relwidth=1, relheight=1)
        self.drop_inner = tk.Frame(self.drop_frame, bg=self.CARD_DARK)
        self.drop_inner.place(relx=0.5, rely=0.5, anchor="center")
        tk.Label(self.drop_inner, text="📸", font=("Segoe UI", 28),
                 bg=self.CARD_DARK, fg=self.TEXT_MUTED).pack(pady=(0, 4))
        tk.Label(self.drop_inner, text="拖拽照片到此处  或  点击下方按钮选择",
                 font=("Microsoft YaHei", 12), bg=self.CARD_DARK, fg=self.TEXT_SEC).pack()
        tk.Label(self.drop_inner, text="JPG / PNG / RAW (ARW · CR2 · NEF · RAF · DNG)",
                 font=("Microsoft YaHei", 8), bg=self.CARD_DARK, fg=self.TEXT_MUTED).pack(pady=(4, 0))
        if self._dnd_ok:
            self.drop_frame.drop_target_register(DND_FILES)
            self.drop_frame.dnd_bind("<<Drop>>", self.on_drop)
            self.drop_frame.dnd_bind("<<DropEnter>>", self.on_drag_enter)
            self.drop_frame.dnd_bind("<<DropLeave>>", self.on_drag_leave)

        sf = ctk.CTkFrame(center, fg_color=self.BG_DARK, corner_radius=0)
        sf.pack(fill="x", pady=(0, 6))
        ctk.CTkLabel(sf, text="裁切区域", font=F, text_color=self.TEXT_SEC).pack(side="left", padx=(0, 6))
        self.crop_slider = ctk.CTkSlider(sf, from_=50, to=2000, variable=self.crop_size,
                                          width=220, button_color=self.GREEN, progress_color=self.GREEN)
        self.crop_slider.pack(side="left", padx=(0, 8))
        self.crop_label = ctk.CTkLabel(sf, text="400x400", font=F, text_color=self.TEXT_PRI, width=50)
        self.crop_label.pack(side="left")
        self.crop_size.trace_add("write", lambda *a: self.crop_label.configure(
            text=f"{self.crop_size.get()}x{self.crop_size.get()}"))
        self.manual_var = ctk.BooleanVar(value=False)
        ctk.CTkSwitch(sf, text="手动框选", variable=self.manual_var,
                      font=("Microsoft YaHei", 11), progress_color=self.GREEN,
                      button_color=self.GREEN, button_hover_color=self.GREEN_HOVER).pack(side="right")

        self.select_btn = ctk.CTkButton(center, text="📁 选择照片文件", command=self.select_files,
                                         font=("Microsoft YaHei", 13),
                                         fg_color=self.GREEN, text_color="#001e2b",
                                         hover_color=self.GREEN_HOVER,
                                         corner_radius=25, height=42, width=240)
        self.select_btn.pack(pady=(0, 6))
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
                                           font=("Microsoft YaHei", 10), text_color=self.TEXT_SEC)
        self.cancel_btn = ctk.CTkButton(self.progress_frame, text="✕ 取消处理", command=self.on_cancel,
                                         font=("Microsoft YaHei", 11),
                                         fg_color=self.DANGER, text_color="white",
                                         hover_color=self.DANGER_HOVER,
                                         corner_radius=25, width=110, height=36)

        bottom = ctk.CTkFrame(main, fg_color=self.BG_DARK, corner_radius=0)
        bottom.pack(side="bottom", fill="x")
        ctk.CTkButton(bottom, text="关于", command=self.show_about,
                      font=("Microsoft YaHei", 10), fg_color="transparent",
                      text_color=self.TEXT_MUTED, hover_color=self.CARD_DARK,
                      corner_radius=8, width=60, height=28).pack(side="right")
        self.status_label = ctk.CTkLabel(bottom, text="✅ 就绪",
                                         font=("Microsoft YaHei", 11), text_color=self.TEXT_SEC)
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
        """Canvas 全图选择器：从鼠标按下点出发，强制正方形"""
        img = self.picker._load_rgb(image_path, as_bgr=True)
        if img is None:
            messagebox.showerror("错误", "无法读取图片进行框选")
            return None
        h, w = img.shape[:2]
        pil_img = PILImage.fromarray(img[:, :, ::-1])

        win = tk.Toplevel(self.root)
        win.title(f"框选比对区域 - {os.path.basename(image_path)}")
        win.state("zoomed")
        win.configure(bg=self.BG_DARK)
        cvs = tk.Canvas(win, bg=self.BG_DARK, highlightthickness=0)
        cvs.pack(fill="both", expand=True)

        bar = tk.Frame(win, bg=self.BG_DARK)
        bar.pack(fill="x", padx=10, pady=4)
        info_var = tk.StringVar(value="从图面按住鼠标画出正方形框选区域")
        tk.Label(bar, textvariable=info_var, bg=self.BG_DARK, fg=self.TEXT_SEC,
                 font=("Microsoft YaHei", 10)).pack(side="left")
        ctk.CTkButton(bar, text="确认", command=lambda: on_enter(),
                      fg_color=self.GREEN, text_color="#001e2b",
                      hover_color=self.GREEN_HOVER,
                      font=("Microsoft YaHei", 10, "bold"),
                      corner_radius=8, width=65, height=30).pack(side="right", padx=4)
        ctk.CTkButton(bar, text="取消",
                      command=lambda: [setattr(win, '_result', None), win.destroy()],
                      fg_color=self.DANGER, text_color="white",
                      hover_color=self.DANGER_HOVER,
                      font=("Microsoft YaHei", 10),
                      corner_radius=8, width=65, height=30).pack(side="right", padx=4)

        fit_scale = 1.0
        ox = oy = 0
        sx = sy = ex = ey = -1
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

        def to_img(cx, cy):
            ix = max(0, min(w - 1, int((cx - ox) / fit_scale)))
            iy = max(0, min(h - 1, int((cy - oy) / fit_scale)))
            return ix, iy

        def render():
            cvs.delete("all")
            sw, sh = int(w * fit_scale), int(h * fit_scale)
            if sw > 0 and sh > 0:
                rsz = pil_img.resize((sw, sh), PILImage.Resampling.NEAREST)
                self._ms_photo = PILImageTk.PhotoImage(rsz)
                cvs.create_image(ox, oy, image=self._ms_photo, anchor="nw")
            if sx >= 0 and ex >= 0:
                rx1, ry1 = ox + sx * fit_scale, oy + sy * fit_scale
                rx2, ry2 = ox + ex * fit_scale, oy + ey * fit_scale
                cvs.create_rectangle(rx1, ry1, rx2, ry2, outline="#00ed64", width=2)
                size_px = max(abs(ex - sx), abs(ey - sy))
                info_var.set(f"正方形 {size_px}×{size_px} px | ESC 取消 | 点击确认")

        def on_press(event):
            nonlocal sx, sy, ex, ey
            sx, sy = to_img(event.x, event.y)
            ex, ey = sx, sy
            render()

        def on_drag(event):
            nonlocal ex, ey
            ex, ey = to_img(event.x, event.y)
            # 正方形：边长 = max(dx, dy)，保持方向
            dx = ex - sx
            dy = ey - sy
            side = max(abs(dx), abs(dy))
            ex = sx + side if dx >= 0 else sx - side
            ey = sy + side if dy >= 0 else sy - side
            if ex < 0 or ex >= w or ey < 0 or ey >= h:
                limit = min(w - 1 - sx if dx >= 0 else sx, h - 1 - sy if dy >= 0 else sy)
                side = min(side, limit)
                ex = sx + side if dx >= 0 else sx - side
                ey = sy + side if dy >= 0 else sy - side
            ex = max(0, min(w - 1, ex))
            ey = max(0, min(h - 1, ey))
            render()

        def on_scroll(event):
            nonlocal fit_scale
            zf = 1.1 if event.delta > 0 else 0.9
            fit_scale = max(0.02, min(fit_scale * zf, 10))
            render()

        def on_enter():
            if sx >= 0 and max(abs(ex - sx), abs(ey - sy)) >= 10:
                cx = (sx + ex) // 2
                cy = (sy + ey) // 2
                side = max(abs(ex - sx), abs(ey - sy))
                win._result = (cx, cy, side)
            win.destroy()

        cvs.bind("<ButtonPress-1>", on_press)
        cvs.bind("<B1-Motion>", on_drag)
        cvs.bind("<ButtonRelease-1>", lambda e: None)
        cvs.bind("<MouseWheel>", on_scroll)
        win.bind("<Escape>", lambda e: [setattr(win, '_result', None), win.destroy()])
        win.bind("<Return>", lambda e: on_enter())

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
        crop_override = self.crop_size.get()
        if self.manual_var.get():
            self.status_label.configure(text="框选比对区域...")
            result = self._select_region_manually(supported[0])
            if result is None:
                self.status_label.configure(text="已取消手动框选，使用自动检测")
            else:
                manual_center = (result[0], result[1])
                if len(result) >= 3 and result[2] >= 20:
                    crop_override = result[2]
                    self.crop_size.set(crop_override)
                self.status_label.configure(text=f"已选定区域 {crop_override}x{crop_override}")

        self._cancel_event.clear()
        self.progress_frame.pack(pady=(10, 0))
        self.progress_bar.pack(pady=(0, 6))
        self.cancel_btn.pack(pady=(0, 6))
        self.progress_label.pack()
        self.status_label.configure(text=f"正在处理 {len(supported)} 张照片...")

        def update_progress(current, total, filename):
            # 从工作线程编组回主线程，避免线程不安全的 GUI 操作
            self.root.after(0, lambda c=current, t=total, f=filename: (
                self.progress_bar.set(c / t),
                self.progress_label.configure(
                    text=f"处理中: {f if len(f) <= 40 else f[:37] + '...'}")
            ))

        def process():
            try:
                results = self.picker.process_files(supported, update_progress,
                                                     manual_center=manual_center,
                                                     cancel_flag=self._cancel_event.is_set,
                                                     crop_size=crop_override)
                if self._cancel_event.is_set():
                    self.root.after(0, lambda: self.on_cancel_done())
                    return
                self.root.after(0, lambda: self.on_process_complete(results))
            except Exception:
                import traceback
                self.root.after(0, lambda: self.on_process_error(traceback.format_exc()))
        threading.Thread(target=process, daemon=True).start()

    def on_cancel(self):
        self._cancel_event.set()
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
        try:
            self.root.unbind_all("<Control-MouseWheel>")
        except Exception:
            pass

    def show_report_view(self, results):
        """内置排名视图 - Ctrl+滚轮切列数，普通滚轮上下滚动"""
        cs = self.crop_size.get()
        self.main_view.pack_forget()
        for w in self.report_view.winfo_children():
            w.destroy()
        rv = self.report_view
        rv.pack(fill="both", expand=True, padx=4, pady=2)

        n = len(results)
        import PIL.ImageTk as PILImageTk

        zoom_cols = [0]
        _resize_timer = [None]
        _cooldown = [False]
        _cooldown_timer = [None]

        def auto_cols():
            w = max(body.winfo_width(), self.root.winfo_width() - 30)
            if w < 500: return 1
            if w < 800: return 2
            if w < 1200: return 3
            if w < 1700: return 4
            return 5

        def get_layout():
            c = zoom_cols[0] if zoom_cols[0] > 0 else auto_cols()
            return c, (n + c - 1) // c

        def calc_px(cols):
            bw = body.winfo_width()
            if bw < 20:
                return 200
            return max(100, (bw - (cols - 1) * 2) // cols - 6)

        # ── 底部按钮 ──
        br = ctk.CTkFrame(rv, fg_color=self.BG_DARK, corner_radius=0)
        br.pack(fill="x", side="bottom", pady=(2, 0))
        btn_frame = ctk.CTkFrame(br, fg_color="transparent", corner_radius=0)
        btn_frame.pack(anchor="center")
        ctk.CTkButton(btn_frame, text="◀ 返回", command=self.show_main_view,
                      font=("Microsoft YaHei", 11), fg_color="transparent",
                      text_color=self.TEXT_SEC, hover_color=self.CARD_DARK,
                      corner_radius=8, width=85, height=30).pack(side="left", padx=3)
        self.keep_btn.pack_forget()
        self.keep_btn = ctk.CTkButton(btn_frame, text="🗑️ 仅保留最清晰",
                                       command=self.on_keep_sharpest_only,
                                       font=("Microsoft YaHei", 13),
                                       fg_color=self.DANGER, text_color="white",
                                       hover_color=self.DANGER_HOVER,
                                       corner_radius=25, height=42, width=240, state="normal")
        self.keep_btn.pack(side="left", padx=3)

        # ── 顶栏 ──
        top = ctk.CTkFrame(rv, fg_color=self.BG_DARK, corner_radius=0)
        top.pack(fill="x", pady=(0, 2))
        top_lbl = ctk.CTkLabel(top, text="", font=("Microsoft YaHei", 10), text_color=self.TEXT_PRI)
        top_lbl.pack(side="left", padx=2)

        # ── 可滚动中间区域 ──
        scroll = ctk.CTkScrollableFrame(rv, fg_color=self.BG_DARK, corner_radius=0)
        scroll.pack(fill="both", expand=True)
        body = ctk.CTkFrame(scroll, fg_color=self.BG_DARK, corner_radius=0)
        body.pack(fill="both", expand=True)

        def build_grid(*_):
            cols, rows = get_layout()
            px = calc_px(cols)

            top_lbl.configure(
                text=f"📸 排名 · {n} 张 · {cols}列{rows}行 · 冠军: {results[0]['name']} · "
                     f"清晰度 {results[0]['sharpness']:.1f} · Ctrl+滚轮切列数")

            for w in body.winfo_children():
                w.destroy()

            gf = ctk.CTkFrame(body, fg_color=self.BG_DARK, corner_radius=0)
            gf.pack(fill="x")
            for i in range(cols):
                gf.grid_columnconfigure(i, weight=1, uniform="col")

            for idx, r in enumerate(results):
                row, col = idx // cols, idx % cols
                card = ctk.CTkFrame(gf, fg_color=self.CARD_DARK, corner_radius=6)
                card.grid(row=row, column=col, padx=1, pady=1, sticky="nsew")

                nc = [self.GREEN, "#a8b3bc", "#cd7f32"][idx] if idx < 3 else self.TEXT_SEC
                ctk.CTkLabel(card, text=f"#{idx+1}", font=("Microsoft YaHei", 11, "bold"),
                             text_color=nc).pack(pady=(2, 0))

                rt = r.get('region')
                arr = np.array(PILImage.fromarray(rt).resize((px, px), PILImage.Resampling.NEAREST)) if rt is not None and rt.shape[:2] != (px, px) else (
                    np.zeros((px, px, 3), dtype=np.uint8) if rt is None else rt)
                pi = PILImage.fromarray(arr)
                ptk = PILImageTk.PhotoImage(pi)
                il = tk.Label(card, image=ptk, bg=self.CARD_DARK, bd=0)
                il.image = ptk
                il.pack(padx=2, pady=1)
                il.bind("<Button-1>",
                        lambda e, p=r['path'], fp=r['focus_point']: self._open_full_image(p, fp, cs))

                ctk.CTkLabel(card, text=r['name'], font=("Microsoft YaHei", 10),
                             text_color=self.TEXT_SEC, wraplength=px-10).pack()
                ctk.CTkLabel(card, text=f"{r['sharpness']:.1f}",
                             font=("Microsoft YaHei", 11, "bold"), text_color=self.GREEN).pack()
                ei = r.get('exif_info', {})
                loc = ei.get('FocusLocation', '')
                if loc and isinstance(loc, str):
                    parts = loc.strip().split()
                    loc_str = f"焦点 ({parts[2]},{parts[3]})" if len(parts) >= 4 else f"焦点 {loc}"
                else:
                    loc_str = f"网格 ({r['focus_point'][0]},{r['focus_point'][1]})"
                ctk.CTkLabel(card, text=loc_str, font=("Microsoft YaHei", 9),
                             text_color=self.TEXT_MUTED).pack(pady=(0, 3))

            # 禁止 Configure 在短时间内触发重建，防止闪烁
            _cooldown[0] = True
            if _cooldown_timer[0] is not None:
                body.after_cancel(_cooldown_timer[0])
            _cooldown_timer[0] = body.after(300, lambda: _cooldown.__setitem__(0, False))

        def apply_zoom(delta_cols):
            if zoom_cols[0] == 0:
                zoom_cols[0] = auto_cols()
            zoom_cols[0] = max(1, min(10, zoom_cols[0] + delta_cols))
            build_grid()

        def on_zoom(event):
            apply_zoom(-1 if event.delta > 0 else 1)

        def on_configure(event):
            if _cooldown[0]:
                return
            if zoom_cols[0] != 0:
                return
            if _resize_timer[0] is not None:
                body.after_cancel(_resize_timer[0])
            _resize_timer[0] = body.after(150, build_grid)

        body.bind("<Configure>", on_configure, add="+")
        self.root.bind_all("<Control-MouseWheel>", on_zoom, add="+")
        build_grid()

    def _region_to_ctk(self, region, size):
        if region is None:
            arr = np.zeros((size, size, 3), dtype=np.uint8)
        else:
            h, w = region.shape[:2]
            arr = np.array(PILImage.fromarray(region).resize((size, size), PILImage.Resampling.NEAREST)) if h != size or w != size else region
        return ctk.CTkImage(PILImage.fromarray(arr), size=(size, size))

    def _open_full_image(self, image_path, focus_point, crop_size):
        """Canvas预览：优先用缓存避免重复解码"""
        cp, cprgb = self.picker._rgb_cache
        if cp == image_path and cprgb is not None:
            img = cprgb[:, :, ::-1].copy()
        else:
            img = self.picker._load_rgb(image_path, as_bgr=True)
        if img is None:
            return
        h, w = img.shape[:2]
        fx, fy = int(focus_point[0]), int(focus_point[1])
        fx = max(0, min(fx, w - 1))
        fy = max(0, min(fy, h - 1))
        pil_img = PILImage.fromarray(img[:, :, ::-1])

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
        bf = ctk.CTkFrame(bar, fg_color="transparent", corner_radius=0)
        bf.pack(side="left", padx=16)
        for label, tgt in [("整图", "fit"), ("裁切处", "crop")]:
            ctk.CTkButton(bf, text=label, fg_color=self.CARD_DARK, text_color=self.TEXT_PRI,
                          hover_color=self.BORDER_DARK,
                          font=("Microsoft YaHei", 10),
                          corner_radius=8, width=75, height=28,
                          command=lambda t=tgt: set_target(t)).pack(side="left", padx=3)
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
            cr = int(crop_size * scale / 2)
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