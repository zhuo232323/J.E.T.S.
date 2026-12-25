from __future__ import annotations

import ipaddress
import re
import time
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit, urlunsplit


class HanimeError(ValueError):
    """Public page could not be safely or reliably inspected."""


WATCH_RE = re.compile(r"^https://hanime1\.me/watch\?v=([0-9]{1,30})$", re.I)
MAX_REDIRECTS = 5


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


class _Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.in_title = False
        self.sources = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag.lower() == "title":
            self.in_title = True
        if tag.lower() in ("source", "video") and attrs.get("src"):
            self.sources.append((attrs["src"], attrs.get("label") or attrs.get("res") or "MP4",
                                 (attrs.get("type") or "").split(";", 1)[0].strip().lower()))
        if tag.lower() == "meta":
            prop = (attrs.get("property") or attrs.get("name") or "").strip().lower()
            if prop in ("og:title", "title"):
                self.title = attrs.get("content", "") or self.title
            elif prop in ("og:video", "og:video:url", "og:video:secure_url") and attrs.get("content"):
                self.sources.append((attrs["content"], "MP4", "video/mp4"))

    def handle_endtag(self, tag):
        if tag.lower() == "title":
            self.in_title = False

    def handle_data(self, data):
        if self.in_title and not self.title:
            self.title = data.strip()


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
            if status in (401, 403, 429, 503):
                raise HanimeError("hanime1.me challenge or access lock (HTTP %d)" % status)
            if status != 200:
                raise HanimeError("Public page returned HTTP %d" % status)
            body = response.text
            lowered = body[:20000].lower()
            if any(s in lowered for s in ("cf-chl-", "captcha", "just a moment", "verify you are human")):
                raise HanimeError("hanime1.me challenge detected; refusing to bypass")
            page = _Page()
            page.feed(body)
            sources = []
            for raw, label, mime in page.sources:
                try:
                    media = validate_media_url(urljoin(current, raw.strip()))
                except ValueError:
                    continue
                if mime not in ("video/mp4", "application/mp4") and not urlsplit(media).path.lower().endswith(".mp4"):
                    continue
                if all(x["url"] != media for x in sources):
                    sources.append({"url": media, "label": str(label)[:80]})
            if not sources:
                raise HanimeError("No public media sources found")
            return {"id": video_id, "title": page.title.strip() or video_id, "sources": sources}
        raise HanimeError("Too many page redirects")
    except HanimeError:
        raise
    except Exception as exc:
        raise HanimeError("无法读取视频页面，请检查网络或 VPN 节点") from exc
    finally:
        if owns_session:
            session.close()
