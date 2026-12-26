from __future__ import annotations

import ipaddress
import re
import threading
import time
from collections import OrderedDict
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit, urlunsplit


class HanimeError(ValueError):
    """Public page could not be safely or reliably inspected."""


WATCH_RE = re.compile(r"^https://hanime1\.me/watch\?v=([0-9]{1,30})$", re.I)
MAX_REDIRECTS = 5
MAX_THUMB_BYTES = 4 * 1024 * 1024
THUMB_TTL = 1800.0
THUMB_CACHE_SIZE = 128
THUMB_HOSTS = ("hanime1.me", "hembed.com")
_BLOCK_MARKERS = ("you have been blocked", "sorry, you have been blocked", "error 1020", "access denied")
_CHALLENGE_MARKERS = ("cf-chl-", "captcha", "just a moment", "verify you are human", "challenge-platform")
_TITLE_SUFFIX_RE = re.compile(r"\s*[-–—|]\s*Hanime1(?:\.me)?\s*$", re.I)
_VIEWS_RE = re.compile(r"觀看次數[：:]\s*([0-9][0-9.,]*\s*[萬万億亿]?[次]?)")
_DATE_RE = re.compile(r"\b(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})\b")
_QUALITY_NAMES = {4320: "8K", 2160: "4K", 1440: "1440P", 1080: "1080P", 720: "720P", 480: "480P", 360: "360P"}
_VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}


def _safe_https_url(value: str, *, page: bool = False) -> str:
    if not isinstance(value, str) or len(value) > 8192 or re.search(r"[\x00-\x20\x7f\\]", value):
        raise HanimeError("Invalid URL")
    try:
        p = urlsplit(value.strip())
        host = (p.hostname or "").rstrip(".").lower()
        if (p.scheme.lower() != "https" or not host or p.username is not None
                or p.password is not None or p.port not in (None, 443)):
            raise HanimeError("Only public HTTPS URLs without credentials are allowed")
        if page and host != "hanime1.me":
            raise HanimeError("Page redirect left hanime1.me")
        if host == "localhost" or host.endswith((".localhost", ".local")):
            raise HanimeError("Private media hosts are not allowed")
        try:
            ip = ipaddress.ip_address(host)
            if not ip.is_global or ip.is_multicast or ip.is_reserved:
                raise HanimeError("Private media hosts are not allowed")
        except HanimeError:
            raise
        except ValueError:
            pass
        return urlunsplit(("https", p.netloc.lower(), p.path or "/", p.query, ""))
    except (ValueError, UnicodeError) as exc:
        if isinstance(exc, HanimeError):
            raise
        raise HanimeError("Invalid URL") from exc


def validate_watch_url(url: str) -> str:
    if not isinstance(url, str) or not WATCH_RE.fullmatch(url.strip()):
        raise HanimeError("Expected https://hanime1.me/watch?v=<numeric id>")
    return url.strip()


def validate_media_url(url: str) -> str:
    return _safe_https_url(url)


def _quality_height(text) -> int:
    value = str(text or "").strip().lower()
    if not value:
        return 0
    match = re.search(r"(\d{3,4})", value)
    if match:
        return int(match.group(1))
    if "8k" in value:
        return 4320
    if "4k" in value or "uhd" in value:
        return 2160
    return 0


def _quality_label(height: int, fallback: str = "") -> str:
    if height:
        return _QUALITY_NAMES.get(height, "%dP" % height)
    text = str(fallback or "").strip()
    return text[:80] if text else "MP4"


def _format_duration(seconds) -> str:
    try:
        total = int(seconds)
    except (TypeError, ValueError):
        return ""
    if total <= 0:
        return ""
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return "%d:%02d:%02d" % (hours, minutes, secs)
    return "%d:%02d" % (minutes, secs)


def _clean_title(value) -> str:
    text = " ".join(str(value or "").split())
    return _TITLE_SUFFIX_RE.sub("", text).strip()


def validate_thumb_url(url: str) -> str:
    target = _safe_https_url(url)
    host = (urlsplit(target).hostname or "").lower()
    if not any(host == base or host.endswith("." + base) for base in THUMB_HOSTS):
        raise HanimeError("Thumbnail host is not allowed")
    return target


class _Page(HTMLParser):
    """解析 hanime1.me 公开观看页的标题、画质源与元数据。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.doc_title = ""
        self.meta_title = ""
        self.share_title = ""
        self.artist = ""
        self.duration_seconds = 0
        self.views = ""
        self.upload_date = ""
        self.thumbnail = ""
        self.tags = []
        self.sources = []
        self.depth = 0
        self.captures = []
        self._icon_depth = None

    def handle_starttag(self, tag, attrs):
        name = tag.lower()
        attrs = dict(attrs)
        if name in ("source", "video") and attrs.get("src"):
            self._add_source(attrs)
        if name == "meta":
            self._on_meta(attrs)
            return
        if name in _VOID_TAGS:
            return
        self.depth += 1
        classes = (attrs.get("class") or "").split()
        if name == "i" or (name == "span" and "material-icons" in classes):
            self._icon_depth = self.depth
        if name == "title":
            self.captures.append(("doc_title", self.depth, []))
        elif attrs.get("id") == "shareBtn-title":
            self.captures.append(("share_title", self.depth, []))
        elif attrs.get("id") == "video-artist-name":
            self.captures.append(("artist", self.depth, []))
        elif name == "div" and "single-video-tag" in classes:
            self.captures.append(("tag", self.depth, []))
        elif name == "div" and "video-details-wrapper" in classes and attrs.get("id") != "shareBtn-title":
            self.captures.append(("detail", self.depth, []))

    def _on_meta(self, attrs):
        prop = (attrs.get("property") or attrs.get("name") or "").strip().lower()
        content = attrs.get("content") or ""
        if prop in ("og:title", "title") and content:
            self.meta_title = content
        elif prop in ("og:image", "og:image:url", "og:image:secure_url") and content:
            if not self.thumbnail:
                self.thumbnail = content
        elif prop in ("og:video", "og:video:url", "og:video:secure_url") and content:
            self.sources.append((content, "MP4", 0, "video/mp4"))
        elif prop in ("og:video:duration", "video:duration", "og:duration") and content:
            try:
                self.duration_seconds = int(float(content))
            except (TypeError, ValueError):
                pass

    def _add_source(self, attrs):
        raw = attrs.get("src") or ""
        if not raw:
            return
        size = attrs.get("size") or attrs.get("data-size") or ""
        label_attr = attrs.get("label") or attrs.get("res") or attrs.get("data-quality") or ""
        height = _quality_height(size) or _quality_height(label_attr)
        if size:
            label = _quality_label(height, label_attr)
        else:
            label = _quality_label(height, label_attr) if height else (str(label_attr).strip()[:80] or "MP4")
        mime = (attrs.get("type") or "").split(";", 1)[0].strip().lower()
        self.sources.append((raw, label, height, mime))

    def handle_endtag(self, tag):
        name = tag.lower()
        if name in _VOID_TAGS:
            return
        if self._icon_depth == self.depth:
            self._icon_depth = None
        while self.captures and self.captures[-1][1] == self.depth:
            kind, _, buf = self.captures.pop()
            self._finish_capture(kind, buf)
        if self.depth > 0:
            self.depth -= 1

    def handle_data(self, data):
        if not self.captures or self._icon_depth is not None:
            return
        text = " ".join(data.split())
        if not text:
            return
        for _kind, _depth, buf in self.captures:
            buf.append(text)

    def _finish_capture(self, kind, buf):
        text = " ".join(buf).strip()
        if kind == "doc_title":
            self.doc_title = text
        elif kind == "share_title":
            self.share_title = text
        elif kind == "artist":
            self.artist = " ".join(text.split())
        elif kind == "tag":
            tag = text.lstrip("#").strip()
            tag = re.sub(r"\s*\(\d+\)\s*$", "", tag).strip()
            if tag and tag not in self.tags and len(self.tags) < 16:
                self.tags.append(tag)
        elif kind == "detail":
            match = _VIEWS_RE.search(text)
            if match:
                self.views = match.group(1).strip()
            date = _DATE_RE.search(text)
            if date:
                self.upload_date = "%s-%02d-%02d" % (date.group(1), int(date.group(2)), int(date.group(3)))

    def title(self) -> str:
        return (_clean_title(self.share_title) or _clean_title(self.meta_title)
                or _clean_title(self.doc_title))


def _apply_proxy(session, proxy):
    """把 H 站请求挂到代理上；空值保持直连（不读环境变量代理）。"""
    text = str(proxy or "").strip()
    if not text:
        return
    try:
        session.proxies = {"http": text, "https": text}
    except Exception as exc:
        raise HanimeError("H 站代理配置无效") from exc


def _fetch(session, url, timeout=20):
    """Cloudflare 偶尔会重置新连接；同一请求最多重试 3 次。"""
    last_exc = None
    for attempt in range(3):
        try:
            # curl_cffi 默认指纹会被 Cloudflare 直接 403；用 Chrome 指纹访问公开页面。
            return session.get(url, allow_redirects=False, timeout=timeout,
                               impersonate="chrome")
        except Exception as exc:  # noqa: BLE001 - 网络抖动重试
            last_exc = exc
            if attempt < 2:
                time.sleep(0.6 * (attempt + 1))
    raise last_exc


def inspect(url, session=None, proxy=""):
    watch = validate_watch_url(url)
    video_id = WATCH_RE.fullmatch(watch).group(1)
    owns_session = session is None
    if owns_session:
        try:
            from curl_cffi import requests
            session = requests.Session(trust_env=False)
        except Exception as exc:
            raise HanimeError("HTTP client unavailable") from exc
    _apply_proxy(session, proxy)
    current = watch
    try:
        for _ in range(MAX_REDIRECTS + 1):
            response = _fetch(session, current)
            status = int(response.status_code)
            if status in (301, 302, 303, 307, 308):
                location = response.headers.get("Location")
                if not location:
                    raise HanimeError("Page redirect has no Location")
                current = _safe_https_url(urljoin(current, location), page=True)
                continue
            try:
                body = response.text or ""
            except Exception:
                body = ""
            lowered = body[:30000].lower()
            mitigated = str((response.headers or {}).get("cf-mitigated") or "").lower()
            if status == 404:
                raise HanimeError("视频不存在或已下架（HTTP 404）")
            if status in (401, 403, 429, 503) or mitigated == "challenge":
                if any(s in lowered for s in _BLOCK_MARKERS):
                    raise HanimeError("H 站当前出口 IP 被 Cloudflare 拦截（HTTP %d）" % status)
                if mitigated == "challenge" or any(s in lowered for s in _CHALLENGE_MARKERS):
                    raise HanimeError("hanime1.me challenge detected; refusing to bypass")
                raise HanimeError("hanime1.me challenge or access lock (HTTP %d)" % status)
            if status >= 500:
                raise HanimeError("H 站服务暂时不可用（HTTP %d）" % status)
            if status != 200:
                raise HanimeError("Public page returned HTTP %d" % status)
            if any(s in lowered for s in _CHALLENGE_MARKERS):
                raise HanimeError("hanime1.me challenge detected; refusing to bypass")
            page = _Page()
            page.feed(body)
            ranked = []
            for index, (raw, label, height, mime) in enumerate(page.sources):
                try:
                    media = validate_media_url(urljoin(current, raw.strip()))
                except ValueError:
                    continue
                if mime not in ("video/mp4", "application/mp4") and not urlsplit(media).path.lower().endswith(".mp4"):
                    continue
                if any(item[0] == media for item in ranked):
                    continue
                ranked.append((media, str(label)[:80], height, index))
            if not ranked:
                raise HanimeError("No public media sources found")
            ranked.sort(key=lambda item: (-item[2], item[3]))
            sources = [{"url": item[0], "label": item[1]} for item in ranked]
            thumbnail = ""
            if page.thumbnail:
                try:
                    thumbnail = validate_thumb_url(urljoin(current, page.thumbnail.strip()))
                except Exception:  # noqa: BLE001 - 封面链接不合法时留空，不影响播放
                    thumbnail = ""
            return {
                "id": video_id,
                "title": page.title() or video_id,
                "sources": sources,
                "thumbnail": thumbnail,
                "duration": _format_duration(page.duration_seconds),
                "duration_seconds": page.duration_seconds,
                "artist": page.artist,
                "tags": page.tags,
                "views": page.views,
                "upload_date": page.upload_date,
            }
        raise HanimeError("Too many page redirects")
    except HanimeError:
        raise
    except Exception as exc:
        raise HanimeError("无法读取视频页面，请检查网络或 VPN 节点") from exc
    finally:
        if owns_session:
            session.close()


class _ThumbCache:
    def __init__(self, ttl=THUMB_TTL, limit=THUMB_CACHE_SIZE):
        self.ttl = ttl
        self.limit = limit
        self._lock = threading.Lock()
        self._data = OrderedDict()

    def get(self, key):
        now = time.monotonic()
        with self._lock:
            item = self._data.get(key)
            if not item:
                return None
            if item[0] <= now:
                self._data.pop(key, None)
                return None
            self._data.move_to_end(key)
            return item[1], item[2]

    def put(self, key, data, content_type):
        with self._lock:
            self._data[key] = (time.monotonic() + self.ttl, data, content_type)
            self._data.move_to_end(key)
            while len(self._data) > self.limit:
                self._data.popitem(last=False)

    def clear(self):
        with self._lock:
            self._data.clear()


_THUMB_CACHE = _ThumbCache()


def clear_thumbnail_cache():
    _THUMB_CACHE.clear()


def fetch_thumbnail(url, session=None, proxy="", timeout=15):
    """经后端代理读取 H 站/hembed 缩略图，校验图片类型与大小并做内存缓存。"""
    target = validate_thumb_url(url)
    key = (target, str(proxy or "").strip())
    owns_session = session is None
    if owns_session:
        cached = _THUMB_CACHE.get(key)
        if cached:
            return cached
        try:
            from curl_cffi import requests
            session = requests.Session(trust_env=False)
        except Exception as exc:
            raise HanimeError("HTTP client unavailable") from exc
    _apply_proxy(session, proxy)
    try:
        response = _fetch(session, target, timeout=timeout)
        status = int(response.status_code)
        if status != 200:
            if status in (401, 403, 404, 429, 503):
                raise HanimeError("缩略图不可用（HTTP %d）" % status)
            raise HanimeError("缩略图服务返回 HTTP %d" % status)
        headers = getattr(response, "headers", None) or {}
        content_type = str(headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if not content_type.startswith("image/"):
            raise HanimeError("缩略图响应不是图片")
        data = bytes(getattr(response, "content", b"") or b"")
        if not data or len(data) > MAX_THUMB_BYTES:
            raise HanimeError("缩略图内容无效或过大")
        if owns_session:
            _THUMB_CACHE.put(key, data, content_type)
        return data, content_type
    except HanimeError:
        raise
    except Exception as exc:
        raise HanimeError("无法读取缩略图，请检查网络或 VPN 节点") from exc
    finally:
        if owns_session:
            session.close()
