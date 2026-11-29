# -*- coding: utf-8 -*-
"""在线搜索封面的磁盘缓存。

封面预览必须比正常下载更保守：只在浏览器真正滚动到时才请求，HUD 侧
最多同时抓 2 张，每张之间留间隔；同一车号只允许一个线程去抓，失败后
短期不再重试，避免因为预览把请求量放大。
"""
import logging
import os
import threading
import time
from pathlib import Path

from PIL import Image, ImageOps

LOG = logging.getLogger("jmhud.covers")


class CoverError(ValueError):
    """封面不可用（无图、抓取失败或正在退避）。"""


class CoverCache:
    def __init__(self, state_dir, fetcher, *, concurrency=2, min_interval=0.35,
                 missing_ttl=30 * 60, fail_cooldown=60):
        self.dir = Path(state_dir) / "covers"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.fetcher = fetcher
        self.min_interval = float(min_interval)
        self.missing_ttl = int(missing_ttl)
        self.fail_cooldown = int(fail_cooldown)
        self._sem = threading.BoundedSemaphore(max(1, int(concurrency)))
        self._rate_lock = threading.Lock()
        self._last_fetch = 0.0
        self._lock = threading.Lock()
        self._inflight = {}
        self._fail_until = 0.0

    @staticmethod
    def _album_id(value):
        text = str(value or "").strip()
        if not text.isdigit() or not (1 <= len(text) <= 12):
            raise CoverError("车号不合法")
        return text

    @staticmethod
    def _valid(path):
        try:
            return path.is_file() and path.stat().st_size > 256
        except OSError:
            return False

    def get(self, album_id, width=96):
        aid = self._album_id(album_id)
        width = max(48, min(int(width or 96), 240))
        path = self.dir / ("%s_%d.jpg" % (aid, width))
        if self._valid(path):
            return path

        missing = self.dir / ("%s.missing" % aid)
        try:
            if missing.exists() and time.time() - missing.stat().st_mtime < self.missing_ttl:
                raise CoverError("暂无封面")
        except OSError:
            pass

        key = (aid, width)
        with self._lock:
            event = self._inflight.get(key)
            owner = event is None
            if owner:
                event = threading.Event()
                self._inflight[key] = event

        if not owner:
            # 同一张图只让一个线程去抓，其余请求等结果。
            event.wait(timeout=30)
            if self._valid(path):
                return path
            raise CoverError("封面获取失败")

        try:
            return self._fetch(aid, width, path, missing)
        finally:
            with self._lock:
                self._inflight.pop(key, None)
            event.set()

    def _pace(self):
        with self._rate_lock:
            wait = self.min_interval - (time.time() - self._last_fetch)
            if wait > 0:
                time.sleep(wait)
            self._last_fetch = time.time()

    def _fetch(self, aid, width, path, missing):
        with self._sem:
            now = time.time()
            if now < self._fail_until:
                raise CoverError("封面请求暂时退避中")
            self._pace()
            tmp = self.dir / (".%s.%s.%s.jpg" % (aid, threading.get_ident(), time.time_ns()))
            try:
                self.fetcher(aid, tmp)
                if not tmp.is_file() or tmp.stat().st_size < 128:
                    raise CoverError("封面数据为空")
                self._normalize(tmp, path, width)
                try:
                    missing.unlink()
                except OSError:
                    pass
                return path
            except CoverError:
                self._mark_missing(missing)
                raise
            except Exception as exc:  # noqa: BLE001
                text = str(exc).lower()
                if any(key in text for key in ("429", "403", "451", "rate limit", "cloudflare", "封禁")):
                    self._fail_until = time.time() + 15 * 60
                elif "404" not in text and "not found" not in text:
                    self._fail_until = time.time() + self.fail_cooldown
                self._mark_missing(missing)
                LOG.warning("封面抓取失败 album=%s: %s: %s", aid, type(exc).__name__, exc)
                raise CoverError("封面获取失败") from exc
            finally:
                try:
                    tmp.unlink()
                except OSError:
                    pass

    def _mark_missing(self, missing):
        try:
            missing.write_text(str(int(time.time())), encoding="utf-8")
        except OSError:
            pass

    @staticmethod
    def _normalize(source, target, width):
        tmp_target = target.with_name(".%s.%s.tmp.jpg" % (target.stem, time.time_ns()))
        try:
            with Image.open(source) as im:
                im = ImageOps.exif_transpose(im)
                im.thumbnail((width, max(1, int(width * 4 / 3))))
                if im.mode not in ("RGB", "L"):
                    im = im.convert("RGB")
                im.save(tmp_target, "JPEG", quality=84, optimize=True)
            os.replace(tmp_target, target)
        finally:
            try:
                tmp_target.unlink()
            except OSError:
                pass
