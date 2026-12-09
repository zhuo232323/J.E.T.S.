# -*- coding: utf-8 -*-
"""JMComic HUD 日志：每次启动独立会话文件、轮转、级别控制、未捕获异常、界面事件桥接。"""
import contextvars
import logging
import os
import sys
import threading
import time
import uuid
from pathlib import Path

LOGGER_NAME = "jmhud"
MAX_BYTES = 2 * 1024 * 1024
BACKUP_COUNT = 5
MAX_SESSION_FILES = 50

REQUEST_ID = contextvars.ContextVar("jmhud_request_id", default="-")
_SESSION_LOCK = threading.Lock()
_SESSION_LOG = None


def new_request_id():
    return uuid.uuid4().hex[:6]


def set_request_id(value):
    return REQUEST_ID.set(value or "-")


def reset_request_id(token):
    try:
        REQUEST_ID.reset(token)
    except Exception:  # noqa: BLE001
        pass


class RequestIdFilter(logging.Filter):
    def filter(self, record):
        if not hasattr(record, "request_id"):
            record.request_id = REQUEST_ID.get()
        return True


def log_dir(state_dir):
    path = Path(state_dir) / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _session_log_path(root_dir):
    """本次进程的日志文件；每个 HUD 启动进程只生成一次。"""
    global _SESSION_LOG
    with _SESSION_LOCK:
        if _SESSION_LOG is None:
            env_path = os.environ.get("JM_HUD_LOG_FILE")
            if env_path:
                candidate = Path(env_path)
            else:
                candidate = Path(root_dir) / (
                    "hud-%s-%s.log" % (time.strftime("%Y%m%d-%H%M%S"), os.getpid()))
            candidate.parent.mkdir(parents=True, exist_ok=True)
            _SESSION_LOG = candidate
        return _SESSION_LOG


def log_file(state_dir):
    """当前进程的会话日志文件（每次启动一个新文件）。"""
    return _session_log_path(log_dir(state_dir))


def _level(value):
    if isinstance(value, int):
        return value
    numeric = getattr(logging, str(value or "INFO").upper(), None)
    if not isinstance(numeric, int):
        raise ValueError("未知日志级别：%s" % value)
    return numeric


def _prune_sessions(folder):
    """只保留最近 MAX_SESSION_FILES 个会话日志（含轮转备份），避免启动越久文件越多。"""
    try:
        files = sorted(
            Path(folder).glob("hud-*.log*"),
            key=lambda item: item.stat().st_mtime,
        )
    except OSError:
        return
    for old in files[:-MAX_SESSION_FILES]:
        try:
            old.unlink()
        except OSError:
            pass


def _report_degraded(target, exc):
    """日志落盘失败时给出可见提示，但不让程序因此起不来。"""
    try:
        if sys.stderr is not None:
            sys.stderr.write("日志无法写入 %s，已降级为仅控制台输出：%s\n" % (target, exc))
    except Exception:  # noqa: BLE001
        pass


class _SessionFileHandler(logging.Handler):
    """按大小轮转的会话日志，任何时候都不把异常抛回 logging。

    Windows 上日志文件常被编辑器、杀软或另一个 logger 句柄占着，标准
    RotatingFileHandler 的 os.rename 会抛 PermissionError；logging 再把
    traceback 打到 stderr，而 pythonw 的 stderr 就指向同一个日志文件，
    于是「写日志 → 轮转失败 → 打印 traceback → 文件更大 → 再轮转失败」
    自我放大（曾出现单次会话 600MB 的日志）。这里三条防线：

    - 轮转失败先尝试原地截断（文件被读方占着也能写），实在不行就放弃
      文件日志，只提示一次；
    - 写入异常只降级，不抛异常，不写 stderr；
    - 连续失败 20 次才彻底停用文件日志，之前的失败自动重试。
    """

    def __init__(self, filename, max_bytes=MAX_BYTES, backup_count=BACKUP_COUNT,
                 encoding="utf-8"):
        super().__init__()
        self.baseFilename = str(filename)
        self.max_bytes = max(64 * 1024, int(max_bytes))
        self.backup_count = max(1, int(backup_count))
        self.encoding = encoding
        self._lock = threading.Lock()
        self._fh = None
        self._size = 0
        self._failures = 0
        self._rotate_failures = 0
        self._degraded = False

    def _open(self):
        self._fh = open(self.baseFilename, "a", encoding=self.encoding, errors="replace")
        try:
            self._size = os.path.getsize(self.baseFilename)
        except OSError:
            self._size = 0

    def _close(self):
        if self._fh is not None:
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None

    def _rotate(self):
        self._close()
        try:
            for index in range(self.backup_count - 1, 0, -1):
                src = "%s.%d" % (self.baseFilename, index)
                dst = "%s.%d" % (self.baseFilename, index + 1)
                if os.path.exists(src):
                    os.replace(src, dst)
            os.replace(self.baseFilename, "%s.1" % self.baseFilename)
        except OSError:
            # 被占用时无法改名：原地截断继续写，保证文件大小有上限。
            # 截断也可能失败（只读共享），连续失败多次才彻底停用文件日志。
            try:
                with open(self.baseFilename, "w", encoding=self.encoding):
                    pass
                self._rotate_failures = 0
            except OSError as exc:
                self._rotate_failures += 1
                if self._rotate_failures >= 20:
                    self._degraded = True
                    _report_degraded(self.baseFilename, exc)
                return
        try:
            self._open()
        except OSError as exc:
            self._degraded = True
            _report_degraded(self.baseFilename, exc)

    def emit(self, record):
        if self._degraded:
            return
        try:
            text = self.format(record) + "\n"
            data = text.encode(self.encoding, "replace")
            with self._lock:
                if self._fh is None:
                    self._open()
                self._fh.write(text)
                self._fh.flush()
                self._size += len(data)
                if self._size >= self.max_bytes:
                    self._rotate()
                self._failures = 0
        except Exception:  # noqa: BLE001 - 日志失败绝不能再触发 logging 报错
            self._close()
            self._failures += 1
            if self._failures >= 20:
                self._degraded = True

    def close(self):
        with self._lock:
            self._close()
        super().close()


def setup(state_dir, level=None):
    """初始化 jmhud 日志。重复调用安全（不会重复加 handler）。

    日志目录不可写（只读介质、权限受限、被杀软占用）时降级为控制台输出，
    而不是在 import 阶段抛 PermissionError 让整个程序起不来。
    """
    numeric = _level(level or os.environ.get("JM_HUD_LOG_LEVEL") or "INFO")

    # 关键：日志写入/轮转失败时 logging 默认会把 traceback 打到 stderr，而
    # pythonw 的 stderr 就指向同一个日志文件，会形成自我放大的刷屏。
    logging.raiseExceptions = False

    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(numeric)
    logger.propagate = False

    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] [%(request_id)s] [%(threadName)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    request_filter = RequestIdFilter()

    # 清理旧会话文件与 handler 是否已存在无关：每次启动都要收敛文件数量。
    folder = None
    try:
        folder = log_dir(state_dir)
        _prune_sessions(folder)
    except OSError as exc:
        _report_degraded(state_dir, exc)

    if not any(getattr(handler, "_jmhud_handler", False) for handler in logger.handlers):
        path = None
        if folder is not None:
            try:
                path = log_file(state_dir)
            except OSError as exc:
                _report_degraded(state_dir, exc)

        file_handler = None
        if path is not None:
            try:
                # 首次写入时才建文件（短命 CLI/测试不会留下 0 字节日志）。
                file_handler = _SessionFileHandler(
                    path, max_bytes=MAX_BYTES, backup_count=BACKUP_COUNT)
            except OSError as exc:
                _report_degraded(path, exc)

        if file_handler is not None:
            file_handler.setFormatter(formatter)
            file_handler.setLevel(logging.DEBUG)
            file_handler.addFilter(request_filter)
            file_handler._jmhud_handler = True
            logger.addHandler(file_handler)

        # 有真实控制台、或文件日志不可用时镜像到 stderr
        # （pythonw 下 stderr 被重定向到文件，跳过避免重复）
        if sys.stderr is not None and (
                file_handler is None or getattr(sys.stderr, "isatty", lambda: False)()):
            console = logging.StreamHandler(sys.stderr)
            console.setFormatter(formatter)
            console.setLevel(logging.DEBUG)
            console.addFilter(request_filter)
            console._jmhud_handler = True
            logger.addHandler(console)

    return logger


def set_level(level):
    numeric = _level(level)
    for name in (LOGGER_NAME, "jmcomic", "jmhud.http", "jmhud.core"):
        logging.getLogger(name).setLevel(numeric)
    logging.getLogger(LOGGER_NAME).info("日志级别切换为 %s", logging.getLevelName(numeric))
    return logging.getLevelName(numeric)


def level_name():
    return logging.getLevelName(logging.getLogger(LOGGER_NAME).level)


def install_exception_hooks(logger=None):
    logger = logger or logging.getLogger(LOGGER_NAME)

    def excepthook(exc_type, exc, tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc, tb)
            return
        logger.error("未捕获异常", exc_info=(exc_type, exc, tb))

    sys.excepthook = excepthook

    def thread_excepthook(args):
        logger.error(
            "线程 %s 未捕获异常",
            getattr(args.thread, "name", "?"),
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    threading.excepthook = thread_excepthook
