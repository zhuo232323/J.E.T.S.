# -*- coding: utf-8 -*-
"""下载失败记录（默认开启，无开关）。

用途：记下「哪些本子这次没下完整」，用户点「一键修复缺页」时优先补这些本子。
记录只存车号/标题/目录/错误/时间，不存 token 之类的敏感信息；默认保留 90 天，
最多 500 条，成功下完或修复完整后自动清除。
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

TTL_SECONDS = 90 * 86400
MAX_ITEMS = 500


def _now():
    return time.time()


class DownloadFailureStore(object):
    def __init__(self, path, *, ttl=TTL_SECONDS, limit=MAX_ITEMS):
        self.path = Path(path)
        self.ttl = max(0, int(ttl or 0))
        self.limit = max(1, int(limit or 1))
        self._lock = threading.RLock()
        self._items = self._load()

    # ---------- 读写

    def _load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return []
        raw = data.get("items") if isinstance(data, dict) else data
        items = []
        for item in raw or []:
            if not isinstance(item, dict):
                continue
            album_id = str(item.get("album_id") or "").strip()
            if not album_id.isdigit():
                continue
            items.append({
                "album_id": album_id,
                "title": str(item.get("title") or ""),
                "rel": str(item.get("rel") or ""),
                "error": str(item.get("error") or "")[:300],
                "at": float(item.get("at") or 0),
                "attempts": max(1, int(item.get("attempts") or 1)),
                "missing": max(0, int(item.get("missing") or 0)),
            })
        return items

    def _save(self):
        payload = {"version": 1, "items": self._items}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=1)
        tmp.replace(self.path)

    def prune(self, now=None):
        """清掉过期记录 + 超出上限的旧记录，返回删除条数。"""
        now = _now() if now is None else float(now)
        with self._lock:
            before = len(self._items)
            if self.ttl:
                self._items = [item for item in self._items
                               if now - float(item.get("at") or 0) < self.ttl]
            self._items.sort(key=lambda item: -float(item.get("at") or 0))
            if len(self._items) > self.limit:
                self._items = self._items[:self.limit]
            removed = before - len(self._items)
            if removed:
                try:
                    self._save()
                except OSError:
                    pass
            return removed

    # ---------- 查询

    def all(self):
        with self._lock:
            items = [dict(item) for item in self._items]
        items.sort(key=lambda item: -float(item.get("at") or 0))
        return items

    def ids(self):
        with self._lock:
            return {item["album_id"] for item in self._items}

    def get(self, album_id):
        album_id = str(album_id or "").strip()
        with self._lock:
            for item in self._items:
                if item["album_id"] == album_id:
                    return dict(item)
        return None

    def count(self):
        with self._lock:
            return len(self._items)

    # ---------- 写入

    def remember(self, album_id, *, title="", rel="", error="", missing=0):
        album_id = str(album_id or "").strip()
        if not album_id.isdigit():
            raise ValueError("车号不合法: %r" % (album_id,))
        now = _now()
        with self._lock:
            item = None
            for row in self._items:
                if row["album_id"] == album_id:
                    item = row
                    break
            if item is None:
                item = {"album_id": album_id, "title": "", "rel": "",
                        "error": "", "at": now, "attempts": 0, "missing": 0}
                self._items.append(item)
            item["attempts"] = int(item.get("attempts") or 0) + 1
            item["at"] = now
            if title:
                item["title"] = str(title)[:200]
            if rel:
                item["rel"] = str(rel)[:500]
            if error:
                item["error"] = str(error)[:300]
            if missing:
                item["missing"] = int(missing)
            self.prune(now)
            self._save()
            return dict(item)

    def forget(self, album_id):
        album_id = str(album_id or "").strip()
        with self._lock:
            before = len(self._items)
            self._items = [item for item in self._items if item["album_id"] != album_id]
            if len(self._items) == before:
                return False
            try:
                self._save()
            except OSError:
                pass
            return True

    def clear(self):
        with self._lock:
            count = len(self._items)
            self._items = []
            try:
                self._save()
            except OSError:
                pass
            return count
