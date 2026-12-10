"""统一日志与全局异常兜底。

窗口化 EXE 没有控制台，print 出去的诊断信息会彻底消失。这里把日志落到
data/logs/app.log（滚动 3×1MB），并把未捕获异常（主线程 + 工作线程）记入
日志，同时交给可选的界面回调做提示。
"""

from __future__ import annotations

import logging
import logging.handlers
import sys
import threading
import traceback
from collections.abc import Callable
from types import TracebackType

from .paths import ensure_dir, logs_dir

LOG_FILE_NAME = "app.log"
_MAX_BYTES = 1024 * 1024
_BACKUP_COUNT = 3

_configured = False
_error_callback: Callable[[str], None] | None = None


def setup_logging(level: int = logging.INFO, console: bool | None = None) -> logging.Logger:
    """初始化根日志器；重复调用无副作用。"""
    global _configured
    root = logging.getLogger()
    if _configured:
        return root

    root.setLevel(level)
    fmt = logging.Formatter(
        "%(asctime)s %(levelname)-7s [%(threadName)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    try:
        log_dir = ensure_dir(logs_dir())
        file_handler = logging.handlers.RotatingFileHandler(
            log_dir / LOG_FILE_NAME,
            maxBytes=_MAX_BYTES,
            backupCount=_BACKUP_COUNT,
            encoding="utf-8",
        )
        file_handler.setFormatter(fmt)
        root.addHandler(file_handler)
    except OSError:
        pass  # 目录不可写时退化为「只有控制台」，不能因此挡住启动

    if console is None:
        console = sys.stderr is not None
    if console:
        stream = logging.StreamHandler()
        stream.setFormatter(fmt)
        root.addHandler(stream)

    _configured = True
    return root


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)


def set_error_callback(cb: Callable[[str], None] | None) -> None:
    """注册界面层回调（收到格式化后的异常文本，用于弹 InfoBar）。"""
    global _error_callback
    _error_callback = cb


def _report(exc_type: type[BaseException], exc_value: BaseException | None,
            exc_tb: TracebackType | None, source: str) -> None:
    text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
    logging.getLogger("sharpnesspicker").error("未捕获异常（%s）:\n%s", source, text)
    cb = _error_callback
    if cb is not None:
        try:
            cb(text)
        except Exception:  # 界面回调自身出错不能递归
            logging.getLogger("sharpnesspicker").exception("错误回调失败")


def install_excepthooks() -> None:
    """接管主线程与工作线程的未捕获异常。"""
    previous = sys.excepthook

    def _hook(exc_type: type[BaseException], exc_value: BaseException,
              exc_tb: TracebackType | None) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            previous(exc_type, exc_value, exc_tb)
            return
        _report(exc_type, exc_value, exc_tb, "main")

    sys.excepthook = _hook

    previous_thread_hook = threading.excepthook

    def _thread_hook(args: threading.ExceptHookArgs) -> None:
        if args.exc_type is SystemExit:
            previous_thread_hook(args)
            return
        _report(args.exc_type, args.exc_value, args.exc_traceback,
                f"thread:{args.thread.name if args.thread else '?'}")

    threading.excepthook = _thread_hook


def shutdown_logging() -> None:
    logging.shutdown()
