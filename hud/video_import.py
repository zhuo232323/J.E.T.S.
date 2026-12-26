# -*- coding: utf-8 -*-
"""导入本地视频到视频库：识别编号/按视频特征匹配 H 站条目，再复制并补全元数据。

匹配规则（用户 2026-12-26 要求）：
- 文件名里能识别出影片编号（`H1-<编号>-...`、`watch?v=<编号>`、`[编号]`、纯数字等）时，
  直接拿编号去搜索 H 站，按编号精确匹配；搜索没命中时再按公开链接核对一次编号；
- 识别不出编号时，按文件名清理出的标题特征（时长作为辅助特征）搜索，并按相似度挑最匹配的一条；
- 匹配成功后导入为 `H1-<编号>-<标题>.<后缀>` 并把作者/TAG/时长/封面写入 `.hud/video_index.json`；
- 没匹配到的文件也允许导入（保留原文件名，只按文件名显示），由前端预览让用户确认。
"""
import difflib
import re
import shutil
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import hanime
from . import hanime_search
from . import video_jobs

LOG = __import__("logging").getLogger("jmhud.video_import")

# 导入支持常见视频后缀；下载器仍然只产出 .mp4。
VIDEO_IMPORT_SUFFIXES = (".mp4", ".m4v", ".webm", ".mov", ".mkv", ".avi", ".flv", ".wmv", ".ts")
MAX_IMPORT_FILES = 500
MATCH_THRESHOLD = 0.52
DURATION_EXACT_TOLERANCE = 3.0
DURATION_NEAR_TOLERANCE = 12.0
DURATION_FAR_TOLERANCE = 120.0
_BAD_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_BRACKETS = re.compile(r"\[[^\]]*\]|【[^】]*】|\([^)]*\)|（[^）]*）|《[^》]*》|「[^」]*」")
# 分辨率 / 帧率 / 常见年份之类，不能当影片编号。
_EXCLUDED_IDS = {
    "240", "360", "480", "540", "720", "1080", "1440", "2160", "4320",
    "24", "25", "30", "50", "60", "120",
}
_INDEX_LOCK = threading.Lock()


def human_size(size):
    try:
        size = float(size or 0)
    except (TypeError, ValueError):
        size = 0.0
    if size < 1024:
        return "%d B" % int(size)
    for unit in ("KB", "MB", "GB", "TB"):
        size /= 1024.0
        if size < 1024 or unit == "TB":
            return "%.1f %s" % (size, unit)
    return "%.1f TB" % size


# ---------------------------------------------------------------- 编号 / 标题特征

def _looks_like_id(value):
    value = str(value or "")
    if not re.fullmatch(r"[0-9]{1,30}", value):
        return False
    if value in _EXCLUDED_IDS:
        return False
    if len(value) == 4 and (value.startswith("19") or value.startswith("20")):
        return False
    return True


def detect_video_id(filename):
    """从文件名识别 H 站影片编号，返回 `(编号, 来源)`；识别不出返回 `("", "")`。

    只认明确写法或至少 3 位的独立数字，避免把 1080p/2024/60fps 当成编号。
    """
    name = str(filename or "")
    match = re.search(r"(?<![0-9A-Za-z])H1-([0-9]{1,30})-", name, re.I)
    if match and _looks_like_id(match.group(1)):
        return match.group(1), "name"
    match = re.search(r"[?&]v=([0-9]{1,30})(?![0-9])", name)
    if match and _looks_like_id(match.group(1)):
        return match.group(1), "watch"
    match = re.search(r"[\[【(（]\s*([0-9]{3,30})\s*[\]】)）]", name)
    if match and _looks_like_id(match.group(1)):
        return match.group(1), "bracket"
    match = re.match(r"^\s*([0-9]{3,30})(?:[-_\s.]|$)", name)
    if match and _looks_like_id(match.group(1)):
        return match.group(1), "digits"
    return "", ""


def clean_title_from_name(filename):
    """从文件名清理出用于搜索的标题：去掉后缀、H1 前缀与方括号信息。"""
    name = str(filename or "")
    stem = Path(name).stem if Path(name).suffix else name
    stem = re.sub(r"^\s*H1-[0-9]{1,30}-", "", stem, flags=re.I)
    stem = re.sub(r"^\s*[0-9]{1,30}[-_\s.]+", "", stem)
    stem = _BRACKETS.sub(" ", stem)
    stem = re.sub(r"[_\.]+", " ", stem)
    stem = re.sub(r"\s+", " ", stem).strip(" -_.")
    if not stem:
        stem = _BRACKETS.sub(" ", Path(name).stem).strip(" -_.")
    return stem[:120]


def _search_queries(filename):
    """按优先级给出标题搜索词：清理后的标题优先，原始文件名主干兜底。"""
    queries = []
    hint = clean_title_from_name(filename)
    if hint:
        queries.append(hint)
    stem = Path(str(filename or "")).stem
    raw = re.sub(r"^\s*H1-[0-9]{1,30}-", "", stem, flags=re.I)
    raw = re.sub(r"[_\.]+", " ", raw)
    raw = re.sub(r"\s+", " ", raw).strip(" -_.")
    if raw and raw not in queries:
        queries.append(raw[:120])
    return queries


def parse_duration_text(text):
    """把页面上的时长文案（`12:34`、`12分34秒`）转成秒；认不出返回 0。"""
    value = str(text or "")
    match = re.search(r"([0-9]{1,2}):([0-9]{2})(?::([0-9]{2}))?", value)
    if match:
        if match.group(3) is not None:
            return int(match.group(1)) * 3600 + int(match.group(2)) * 60 + int(match.group(3))
        return int(match.group(1)) * 60 + int(match.group(2))
    match = re.search(r"([0-9]+)\s*小时", value)
    hours = int(match.group(1)) if match else 0
    match = re.search(r"([0-9]+)\s*分", value)
    minutes = int(match.group(1)) if match else 0
    match = re.search(r"([0-9]+)\s*秒", value)
    seconds = int(match.group(1)) if match else 0
    return hours * 3600 + minutes * 60 + seconds


def format_duration(seconds):
    try:
        seconds = int(round(float(seconds or 0)))
    except (TypeError, ValueError):
        seconds = 0
    if seconds <= 0:
        return ""
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return "%d:%02d:%02d" % (hours, minutes, secs)
    return "%d:%02d" % (minutes, secs)


# ---------------------------------------------------------------- 视频特征（MP4 容器）

def _iter_boxes(data, start, end):
    pos = start
    while pos + 8 <= end:
        size = int.from_bytes(data[pos:pos + 4], "big")
        kind = bytes(data[pos + 4:pos + 8]).decode("latin-1")
        header = 8
        if size == 1:
            if pos + 16 > end:
                break
            size = int.from_bytes(data[pos + 8:pos + 16], "big")
            header = 16
        elif size == 0:
            size = end - pos
        if size < header or pos + size > end:
            break
        yield kind, pos + header, pos + size
        pos += size


def _parse_moov(blob, out):
    for kind, body, limit in _iter_boxes(blob, 0, len(blob)):
        if kind == "mvhd":
            version = blob[body]
            if version == 1:
                if body + 32 <= limit:
                    timescale = int.from_bytes(blob[body + 20:body + 24], "big")
                    duration = int.from_bytes(blob[body + 24:body + 32], "big")
                else:
                    timescale = duration = 0
            else:
                if body + 20 <= limit:
                    timescale = int.from_bytes(blob[body + 12:body + 16], "big")
                    duration = int.from_bytes(blob[body + 16:body + 20], "big")
                else:
                    timescale = duration = 0
            if timescale > 0:
                seconds = duration / float(timescale)
                if 0 < seconds < 24 * 3600:
                    out["duration_seconds"] = round(seconds, 2)
        elif kind == "trak":
            for child, cbody, climit in _iter_boxes(blob, body, limit):
                if child != "tkhd" or cbody + 4 > climit:
                    continue
                version = blob[cbody]
                # tkhd 的 width/height 在内容偏移：v0 为 76，v1 为 88（含 FullBox 的 4 字节头）。
                offset = cbody + (88 if version == 1 else 76)
                if offset + 8 > climit:
                    continue
                width = int.from_bytes(blob[offset:offset + 4], "big") >> 16
                height = int.from_bytes(blob[offset + 4:offset + 8], "big") >> 16
                if width and height and width * height > out["width"] * out["height"]:
                    out["width"] = width
                    out["height"] = height


def mp4_features(path):
    """读 MP4 的时长与分辨率；损坏/非 MP4 文件返回空特征，不抛异常。"""
    out = {"duration_seconds": 0.0, "width": 0, "height": 0}
    target = Path(path)
    try:
        total = target.stat().st_size
        with open(target, "rb") as handle:
            pos = 0
            while pos + 8 <= total and pos < 64 * 1024 * 1024:
                handle.seek(pos)
                head = handle.read(16)
                if len(head) < 8:
                    break
                size = int.from_bytes(head[:4], "big")
                kind = bytes(head[4:8]).decode("latin-1")
                header = 8
                if size == 1:
                    if len(head) < 16:
                        break
                    size = int.from_bytes(head[8:16], "big")
                    header = 16
                elif size == 0:
                    size = total - pos
                if size < header:
                    break
                if kind == "moov":
                    handle.seek(pos + header)
                    blob = handle.read(min(size - header, 16 * 1024 * 1024))
                    _parse_moov(blob, out)
                    break
                pos += size
    except OSError:
        return out
    return out


# ---------------------------------------------------------------- 相似度 / 匹配

def _normalize(text):
    value = unicodedata.normalize("NFKC", str(text or "")).casefold()
    return re.sub(
        r"[^0-9a-z\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]+", "", value)


def _tokens(text):
    value = unicodedata.normalize("NFKC", str(text or "")).casefold()
    words = re.findall(r"[a-z0-9]{2,}", value)
    runs = re.findall(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]+", value)
    grams = []
    for run in runs:
        if len(run) == 1:
            grams.append(run)
        else:
            grams.extend(run[i:i + 2] for i in range(len(run) - 1))
    return words + grams


def title_similarity(query, candidate):
    """标题相似度 0~1：整串相同/包含优先，其次字符序列相似度与词块覆盖率。"""
    left, right = _normalize(query), _normalize(candidate)
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    shorter, longer = (left, right) if len(left) <= len(right) else (right, left)
    if len(shorter) >= 4 and shorter in longer:
        return 0.86 + 0.14 * (len(shorter) / float(len(longer)))
    ratio = difflib.SequenceMatcher(None, left, right).ratio()
    left_tokens, right_tokens = set(_tokens(query)), set(_tokens(candidate))
    if not left_tokens or not right_tokens:
        return ratio
    shared = len(left_tokens & right_tokens)
    coverage = 0.55 * (shared / float(len(left_tokens))) + 0.45 * (shared / float(len(right_tokens)))
    return max(ratio, coverage)


def _candidate_duration(candidate):
    seconds = candidate.get("duration_seconds")
    if isinstance(seconds, (int, float)) and seconds > 0:
        return float(seconds)
    return float(parse_duration_text(candidate.get("duration")))


def _score_candidate(query, candidate, local_duration=0.0):
    score = title_similarity(query, candidate.get("title") or "")
    candidate_seconds = _candidate_duration(candidate)
    if local_duration and candidate_seconds:
        delta = abs(local_duration - candidate_seconds)
        if delta <= DURATION_EXACT_TOLERANCE:
            score += 0.12
        elif delta <= DURATION_NEAR_TOLERANCE:
            score += 0.05
        elif delta > DURATION_FAR_TOLERANCE:
            score -= 0.22
    return max(0.0, min(1.0, score))


def _default_search(query, results=20, proxy=""):
    return hanime_search.search(str(query), results=results, proxy=proxy)


def _default_inspect(url, proxy=""):
    return hanime.inspect(url, proxy=proxy)


def _match_payload(raw, score=1.0, how="", note=""):
    """把搜索/解析结果统一成匹配结果（字段沿用 video_jobs 索引的键名）。"""
    raw = raw or {}
    video_id = str(raw.get("id") or "")
    url = str(raw.get("url") or "")
    if not url and video_id:
        url = "https://hanime1.me/watch?v=" + video_id
    tags = raw.get("tags") if isinstance(raw.get("tags"), list) else []
    payload = {
        "id": video_id,
        "url": url,
        "title": str(raw.get("title") or ("视频 " + video_id)).strip(),
        "artist": str(raw.get("artist") or "").strip(),
        "tags": [str(tag).strip() for tag in tags if str(tag).strip()],
        "thumbnail": str(raw.get("thumbnail") or ""),
        "duration": str(raw.get("duration") or ""),
        "duration_seconds": float(raw.get("duration_seconds") or 0) or 0.0,
        "views": str(raw.get("views") or ""),
        "upload_date": str(raw.get("upload_date") or ""),
        "score": round(float(score), 3),
        "how": how,
        "note": note,
    }
    if not payload["duration_seconds"] and payload["duration"]:
        parsed = parse_duration_text(payload["duration"])
        if parsed:
            payload["duration_seconds"] = float(parsed)
    return payload


def _inspect_match(candidate, inspect, proxy):
    """对候选条目解析详情补全作者/TAG 等；解析失败时退回搜索摘要。"""
    url = str(candidate.get("url") or "")
    if not url:
        return None
    try:
        details = inspect(url, proxy=proxy)
    except Exception as exc:  # noqa: BLE001 - 解析失败仍可用搜索摘要导入
        return None, "联网补全失败：%s" % exc
    if not isinstance(details, dict):
        return None, "联网补全结果为空"
    merged = dict(candidate)
    for key in ("id", "url", "title", "artist", "tags", "thumbnail",
                "duration", "duration_seconds", "views", "upload_date"):
        value = details.get(key)
        if value not in (None, "", []):
            merged[key] = value
    return merged, ""


def _base_item(path, output_dir, existing_names, existing_ids, existing_paths):
    path = Path(path)
    try:
        stat = path.stat()
        size = stat.st_size
    except OSError:
        return None
    name = path.name
    suffix = path.suffix.lower()
    try:
        resolved = str(path.resolve()).lower()
    except OSError:
        resolved = str(path).lower()
    features = mp4_features(path)
    duration_seconds = features.get("duration_seconds") or 0.0
    item = {
        "path": str(path),
        "filename": name,
        "suffix": suffix,
        "size": size,
        "size_human": human_size(size),
        "duration_seconds": round(float(duration_seconds), 2),
        "duration_text": format_duration(duration_seconds),
        "width": int(features.get("width") or 0),
        "height": int(features.get("height") or 0),
        "id": "",
        "id_source": "",
        "query": "",
        "title_hint": clean_title_from_name(name),
        "state": "unmatched",
        "match": None,
        "candidates": [],
        "note": "",
        "existing": False,
        "existing_target": "",
    }
    existing_id = ""
    if resolved in existing_paths:
        item["existing"] = True
        item["existing_target"] = name
    elif name.lower() in existing_names:
        item["existing"] = True
        item["existing_target"] = name
    existing_id, _source = detect_video_id(name)
    if not item["existing"] and existing_id and existing_id in existing_ids:
        item["existing"] = True
        item["existing_target"] = existing_ids[existing_id]
    return item


def _match_item(item, search, inspect, proxy):
    filename = item["filename"]
    duration = float(item.get("duration_seconds") or 0)
    detected_id, id_source = detect_video_id(filename)
    item["id"] = detected_id
    item["id_source"] = id_source
    note = ""
    candidates = []
    chosen = None
    how = ""
    query = ""
    if detected_id:
        # 可识别编号：直接搜索数字，按编号精确匹配；搜索没命中再用公开链接核对一次。
        query = detected_id
        found = None
        try:
            rows = search(detected_id, results=20, proxy=proxy) or []
        except Exception as exc:  # noqa: BLE001
            rows = []
            note = "按编号搜索失败：%s" % exc
        for row in rows:
            if str(row.get("id") or "") == detected_id:
                found = row
                how = "id-search"
                break
        if found is None:
            try:
                details = inspect("https://hanime1.me/watch?v=" + detected_id, proxy=proxy)
                if isinstance(details, dict) and details:
                    found = details
                    how = "id-direct"
            except Exception as exc:  # noqa: BLE001
                note = (note + "；" if note else "") + "按编号核对失败：%s" % exc
        if found is not None:
            chosen = dict(found)
            chosen["url"] = str(chosen.get("url") or
                                ("https://hanime1.me/watch?v=" + detected_id))
    else:
        # 识别不出编号：按标题特征搜索 + 相似度匹配（时长作为辅助特征）。
        queries = _search_queries(filename)
        if not queries:
            note = "文件名没有可用于搜索的标题特征"
        local_duration = duration or 0.0
        seen = set()
        for title_query in queries:
            query = query or title_query
            try:
                rows = search(title_query, results=20, proxy=proxy) or []
            except Exception as exc:  # noqa: BLE001
                note = (note + "；" if note else "") + "搜索失败：%s" % exc
                continue
            for row in rows:
                row_id = str(row.get("id") or "")
                if row_id and row_id in seen:
                    continue
                seen.add(row_id)
                row = dict(row)
                row["url"] = str(row.get("url") or
                                 ("https://hanime1.me/watch?v=" + row_id if row_id else ""))
                score = _score_candidate(title_query, row, local_duration)
                candidates.append({
                    "id": row_id,
                    "url": row["url"],
                    "title": str(row.get("title") or ""),
                    "artist": str(row.get("artist") or ""),
                    "duration": str(row.get("duration") or ""),
                    "thumbnail": str(row.get("thumbnail") or ""),
                    "score": round(score, 3),
                    "_raw": row,
                })
        candidates.sort(key=lambda entry: (-entry["score"], entry["id"]))
        if candidates and candidates[0]["score"] >= MATCH_THRESHOLD:
            best = candidates[0]
            chosen = dict(best["_raw"])
            chosen["url"] = best["url"]
            how = "feature-search"
    for entry in candidates:
        entry.pop("_raw", None)
    item["candidates"] = candidates[:5]
    item["query"] = query
    if chosen is None:
        item["state"] = "unmatched"
        if detected_id:
            note = "按编号 %s 未匹配到 H 站条目" % detected_id + (
                "（%s）" % note if note else "")
        elif not note:
            note = "未找到足够相似的 H 站条目"
        item["note"] = note
        return item
    score = 1.0
    if how == "feature-search" and candidates:
        score = candidates[0]["score"]
    elif duration and chosen.get("duration"):
        # 编号命中时也校一下时长，只作为提示，不影响是否匹配。
        delta = abs(duration - _candidate_duration(chosen))
        if delta > DURATION_FAR_TOLERANCE:
            note = (note + "；" if note else "") + "编号命中但时长相差较大，请核对"
    merged = chosen
    inspect_note = ""
    if how != "id-direct":
        # 编号直连核对时 chosen 已经是 inspect 的完整结果，不必再解析一次。
        merged, inspect_note = _inspect_match(chosen, inspect, proxy)
        if merged is None:
            merged = chosen
    if inspect_note:
        note = (note + "；" if note else "") + inspect_note
    payload = _match_payload(merged, score=score, how=how, note="")
    payload["id"] = str(payload.get("id") or detected_id)
    payload["url"] = str(payload.get("url") or chosen.get("url") or "")
    payload["note"] = note
    item["state"] = "matched"
    item["match"] = payload
    item["note"] = note
    return item


def collect_video_files(paths):
    """展开文件/文件夹路径，返回去重后的视频文件列表（按路径排序）。"""
    found = []
    seen = set()
    for raw in paths or []:
        value = str(raw or "").strip().strip('"')
        if not value:
            continue
        root = Path(value).expanduser()
        try:
            if root.is_dir():
                candidates = sorted(
                    (child for child in root.rglob("*")
                     if child.is_file() and child.suffix.lower() in VIDEO_IMPORT_SUFFIXES
                     and not any(part.startswith(".") for part in child.relative_to(root).parts)),
                    key=lambda child: str(child).lower(),
                )
            elif root.is_file() and root.suffix.lower() in VIDEO_IMPORT_SUFFIXES:
                candidates = [root]
            else:
                candidates = []
        except OSError:
            continue
        for child in candidates:
            try:
                key = str(child.resolve()).lower()
            except OSError:
                key = str(child).lower()
            if key in seen:
                continue
            seen.add(key)
            found.append(child)
            if len(found) >= MAX_IMPORT_FILES:
                return found
    return found


def _existing_state(output_dir):
    names = {}
    paths = set()
    try:
        for child in Path(output_dir).iterdir():
            if child.is_file() and child.suffix.lower() in VIDEO_IMPORT_SUFFIXES:
                names[child.name.lower()] = child.name
                try:
                    paths.add(str(child.resolve()).lower())
                except OSError:
                    pass
    except OSError:
        pass
    ids = {}
    try:
        for row in video_jobs.library_videos(output_dir):
            video_id = str(row.get("video_id") or "")
            if video_id and video_id not in ids:
                ids[video_id] = row["filename"]
    except Exception:  # noqa: BLE001
        pass
    return names, ids, paths


def scan_videos(paths, output_dir, *, search=None, inspect=None, proxy="", workers=4):
    """扫描并匹配待导入视频：返回预览（每条含匹配结果/候选/是否已入库）。

    离线测试可注入 `search` / `inspect` 桩函数；`workers` 控制并发匹配数。
    """
    output_dir = Path(output_dir)
    search = search or _default_search
    inspect = inspect or _default_inspect
    files = collect_video_files(paths)
    existing_names, existing_ids, existing_paths = _existing_state(output_dir)
    if not files:
        return {
            "output_dir": str(output_dir), "scanned_at": time.time(), "items": [],
            "total": 0, "matched": 0, "unmatched": 0, "existing": 0,
        }

    def run_one(path):
        item = _base_item(path, output_dir, existing_names, existing_ids, existing_paths)
        if item is None:
            return None
        if item["existing"]:
            item["state"] = "existing"
            item["note"] = "已在视频库，导入时跳过"
            return item
        try:
            item = _match_item(item, search, inspect, proxy)
        except Exception as exc:  # noqa: BLE001 - 单个文件匹配失败不影响其它
            item["state"] = "unmatched"
            item["note"] = "匹配异常：%s" % exc
        # 匹配到编号后，若库里已有同一个 H1 编号也算已入库。
        match = item.get("match") or {}
        match_id = str(match.get("id") or item.get("id") or "")
        if match_id and match_id in existing_ids and not item["existing"]:
            item["existing"] = True
            item["existing_target"] = existing_ids[match_id]
        return item

    workers = max(1, min(int(workers or 1), 8))
    if workers == 1 or len(files) == 1:
        items = [run_one(path) for path in files]
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            items = list(pool.map(run_one, files))
    items = [item for item in items if item is not None]
    return {
        "output_dir": str(output_dir),
        "scanned_at": time.time(),
        "items": items,
        "total": len(items),
        "matched": sum(1 for item in items if item["state"] == "matched"),
        "unmatched": sum(1 for item in items if item["state"] == "unmatched"),
        "existing": sum(1 for item in items if item["existing"]),
    }


# ---------------------------------------------------------------- 导入落盘

def _safe_title(value):
    title = _BAD_FILENAME.sub("_", str(value or ""))
    title = re.sub(r"[\ud800-\udfff]", "_", title).strip(" .")
    return title[:60].rstrip(" .") or "video"


def _existing_id_names(output_dir):
    rows = {}
    try:
        for row in video_jobs.library_videos(output_dir):
            video_id = str(row.get("video_id") or "")
            if video_id and video_id not in rows:
                rows[video_id] = row["filename"]
    except Exception:  # noqa: BLE001
        pass
    return rows


def target_filename(item, output_dir=None, existing_names=None, existing_ids=None):
    """给出导入后的目标文件名：匹配到编号时统一成 `H1-<编号>-<标题><后缀>`。"""
    source = Path(str(item.get("path") or ""))
    filename = source.name or str(item.get("filename") or "")
    suffix = source.suffix.lower() or str(item.get("suffix") or ".mp4").lower()
    match = item.get("match") or {}
    video_id = str(match.get("id") or item.get("id") or "")
    if match and video_id:
        if re.match(r"^H1-%s-" % re.escape(video_id), filename, re.I):
            return filename
        title = _safe_title(match.get("title") or item.get("title_hint") or ("video " + video_id))
        return "H1-%s-%s%s" % (video_id, title, suffix)
    return _BAD_FILENAME.sub("_", filename)


def _unique_name(output_dir, name, existing_names):
    if name.lower() not in existing_names and not (Path(output_dir) / name).exists():
        return name
    stem = Path(name).stem
    suffix = Path(name).suffix
    index = 2
    while True:
        candidate = "%s (%d)%s" % (stem, index, suffix)
        if candidate.lower() not in existing_names and not (Path(output_dir) / candidate).exists():
            return candidate
        index += 1


def _index_entry(item, target, size):
    match = item.get("match") or {}
    entry = {
        "added": time.time(),
        "size": int(size or 0),
        "title": str(match.get("title") or item.get("title_hint") or Path(target).stem),
    }
    video_id = str(match.get("id") or item.get("id") or "")
    if video_id:
        entry["id"] = video_id
    url = str(match.get("url") or "")
    if url:
        entry["url"] = url
    for key in video_jobs.VIDEO_META_KEYS:
        value = match.get(key)
        if value not in (None, "", []):
            entry[key] = value
    return entry


def _remember_index(output_dir, filename, entry):
    """把一条索引写回 `.hud/video_index.json`（与 VideoJobs 用同一份文件）。"""
    with _INDEX_LOCK:
        index = video_jobs._read_index(output_dir)  # noqa: SLF001 - 同包索引复用
        index[filename] = entry
        video_jobs._write_index(output_dir, index)  # noqa: SLF001


def import_videos(items, output_dir, *, skip_existing=True,
                  on_progress=None, should_stop=None):
    """把已扫描/匹配的条目复制进视频库并写索引；返回导入结果明细。"""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    existing_names, existing_ids, _paths = _existing_state(output_dir)
    valid = [item for item in (items or []) if isinstance(item, dict) and item.get("path")]
    imported = []
    skipped = []
    errors = []
    copied = 0
    total = len(valid)
    for index, item in enumerate(valid, 1):
        if should_stop is not None and should_stop():
            errors.append("导入被取消")
            break
        source = Path(str(item.get("path") or ""))
        filename = source.name or str(item.get("filename") or "")
        current = filename
        if on_progress is not None:
            try:
                on_progress(index - 1, total, current)
            except Exception:  # noqa: BLE001
                pass
        try:
            if not source.is_file():
                skipped.append({"source": str(source), "filename": filename,
                                "reason": "源文件不存在"})
            elif source.suffix.lower() not in VIDEO_IMPORT_SUFFIXES:
                skipped.append({"source": str(source), "filename": filename,
                                "reason": "不是支持的视频格式"})
            else:
                match = item.get("match") or {}
                video_id = str(match.get("id") or item.get("id") or "")
                wanted = target_filename(item, output_dir, existing_names, existing_ids)
                existing_name = ""
                if skip_existing:
                    if wanted.lower() in existing_names:
                        existing_name = existing_names[wanted.lower()]
                    elif video_id and video_id in existing_ids:
                        existing_name = existing_ids[video_id]
                if existing_name:
                    skipped.append({"source": str(source), "filename": filename,
                                    "target": existing_name, "reason": "已存在"})
                    # 已有文件但缺元数据时补写索引（例如之前按文件名导入过的）。
                    if match:
                        try:
                            existing_path = output_dir / existing_name
                            entry = _index_entry(item, existing_name, existing_path.stat().st_size)
                            _remember_index(output_dir, existing_name, entry)
                        except OSError:
                            pass
                else:
                    target_name = _unique_name(output_dir, wanted, existing_names)
                    target = output_dir / target_name
                    try:
                        same = source.resolve() == target.resolve()
                    except OSError:
                        same = False
                    if not same:
                        shutil.copy2(str(source), str(target))
                        copied += 1
                    existing_names[target_name.lower()] = target_name
                    match_id = str(match.get("id") or video_id or "")
                    if match_id:
                        existing_ids[match_id] = target_name
                    entry = _index_entry(item, target_name, target.stat().st_size)
                    _remember_index(output_dir, target_name, entry)
                    imported.append({
                        "source": str(source),
                        "filename": filename,
                        "target": target_name,
                        "size": target.stat().st_size,
                        "id": match_id,
                        "title": str(match.get("title") or item.get("title_hint") or Path(target_name).stem),
                        "matched": bool(match),
                        "url": str(match.get("url") or ""),
                    })
        except Exception as exc:  # noqa: BLE001
            LOG.exception("导入视频失败: %s", source)
            errors.append("%s：%s" % (filename, exc))
        if on_progress is not None:
            try:
                on_progress(index, total, current)
            except Exception:  # noqa: BLE001
                pass
    return {
        "ok": not errors,
        "imported": imported,
        "skipped": skipped,
        "errors": errors,
        "copied": copied,
        "total": total,
    }
