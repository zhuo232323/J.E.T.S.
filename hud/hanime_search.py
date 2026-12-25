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
SORT_OPTIONS = ("最新上市", "最新上傳", "本日排行", "本週排行", "本月排行", "觀看次數", "讚好比例", "時長最長", "他們在看")
GENRE_OPTIONS = ("裏番", "泡麵番", "Motion Anime", "3DCG", "2.5D", "2D動畫", "AI生成", "MMD", "Cosplay", "新番預告")
DATE_OPTIONS = ("過去 24 小時", "過去 2 天", "過去 1 週", "過去 1 個月", "過去 3 個月", "過去 1 年")
DURATION_OPTIONS = ("1 分鐘 +", "5 分鐘 +", "10 分鐘 +", "20 分鐘 +", "30 分鐘 +", "60 分鐘 +", "0 - 10 分鐘", "0 - 20 分鐘")
_BLOCK_MARKERS = ("you have been blocked", "sorry, you have been blocked", "error 1020", "access denied")
_CHALLENGE_MARKERS = ("cf-chl-", "captcha", "just a moment", "verify you are human", "challenge-platform")
_VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
_WATCH_HREF = re.compile(r"^(?:https://hanime1\.me)?/watch\?v=([0-9]{1,30})(?:&[^#]*)?$")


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
    """解析 hanime1.me 搜索结果卡片（兼容真实卡片与旧版简化结构）。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.items = []
        self.current = None
        self.pending_title = ""
        self.depth = 0
        self.container_depth = None
        self.captures = []
        self._link_depth = None
        self._icon_depth = None

    def handle_starttag(self, tag, attrs):
        name = tag.lower()
        attrs = dict(attrs)
        if name == "img":
            if self.current is not None and not self.current["thumbnail"]:
                for key in ("src", "data-src", "data-original", "data-lazy-src"):
                    if attrs.get(key):
                        self.current["thumbnail"] = attrs[key]
                        break
            return
        if name in _VOID_TAGS:
            return
        self.depth += 1
        classes = (attrs.get("class") or "").split()
        if name == "i":
            self._icon_depth = self.depth
        if name == "div" and "video-item-container" in classes:
            self._finish_current()
            self.pending_title = attrs.get("title", "") or ""
            self.container_depth = self.depth
            return
        href = attrs.get("href", "")
        match = _WATCH_HREF.match(href) if name == "a" else None
        if match:
            if self.current is None or self.current["id"] != match.group(1):
                self._finish_current()
                self.current = {
                    "id": match.group(1), "title": "", "thumbnail": "",
                    "duration": "", "rating": "", "views": "", "artist": "",
                    "upload_time": "", "ai": False,
                    "_title": [], "_artist": [], "_time": [], "_duration": [],
                    "_stats": [], "_loose": [],
                }
                self.items.append(self.current)
            self._link_depth = self.depth
            return
        if self.current is None:
            return
        cur = self.current
        if name == "div" and "title" in classes and "subtitle" not in classes:
            self.captures.append(("title", self.depth, cur["_title"]))
        elif name == "div" and "subtitle" in classes:
            self.captures.append(("subtitle", self.depth, None))
        elif name == "div" and "duration" in classes:
            self.captures.append(("duration", self.depth, cur["_duration"]))
        elif name == "div" and "stat-item" in classes:
            buf = []
            cur["_stats"].append(buf)
            self.captures.append(("stat", self.depth, buf))
        elif name == "div" and "ai-badge" in classes:
            cur["ai"] = True
        elif name == "a" and any(kind == "subtitle" for kind, _, _ in self.captures):
            self.captures.append(("artist", self.depth, cur["_artist"]))
        elif name == "span" and "subtitle-time" in classes:
            self.captures.append(("time", self.depth, cur["_time"]))

    def handle_endtag(self, tag):
        name = tag.lower()
        if name in _VOID_TAGS:
            return
        if name == "i" and self._icon_depth == self.depth:
            self._icon_depth = None
        while self.captures and self.captures[-1][1] == self.depth:
            self.captures.pop()
        if name == "a" and self.current is not None and self._link_depth == self.depth:
            self._link_depth = None
            if self.container_depth is None:
                self._finish_current()
        if name == "div" and self.container_depth == self.depth:
            self._finish_current()
            self.container_depth = None
            self.pending_title = ""
        if self.depth > 0:
            self.depth -= 1

    def handle_data(self, data):
        if self.current is None or self._icon_depth is not None:
            return
        text = " ".join(data.split())
        if not text:
            return
        for _kind, _depth, buf in self.captures:
            if buf is not None:
                buf.append(text)
        if not self.captures:
            self.current["_loose"].append(text)

    def _finish_current(self):
        cur = self.current
        if cur is None:
            return
        self.current = None
        self._link_depth = None
        title = " ".join(cur["_title"]).strip()
        if not title:
            title = " ".join(cur["_loose"]).strip()
        if not title:
            title = " ".join(self.pending_title.split())
        cur["title"] = title
        stats = []
        for buf in cur["_stats"]:
            text = " ".join(buf).strip()
            if text:
                stats.append(text)
        rating = ""
        views = ""
        for text in stats:
            if "%" in text and not rating:
                rating = text
            elif not views:
                views = text
        cur["rating"] = rating
        cur["views"] = views
        cur["duration"] = " ".join(cur["_duration"]).strip()
        cur["artist"] = " ".join(cur["_artist"]).strip()
        cur["upload_time"] = " ".join(cur["_time"]).strip().lstrip("•·").strip()
        for key in ("_title", "_artist", "_time", "_duration", "_stats", "_loose"):
            cur.pop(key, None)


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


def _clean_text(value) -> str:
    return " ".join(str(value or "").split())


def _check_option(name, value, allowed):
    text = str(value or "").strip()
    if text and text not in allowed:
        raise HanimeSearchError("unsupported %s value" % name)
    return text


def _parse_max_page(body, limit=MAX_PAGE) -> int:
    pages = []
    for match in re.finditer(r"page=(\d+)", body):
        try:
            value = int(match.group(1))
        except ValueError:
            continue
        if 1 <= value <= limit:
            pages.append(value)
    return max(pages) if pages else 0


def search(query, page=1, results=20, session=None, proxy="", sort="", genre="", date="", duration="", broad=False):
    if not isinstance(query, str) or not query.strip() or len(query.strip()) > MAX_QUERY:
        raise HanimeSearchError("query must be 1-%d characters" % MAX_QUERY)
    try:
        page = int(page)
        results = int(results)
    except (TypeError, ValueError) as exc:
        raise HanimeSearchError("page/results must be integers") from exc
    if not 1 <= page <= MAX_PAGE or not 1 <= results <= MAX_RESULTS:
        raise HanimeSearchError("page/results out of range")
    sort = _check_option("sort", sort, SORT_OPTIONS)
    genre = _check_option("genre", genre, GENRE_OPTIONS)
    date = _check_option("date", date, DATE_OPTIONS)
    duration = _check_option("duration", duration, DURATION_OPTIONS)
    broad = bool(broad)
    params = [("query", query.strip()), ("page", str(page))]
    if sort:
        params.append(("sort", sort))
    if genre:
        params.append(("genre", genre))
    if date:
        params.append(("date", date))
    if duration:
        params.append(("duration", duration))
    if broad:
        params.append(("broad", "on"))
    url = "https://hanime1.me/search?" + "&".join("%s=%s" % (key, quote_plus(value)) for key, value in params)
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
        try:
            body = response.text or ""
        except Exception:
            body = ""
        lowered = body[:30000].lower()
        mitigated = str((response.headers or {}).get("cf-mitigated") or "").lower()
        if status == 404:
            raise HanimeSearchError("搜索页不存在（HTTP 404）")
        if status in (401, 403, 429, 503) or mitigated == "challenge":
            if any(s in lowered for s in _BLOCK_MARKERS):
                raise HanimeSearchError("H 站当前出口 IP 被 Cloudflare 拦截（HTTP %d）" % status)
            if mitigated == "challenge" or any(s in lowered for s in _CHALLENGE_MARKERS):
                raise HanimeSearchError("hanime1.me challenge detected; refusing to bypass")
            raise HanimeSearchError("hanime1.me challenge or access lock (HTTP %d)" % status)
        if status >= 500:
            raise HanimeSearchError("H 站服务暂时不可用（HTTP %d）" % status)
        if status != 200:
            raise HanimeSearchError("Public search returned HTTP %d" % status)
        if any(s in lowered for s in _CHALLENGE_MARKERS):
            raise HanimeSearchError("hanime1.me challenge detected; refusing to bypass")
        parser = _SearchPage(); parser.feed(body)
        max_page = _parse_max_page(body)
        out, seen = [], set()
        for item in parser.items:
            watch = "https://hanime1.me/watch?v=" + item["id"]
            if watch in seen: continue
            seen.add(watch)
            thumb = ""
            if item["thumbnail"]:
                try: thumb = _safe_url(urljoin(url, html.unescape(item["thumbnail"])))
                except HanimeSearchError: thumb = ""
            title = _clean_text(item["title"]) or item["id"]
            out.append({
                "id": item["id"], "url": watch, "title": title, "thumbnail": thumb,
                "duration": item["duration"], "rating": item["rating"], "views": item["views"],
                "artist": item["artist"], "upload_time": item["upload_time"], "ai": bool(item["ai"]),
            })
            if len(out) >= results: break
        has_more = (page < max_page) if max_page else (len(out) >= results)
        return {"query": query.strip(), "page": page, "results": out,
                "has_more": has_more, "max_page": max_page,
                "filters": {"sort": sort, "genre": genre, "date": date,
                            "duration": duration, "broad": broad}}
    except HanimeSearchError:
        raise
    except Exception as exc:
        raise HanimeSearchError("无法读取搜索页面，请检查网络或 VPN 节点") from exc
    finally:
        if owns: session.close()
