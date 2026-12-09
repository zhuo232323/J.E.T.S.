# -*- coding: utf-8 -*-
"""整理文件树的路由 + HudApp 守卫：GET /api/library/tree-organize-scan、
POST /api/library/tree-organize；下载进行中必须拒绝整理。"""
import json
import sys
import threading
import types
import urllib.error
import urllib.request
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from hud import library as library_index  # noqa: E402
from hud.core import HudApp  # noqa: E402
from hud.server import Server  # noqa: E402


class Fake:
    def __init__(self):
        self.calls = []

    def library_tree_organize_scan(self):
        self.calls.append("scan")
        return {"stats": {"rename": 1, "flatten": 2, "flatten_images": 7},
                "has_work": True, "renames": [{"rel": "A", "target": "B"}],
                "flattens": []}

    def library_tree_organize(self):
        self.calls.append("organize")
        return {"applied": True, "stats": {"rename": 1, "flatten": 2},
                "backup": "x", "actions": 3}


def get(url):
    with urllib.request.urlopen(url, timeout=5) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def post(url, payload):
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=5) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


app = Fake()
server = Server(app)
try:
    status, body = get(server.url + "api/library/tree-organize-scan")
    assert status == 200 and body["ok"] is True, (status, body)
    assert body["plan"]["has_work"] is True, body

    status, body = post(server.url + "api/library/tree-organize", {})
    assert status == 200 and body["applied"] is True, (status, body)

    # 扫描只有 GET
    try:
        post(server.url + "api/library/tree-organize-scan", {})
    except urllib.error.HTTPError as error:
        assert error.code == 405, error.code
    else:
        raise AssertionError("POST /api/library/tree-organize-scan 应该 405")

    assert app.calls == ["scan", "organize"], app.calls
finally:
    server.stop()

# ---- HudApp 守卫：下载进行中不许整理
base = Path(tempfile.mkdtemp(prefix="organize-guard-"))
(base / "P测试 [JM900001]").mkdir()
(base / "P测试 [JM900001]" / "001.webp").write_bytes(b"x")

app2 = object.__new__(HudApp)
app2._treefix_lock = threading.RLock()
app2.option = lambda: types.SimpleNamespace(
    dir_rule=types.SimpleNamespace(base_dir=str(base)))
app2.memory = None
app2._treefix_items = lambda: [{"rel": "P测试 [JM900001]", "id": "900001", "count": 1}]

original = library_index.active_downloads
library_index.active_downloads = lambda: 1
try:
    try:
        app2.library_tree_organize()
    except ValueError as exc:
        assert "正在下载" in str(exc), exc
    else:
        raise AssertionError("下载进行中应该拒绝整理")
finally:
    library_index.active_downloads = original

# 没有下载时可以扫描，并且从记忆里取标题
class FakeMemory:
    def albums_snapshot(self):
        return {"900001": {"title": "P测试"}}


app2.memory = FakeMemory()
plan = app2.library_tree_organize_scan()
assert plan["has_work"] is False, plan
assert plan["stats"]["albums"] == 1, plan
print("ALL OK")
