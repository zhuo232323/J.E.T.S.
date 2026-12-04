# -*- coding: utf-8 -*-
"""网络线路优化：读取 JM 新版分流配置，测速后重排 API / 图床域名。

JM 的 App 会从分流文件拿到一组 API 线路，逐个请求 /promote_list 测延迟，
再选最快的一条；图床则从 /setting 的 img_host 与内置列表里选择。
jmcomic 2.7.12 只做“失败次数最少”轮询，初始顺序是随机的，遇到坏线路会
先等一次超时才切换。本模块把这一步提前：测速一次，把快线路放到最前，
并持久化到 .hud/network.json，之后启动直接使用上次结果。
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import urlsplit

from jmcomic import JmModuleConfig

LOG = logging.getLogger("jmhud.network")

# 与 npm jmcomic-sdk 1.0.0-next.2 的分流文件保持一致。
FORK_SOURCES = (
    "https://rup4a04-c02.tos-cn-hongkong.bytepluses.com",
    "https://rup4a04-c01.tos-ap-southeast-1.bytepluses.com",
    "https://rup4a04-c03.tos-cn-beijing.bytepluses.com.cn",
)
FORK_SECRET = "diosfjckwpqpdfjkvnqQjsik"
FORK_PATH = "newsvr-2025.txt"
FORK_TEST_PATH = "/promote_list"
TEST_ALBUM_ID = 350234

API_TIMEOUT = 6.0
# 图床首字节实测能到 2~6s，8s 会把「慢但活着」的图床全判死，导致可用线路只剩 1~2 个。
IMAGE_TIMEOUT = 20.0
CACHE_TTL = 24 * 3600
# 超过这个年龄就在启动后台重测一次（缓存本身还能用满 24 小时）。
STALE_AFTER = 6 * 3600
STATE_VERSION = 1

DEFAULT_API_LIST = list(JmModuleConfig.DOMAIN_API_LIST)
DEFAULT_IMAGE_LIST = list(JmModuleConfig.DOMAIN_IMAGE_LIST)

def _image_headers():
    """图片请求头跟随当前 API 域名，避免 Referer 停留在旧域名。"""
    return {
        **JmModuleConfig.APP_HEADERS_TEMPLATE,
        **JmModuleConfig.APP_HEADERS_IMAGE,
    }


class NetworkError(ValueError):
    """网络线路探测失败（参数类错误，HTTP 层按 400 返回）。"""


def _clean_domain(value) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if "://" in text:
        text = urlsplit(text).hostname or ""
    text = text.strip().strip("/").lower()
    return text if text and "/" not in text else ""


def _unique(items):
    seen = set()
    result = []
    for item in items:
        item = _clean_domain(item)
        if item and item not in seen:
            seen.add(item)
            result.append(item)
    return result


def _decrypt_fork(text: str) -> dict:
    text = str(text or "").strip()
    # 有些镜像/下载器会在开头加 BOM 或非 ASCII 提示字符。
    while text and not text[0].isascii():
        text = text[1:]
    raw = base64.b64decode(text.strip())
    if not raw:
        raise NetworkError("分流文件为空")
    from Crypto.Cipher import AES

    key = hashlib.md5(FORK_SECRET.encode("utf-8")).hexdigest().encode("utf-8")
    data = AES.new(key, AES.MODE_ECB).decrypt(raw)
    pad = data[-1]
    if pad < 1 or pad > 16:
        raise NetworkError("分流文件解密失败")
    data = data[:-pad]
    try:
        payload = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise NetworkError(f"分流文件内容不合法: {exc}") from exc
    if not isinstance(payload, dict):
        raise NetworkError("分流文件格式不正确")
    return payload


def _sorted_results(results, order):
    """成功且快的在前，失败的在最后；同状态保留原始顺序。"""
    rank = {domain: index for index, domain in enumerate(order)}
    return sorted(
        results,
        key=lambda row: (
            0 if row.get("ok") else 1,
            int(row.get("ms") or 999999),
            rank.get(row.get("domain"), 999),
        ),
    )


def _sticky_order(rows, previous=None, margin=0.2):
    """排序后保留原来的首选：新线路要快出 20% 才顶掉它。

    JM 的线路质量在几分钟内来回跳，跟着抖动切来切去，每次都要重新建连。
    """
    ordered = list(rows)
    if not previous or not ordered:
        return ordered
    current = next((row for row in ordered if row.get("domain") == previous), None)
    if current is None or not current.get("ok") or ordered[0].get("domain") == previous:
        return ordered
    best = ordered[0]
    if not best.get("ok"):
        return ordered
    current_ms = int(current.get("ms") or 0)
    best_ms = int(best.get("ms") or 0)
    if current_ms <= 0 or best_ms < current_ms * (1 - margin):
        return ordered
    ordered.remove(current)
    ordered.insert(0, current)
    return ordered


class NetworkOptimizer:
    def __init__(self, state_dir, option_provider=None, *, cache_ttl=CACHE_TTL):
        self.path = Path(state_dir) / "network.json"
        self.option_provider = option_provider
        self.cache_ttl = int(cache_ttl)
        self._lock = threading.RLock()
        self._busy = False
        self._last_error = ""
        self._thread = None
        self._meta_cache = None
        self._data = self._load()

    # ---------- 状态 / 持久化

    def _load(self):
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(raw, dict) or raw.get("version") != STATE_VERSION:
            return {}
        return raw

    def _save(self):
        payload = dict(self._data)
        payload["version"] = STATE_VERSION
        payload["updated_at"] = float(self._data.get("updated_at") or time.time())
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        os.replace(tmp, self.path)

    def _age(self):
        try:
            return max(0, int(time.time() - float(self._data.get("updated_at") or 0)))
        except (TypeError, ValueError):
            return 10 ** 9

    def _manual(self, data=None):
        raw = (data if data is not None else self._data).get("manual")
        if not isinstance(raw, dict):
            return {}
        result = {}
        api = _clean_domain(raw.get("api"))
        image = _clean_domain(raw.get("image"))
        if api:
            result["api"] = api
        if image:
            result["image"] = image
        if not result:
            return {}
        try:
            result["updated_at"] = float(raw.get("updated_at") or 0)
        except (TypeError, ValueError):
            result["updated_at"] = 0
        return result

    def _available_api(self, data):
        rows = data.get("api") or []
        return _unique(
            [row.get("domain") for row in rows if isinstance(row, dict)]
            + list(data.get("api_order") or [])
            + list(JmModuleConfig.DOMAIN_API_LIST)
            + DEFAULT_API_LIST
        )

    def _available_image(self, data):
        rows = data.get("image") or []
        return _unique(
            [row.get("domain") for row in rows if isinstance(row, dict)]
            + list(data.get("image_order") or [])
            + list(JmModuleConfig.DOMAIN_IMAGE_LIST)
            + DEFAULT_IMAGE_LIST
        )

    def status(self):
        with self._lock:
            data = dict(self._data)
            busy = self._busy
            error = self._last_error
            manual = self._manual(data)
        available_api = self._available_api(data)
        available_image = self._available_image(data)
        if manual.get("api") and manual["api"] not in available_api:
            available_api.insert(0, manual["api"])
        if manual.get("image") and manual["image"] not in available_image:
            available_image.insert(0, manual["image"])
        return {
            "available": bool(data),
            "busy": busy,
            "last_error": error,
            "source": data.get("source") or "",
            "updated_at": data.get("updated_at") or 0,
            "age": self._age(),
            "cache_ttl": self.cache_ttl,
            "api": data.get("api") or [],
            "image": data.get("image") or [],
            "jm3": data.get("jm3") or [],
            "api_order": data.get("api_order") or list(JmModuleConfig.DOMAIN_API_LIST),
            "image_order": data.get("image_order") or list(JmModuleConfig.DOMAIN_IMAGE_LIST),
            "current_api": list(JmModuleConfig.DOMAIN_API_LIST),
            "current_image": list(JmModuleConfig.DOMAIN_IMAGE_LIST),
            "defaults": {"api": DEFAULT_API_LIST, "image": DEFAULT_IMAGE_LIST},
            "manual": manual or None,
            "mode": "manual" if manual else ("auto" if data.get("api_order") else "default"),
            "available_api": available_api,
            "available_image": available_image,
        }

    def apply_cached(self):
        """启动时套用手动选择或未过期的测速结果；不发起任何网络请求。"""
        with self._lock:
            data = dict(self._data)
            manual = self._manual(data)
        if not data:
            return False
        fresh = self._age() <= self.cache_ttl
        api_order = _unique(data.get("api_order") or [])
        image_order = _unique(data.get("image_order") or [])
        if manual.get("api"):
            api_order = _unique([manual["api"]] + api_order)
        elif not fresh:
            api_order = []
        if manual.get("image"):
            image_order = _unique([manual["image"]] + image_order)
        elif not fresh:
            image_order = []
        changed = False
        if api_order:
            JmModuleConfig.DOMAIN_API_LIST = api_order
            JmModuleConfig.DOMAIN_API_UPDATED_LIST = api_order
            changed = True
        if image_order:
            JmModuleConfig.DOMAIN_IMAGE_LIST = image_order
            changed = True
        if changed:
            LOG.info("套用网络线路: 手动=%s api=%s image=%s",
                     bool(manual), api_order[:2], image_order[:2])
        return changed

    def set_manual(self, api=None, image=None):
        """手动把指定 API / 图床放到最前，并持久化。"""
        with self._lock:
            if self._busy:
                raise NetworkError("测速正在进行，请稍候")
            data = dict(self._data)
            manual = dict(self._manual(data))
            if api is not None:
                api = _clean_domain(api)
                if not api:
                    raise NetworkError("API 线路不能为空")
                if api not in self._available_api(data):
                    raise NetworkError(f"API 线路不在可选范围：{api}")
                manual["api"] = api
            if image is not None:
                image = _clean_domain(image)
                if not image:
                    raise NetworkError("图床线路不能为空")
                if image not in self._available_image(data):
                    raise NetworkError(f"图床线路不在可选范围：{image}")
                manual["image"] = image
            if not manual.get("api") and not manual.get("image"):
                raise NetworkError("没有可应用的线路")
            manual["updated_at"] = time.time()
            data["manual"] = manual
            data["manual_at"] = manual["updated_at"]
            self._data = data
            self._save()
            api_order = _unique([manual.get("api")] + list(data.get("api_order") or []))
            image_order = _unique([manual.get("image")] + list(data.get("image_order") or []))
            if manual.get("api"):
                self._apply_api(api_order)
            if manual.get("image"):
                self._apply_image(image_order)
            LOG.info("应用手动网络线路: api=%s image=%s",
                     manual.get("api") or "-", manual.get("image") or "-")
            return self.status()

    def reset_manual(self):
        """清除手动选择，回到上次自动测速结果；没有结果时回默认顺序。"""
        with self._lock:
            if self._busy:
                raise NetworkError("测速正在进行，请稍候")
            data = dict(self._data)
            had_manual = bool(self._manual(data))
            data.pop("manual", None)
            data.pop("manual_at", None)
            if not any(key in data for key in ("api_order", "image_order", "api", "image")):
                self._data = {}
                try:
                    self.path.unlink(missing_ok=True)
                except OSError:
                    pass
            else:
                self._data = data
                self._save()
            api_order = _unique(data.get("api_order") or DEFAULT_API_LIST)
            image_order = _unique(data.get("image_order") or DEFAULT_IMAGE_LIST)
            self._apply_api(api_order)
            self._apply_image(image_order)
            if had_manual:
                LOG.info("已恢复自动网络线路: api=%s image=%s",
                         api_order[:2], image_order[:2])
            return self.status()

    def start(self, callback):
        """后台测速；callback(data, error) 在工作线程里调用。"""
        with self._lock:
            if self._busy:
                raise NetworkError("测速正在进行，请稍候")
            self._busy = True
            self._last_error = ""
        self._thread = threading.Thread(
            target=self._worker, args=(callback,), daemon=True,
            name="hud-network-optimize",
        )
        self._thread.start()
        return self.status()

    def _worker(self, callback):
        data = None
        error = None
        try:
            data = self.optimize()
        except Exception as exc:  # noqa: BLE001
            error = str(exc) or exc.__class__.__name__
            LOG.warning("网络测速失败: %s", error)
            with self._lock:
                self._last_error = error
        finally:
            with self._lock:
                self._busy = False
        try:
            callback(data, error)
        except Exception:  # noqa: BLE001
            LOG.exception("网络测速回调失败")

    # ---------- HTTP / 探测

    def _meta(self):
        if self._meta_cache is not None:
            return dict(self._meta_cache)
        if self.option_provider is None:
            self._meta_cache = {}
            return {}
        try:
            meta = dict(self.option_provider().client.postman.meta_data or {})
        except Exception:  # noqa: BLE001
            meta = {}
        # option.yml 的 proxies 可能是字符串（system / http://127.0.0.1:7890），
        # 统一走 hud.net.resolve_proxies 转成 dict，与主请求、签到探测同一套语义。
        from . import net as hud_net

        resolved = hud_net.resolve_proxies(meta)
        if resolved is None:
            meta.pop("proxies", None)
        else:
            meta["proxies"] = resolved
        self._meta_cache = meta
        return dict(meta)

    def invalidate_meta(self):
        """代理配置变化后调用：让下一次 _meta() 重新读取 option 的 postman。

        否则测速会一直用第一次读到的代理出口（旧 VPN 端口 / 旧系统代理），
        切换 VPN 后测出来的线路全错。
        """
        with self._lock:
            self._meta_cache = None

    def _get(self, url, *, timeout, headers=None):
        from curl_cffi import requests
        from . import net as hud_net

        meta = self._meta()
        kwargs = {"timeout": float(timeout), "impersonate": "chrome"}
        proxies = meta.get("proxies")
        if proxies:
            kwargs["proxies"] = proxies
        verify = meta.get("verify")
        if verify:
            kwargs["verify"] = verify
        if headers:
            kwargs["headers"] = headers
        # 显式直连时禁用环境变量代理（curl_cffi 的 requests.get 不接受
        # trust_env 参数，只有 Session 构造时能传）。
        session = requests.Session(trust_env=hud_net.trust_env())
        return session.get(url, **kwargs)

    def _fetch_forks(self):
        errors = []
        for source in FORK_SOURCES:
            url = source.rstrip("/") + "/" + FORK_PATH
            started = time.perf_counter()
            try:
                resp = self._get(url, timeout=8.0)
                text = (resp.text or "").strip()
                if int(resp.status_code) != 200 or not text:
                    raise NetworkError(f"HTTP {resp.status_code}")
                payload = _decrypt_fork(text)
                setting = _unique(payload.get("Setting") or payload.get("Server") or [])
                if not setting:
                    raise NetworkError("分流结果没有可用 API 线路")
                payload["_source"] = source
                payload["_elapsed_ms"] = int((time.perf_counter() - started) * 1000)
                payload["Setting"] = setting
                LOG.info("获取 JM 分流文件成功: %s (%sms, %s 条线路)",
                         source, payload["_elapsed_ms"], len(setting))
                return payload
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{source}: {exc}")
                LOG.info("获取分流文件失败 %s: %s", source, exc)
        raise NetworkError("无法获取 JM 分流文件；" + "；".join(errors[-3:]))

    def _probe_api(self, domain):
        url = f"https://{domain}{FORK_TEST_PATH}"
        started = time.perf_counter()
        try:
            resp = self._get(url, timeout=API_TIMEOUT)
            status = int(resp.status_code)
            return {
                "domain": domain,
                "ok": 200 <= status < 400,
                "status": status,
                "ms": int((time.perf_counter() - started) * 1000),
                "error": "" if 200 <= status < 400 else f"HTTP {status}",
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "domain": domain,
                "ok": False,
                "status": 0,
                "ms": int((time.perf_counter() - started) * 1000),
                "error": str(exc) or exc.__class__.__name__,
            }

    def _probe_image(self, domain):
        url = f"https://{domain}/media/albums/{TEST_ALBUM_ID}_3x4.jpg"
        started = time.perf_counter()
        try:
            resp = self._get(url, timeout=IMAGE_TIMEOUT, headers=_image_headers())
            status = int(resp.status_code)
            size = len(resp.content or b"")
            ok = status == 200 and size > 1024
            return {
                "domain": domain,
                "ok": ok,
                "status": status,
                "ms": int((time.perf_counter() - started) * 1000),
                "bytes": size,
                "error": "" if ok else f"HTTP {status} / {size}B",
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "domain": domain,
                "ok": False,
                "status": 0,
                "ms": int((time.perf_counter() - started) * 1000),
                "bytes": 0,
                "error": str(exc) or exc.__class__.__name__,
            }

    @staticmethod
    def _seed_health(image_results):
        """把本次测速结果写进会话级图床健康度：测速就超时的域名直接冷却。"""
        try:
            from . import net as net_ext
        except Exception:  # noqa: BLE001
            return
        for row in image_results or []:
            domain = row.get("domain")
            if not domain:
                continue
            if row.get("ok"):
                net_ext.HEALTH.ok(domain)
            else:
                net_ext.HEALTH.fail(domain)
                net_ext.HEALTH.fail(domain)

    @staticmethod
    def _probe_many(domains, func, workers):
        domains = _unique(domains)
        if not domains:
            return []
        results = []
        with ThreadPoolExecutor(max_workers=max(1, min(workers, len(domains)))) as pool:
            future_map = {pool.submit(func, domain): domain for domain in domains}
            for future in as_completed(future_map):
                try:
                    results.append(future.result())
                except Exception as exc:  # noqa: BLE001
                    results.append({
                        "domain": future_map[future], "ok": False,
                        "status": 0, "ms": 0, "error": str(exc),
                    })
        order = {domain: index for index, domain in enumerate(domains)}
        return sorted(results, key=lambda row: order.get(row["domain"], 999))

    def _refresh_img_host(self):
        """用一次 /setting 请求拿到最新 img_host；失败不影响主流程。"""
        if self.option_provider is None:
            return []
        try:
            option = self.option_provider().copy_option()
            option.client.retry_times = 1
            option.client.postman.meta_data["timeout"] = IMAGE_TIMEOUT
            before = tuple(JmModuleConfig.DOMAIN_IMAGE_LIST)
            client = option.new_jm_client()
            # 没有 cookies 时，new_jm_client 内部会调用一次 /setting 来拿 cookies，
            # 此时 img_host 已经注册；有 cookies 时才需要我们再请求一次。
            if tuple(JmModuleConfig.DOMAIN_IMAGE_LIST) == before:
                client.setting()
            return list(JmModuleConfig.DOMAIN_IMAGE_LIST)
        except Exception as exc:  # noqa: BLE001
            LOG.info("刷新 img_host 失败（继续使用内置图床列表）: %s", exc)
            return []

    def _apply_api(self, order):
        order = _unique(order)
        if not order:
            return
        JmModuleConfig.DOMAIN_API_LIST = list(order)
        # 让之后创建的新 client 直接使用测速顺序，不再重复拉分流文件。
        JmModuleConfig.DOMAIN_API_UPDATED_LIST = list(order)
        # 图片请求的 Referer 在 jmcomic 里是启动时写死的；切线路后同步更新，
        # 避免新图床收到旧域名的 Referer。
        try:
            JmModuleConfig.APP_HEADERS_IMAGE["Referer"] = f"https://{order[0]}"
        except Exception:  # noqa: BLE001
            pass

    def _apply_image(self, order):
        order = _unique(order)
        if order:
            JmModuleConfig.DOMAIN_IMAGE_LIST = list(order)

    # ---------- 缓存新鲜度

    def should_refresh(self, max_age=None):
        """缓存是否该更新：启动时用它决定要不要在后台重测一次。"""
        max_age = STALE_AFTER if max_age is None else float(max_age)
        with self._lock:
            data = self._data
        if not isinstance(data, dict) or not data:
            return True
        if not (data.get("api_order") or []):
            return True
        if self._age() > max_age:
            return True
        return not any(row.get("ok") for row in data.get("api") or [])

    # ---------- 测速主流程

    def optimize(self):
        with self._lock:
            if self._busy is False:
                self._busy = True
        try:
            fork = self._fetch_forks()
            api_candidates = _unique(fork.get("Setting") or [])
            previous_api = (self.status().get("current_api") or [None])[0]
            api_results = self._probe_many(api_candidates, self._probe_api, 6)
            api_results = _sorted_results(api_results, api_candidates)
            api_results = _sticky_order(api_results, previous_api)
            api_ok = [row for row in api_results if row.get("ok")]
            if not api_ok:
                raise NetworkError("所有 JM API 线路都不可用，未修改现有配置")
            api_order = [row["domain"] for row in api_results]
            self._apply_api(api_order)

            # 让 /setting 返回最新图床域名，再对它和内置图床一起测速。
            previous_image = (self.status().get("current_image") or [None])[0]
            image_candidates = _unique(
                self._refresh_img_host() + list(JmModuleConfig.DOMAIN_IMAGE_LIST)
            )
            image_results = self._probe_many(image_candidates, self._probe_image, 4)
            image_results = _sorted_results(image_results, image_candidates)
            image_ok = [row for row in image_results if row.get("ok")]
            image_results = _sticky_order(image_results, previous_image, margin=0.25)
            image_order = [row["domain"] for row in image_results]
            self._apply_image(image_order)
            self._seed_health(image_results)

            jm3 = []
            for item in fork.get("jm3_Server") or []:
                if isinstance(item, (list, tuple)) and len(item) >= 2:
                    domain = _clean_domain(item[0])
                    if domain:
                        jm3.append({"domain": domain, "name": str(item[1])})

            data = {
                "source": fork.get("_source") or "",
                "source_ms": fork.get("_elapsed_ms") or 0,
                "api": api_results,
                "image": image_results,
                "api_order": api_order,
                "image_order": image_order,
                "jm3": jm3,
                "updated_at": time.time(),
            }
            with self._lock:
                self._data = data
                self._last_error = ""
                self._save()
            LOG.info(
                "网络测速完成: API %s (%sms) / 图床 %s (%sms)",
                api_order[:2], api_results[0].get("ms") if api_results else "-",
                image_order[:2], image_ok[0].get("ms") if image_ok else "-",
            )
            return data
        finally:
            with self._lock:
                self._busy = False
