"""老板键：全局快捷键（Win32 RegisterHotKey），按下隐藏窗口，再按恢复。

只在 Windows 上可用；注册在独立线程里做，窗口不需要焦点。注册失败
（组合键被别的程序占用、系统拒绝）抛 HotkeyError，设置页按 400 提示。
"""

from __future__ import annotations

import ctypes
import logging
import sys
import threading
from ctypes import wintypes

_LOG = logging.getLogger("jmhud.hotkey")

DEFAULT_SPEC = "ctrl+shift+b"

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
ERROR_HOTKEY_ALREADY_REGISTERED = 1409

_MOD_ALIASES = {
    "ctrl": "ctrl", "control": "ctrl",
    "alt": "alt", "option": "alt",
    "shift": "shift",
    "win": "win", "cmd": "win", "meta": "win", "super": "win",
}
_MOD_VALUES = {"ctrl": MOD_CONTROL, "alt": MOD_ALT,
               "shift": MOD_SHIFT, "win": MOD_WIN}
_MOD_ORDER = ("ctrl", "alt", "shift", "win")

_VK_NAMES = {
    "space": 0x20, "enter": 0x0D, "return": 0x0D, "tab": 0x09,
    "esc": 0x1B, "escape": 0x1B, "backspace": 0x08, "delete": 0x2E,
    "del": 0x2E, "insert": 0x2D, "ins": 0x2D, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pagedown": 0x22, "up": 0x26, "down": 0x28,
    "left": 0x25, "right": 0x27, "minus": 0xBD, "equal": 0xBB,
    "comma": 0xBC, "period": 0xBE, "slash": 0xBF, "backslash": 0xDC,
    "semicolon": 0xBA, "apostrophe": 0xDE, "grave": 0xC0,
    "bracketleft": 0xDB, "bracketright": 0xDD,
}


class HotkeyError(ValueError):
    """组合键不合法或注册失败（设置页按 400 提示）。"""


def _vk_of(key):
    if len(key) == 1:
        if "a" <= key <= "z":
            return ord(key.upper())
        if "0" <= key <= "9":
            return ord(key)
    if key in _VK_NAMES:
        return _VK_NAMES[key]
    if key.startswith("f") and key[1:].isdigit():
        number = int(key[1:])
        if 1 <= number <= 24:
            return 0x70 + number - 1
    raise HotkeyError("不支持的按键：%s" % key)


def normalize(spec):
    """把用户输入整理成 `ctrl+alt+b` 形式；空串表示不启用。"""
    text = str(spec or "").strip().lower().replace(" ", "")
    if not text:
        return ""
    mods, keys = [], []
    for part in text.split("+"):
        if not part:
            raise HotkeyError("组合键格式不对：%s" % spec)
        alias = _MOD_ALIASES.get(part)
        if alias:
            if alias not in mods:
                mods.append(alias)
        else:
            keys.append(part)
    if len(keys) != 1:
        raise HotkeyError("组合键必须包含且只包含一个主键")
    key = keys[0]
    _vk_of(key)
    if not mods:
        raise HotkeyError("老板键至少要带一个修饰键（Ctrl/Alt/Shift/Win）")
    ordered = [name for name in _MOD_ORDER if name in mods]
    return "+".join(ordered + [key])


def parse(spec):
    """返回 (modifiers, virtual_key)，供 RegisterHotKey 使用。"""
    text = normalize(spec)
    if not text:
        raise HotkeyError("老板键为空")
    *mods, key = text.split("+")
    modifiers = 0
    for name in mods:
        modifiers |= _MOD_VALUES[name]
    return modifiers, _vk_of(key)


class BossKeyManager:
    """管理一个全局老板键：apply 换键、stop 注销。回调在消息循环线程执行。"""

    def __init__(self, callback):
        self._callback = callback
        self._thread = None
        self._thread_id = 0
        self._spec = ""

    @property
    def spec(self):
        return self._spec

    def apply(self, spec):
        spec = normalize(spec)
        self.stop()
        if not spec:
            return ""
        if sys.platform != "win32":
            raise HotkeyError("老板键仅支持 Windows")
        modifiers, vk = parse(spec)
        ready = threading.Event()
        failure = []

        def loop():
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            self._thread_id = kernel32.GetCurrentThreadId()
            registered = user32.RegisterHotKey(None, 1, modifiers | MOD_NOREPEAT, vk)
            if not registered:
                failure.append(kernel32.GetLastError())
                ready.set()
                return
            ready.set()
            try:
                message = wintypes.MSG()
                while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                    if message.message == WM_HOTKEY:
                        try:
                            self._callback()
                        except Exception as exc:  # noqa: BLE001
                            _LOG.warning("老板键回调失败: %s", exc)
            finally:
                try:
                    user32.UnregisterHotKey(None, 1)
                except Exception:  # noqa: BLE001
                    pass

        self._thread = threading.Thread(target=loop, name="hud-boss-key", daemon=True)
        self._thread.start()
        if not ready.wait(3.0):
            self.stop()
            raise HotkeyError("注册老板键超时")
        if failure:
            code = failure[0]
            self.stop()
            if code == ERROR_HOTKEY_ALREADY_REGISTERED:
                raise HotkeyError("组合键已被其它程序占用：%s" % spec)
            raise HotkeyError("注册老板键失败（错误码 %s）：%s" % (code, spec))
        self._spec = spec
        _LOG.info("老板键已注册: %s", spec)
        return spec

    def stop(self):
        thread = self._thread
        self._thread = None
        self._spec = ""
        if thread is None:
            return
        if sys.platform == "win32":
            try:
                ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            except Exception:  # noqa: BLE001
                pass
        thread.join(2.0)
