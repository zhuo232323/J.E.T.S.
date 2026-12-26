# -*- coding: utf-8 -*-
"""JMComic HUD 本地 HTTP 服务：静态页面 + JSON API + 图片/缩略图。"""
import hashlib
import json
import logging
import mimetypes
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from . import core, logging_setup
from .video_jobs import STREAM_CHUNK, VideoError, VideoJobs
from .hanime import HanimeError, fetch_thumbnail
from .hanime_search import HanimeSearchError, search as hanime_search

STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}

# 已注册的接口路径，按允许的方法分组：路径存在但方法用错时返回 405 + Allow，
# 而不是含糊的 404「未知接口」。改路由时要同步这里，
# tests/manual/test_routes_method.py 会扫描源码校验两个集合与路由字面量一致。
GET_PATHS = frozenset({
    "/api/status", "/api/events", "/api/library", "/api/library/duplicates",
    "/api/library/tree-scan", "/api/library/tree-organize-scan",
    "/api/library/tree-maintain-scan",
    "/api/tags", "/api/download/queue", "/api/download/failures", "/api/repair/scan", "/api/core",
    "/api/chapters", "/api/pages", "/api/thumb", "/api/cover", "/api/image",
    "/api/comments", "/api/recommend", "/api/video/jobs", "/api/video/play", "/api/video/stream",
    "/api/video/library", "/api/video/import", "/api/video/local",
    "/api/hanime/thumb",
    "/api/settings", "/api/account", "/api/translate", "/api/cover/settings",
    "/api/memory", "/api/network", "/api/schedule", "/api/proxy/status",
    "/api/vpn/status", "/api/vpn/nodes", "/api/vpn/diagnose", "/api/vpn/log",
    "/api/vpn/backup", "/api/logs/tail", "/api/logs/level",
})
POST_PATHS = frozenset({
    "/api/search", "/api/ranking", "/api/local", "/api/library/enrich",
    "/api/album", "/api/comments", "/api/download", "/api/library/repair", "/api/repair/scan",
    "/api/repair/scan/cancel", "/api/core/check", "/api/core/update",
    "/api/download/queue", "/api/download/cancel", "/api/download/clear",
    "/api/download/failures/clear",
    "/api/cancel", "/api/proxy/scan", "/api/proxy/apply", "/api/proxy/test",
    "/api/vpn/install", "/api/vpn/start", "/api/vpn/stop", "/api/vpn/sub",
    "/api/vpn/delays", "/api/vpn/select", "/api/vpn/mode", "/api/vpn/settings",
    "/api/vpn/system-proxy", "/api/vpn/jmcomic", "/api/vpn/open",
    "/api/vpn/restore", "/api/vpn/best", "/api/vpn/wintun", "/api/vpn/autostart",
    "/api/account/save", "/api/account/login", "/api/account/logout",
    "/api/account/clear", "/api/account/auto-login", "/api/account/checkin",
    "/api/account/auto-checkin", "/api/translate/settings", "/api/translate",
    "/api/cover/settings", "/api/memory/settings", "/api/memory/limits",
    "/api/memory/clear", "/api/memory/prune", "/api/network/optimize",
    "/api/network/manual",
    "/api/network/mode",
    "/api/settings", "/api/prefs", "/api/library/rename", "/api/library/delete",
    "/api/library/delete-duplicates", "/api/library/tree-fix", "/api/library/tree-organize", "/api/library/tree-maintain", "/api/library/mkdir", "/api/library/reveal",
    "/api/library/append-ids", "/api/library/import/pick",
    "/api/library/import/scan", "/api/library/import/run", "/api/open",
    "/api/window", "/api/logs/open", "/api/logs/level", "/api/diagnostics",
    "/api/postprocess", "/api/video/inspect", "/api/video/download", "/api/video/cancel",
    "/api/video/import/pick", "/api/video/import/pick-folder",
    "/api/video/import/scan", "/api/video/import/run",
    "/api/hanime/search",
})

# 这些资源取不到是常态（封面没缓存、缩略图源文件被移走、浏览器探测 favicon），
# 逐条写 WARNING 会刷满日志面板。同路径 + 状态码 60 秒内只记一次，其余折叠。
_NOISE_PATHS = ("/api/cover", "/api/thumb", "/api/image", "/api/hanime/thumb", "/favicon.ico")
_NOISE_LOCK = threading.Lock()
_NOISE_STATE = {}


def _noise_count(path, status, window=60.0):
    now = time.time()
    key = (path, status)
    with _NOISE_LOCK:
        last, count = _NOISE_STATE.get(key, (0.0, 0))
        if now - last < window:
            _NOISE_STATE[key] = (last, count + 1)
            return 0
        _NOISE_STATE[key] = (now, 1)
        return count or 1


# 客户端提前断开（关窗口/刷新/长轮询被取消）属于正常现象：
# Windows 上是 WinError 10053（ConnectionAbortedError）或 10054（ConnectionResetError），
# Linux 上是 EPIPE/ECONNRESET。以前这类异常走通用 except 分支，被记成 500 + 整段堆栈，
# 关闭窗口那一刻能刷出十几条 ERROR。
_CLIENT_GONE_WINERRORS = {10053, 10054, 10058}
_CLIENT_GONE_ERRNOS = {32, 54, 103, 104, 108}


def _client_gone(exc):
    """判断异常是否只是「客户端走了」，而不是服务端真的出错。"""
    if isinstance(exc, (BrokenPipeError, ConnectionAbortedError, ConnectionResetError)):
        return True
    if isinstance(exc, OSError):
        if getattr(exc, "winerror", None) in _CLIENT_GONE_WINERRORS:
            return True
        if getattr(exc, "errno", None) in _CLIENT_GONE_ERRNOS:
            return True
    return False


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    app = None  # type: core.HudApp
    logger = logging.getLogger("jmhud.http")

    # ---------- 基础响应

    def _send(self, status, body=b"", content_type="application/json; charset=utf-8",
              cache=False, etag=None):
        self._status = status
        if isinstance(body, str):
            body = body.encode("utf-8")
        cache_control = "public, max-age=86400" if cache else "no-cache"
        if etag:
            if status == 200 and self.headers.get("If-None-Match") == etag:
                self._status = 304
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", cache_control)
                self.end_headers()
                return
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control if cache or etag else "no-store")
        if getattr(self, "_allow", None):
            self.send_header("Allow", self._allow)
        if etag:
            self.send_header("ETag", etag)
        self.end_headers()
        if body:
            try:
                self.wfile.write(body)
            except OSError as exc:
                if not _client_gone(exc):
                    raise
                # 客户端已经关掉连接：静默收尾，别再回 500 或打堆栈。
                self._status = 499
                self.close_connection = True

    def _json(self, data, status=200, allow=None):
        if allow:
            self._allow = allow
        self._send(status, json.dumps(core.jsonable(data), ensure_ascii=False))

    def _error(self, message, status=400, allow=None):
        self._json({"ok": False, "error": str(message)}, status, allow=allow)

    @staticmethod
    def _hanime_hint(app, message):
        """H 站被 Cloudflare 拦截时补上当前 VPN 节点与换节点提示。"""
        lowered = str(message).lower()
        triggers = ("challenge", "http 403", "http 429", "http 503", "被 cloudflare 拦截", "访问锁")
        if not any(key in lowered for key in triggers):
            return message
        node = ""
        try:
            vpn = getattr(app, "vpn", None)
            if vpn is not None and vpn.is_running():
                node = str((vpn.status() or {}).get("current") or "")
        except Exception:  # noqa: BLE001
            node = ""
        if node:
            return "%s：当前 VPN 节点（%s）可能被 H 站拦截，请到 VPN 页换到新加坡/美国节点后重试" % (
                message, node)
        return "%s：H 站会拦截部分日本节点；如已挂 VPN，请换到新加坡/美国节点后重试" % message

    def _cover_missing(self, message, seconds=180):
        """封面暂时取不到：404 + 短负缓存，客户端 3 分钟内别再反复问同一张。"""
        body = json.dumps({"ok": False, "error": str(message)},
                          ensure_ascii=False).encode("utf-8")
        self._status = 404
        self.send_response(404)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "public, max-age=%d" % int(seconds))
        self.end_headers()
        if body:
            try:
                self.wfile.write(body)
            except OSError as exc:
                if not _client_gone(exc):
                    raise
                self._status = 499
                self.close_connection = True

    def _file(self, path, content_type=None, cache=False):
        try:
            data = path.read_bytes()
        except OSError:
            self._error("文件不存在", 404)
            return
        content_type = content_type or mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        self._send(200, data, content_type, cache,
                   etag='"%s"' % hashlib.sha1(data).hexdigest()[:16])

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ValueError("请求体不是合法 JSON")
        if not isinstance(data, dict):
            # 所有 POST 接口都用 body.get(...)，非对象（[]、"x"、1、null）会变成
            # 内部 AttributeError 500；这里直接按客户端参数错误处理。
            raise ValueError("请求体必须是 JSON 对象")
        return data

    # ---------- 路由

    def do_GET(self):
        started = time.time()
        self._status = 200
        self._allow = None
        path = self.path
        token = logging_setup.set_request_id(logging_setup.new_request_id())
        try:
            parsed = urlparse(self.path)
            path = unquote(parsed.path)
            query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
            if path.startswith("/api/"):
                return self._api_get(path, query)
            return self._static(path)
        except BrokenPipeError:
            pass
        except VideoError as e:
            self._error(str(e), e.status)
        except (ValueError, core.VpnError) as e:
            self.logger.warning("请求参数错误 %s %s: %s", "GET", path, e)
            self._error(str(e), 400)
        except Exception as e:  # noqa: BLE001
            if _client_gone(e):
                self._status = 499
                return
            self.logger.exception("GET %s 未处理异常", path)
            try:
                self._error("服务器内部错误，请查看 HUD 日志", 500)
            except OSError:
                self._status = 499
        finally:
            self._log_request("GET", path, started)
            logging_setup.reset_request_id(token)

    def do_POST(self):
        started = time.time()
        self._status = 200
        self._allow = None
        path = self.path
        token = logging_setup.set_request_id(logging_setup.new_request_id())
        try:
            parsed = urlparse(self.path)
            path = unquote(parsed.path)
            body = self._body()
            return self._api_post(path, body)
        except BrokenPipeError:
            pass
        except VideoError as e:
            self._error(str(e), e.status)
        except (ValueError, core.VpnError) as e:
            self.logger.warning("请求参数错误 %s %s: %s", "POST", path, e)
            self._error(str(e), 400)
        except Exception as e:  # noqa: BLE001
            if _client_gone(e):
                self._status = 499
                return
            self.logger.exception("POST %s 未处理异常", path)
            try:
                self._error("服务器内部错误，请查看 HUD 日志", 500)
            except OSError:
                self._status = 499
        finally:
            self._log_request("POST", path, started)
            logging_setup.reset_request_id(token)

    def _static(self, path):
        if path in ("/", "/index.html"):
            return self._file(core.WEB_DIR / "index.html")
        name = path.lstrip("/")
        target = (core.WEB_DIR / name).resolve()
        if core.WEB_DIR.resolve() not in target.parents and target != core.WEB_DIR.resolve():
            self._error("非法路径", 404)
            return
        if target.is_file():
            content_type = STATIC_TYPES.get(target.suffix.lower())
            return self._file(target, content_type)
        self._error("未找到", 404)

    def _video_stream(self, query):
        """用短期播放令牌输出同源 MP4 流，支持浏览器 Range 拖动。"""
        token = query.get("token", "")
        range_header = self.headers.get("Range")
        stream = self.video_jobs.open_stream(token, range_header)
        try:
            status, headers, response = stream.__enter__()
        except VideoError as exc:
            return self._error(str(exc), exc.status)
        self.close_connection = True
        try:
            self._status = status
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                while True:
                    data = response.read1(STREAM_CHUNK)
                    if not data:
                        break
                    self.wfile.write(data)
            except Exception as exc:  # noqa: BLE001 - 响应头已发出，不能再回 JSON
                if _client_gone(exc):
                    self._status = 499
                else:
                    self.logger.warning("视频流中断: %s", type(exc).__name__)
                    self._status = 502
        finally:
            stream.__exit__(None, None, None)

    def _video_local(self, query):
        """输出视频库本地文件，支持浏览器 Range 拖动（本地播放）。"""
        rel = query.get("rel", "")
        try:
            target, total = self.app.video_file(rel)
        except ValueError as exc:
            return self._error(str(exc), 404)
        range_header = self.headers.get("Range") or ""
        start, end, status, ranged = 0, total - 1, 200, False
        if range_header.startswith("bytes="):
            spec = range_header[len("bytes="):].split(",", 1)[0].strip()
            left, sep, right = spec.partition("-")
            if sep:
                try:
                    if left == "":
                        length = int(right)
                        if length > 0:
                            start = max(0, total - length)
                            end = total - 1
                            ranged = True
                    else:
                        start = int(left)
                        end = int(right) if right else total - 1
                        ranged = True
                except ValueError:
                    ranged = False
        if range_header and not ranged:
            self._status = 416
            self.close_connection = True
            self.send_response(416)
            self.send_header("Content-Range", "bytes */%d" % total)
            self.send_header("Content-Length", "0")
            self.send_header("Connection", "close")
            self.end_headers()
            return
        if ranged:
            if total <= 0:
                start, end = 0, 0
            else:
                start = max(0, min(start, total - 1))
                end = max(start, min(end, total - 1))
            status = 206
        length = max(0, end - start + 1) if total > 0 else 0
        content_type = {
            ".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm",
            ".mov": "video/quicktime", ".mkv": "video/x-matroska",
            ".avi": "video/x-msvideo", ".flv": "video/x-flv",
            ".wmv": "video/x-ms-wmv", ".ts": "video/mp2t",
        }.get(target.suffix.lower())
        content_type = content_type or mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        self.close_connection = True
        self._status = status
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-store")
        if status == 206:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, total))
        self.send_header("Connection", "close")
        self.end_headers()
        if length <= 0:
            return
        try:
            with open(target, "rb") as handle:
                handle.seek(start)
                remaining = length
                while remaining > 0:
                    data = handle.read(min(STREAM_CHUNK, remaining))
                    if not data:
                        break
                    self.wfile.write(data)
                    remaining -= len(data)
        except Exception as exc:  # noqa: BLE001 - 响应头已发出，不能再回 JSON
            if _client_gone(exc):
                self._status = 499
            else:
                self.logger.warning("本地视频输出中断: %s", type(exc).__name__)

    def _api_get(self, path, query):
        app = self.app
        if path == "/api/video/stream":
            return self._video_stream(query)
        if path == "/api/video/local":
            return self._video_local(query)
        if path == "/api/video/library":
            return self._json(app.video_library())
        if path == "/api/video/import":
            return self._json({"ok": True, "task": app.video_import_snapshot()})
        if path == "/api/video/jobs":
            return self._json({"ok": True, **self.video_jobs.snapshot()})
        if path == "/api/video/play":
            return self._json(self.video_jobs.play_metadata(
                query.get("url", ""), query.get("source_id", "")))
        if path == "/api/status":
            return self._json(app.status())
        if path == "/api/events":
            since = int(query.get("since") or 0)
            seq, events = app.events.snapshot(since)
            return self._json({"seq": seq, "events": events})
        if path == "/api/library":
            return self._json(app.library(
                query.get("sort", "time"), query.get("order", ""),
                query.get("tag", ""), query.get("q", "")))
        if path == "/api/library/duplicates":
            return self._json(app.library_duplicates())
        if path == "/api/library/tree-scan":
            return self._json({"ok": True, "plan": app.library_tree_scan()})
        if path == "/api/library/tree-organize-scan":
            return self._json({"ok": True, "plan": app.library_tree_organize_scan()})
        if path == "/api/library/tree-maintain-scan":
            return self._json({"ok": True, "plan": app.library_tree_maintain_scan()})
        if path == "/api/tags":
            return self._json(app.library_tags(
                query.get("q", ""), query.get("limit", 12)))
        if path == "/api/download/queue":
            return self._json({"ok": True, **app.queue_snapshot()})
        if path == "/api/download/failures":
            return self._json({"ok": True, **app.download_failures()})
        if path == "/api/repair/scan":
            return self._json({"ok": True, "scan": app.repair_scan_status()})
        if path == "/api/core":
            return self._json({"ok": True, "core": app.core_info(query.get("force") in ("1", "true", "yes"))})
        if path == "/api/chapters":
            return self._json(app.chapters(query.get("rel", "")))
        if path == "/api/pages":
            return self._json(app.pages(query.get("rel", "")))
        if path == "/api/hanime/thumb":
            try:
                proxy = app.hanime_proxy() if hasattr(app, "hanime_proxy") else ""
            except Exception:  # noqa: BLE001
                proxy = ""
            try:
                data, content_type = fetch_thumbnail(query.get("url", ""), proxy=proxy)
            except HanimeError as exc:
                return self._error(self._hanime_hint(app, str(exc)), 404)
            return self._send(200, data, content_type, cache=True)
        if path == "/api/thumb":
            target = app.thumb(query.get("path", ""), query.get("w", 360))
            return self._file(target, "image/jpeg", cache=True)
        if path == "/api/cover":
            try:
                if query.get("orig") in ("1", "true", "yes"):
                    target = app.cover_original(query.get("id", ""))
                else:
                    target = app.cover(query.get("id", ""), query.get("w", 96))
            except ValueError as e:
                return self._cover_missing(str(e))
            return self._file(target, "image/jpeg", cache=True)
        if path == "/api/recommend":
            refresh = str(query.get("refresh") or "").strip().lower() \
                in ("1", "true", "yes")
            try:
                data = app.recommend(force=refresh, limit=query.get("limit") or 36)
            except Exception as exc:  # noqa: BLE001 - 推荐失败不能让整页 500
                self.logger.warning("推荐生成失败: %s", exc)
                return self._error("推荐生成失败：%s" % exc, 500)
            return self._json(data)
        if path == "/api/comments":
            return self._json({"ok": True, "data": app.album_comments(
                query.get("id", ""), query.get("page", 1))})
        if path == "/api/image":
            target = app._resolve(query.get("path", ""))
            if not target.is_file():
                return self._error("图片不存在", 404)
            return self._file(target)
        if path == "/api/settings":
            return self._json(app.settings())
        if path == "/api/account":
            return self._json(app.account_status())
        if path == "/api/translate":
            return self._json(app.translate_status())
        if path == "/api/cover/settings":
            return self._json(app.cover_status())
        if path == "/api/memory":
            return self._json(app.memory_status())
        if path == "/api/network":
            return self._json(app.network_status())
        if path == "/api/schedule":
            if app.schedule is None:
                return self._error("定时任务模块未启用", 503)
            return self._json(app.schedule.status())
        if path == "/api/proxy/status":
            return self._json(app.proxy_status())
        if path == "/api/vpn/status":
            return self._json(app.vpn_status())
        if path == "/api/vpn/nodes":
            return self._json(app.vpn_nodes())
        if path == "/api/vpn/diagnose":
            return self._json(app.vpn_diagnose())
        if path == "/api/vpn/log":
            return self._json(app.vpn_log(query.get("lines", 200)))
        if path == "/api/vpn/backup":
            return self._json(app.vpn_backups())
        if path == "/api/logs/tail":
            return self._json(app.log_tail(query.get("lines", 200)))
        if path == "/api/logs/level":
            return self._json({"level": app.status().get("log_level")})
        if path in POST_PATHS:
            return self._error("方法不允许：该接口只支持 POST", 405, allow="POST")
        return self._error("未知接口", 404)

    def _api_post(self, path, body):
        app = self.app
        if path == "/api/hanime/search":
            try:
                proxy = app.hanime_proxy() if hasattr(app, "hanime_proxy") else ""
            except Exception:  # noqa: BLE001
                proxy = ""
            try:
                data = hanime_search(body.get("query", ""), body.get("page", 1),
                                     body.get("results", 20), proxy=proxy,
                                     sort=body.get("sort", ""), genre=body.get("genre", ""),
                                     date=body.get("date", ""), duration=body.get("duration", ""),
                                     broad=bool(body.get("broad", False)))
            except HanimeSearchError as exc:
                return self._error(self._hanime_hint(app, str(exc)), 400)
            return self._json({"ok": True, "data": data})
        if path == "/api/video/inspect":
            try:
                video = self.video_jobs.inspect(body.get("url", ""))
            except HanimeError as exc:
                return self._error(self._hanime_hint(app, str(exc)), 400)
            return self._json({"ok": True, "video": video})
        if path == "/api/video/download":
            return self._json({"ok": True, "job": self.video_jobs.submit(
                body.get("url", ""), body.get("source_id", ""))})
        if path == "/api/video/cancel":
            return self._json({"ok": True, "job": self.video_jobs.cancel(body.get("id", ""))})
        if path == "/api/video/import/pick":
            return self._json(app.pick_video_files())
        if path == "/api/video/import/pick-folder":
            return self._json(app.pick_video_folder())
        if path == "/api/video/import/scan":
            return self._json({"ok": True, **app.analyze_video_import(
                body.get("paths") or [], body.get("workers", 4))})
        if path == "/api/video/import/run":
            items = body.get("items")
            paths = body.get("paths") or []
            if not items and paths:
                items = app.analyze_video_import(paths)["items"]
            return self._json({"ok": True, "task": app.start_video_import(
                items or [], body.get("skip_existing", True))})
        if path == "/api/search":
            return self._json({"ok": True, "data": app.search(
                body.get("query", ""),
                body.get("type", "site"),
                body.get("page", 1),
                body.get("order", "mr"),
                body.get("time", "a"),
                body.get("category", "0"),
                body.get("sub_category"),
                bool(body.get("force", False)),
            )})
        if path == "/api/ranking":
            return self._json({"ok": True, "data": app.ranking(
                body.get("time", "w"), body.get("order", "mv"),
                body.get("category", "0"), body.get("page", 1),
            )})
        if path == "/api/local":
            return self._json({"ok": True, "data": app.search_local(body.get("query", ""))})
        if path == "/api/library/enrich":
            return self._json(app.enrich_library(body.get("limit", 6)))
        if path == "/api/album":
            return self._json({"ok": True, "data": app.album(
                body.get("id", ""), bool(body.get("force", False)))})
        if path == "/api/comments":
            return self._json({"ok": True, "comment": app.post_comment(
                body.get("id", ""), body.get("content", ""),
                body.get("reply_to"))})
        if path == "/api/download":
            result = app.start_download(body.get("ids", ""))
            return self._json({"ok": True, "task": result["task"],
                               "position": result["position"],
                               "tasks": result.get("tasks") or [],
                               "count": result.get("count", 1),
                               "queue": result["queue"]})
        if path == "/api/library/repair":
            result = app.start_repair(body.get("rels") or [])
            return self._json({"ok": True, "task": result["task"],
                               "position": result["position"],
                               "tasks": result.get("tasks") or [],
                               "count": result.get("count", 1),
                               "queue": result["queue"]})
        if path == "/api/repair/scan":
            return self._json({"ok": True,
                               "scan": app.start_repair_scan(
                                   bool(body.get("auto_queue", True)))})
        if path == "/api/repair/scan/cancel":
            return self._json({"ok": True, "scan": app.cancel_repair_scan()})
        if path == "/api/core/check":
            return self._json({"ok": True, "core": app.core_info(True)})
        if path == "/api/core/update":
            app.core_update_async(body.get("version", ""))
            return self._json({"ok": True, "started": True})
        if path == "/api/download/queue":
            return self._json({"ok": True, **app.queue_snapshot()})
        if path == "/api/download/cancel":
            result = app.cancel_download(body.get("id") or None)
            return self._json({"ok": True, **result})
        if path == "/api/download/clear":
            return self._json({"ok": True, **app.clear_queue()})
        if path == "/api/download/failures/clear":
            return self._json({"ok": True, **app.clear_download_failures()})
        if path == "/api/cancel":
            return self._json({"ok": True, **app.cancel_download()})
        if path == "/api/proxy/scan":
            app.proxy_scan_async()
            return self._json({"ok": True})
        if path == "/api/proxy/apply":
            app.proxy_apply_async(body.get("value", ""))
            return self._json({"ok": True})
        if path == "/api/proxy/test":
            app.proxy_test_async()
            return self._json({"ok": True})
        if path == "/api/network/mode":
            return self._json({"ok": True, **app.set_network_mode(body.get("mode", ""))})
        if path == "/api/vpn/install":
            return self._json(app.vpn_install_async(
                body.get("version", ""), body.get("mirror", ""), body.get("force", False)))
        if path == "/api/vpn/start":
            return self._json({"ok": True, "status": app.vpn_start(
                body.get("tun"), body.get("system_proxy"))})
        if path == "/api/vpn/stop":
            return self._json({"ok": True, "status": app.vpn_stop()})
        if path == "/api/vpn/sub":
            return self._json(app.vpn_set_subscription_async(body.get("source", "")))
        if path == "/api/vpn/delays":
            return self._json(app.vpn_delays_async(body.get("group", "")))
        if path == "/api/vpn/select":
            return self._json({"ok": True, "data": app.vpn_select(
                body.get("group", ""), body.get("node", ""))})
        if path == "/api/vpn/mode":
            return self._json({"ok": True, "data": app.vpn_set_mode(body.get("mode", ""))})
        if path == "/api/vpn/settings":
            return self._json({"ok": True, "status": app.vpn_save_settings(body)})
        if path == "/api/vpn/system-proxy":
            return self._json({"ok": True, "status": app.vpn_set_system_proxy(
                body.get("enabled", True))})
        if path == "/api/vpn/jmcomic":
            return self._json(app.vpn_apply_jmcomic(body.get("action", "on")))
        if path == "/api/vpn/open":
            return self._json(app.vpn_open_dir())
        if path == "/api/vpn/restore":
            return self._json(app.vpn_restore(body.get("name", "")))
        if path == "/api/vpn/best":
            return self._json(app.vpn_best_async(body.get("group", "")))
        if path == "/api/vpn/wintun":
            return self._json(app.vpn_install_wintun_async())
        if path == "/api/vpn/autostart":
            return self._json(app.vpn_set_autostart(bool(body.get("enabled", True))))
        if path == "/api/account/save":
            password = body.get("password")
            if password is not None and str(password) == "":
                password = None
            result = app.save_account(
                body.get("username"), password, body.get("auto_login"))
            return self._json({"ok": True, **result})
        if path == "/api/account/login":
            return self._json({"ok": True, "account": app.login(
                body.get("force", True))})
        if path == "/api/account/logout":
            return self._json({"ok": True, "account": app.logout()})
        if path == "/api/account/clear":
            return self._json({"ok": True, "account": app.clear_account()})
        if path == "/api/account/auto-login":
            return self._json({"ok": True, "account": app.set_auto_login(
                body.get("enabled", True))})
        if path == "/api/account/checkin":
            result = app.checkin_now()
            return self._json({"ok": True, "checkin": result,
                               "account": app.account_status()})
        if path == "/api/account/auto-checkin":
            status = app.set_auto_checkin(body.get("enabled", True))
            return self._json({"ok": True, "checkin": status,
                               "account": app.account_status()})
        if path == "/api/translate/settings":
            return self._json({"ok": True, "translate": app.set_translate_enabled(
                body.get("enabled", False))})
        if path == "/api/translate":
            return self._json({"ok": True, "translations": app.translate_texts(
                body.get("texts") or [])})
        if path == "/api/cover/settings":
            return self._json({"ok": True, "cover": app.set_cover_enabled(
                body.get("enabled", False))})
        if path == "/api/memory/settings":
            return self._json({"ok": True, "memory": app.set_memory_enabled(
                body.get("enabled", True))})
        if path == "/api/memory/limits":
            return self._json({"ok": True, "memory": app.set_memory_limits(
                body.get("max_albums"), body.get("max_searches"),
                body.get("max_covers"), body.get("max_failures"))})
        if path == "/api/memory/clear":
            return self._json({"ok": True, "memory": app.clear_memory()})
        if path == "/api/memory/prune":
            result = app.prune_memory() or {}
            return self._json({"ok": True, "memory": app.memory_status(),
                               "prune": result})
        if path == "/api/network/optimize":
            return self._json({"ok": True, "network": app.optimize_network_async()})
        if path == "/api/network/manual":
            if body.get("reset"):
                network = app.set_network_manual(reset=True)
            else:
                network = app.set_network_manual(
                    body.get("api"), body.get("image"))
            return self._json({"ok": True, "network": network})
        if path == "/api/settings":
            return self._json({"ok": True, "settings": app.save_settings(
                body.get("impl"), body.get("image"), body.get("photo"),
                body.get("import_max"), body.get("append_id"),
                body.get("library_cover"), body.get("boss_key"))})
        if path == "/api/prefs":
            return self._json({"ok": True, **app.save_prefs(body)})
        if path.startswith("/api/schedule/"):
            if app.schedule is None:
                return self._error("定时任务模块未启用", 503)
            action = path[len("/api/schedule/"):]
            if action == "save":
                return self._json({"ok": True, "task": app.schedule.save_task(body)})
            if action == "delete":
                return self._json(app.schedule.delete_task(str(body.get("id") or "")))
            if action == "toggle":
                return self._json({"ok": True, "task": app.schedule.toggle_task(
                    str(body.get("id") or ""), body.get("enabled", True))})
            if action == "run":
                return self._json(app.schedule.run_now(str(body.get("id") or "")))
            if action == "pause":
                return self._json(app.schedule.set_paused(body.get("value", True)))
            if action == "clear-cooldown":
                return self._json(app.schedule.clear_cooldown())
            if action == "reset-stats":
                return self._json(app.schedule.reset_stats())
            if action == "tier":
                return self._json(app.schedule.set_tier(
                    str(body.get("tier") or ""), bool(body.get("accept_risk"))))
            if action == "flow-budget":
                return self._json(app.schedule.set_flow_budget(body.get("gb")))
            return self._error("未知接口", 404)
        if path == "/api/library/rename":
            return self._json(app.rename_library(body.get("rel", ""), body.get("name", "")))
        if path == "/api/library/delete":
            return self._json(app.delete_library(body.get("rels") or []))
        if path == "/api/library/delete-duplicates":
            return self._json(app.delete_library_duplicates(body.get("ids") or []))
        if path == "/api/library/tree-organize":
            return self._json({"ok": True, **app.library_tree_organize()})
        if path == "/api/library/tree-fix":
            return self._json(app.library_tree_fix())
        if path == "/api/library/tree-maintain":
            return self._json({"ok": True, **app.library_tree_maintain()})
        if path == "/api/library/mkdir":
            return self._json(app.mkdir_library(body.get("parent", ""), body.get("name", "")))
        if path == "/api/library/reveal":
            return self._json(app.reveal_library(body.get("rel", "")))
        if path == "/api/library/append-ids":
            return self._json({"ok": True,
                               "result": app.append_library_ids(body.get("rels") or [])})
        if path == "/api/library/import/pick":
            return self._json(app.pick_folder())
        if path == "/api/library/import/scan":
            return self._json(app.analyze_imports(
                body.get("paths") or [], body.get("smart", True)))
        if path == "/api/library/import/run":
            return self._json({"ok": True, "task": app.start_import(
                body.get("paths") or [], body.get("items"),
                body.get("smart", True), body.get("skip_existing", True))})
        if path == "/api/open":
            return self._json(app.open_path(body.get("rel"), body.get("kind", "downloads")))
        if path == "/api/window":
            return self._json(app.window_action(body.get("action"), body.get("value")))
        if path == "/api/logs/open":
            return self._json(app.open_logs())
        if path == "/api/logs/level":
            return self._json(app.set_log_level(body.get("level")))
        if path == "/api/diagnostics":
            return self._json(app.diagnostics())
        if path == "/api/postprocess":
            return self._json(app.postprocess(body.get("rel", ""), body.get("kind", "zip")))
        if path in GET_PATHS:
            return self._error("方法不允许：该接口只支持 GET", 405, allow="GET")
        return self._error("未知接口", 404)

    def _log_request(self, method, path, started):
        status = getattr(self, "_status", 0) or 0
        duration = (time.time() - started) * 1000
        path = path or self.path
        if status < 500 and path.startswith(_NOISE_PATHS):
            merged = _noise_count(path, status)
            if not merged:
                return
            self.logger.info("%s %s -> %s (%.0fms)%s", method, path, status, duration,
                             "" if merged == 1 else "（同类重复已折叠）")
            return
        if status == 499:
            # 客户端自己断开：不是错误，DEBUG 里留痕即可，否则关窗口就刷一屏 ERROR。
            self.logger.debug("%s %s -> 499（客户端已断开）", method, path)
            return
        if status >= 500:
            level = logging.ERROR
        elif status >= 400:
            level = logging.WARNING
        elif path.startswith("/api/") and not path.startswith(("/api/events", "/api/status")):
            level = logging.INFO
        else:
            level = logging.DEBUG
        self.logger.log(level, "%s %s -> %s (%.0fms)", method, path, status, duration)

    def log_message(self, fmt, *args):
        pass


class _Httpd(ThreadingHTTPServer):
    """客户端提前断开（WebView2 复用连接时很常见）不算服务端错误，不打印堆栈。"""

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if _client_gone(exc):
            return
        super().handle_error(request, client_address)


class Server:
    def __init__(self, app, *, video_jobs=None):
        self.app = app
        self.video_jobs = video_jobs if video_jobs is not None else VideoJobs(
            core.ROOT / "videos", proxy_getter=getattr(app, "hanime_proxy", None))
        self.httpd = _Httpd(("127.0.0.1", 0), self._handler_class())
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def _handler_class(self):
        app = self.app

        class BoundHandler(Handler):
            pass

        BoundHandler.app = app
        BoundHandler.video_jobs = self.video_jobs
        return BoundHandler

    @property
    def url(self):
        return "http://127.0.0.1:%d/" % self.port

    def stop(self):
        try:
            self.video_jobs.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.httpd.shutdown()
        except Exception:  # noqa: BLE001
            pass
        try:
            # 只 shutdown() 不会释放监听 socket：同一进程里再起 server 会
            # 拿到「地址已在使用」（winerror 10048），端口也一直占着。
            self.httpd.server_close()
        except Exception:  # noqa: BLE001
            pass
        thread = getattr(self, "thread", None)
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            try:
                thread.join(timeout=5)
            except Exception:  # noqa: BLE001
                pass
