# -*- coding: utf-8 -*-
"""本地库索引：把下载目录扫描结果和记忆文件里的元数据合成可排序的条目。

这一层只做纯数据变换（不碰网络、不碰文件写入），所以能被离线测试直接覆盖：
    core.library() 扫描目录 -> build_items() 补车号/标题/TAG/日期
    -> filter_items() 关键词与 TAG 过滤 -> sort_items() 排序 -> facets() 统计
"""
import os
import re
import threading
import time
import unicodedata

from pathlib import Path

from . import tags as tagbook

ALBUM_MARK_RE = re.compile(r"\[JM(\d{4,})\]", re.I)
BARE_ID_RE = re.compile(r"^(?:JM)?(\d{4,})$", re.I)
TIME_RE = re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?")

SORTS = ("time", "id", "title", "size", "count")
ORDERS = ("asc", "desc")
DEFAULT_ORDER = {"time": "desc", "id": "desc", "title": "asc", "size": "desc", "count": "desc"}


def _basename(rel):
    return str(rel or "").replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]


def ascii_digits(text):
    """把 Unicode 十进制数字规整成 ASCII 数字；含非数字字符时返回 None。

    中文输入法很容易打出全角数字（``１２３４５６``）。如果直接当车号存下来，
    请求会带着这种字符发出去（站点只会回 404），目录名也会写成
    ``[JM１２３４５６]`` 而跟库里其它记录对不上。这里只接受 Unicode 的
    十进制数字（Nd）；``²``、``①`` 这类「看起来像数字」的字符返回 None，
    而不是硬当成 2 / 1。
    """
    chars = []
    for char in str(text or ""):
        if "0" <= char <= "9":
            chars.append(char)
            continue
        digit = unicodedata.decimal(char, None)
        if digit is None:
            return None
        chars.append(str(digit))
    return "".join(chars)


def album_id_of(name):
    """从目录名里取车号：`标题 [JM350234]` 或纯数字目录名。"""
    text = str(name or "")
    match = ALBUM_MARK_RE.search(text)
    if match:
        value = ascii_digits(match.group(1))
        if value:
            return value
    return bare_id(text)


def bare_id(name):
    match = BARE_ID_RE.match(str(name or "").strip())
    if not match:
        return ""
    return ascii_digits(match.group(1)) or ""


def strip_mark(name):
    """去掉目录名里的 `[JM350234]` 标记和首尾空白，得到可读标题。

    注意别顺手把标题末尾的 `]` 也吃掉：`[AI Generated]` 这类标记是有意义的后缀。
    """
    text = ALBUM_MARK_RE.sub("", str(name or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text.strip(" -_·") or str(name or "").strip()


def parse_time(value):
    """把站点返回的日期（2021-05-04 / 2021/5/4 12:00）规整成 `YYYY-MM-DD`。"""
    text = str(value or "").strip()
    if not text:
        return ""
    match = TIME_RE.match(text)
    if match:
        year, month, day = match.group(1), int(match.group(2)), int(match.group(3))
        return "%s-%02d-%02d" % (year, month, day)
    return ""


def date_ts(value):
    """`YYYY-MM-DD` -> 本地时间戳；解析失败返回 0。"""
    text = parse_time(value)
    if not text:
        return 0.0
    try:
        return time.mktime(time.strptime(text, "%Y-%m-%d"))
    except (ValueError, OverflowError):
        return 0.0


def iso_day(ts):
    try:
        return time.strftime("%Y-%m-%d", time.localtime(float(ts)))
    except (ValueError, OSError, OverflowError):
        return ""


def _int(value, default=0):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _fmt_size(size):
    size = float(size or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return ("%.0f %s" if unit == "B" else "%.1f %s") % (size, unit)
        size /= 1024.0
    return "%.1f GB" % size


def clean_tags(value):
    """记忆文件里的 tags 可能是字符串或列表，统一成去重后的规范写法。"""
    if not value:
        return []
    if isinstance(value, str):
        value = [value]
    try:
        names = [str(item).strip() for item in value if str(item).strip()]
    except TypeError:
        return []
    result = []
    seen = set()
    for name in names:
        shown = tagbook.display(name)
        key = tagbook.normalize(shown)
        if not key or key in seen:
            continue
        seen.add(key)
        result.append(shown)
    return result


def _mtime(path):
    try:
        return os.stat(str(path)).st_mtime
    except OSError:
        return 0.0


def build_items(raw_items, albums=None):
    """raw_items 来自 jmsearch.scan_local（含 rel/path/image_count/size/cover）。"""
    albums = albums or {}
    items = []
    for raw in raw_items:
        rel = str(raw.get("rel") or "")
        name = _basename(rel)
        album_id = album_id_of(name)
        meta = albums.get(album_id) if album_id else None
        meta = meta if isinstance(meta, dict) else {}
        tags = clean_tags(meta.get("tags"))
        pub_date = parse_time(meta.get("pub_date"))
        added_ts = _mtime(raw.get("path"))
        stamp = date_ts(pub_date) or added_ts
        size = int(raw.get("size") or 0)
        count = int(raw.get("image_count") or 0)
        expect = _int(meta.get("pages"))
        items.append({
            "rel": rel,
            "path": str(raw.get("path") or ""),
            "count": count,
            "size": size,
            "size_human": raw.get("size_human") or _fmt_size(size),
            "cover": raw.get("cover"),
            "id": album_id,
            "expect": expect,
            "missing": max(0, expect - count) if expect else 0,
            "title": strip_mark(name) if name else rel,
            "album_title": str(meta.get("title") or "").strip(),
            "author": str(meta.get("author") or "").strip(),
            "tags": tags,
            "tag_keys": [tagbook.normalize(item) for item in tags],
            "pub_date": pub_date,
            "update_date": parse_time(meta.get("update_date")),
            "added": iso_day(added_ts),
            "ts": stamp,
            "memory": bool(meta),
            "tagged": bool(tags),
        })
    return items


def build_video_items(raw_videos):
    """raw_videos 来自 video_jobs.library_videos：把已下载的 H 站视频并入本地库。"""
    items = []
    for raw in raw_videos or []:
        filename = str(raw.get("filename") or "")
        rel = str(raw.get("rel") or ("videos/" + filename))
        title = str(raw.get("title") or filename or rel).strip()
        tags = clean_tags(raw.get("tags"))
        added_ts = float(raw.get("added_ts") or _mtime(raw.get("path")))
        pub_date = parse_time(raw.get("upload_date"))
        size = int(raw.get("size") or 0)
        items.append({
            "kind": "video",
            "rel": rel,
            "path": str(raw.get("path") or ""),
            "filename": filename,
            "video_id": str(raw.get("video_id") or ""),
            "url": str(raw.get("url") or ""),
            "count": 0,
            "size": size,
            "size_human": _fmt_size(size),
            "cover": None,
            "thumbnail": str(raw.get("thumbnail") or ""),
            "id": "",
            "expect": 0,
            "missing": 0,
            "title": title,
            "album_title": title,
            "author": str(raw.get("artist") or "").strip(),
            "tags": tags,
            "tag_keys": [tagbook.normalize(item) for item in tags],
            "pub_date": pub_date,
            "update_date": "",
            "added": iso_day(added_ts),
            "ts": date_ts(pub_date) or added_ts,
            "memory": bool(raw.get("has_meta")),
            "tagged": bool(tags),
            "duration": str(raw.get("duration") or ""),
            "views": str(raw.get("views") or ""),
        })
    return items


def human_size(size):
    """字节数 -> 列表里同款的可读大小（`18.4 MB`）。"""
    return _fmt_size(size)


def _duplicate_rank(item):
    """同一车号保留哪一份：页数齐全 > 图片多 > 占用大 > 时间新。

    都是纯比较键，返回元组方便排序；`expect` 未知（0）时不参与完整性判断。
    """
    expect = _int(item.get("expect"))
    count = _int(item.get("count"))
    complete = 1 if expect and count >= expect else 0
    return (complete, count, _int(item.get("size")), float(item.get("ts") or 0))


def duplicate_groups(items):
    """把同一车号出现多个目录的归成一组：`keep` 是最该留下的那份。

    items 来自 build_items()；没有车号的目录不参与（无法判断是不是重复）。
    返回按「可清理数量多 → 车号」排序的分组列表。
    """
    buckets = {}
    for item in items:
        album_id = str(item.get("id") or "").strip()
        if not album_id:
            continue
        buckets.setdefault(album_id, []).append(item)
    groups = []
    for album_id, rows in buckets.items():
        if len(rows) < 2:
            continue
        ordered = sorted(
            rows,
            key=lambda row: (_duplicate_rank(row), str(row.get("rel") or "")),
            reverse=True,
        )
        groups.append({"id": album_id, "keep": ordered[0], "others": ordered[1:]})
    groups.sort(key=lambda row: (-len(row["others"]), row["id"]))
    return groups


def _search_haystack(item):
    parts = [
        item.get("rel", ""), item.get("title", ""), item.get("album_title", ""),
        item.get("author", ""), item.get("id", ""), item.get("video_id", ""),
        " ".join(item.get("tags") or []),
    ]
    return " ".join(part for part in parts if part)


def split_tags(value):
    """把前端传来的 tag/`a,b` 统一成归一化后的 key 列表（去空去重）。"""
    keys = []
    for item in _as_list(value):
        key = tagbook.normalize(item)
        if key and key not in keys:
            keys.append(key)
    return keys


def filter_items(items, query="", tag=None):
    """关键词按空格拆分后必须全部命中；tag 过滤是「同时包含所有 TAG」。"""
    wanted = split_tags(tag)
    words = [word for word in str(query or "").split() if word]
    result = []
    for item in items:
        if wanted and not set(wanted).issubset(set(item.get("tag_keys") or [])):
            continue
        if words:
            hay = _search_haystack(item).lower()
            hay_norm = tagbook.normalize(_search_haystack(item))
            ok = True
            for word in words:
                low = word.lower()
                if low not in hay and tagbook.normalize(word) not in hay_norm:
                    ok = False
                    break
            if not ok:
                continue
        result.append(item)
    return result


def _as_list(value):
    if not value:
        return []
    if isinstance(value, (list, tuple, set)):
        return [item for item in value if str(item).strip()]
    return [part for part in str(value).replace("，", ",").split(",") if part.strip()]


def normalize_sort(sort, order):
    sort = str(sort or "time").strip().lower()
    if sort not in SORTS:
        sort = "time"
    order = str(order or "").strip().lower()
    if order not in ORDERS:
        order = DEFAULT_ORDER[sort]
    return sort, order


def _sort_key(item, sort):
    if sort == "time":
        return float(item.get("ts") or 0)
    if sort == "id":
        try:
            return int(item.get("id") or 0)
        except (TypeError, ValueError):
            return 0
    if sort == "size":
        return int(item.get("size") or 0)
    if sort == "count":
        return int(item.get("count") or 0)
    key = (item.get("title") or "").lower()
    return (key == "", key)


def sort_items(items, sort="time", order="desc"):
    sort, order = normalize_sort(sort, order)
    # 先按标题排一遍，再用主键做稳定排序：主键相同的条目顺序仍然可预期。
    ordered = sorted(items, key=lambda item: _sort_key(item, "title"))
    ordered.sort(key=lambda item: _sort_key(item, sort), reverse=(order == "desc"))
    return ordered


def facets(items):
    """TAG 计数：按词表分类分组，词表外的 TAG 归到「其它」。"""
    counts = {}
    display = {}
    for item in items:
        for name, key in zip(item.get("tags") or [], item.get("tag_keys") or []):
            if not key:
                continue
            counts[key] = counts.get(key, 0) + 1
            display.setdefault(key, name)
    by_category = {}
    for key, count in counts.items():
        category = tagbook.category_of(key) or "其它"
        by_category.setdefault(category, []).append({
            "name": display[key],
            "key": key,
            "count": count,
        })
    order = [name for name, _ in tagbook.CATEGORIES] + ["其它"]
    groups = []
    for category in order:
        rows = by_category.get(category)
        if not rows:
            continue
        rows.sort(key=lambda row: (-row["count"], row["name"]))
        groups.append({"name": category, "tags": rows})
    return groups


def stats(items):
    tagged = sum(1 for item in items if item.get("tagged"))
    with_id = sum(1 for item in items if item.get("id"))
    return {
        "total": len(items),
        "tagged": tagged,
        "untagged": len(items) - tagged,
        "with_id": with_id,
    }


def _has_any_file(path):
    """目录（含子目录）里是否有任何文件；读不了就当有，避免误删。"""
    try:
        for _root, _dirs, files in os.walk(path):
            if files:
                return True
    except OSError:
        return True
    return False


_ACTIVE_LOCK = threading.Lock()
_ACTIVE_DOWNLOADS = 0


def begin_download():
    """标记有下载任务在跑（手动/定时都算）。"""
    global _ACTIVE_DOWNLOADS
    with _ACTIVE_LOCK:
        _ACTIVE_DOWNLOADS += 1


def end_download():
    global _ACTIVE_DOWNLOADS
    with _ACTIVE_LOCK:
        _ACTIVE_DOWNLOADS = max(0, _ACTIVE_DOWNLOADS - 1)


def active_downloads():
    with _ACTIVE_LOCK:
        return _ACTIVE_DOWNLOADS


def dir_snapshot(base):
    """下载前记下 base 下已有的目录，事后只清理本次新建的空壳。"""
    base = Path(base)
    try:
        if not base.exists():
            return set()
        return {os.path.normcase(str(row)) for row in base.rglob("*") if row.is_dir()}
    except OSError:
        return set()


def prune_new_empty_dirs(base, before):
    """删掉本次任务新建、且里面一个文件都没有的目录，返回删掉的个数。

    网络中断时 jmcomic 在下载第一张图之前就建好本子/章节目录
    （`download_by_photo_detail` 先调 `decide_image_save_dir(ensure_exists=True)`），
    任务失败后这些目录就是空壳。只动「快照之后新出现、且没有任何文件」的目录，
    用户原有的空目录、手动放进去的文件都不会被碰；自底向上删，父目录空了也会收掉。

    还有任务在跑时直接跳过：并发下载的任务刚建好的目录可能暂时是空的，
    删掉会让对方写图失败。
    """
    if active_downloads() > 0:
        return 0
    base = Path(base)
    try:
        if not base.exists():
            return 0
        after = [row for row in base.rglob("*") if row.is_dir()]
    except OSError:
        return 0
    removed = 0
    for path in sorted(after, key=lambda row: len(row.parts), reverse=True):
        if os.path.normcase(str(path)) in before:
            continue
        if not path.exists() or _has_any_file(path):
            continue
        try:
            path.rmdir()
        except OSError:
            continue
        removed += 1
    return removed
