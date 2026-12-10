"""ExifTool 集成：能力探测、常驻会话（-stay_open）、批量读取与一次性兜底。

会话进程是惰性创建的——导入本模块不会启动任何子进程。
"""

from __future__ import annotations

import atexit
import json
import os
import queue
import subprocess
import sys
import threading
import time

from ..core.logging import get_logger
from ..core.paths import resource_dir

log = get_logger(__name__)

_EXE_NAMES = ("exiftool.exe", "exiftool(-k).exe")
_EXIFTOOL_PATH: str | None = None
_EXIFTOOL_LOCK = threading.Lock()


def _scan(root: str, depth: int = 2) -> str | None:
    """在 root 及其子目录（最多 depth 层）里找 exiftool 可执行文件。"""
    if not os.path.isdir(root):
        return None
    for name in _EXE_NAMES:
        candidate = os.path.join(root, name)
        if os.path.exists(candidate):
            return candidate
    if depth <= 0:
        return None
    try:
        entries = os.listdir(root)
    except OSError:
        return None
    for entry in entries:
        sub = os.path.join(root, entry)
        if os.path.isdir(sub):
            found = _scan(sub, depth - 1)
            if found:
                return found
    return None


def find_exiftool_path(refresh: bool = False) -> str | None:
    """定位 exiftool（解压目录 / 程序目录 / 其子目录），结果缓存。"""
    global _EXIFTOOL_PATH
    with _EXIFTOOL_LOCK:
        if _EXIFTOOL_PATH and not refresh:
            return _EXIFTOOL_PATH
        # 开发时为仓库根（含 exiftool-13.58_64/），打包后为 _MEIPASS
        found = _scan(str(resource_dir()))
        if not found and getattr(sys, "frozen", False):
            found = _scan(os.path.dirname(sys.executable))
        _EXIFTOOL_PATH = found
        if found:
            log.info("ExifTool: %s", found)
        else:
            log.warning("未找到 ExifTool，将退化为整图模式 / 无 EXIF 信息")
        return found


class ExifToolSession:
    """常驻 ExifTool 进程（-stay_open 模式），线程安全。

    相比每张/每批 spawn 一次子进程（Windows 约 50~150ms/次），
    常驻会话把 EXIF 读取变成一次 stdin 往返。响应超时或进程崩溃时
    自动重启并重试一次；彻底失败由调用方退回一次性子进程兜底。
    """
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._proc: subprocess.Popen[str] | None = None
        self._lines: queue.Queue[str | None] | None = None

    def _spawn(self) -> bool:
        global _EXIFTOOL_PATH
        if not _EXIFTOOL_PATH:
            _EXIFTOOL_PATH = find_exiftool_path()
        if not _EXIFTOOL_PATH:
            return False
        try:
            self._proc = subprocess.Popen(
                [_EXIFTOOL_PATH, '-stay_open', 'True', '-@', '-'],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True, encoding='utf-8',
                errors='replace',
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except Exception:
            self._proc = None
            return False
        # charset=utf8：保证中文等非 ASCII 路径经 stdin 参数传递不乱码
        self._lines = queue.Queue()
        t = threading.Thread(target=self._pump, daemon=True)
        t.start()
        return True

    def _pump(self) -> None:
        """后台线程：持续把 stdout 行灌入队列，供带超时的同步读取。"""
        proc, lines = self._proc, self._lines
        if proc is None or proc.stdout is None or lines is None:
            return
        try:
            for line in proc.stdout:
                lines.put(line.rstrip('\r\n'))
        except (OSError, ValueError):
            log.debug("ExifTool 输出管道中断", exc_info=True)
        finally:
            lines.put(None)  # EOF 标记

    def _alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _kill(self) -> None:
        try:
            if self._proc is not None and self._proc.poll() is None:
                self._proc.kill()
        except Exception:
            pass
        self._proc = None

    def read_json(self, args: list[str], timeout: float = 60.0) -> list[dict] | None:
        """发送一条查询（如 ['-json', path1, path2...]），返回解析后的列表。

        失败返回 None（调用方自行兜底）；查询成功但无条目返回 []。
        """
        with self._lock:
            for attempt in range(2):  # 首次失败 → 重启 → 重试一次
                if not self._alive() and not self._spawn():
                    return None
                try:
                    proc, lines = self._proc, self._lines
                    w = proc.stdin if proc is not None else None
                    if w is None or lines is None:
                        return None
                    w.write('-charset\nfilename=utf8\n')  # 中文等非 ASCII 路径
                    for a in args:
                        w.write(str(a) + '\n')
                    w.write('-execute\n')
                    w.flush()
                    out = []
                    deadline = time.monotonic() + timeout
                    while True:
                        remain = deadline - time.monotonic()
                        if remain <= 0:
                            raise TimeoutError('exiftool 响应超时')
                        line = lines.get(timeout=remain)
                        if line is None:
                            raise IOError('exiftool 进程已退出')
                        if line.strip() == '{ready}':
                            break
                        out.append(line)
                    text = '\n'.join(out).strip()
                    return json.loads(text) if text else []
                except Exception:
                    self._kill()
            return None

    def close(self) -> None:
        with self._lock:
            proc = self._proc
            try:
                if proc is not None and proc.poll() is None and proc.stdin is not None:
                    proc.stdin.write('-stay_open\nFalse\n')
                    proc.stdin.flush()
                    proc.wait(timeout=2)
            except Exception:
                log.debug("关闭 ExifTool 会话失败，强制结束", exc_info=True)
            self._kill()



# ── 模块级会话（惰性创建，导入本模块不会启动进程）──────────────
_SESSION: ExifToolSession | None = None
_SESSION_LOCK = threading.Lock()


def session() -> ExifToolSession:
    """取全局常驻会话；首次调用时才 spawn 子进程。"""
    global _SESSION
    with _SESSION_LOCK:
        if _SESSION is None:
            _SESSION = ExifToolSession()
            atexit.register(_SESSION.close)
        return _SESSION


def close_session() -> None:
    global _SESSION
    with _SESSION_LOCK:
        if _SESSION is not None:
            _SESSION.close()
            _SESSION = None


# ── 对外读取接口 ───────────────────────────────────────────────
_LEGACY_CHUNK_FILES = 400   # 常驻会话单次查询的文件数上限（控制输出体积）
_LEGACY_CMD_BUDGET = 7000   # 一次性子进程的近似命令行长度上限（字符）


def read_metadata(image_path: str) -> dict | None:
    """读单张照片的 EXIF；会话不可用时退回一次性子进程。"""
    try:
        data = session().read_json(["-json", image_path], timeout=30)
        if data:
            return data[0]
        if data == []:
            return None  # 会话正常但文件无条目
    except Exception:
        log.debug("常驻会话读取失败，退回一次性子进程: %s", image_path, exc_info=True)
    exe = find_exiftool_path()
    if not exe:
        return None
    try:
        proc = subprocess.run(
            [exe, "-json", image_path], capture_output=True, text=True, timeout=30,
            stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return json.loads(proc.stdout)[0]
    except (OSError, ValueError, IndexError):
        log.warning("一次性子进程读取 EXIF 失败: %s", image_path, exc_info=True)
        return None


def read_metadata_batch(paths: list[str]) -> dict[str, dict]:
    """批量读 EXIF，返回 {规范化路径: 条目}。优先常驻会话，失败退回分块子进程。"""
    cache: dict[str, dict] = {}
    norm_paths = [os.path.normpath(p) for p in paths]
    all_ok = True
    for i in range(0, len(norm_paths), _LEGACY_CHUNK_FILES):
        try:
            data = session().read_json(["-json"] + norm_paths[i:i + _LEGACY_CHUNK_FILES], timeout=90)
        except Exception:
            data = None
        if data:
            for entry in data:
                src = entry.get("SourceFile", "")
                if src:
                    cache[os.path.normpath(src)] = entry
        elif data is None:
            all_ok = False
    if all_ok or cache:
        return cache
    return _read_metadata_batch_legacy(norm_paths)


def _read_metadata_batch_legacy(paths: list[str]) -> dict[str, dict]:
    """旧实现兜底：按命令行长度分块，每块 spawn 一次进程。"""
    exe = find_exiftool_path()
    if not exe:
        return {}
    cache: dict[str, dict] = {}
    batch: list[str] = []

    def _flush(chunk: list[str]) -> None:
        if not chunk:
            return
        try:
            proc = subprocess.run(
                [exe, "-json"] + chunk, capture_output=True, text=True, timeout=60,
                stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW,
            )
            for entry in json.loads(proc.stdout):
                cache[os.path.normpath(entry.get("SourceFile", ""))] = entry
        except (OSError, ValueError):
            log.warning("批量兜底读取失败，跳过 %d 张", len(chunk), exc_info=True)

    for path in paths:
        if len(" ".join(batch + [path])) > _LEGACY_CMD_BUDGET:
            _flush(batch)
            batch = [path]
        else:
            batch.append(path)
    _flush(batch)
    return cache


def read_capture_times(files: list[str]) -> dict[str, float]:
    """读一组照片的 DateTimeOriginal，返回 {路径: 时间戳}。失败项不出现。"""
    import datetime

    time_map: dict[str, float] = {}
    for i in range(0, len(files), _LEGACY_CHUNK_FILES):
        try:
            data = session().read_json(
                ["-json", "-DateTimeOriginal"] + list(files[i:i + _LEGACY_CHUNK_FILES]), timeout=120)
        except Exception:
            log.warning("读取拍摄时间失败（第 %d 批）", i // _LEGACY_CHUNK_FILES + 1, exc_info=True)
            continue
        for entry in data or []:
            raw = entry.get("DateTimeOriginal", "")
            if not raw:
                continue
            try:
                time_map[entry["SourceFile"]] = datetime.datetime.strptime(
                    raw, "%Y:%m:%d %H:%M:%S").timestamp()
            except (ValueError, KeyError):
                continue
    return time_map
