from __future__ import annotations

import html
import ipaddress
import re
import time
from html.parser import HTMLParser
from urllib.parse import quote_plus, urljoin, urlsplit, urlunsplit


class HanimeSearchError(ValueError):
    """Search page could not be safely fetched or parsed."""


MAX_QUERY = 120
MAX_PAGE = 100
MAX_RESULTS = 50
WATCH_RE = re.compile(r"^https://hanime1\.me/watch\?v=([0-9]{1,30})$", re.I)


def _safe_url(value: str, *, page: bool = False) -> str:
    if not isinstance(value, str) or len(value) > 8192 or re.search(r"[\x00-\x20\x7f\\]", value):
        raise HanimeSearchError("Invalid URL")
    try:
        p = urlsplit(value.strip())
        host = (p.hostname or "").rstrip(".").lower()
        if p.scheme.lower() != "https" or not host or p.username is not None or p.password is not None or p.port not in (None, 443):
            raise HanimeSearchError("Only public HTTPS URLs are allowed")
        if page and host != "hanime1.me":
            raise HanimeSearchError("Search redirect left hanime1.me")
        try:
            ip = ipaddress.ip_address(host)
            if not ip.is_global or ip.is_multicast or ip.is_reserved:
                raise HanimeSearchError("Private hosts are not allowed")
        except ValueError:
            pass
        return urlunsplit(("https", p.netloc.lower(), p.path or "/", p.query, ""))
    except (ValueError, UnicodeError) as exc:
        raise HanimeSearchError("Invalid URL") from exc


class _SearchPage(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.items = []
        self.current = None
        self.in_title = False
        self.pending_title = ""

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        tag = tag.lower()
        if tag == "div" and "video-item-container" in (attrs.get("class") or ""):
            self.pending_title = attrs.get("title", "") or ""
        href = attrs.get("href", "")
        match = re.match(r"^(?:https://hanime1\.me)?/watch\?v=([0-9]{1,30})(?:&[^#]*)?$", href)
        if tag == "a" and match:
            self.current = {"id": match.group(1), "title": self.pending_title,
                            "thumbnail": "", "_loose": []}
            self.items.append(self.current)
            self.pending_title = ""
            self.in_title = False
        elif self.current is not None and tag == "div" and "title" in (attrs.get("class") or "").split():
            # 真实页面里 <a class="video-link"> 包住整张卡片，标题在 <div class="title"> 里。
            self.in_title = not self.current["title"]
        elif self.current is not None and tag == "img" and not self.current["thumbnail"]:
            for key in ("src", "data-src", "data-original", "data-lazy-src"):
                if attrs.get(key):
                    self.current["thumbnail"] = attrs[key]
                    break

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag == "div" and self.in_title:
            self.in_title = False
        elif tag == "a" and self.current is not None:
            if not self.current["title"]:
                self.current["title"] = " ".join(" ".join(self.current["_loose"]).split())
            self.current = None
            self.in_title = False

    def handle_data(self, data):
        if self.current is None:
            return
        text = " ".join(data.split())
        if not text:
            return
        if self.in_title:
            self.current["title"] = (self.current["title"] + " " + text).strip()
        else:
            self.current["_loose"].append(text)


def _apply_proxy(session, proxy):
    """把 H 站请求挂到代理上；空值保持直连（不读环境变量代理）。"""
    text = str(proxy or "").strip()
    if not text:
        return
    try:
        session.proxies = {"http": text, "https": text}
    except Exception as exc:
        raise HanimeSearchError("H 站代理配置无效") from exc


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


def search(query, page=1, results=20, session=None, proxy=""):
    if not isinstance(query, str) or not query.strip() or len(query.strip()) > MAX_QUERY:
        raise HanimeSearchError("query must be 1-%d characters" % MAX_QUERY)
    try:
        page = int(page)
        results = int(results)
    except (TypeError, ValueError) as exc:
        raise HanimeSearchError("page/results must be integers") from exc
    if not 1 <= page <= MAX_PAGE or not 1 <= results <= MAX_RESULTS:
        raise HanimeSearchError("page/results out of range")
    url = "https://hanime1.me/search?query=%s&page=%d" % (quote_plus(query.strip()), page)
    owns = session is None
    if owns:
        try:
            from curl_cffi import requests
            session = requests.Session(trust_env=False)
        except Exception as exc:
            raise HanimeSearchError("HTTP client unavailable") from exc
    _apply_proxy(session, proxy)
    try:
        response = _fetch(session, url)
        status = int(response.status_code)
        if status in (301, 302, 303, 307, 308):
            location = response.headers.get("Location")
            if not location:
                raise HanimeSearchError("Search redirect has no Location")
            _safe_url(urljoin(url, location), page=True)
            raise HanimeSearchError("Search redirects are not followed")
        if status in (401, 403, 429, 503):
            raise HanimeSearchError("hanime1.me challenge or access lock (HTTP %d)" % status)
        if status != 200:
            raise HanimeSearchError("Public search returned HTTP %d" % status)
        body = response.text
        lowered = body[:20000].lower()
        if any(s in lowered for s in ("cf-chl-", "captcha", "just a moment", "verify you are human")):
            raise HanimeSearchError("hanime1.me challenge detected; refusing to bypass")
        parser = _SearchPage(); parser.feed(body)
        out, seen = [], set()
        for item in parser.items:
            watch = "https://hanime1.me/watch?v=" + item["id"]
            if watch in seen: continue
            seen.add(watch)
            thumb = ""
            if item["thumbnail"]:
                try: thumb = _safe_url(urljoin(url, html.unescape(item["thumbnail"])))
                except HanimeSearchError: thumb = ""
            title = item["title"].strip() or item["id"]
            out.append({"id": item["id"], "url": watch, "title": title, "thumbnail": thumb})
            if len(out) >= results: break
        return {"query": query.strip(), "page": page, "results": out,
                "has_more": len(out) >= results}
    except HanimeSearchError:
        raise
    except Exception as exc:
        raise HanimeSearchError("无法读取搜索页面，请检查网络或 VPN 节点") from exc
    finally:
        if owns: session.close()
