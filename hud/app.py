# -*- coding: utf-8 -*-
"""JMComic HUD 启动器：本地服务 + 无边框置顶 WebView2 窗口。"""
import ctypes
import logging
import os
import sys
import time
from pathlib import Path

# 窗口化运行（PyInstaller --windowed）时 stdout/stderr 为 None，先重定向到日志，
# 避免 jmcomic 的 StreamHandler 报错。
_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parent if not getattr(sys, "frozen", False) else Path(sys.executable).resolve().parent
_STATE = _ROOT / ".hud"
_STATE.mkdir(parents=True, exist_ok=True)

# 日志独立目录：每次启动生成一个新的会话日志，并把启动期 stderr 写到同一个文件。
_LOG_DIR = _ROOT / "logs"
_LOG_DIR.mkdir(parents=True, exist_ok=True)
_SESSION_LOG = os.environ.get("JM_HUD_LOG_FILE")
if not _SESSION_LOG:
    _SESSION_LOG = str(_LOG_DIR / (
        "hud-%s-%s.log" % (time.strftime("%Y%m%d-%H%M%S"), os.getpid())))
os.environ["JM_HUD_LOG_FILE"] = _SESSION_LOG
try:
    _log = open(_SESSION_LOG, "a", encoding="utf-8", buffering=1)
except OSError:
    _log = open(os.devnull, "w", encoding="utf-8")
if sys.stdout is None:
    # 标准输出直接丢弃：jmcomic 的默认 StreamHandler 会往 stdout 打印一份原始格式日志，
    # 若指向会话日志就会和本程序的 handler 重复输出。
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    # 错误输出仍然落到会话日志，便于抓崩溃堆栈。
    sys.stderr = _log

if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

# 允许用系统 Python（或任何 Python）直接运行：把项目源码、工具和 venv 依赖加入 sys.path。
_VENV = _ROOT / ".venv"
for _path in (_ROOT, _ROOT / "src", _ROOT / "_tools", _VENV / "Lib" / "site-packages"):
    if _path.is_dir() and str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import webview  # noqa: E402

from hud import core, logging_setup  # noqa: E402
from hud.core import HudApp  # noqa: E402
from hud.server import Server  # noqa: E402

LOG = logging.getLogger("jmhud.app")


def _fatal(message):
    try:
        ctypes.windll.user32.MessageBoxW(0, message, "JMComic HUD", 0x10)
    except Exception:  # noqa: BLE001
        print(message)
    sys.exit(1)


_MUTEX = None


def _single_instance():
    """同名 mutex 防止开多个 HUD 共写 option.yml / 日志。"""
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.CreateMutexW(None, False, "Local\\JMComicHUD_SingleInstance")
        if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            ctypes.windll.user32.MessageBoxW(
                0, "JMComic HUD 已经在运行。", "JMComic HUD", 0x40)
            return None
        return handle
    except Exception:  # noqa: BLE001
        LOG.exception("创建单实例互斥量失败，继续启动")
        return True


def main():
    global _MUTEX
    debug = "--debug" in sys.argv
    if debug:
        logging_setup.set_level("DEBUG")
        LOG.info("DEBUG 模式已开启（--debug）")
    _MUTEX = _single_instance()
    if _MUTEX is None:
        return
    if not core.OPTION_PATH.is_file():
        _fatal("找不到配置文件：\n%s\n\n请把 JMComicHUD.exe 放在 JMComic 项目根目录（与 option.yml 同级）。"
               % core.OPTION_PATH)

    app = HudApp()
    server = Server(app)

    cdp_port = os.environ.get("JM_HUD_CDP")
    if cdp_port:
        try:
            webview.settings["REMOTE_DEBUGGING_PORT"] = int(cdp_port)
        except Exception:  # noqa: BLE001
            pass

    window = webview.create_window(
        "JM HUD",
        url=server.url,
        width=940,
        height=660,
        # 建窗时用精简尺寸（520x84），页面加载后由 core.window_action 把普通模式的
        # 最小高度提到 NORMAL_MIN_SIZE，切精简时再压回 84，避免 .main 被挤成 0。
        min_size=core.COMPACT_MIN_SIZE,
        frameless=True,
        easy_drag=True,
        on_top=True,
        transparent=True,
        background_color="#000000",
        resizable=True,
        shadow=True,
        text_select=False,
    )
    app.window = window
    app.start_boss_key()

    profile = _STATE / "webview"
    profile.mkdir(parents=True, exist_ok=True)
    try:
        webview.start(
            debug=debug,
            storage_path=str(profile),
            private_mode=False,
            icon=str(_HERE / "icon.ico") if (_HERE / "icon.ico").is_file() else None,
        )
    finally:
        app.shutdown()
        server.stop()


if __name__ == "__main__":
    main()
