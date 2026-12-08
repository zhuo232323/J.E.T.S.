# -*- coding: utf-8 -*-
"""网页端签到兜底与核对。

移动端 `POST /daily_chk` 在「签到成功」和「今天已签到」两种情况下都返回
``{"code":200,"data":[]}``，jmcomic 会把空数组当加密串去 base64 解码而抛
TypeError，所以光看接口无法确认到底签上没有。

网页端的 `/ajax/user_daily_event` 会直接返回 ``dateArray``（本月已签到的
日期号），可以当作权威核对；网页端 `/ajax/user_daily_sign` 也能独立完成签到。
这里把网页端能力封装成「兜底 + 核对」，网页域名在部分网络下不可达，所以
所有方法都返回 None/Falsy 表示「不可用」，不抛异常给上层。
"""
import json
import logging
import os
import threading
import time
from datetime import date
from pathlib import Path

LOG = logging.getLogger("jmhud.webcheckin")

# 已知的网页入口（按可达性排序尝试）；18comic-mhws.cc 会 301 到当前镜像。
DEFAULT_DOMAINS = (
    "comic18j-kiki.com",
    "18comic-mhws.cc",
    "18comic.vip",
    "18comic.org",
    "jm365.work",
)

CACHE_TTL = 6 * 3600
PROBE_TIMEOUT = 6.0


def _candidates():
    raw = os.environ.get("JM_HUD_HTML_DOMAINS") or ""
    extra = [item.strip() for item in raw.replace(";", ",").split(",") if item.strip()]
    seen = []
    for domain in list(extra) + list(DEFAULT_DOMAINS):
        domain = domain.strip().lower().lstrip("/")
        if domain.startswith("https://"):
            domain = domain[len("https://"):]
        domain = domain.split("/")[0]
        if domain and domain not in seen:
            seen.append(domain)
    return seen


class WebCheckin:
    """网页端登录/核对/签到；失败一律降级为不可用。"""

    def __init__(self, state_dir, option_provider, *, timeout=PROBE_TIMEOUT):
        self.path = Path(state_dir) / "webcheckin.json"
        self.option_provider = option_provider
        self.timeout = float(timeout)
        self._lock = threading.RLock()
        self._domain = self._load_domain()

    # ---------- 缓存网页域名

    def _load_domain(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return ""
        if not isinstance(data, dict):
            return ""
        try:
            if time.time() - float(data.get("at") or 0) > CACHE_TTL:
                return ""
        except (TypeError, ValueError):
            return ""
        return str(data.get("domain") or "")

    def _save_domain(self, domain):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps({"domain": domain, "at": time.time()},
                                      ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            LOG.info("保存网页签到域名失败: %r", domain, exc_info=True)

    # ---------- 网页客户端

    def _probe(self, domain):
        try:
            from curl_cffi import requests
            from . import net as hud_net
        except Exception:  # noqa: BLE001
            return False
        meta = {}
        try:
            meta = dict(self.option_provider().client.postman.meta_data or {})
        except Exception:  # noqa: BLE001
            meta = {}
        kwargs = {"timeout": self.timeout, "impersonate": "chrome",
                  "allow_redirects": True}
        if meta.get("verify"):
            kwargs["verify"] = meta["verify"]
        # 代理字符串（option.yml 里是 "system" 这类）也要转成 dict；
        # 显式直连时禁用环境变量代理，与主请求走同一开关。
        proxies = hud_net.resolve_proxies(meta)
        if proxies:
            kwargs["proxies"] = proxies
        session = requests.Session(trust_env=hud_net.trust_env())
        try:
            resp = session.get("https://%s/" % domain, **kwargs)
            ok = 200 <= int(resp.status_code) < 400
            LOG.info("网页签到域名探测 %s -> %s", domain, resp.status_code)
            return ok
        except Exception as exc:  # noqa: BLE001
            LOG.info("网页签到域名不可用 %s: %s", domain, exc)
            return False

    def _resolve(self):
        with self._lock:
            if self._domain and self._probe(self._domain):
                return self._domain
            self._domain = ""
        for domain in _candidates():
            if self._probe(domain):
                with self._lock:
                    self._domain = domain
                self._save_domain(domain)
                return domain
        return ""

    def resolve_domain(self):
        """当前可用网页域名（带缓存与可达性探测）；不可用返回空串。"""
        return self._resolve()

    def _client(self):
        domain = self._resolve()
        if not domain:
            return None, ""
        from jmcomic import JmModuleConfig, JmOption  # noqa: F401
        JmModuleConfig.DOMAIN_HTML_LIST = [domain]
        option = self.option_provider().copy_option()
        option.client.impl = "html"
        # 网页端只是用来核对/兜底，不该像主客户端那样重试 5 次、每次等 15 秒
        try:
            option.client.retry_times = 1
            option.client.postman.meta_data["timeout"] = self.timeout
        except Exception:  # noqa: BLE001
            LOG.info("调整网页客户端超时失败（继续用默认值）")
        try:
            client = option.new_jm_client()
        except Exception as exc:  # noqa: BLE001
            LOG.info("创建网页客户端失败 %s: %s", domain, exc)
            return None, domain
        auth = self.option_provider().auth or {}
        username = str(auth.get("username") or "").strip()
        password = str(auth.get("password") or "").strip()
        if not username or not password:
            return None, domain
        try:
            client.login(username, password)
        except Exception as exc:  # noqa: BLE001
            LOG.info("网页登录失败 %s: %s", domain, exc)
            return None, domain
        return client, domain

    # ---------- 对外能力

    def signed_today(self):
        """今天是否已签到：True / False / None（网页不可用，无法判断）。"""
        client, _domain = self._client()
        if client is None:
            return None
        try:
            payload = client.get_daily().json()
        except Exception as exc:  # noqa: BLE001
            LOG.info("网页签到核对失败: %s", exc)
            return None
        days = payload.get("dateArray")
        if not isinstance(days, list):
            return None
        try:
            today = date.today().day
        except Exception:  # noqa: BLE001
            return None
        return today in [int(day) for day in days if str(day).isdigit()]

    def sign(self):
        """网页端签到；成功/已签到返回 (state, message)，不可用返回 None。"""
        client, _domain = self._client()
        if client is None:
            return None
        try:
            resp = client.daily_checkin()
        except Exception as exc:  # noqa: BLE001
            text = str(exc)
            if "已完成" in text or "已簽到" in text or "已签到" in text:
                return ("already", text)
            LOG.info("网页签到失败: %s", text)
            return None
        code = int(getattr(resp, "code", 0) or 0)
        msg = str(getattr(resp, "msg", "") or "")
        if code == 1:
            return ("already", msg or "今天已经签到过了")
        if code == 0:
            return ("ok", msg or "签到成功")
        return None
