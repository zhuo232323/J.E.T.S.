# -*- coding: utf-8 -*-
"""本地库画像与推荐打分。

链路：HudApp.recommend() 用记忆里的 TAG/作者/系列算画像，按画像去站内搜同 TAG、
同作者的本子，再交给这里打分、去重、排除已入库、生成推荐理由。

这里只做纯计算（给定画像和候选列表就能出结果），网络与缓存在 core.py 里，
所以 tests/manual/test_recommend.py 可以完全离线跑。
"""

from __future__ import annotations

# 几乎所有本子都带、对区分口味没帮助的 TAG（命中这些不给分）。
COMMON_TAGS = {
    "同人志", "同人", "同人誌", "汉化", "漢化", "中文", "中文翻译", "中国翻译",
    "翻译", "翻譯", "無修正", "无修正", "全彩", "黑白", "短篇", "连载", "連載",
    "单行本", "單行本", "漫画", "漫畫", "成人", "一般向", "杂志", "雜誌",
    "中文字幕", "中文翻譯",
}

# 作者/系列权重：库里有几个本子就有几份，但单作者最多 2.5 分，避免一个人刷屏。
AUTHOR_SCORE = 2.5
WORK_SCORE = 1.2
MAX_SOURCES = 6


def _clean_list(value):
    """把 tags/works 这类字段统一成去重后的非空字符串列表。"""
    if value is None:
        return []
    if isinstance(value, str):
        raw = [value]
    elif isinstance(value, (list, tuple, set)):
        raw = list(value)
    else:
        return []
    out = []
    for item in raw:
        text = str(item or "").strip()
        if text and text not in out:
            out.append(text)
    return out


def _split_authors(value):
    """记忆里的 author 可能是「甲、乙」「甲,乙」「甲/乙」。"""
    if not value:
        return []
    text = str(value)
    for sep in ("、", "，", ",", "/", "；", ";", "&", "＆"):
        text = text.replace(sep, "\n")
    return [part.strip() for part in text.split("\n") if part.strip()]


def _tag_weight(share):
    """出现得越普遍越不能说明口味；0.5 以上的 TAG 基本等于噪音。"""
    if share >= 0.5:
        return 0.12
    if share >= 0.3:
        return 0.35
    if share >= 0.15:
        return 0.7
    return 1.0


def build_profile(albums, max_tags=8, max_authors=4, max_works=4):
    """albums: [{"tags": [...], "author": "...", "works": [...]}, ...]"""
    albums = [a for a in (albums or []) if isinstance(a, dict)]
    if not albums:
        return {"total": 0, "tagged": 0, "tags": [], "authors": [],
                "works": [], "categories": [], "library_total": 0}

    tag_counts = {}
    author_counts = {}
    work_counts = {}
    for meta in albums:
        for tag in _clean_list(meta.get("tags")):
            tag_counts[tag] = tag_counts.get(tag, 0) + 1
        for author in _split_authors(meta.get("author")):
            author_counts[author] = author_counts.get(author, 0) + 1
        for work in _clean_list(meta.get("works")):
            work_counts[work] = work_counts.get(work, 0) + 1

    total = len(albums)
    tags = []
    for name, count in tag_counts.items():
        share = count / float(total)
        weight = _tag_weight(share)
        if name in COMMON_TAGS:
            weight *= 0.25
        tags.append({"name": name, "count": count, "share": round(share, 3),
                     "weight": round(weight, 3)})
    tags.sort(key=lambda row: (-row["count"], -row["weight"], row["name"]))
    tags = tags[:max_tags]

    authors = [{"name": name, "count": count, "weight": round(min(1.0, count), 3)}
               for name, count in author_counts.items()]
    authors.sort(key=lambda row: (-row["count"], row["name"]))
    authors = authors[:max_authors]

    works = [{"name": name, "count": count}
             for name, count in work_counts.items()]
    works.sort(key=lambda row: (-row["count"], row["name"]))
    works = works[:max_works]

    return {"total": total, "tagged": total, "tags": tags, "authors": authors,
            "works": works, "categories": [], "library_total": total}


def _candidate_text(cand):
    return " ".join([str(cand.get("title") or ""),
                     " ".join(_clean_list(cand.get("tags")))])


def rank(profile, groups, library_ids=(), limit=36, exclude_ids=()):
    """给候选打分并排序。

    groups: [{"kind": "tag"|"author", "value": "...", "items": [候选, ...]}, ...]
    候选字段：id/title/author/tags/category/sub_category。
    exclude_ids: 上一批已经推荐过的本子，优先排到后面，让「换一批」能换新。
    """
    limit = max(1, int(limit or 36))
    tag_w = {t["name"]: t["weight"] for t in (profile.get("tags") or [])}
    author_w = {a["name"]: a["weight"] for a in (profile.get("authors") or [])}
    works = [w["name"] for w in (profile.get("works") or [])]
    library = {str(item) for item in (library_ids or [])}

    items = []
    seen = set()
    for group in groups or []:
        kind = str(group.get("kind") or "")
        value = str(group.get("value") or "")
        for cand in group.get("items") or []:
            if not isinstance(cand, dict):
                continue
            album_id = str(cand.get("id") or "").strip()
            if not album_id or album_id in library or album_id in seen:
                continue
            seen.add(album_id)
            tags = _clean_list(cand.get("tags"))
            matched = [tag for tag in tags if tag in tag_w]
            score = sum(tag_w[tag] for tag in matched)
            author = str(cand.get("author") or "").strip()
            author_hit = author if author in author_w else ""
            if author_hit:
                score += AUTHOR_SCORE * author_w[author_hit]
            text = _candidate_text(cand).lower()
            work_hits = [work for work in works
                         if work and work.lower() in text]
            if work_hits:
                score += WORK_SCORE
            if score <= 0:
                continue
            reasons = []
            if author_hit:
                reasons.append("作者「%s」" % author_hit)
            if work_hits:
                reasons.append("系列「%s」" % work_hits[0])
            if matched:
                reasons.append("同 TAG：%s" % "、".join(matched[:3]))
            if not reasons:
                reasons.append("同 TAG")
            items.append({
                "id": album_id,
                "title": str(cand.get("title") or ""),
                "author": author,
                "tags": tags,
                "category": str(cand.get("category") or ""),
                "sub_category": str(cand.get("sub_category") or ""),
                "score": round(score, 2),
                "matched": matched,
                "reason": " · ".join(reasons),
                "source": "%s:%s" % (kind, value),
            })

    items.sort(key=lambda row: (-row["score"], row["id"]))
    # 同一作者最多 3 本，避免「换一批」总被同一个作者霸屏。
    capped, overflow, per_author = [], [], {}
    for row in items:
        author = row.get("author") or ""
        if author and per_author.get(author, 0) >= 3:
            overflow.append(row)
            continue
        if author:
            per_author[author] = per_author.get(author, 0) + 1
        capped.append(row)
    items = capped + overflow
    if exclude_ids:
        # 「换一批」：上一批出过的排到后面，不够时才回填，避免整批不动。
        blocked = {str(x) for x in exclude_ids}
        fresh = [row for row in items if row["id"] not in blocked]
        stale = [row for row in items if row["id"] in blocked]
        items = fresh + stale
    return items[:limit]


def rank_local(profile, albums, library_ids=(), limit=36, exclude_ids=()):
    """离线兜底：从记忆里「看过但没入库」的本子里挑相似度高的。"""
    candidates = []
    for meta in albums or []:
        if not isinstance(meta, dict):
            continue
        candidates.append({
            "id": meta.get("id"),
            "title": meta.get("title") or "",
            "author": meta.get("author") or "",
            "tags": _clean_list(meta.get("tags")),
            "category": "",
            "sub_category": "",
        })
    items = rank(profile, [{"kind": "memory", "value": "本地记忆",
                            "items": candidates}],
                 library_ids=library_ids, limit=limit, exclude_ids=exclude_ids)
    for item in items:
        item["reason"] = "你浏览过 · " + item["reason"] if item["reason"] else "你浏览过"
    return items


def summarize_categories(items, limit=4):
    """统计推荐结果里出现最多的分类，用于画像显示。"""
    counts = {}
    for item in items or []:
        name = str(item.get("category") or "").strip()
        if not name:
            continue
        counts[name] = counts.get(name, 0) + 1
    rows = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return [{"name": name, "count": count} for name, count in rows[:limit]]
