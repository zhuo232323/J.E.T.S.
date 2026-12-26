# -*- coding: utf-8 -*-
"""独立的视频解析缓存与单工作线程下载队列。"""
import http.client
import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import ssl
import tempfile
import threading
import time
from collections import OrderedDict, deque
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from uuid import uuid4

from . import hanime

LOG = logging.getLogger("jmhud.video")
NETWORK_TIMEOUT = 12
DOWNLOAD_SECONDS = 4 * 60 * 60
MAX_VIDEO_BYTES = 8 * 1024**3
MAX_PENDING = 12
MAX_HISTORY = 50
MAX_INSPECTS = 2
CACHE_SIZE = 32
CACHE_SECONDS = 10 * 60
CHUNK_SIZE = 128 * 1024
STREAM_CHUNK = 64 * 1024
PLAY_TOKEN_SECONDS = 300
MAX_PLAY_TOKENS = 32
MAX_STREAMS = 3
REDIRECT_CODES = {301, 302, 303, 307, 308}
TERMINAL = {"completed", "failed", "cancelled"}
_BAD_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_PLAY_TOKEN = re.compile(r"[A-Za-z0-9_-]{24,64}")
_RANGE = re.compile(r"bytes=([0-9]{1,15})-([0-9]{0,15})")
_CONTENT_RANGE = re.compile(r"bytes ([0-9]{1,15})-([0-9]{1,15})/([0-9]{1,15}|\*)")
VIDEO_INDEX_DIR = ".hud"
VIDEO_INDEX_NAME = "video_index.json"
VIDEO_SUFFIXES = (".mp4", ".m4v", ".webm", ".mov", ".mkv", ".avi", ".flv", ".wmv", ".ts")
VIDEO_META_KEYS = ("duration", "duration_seconds", "artist", "tags", "views", "upload_date",
                   "thumbnail")
MAX_INDEX = 500


class VideoError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class _Cancelled(Exception):
    pass


def _public_ip(value):
    address = ipaddress.ip_address(value)
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped
    return address.is_global and not address.is_multicast and not address.is_reserved


class _PublicHTTPSConnection(http.client.HTTPSConnection):
    """TLS 仍验源主机名，但 TCP 只连接已经校验的地址。"""

    def connect(self):
        results = socket.getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM)
        if not results or any(not _public_ip(item[4][0]) for item in results):
            raise VideoError("媒体地址未解析到公网")
        deadline = time.monotonic() + self.timeout
        for family, socktype, proto, _, address in results:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            sock = socket.socket(family, socktype, proto)
            try:
                sock.settimeout(remaining)
                sock.connect(address)
                self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
                self.sock.settimeout(self.timeout)
                return
            except ssl.SSLError:
                sock.close()
                raise
            except OSError:
                sock.close()
        raise OSError("无法连接媒体服务")


def _parse_http_proxy(value):
    """把 http://host:port 代理地址拆成 (host, port)；非 HTTP 代理返回 None。"""
    text = str(value or "").strip()
    if not text:
        return None
    if "://" in text:
        scheme, text = text.split("://", 1)
        if scheme.lower() not in ("http", "https"):
            return None
    text = text.split("/", 1)[0]
    if "@" in text:
        text = text.rsplit("@", 1)[1]
    if text.startswith("["):
        host, _, rest = text[1:].partition("]")
        port = rest.lstrip(":") or "0"
    elif ":" in text:
        host, _, port = text.rpartition(":")
    else:
        host, port = text, "0"
    try:
        port = int(port)
    except ValueError:
        return None
    if not host or not 0 < port <= 65535:
        return None
    return host, port


class _ProxyHTTPSConnection(http.client.HTTPSConnection):
    """经 HTTP 代理 CONNECT 隧道访问媒体；TLS 仍验源主机名。"""

    def __init__(self, host, port, *, proxy, timeout=NETWORK_TIMEOUT):
        super().__init__(proxy[0], proxy[1], timeout=timeout)
        self.set_tunnel(host, port)


class _CurlMediaResponse:
    """把 curl_cffi 的流式响应适配成 http.client 风格的读接口。"""

    def __init__(self, response, chunk_size=STREAM_CHUNK):
        self._response = response
        self.status = int(getattr(response, "status_code", 200) or 200)
        self._iter = response.iter_content(chunk_size)
        self._buffer = b""
        self._eof = False

    def getheader(self, name, default=None):
        headers = getattr(self._response, "headers", None)
        if headers is None:
            return default
        value = headers.get(name)
        if value is None:
            lowered = str(name).lower()
            for key, item in headers.items():
                if str(key).lower() == lowered:
                    value = item
                    break
        return default if value is None else value

    def _next_chunk(self):
        if self._eof:
            return b""
        try:
            chunk = next(self._iter)
        except StopIteration:
            self._eof = True
            return b""
        return chunk or b""

    def read(self, size=-1):
        if size is None or size < 0:
            chunks = [self._buffer]
            self._buffer = b""
            while not self._eof:
                chunk = self._next_chunk()
                if chunk:
                    chunks.append(chunk)
            return b"".join(chunks)
        while len(self._buffer) < size and not self._eof:
            chunk = self._next_chunk()
            if chunk:
                self._buffer += chunk
        out, self._buffer = self._buffer[:size], self._buffer[size:]
        return out

    def read1(self, size=-1):
        if size is None or size < 0:
            return self.read()
        if self._buffer:
            out, self._buffer = self._buffer[:size], self._buffer[size:]
            return out
        while not self._eof:
            chunk = self._next_chunk()
            if chunk:
                out, self._buffer = chunk[:size], chunk[size:]
                return out
        return b""

    def close(self):
        try:
            self._response.close()
        except Exception:  # noqa: BLE001 - 关闭失败不影响调用方
            pass


@contextmanager
def _open_media(url, watch_url, check, range_header=None, proxy=None):
    """按需走 HTTP 代理（或直连），不把 cookies/认证头送给 CDN；每跳都先检查再连接。

    媒体 CDN 对标准库 TLS 指纹的大 Range 请求会直接断开，所以优先用 curl_cffi 的
    Chrome 指纹流式读取；缺少 curl_cffi 时才退回标准库实现。
    """
    proxy_addr = _parse_http_proxy(proxy) if proxy else None
    if proxy and not proxy_addr:
        raise VideoError("媒体播放暂不支持 SOCKS 代理，请改用 HTTP 代理（VPN 默认端口即可）")
    try:
        from curl_cffi import requests as curl_requests
    except Exception:  # noqa: BLE001 - 缺 curl_cffi 时退回标准库
        curl_requests = None
    session = None
    if curl_requests is not None:
        session = curl_requests.Session(trust_env=False)
        if proxy:
            session.proxies = {"http": str(proxy).strip(), "https": str(proxy).strip()}
    try:
        for hop in range(5):
            check()
            parts = urlsplit(hanime.validate_media_url(url))
            target = parts.path or "/"
            if parts.query:
                target += "?" + parts.query
            headers = {
                "Referer": watch_url,
                "User-Agent": "Mozilla/5.0",
                "Accept": "video/mp4, application/octet-stream",
                "Accept-Encoding": "identity",
                "Connection": "close",
            }
            if range_header:
                headers["Range"] = range_header
            if session is not None:
                try:
                    response = session.get(url, headers=headers, allow_redirects=False,
                                           timeout=NETWORK_TIMEOUT, impersonate="chrome",
                                           stream=True)
                except Exception as exc:  # noqa: BLE001 - 统一映射成媒体服务不可用
                    raise VideoError("无法连接媒体服务", 502) from exc
                status = int(getattr(response, "status_code", 0) or 0)
                if status in REDIRECT_CODES:
                    location = response.headers.get("Location")
                    response.close()
                    if not location or hop == 4:
                        raise VideoError("媒体重定向无效或过多")
                    url = urljoin(parts.geturl(), location)
                    continue
                allowed = (200, 206) if range_header else (200,)
                if status not in allowed:
                    response.close()
                    raise VideoError("媒体服务返回 HTTP %d" % status)
                wrapped = _CurlMediaResponse(response)
                try:
                    yield wrapped
                finally:
                    wrapped.close()
                return
            if proxy_addr:
                conn = _ProxyHTTPSConnection(parts.hostname, parts.port or 443,
                                             proxy=proxy_addr, timeout=NETWORK_TIMEOUT)
            else:
                conn = _PublicHTTPSConnection(parts.hostname, parts.port or 443,
                                              timeout=NETWORK_TIMEOUT)
            try:
                conn.request("GET", target, headers=headers)
                with conn.getresponse() as response:
                    if response.status in REDIRECT_CODES:
                        location = response.getheader("Location")
                        if not location or hop == 4:
                            raise VideoError("媒体重定向无效或过多")
                        url = urljoin(parts.geturl(), location)
                        continue
                    allowed = (200, 206) if range_header else (200,)
                    if response.status not in allowed:
                        raise VideoError("媒体服务返回 HTTP %d" % response.status)
                    yield response
                    return
            finally:
                conn.close()
    finally:
        if session is not None:
            session.close()


def _filename(title, video_id, source_index):
    # 限制 Unicode 路径长度，并防 Windows 设备名、绝对路径、数据流和路径穿越。
    title = _BAD_NAME.sub("_", title)
    title = re.sub(r"[\ud800-\udfff]", "_", title).strip(" .")[:60].rstrip(" .")
    return "H1-%s-%s%s.mp4" % (video_id, title or "video",
                              "-%d" % (source_index + 1) if source_index else "")


def _index_file(output_dir, index_path=None):
    """视频元数据索引放在 .hud/ 下，不污染 videos/ 目录（库扫描也不受影响）。"""
    if index_path:
        return Path(index_path)
    return Path(output_dir).parent / VIDEO_INDEX_DIR / VIDEO_INDEX_NAME


def _read_index(output_dir, index_path=None):
    path = _index_file(output_dir, index_path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {name: entry for name, entry in data.items()
            if isinstance(name, str) and isinstance(entry, dict)}


def _write_index(output_dir, rows, index_path=None):
    path = _index_file(output_dir, index_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(rows, ensure_ascii=False, indent=2, sort_keys=True),
                    encoding="utf-8")
    os.replace(temp, path)


def _video_id_from_name(name):
    match = re.match(r"^H1-([0-9]{1,30})-", name)
    return match.group(1) if match else ""


def _title_from_name(name, video_id):
    stem = Path(name).stem if Path(name).suffix else name
    prefix = "H1-%s-" % video_id if video_id else ""
    if prefix and stem.startswith(prefix):
        stem = stem[len(prefix):]
    return stem.strip() or name


def library_videos(output_dir, index_path=None):
    """把已下载的 H 站视频整理成库条目；只读 videos/ 与索引，不访问网络。"""
    output = Path(output_dir)
    rows = _read_index(output, index_path)
    try:
        files = list(output.iterdir())
    except OSError:
        return []
    entries = []
    for path in files:
        try:
            if path.name.startswith(".") or not path.is_file():
                continue
            if path.suffix.lower() not in VIDEO_SUFFIXES:
                continue
            stat = path.stat()
        except OSError:
            continue
        meta = rows.get(path.name) or {}
        video_id = str(meta.get("id") or _video_id_from_name(path.name) or "")
        title = str(meta.get("title") or _title_from_name(path.name, video_id) or path.stem)
        tags = meta.get("tags") if isinstance(meta.get("tags"), list) else []
        entries.append({
            "filename": path.name,
            "path": str(path),
            "video_id": video_id,
            "url": str(meta.get("url") or
                       ("https://hanime1.me/watch?v=" + video_id if video_id else "")),
            "title": title,
            "artist": str(meta.get("artist") or ""),
            "tags": [str(tag) for tag in tags if str(tag).strip()],
            "size": stat.st_size,
            "added_ts": stat.st_mtime,
            "thumbnail": str(meta.get("thumbnail") or ""),
            "duration": str(meta.get("duration") or ""),
            "views": str(meta.get("views") or ""),
            "upload_date": str(meta.get("upload_date") or ""),
            "has_meta": bool(meta),
        })
    entries.sort(key=lambda row: (-float(row["added_ts"]), row["filename"].lower()))
    return entries


class VideoJobs:
    def __init__(self, output_dir, *, inspect=None, open_media=None, open_stream=None,
                 proxy_getter=None, index_path=None):
        self.output_dir = Path(output_dir).absolute()
        self.index_path = Path(index_path).absolute() if index_path else \
            self.output_dir.parent / VIDEO_INDEX_DIR / VIDEO_INDEX_NAME
        self._proxy_getter = proxy_getter
        self._inspect = inspect or self._default_inspect
        self._open_media = open_media or self._default_open_media
        self._open_stream = open_stream or self._default_open_stream
        self._inspect_slots = threading.BoundedSemaphore(MAX_INSPECTS)
        self._stream_slots = threading.BoundedSemaphore(MAX_STREAMS)
        self._lock = threading.Condition()
        self._meta_lock = threading.RLock()
        self._cache = OrderedDict()
        self._plays = OrderedDict()
        self._jobs = OrderedDict()
        self._inputs = {}
        self._metas = {}
        self._pending = deque()
        self._thread = None
        self._closed = False

    def _proxy(self):
        try:
            return str(self._proxy_getter() or "") if self._proxy_getter else ""
        except Exception:  # noqa: BLE001
            return ""

    def _default_inspect(self, url):
        return hanime.inspect(url, proxy=self._proxy())

    def _default_open_media(self, media, watch, check, range_header=None):
        return _open_media(media, watch, check, range_header=range_header, proxy=self._proxy())

    def _default_open_stream(self, media, watch, check, range_header=None):
        return _open_media(media, watch, check, range_header=range_header, proxy=self._proxy())

    def inspect(self, url):
        url = hanime.validate_watch_url(url)
        with self._lock:
            if self._closed:
                raise VideoError("视频模块已停止", 503)
            cached = self._cache.get(url)
            if cached and time.monotonic() < cached[0]:
                self._cache.move_to_end(url)
                return self._details(url, *cached[1:])
        if not self._inspect_slots.acquire(blocking=False):
            raise VideoError("正在解析其他视频，请稍后重试", 429)
        try:
            data = self._inspect(url)
        except OSError as exc:
            raise VideoError("无法连接视频页面", 502) from exc
        finally:
            self._inspect_slots.release()
        video_id = str(data["id"])
        if not re.fullmatch(r"[0-9]{1,30}", video_id):
            raise VideoError("视频编号无效")
        title = (str(data["title"]) or "视频 " + video_id)[:200]
        sources = OrderedDict()
        for item in data["sources"][:16]:
            media = hanime.validate_media_url(item["url"])
            key = uuid4().hex
            label = str(item.get("label") or "MP4")[:60]
            sources[key] = (label, media)
        if not sources:
            raise VideoError("未找到可下载的视频")
        meta = {}
        for key in ("duration", "duration_seconds", "artist", "tags", "views", "upload_date", "thumbnail"):
            if key in data:
                meta[key] = data[key]
        with self._lock:
            if self._closed:
                raise VideoError("视频模块已停止", 503)
            # 两次并行解析同一地址时保留先发布的选项 ID，避免前端刚收到就过期。
            cached = self._cache.get(url)
            if not cached or time.monotonic() >= cached[0]:
                cached = (time.monotonic() + CACHE_SECONDS, video_id, title, sources, meta)
                self._cache[url] = cached
            self._cache.move_to_end(url)
            while len(self._cache) > CACHE_SIZE:
                self._cache.popitem(last=False)
            details = self._details(url, *cached[1:])
            cached_meta = cached[4] if len(cached) > 4 else meta
        self._remember_meta(video_id, url, title, cached_meta)
        return details

    @staticmethod
    def _details(url, video_id, title, sources, meta=None):
        info = {"id": video_id, "url": url, "title": title,
                "sources": [{"id": key, "label": item[0]}
                            for key, item in sources.items()]}
        if meta:
            for key in ("duration", "duration_seconds", "artist", "tags", "views", "upload_date", "thumbnail"):
                if key in meta:
                    info[key] = meta[key]
        return info

    def _remember_meta(self, video_id, url, title, meta):
        """解析到作者/TAG/封面后回填到已下载文件的索引，方便离线查看详情。"""
        meta = dict(meta or {})
        try:
            if not self.output_dir.is_dir():
                return
            with self._meta_lock:
                index = _read_index(self.output_dir, self.index_path)
                changed = False
                prefix = "H1-%s-" % video_id
                for name, entry in list(index.items()):
                    if not name.startswith(prefix):
                        continue
                    merged = dict(entry)
                    merged.update({"id": video_id, "url": url, "title": title})
                    for key in VIDEO_META_KEYS:
                        if meta.get(key) not in (None, "", []):
                            merged[key] = meta[key]
                    if merged != entry:
                        index[name] = merged
                        changed = True
                # 下载时还没有索引的旧文件也要补一条，否则刷新后又看不到作者/TAG。
                try:
                    existing = list(self.output_dir.iterdir())
                except OSError:
                    existing = []
                for path in existing:
                    if not path.name.startswith(prefix) or not path.is_file():
                        continue
                    if path.name in index or path.suffix.lower() not in VIDEO_SUFFIXES:
                        continue
                    entry = {"id": video_id, "url": url, "title": title,
                             "added": path.stat().st_mtime, "size": path.stat().st_size}
                    for key in VIDEO_META_KEYS:
                        if meta.get(key) not in (None, "", []):
                            entry[key] = meta[key]
                    index[path.name] = entry
                    changed = True
                if changed:
                    _write_index(self.output_dir, index, self.index_path)
        except OSError:
            LOG.warning("无法更新视频元数据索引")

    def _remember_file(self, job, info):
        """下载完成后把视频写入索引；标题/TAG 等来自解析结果。"""
        try:
            path = self.output_dir / job["filename"]
            if not path.is_file():
                return
            meta = info.get("meta") or {}
            entry = {"id": info.get("id") or "", "url": info.get("url") or "",
                     "title": info.get("title") or job.get("title") or "",
                     "added": time.time(), "size": path.stat().st_size}
            for key in VIDEO_META_KEYS:
                if meta.get(key) not in (None, "", []):
                    entry[key] = meta[key]
            with self._meta_lock:
                index = _read_index(self.output_dir, self.index_path)
                index[job["filename"]] = entry
                while len(index) > MAX_INDEX:
                    oldest = min(index, key=lambda name: float(index[name].get("added") or 0))
                    index.pop(oldest, None)
                _write_index(self.output_dir, index, self.index_path)
        except OSError:
            LOG.warning("无法写入视频索引")

    def snapshot(self):
        with self._lock:
            return {"output_dir": str(self.output_dir),
                    "jobs": [dict(job) for job in reversed(self._jobs.values())]}

    def submit(self, url, source_id):
        url = hanime.validate_watch_url(url)
        if not isinstance(source_id, str):
            raise VideoError("请选择视频源")
        with self._lock:
            if self._closed:
                raise VideoError("视频模块已停止", 503)
            cached = self._cache.get(url)
            if not cached or time.monotonic() >= cached[0] or source_id not in cached[3]:
                raise VideoError("视频源已失效，请重新解析", 409)
            _, video_id, title, sources, meta = cached
            label, media = sources[source_id]
            filename = _filename(title, video_id, list(sources).index(source_id))
            if any(job["status"] not in TERMINAL and job["filename"] == filename
                   for job in self._jobs.values()):
                raise VideoError("此视频已有下载任务", 409)
            if (self.output_dir / filename).exists():
                raise VideoError("同名视频文件已存在，不会覆盖", 409)
            if len(self._inputs) >= MAX_PENDING:
                raise VideoError("视频下载队列已满，请稍后重试", 429)
            ident = uuid4().hex
            job = {"id": ident, "url": url, "title": title, "label": label,
                   "status": "queued", "bytes_downloaded": 0, "total_bytes": None,
                   "error": "", "filename": filename}
            self._jobs[ident] = job
            self._inputs[ident] = media
            self._metas[ident] = {"id": video_id, "url": url, "title": title,
                                  "meta": dict(meta or {})}
            self._pending.append(ident)
            while len(self._jobs) > MAX_HISTORY:
                oldest = next(key for key, old in self._jobs.items() if old["status"] in TERMINAL)
                del self._jobs[oldest]
            if self._thread is None:
                self._thread = threading.Thread(target=self._worker, name="video-download", daemon=True)
                self._thread.start()
            self._lock.notify()
            return dict(job)

    def play_metadata(self, url, source_id):
        """为已解析的视频源签发短期同源播放令牌（不暴露 CDN 地址）。"""
        url = hanime.validate_watch_url(url)
        if not isinstance(source_id, str):
            raise VideoError("请选择视频源")
        with self._lock:
            if self._closed:
                raise VideoError("视频模块已停止", 503)
            cached = self._cache.get(url)
            if not cached or time.monotonic() >= cached[0] or source_id not in cached[3]:
                raise VideoError("视频源已失效，请重新解析", 409)
            label, media = cached[3][source_id]
            now = time.monotonic()
            for key in [key for key, entry in self._plays.items() if now >= entry[0]]:
                self._plays.pop(key, None)
            token = secrets.token_urlsafe(24)
            ttl = min(PLAY_TOKEN_SECONDS, max(1, int(cached[0] - now)))
            self._plays[token] = (now + ttl, url, media, label)
            self._plays.move_to_end(token)
            while len(self._plays) > MAX_PLAY_TOKENS:
                self._plays.popitem(last=False)
            result = {
                "playable": True,
                "source_id": source_id,
                "label": label,
                "expires_in": ttl,
                "stream_url": "/api/video/stream?token=" + token,
            }
            meta = cached[4] if len(cached) > 4 else {}
            for key in ("duration", "duration_seconds", "artist", "tags", "views", "upload_date", "thumbnail"):
                if meta.get(key):
                    result[key] = meta[key]
            return result

    @contextmanager
    def open_stream(self, token, range_header=None):
        """用短期令牌打开同源 MP4 流；只回传经过校验的 200/206 响应。"""
        if not isinstance(token, str) or not _PLAY_TOKEN.fullmatch(token):
            raise VideoError("播放令牌无效", 403)
        if range_header is not None:
            range_header = str(range_header).strip()
            match = _RANGE.fullmatch(range_header)
            if not match or (match.group(2) and int(match.group(2)) < int(match.group(1))):
                raise VideoError("不支持的 Range 请求", 416)
        with self._lock:
            if self._closed:
                raise VideoError("视频模块已停止", 503)
            entry = self._plays.get(token)
            if not entry or time.monotonic() >= entry[0]:
                self._plays.pop(token, None)
                raise VideoError("播放令牌已失效，请重新解析", 403)
            _, watch, media, _label = entry
        if not self._stream_slots.acquire(blocking=False):
            raise VideoError("同时播放的连接过多，请稍后重试", 429)
        released = False

        def release():
            nonlocal released
            if not released:
                released = True
                self._stream_slots.release()

        def check():
            with self._lock:
                if self._closed:
                    raise VideoError("视频模块已停止", 503)
                current = self._plays.get(token)
                if not current or time.monotonic() >= current[0]:
                    raise VideoError("播放令牌已失效，请重新解析", 403)

        try:
            try:
                with self._open_stream(media, watch, check, range_header=range_header) as response:
                    status = int(getattr(response, "status", 200) or 200)
                    content_type = (response.getheader("Content-Type") or "").split(";", 1)[0].strip().lower()
                    if content_type not in ("video/mp4", "application/mp4", "application/octet-stream", ""):
                        raise VideoError("媒体响应不是 MP4 视频", 502)
                    if (response.getheader("Content-Encoding") or "identity").lower() != "identity":
                        raise VideoError("不支持压缩编码的视频响应", 502)
                    headers = {"Content-Type": "video/mp4", "Cache-Control": "no-store",
                               "Accept-Ranges": "bytes"}
                    if status == 206:
                        content_range = (response.getheader("Content-Range") or "").strip()
                        match = _CONTENT_RANGE.fullmatch(content_range)
                        if not match or int(match.group(2)) < int(match.group(1)):
                            raise VideoError("媒体服务返回了无效的分段响应", 502)
                        length = int(match.group(2)) - int(match.group(1)) + 1
                        headers["Content-Range"] = content_range
                        headers["Content-Length"] = str(length)
                    else:
                        raw_length = response.getheader("Content-Length")
                        if raw_length is None or not re.fullmatch(r"[0-9]{1,20}", raw_length):
                            raise VideoError("媒体服务未提供长度", 502)
                        headers["Content-Length"] = raw_length
                    yield status, headers, response
            except VideoError:
                raise
            except hanime.HanimeError as exc:
                raise VideoError("媒体地址无效", 502) from exc
            except (OSError, http.client.HTTPException) as exc:
                raise VideoError("无法连接媒体服务", 502) from exc
        finally:
            release()

    def cancel(self, ident):
        with self._lock:
            if not isinstance(ident, str) or ident not in self._jobs:
                raise VideoError("视频任务不存在", 404)
            self._cancel_locked(ident)
            return dict(self._jobs[ident])

    def _cancel_locked(self, ident):
        job = self._jobs[ident]
        if job["status"] == "queued":
            job["status"] = "cancelled"
            self._pending.remove(ident)
            del self._inputs[ident]
            self._metas.pop(ident, None)
        elif job["status"] == "downloading":
            job["status"] = "cancelling"

    def stop(self):
        with self._lock:
            self._closed = True
            for ident in list(self._inputs):
                self._cancel_locked(ident)
            self._cache.clear()
            self._plays.clear()
            self._lock.notify_all()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=1)

    def _worker(self):
        while True:
            with self._lock:
                self._lock.wait_for(lambda: self._closed or bool(self._pending))
                if self._closed:
                    return
                ident = self._pending.popleft()
                job = self._jobs[ident]
                job["status"] = "downloading"
                media = self._inputs[ident]
            error = ""
            try:
                self._download(job, media)
            except _Cancelled:
                pass
            except (VideoError, hanime.HanimeError) as exc:
                error = str(exc)
            except FileExistsError:
                error = "同名视频文件已存在，不会覆盖"
            except (OSError, http.client.HTTPException):
                error = "视频下载或保存失败，请检查网络和输出目录"
            except Exception as exc:  # 不记录包含媒体令牌的底层异常文本
                LOG.error("视频任务 %s 异常：%s", ident, type(exc).__name__)
                error = "视频下载失败"
            finally:
                info = self._metas.pop(ident, None)
                with self._lock:
                    if job["status"] == "cancelling":
                        job["status"] = "cancelled"
                    elif job["status"] != "completed":
                        job.update(status="failed", error=error or "视频下载未完成")
                    del self._inputs[ident]
                    completed = job["status"] == "completed"
                if completed and info:
                    self._remember_file(job, info)

    def _download(self, job, media):
        deadline = time.monotonic() + DOWNLOAD_SECONDS

        def check():
            with self._lock:
                if job["status"] == "cancelling":
                    raise _Cancelled()
            if time.monotonic() >= deadline:
                raise VideoError("视频下载超时")

        check()
        self.output_dir.mkdir(parents=True, exist_ok=True)
        if self.output_dir.resolve() != self.output_dir:
            raise VideoError("视频输出目录不能通过符号链接或目录联接重定向")
        destination = self.output_dir / job["filename"]
        if destination.exists() or destination.is_symlink():
            raise FileExistsError(destination)
        temp = None
        try:
            with self._open_media(media, job["url"], check) as response:
                content_type = (response.getheader("Content-Type") or "").split(";", 1)[0].strip().lower()
                if content_type not in ("video/mp4", "application/mp4", "application/octet-stream", ""):
                    raise VideoError("媒体响应不是 MP4 视频")
                if (response.getheader("Content-Encoding") or "identity").lower() != "identity":
                    raise VideoError("不支持压缩编码的视频响应")
                raw_length = response.getheader("Content-Length")
                total = None
                if raw_length is not None:
                    if not re.fullmatch(r"[0-9]{1,20}", raw_length):
                        raise VideoError("视频长度无效")
                    total = int(raw_length)
                    if total < 12 or total > MAX_VIDEO_BYTES:
                        raise VideoError("视频长度无效或超过大小上限")
                with self._lock:
                    job["total_bytes"] = total
                header = b""
                while len(header) < 12:
                    check()
                    data = response.read1(12 - len(header))
                    if not data:
                        break
                    header += data
                if len(header) != 12 or header[4:8] != b"ftyp":
                    raise VideoError("媒体内容不是可识别的 MP4 视频")
                with tempfile.NamedTemporaryFile(dir=self.output_dir, prefix=".video-",
                                                suffix=".part", delete=False) as stream:
                    temp = Path(stream.name)
                    stream.write(header)
                    count = len(header)
                    while True:
                        with self._lock:
                            job["bytes_downloaded"] = count
                        check()
                        data = response.read1(CHUNK_SIZE)
                        if not data:
                            break
                        count += len(data)
                        if count > MAX_VIDEO_BYTES or (total is not None and count > total):
                            raise VideoError("视频响应超过预期大小")
                        stream.write(data)
                    if total is not None and count != total:
                        raise VideoError("下载不完整，已丢弃临时文件")
                    stream.flush()
                    os.fsync(stream.fileno())
            with self._lock:
                check()
                # 同目录原子发布，绝不覆盖同时出现的目标文件。
                if os.name == "nt":
                    os.rename(temp, destination)
                    temp = None
                else:
                    os.link(temp, destination)
                job["status"] = "completed"
        finally:
            if temp is not None:
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    LOG.warning("无法清理视频任务 %s 的临时文件", job["id"])
