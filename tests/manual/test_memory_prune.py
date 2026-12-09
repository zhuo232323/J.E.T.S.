# -*- coding: utf-8 -*-
"""记忆文件夹：无上限 + 自动清理失效记录的离线测试。"""
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hud.memory import MemoryStore  # noqa: E402


def check(cond, message):
    if not cond:
        raise AssertionError(message)


def main():
    now = time.time()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "memory"
        settings = Path(tmp) / ".hud" / "memory.json"
        store = MemoryStore(root, settings)

        # 1) 默认无上限：塞 60 条也不裁剪
        for i in range(60):
            store.put_album({"id": str(500000 + i), "title": "t%d" % i})
        check(store.status()["albums"] == 60, "无上限时不应裁剪")

        # 2) 过期的详情/搜索页/封面/失败记录/导入记录
        store._albums["600001"] = {
            "id": "600001", "title": "expired", "complete": True,
            "verified_at": now - 40 * 86400, "updated_at": now - 40 * 86400,
        }
        store._albums["600002"] = {
            "id": "600002", "title": "in-library", "complete": True,
            "verified_at": now - 40 * 86400, "updated_at": now - 40 * 86400,
        }
        store._albums["600003"] = {
            "id": "600003", "title": "stale-but-alive", "complete": True,
            "verified_at": now - 10 * 86400, "updated_at": now,
        }
        store._save_albums_locked()

        key = MemoryStore.search_key("site", "old-query", 1, "mr", "a", "0", None)
        store.put_search(key, {"items": []})
        search_file = store.searches_dir / (key + ".json")
        stale = now - 7 * 3600
        os.utime(search_file, (stale, stale))

        cover = store.covers_dir / "710001_96.jpg"
        cover.write_bytes(b"x" * 1024)
        old = now - 91 * 86400
        os.utime(cover, (old, old))

        store._failures["710002"] = {"id": "710002", "reason": "old", "at": now - 31 * 86400}
        store._save_failures_locked()

        (Path(tmp) / "lib").mkdir()
        store._imported["710003"] = {"id": "710003", "target": str(Path(tmp) / "gone")}
        store._imported["710004"] = {"id": "710004", "target": str(Path(tmp) / "lib")}
        store._write_json(store.imported_path, store._imported)

        verified = []
        result = store.prune_expired(
            library_ids=["600002"],
            verify=lambda album_id: verified.append(album_id) or album_id == "600003",
            verify_limit=5,
        )
        removed = result["removed"]
        check("600001" not in store._albums, "过期详情未清理")
        check("600002" in store._albums, "本地库里的详情不应被清理")
        check("600003" not in store._albums, "已下架详情未清理")
        check(removed["albums"] >= 1, "过期详情计数不对: %s" % removed)
        check(removed["gone"] == 1, "下架计数不对: %s" % removed)
        check(verified == ["600003"], "抽查列表不对: %s" % verified)
        check(removed["searches"] == 1, "过期搜索页未清理: %s" % removed)
        check(removed["covers"] == 1, "过期封面未清理: %s" % removed)
        check(removed["failures"] == 1, "过期失败记录未清理: %s" % removed)
        check(removed["imported"] == 1, "失效导入记录未清理: %s" % removed)
        check("710004" in store._imported, "目标仍存在的导入记录被误删")
        check(store.status()["auto_prune"] is not None, "清理结果未写入状态")
        check(store.status()["auto_prune"]["removed"]["gone"] == 1,
              "状态里的清理结果不对")

        # 3) 再清一次没有可删的
        again = store.prune_expired(library_ids=["600002"], verify_limit=0)
        check(sum(again["removed"].values()) == 0, "重复清理不应再删: %s" % again)

        # 4) 显式设置上限后仍会裁剪
        store.set_limits(max_albums=10)
        check(store.status()["albums"] == 10, "设置上限后未裁剪: %s"
              % store.status()["albums"])

    print("ALL OK")


if __name__ == "__main__":
    main()
