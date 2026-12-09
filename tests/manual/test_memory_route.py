# -*- coding: utf-8 -*-
"""记忆文件夹 HTTP 路由测试。"""
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from hud.server import Server  # noqa: E402


def get(url):
    with urllib.request.urlopen(url, timeout=5) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def post(url, payload):
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


class Fake:
    def __init__(self):
        self.enabled = True
        self.albums = 3
        self.searches = 2
        self.covers = 4
        self.limits = None

    def memory_status(self):
        return {
            "enabled": self.enabled,
            "path": r"F:\其它\AAA\JMComic\memory",
            "albums": self.albums,
            "searches": self.searches,
            "covers": self.covers,
            "size": 12345,
            "size_human": "12.1 KB",
            "album_ttl_hours": 720.0,
            "search_ttl_hours": 6.0,
        }

    def set_memory_enabled(self, enabled):
        self.enabled = bool(enabled)
        return self.memory_status()

    def set_memory_limits(self, max_albums=None, max_searches=None,
                          max_covers=None, max_failures=None):
        self.limits = (max_albums, max_searches, max_covers, max_failures)
        return self.memory_status()

    def clear_memory(self):
        self.albums = self.searches = self.covers = 0
        return self.memory_status()

    def prune_memory(self, verify_limit=12):
        removed = {"albums": 1, "searches": 2, "covers": 0,
                   "failures": 0, "imported": 0, "gone": 0}
        self.albums = 2
        self.searches = 0
        return {"at": 1765300000, "removed": removed, "gone_ids": []}


app = Fake()
server = Server(app)
try:
    status, body = get(server.url + "api/memory")
    assert status == 200 and body["albums"] == 3, (status, body)
    print("OK GET /api/memory")

    status, body = post(server.url + "api/memory/settings", {"enabled": False})
    assert status == 200 and body["ok"] is True, (status, body)
    assert body["memory"]["enabled"] is False, body
    print("OK POST /api/memory/settings")

    status, body = post(server.url + "api/memory/limits", {
        "max_albums": 800, "max_searches": 80,
        "max_covers": 400, "max_failures": 200,
    })
    assert status == 200 and body["ok"] is True, (status, body)
    assert app.limits == (800, 80, 400, 200), app.limits
    print("OK POST /api/memory/limits")

    status, body = post(server.url + "api/memory/clear", {})
    assert status == 200 and body["ok"] is True, (status, body)
    assert body["memory"]["albums"] == 0 and body["memory"]["covers"] == 0, body
    print("OK POST /api/memory/clear")

    app.albums, app.searches = 3, 2
    status, body = post(server.url + "api/memory/prune", {})
    assert status == 200 and body["ok"] is True, (status, body)
    assert body["prune"]["removed"]["searches"] == 2, body
    assert body["memory"]["albums"] == 2, body
    print("OK POST /api/memory/prune")
finally:
    server.stop()

print("ALL OK")
