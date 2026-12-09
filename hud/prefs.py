# -*- coding: utf-8 -*-
"""界面偏好持久化：把「设置」页里只影响 HUD 自己的选项存到 .hud/prefs.json。

和 option.yml 分开存放，原因：
- option.yml 是 jmcomic 的真实配置，里面有账号密码，不适合塞界面偏好；
- 这些偏好丢了也能跑，读写失败只记日志、绝不阻断启动。
"""
import json
import logging
import os
import threading
from pathlib import Path

LOG = logging.getLogger("jmhud.prefs")

# 允许写入的键（未知键直接忽略，避免前端随手塞垃圾）
# network_mode: 三档网络开关的记忆（direct=显式直连 / system=系统代理 / vpn=VPN 接管 / ""=自定义代理）
# network_fallback: 停掉 VPN 后 option.yml 回落到的模式（此时 VPN 已不可用，写回"system"最稳）
# boss_key: 老板键组合（空串=不启用），保存后立即重新注册
ALLOWED = ("log_level", "library_cover", "network_mode", "network_fallback",
           "boss_key")

NETWORK_MODES = ("direct", "system", "vpn", "")


def clean_network_mode(value):
    """规整网络模式；非法值返回 None（表示不改）。空串是合法的「自定义代理」态。"""
    if value is None:
        return None
    mode = str(value).strip().lower()
    return mode if mode in NETWORK_MODES else None

LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


class Prefs:
    """线程安全的小型 JSON 偏好存储（原子写）。"""

    def __init__(self, path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._data = self._load()

    # ---------- 读写

    def _load(self):
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return raw if isinstance(raw, dict) else {}

    def _save_locked(self):
        payload = {key: value for key, value in self._data.items() if key in ALLOWED}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        os.replace(tmp, self.path)

    def get(self, key, default=None):
        with self._lock:
            return self._data.get(key, default)

    def set(self, key, value):
        if key not in ALLOWED:
            raise ValueError("不支持的偏好项: %s" % key)
        with self._lock:
            self._data[key] = value
            self._save_locked()
            return self._data[key]

    def all(self):
        with self._lock:
            return {key: self._data.get(key) for key in ALLOWED}


def clean_log_level(value):
    """把外部传入的日志级别规整成大写；非法值返回 None（表示不改）。"""
    if value is None:
        return None
    name = str(value).strip().upper()
    return name if name in LOG_LEVELS else None


def clean_bool(value, default=True):
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() not in ("0", "false", "no", "off", "")
    return bool(value)
