"""离线修复并整理下载目录树：修复（合并重复车号、去重、清空目录）与整理（统一命名、规范页号）。

修复与整理都只动「下载目录之内」、且都留退路：

- **重复车号**（同一个 JM 号出现在多个顶层目录）：选图片最多的那份作为保留目录，
  另一份里的文件按内容哈希比对——保留目录已有同样内容的跳过，独有的文件移进保留目录
  （同名不同内容时加 `~2` 后缀），剩下的空目录收掉，非图片杂项整目录移入隔离区。
- **同一个本子内的重复文件**（内容完全相同、路径不同，常见于繁体/简体两份拷贝、
  同一话被下载两次）：保留层级最浅的一份，其余移入隔离区。
- **空目录**：自底向上删掉一个文件都没有的目录（记录在清单里，可恢复）。
- **整理**：目录名统一成「标题 [JM车号]」；每个直接放图片的目录（本子根目录或各章节）
  里的图片名规范成 `00001.webp` 这样的 5 位补零页号。**保留章节/分卷目录结构，不把章节
  图片拍平到本子根目录**；页号保持原页码、缺页保留空洞（不重排），这样「修复缺失页」
  仍能按页码对齐；只有混入非数字名或同号不同后缀时才按顺序重编 1..N。
- **一键修复并整理**（`maintain`）：按 修复 → 整理 顺序，在同一个备份里完成。

所有被移除的文件先移到 `<下载目录>/.hud-treefix/<时间戳>/quarantine/`，
改名/移动动作写进 `manifest.json` + `restore.py`；空目录只记录、不入隔离区（本来就没有内容）。
隔离目录以 `.` 开头，库扫描会跳过，不会出现在库里。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
from pathlib import Path

from jmcomic.common import fix_windir_name

from .library import strip_mark

IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp", ".gif")
QUARANTINE_DIR = ".hud-treefix"
CHUNK = 1 << 20
MAX_LIST = 200


class TreeFixError(ValueError):
    """参数不合法或当前不允许修复，接口按 HTTP 400 返回。"""


# ---------------------------------------------------------------- 基础工具


def _is_image(path):
    return Path(path).suffix.lower() in IMAGE_SUFFIXES


def _sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


def _walk_files(root):
    """目录下所有文件（跳过隔离区与隐藏目录），按路径排序，结果稳定。"""
    root = Path(root)
    found = []
    for current, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        base = Path(current)
        for name in sorted(files):
            path = base / name
            if path.is_file():
                found.append(path)
    return found


def _image_count(path):
    count = 0
    for item in _walk_files(path):
        if _is_image(item):
            count += 1
    return count


def _rel(path, base):
    return Path(path).relative_to(base).as_posix()


def _inside(base, path):
    try:
        Path(path).relative_to(base)
        return True
    except ValueError:
        return False


def _mtime(path):
    try:
        return max(Path(path).stat().st_mtime, 0)
    except OSError:
        return 0


def human_size(size):
    size = float(size or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return ("%d %s" if unit == "B" else "%.1f %s") % (size, unit)
        size /= 1024.0
    return "%.1f TB" % size


# ---------------------------------------------------------------- 计划


def _album_rows(base, items):
    """把库条目整理成 {rel, id, images}，并补上目录 mtime。"""
    rows = []
    for item in items:
        rel = str(item.get("rel") or "").strip().strip("/\\")
        if not rel:
            continue
        path = base / rel
        if not path.is_dir():
            continue
        rows.append({
            "rel": rel,
            "id": str(item.get("id") or "").strip(),
            "images": int(item.get("count") or 0),
            "mtime": _mtime(path),
        })
    return rows


def _pick_keep(rows):
    """保留哪一份：图片最多 > 路径最短 > 最近修改 > 路径字典序。"""
    return sorted(rows, key=lambda row: (-row["images"], len(row["rel"]),
                                         -row["mtime"], row["rel"]))[0]


def _groups_by_id(rows):
    grouped = {}
    for row in rows:
        if not row["id"]:
            continue
        grouped.setdefault(row["id"], []).append(row)
    return [group for group in grouped.values() if len(group) > 1]


def _dirs_with_images(album_dir):
    """本子里直接放图片的子目录（不含本子根目录）。"""
    found = []
    try:
        entries = sorted(Path(album_dir).iterdir(), key=lambda row: row.name)
    except OSError:
        return found
    for entry in entries:
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        if any(_is_image(child) for child in entry.iterdir()
               if child.is_file()):
            found.append(entry)
    return found


def _dup_id_plan(base, base_rows):
    groups = []
    for group in _groups_by_id(base_rows):
        rows = sorted(group, key=lambda row: row["rel"])
        keep = _pick_keep(rows)
        others = [row for row in rows if row["rel"] != keep["rel"]]
        groups.append({
            "id": keep["id"],
            "keep": keep["rel"],
            "keep_images": keep["images"],
            "others": [{"rel": row["rel"], "images": row["images"]} for row in others],
        })
    return groups


def _content_dup_plan(base, base_rows, dup_ids):
    """同一个本子里的内容重复文件。只查「有多个图片目录」或「重复车号」的本子。"""
    target = {}
    dup_rels = {group["id"] for group in dup_ids}
    for row in base_rows:
        path = base / row["rel"]
        has_subdirs = bool(_dirs_with_images(path))
        if not has_subdirs and row["id"] not in dup_rels:
            continue
        target[row["rel"]] = row

    findings = []
    for rel, row in target.items():
        album = base / rel
        seen = {}
        drops = []
        for path in _walk_files(album):
            if not _is_image(path):
                continue
            try:
                digest = _sha256(path)
                size = path.stat().st_size
            except OSError:
                continue
            first = seen.get(digest)
            if first is None:
                seen[digest] = (path, size)
                continue
            drops.append({"rel": _rel(path, base), "size": size})
        if drops:
            findings.append({
                "album": rel,
                "id": row["id"],
                "drops": drops[:MAX_LIST],
                "drop_count": len(drops),
                "size": sum(item["size"] for item in drops),
                "size_human": human_size(sum(item["size"] for item in drops)),
            })
    return findings


def _keep_list(rows):
    """前端最多展示 MAX_LIST 条明细，统计仍按总数。"""
    return rows[:MAX_LIST]


def scan(base, items):
    """只读扫描，返回计划（不改动任何文件）。"""
    base = Path(base)
    if not base.is_dir():
        raise TreeFixError("下载目录不存在：%s" % base)
    rows = _album_rows(base, items)
    dup_ids = _dup_id_plan(base, rows)
    content = _content_dup_plan(base, rows, dup_ids)
    empties = []

    def walk(current, root):
        try:
            entries = sorted(current.iterdir(), key=lambda row: row.name)
        except OSError:
            return 0
        count = 0
        for entry in entries:
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            count += walk(entry, root)
        if current != root:
            try:
                if not any(current.iterdir()):
                    empties.append(_rel(current, root))
                    count += 1
            except OSError:
                pass
        return count

    walk(base, base)

    merge_files = 0
    for group in dup_ids:
        for other in group["others"]:
            merge_files += other["images"]
    drop_files = sum(item["drop_count"] for item in content)
    drop_size = sum(item["size"] for item in content)
    stats = {
        "dup_groups": len(dup_ids),
        "dup_dirs": sum(len(group["others"]) for group in dup_ids),
        "merge_images": merge_files,
        "drop_files": drop_files,
        "drop_size": drop_size,
        "drop_size_human": human_size(drop_size),
        "empty_dirs": len(empties),
        "albums": len(rows),
    }
    stats["actions"] = (len(dup_ids) + drop_files + len(empties))
    return {
        "base": str(base),
        "scanned_at": int(time.time()),
        "duplicate_ids": dup_ids,
        "content_dupes": content,
        "empty_dirs": _keep_list(empties),
        "empty_count": len(empties),
        "stats": stats,
    }


# ---------------------------------------------------------------- 执行


class _Backup:
    """隔离区 + 清单：每个文件/目录的移动都能按清单还原。"""

    def __init__(self, base):
        self.base = Path(base)
        self.stamp = time.strftime("%Y%m%d-%H%M%S")
        self.root = self.base / QUARANTINE_DIR / self.stamp
        self.bin = self.root / "quarantine"
        self.actions = []

    def move_file(self, source, rel):
        target = self.bin / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        counter = 2
        while target.exists():
            target = self.bin / ("%s~%d%s" % (Path(rel).stem, counter, Path(rel).suffix))
            counter += 1
        shutil.move(str(source), str(target))
        self.actions.append({"op": "move", "rel": rel,
                             "to": _rel(target, self.root)})
        return target

    def move_dir(self, source, rel):
        source = Path(source)
        target = self.bin / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            # 该目录里先前被移走的文件已在隔离区占位：把剩余内容并进去，避免嵌套目录。
            for child in sorted(source.iterdir(), key=lambda row: row.name):
                dest = _unique_target(target / child.name)
                shutil.move(str(child), str(dest))
            try:
                source.rmdir()
            except OSError:
                pass
        else:
            shutil.move(str(source), str(target))
        self.actions.append({"op": "move_dir", "rel": rel,
                             "to": _rel(target, self.root)})

    def rmdir(self, path, rel):
        Path(path).rmdir()
        self.actions.append({"op": "rmdir", "rel": rel})

    def write(self):
        self.root.mkdir(parents=True, exist_ok=True)
        manifest = {
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "library_root": str(self.base),
            "quarantine": str(self.bin),
            "actions": self.actions,
            "summary": {
                "moves": sum(1 for a in self.actions if a["op"] == "move"),
                "dir_moves": sum(1 for a in self.actions if a["op"] == "move_dir"),
                "rmdirs": sum(1 for a in self.actions if a["op"] == "rmdir"),
                "renamed_dirs": sum(1 for a in self.actions if a["op"] == "rename_dir"),
                "renamed_files": sum(1 for a in self.actions if a["op"] == "rename_file"),
            },
        }
        (self.root / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        (self.root / "restore.py").write_text(_restore_source(self.base, self.root),
                                              encoding="utf-8")
        return self.root


def _restore_source(base, root):
    return '''# -*- coding: utf-8 -*-
"""把「修复并整理文件树」改名/移走的文件放回去。用法：python restore.py"""
import json
import shutil
from pathlib import Path

BASE = Path(r"%s")
ROOT = Path(r"%s")


def unique(target):
    if not target.exists():
        return target
    stem, suffix = target.stem, target.suffix
    counter = 2
    while True:
        candidate = target.with_name("%%s~%%d%%s" %% (stem, counter, suffix))
        if not candidate.exists():
            return candidate
        counter += 1


def main():
    manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
    restored = 0
    # 倒序撤销：页号/归并/改名倒着来才能回到原始路径（先还原文件名，再还原目录名）。
    for action in reversed(manifest["actions"]):
        op = action["op"]
        if op == "rmdir":
            (BASE / action["rel"]).mkdir(parents=True, exist_ok=True)
            continue
        if op == "rename_dir":
            source = BASE / action["to"]
            target = BASE / action["rel"]
            if not source.is_dir() or target.exists():
                print("跳过改名:", action["to"], "->", action["rel"])
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(source), str(target))
            restored += 1
            continue
        if op == "flatten":
            source = BASE / action["to"]
            target = BASE / action["rel"]
            if not source.is_file() or target.exists():
                print("跳过归并:", action["to"], "->", action["rel"])
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(source), str(target))
            restored += 1
            continue
        if op == "rename_file":
            source = BASE / action["to"]
            target = BASE / action["rel"]
            if not source.is_file() or target.exists():
                print("跳过页号还原:", action["to"], "->", action["rel"])
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(source), str(target))
            restored += 1
            continue
        if op == "move_base":
            # 合并重复车号时并进保留目录的独有文件：还原时放回原来的本子目录。
            source = BASE / action["to"]
            target = BASE / action["rel"]
            if not source.is_file() or target.exists():
                print("跳过合并还原:", action["to"], "->", action["rel"])
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(source), str(target))
            restored += 1
            continue
        source = ROOT / action["to"]
        target = BASE / action["rel"]
        target.parent.mkdir(parents=True, exist_ok=True)
        if op == "move_dir" and target.exists() and target.is_dir():
            # 目录里的文件先被单独移走、目录后整体移走：还原时并回原目录。
            for child in sorted(source.iterdir(), key=lambda row: row.name):
                shutil.move(str(child), str(unique(target / child.name)))
            try:
                source.rmdir()
            except OSError:
                pass
            restored += 1
            continue
        if target.exists():
            print("已存在，跳过:", target)
            continue
        shutil.move(str(source), str(target))
        restored += 1
    print("已恢复 %%d 个文件/目录" %% restored)


if __name__ == "__main__":
    main()
''' % (base, root)


def _unique_target(target):
    if not target.exists():
        return target
    stem, suffix = Path(target).stem, Path(target).suffix
    counter = 2
    while True:
        candidate = target.with_name("%s~%d%s" % (stem, counter, suffix))
        if not candidate.exists():
            return candidate
        counter += 1


def _prune_empty_chain(start, base, backup):
    current = Path(start)
    base = Path(base)
    while current != base and _inside(base, current):
        try:
            if any(current.iterdir()):
                return
        except OSError:
            return
        backup.rmdir(current, _rel(current, base))
        current = current.parent


def _apply_duplicate_ids(base, groups, backup, report):
    for group in groups:
        keep_dir = base / group["keep"]
        if not keep_dir.is_dir():
            continue
        index = {}
        for path in _walk_files(keep_dir):
            if not _is_image(path):
                continue
            try:
                index[_sha256(path)] = path
            except OSError:
                continue
        moved = 0
        dropped = 0
        for other in group["others"]:
            other_dir = base / other["rel"]
            if not other_dir.is_dir():
                continue
            for path in _walk_files(other_dir):
                if not _is_image(path):
                    continue
                try:
                    digest = _sha256(path)
                except OSError:
                    continue
                relative = path.relative_to(other_dir)
                if digest in index:
                    backup.move_file(path, _rel(path, base))
                    dropped += 1
                    continue
                target = _unique_target(keep_dir / relative)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(path), str(target))
                backup.actions.append({
                    "op": "move_base",
                    "rel": _rel(path, base),
                    "to": _rel(target, base),
                })
                index[digest] = target
                moved += 1
            leftovers = _walk_files(other_dir)
            if leftovers:
                backup.move_dir(other_dir, _rel(other_dir, base))
            else:
                _prune_empty_chain(other_dir, base, backup)
        report["merged"].append({
            "id": group["id"], "keep": group["keep"],
            "moved": moved, "dropped": dropped,
        })


def _apply_content_dupes(base, findings, backup, report):
    for finding in findings:
        album = base / finding["album"]
        if not album.is_dir():
            continue
        seen = {}
        dropped = 0
        for path in _walk_files(album):
            if not _is_image(path):
                continue
            try:
                digest = _sha256(path)
            except OSError:
                continue
            if digest not in seen:
                seen[digest] = path
                continue
            backup.move_file(path, _rel(path, base))
            dropped += 1
        if dropped:
            report["deduped"].append({"album": finding["album"], "dropped": dropped})
            _prune_empty_chain_album(album, base, backup)
    _prune_all_empty(base, backup, report)


def _prune_empty_chain_album(album, base, backup):
    for entry in list(Path(album).iterdir()):
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        try:
            if not any(entry.iterdir()):
                backup.rmdir(entry, _rel(entry, base))
        except OSError:
            continue


def _prune_all_empty(base, backup, report):
    removed = 0
    for current, dirs, _files in os.walk(base, topdown=False):
        path = Path(current)
        if path == Path(base):
            continue
        if any(part.startswith(".") for part in path.relative_to(base).parts):
            continue
        try:
            if not any(path.iterdir()):
                rel = _rel(path, base)
                backup.rmdir(path, rel)
                removed += 1
        except OSError:
            continue
    if removed:
        report["empty_removed"] = removed


# ---------------------------------------------------------------- 整理（目录改名 + 页号规范，保留章节结构）


def _page_sort_key(path):
    """图片排序：纯数字页码在前（按数值），其余按文件名。"""
    match = re.fullmatch(r"(\d+)", Path(path).stem)
    if match:
        return (0, int(match.group(1)), Path(path).name.lower())
    return (1, 0, Path(path).name.lower())


def _plan_dir_renumber(dir_path):
    """一个目录内图片的规范页名：`00001.ext`（5 位补零，保留原页码与缺页空洞）。

    返回 [(旧文件名, 新文件名)]，只含确实要改的。纯数字页码按原值补零；
    同号不同后缀或混有非数字名时，整目录按排序顺序重编为 1..N。
    """
    dir_path = Path(dir_path)
    try:
        images = sorted(
            (child for child in dir_path.iterdir()
             if child.is_file() and _is_image(child)),
            key=_page_sort_key,
        )
    except OSError:
        return []
    if not images:
        return []
    numbers = []
    for path in images:
        match = re.fullmatch(r"(\d+)", path.stem)
        if not match:
            numbers = []
            break
        numbers.append(int(match.group(1)))
    renames = []
    if numbers and len(set(numbers)) == len(numbers):
        # 页码保持原值：只补零到统一位数。缺页保留空洞，不把后面的页错位——
        # 这样「修复缺失页」仍按页码对齐（00043 缺了就补 00043）。
        width = max(5, len(str(max(numbers))))
        for path, number in zip(images, numbers):
            target = "%0*d%s" % (max(width, len(str(number))), number, path.suffix)
            if path.name != target:
                renames.append((path.name, target))
        return renames
    # 混有非数字名或同号不同后缀：按页码顺序重编为 1..N
    width = max(5, len(str(len(images))))
    for index, path in enumerate(images, start=1):
        target = "%0*d%s" % (width, index, path.suffix)
        if path.name != target:
            renames.append((path.name, target))
    return renames


def _image_dirs_all(album_dir):
    """本子里所有「直接放着图片」的目录（含根目录与各级子目录），按路径排序。"""
    found = []
    for current, dirs, _files in os.walk(album_dir):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        path = Path(current)
        try:
            if any(_is_image(child) for child in path.iterdir() if child.is_file()):
                found.append(path)
        except OSError:
            continue
    return found


def _canonical_album_name(row, titles):
    """「标题 [JM车号]」：标题优先取记忆里的本子名，取不到就从目录名去标记。"""
    title = str((titles or {}).get(row["id"]) or "").strip()
    if not title:
        title = strip_mark(row["rel"].split("/")[-1])
    if not title:
        return ""
    title = fix_windir_name(title).strip().strip(".")
    if not title:
        return ""
    return ("%s [JM%s]" % (title, row["id"]))[:150]


def organize_scan(base, items, titles=None):
    """只读扫描：目录名统一成「标题 [JM车号]」、页号规范为 `00001.ext`。

    保留章节/分卷目录结构（不再把章节图片拍平到本子根目录）；页号按原页码补零，
    缺页保留空洞，供「修复缺失页」按页码对齐。`flattens` 恒为空，仅为兼容旧前端保留。
    """
    base = Path(base)
    if not base.is_dir():
        raise TreeFixError("下载目录不存在：%s" % base)
    rows = _album_rows(base, items)
    # 重复车号只规划保留目录的改名：其余目录会被「修复」步骤合并掉，
    # 两份都按同一目标改名既冲突又会在弹窗里重复列出。
    skipped = set()
    for group in _groups_by_id(rows):
        keep = _pick_keep(group)
        for row in group:
            if row["rel"] != keep["rel"]:
                skipped.add(row["rel"])
    renames = []
    renumbers = []
    for row in rows:
        if row["rel"] in skipped:
            continue
        album_dir = base / row["rel"]
        current_name = row["rel"].split("/")[-1]
        desired = _canonical_album_name(row, titles) if row["id"] else ""
        if desired and desired.lower() != current_name.lower():
            if not (base / desired).exists():
                renames.append({"rel": row["rel"], "name": current_name,
                                "target": desired, "id": row["id"]})
        for dir_path in _image_dirs_all(album_dir):
            pairs = _plan_dir_renumber(dir_path)
            if not pairs:
                continue
            renumbers.append({
                "rel": _rel(dir_path, base),
                "album": row["rel"],
                "id": row["id"],
                "count": len(pairs),
                "renames": [{"from": old, "to": new}
                            for old, new in pairs][:MAX_LIST],
            })
    rename_files = len(renames)
    renumber_files = sum(item["count"] for item in renumbers)
    stats = {
        "albums": len(rows),
        "rename": rename_files,
        "renumber": len(renumbers),
        "renumber_images": renumber_files,
        "flatten": 0,
        "flatten_images": 0,
        "subdirs": 0,
        "actions": rename_files + renumber_files,
    }
    return {
        "base": str(base),
        "scanned_at": int(time.time()),
        "renames": renames,
        "renumbers": renumbers,
        "flattens": [],
        "stats": stats,
        "has_work": bool(stats["actions"]),
    }


def _apply_renumber_dir(dir_path, rel_dir, backup, report):
    """按规范重命名一个目录里的图片（先全部移进 staging 再落到目标名，避免互相占名）。"""
    dir_path = Path(dir_path)
    pairs = _plan_dir_renumber(dir_path)
    if not pairs:
        return 0
    old_names = {old for old, _new in pairs}
    pending = []
    for old, new in pairs:
        source = dir_path / old
        if not source.is_file():
            continue
        target = dir_path / new
        if target.exists() and new not in old_names:
            report["errors"].append({
                "rel": "%s/%s" % (rel_dir, old),
                "error": "目标已存在：%s" % new,
            })
            continue
        pending.append((old, new))
    if not pending:
        return 0
    staging = backup.root / "staging" / rel_dir
    staged = []
    moved = 0
    try:
        for old, new in pending:
            source = dir_path / old
            temp = _unique_target(staging / old)
            temp.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(source), str(temp))
            staged.append((old, new, temp))
        for old, new, temp in staged:
            target = dir_path / new
            if target.exists():
                # 理论上不会走到（pre-filter 已排除）；兜底：放回原名。
                shutil.move(str(temp), str(dir_path / old))
                report["errors"].append({
                    "rel": "%s/%s" % (rel_dir, old),
                    "error": "目标已存在：%s" % new,
                })
                continue
            shutil.move(str(temp), str(target))
            backup.actions.append({
                "op": "rename_file",
                "rel": "%s/%s" % (rel_dir, old),
                "to": "%s/%s" % (rel_dir, new),
            })
            moved += 1
    except OSError as exc:
        report["errors"].append({"rel": rel_dir, "error": str(exc)})
    finally:
        staging_root = backup.root / "staging"
        try:
            if staging_root.exists():
                for current, _dirs, _files in os.walk(staging_root, topdown=False):
                    path = Path(current)
                    try:
                        if not any(path.iterdir()):
                            path.rmdir()
                    except OSError:
                        pass
        except OSError:
            pass
    return moved


def _run_organize(base, plan, backup, report):
    """执行目录改名与页号规范（保留章节结构，不改动章节层级）。"""
    rel_after = {}
    for row in plan.get("renames") or []:
        source = base / row["rel"]
        target = base / row["target"]
        if not source.is_dir() or target.exists():
            continue
        try:
            os.rename(source, target)
        except OSError as exc:
            report["errors"].append({"rel": row["rel"], "error": str(exc)})
            continue
        backup.actions.append({"op": "rename_dir", "rel": row["rel"],
                               "to": row["target"]})
        report["renamed"].append({"rel": row["rel"], "to": row["target"]})
        rel_after[row["rel"]] = row["target"]
    for row in plan.get("renumbers") or []:
        album_rel = rel_after.get(row["album"], row["album"])
        rel_dir = row["rel"]
        if rel_dir == row["album"]:
            rel_dir = album_rel
        elif rel_dir.startswith(row["album"] + "/"):
            rel_dir = album_rel + rel_dir[len(row["album"]):]
        dir_path = base / rel_dir
        if not dir_path.is_dir():
            continue
        try:
            moved = _apply_renumber_dir(dir_path, rel_dir, backup, report)
        except OSError as exc:
            report["errors"].append({"rel": rel_dir, "error": str(exc)})
            continue
        if moved:
            report["renumbered"].append({"rel": rel_dir, "images": moved})


def organize(base, items, titles=None, dry_run=False):
    """整理文件树：目录名统一成「标题 [JM车号]」、页号规范为 `00001.ext`（保留章节结构）。

    所有改名都记进 `.hud-treefix/<时间戳>/manifest.json`，restore.py 可还原。
    """
    base = Path(base)
    plan = organize_scan(base, items, titles)
    if dry_run:
        plan["applied"] = False
        return plan
    if not plan["has_work"]:
        plan["applied"] = False
        plan["report"] = {"renamed": [], "renumbered": [], "empty_removed": 0,
                          "errors": []}
        return plan
    backup = _Backup(base)
    report = {"renamed": [], "renumbered": [], "empty_removed": 0, "errors": []}
    _run_organize(base, plan, backup, report)
    _prune_all_empty(base, backup, report)
    root = backup.write()
    plan["applied"] = True
    plan["report"] = report
    plan["backup"] = str(root)
    plan["actions"] = len(backup.actions)
    return plan


def apply(base, items, dry_run=False):
    """按扫描结果执行修复；dry_run 只返回计划，不动文件。"""
    base = Path(base)
    plan = scan(base, items)
    if dry_run:
        plan["applied"] = False
        return plan
    if not plan["stats"]["actions"]:
        plan["applied"] = False
        plan["report"] = {"merged": [], "deduped": [], "empty_removed": 0}
        return plan
    backup = _Backup(base)
    report = {"merged": [], "deduped": [], "empty_removed": 0}
    _apply_duplicate_ids(base, plan["duplicate_ids"], backup, report)
    _apply_content_dupes(base, plan["content_dupes"], backup, report)
    # 最后统一收一遍空目录（合并/去重之后才出现的空壳）
    _prune_all_empty(base, backup, report)
    root = backup.write()
    plan["applied"] = True
    plan["report"] = report
    plan["backup"] = str(root)
    plan["actions"] = len(backup.actions)
    return plan


# ---------------------------------------------------------------- 合并维护（修复 + 整理）


def _merge_stats(fix_stats, org_stats):
    stats = {
        "albums": fix_stats.get("albums", org_stats.get("albums", 0)),
        "dup_groups": fix_stats.get("dup_groups", 0),
        "dup_dirs": fix_stats.get("dup_dirs", 0),
        "merge_images": fix_stats.get("merge_images", 0),
        "drop_files": fix_stats.get("drop_files", 0),
        "drop_size": fix_stats.get("drop_size", 0),
        "drop_size_human": fix_stats.get("drop_size_human", "0 B"),
        "empty_dirs": fix_stats.get("empty_dirs", 0),
        "rename": org_stats.get("rename", 0),
        "renumber": org_stats.get("renumber", 0),
        "renumber_images": org_stats.get("renumber_images", 0),
    }
    stats["actions"] = (stats["dup_groups"] + stats["drop_files"]
                        + stats["empty_dirs"] + stats["rename"]
                        + stats["renumber_images"])
    return stats


def maintain_scan(base, items, titles=None):
    """合并扫描：修复（重复车号/重复文件/空目录）+ 整理（目录名 + 页号规范，保留章节）。"""
    base = Path(base)
    fix_plan = scan(base, items)
    org_plan = organize_scan(base, items, titles)
    stats = _merge_stats(fix_plan["stats"], org_plan["stats"])
    return {
        "base": str(base),
        "scanned_at": int(time.time()),
        "duplicate_ids": fix_plan["duplicate_ids"],
        "content_dupes": fix_plan["content_dupes"],
        "empty_dirs": fix_plan["empty_dirs"],
        "empty_count": fix_plan["empty_count"],
        "renames": org_plan["renames"],
        "renumbers": org_plan["renumbers"],
        "flattens": [],
        "stats": stats,
        "has_work": bool(stats["actions"]),
    }


def maintain(base, items, titles=None, dry_run=False):
    """一键修复并整理文件树：合并重复车号、去重、清空目录、统一目录名、规范页号。

    保留章节层级（不拍平）；所有动作记进同一个 `.hud-treefix/<时间戳>/` 备份，
    可整包回滚（restore.py）。dry_run 只返回计划，不动文件。
    """
    base = Path(base)
    plan = maintain_scan(base, items, titles)
    if dry_run:
        plan["applied"] = False
        return plan
    if not plan["has_work"]:
        plan["applied"] = False
        empty = {"merged": [], "deduped": [], "empty_removed": 0,
                 "renamed": [], "renumbered": [], "errors": []}
        plan["report"] = empty
        return plan
    backup = _Backup(base)
    report = {"merged": [], "deduped": [], "empty_removed": 0,
              "renamed": [], "renumbered": [], "errors": []}
    _apply_duplicate_ids(base, plan["duplicate_ids"], backup, report)
    _apply_content_dupes(base, plan["content_dupes"], backup, report)
    # 修复后再按当前目录树重算整理计划（车号/目录可能已变化）。
    org_plan = organize_scan(base, items, titles)
    _run_organize(base, org_plan, backup, report)
    _prune_all_empty(base, backup, report)
    root = backup.write()
    plan["applied"] = True
    plan["report"] = report
    plan["backup"] = str(root)
    plan["actions"] = len(backup.actions)
    return plan
