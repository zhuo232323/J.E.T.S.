# -*- coding: utf-8 -*-
"""本地“记忆文件夹”：缓存搜索页、本子详情和封面。

只保存公开的展示信息，不保存账号、密码、cookies 或图片二进制以外的内容。
所有写入都是原子替换；默认不设条数上限，改为按有效期自动清理失效记录
（过期的搜索页/详情/封面、官网已下架的本子、目标目录已不存在的导入记录）。
"""
import hashlib
import json
import logging
import os
import shutil
import threading
import time
from pathlib import Path

LOG = logging.getLogger("jmhud.memory")

# 设置页可调的上限；0 表示「无上限」，数值也用于后端校验，避免前端乱填。
LIMIT_RANGES = {
    "max_albums": (0, 50000),
    "max_searches": (0, 2000),
    "max_covers": (0, 20000),
    "max_failures": (0, 5000),
}
LIMIT_LABELS = {
    "max_albums": "车号记录",
    "max_searches": "搜索页缓存",
    "max_covers": "封面缓存",
    "max_failures": "导入失败记录",
}

# 自动清理：封面超过 90 天没人再看就删（需要时会重新抓）；导入失败记录留 30 天。
COVER_TTL = 90 * 86400
FAILURE_TTL = 30 * 86400


class MemoryError(ValueError):
    """记忆文件夹不可用或内容不合法。"""


def _now():
    return time.time()


def _human_size(size):
    size = float(size or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return ("%.0f %s" if unit == "B" else "%.1f %s") % (size, unit)
        size /= 1024.0
    return "%.1f GB" % size


def _plain_tags(value):
    if not value:
        return []
    if isinstance(value, str):
        return [value]
    try:
        return [str(x) for x in value if str(x).strip()]
    except TypeError:
        return []


class MemoryStore:
    def __init__(self, root, settings_path, *, album_ttl=30 * 86400,
                 album_fresh_ttl=7 * 86400, search_ttl=6 * 3600,
                 search_fresh_ttl=15 * 60, max_albums=0, max_searches=0,
                 max_covers=0, max_failures=0):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.covers_dir = self.root / "covers"
        self.searches_dir = self.root / "searches"
        self.covers_dir.mkdir(parents=True, exist_ok=True)
        self.searches_dir.mkdir(parents=True, exist_ok=True)
        self.albums_path = self.root / "albums.json"
        self.imported_path = self.root / "imported.json"
        self.failures_path = self.root / "failures.json"
        self.settings_path = Path(settings_path)
        self.album_ttl = int(album_ttl)
        self.album_fresh_ttl = int(album_fresh_ttl)
        self.search_ttl = int(search_ttl)
        self.search_fresh_ttl = int(search_fresh_ttl)
        self.max_albums = int(max_albums)
        self.max_searches = int(max_searches)
        self.max_covers = int(max_covers)
        self.max_failures = int(max_failures)
        self._lock = threading.RLock()
        self._albums = self._load_map(self.albums_path)
        self._imported = self._load_map(self.imported_path)
        self._failures = self._load_map(self.failures_path)
        self._settings = self._load_settings()
        self._enabled = bool(self._settings.get("enabled", True))
        self._prune_stats = None
        for name in LIMIT_RANGES:
            value = self._settings.get(name)
            if isinstance(value, int) and value >= 0:
                setattr(self, name, value)

    # ---------- 设置

    def _load_settings(self):
        try:
            data = json.loads(self.settings_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError, TypeError):
            return {}

    def _save_settings_locked(self):
        data = {"enabled": bool(self._enabled)}
        for name in LIMIT_RANGES:
            data[name] = int(getattr(self, name))
        self._write_json(self.settings_path, data)

    @property
    def enabled(self):
        return bool(self._enabled)

    def set_enabled(self, enabled):
        enabled = bool(enabled)
        with self._lock:
            self._enabled = enabled
            self._save_settings_locked()
        LOG.info("记忆文件夹: %s", "开启" if enabled else "关闭")
        return self.status()

    def set_limits(self, *, max_albums=None, max_searches=None,
                   max_covers=None, max_failures=None):
        """调整各类缓存上限（0 表示无上限），立即裁剪超出的旧记录并持久化。"""
        values = {
            "max_albums": max_albums,
            "max_searches": max_searches,
            "max_covers": max_covers,
            "max_failures": max_failures,
        }
        parsed = {}
        for name, value in values.items():
            if value is None or value == "":
                continue
            try:
                number = int(value)
            except (TypeError, ValueError):
                raise MemoryError("%s上限必须是整数" % LIMIT_LABELS[name]) from None
            low, high = LIMIT_RANGES[name]
            if not low <= number <= high:
                raise MemoryError("%s上限需在 %d–%d 之间（0 表示无上限）"
                                  % (LIMIT_LABELS[name], low, high))
            parsed[name] = number
        if not parsed:
            return self.status()
        with self._lock:
            for name, number in parsed.items():
                setattr(self, name, number)
            self._save_settings_locked()
            self._trim_albums_locked()
            self._save_albums_locked()
            self._trim_failures_locked()
            self._save_failures_locked()
        self._trim_search_files()
        self._trim_cover_files()
        LOG.info("记忆上限已更新: %s", parsed)
        return self.status()

    # ---------- 公共状态

    def status(self):
        with self._lock:
            albums = len(self._albums)
            imported = len(self._imported)
            failures = len(self._failures)
            recent_failures = sorted(
                (dict(record) for record in self._failures.values()),
                key=lambda r: float(r.get("at") or 0), reverse=True)[:5]
        searches = len(list(self.searches_dir.glob("*.json")))
        covers = len(list(self.covers_dir.glob("*.jpg")))
        size = self._dir_size()
        return {
            "enabled": self.enabled,
            "path": str(self.root),
            "albums": albums,
            "searches": searches,
            "covers": covers,
            "imported": imported,
            "failures": failures,
            "recent_failures": recent_failures,
            "size": size,
            "size_human": _human_size(size),
            "album_ttl_hours": round(self.album_ttl / 3600.0, 1),
            "album_fresh_ttl_hours": round(self.album_fresh_ttl / 3600.0, 1),
            "search_ttl_hours": round(self.search_ttl / 3600.0, 1),
            "search_fresh_ttl_minutes": round(self.search_fresh_ttl / 60.0, 1),
            "max_albums": self.max_albums,
            "max_searches": self.max_searches,
            "max_covers": self.max_covers,
            "max_failures": self.max_failures,
            "unlimited": {name: int(getattr(self, name)) <= 0
                          for name in LIMIT_RANGES},
            "cover_ttl_days": round(COVER_TTL / 86400.0, 1),
            "failure_ttl_days": round(FAILURE_TTL / 86400.0, 1),
            "auto_prune": dict(self._prune_stats) if self._prune_stats else None,
            "limit_ranges": {name: list(rng) for name, rng in LIMIT_RANGES.items()},
        }

    def clear(self):
        with self._lock:
            self._albums = {}
            self._imported = {}
            self._failures = {}
            for path in (self.albums_path, self.imported_path, self.failures_path):
                try:
                    path.unlink()
                except OSError:
                    pass
            for folder, pattern in ((self.searches_dir, "*.json"),
                                    (self.covers_dir, "*.jpg")):
                for path in folder.glob(pattern):
                    try:
                        path.unlink()
                    except OSError:
                        pass
        LOG.info("记忆文件夹已清空: %s", self.root)
        return self.status()

    # ---------- 搜索页缓存

    @staticmethod
    def search_key(search_type, query, page, order, time_, category, sub_category):
        raw = json.dumps([search_type, query, int(page or 1), order, time_,
                          category, sub_category], ensure_ascii=False,
                         sort_keys=True, default=str)
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()

    def get_search(self, key):
        cached = self.get_search_state(key)
        return cached[0] if cached else None

    def get_search_state(self, key):
        """返回 (payload, stale)；stale 表示超过新鲜期但仍在硬 TTL 内。"""
        if not self.enabled:
            return None
        path = self.searches_dir / (str(key) + ".json")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            age = _now() - float(data.get("saved_at") or 0)
            if age <= self.search_ttl:
                payload = data.get("payload")
                if isinstance(payload, dict):
                    return payload, age > self.search_fresh_ttl
        except (OSError, ValueError, TypeError):
            pass
        return None

    def put_search(self, key, payload):
        if not self.enabled or not isinstance(payload, dict):
            return
        path = self.searches_dir / (str(key) + ".json")
        with self._lock:
            now = _now()
            self._write_json(path, {
                "saved_at": now,
                "fetched_at": now,
                "payload": payload,
            })
            if self.max_searches > 0:
                try:
                    files = sorted(self.searches_dir.glob("*.json"),
                                   key=lambda p: p.stat().st_mtime, reverse=True)
                    for old in files[self.max_searches:]:
                        old.unlink()
                except OSError:
                    pass

    def remember_search(self, items):
        """把搜索结果里的公开字段记成“简略记录”，不覆盖已缓存的完整详情。"""
        if not self.enabled or not items:
            return
        now = _now()
        changed = False
        with self._lock:
            for item in items:
                album_id = str(item.get("id") or "").strip()
                if not album_id.isdigit() or len(album_id) > 12:
                    continue
                old = self._albums.get(album_id)
                if old and old.get("complete"):
                    continue
                record = dict(old or {})
                record.update({
                    "id": album_id,
                    "title": item.get("title") or record.get("title") or "",
                    "author": item.get("author") or record.get("author") or "",
                    "tags": _plain_tags(item.get("tags") or record.get("tags")),
                    "description": item.get("description") or record.get("description") or "",
                    "category": item.get("category") or record.get("category") or "",
                    "sub_category": item.get("sub_category") or record.get("sub_category") or "",
                    "complete": False,
                    "source": "search",
                    "updated_at": now,
                    "fetched_at": now,
                })
                if record != old:
                    self._albums[album_id] = record
                    changed = True
            if changed:
                self._trim_albums_locked()
                self._save_albums_locked()
        return changed

    # ---------- 本子详情缓存

    def get_album(self, album_id):
        cached = self.album_state(album_id)
        return cached[0] if cached else None

    def album_state(self, album_id):
        """返回 (record, stale)；stale 表示超过新鲜期但仍在硬 TTL 内。"""
        album_id = str(album_id or "").strip()
        if not self.enabled or not album_id.isdigit():
            return None
        with self._lock:
            record = self._albums.get(album_id)
            if not record or not record.get("complete"):
                return None
            try:
                age = _now() - float(
                    record.get("verified_at") or record.get("updated_at") or 0)
            except (TypeError, ValueError):
                return None
            if age > self.album_ttl:
                return None
            return dict(record), age > self.album_fresh_ttl

    def albums_snapshot(self):
        """整份本子记忆的浅拷贝，供本地库索引合并 TAG/日期（只读，不落盘）。"""
        with self._lock:
            return {key: dict(value) for key, value in self._albums.items()
                    if isinstance(value, dict)}

    def remove_album(self, album_id):
        """官网确认本子已删除时清理对应详情记忆。"""
        album_id = str(album_id or "").strip()
        if not album_id.isdigit():
            return False
        with self._lock:
            if album_id not in self._albums:
                return False
            self._albums.pop(album_id, None)
            self._save_albums_locked()
        LOG.info("已删除本子详情记忆 id=%s", album_id)
        return True

    def put_album(self, data):
        album_id = str((data or {}).get("id") or "").strip()
        if not self.enabled or not album_id.isdigit():
            return
        now = _now()
        record = {
            "id": album_id,
            "title": str(data.get("title") or ""),
            "author": str(data.get("author") or ""),
            "tags": _plain_tags(data.get("tags")),
            "works": _plain_tags(data.get("works")),
            "actors": _plain_tags(data.get("actors")),
            "description": str(data.get("description") or ""),
            "pages": data.get("pages"),
            "episodes": data.get("episodes"),
            "pub_date": data.get("pub_date"),
            "update_date": data.get("update_date"),
            "views": data.get("views"),
            "likes": data.get("likes"),
            "comments": data.get("comments"),
            "complete": True,
            "source": "album",
            "updated_at": now,
            "fetched_at": now,
            "verified_at": now,
        }
        with self._lock:
            self._albums[album_id] = record
            self._trim_albums_locked()
            self._save_albums_locked()

    def _trim_albums_locked(self):
        if self.max_albums <= 0:
            return
        while len(self._albums) > self.max_albums:
            oldest = min(self._albums.values(),
                         key=lambda r: float(r.get("updated_at") or 0))
            self._albums.pop(oldest.get("id"), None)

    def _trim_search_files(self):
        if self.max_searches <= 0:
            return
        with self._lock:
            try:
                files = sorted(self.searches_dir.glob("*.json"),
                               key=lambda p: p.stat().st_mtime, reverse=True)
                for old in files[self.max_searches:]:
                    old.unlink()
            except OSError:
                pass

    def _trim_cover_files(self):
        if self.max_covers <= 0:
            return
        with self._lock:
            try:
                files = sorted(self.covers_dir.glob("*.jpg"),
                               key=lambda p: p.stat().st_mtime, reverse=True)
                for old in files[self.max_covers:]:
                    old.unlink()
            except OSError:
                pass

    # ---------- 自动清理

    def prune_expired(self, library_ids=None, verify=None, verify_limit=12):
        """清掉已经失效的记录，并把设置了上限的类别裁回上限内。

        清理范围：
        - 搜索页缓存超过硬 TTL（默认 6 小时）；
        - 详情记录超过 30 天没校验过（本地库里的车号保留，缺页检测还要用）；
        - 封面超过 90 天没被访问；
        - 导入记录指向的目录已不存在（被删除/改名）；
        - 导入失败记录超过 30 天。

        verify(album_id) 可选：返回 True 表示官网确认已下架，None 表示这次判断不了。
        每次最多抽查 verify_limit 个最久没校验、且不在本地库里的详情，避免启动时打太多请求。
        返回 {"at": 时间戳, "removed": {...}}，调用方可用于推送状态。
        """
        now = _now()
        library = {str(x) for x in (library_ids or ())}
        try:
            verify_limit = max(0, int(verify_limit or 0))
        except (TypeError, ValueError):
            verify_limit = 0
        removed = {"albums": 0, "searches": 0, "covers": 0,
                   "failures": 0, "imported": 0, "gone": 0}
        albums_dirty = failures_dirty = imported_dirty = False
        with self._lock:
            for album_id, record in list(self._albums.items()):
                if album_id in library:
                    continue
                record = record if isinstance(record, dict) else {}
                try:
                    age = now - float(record.get("verified_at")
                                      or record.get("updated_at") or 0)
                except (TypeError, ValueError):
                    age = self.album_ttl + 1
                if age > self.album_ttl:
                    self._albums.pop(album_id, None)
                    removed["albums"] += 1
                    albums_dirty = True
            for album_id, record in list(self._failures.items()):
                record = record if isinstance(record, dict) else {}
                try:
                    age = now - float(record.get("at") or 0)
                except (TypeError, ValueError):
                    age = FAILURE_TTL + 1
                if age > FAILURE_TTL:
                    self._failures.pop(album_id, None)
                    removed["failures"] += 1
                    failures_dirty = True
            for album_id, record in list(self._imported.items()):
                record = record if isinstance(record, dict) else {}
                target = str(record.get("target") or "")
                if target and not Path(target).exists():
                    self._imported.pop(album_id, None)
                    removed["imported"] += 1
                    imported_dirty = True
            if albums_dirty:
                self._trim_albums_locked()
                self._save_albums_locked()
            if failures_dirty:
                self._save_failures_locked()
            if imported_dirty:
                self._write_json(self.imported_path, self._imported)

        for path in self.searches_dir.glob("*.json"):
            try:
                if now - path.stat().st_mtime > self.search_ttl:
                    path.unlink()
                    removed["searches"] += 1
            except OSError:
                continue
        for path in self.covers_dir.glob("*.jpg"):
            try:
                if now - path.stat().st_mtime > COVER_TTL:
                    path.unlink()
                    removed["covers"] += 1
            except OSError:
                continue

        gone_ids = []
        if verify is not None and verify_limit > 0:
            candidates = []
            with self._lock:
                for album_id, record in self._albums.items():
                    if album_id in library or not isinstance(record, dict):
                        continue
                    if not record.get("complete"):
                        continue
                    try:
                        age = now - float(record.get("verified_at")
                                          or record.get("updated_at") or 0)
                    except (TypeError, ValueError):
                        age = 0
                    if age > self.album_fresh_ttl:
                        candidates.append((age, album_id))
            candidates.sort(reverse=True)
            for _, album_id in candidates[:verify_limit]:
                try:
                    gone = verify(album_id)
                except Exception:  # noqa: BLE001
                    gone = None
                if gone:
                    with self._lock:
                        if self._albums.pop(album_id, None) is not None:
                            self._save_albums_locked()
                    removed["gone"] += 1
                    gone_ids.append(album_id)

        self._prune_stats = {"at": now, "removed": removed,
                             "gone_ids": gone_ids}
        if any(removed.values()):
            LOG.info("记忆自动清理: %s", removed)
        return dict(self._prune_stats)

    # ---------- 导入记录 / 失败记录

    def remember_import(self, album_id, title, target):
        """记录已经成功复制到本地库的车号，供下次导入判断是否已入库。"""
        album_id = str(album_id or "").strip()
        if not self.enabled or not album_id.isdigit():
            return
        record = {
            "id": album_id,
            "title": str(title or ""),
            "target": str(target or ""),
            "at": _now(),
        }
        with self._lock:
            self._imported[album_id] = record
            self._write_json(self.imported_path, self._imported)

    def get_imported(self, album_id):
        album_id = str(album_id or "").strip()
        if not self.enabled or not album_id.isdigit():
            return None
        with self._lock:
            record = self._imported.get(album_id)
            return dict(record) if isinstance(record, dict) else None

    def remember_failure(self, album_id, reason, source=""):
        """记录导入分析时查不到的车号及原因，便于之后排查。"""
        album_id = str(album_id or "").strip()
        if not self.enabled or not album_id.isdigit():
            return
        reason = str(reason or "").strip()[:500]
        source = str(source or "").strip()[:500]
        with self._lock:
            old = self._failures.get(album_id) or {}
            try:
                count = int(old.get("count") or 0) + 1
            except (TypeError, ValueError):
                count = 1
            self._failures[album_id] = {
                "id": album_id,
                "reason": reason,
                "source": source,
                "at": _now(),
                "count": count,
            }
            self._trim_failures_locked()
            self._save_failures_locked()

    def _trim_failures_locked(self):
        if self.max_failures <= 0:
            return
        while len(self._failures) > self.max_failures:
            oldest = min(self._failures.values(),
                         key=lambda r: float(r.get("at") or 0))
            self._failures.pop(oldest.get("id"), None)

    def _save_failures_locked(self):
        self._write_json(self.failures_path, self._failures)

    def forget_failure(self, album_id):
        album_id = str(album_id or "").strip()
        if not album_id.isdigit():
            return
        with self._lock:
            if self._failures.pop(album_id, None) is not None:
                self._save_failures_locked()

    def failures(self, limit=20):
        with self._lock:
            records = [dict(record) for record in self._failures.values()]
        records.sort(key=lambda r: float(r.get("at") or 0), reverse=True)
        return records[:max(1, int(limit or 20))]

    # ---------- 封面缓存

    def _cover_path(self, album_id, width):
        return self.covers_dir / ("%s_%d.jpg" % (album_id, width))

    def get_cover(self, album_id, width=96):
        album_id = str(album_id or "").strip()
        if not self.enabled or not album_id.isdigit():
            return None
        path = self._cover_path(album_id, max(48, min(int(width or 96), 240)))
        try:
            if path.is_file() and path.stat().st_size > 256:
                return path
        except OSError:
            pass
        return None

    def put_cover(self, album_id, width, source):
        album_id = str(album_id or "").strip()
        if not self.enabled or not album_id.isdigit():
            return
        source = Path(source)
        if not source.is_file() or source.stat().st_size <= 256:
            return
        target = self._cover_path(album_id, max(48, min(int(width or 96), 240)))
        tmp = target.with_name(".%s.%s.tmp.jpg" % (target.stem, time.time_ns()))
        with self._lock:
            try:
                shutil.copyfile(source, tmp)
                os.replace(tmp, target)
                if self.max_covers > 0:
                    try:
                        files = sorted(self.covers_dir.glob("*.jpg"),
                                       key=lambda p: p.stat().st_mtime, reverse=True)
                        for old in files[self.max_covers:]:
                            old.unlink()
                    except OSError:
                        pass
            except OSError as exc:
                LOG.warning("保存记忆封面失败 album=%s: %s", album_id, exc)
            finally:
                try:
                    tmp.unlink()
                except OSError:
                    pass

    # ---------- 内部

    @staticmethod
    def _load_map(path):
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            return {str(k): v for k, v in data.items() if isinstance(v, dict)}
        except (OSError, ValueError, TypeError):
            return {}

    def _save_albums_locked(self):
        self._write_json(self.albums_path, self._albums)

    def _dir_size(self):
        total = 0
        try:
            for path in self.root.rglob("*"):
                if path.is_file():
                    total += path.stat().st_size
        except OSError:
            pass
        return total

    @staticmethod
    def _write_json(path, data):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(".%s.%s.tmp" % (path.name, time.time_ns()))
        try:
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2,
                                      default=str), encoding="utf-8")
            os.replace(tmp, path)
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass
