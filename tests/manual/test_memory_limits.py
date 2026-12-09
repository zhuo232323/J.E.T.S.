# -*- coding: utf-8 -*-
"""记忆文件夹：默认无上限、可调上限、0 表示无上限的离线测试。"""
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hud.memory import LIMIT_RANGES, MemoryError, MemoryStore  # noqa: E402


def check(cond, message):
    if not cond:
        raise AssertionError(message)


def expect_error(fn, text):
    try:
        fn()
    except MemoryError as exc:
        check(text in str(exc), "错误文案不对: %s" % exc)
        return
    raise AssertionError("应当抛出 MemoryError: " + text)


def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "memory"
        settings = Path(tmp) / ".hud" / "memory.json"
        store = MemoryStore(root, settings)
        st = store.status()
        check((st["max_albums"], st["max_searches"], st["max_covers"],
               st["max_failures"]) == (0, 0, 0, 0), "默认应为无上限: %s" % st)
        check(all(st["unlimited"].values()), "默认应全部标记为无上限")
        check(st["auto_prune"] is None, "未清理前不应有清理结果")
        check(st["limit_ranges"]["max_albums"] == [0, 50000], "范围未返回")
        check(LIMIT_RANGES["max_albums"] == (0, 50000), "常量不对")

        # 保存与持久化
        store.set_limits(max_albums=800, max_searches=80,
                         max_covers=400, max_failures=200)
        st = store.status()
        check((st["max_albums"], st["max_searches"], st["max_covers"],
               st["max_failures"]) == (800, 80, 400, 200), "上限未生效")
        check(not any(st["unlimited"].values()), "设置了上限就不应再算无上限")
        saved = json.loads(settings.read_text(encoding="utf-8"))
        check(saved["max_albums"] == 800 and saved["max_failures"] == 200,
              "上限未持久化")
        reopened = MemoryStore(root, settings)
        check(reopened.status()["max_albums"] == 800, "重启后未读取上限")
        reopened.set_enabled(False)
        reopened.set_enabled(True)
        check(reopened.status()["max_covers"] == 400, "开关不应覆盖上限")

        # 0 表示无上限，可以随时切回去并持久化
        store.set_limits(max_albums=0, max_searches=0)
        st = store.status()
        check(st["max_albums"] == 0 and st["max_searches"] == 0, "0 未生效")
        check(st["unlimited"]["max_albums"] and st["unlimited"]["max_searches"],
              "0 应标记无上限")
        saved = json.loads(settings.read_text(encoding="utf-8"))
        check(saved["max_albums"] == 0, "0 未持久化")

        # 非法值：负数、非数字、超过范围
        expect_error(lambda: store.set_limits(max_albums=-1), "0–50000")
        expect_error(lambda: store.set_limits(max_searches="abc"), "必须是整数")
        expect_error(lambda: store.set_limits(max_covers=20001), "0–20000")
        expect_error(lambda: store.set_limits(max_failures=5001), "0–5000")

        # 只传部分字段时其他字段保持不变
        store.set_limits(max_albums=900)
        st = store.status()
        check(st["max_albums"] == 900 and st["max_searches"] == 0, "部分更新不正确")

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "memory"
        settings = Path(tmp) / ".hud" / "memory.json"
        store = MemoryStore(root, settings)
        # 填充超过最小上限的数据
        for i in range(110):
            store.put_album({"id": str(700000 + i), "title": "t%d" % i})
        for i in range(25):
            key = MemoryStore.search_key("site", "q%d" % i, 1, "mr", "a", "0", None)
            store.put_search(key, {"items": []})
        source = Path(tmp) / "cover.jpg"
        source.write_bytes(b"x" * 1024)
        for i in range(105):
            store.put_cover(str(710000 + i), 96, source)
        for i in range(105):
            store.remember_failure(str(720000 + i), "HTTP 503", "test")

        before = store.status()
        check(before["albums"] > 100 and before["searches"] > 20, "填充不足")
        check(before["covers"] > 100 and before["failures"] > 100, "填充不足")

        store.set_limits(max_albums=100, max_searches=20,
                         max_covers=100, max_failures=100)
        after = store.status()
        check(after["albums"] == 100, "车号上限未裁剪: %s" % after["albums"])
        check(after["searches"] == 20, "搜索页上限未裁剪: %s" % after["searches"])
        check(after["covers"] == 100, "封面上限未裁剪: %s" % after["covers"])
        check(after["failures"] == 100, "失败上限未裁剪: %s" % after["failures"])

        # 切回无上限后继续写入不再裁剪
        store.set_limits(max_albums=0)
        for i in range(200000, 200060):
            store.put_album({"id": str(i), "title": "u%d" % i})
        check(store.status()["albums"] == 160, "无上限时不应继续裁剪: %s"
              % store.status()["albums"])

    print("ALL OK")


if __name__ == "__main__":
    main()
