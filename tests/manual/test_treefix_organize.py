# -*- coding: utf-8 -*-
"""整理文件树（离线）：目录名统一为「标题 [JM车号]」、散图/分卷归并到根目录并重编号。

对应 hud/treefix.py 的 organize_scan/organize，以及可还原的 manifest/restore.py。
全部用临时目录，不碰真实下载目录。
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from hud import treefix  # noqa: E402


def touch(base, rel, payload=b"x"):
    path = Path(base) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return path


def files(base):
    out = []
    for current, dirs, names in os.walk(base):
        dirs[:] = sorted(d for d in dirs if d != ".hud-treefix")
        for name in sorted(names):
            out.append(str(Path(current, name).relative_to(base)).replace("\\", "/"))
    return out


base = Path(tempfile.mkdtemp(prefix="treefix-organize-"))

# 1) 名字已经规范、但图片分在章节子目录里
touch(base, "P测试本 [JM900001]/cover.webp", b"cover")
touch(base, "P测试本 [JM900001]/第1话/001.webp", b"a")
touch(base, "P测试本 [JM900001]/第1话/002.webp", b"b")
touch(base, "P测试本 [JM900001]/第2话/001.webp", b"c")
touch(base, "P测试本 [JM900001]/第2话/002.jpg", b"d")
touch(base, "P测试本 [JM900001]/.cache/ignore.webp", b"hidden")
# 2) 目录名和记忆标题不一致，需要改名；图片也在子目录里
touch(base, "旧名字 [JM900002]/a/001.webp", b"e")
touch(base, "旧名字 [JM900002]/b/002.webp", b"f")
(base / "旧名字 [JM900002]/空目录").mkdir(parents=True)
# 3) 已经规整的单章本子，不该动
touch(base, "干净本 [JM900003]/001.webp", b"g")
touch(base, "干净本 [JM900003]/002.webp", b"h")

items = [
    {"rel": "P测试本 [JM900001]", "id": "900001", "count": 6},
    {"rel": "旧名字 [JM900002]", "id": "900002", "count": 2},
    {"rel": "干净本 [JM900003]", "id": "900003", "count": 2},
]
titles = {"900001": "P测试本", "900002": "正确标题"}

before = files(base)

plan = treefix.organize_scan(base, items, titles)
stats = plan["stats"]
assert stats["albums"] == 3, stats
assert stats["rename"] == 1, stats
assert stats["flatten"] == 2, stats
assert stats["flatten_images"] == 7, stats
assert plan["has_work"], plan
assert plan["renames"][0]["target"] == "正确标题 [JM900002]", plan["renames"]
flatten_rels = sorted(row["rel"] for row in plan["flattens"])
assert flatten_rels == ["P测试本 [JM900001]", "旧名字 [JM900002]"], flatten_rels
print("OK scan")

# dry_run 不动文件
planned = treefix.organize(base, items, titles, dry_run=True)
assert planned["applied"] is False, planned
assert files(base) == before, "dry_run 不能改动文件"
print("OK dry_run")

result = treefix.organize(base, items, titles)
assert result["applied"] is True, result
assert result["report"]["errors"] == [], result["report"]
after = files(base)
print("after:", after)

# 目录名统一
assert "正确标题 [JM900002]/0001.webp" in after, after
assert "旧名字 [JM900002]/0001.webp" not in after, after
# 散图归并到根目录并按顺序重编号，子目录被清掉
album_images = sorted(name for name in after
                      if name.startswith("P测试本 [JM900001]/") and ".cache/" not in name)
assert album_images == [
    "P测试本 [JM900001]/0001.webp",
    "P测试本 [JM900001]/0002.webp",
    "P测试本 [JM900001]/0003.webp",
    "P测试本 [JM900001]/0004.webp",
    "P测试本 [JM900001]/0005.jpg",
], after
assert not any(name.startswith("P测试本 [JM900001]/第") for name in after), after
# 隐藏目录不动
assert "P测试本 [JM900001]/.cache/ignore.webp" in after, after
# 已规整的本子不动
assert "干净本 [JM900003]/001.webp" in after and "干净本 [JM900003]/002.webp" in after, after
print("OK organize")

# 整理完再扫一次：目录名已统一、子目录已清空，不该再有工作
again = treefix.organize_scan(base, items, titles)
assert again["has_work"] is False, again
assert not [row for row in again["flattens"] if row["rel"] == "干净本 [JM900003]"], again
print("OK clean again")

# 清单与还原脚本
manifest_path = Path(result["backup"]) / "manifest.json"
assert manifest_path.is_file(), result["backup"]
manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
ops = [action["op"] for action in manifest["actions"]]
assert "rename_dir" in ops and "flatten" in ops, ops
restore = Path(result["backup"]) / "restore.py"
assert restore.is_file(), result["backup"]
proc = subprocess.run([sys.executable, "-X", "utf8", str(restore)],
                      capture_output=True, text=True)
assert proc.returncode == 0, proc.stderr
restored = files(base)
assert sorted(restored) == sorted(before), (sorted(before), sorted(restored))
print("OK restore")

# 目录不存在时报错
try:
    treefix.organize_scan(base / "not-exist", items)
except treefix.TreeFixError as exc:
    assert "不存在" in str(exc), exc
else:
    raise AssertionError("目录不存在应该抛 TreeFixError")
print("OK missing base")

print("TREEFIX ORGANIZE OK")
