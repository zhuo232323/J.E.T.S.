# -*- coding: utf-8 -*-
"""导入扫描/运行 HTTP 路由测试。"""
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from hud.server import Server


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
        self.scan_call = None
        self.run_call = None

    def analyze_imports(self, paths, smart=True):
        self.scan_call = (paths, smart)
        return {"items": [{"source": paths[0], "ok": True}], "smart": smart}

    def start_import(self, paths, items, smart=True, skip_existing=True):
        self.run_call = (paths, items, smart, skip_existing)
        return {"id": "import-test", "smart": smart,
                "skipped_existing": skip_existing}

    def save_settings(self, impl, image, photo, import_max=None, append_id=None,
                      library_cover=None, boss_key=None):
        self.settings_call = (impl, image, photo, import_max, append_id)
        return {"impl": impl, "image": image, "photo": photo,
                "import_max": import_max, "append_id": append_id,
                "library_cover": library_cover, "boss_key": boss_key}

    def append_library_ids(self, rels=None):
        self.append_call = rels
        return {"counts": {"renamed": 1}, "unresolved": [],
                "renamed": [{"from": "a", "to": "a [JM1]"}],
                "skipped": []}


app = Fake()
server = Server(app)
try:
    status, body = post(server.url + "api/library/import/scan", {
        "paths": ["F:/inbox"], "smart": False,
    })
    assert status == 200 and body["items"][0]["ok"] is True, (status, body)
    assert app.scan_call == (["F:/inbox"], False), app.scan_call
    print("OK scan smart=false")

    status, body = post(server.url + "api/library/import/scan", {
        "paths": ["F:/inbox"],
    })
    assert status == 200 and body["smart"] is True, (status, body)
    assert app.scan_call == (["F:/inbox"], True), app.scan_call
    print("OK scan smart defaults true")

    status, body = post(server.url + "api/library/import/run", {
        "paths": ["F:/inbox"], "items": [], "smart": True,
    })
    assert status == 200 and body["ok"] is True, (status, body)
    assert app.run_call == (["F:/inbox"], [], True, True), app.run_call
    print("OK run skip_existing defaults true")

    status, body = post(server.url + "api/library/import/run", {
        "paths": ["F:/inbox"], "items": [], "smart": False,
        "skip_existing": False,
    })
    assert status == 200, (status, body)
    assert app.run_call == (["F:/inbox"], [], False, False), app.run_call
    print("OK run skip_existing false")

    status, body = post(server.url + "api/settings", {
        "impl": "api", "image": 8, "photo": 4, "import_max": 7,
        "append_id": False,
    })
    assert status == 200 and body["settings"]["import_max"] == 7, (status, body)
    assert app.settings_call == ("api", 8, 4, 7, False), app.settings_call
    print("OK settings import_max")

    status, body = post(server.url + "api/library/append-ids", {
        "rels": ["标题甲"],
    })
    assert status == 200 and body["result"]["counts"]["renamed"] == 1, (status, body)
    assert app.append_call == ["标题甲"], app.append_call
    print("OK library append ids")
finally:
    server.stop()

print("ALL OK")
