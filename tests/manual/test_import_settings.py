# -*- coding: utf-8 -*-
"""设置里的导入上限：校验、落盘、非法值不改 option.yml。"""
import sys
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

import hud.core as core
from hud.core import HudApp


class FakeEvents:
    def __init__(self):
        self.items = []

    def push(self, kind, **data):
        self.items.append({"kind": kind, **data})


class FakeApp:
    base_dir = Path(tempfile.mkdtemp(prefix="jm-import-base-"))
    library_cover = True
    boss_key = ""

    def __init__(self):
        self.events = FakeEvents()
        self.client_impl = "api"
        # save_settings() 会取这把锁把「校验 + 落盘」串起来，再交给 _save_settings
        self._settings_lock = threading.RLock()
        self._save_settings = HudApp._save_settings.__get__(self)

    def option(self):
        return SimpleNamespace(
            client=SimpleNamespace(impl=self.client_impl),
            download=SimpleNamespace(threading=SimpleNamespace(image=8, photo=4)),
        )

    def invalidate(self):
        pass

    def settings(self):
        return HudApp.settings(self)


tmp = Path(tempfile.mkdtemp(prefix="jm-import-settings-"))
option_path = tmp / "option.yml"
option_path.write_text(
    "client:\n  impl: api\ndownload:\n  threading:\n    image: 8\n    photo: 4\n",
    encoding="utf-8",
)
old_option = core.OPTION_PATH
old_settings = core.IMPORT_SETTINGS_PATH
core.OPTION_PATH = option_path
core.IMPORT_SETTINGS_PATH = tmp / "import.json"

try:
    app = FakeApp()
    result = HudApp.save_settings(app, impl="api", image=8, photo=4, import_max=7)
    assert result["import_max"] == 7, result
    assert core._read_import_settings()["max_albums"] == 7
    print("ok - 保存 import_max=7")

    before = option_path.read_text(encoding="utf-8")
    before_settings = core.IMPORT_SETTINGS_PATH.read_text(encoding="utf-8")
    for bad in (-1, 10001, "abc"):
        try:
            HudApp.save_settings(app, impl="api", image=8, photo=4, import_max=bad)
        except ValueError:
            pass
        else:
            raise AssertionError("非法 import_max 没有报错: %r" % (bad,))
    assert option_path.read_text(encoding="utf-8") == before
    assert core.IMPORT_SETTINGS_PATH.read_text(encoding="utf-8") == before_settings
    print("ok - 非法 import_max 报错且不落盘")

    result = HudApp.save_settings(app, impl="api", image=8, photo=4, import_max=0)
    assert result["import_max"] == 0, result
    assert core._read_import_settings()["max_albums"] == 0
    print("ok - 0 表示不限制")
finally:
    core.OPTION_PATH = old_option
    core.IMPORT_SETTINGS_PATH = old_settings

print("ALL OK")
