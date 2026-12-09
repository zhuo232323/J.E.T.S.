"""HUD 的网络加速层。

jmcomic 默认的 postman 是 ``curl_cffi`` 的无状态封包：每次请求都新建一个 curl
handle，等于每个请求都要重做一遍 DNS / TCP / TLS 握手。HUD 的请求绝大多数是
「同域名、短小、连续」的 JSON 接口（搜索、章节、分页、TAG 补全），这部分固定
开销完全可以省掉。

这里不做全局注册，也不改 option.yml：只给已经建好的客户端换一个 postman，线程内
复用一个 ``curl_cffi.Session``。出问题只是丢掉当前连接、由 jmcomic 自己的重试
机制接手；设置环境变量 ``JM_HUD_KEEPALIVE=0`` 可整体退回原来的行为。
"""

from __future__ import annotations

import logging
import os
import random
import threading
import time

from jmcomic.common import Postman

LOG = logging.getLogger("jmhud.net")

# 单次请求能接受的会话级参数；其余 meta_data 键（cookies 等）单独处理。
SESSION_KEYS = ("headers", "timeout", "verify", "proxies", "proxy", "impersonate",
                "trust_env")

# 连接超时：失效域名 / 被黑洞的 IP 最多等这么久，而不是整整一个读超时。
CONNECT_TIMEOUT = 6.0

# 大文件读取超时。日志里大量失败是「15s 超时，但已经收到 92%~100% 的字节」，
# 说明瓶颈在末段带宽而不是域名不可用；给图片单独放宽读超时能救回这些请求。
MEDIA_TIMEOUT = 30.0

# 图床连续失败这么多次后冷却一段时间，重试时先跳过它，别再一个域名烧 15s。
DOMAIN_FAIL_LIMIT = 2
DOMAIN_COOLDOWN = 600.0

# 显式直连开关（HUD「网络模式」三档里的「直连」）。
#
# 为什么需要它：curl_cffi 的 trust_env 默认为 True，会去读 HTTP_PROXY /
# HTTPS_PROXY / ALL_PROXY / NO_PROXY 等环境变量；jmcomic 又把
# ProxyBuilder.system_proxy() 塞成默认代理。所以「proxies 写成 {}」只代表
# 「不传显式代理」，用户机器上残留的环境变量代理照样会把流量劫走——看起来
# 是直连，实际还是绕了一圈，出问题极难排查。显式直连时统一传
# trust_env=False，才是真的不碰任何代理。
_DIRECT = {"enabled": False}


def set_direct(enabled) -> bool:
    """设置是否显式直连；返回设置后的值。"""
    _DIRECT["enabled"] = bool(enabled)
    LOG.info("显式直连：%s", "开" if _DIRECT["enabled"] else "关")
    return _DIRECT["enabled"]


def direct_enabled() -> bool:
    return _DIRECT["enabled"]


def trust_env() -> bool:
    """自建 transport 该传的 trust_env：显式直连为 False，其余保持默认。"""
    return not _DIRECT["enabled"]


def keepalive_enabled() -> bool:
    value = str(os.environ.get("JM_HUD_KEEPALIVE", "") or "").strip().lower()
    return value not in ("0", "false", "no", "off")


def host_of(url) -> str:
    text = str(url or "")
    try:
        after = text.split("://", 1)[1]
    except IndexError:
        return ""
    return after.split("/", 1)[0].split("@", 1)[-1].split(":", 1)[0].strip().lower()


def is_media_url(url) -> bool:
    return "/media/" in str(url or "")


def resolve_proxies(meta):
    """把 postman meta 里的 proxies 规整成 curl_cffi 能用的 dict。

    option.yml 里 proxies 可能是字符串（"system" / "http://127.0.0.1:7890"），
    直接传给 curl_cffi 会报 "'str' object has no attribute 'get'"。这里按
    jmcomic 的规则（ProxyBuilder.build_by_str）统一转换，测速、签到探测、
    主请求都走同一套语义，避免各路径行为不一致。
    """
    proxies = (meta or {}).get("proxies")
    if proxies is None:
        return None
    if isinstance(proxies, dict):
        return proxies or None
    try:
        from jmcomic.common import ProxyBuilder

        built = ProxyBuilder.build_by_str(str(proxies))
    except Exception:  # noqa: BLE001
        LOG.debug("代理字符串解析失败: %r", proxies, exc_info=True)
        return None
    return built or None


class DomainHealth:
    """会话级图床健康度：连续失败的域名进入冷却，选域名时优先跳过。"""

    def __init__(self, limit=DOMAIN_FAIL_LIMIT, cooldown=DOMAIN_COOLDOWN):
        self.limit = max(1, int(limit))
        self.cooldown = float(cooldown)
        self._lock = threading.Lock()
        self._fails = {}
        self._until = {}

    def fail(self, host):
        host = (host or "").strip().lower()
        if not host:
            return 0
        with self._lock:
            now = time.time()
            count = self._fails.get(host, 0) + 1
            self._fails[host] = count
            until = self._until.get(host)
            # 已经在冷却里就只是续期，日志只在「刚进入冷却」时打一条：
            # 一个域名一次故障会连续失败多次，每次都打会让日志被同一句刷屏。
            entered = count >= self.limit and (until is None or until <= now)
            if count >= self.limit:
                self._until[host] = now + self.cooldown
        if entered:
            LOG.info("图床进入冷却 %.0fs（连续失败 %d 次）: %s", self.cooldown, count, host)
        return count

    def ok(self, host):
        host = (host or "").strip().lower()
        if not host:
            return
        with self._lock:
            self._fails.pop(host, None)
            self._until.pop(host, None)

    def cooling(self, host, now=None) -> bool:
        host = (host or "").strip().lower()
        if not host:
            return False
        now = time.time() if now is None else now
        with self._lock:
            until = self._until.get(host)
            if until is None:
                return False
            if until <= now:
                self._until.pop(host, None)
                self._fails.pop(host, None)
                return False
            return True

    def snapshot(self):
        now = time.time()
        with self._lock:
            return {
                "fails": dict(self._fails),
                "cooling": {k: round(v - now, 1) for k, v in self._until.items() if v > now},
            }


HEALTH = DomainHealth()


def _backoff_seconds(retry_count):
    try:
        base = 0.4 * (2 ** max(0, int(retry_count or 0)))
    except Exception:  # noqa: BLE001
        base = 0.4
    return min(base, 2.0) + random.uniform(0.0, 0.2)


def own_domains() -> None:
    """HUD 自己维护线路顺序，关掉 jmcomic 在 new_jm_client() 里的同步域名更新。

    jmcomic 首次建客户端时会向几个 TOS 域名服务器逐个要最新域名列表，每个都
    按 meta timeout 等（默认 15s）；只要有一个地址不可达，HUD 启动就会白等。
    HUD 有 hud/network.py 负责这件事（并行、有缓存、失败不影响启动），所以这里
    直接交给它。要恢复 jmcomic 的行为，把 FLAG 重新打开即可。
    """
    try:
        from jmcomic import JmModuleConfig

        JmModuleConfig.FLAG_API_CLIENT_AUTO_UPDATE_DOMAIN = False
    except Exception:  # noqa: BLE001
        LOG.debug("关闭 jmcomic 域名自动更新失败", exc_info=True)


def tune_postman(postman):
    """把单值 timeout 拆成 (连接超时, 读取超时)。

    域名故障时通常是「连不上」而不是「读得慢」，分开之后切换域名会快很多。
    已经是元组的话保持调用方的选择。
    """
    meta = getattr(postman, "meta_data", None)
    if not isinstance(meta, dict):
        return postman
    timeout = meta.get("timeout")
    if isinstance(timeout, (int, float)) and not isinstance(timeout, bool) and timeout > 0:
        meta["timeout"] = (min(CONNECT_TIMEOUT, float(timeout)), float(timeout))
    return postman


class KeepAlivePostman(Postman):
    """线程内复用连接的 postman：同一线程的请求共享一个 curl_cffi.Session。"""

    postman_key = "jmhud_keepalive"

    def __init__(self, meta_data=None):
        super().__init__(meta_data)
        self._local = threading.local()
        self._sessions = []
        self._sessions_lock = threading.Lock()
        # 会话世代：代理 / trust_env 这类「建会话时固化」的参数变了就 +1，
        # 各线程下次请求发现世代不一致就自建新会话，不用等进程重启。
        self._generation = 0

    # ---------- 会话管理

    def bump(self):
        """作废所有线程的既有会话（代理配置变化后调用）。"""
        with self._sessions_lock:
            self._generation += 1
        self._drop_session()

    def _session(self):
        session = getattr(self._local, "session", None)
        if session is not None and getattr(self._local, "gen", None) == self._generation:
            return session
        if session is not None:
            self._drop_session()
        from curl_cffi import requests as cffi_requests

        meta = self.meta_data
        kwargs = {key: meta[key] for key in SESSION_KEYS if meta.get(key) is not None}
        kwargs.setdefault("trust_env", trust_env())
        session = cffi_requests.Session(**kwargs)
        cookies = meta.get("cookies")
        if cookies:
            try:
                session.cookies.update(cookies)
            except Exception:  # noqa: BLE001
                LOG.debug("keep-alive 会话写入 cookies 失败", exc_info=True)
        self._local.session = session
        self._local.gen = self._generation
        with self._sessions_lock:
            self._sessions.append(session)
        return session

    def _drop_session(self):
        session = getattr(self._local, "session", None)
        if session is None:
            return
        self._local.session = None
        self._local.gen = None
        with self._sessions_lock:
            if session in self._sessions:
                self._sessions.remove(session)
        try:
            session.close()
        except Exception:  # noqa: BLE001
            pass

    def close(self):
        # 清掉各线程的 thread-local：否则 close() 之后该线程再发请求，
        # 还是会命中已 close 的会话，连接行为不可预期。
        self._drop_session()
        with self._sessions_lock:
            sessions, self._sessions = self._sessions, []
        for session in sessions:
            try:
                session.close()
            except Exception:  # noqa: BLE001
                pass

    # ---------- Postman 接口

    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        if key != "cookies" or not isinstance(value, dict):
            return
        with self._sessions_lock:
            sessions = list(self._sessions)
        for session in sessions:
            try:
                session.cookies.update(value)
            except Exception:  # noqa: BLE001
                LOG.debug("keep-alive 会话同步 cookies 失败", exc_info=True)

    def request(self, method, url, **kwargs):
        req_kwargs = self.before_request(kwargs)
        host = host_of(url)
        if is_media_url(url):
            # 图片/封面这类大文件：放宽读超时，连接超时保持不变。
            req_kwargs["timeout"] = (CONNECT_TIMEOUT, MEDIA_TIMEOUT)
        try:
            resp = self._session().request(method, url, **req_kwargs)
        except Exception:
            # 连接可能已被对端关闭：丢掉它，下一次由 jmcomic 重试时重建。
            self._drop_session()
            HEALTH.fail(host)
            raise
        HEALTH.ok(host)
        return resp

    def get(self, url, **kwargs):
        return self.request("get", url, **kwargs)

    def post(self, url, **kwargs):
        return self.request("post", url, **kwargs)


def _patch_domain_choice(client, health):
    """让重试优先跳过冷却中的域名，并在两次重试之间做指数退避。

    以前只对图片域名过滤，主站/接口域名（日志里的 ``/album?id=`` 这类）照样
    会挑中冷却中的域名，一个域名刚冷却又被下一个请求撞上，超时日志停不下来。
    这里对两类域名一视同仁：还有活着的域名就绝不碰冷却中的。
    """
    original_pick = getattr(client, "_pick_domain", None)
    if callable(original_pick):
        def pick_domain(candidates, use_image_domains=False):
            if candidates:
                alive = [d for d in candidates if not health.cooling(d)]
                if alive:
                    candidates = alive
            return original_pick(candidates, use_image_domains)

        client._pick_domain = pick_domain

    original_retry = getattr(client, "before_retry", None)
    if callable(original_retry):
        def before_retry(e, retry_count, url):
            delay = _backoff_seconds(retry_count)
            try:
                time.sleep(delay)
            except Exception:  # noqa: BLE001
                pass
            return original_retry(e, retry_count, url)

        client.before_retry = before_retry


def wrap_client(client):
    """把客户端换成 keep-alive 传输层；任何异常都保留原客户端。"""
    original = getattr(client, "postman", None)
    if not isinstance(original, Postman):
        return client
    tune_postman(original)
    if not keepalive_enabled() or isinstance(original, KeepAlivePostman):
        return client
    try:
        meta = dict(original.get_meta_data() or {})
        client.postman = KeepAlivePostman(meta)
        _patch_domain_choice(client, HEALTH)
    except Exception:  # noqa: BLE001
        LOG.exception("启用 keep-alive 失败，继续使用默认 postman")
    return client
