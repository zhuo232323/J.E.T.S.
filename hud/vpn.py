"""mihomo（Clash Meta）订阅模式 VPN 模块。

设计目标：
- 内核与 geo 数据尽量走国内可访问的 GitHub 镜像，支持断点续传；
- 机场订阅按 Clash 配置解析/补全，生成独立的 mihomo 运行配置，不覆盖原始订阅；
- 默认只接管 Windows 系统代理，TUN 作为需要管理员 + wintun 的可选项；
- HUD 与命令行（_tools/vpn_cli.py）共用同一份状态，退出时恢复系统代理。

运行目录（相对于 JMComic 根目录）：
    .hud/vpn/                状态、日志、生成的配置
    .hud/vpn/downloads/      内核 zip 下载缓存（可续传）
    .hud/vpn/providers/      订阅内 proxy-providers 的落盘缓存（实际在 runtime/providers）
    bin/mihomo.exe           内核
"""
from __future__ import annotations

import base64
import binascii
import copy
import json
import logging
import os
import re
import secrets
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

try:
    import yaml
except ImportError:  # pragma: no cover - 运行环境缺依赖时给出明确提示
    yaml = None  # type: ignore

try:
    from curl_cffi import requests as http_requests
except ImportError:  # pragma: no cover - curl_cffi 是 JMComic 的既有依赖
    http_requests = None  # type: ignore

IS_WINDOWS = os.name == "nt"

REPO = "MetaCubeX/mihomo"
ASSET_TEMPLATE = "mihomo-windows-amd64-{tag}.zip"
# 网络探测时 v1.19.34 是最新稳定版；在线解析失败时用它兜底。
FALLBACK_VERSION = "v1.19.34"

# 镜像顺序来自 2026-11 的实际 Range 探测：
# gh-proxy.com / ghfast.top / ghproxy.net 对 release 资产返回 206；其余多为超时、证书错误或反爬 HTML。
MIRRORS: List[Tuple[str, str]] = [
    ("gh-proxy", "https://gh-proxy.com/"),
    ("ghfast", "https://ghfast.top/"),
    ("ghproxy.net", "https://ghproxy.net/"),
]

GEO_BASES: List[Tuple[str, str]] = [
    ("jsdelivr", "https://cdn.jsdelivr.net/gh/MetaCubeX/meta-rules-dat@release/"),
    ("jsdelivr-fastly", "https://fastly.jsdelivr.net/gh/MetaCubeX/meta-rules-dat@release/"),
    ("jsdelivr-gcore", "https://gcore.jsdelivr.net/gh/MetaCubeX/meta-rules-dat@release/"),
    ("jsdelivr-testingcf", "https://testingcf.jsdelivr.net/gh/MetaCubeX/meta-rules-dat@release/"),
    ("gh-proxy", "https://gh-proxy.com/https://github.com/MetaCubeX/meta-rules-dat/raw/release/"),
]

GEOX_URL = {
    "geoip": "https://cdn.jsdelivr.net/gh/MetaCubeX/meta-rules-dat@release/geoip.dat",
    "geosite": "https://cdn.jsdelivr.net/gh/MetaCubeX/meta-rules-dat@release/geosite.dat",
    "mmdb": "https://cdn.jsdelivr.net/gh/MetaCubeX/meta-rules-dat@release/country.mmdb",
    "asn": "https://cdn.jsdelivr.net/gh/MetaCubeX/meta-rules-dat@release/asn.mmdb",
}

DEFAULT_DNS = {
    "enable": True,
    "ipv6": False,
    "enhanced-mode": "fake-ip",
    "fake-ip-range": "198.18.0.1/16",
    "default-nameserver": ["223.5.5.5", "119.29.29.29"],
    "nameserver": ["223.5.5.5", "119.29.29.29", "https://doh.pub/dns-query"],
    "proxy-server-nameserver": ["https://doh.pub/dns-query", "https://dns.alidns.com/dns-query", "223.5.5.5"],
    "fake-ip-filter": [
        "*.lan",
        "*.local",
        "localhost.ptlogin2.qq.com",
        "+.msftconnecttest.com",
        "+.msftncsi.com",
    ],
}

SELECTOR_TYPES = {"selector", "urltest", "fallback", "loadbalance", "relay"}
DEFAULT_OVERRIDE = "localhost;127.*;10.*;172.16.*;172.17.*;172.18.*;172.19.*;172.20.*;172.21.*;172.22.*;172.23.*;172.24.*;172.25.*;172.26.*;172.27.*;172.28.*;172.29.*;172.30.*;172.31.*;192.168.*;<local>"

UA = "clash.meta/v1.19.34"


class VpnError(RuntimeError):
    """VPN 模块的可展示错误。"""


# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------

def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _read_json(path: Path) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _replace_with_retry(tmp: Path, path: Path, attempts: int = 3) -> None:
    """os.replace 偶尔会被杀软/索引器短暂占用，重试几次再放弃。"""
    for index in range(max(1, attempts)):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if index >= attempts - 1:
                raise
            time.sleep(0.2 * (index + 1))


def _atomic_write(path: Path, data: bytes, tmp_dir: Optional[Path] = None) -> None:
    """先写同卷临时文件再 os.replace 覆盖；失败/中断都不留临时文件。

    tmp_dir 默认与被写文件同目录。**写启动文件夹时必须传一个子目录**：
    启动文件夹顶层的任何文件都会被 Windows 在开机时执行或打开，遗留的
    ``JMComicHUD.cmd.tmp`` 没有关联程序，会弹出「你要如何打开这个文件？」。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    holder = Path(tmp_dir) if tmp_dir is not None else path.parent
    holder.mkdir(parents=True, exist_ok=True)
    tmp = holder / (path.name + ".tmp")
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        _replace_with_retry(tmp, path)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        if holder != path.parent:
            try:
                holder.rmdir()  # 只有空目录才删得掉，正好顺手收掉临时目录
            except OSError:
                pass


def _atomic_write_text(path: Path, text: str, tmp_dir: Optional[Path] = None) -> None:
    _atomic_write(path, text.encode("utf-8"), tmp_dir=tmp_dir)


def _redact(text: str) -> str:
    text = str(text)
    text = re.sub(r"(?i)([?&](?:token|key|auth|password|secret)=)[^&\s]+", r"\1***", text)
    return text


def _short_exc(exc: BaseException) -> str:
    name = exc.__class__.__name__
    msg = _redact(str(exc)).strip()
    if len(msg) > 240:
        msg = msg[:240] + "..."
    return "%s: %s" % (name, msg) if msg else name


def _human_size(size: Any) -> str:
    try:
        value = float(size)
    except (TypeError, ValueError):
        return "0 B"
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return ("%d %s" % (value, unit)) if unit == "B" else ("%.1f %s" % (value, unit))
        value /= 1024.0
    return "%.1f GB" % value


def _sanitize(name: str) -> str:
    return re.sub(r"[^0-9A-Za-z_.-]+", "_", str(name)).strip("._")[:48] or "sub"


#: 能离线判断的域名类规则。
_HOST_RULE_KINDS = ("DOMAIN", "DOMAIN-SUFFIX", "DOMAIN-KEYWORD", "DOMAIN-REGEX")
#: 需要 IP/GEO 数据或规则集才能判断的规则，本地只能回答“不确定”。
_OPAQUE_RULE_KINDS = ("IP-CIDR", "IP-CIDR6", "IP-SUFFIX", "GEOIP", "GEOSITE",
                      "SRC-IP-CIDR", "SRC-PORT", "DST-PORT", "NETWORK", "RULE-SET",
                      "PROCESS-NAME", "PROCESS-PATH", "PROCESS-NAME-REGEX", "AND", "OR", "NOT")


def match_rule_target(host: str, rules: Any, mode: str = "rule") -> Tuple[str, str]:
    """按 Clash 规则表推算 host 的出口目标，返回 ``(target, rule_text)``。

    * 命中 DOMAIN / DOMAIN-SUFFIX / DOMAIN-KEYWORD / DOMAIN-REGEX 或 MATCH/FINAL
      时返回对应的目标（DIRECT、REJECT、策略组名或 GLOBAL）；
    * 遇到需要 IP/GEO/规则集才能判断的规则、且前面的规则都没命中时，返回
      ``("UNKNOWN", 规则原文)``——本地无法得知 IP-CIDR 是否命中；
    * 一条规则都没命中时返回 ``("", "")``。
    """
    name = str(host or "").strip().lower().rstrip(".")
    mode = str(mode or "rule").strip().lower()
    if mode == "direct":
        return "DIRECT", "mode:direct"
    if mode == "global":
        return "GLOBAL", "mode:global"
    if not name:
        return "", ""
    for raw in rules or []:
        text = str(raw or "").strip()
        if not text or text.startswith("#"):
            continue
        parts = [item.strip() for item in text.split(",")]
        kind = parts[0].upper()
        if kind in ("MATCH", "FINAL"):
            return (parts[1] if len(parts) > 1 and parts[1] else "DIRECT"), text
        if kind in _OPAQUE_RULE_KINDS:
            return "UNKNOWN", text
        if kind not in _HOST_RULE_KINDS or len(parts) < 3:
            continue
        payload, target = parts[1].lower(), parts[2]
        if kind == "DOMAIN":
            hit = name == payload
        elif kind == "DOMAIN-SUFFIX":
            hit = name == payload or name.endswith("." + payload)
        elif kind == "DOMAIN-KEYWORD":
            hit = bool(payload) and payload in name
        else:  # DOMAIN-REGEX
            try:
                hit = re.search(parts[1], name, re.IGNORECASE) is not None
            except re.error:
                hit = False
        if hit:
            return target, text
    return "", ""


_CA_BUNDLE: Optional[str] = None
_CA_RESOLVED = False


def _ascii_path(value: Any) -> bool:
    try:
        return all(ord(ch) < 128 for ch in str(value))
    except Exception:  # noqa: BLE001
        return False


def ca_bundle() -> Optional[str]:
    """返回一个 libcurl 能打开的 CA 路径。

    Windows 版 libcurl 用 ANSI 路径打开 CAfile，项目路径含中文时
    （例如 F:\\其它\\...）会报 ``curl: (77) error adding trust anchors``。
    因此优先使用项目已有的 ASCII 公共证书，必要时把 certifi 复制到临时 ASCII 路径。
    """
    global _CA_BUNDLE, _CA_RESOLVED
    if _CA_RESOLVED:
        return _CA_BUNDLE
    _CA_RESOLVED = True
    env = os.environ.get("JM_VPN_CA_BUNDLE")
    candidates: List[str] = []
    if env:
        candidates.append(env)
    candidates.append(r"C:\Users\Public\jmcomic-ca\cacert.pem")
    try:
        import certifi  # noqa: WPS433
        candidates.append(str(certifi.where()))
    except Exception:  # noqa: BLE001
        pass
    for path in candidates:
        if path and _ascii_path(path) and Path(path).is_file():
            _CA_BUNDLE = path
            return _CA_BUNDLE
    # certifi 在中文路径下：复制到 TEMP / ProgramData 的 ASCII 路径。
    source = candidates[-1] if candidates else ""
    if source and Path(source).is_file():
        try:
            import shutil
            import tempfile
            for dest in (Path(tempfile.gettempdir()) / "jmcomic-vpn-cacert.pem",
                         Path(r"C:\ProgramData\JMComic") / "vpn-cacert.pem"):
                if not _ascii_path(dest):
                    continue
                try:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source, dest)
                except OSError:
                    continue
                _CA_BUNDLE = str(dest)
                return _CA_BUNDLE
        except Exception:  # noqa: BLE001
            pass
    return None


def http_get(url: str, *, timeout: float = 20.0, headers: Optional[Dict[str, str]] = None,
             stream: bool = False):
    """带 Chrome 指纹的 GET（本机 PowerShell/curl 的 schannel 不可用）。"""
    if http_requests is None:
        raise VpnError("缺少 curl_cffi 依赖，无法下载；请在 JMComic 的 .venv 中安装 curl_cffi")
    merged = {
        "Accept": "*/*",
        "Accept-Encoding": "identity",
        "User-Agent": UA,
    }
    if headers:
        merged.update(headers)
    kwargs: Dict[str, Any] = {
        "headers": merged,
        "timeout": timeout,
        "impersonate": "chrome",
        "stream": stream,
        "allow_redirects": True,
    }
    verify = ca_bundle()
    if verify:
        kwargs["verify"] = verify
    try:
        return http_requests.get(url, **kwargs)
    except Exception as exc:  # noqa: BLE001 - curl_cffi 异常类型较杂
        host = urllib.parse.urlsplit(url).hostname or "?"
        raise VpnError("请求 %s 失败：%s" % (host, _short_exc(exc))) from exc


def http_text(url: str, *, timeout: float = 20.0, headers: Optional[Dict[str, str]] = None) -> str:
    resp = http_get(url, timeout=timeout, headers=headers)
    try:
        return (resp.content or b"").decode("utf-8", "replace")
    finally:
        try:
            resp.close()
        except Exception:  # noqa: BLE001
            pass


# 订阅下载：慢但仍在传的链接不能被总时限掐断。
# 注意 curl_cffi 的语义差异（requests/utils.py 的 timeout 分支）：
#   stream=False + timeout=T  -> CURLOPT_TIMEOUT_MS = T（整次传输总时限，慢订阅必被 curl 28 杀）；
#   stream=True  + timeout=(c, r) -> CONNECTTIMEOUT_MS = c，LOW_SPEED_LIMIT=1、LOW_SPEED_TIME=ceil(c+r)
#                                   （只按「持续低速」判定失败，没有总时限）。
# 机场面板常在高峰期限速/抖动，30 KB/s 传 200 KB 就要 7 秒以上，旧实现必然失败。
SUB_CONNECT_TIMEOUT = 10.0   # 建连上限（秒）
SUB_STALL_TIMEOUT = 30.0     # 连续无数据多久算断流；curl 实际窗口是 10+30 秒
SUB_DEADLINE = 300.0         # 整次订阅下载的兜底上限，防止 1 B/s 的假活跃链接挂死
SUB_MAX_BYTES = 32 * 1024 * 1024
SUB_ATTEMPTS = 3
SUB_RETRY_BACKOFF = (2.0, 5.0)  # 第 2 次、第 3 次尝试前的等待（秒）
SUB_BACKUP_KEEP = 3           # 订阅历史备份保留份数
# 指纹轮换：机场面板的 Cloudflare 规则对某些 TLS 指纹更宽松，换一个再试往往就过了。
IMPERSONATE_ROTATION = ("chrome", "safari17_0", "edge101")

# wintun.dll（TUN 模式必需）：官方站优先，GitHub release 兜底。
WINTUN_URLS = (
    "https://www.wintun.net/builds/wintun-0.14.1.zip",
    "https://github.com/WireGuard/wintun/releases/download/0.14.1/wintun-0.14.1.zip",
)
WINTUN_MAX_BYTES = 8 * 1024 * 1024
TRACE_URL = "https://cloudflare.com/cdn-cgi/trace"


def http_get_streamed(url: str, *, connect_timeout: float = SUB_CONNECT_TIMEOUT,
                      stall_timeout: float = SUB_STALL_TIMEOUT,
                      deadline: float = SUB_DEADLINE, max_bytes: int = SUB_MAX_BYTES,
                      headers: Optional[Dict[str, str]] = None,
                      progress: Optional[Callable[[int, int], None]] = None,
                      impersonate: str = "chrome", proxy: str = "",
                      allow_partial: bool = False,
                      early_probe: Optional[Callable[[bytes], bool]] = None
                      ) -> Tuple[int, Dict[str, str], bytes]:
    """流式 GET，返回 ``(status, headers, body)``。

    与 http_get 的区别：不把 timeout 当总时限，慢速但持续的传输可以完成；
    progress(已接收字节, content-length 或 0) 用于回报进度。

    allow_partial=True 时，已收到数据后断流不抛异常，而是把现有字节返回——
    有些面板（例如 pqjc）把响应发完就挂住连接、不发 EOF，只靠超时无法判断
    「已经收全了」，交给调用方按内容格式校验更可靠。
    """
    if http_requests is None:
        raise VpnError("缺少 curl_cffi 依赖，无法下载；请在 JMComic 的 .venv 中安装 curl_cffi")
    merged = {
        "Accept": "*/*",
        "Accept-Encoding": "identity",
        "User-Agent": UA,
    }
    if headers:
        merged.update(headers)
    kwargs: Dict[str, Any] = {
        "headers": merged,
        "timeout": (float(connect_timeout), float(stall_timeout)),
        "impersonate": impersonate or "chrome",
        "stream": True,
        "allow_redirects": True,
    }
    if proxy:
        kwargs["proxies"] = {"http": proxy, "https": proxy}
    verify = ca_bundle()
    if verify:
        kwargs["verify"] = verify
    host = urllib.parse.urlsplit(url).hostname or "?"
    try:
        resp = http_requests.get(url, **kwargs)
    except Exception as exc:  # noqa: BLE001 - curl_cffi 异常类型较杂
        raise VpnError("连接 %s 失败：%s" % (host, _short_exc(exc))) from exc
    status = int(getattr(resp, "status_code", 0) or 0)
    rheaders: Dict[str, str] = {}
    try:
        for key, value in dict(getattr(resp, "headers", {}) or {}).items():
            rheaders[str(key).lower()] = str(value)
    except Exception:  # noqa: BLE001
        rheaders = {}
    try:
        total = int(rheaders.get("content-length") or 0)
    except (TypeError, ValueError):
        total = 0
    body = bytearray()
    started = time.monotonic()
    last_emit = 0.0
    try:
        # 不传 chunk_size：curl_cffi 无法按大小切片，传了只会告警
        for chunk in resp.iter_content():
            if not chunk:
                continue
            body += chunk
            now = time.monotonic()
            if len(body) > max_bytes:
                raise VpnError("订阅内容超过 %s 上限，已停止下载" % _human_size(max_bytes))
            if progress and now - last_emit >= 0.5:
                last_emit = now
                try:
                    progress(len(body), total)
                except Exception:  # noqa: BLE001
                    pass
            if now - started > deadline:
                raise VpnError("下载 %s 超过 %d 秒仍未结束（已接收 %s）"
                               % (host, int(deadline), _human_size(len(body))))
            if early_probe is not None:
                try:
                    if early_probe(bytes(body[:65536])):
                        break
                except Exception:  # noqa: BLE001
                    pass
    except VpnError as exc:
        # 只有「断流/超时」才接受半截内容；超过大小上限之类的拒绝必须照常抛。
        if allow_partial and body and "上限" not in str(exc):
            return status, rheaders, bytes(body)
        raise
    except Exception as exc:  # noqa: BLE001
        detail = _short_exc(exc)
        if allow_partial and body:
            return status, rheaders, bytes(body)
        if _looks_timeout(detail):
            raise VpnError("下载 %s 超时：%d 秒内没有收到新数据（已接收 %s）。"
                           "线路可能被限速或阻断，也可能是面板正在维护。"
                           % (host, int(connect_timeout + stall_timeout),
                              _human_size(len(body)))) from exc
        raise VpnError("下载 %s 中断：%s（已接收 %s）"
                       % (host, detail, _human_size(len(body)))) from exc
    finally:
        try:
            resp.close()
        except Exception:  # noqa: BLE001
            pass
    if progress:
        try:
            progress(len(body), total)
        except Exception:  # noqa: BLE001
            pass
    return status, rheaders, bytes(body)


_CF_CHALLENGE_MARKS = (b"just a moment", b"__cf_chl", b"cf-chl", b"challenge-platform")


def _looks_timeout(detail: str) -> bool:
    text = str(detail or "").lower()
    return ("timed out" in text or "too slow" in text or "timeout" in text
            or "curl: (28)" in text or "(28)" in text)


def _looks_html(raw: bytes, headers: Dict[str, str]) -> bool:
    ctype = str(headers.get("content-type") or "").lower()
    head = (raw or b"")[:512].lower()
    return ("html" in ctype and b"<html" in head) or head.lstrip().startswith((b"<!doctype", b"<html"))


def _is_cf_challenge(raw: bytes, headers: Dict[str, str]) -> bool:
    if str(headers.get("cf-mitigated") or "").lower() == "challenge":
        return True
    if "cf-chl" in str(headers.get("set-cookie") or "").lower():
        return True
    head = (raw or b"")[:8192].lower()
    return any(mark in head for mark in _CF_CHALLENGE_MARKS)


# 面板会按 User-Agent 决定导出格式：mihomo/clash.meta 这类新 UA 常被当作
# 「未知客户端」而回 base64 的节点列表，Clash Verge 的 UA 才会给 Clash YAML。
SUB_ALT_UA = "clash-verge/v2.0.3"
_NODE_SCHEMES = ("vless://", "vmess://", "trojan://", "ss://", "ssr://",
                 "hysteria://", "hysteria2://", "hy2://", "tuic://")
_YAML_MARKS = (b"proxies:", b"proxy-groups:", b"proxy-providers:",
               b"mixed-port:", b"rules:")


def _node_list_scheme(raw: bytes) -> str:
    """是「节点链接列表」而不是 Clash 配置时返回命中的协议，否则返回空串。"""
    if not raw:
        return ""
    head = bytes(raw[:65536])
    if any(mark in head[:4096] for mark in _YAML_MARKS):
        return ""
    probe = head.lstrip().lower()
    for scheme in _NODE_SCHEMES:
        if probe.startswith(scheme.encode("ascii")):
            return scheme
    # 面板默认导出 base64(节点列表)，解一次再看
    try:
        decoded = base64.b64decode(head, validate=False)
    except (binascii.Error, ValueError):
        return ""
    if any(mark in decoded[:4096] for mark in _YAML_MARKS):
        return ""
    probe = decoded.lstrip()[:4096].lower()
    for scheme in _NODE_SCHEMES:
        if probe.startswith(scheme.encode("ascii")):
            return scheme
    return ""


def _subscription_complete(raw: bytes) -> bool:
    """收到的字节是否已经是一份「能解析的 Clash 配置」。

    面板经常把响应发完就不发 EOF，只能靠格式本身判断收全没有：YAML 能
    safe_load 成 dict 且带 proxies/proxy-providers/rules 才算完整，否则视为
    被截断（半截 YAML 会解析失败），交给上层重试。
    """
    if not raw:
        return False
    try:
        text = decode_subscription(raw)
    except VpnError:
        return False
    if yaml is None:  # 极端环境没有 yaml，退化成文本启发式
        stripped = text.rstrip()
        return bool(stripped) and "proxies" in stripped[:4096]
    try:
        data = yaml.safe_load(text)
    except Exception:  # noqa: BLE001 - yaml 抛的异常种类很多
        return False
    if not isinstance(data, dict):
        return False
    return any(key in data for key in ("proxies", "proxy-providers", "rules"))


def _with_flag_clash(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    if any(str(key).lower() == "flag" for key, _value in query):
        return url
    query.append(("flag", "clash"))
    return urllib.parse.urlunsplit((
        parts.scheme, parts.netloc, parts.path,
        urllib.parse.urlencode(query), parts.fragment))


def _negotiate_clash(url: str, headers: Dict[str, str], *,
                     connect_timeout: float, stall_timeout: float,
                     deadline: float, max_bytes: int,
                     progress: Optional[Callable[[int, int], None]]) -> bytes:
    """拿到节点列表时，补 flag=clash / 换成 Clash Verge UA 再要一次 YAML。"""
    variants = [
        (_with_flag_clash(url), dict(headers, **{"User-Agent": SUB_ALT_UA})),
        (_with_flag_clash(url), dict(headers, **{"User-Agent": "ClashforWindows/0.20.39"})),
        (_with_flag_clash(url), dict(headers)),
    ]
    seen = set()
    for target_url, target_headers in variants:
        key = (target_url, str(target_headers.get("User-Agent") or ""))
        if key in seen:
            continue
        seen.add(key)
        try:
            status, rheaders, raw = http_get_streamed(
                target_url, connect_timeout=connect_timeout,
                stall_timeout=stall_timeout, deadline=deadline,
                max_bytes=max_bytes, headers=target_headers, progress=progress,
                allow_partial=True)
        except VpnError:
            continue
        if status >= 400 or not raw or _is_cf_challenge(raw, rheaders):
            continue
        if _looks_html(raw, rheaders) or _node_list_scheme(raw):
            continue
        if not _subscription_complete(raw):
            continue
        return raw
    return b""


def fetch_subscription(url: str, *, headers: Optional[Dict[str, str]] = None,
                       attempts: int = SUB_ATTEMPTS,
                       progress: Optional[Callable[[int, int], None]] = None,
                       notify: Optional[Callable[[str, str], None]] = None,
                       connect_timeout: float = SUB_CONNECT_TIMEOUT,
                       stall_timeout: float = SUB_STALL_TIMEOUT,
                       deadline: float = SUB_DEADLINE, max_bytes: int = SUB_MAX_BYTES,
                       sleep: Callable[[float], None] = time.sleep) -> bytes:
    """下载订阅原文：流式 + 重试，把超时/验证页/HTML 翻译成可操作的中文错误。"""
    request_headers = {"Accept": "text/plain, */*", "User-Agent": UA}
    if headers:
        request_headers.update(headers)
    host = urllib.parse.urlsplit(url).hostname or "?"
    last_error = ""
    challenge_msg = ("订阅地址被 Cloudflare 人机验证拦截（返回 Just a moment 页面）。"
                     "请先用浏览器打开该链接完成验证；若浏览器能下载，就把订阅内容保存为 "
                     ".yaml 文件，再在这里填入本机文件路径，或直接点「粘贴订阅内容」。")
    total_attempts = max(1, int(attempts))
    challenges = 0
    negotiated = False
    partial_seen = False
    for index in range(total_attempts):
        if index:
            sleep(SUB_RETRY_BACKOFF[min(index - 1, len(SUB_RETRY_BACKOFF) - 1)])
            if notify:
                notify("第 %d/%d 次重试：%s" % (index + 1, total_attempts, last_error), host)
        target = IMPERSONATE_ROTATION[min(index, len(IMPERSONATE_ROTATION) - 1)]
        try:
            status, rheaders, raw = http_get_streamed(
                url, connect_timeout=connect_timeout, stall_timeout=stall_timeout,
                deadline=deadline, max_bytes=max_bytes, headers=request_headers,
                progress=progress, impersonate=target, allow_partial=True,
                # 一看到 base64 节点列表就提前收手，别为等 EOF 白熬 40 秒
                early_probe=lambda blob: bool(_node_list_scheme(blob)))
        except VpnError as exc:
            last_error = str(exc)
            continue
        if status >= 400 or _is_cf_challenge(raw, rheaders):
            if _is_cf_challenge(raw, rheaders):
                challenges += 1
                last_error = "HTTP %s 返回了 Cloudflare 验证页" % status
                continue
            if status in (401, 403, 404):
                raise VpnError("订阅请求失败：HTTP %s（链接可能已过期、token 无效，"
                               "或需要机场要求的 UA/flag 参数）" % status)
            if status == 429 or status >= 500:
                last_error = "订阅请求失败：HTTP %s（服务端暂时不可用，已重试 %d 次）" % (status, total_attempts)
                continue
            raise VpnError("订阅请求失败：HTTP %s" % status)
        if not raw:
            last_error = "订阅返回空内容（HTTP %s，0 字节）" % status
            continue
        if _looks_html(raw, rheaders):
            raise VpnError("订阅返回了 HTML 页面而不是 Clash 配置，请确认链接指向订阅导出接口")
        scheme = _node_list_scheme(raw)
        if scheme and not negotiated:
            negotiated = True
            alt = _negotiate_clash(
                url, request_headers, connect_timeout=connect_timeout,
                stall_timeout=stall_timeout, deadline=deadline,
                max_bytes=max_bytes, progress=progress)
            if alt:
                return alt
            last_error = ("订阅返回的是 %s 节点列表而不是 Clash 配置（已尝试追加 "
                          "flag=clash 与 Clash Verge UA）：请在订阅链接后加 ?flag=clash 再导入"
                          % scheme.rstrip(":"))
            continue
        if _subscription_complete(raw):
            return raw
        # 内容不完整（面板发完不发 EOF，常见于半截 YAML）：重试，最后一次
        # 再补一次 flag=clash，拿完整导出。
        partial_seen = True
        last_error = ("订阅内容不完整：已接收 %s，但 YAML 解析失败（疑似面板提前断开）"
                      % _human_size(len(raw)))
    if not negotiated and partial_seen:
        alt = _negotiate_clash(
            url, request_headers, connect_timeout=connect_timeout,
            stall_timeout=stall_timeout, deadline=deadline,
            max_bytes=max_bytes, progress=progress)
        if alt:
            return alt
    if challenges and challenges >= total_attempts:
        raise VpnError(challenge_msg)
    message = last_error or ("下载 %s 失败" % host)
    if "不完整" in message:
        message += "。可以稍后重试，或在订阅链接后加 ?flag=clash 再导入"
    if total_attempts > 1:
        message = "已尝试 %d 次：%s" % (total_attempts, message)
    raise VpnError(message)


def probe_url(url: str, timeout: float = 7.0) -> Optional[Tuple[int, str]]:
    """Range 探测直链：返回 (总字节数, content-type)；失败返回 None。"""
    try:
        resp = http_get(url, timeout=timeout, headers={"Range": "bytes=0-0"})
    except Exception:  # noqa: BLE001
        return None
    try:
        status = int(getattr(resp, "status_code", 0) or 0)
        ctype = str((getattr(resp, "headers", {}) or {}).get("content-type", "") or "")
        total = 0
        crange = str((getattr(resp, "headers", {}) or {}).get("content-range", "") or "")
        if status == 206 and "/" in crange:
            try:
                total = int(crange.rsplit("/", 1)[-1].strip())
            except ValueError:
                total = 0
        elif status == 200:
            try:
                total = int((getattr(resp, "headers", {}) or {}).get("content-length") or 0)
            except (TypeError, ValueError):
                total = 0
        if status not in (200, 206) or total <= 0:
            return None
        return total, ctype
    finally:
        try:
            resp.close()
        except Exception:  # noqa: BLE001
            pass


def decode_subscription(content: Any) -> str:
    """订阅内容解码：支持明文 YAML、Base64、以及前面带说明行的 Base64。"""
    if isinstance(content, bytes):
        raw = content
    else:
        raw = str(content or "").encode("utf-8")
    text = raw.decode("utf-8-sig", "replace")
    stripped = text.strip()
    if not stripped:
        raise VpnError("订阅内容为空")
    # 明文 YAML 直接返回
    if re.search(r"(?m)^\s*(proxies|proxy-groups|proxy-providers|mixed-port|port)\s*:", stripped):
        return text
    # 去掉空行和说明行后尝试 Base64
    compact = "".join(line.strip() for line in stripped.splitlines()
                      if line.strip() and not line.strip().startswith(("#", "//", ";")))
    compact = re.sub(r"\s+", "", compact)
    padded = compact + "=" * (-len(compact) % 4)
    for candidate in (padded, compact):
        try:
            decoded = base64.b64decode(candidate, validate=False)
        except (binascii.Error, ValueError):
            continue
        try:
            out = decoded.decode("utf-8-sig")
        except UnicodeDecodeError:
            try:
                out = decoded.decode("gb18030")
            except UnicodeDecodeError:
                continue
        if re.search(r"(?m)^\s*(proxies|proxy-groups|proxy-providers|mixed-port|port)\s*:", out):
            return out
    raise VpnError("无法识别订阅格式（既不是 Clash YAML，也不是有效的 Base64）。"
                   "如果机场按客户端 UA 导出节点列表，请在订阅链接后加 ?flag=clash 再试")


def _semver_key(text: str) -> Tuple[int, int, int]:
    match = re.search(r"v?(\d+)\.(\d+)\.(\d+)", str(text or ""))
    if not match:
        return (0, 0, 0)
    return tuple(int(x) for x in match.groups())  # type: ignore[return-value]


def latest_from_atom(text: str) -> str:
    """从 releases.atom 提取最大稳定 semver（首条可能是 Prerelease-Alpha）。"""
    tags = re.findall(r"/releases/tag/(v\d+\.\d+\.\d+)", str(text or ""))
    tags += re.findall(r"<title>\s*(v\d+\.\d+\.\d+)\s*</title>", str(text or ""))
    tags = [t for t in tags if re.match(r"^v\d+\.\d+\.\d+$", t)]
    if not tags:
        return ""
    return max(sorted(set(tags)), key=_semver_key)


def mirror_urls(url: str, mirror: str = "auto") -> List[Tuple[str, str]]:
    """把 GitHub URL 展开为 [(镜像名, 实际URL)]，保持优先级。"""
    mirror = str(mirror or "auto").strip()
    out: List[Tuple[str, str]] = []
    if mirror in ("", "auto"):
        for name, base in MIRRORS:
            out.append((name, base + url))
        out.append(("direct", url))
    elif mirror == "direct":
        out.append(("direct", url))
    elif "{" in mirror:
        out.append(("custom", mirror.replace("{url}", url)))
    elif mirror.startswith(("http://", "https://")):
        out.append(("custom", mirror.rstrip("/") + "/" + url))
    else:
        raise VpnError("镜像设置无效：%s" % mirror)
    seen = set()
    unique: List[Tuple[str, str]] = []
    for name, item in out:
        if item not in seen:
            seen.add(item)
            unique.append((name, item))
    return unique


def pick_default_group(cfg: Dict[str, Any]) -> str:
    groups = cfg.get("proxy-groups") or []
    if isinstance(groups, list) and groups:
        for group in groups:
            if isinstance(group, dict) and group.get("name") == "PROXY":
                return "PROXY"
        first = groups[0]
        if isinstance(first, dict) and first.get("name"):
            return str(first["name"])
    return "DIRECT"


def merge_config(sub: Dict[str, Any], *, port: int, controller_port: int, secret: str,
                 mode: str = "rule", tun: bool = False, dns_port: int = 1053) -> Dict[str, Any]:
    """把机场订阅合并成本地 mihomo 配置（纯函数，便于测试）。"""
    if not isinstance(sub, dict):
        raise VpnError("订阅不是 YAML 字典")
    cfg = copy.deepcopy(sub)
    proxies = cfg.get("proxies")
    if proxies is None:
        proxies = []
    if not isinstance(proxies, list):
        raise VpnError("订阅的 proxies 字段不是列表")
    cfg["proxies"] = proxies

    groups = cfg.get("proxy-groups")
    if groups is None:
        groups = []
    if not isinstance(groups, list):
        raise VpnError("订阅的 proxy-groups 字段不是列表")
    if not groups:
        providers = cfg.get("proxy-providers")
        provider_names = list(providers.keys()) if isinstance(providers, dict) else []
        names = [p.get("name") for p in proxies
                 if isinstance(p, dict) and p.get("name") and p.get("name") not in ("DIRECT", "REJECT", "GLOBAL")]
        group: Dict[str, Any] = {"name": "PROXY", "type": "select"}
        if names:
            group["proxies"] = names
        elif not provider_names:
            group["proxies"] = ["DIRECT"]
        if provider_names:
            # mihomo 的策略组通过 use 引用 provider，不能把 provider 名写进 proxies。
            group["use"] = provider_names
        groups = [group]
    cfg["proxy-groups"] = groups

    # 本地固定入口：DNS 入口会随机绑定 127.0.0.1:0，外部只需 mixed-port。
    for key in ("port", "socks-port", "redir-port", "tproxy-port"):
        cfg[key] = 0
    cfg["mixed-port"] = int(port)
    cfg["allow-lan"] = False

    cfg["mode"] = mode if mode in ("rule", "global", "direct") else "rule"
    cfg["log-level"] = "info"

    for key in ("external-controller", "external-controller-tls",
                "external-controller-unix", "external-controller-pipe"):
        cfg.pop(key, None)
    cfg["external-controller"] = "127.0.0.1:%d" % int(controller_port)
    cfg["secret"] = str(secret)

    profile = cfg.get("profile")
    if not isinstance(profile, dict):
        profile = {}
    profile["store-selected"] = True
    profile["store-fake-ip"] = True
    cfg["profile"] = profile

    dns = cfg.get("dns")
    if not isinstance(dns, dict):
        dns = {}
    for key, value in DEFAULT_DNS.items():
        if key not in dns or dns.get(key) in (None, "", []):
            dns[key] = copy.deepcopy(value)
    dns["enable"] = True
    # 非 TUN 时不要占用 53 端口（Windows 普通用户无权限），TUN 下必须监听 53 供 dns-hijack 使用。
    dns["listen"] = "0.0.0.0:53" if tun else "127.0.0.1:%d" % int(dns_port)
    cfg["dns"] = dns

    cfg.setdefault("ipv6", False)
    cfg["geodata-mode"] = bool(cfg.get("geodata-mode", False))
    cfg["geo-auto-update"] = False
    geox = cfg.get("geox-url")
    if not isinstance(geox, dict):
        geox = {}
    for key, value in GEOX_URL.items():
        current = str(geox.get(key) or "")
        if not current or "github.com" in current:
            geox[key] = value
    cfg["geox-url"] = geox

    tun_cfg = cfg.get("tun")
    if not isinstance(tun_cfg, dict):
        tun_cfg = {}
    tun_cfg["enable"] = bool(tun)
    if tun:
        tun_cfg.setdefault("stack", "mixed")
        tun_cfg.setdefault("auto-route", True)
        tun_cfg.setdefault("auto-detect-interface", True)
        tun_cfg.setdefault("dns-hijack", ["any:53"])
    cfg["tun"] = tun_cfg

    default_group = pick_default_group(cfg)
    rules = cfg.get("rules")
    if not isinstance(rules, list):
        rules = []
    text_rules = [str(r) for r in rules]
    if not text_rules:
        # 不依赖 GEOIP 数据库，避免首次启动为了默认规则额外下载 4~8MB geo 数据；
        # 机场订阅自带规则（含 GEOIP/GEOSITE）时才按需下载。
        rules = [
            "IP-CIDR,127.0.0.0/8,DIRECT,no-resolve",
            "IP-CIDR,10.0.0.0/8,DIRECT,no-resolve",
            "IP-CIDR,172.16.0.0/12,DIRECT,no-resolve",
            "IP-CIDR,192.168.0.0/16,DIRECT,no-resolve",
            "IP-CIDR,169.254.0.0/16,DIRECT,no-resolve",
            "MATCH,%s" % default_group,
        ]
    elif not any(r.strip().upper().startswith("MATCH") for r in text_rules):
        rules = list(rules) + ["MATCH,%s" % default_group]
    cfg["rules"] = rules
    return cfg


def config_summary(cfg: Dict[str, Any]) -> Dict[str, Any]:
    providers = cfg.get("proxy-providers")
    return {
        "proxies": len(cfg.get("proxies") or []),
        "providers": len(providers) if isinstance(providers, dict) else 0,
        "groups": len(cfg.get("proxy-groups") or []),
        "rules": len(cfg.get("rules") or []),
        "mode": cfg.get("mode", ""),
        "mixed_port": cfg.get("mixed-port", 0),
    }


# ---------------------------------------------------------------------------
# Windows 进程 / 注册表
# ---------------------------------------------------------------------------

_KERNEL32 = None
_KERNEL32_LOCK = threading.Lock()


def _kernel32():
    global _KERNEL32
    if _KERNEL32 is not None:
        return _KERNEL32
    with _KERNEL32_LOCK:
        if _KERNEL32 is not None:
            return _KERNEL32
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.GetExitCodeProcess.restype = wintypes.BOOL
        k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                                   wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k32.TerminateProcess.restype = wintypes.BOOL
        _KERNEL32 = k32
        return k32


def is_admin() -> bool:
    if not IS_WINDOWS:
        return False
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


def pid_alive(pid: int, exe: Optional[str] = None) -> bool:
    if not IS_WINDOWS or not pid or int(pid) <= 0:
        return False
    k32 = _kernel32()
    handle = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        import ctypes
        code = ctypes.c_ulong(0)
        if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        if code.value != 259:  # STILL_ACTIVE
            return False
        if exe:
            buf = ctypes.create_unicode_buffer(32768)
            size = ctypes.c_ulong(len(buf))
            if k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                actual = os.path.normcase(os.path.abspath(buf.value))
                wanted = os.path.normcase(os.path.abspath(str(exe)))
                if actual != wanted:
                    return False
        return True
    finally:
        k32.CloseHandle(handle)


def kill_pid(pid: int) -> None:
    if not pid:
        return
    if IS_WINDOWS:
        try:
            subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"],
                           capture_output=True, timeout=10,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception:  # noqa: BLE001
            pass
        if pid_alive(pid):
            try:
                import ctypes
                k32 = _kernel32()
                handle = k32.OpenProcess(0x0001, False, int(pid))  # PROCESS_TERMINATE
                if handle:
                    k32.TerminateProcess(handle, 1)
                    k32.CloseHandle(handle)
            except Exception:  # noqa: BLE001
                pass
        return
    try:
        os.kill(int(pid), 15)  # type: ignore[attr-defined]
    except OSError:
        pass


def read_system_proxy() -> Dict[str, Any]:
    """读取当前用户 Internet Settings 的代理状态。"""
    if not IS_WINDOWS:
        return {"enabled": False, "server": "", "override": "", "error": "仅支持 Windows"}
    try:
        import winreg
        path = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_READ) as key:
            try:
                enabled = int(winreg.QueryValueEx(key, "ProxyEnable")[0]) != 0
            except OSError:
                enabled = False
            try:
                server = str(winreg.QueryValueEx(key, "ProxyServer")[0] or "")
            except OSError:
                server = ""
            try:
                override = str(winreg.QueryValueEx(key, "ProxyOverride")[0] or "")
            except OSError:
                override = ""
        return {"enabled": enabled, "server": server, "override": override, "error": ""}
    except Exception as exc:  # noqa: BLE001
        return {"enabled": False, "server": "", "override": "", "error": _short_exc(exc)}


def write_system_proxy(enabled: bool, server: str = "", override: Optional[str] = None) -> None:
    if not IS_WINDOWS:
        raise VpnError("系统代理设置仅支持 Windows")
    try:
        import winreg
        path = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, "ProxyEnable", 0, winreg.REG_DWORD, 1 if enabled else 0)
            if server:
                winreg.SetValueEx(key, "ProxyServer", 0, winreg.REG_SZ, str(server))
            elif not enabled:
                # 关闭时保留原 ProxyServer，避免破坏用户已有的代理配置。
                pass
            if override is not None:
                winreg.SetValueEx(key, "ProxyOverride", 0, winreg.REG_SZ, str(override))
        refresh_internet_settings()
    except VpnError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise VpnError("写入系统代理失败：%s" % _short_exc(exc)) from exc


def refresh_internet_settings() -> None:
    if not IS_WINDOWS:
        return
    try:
        import ctypes
        inet = ctypes.WinDLL("wininet", use_last_error=True)
        inet.InternetSetOptionW(None, 39, None, 0)  # INTERNET_OPTION_SETTINGS_CHANGED
        inet.InternetSetOptionW(None, 37, None, 0)  # INTERNET_OPTION_REFRESH
    except Exception:  # noqa: BLE001
        pass


def is_same_proxy(server: str, port: int) -> bool:
    value = str(server or "").lower().replace("http://", "")
    for host in ("127.0.0.1", "localhost"):
        if ("%s:%s" % (host, port)) in value:
            return True
    return False


# ---------------------------------------------------------------------------
# VPN 管理器
# ---------------------------------------------------------------------------

class VpnManager:
    def __init__(self, root: Any, events=None, logger: Optional[logging.Logger] = None,
                 owner: str = "hud") -> None:
        self.root = Path(root).resolve()
        self.owner = owner
        self.events = events
        self.log = logger or logging.getLogger("jmhud.vpn")
        self.state_dir = self.root / ".hud" / "vpn"
        self.work_dir = self.state_dir / "runtime"
        self.download_dir = self.state_dir / "downloads"
        self.bin_dir = self.root / "bin"
        self.settings_path = self.state_dir / "settings.json"
        self.sub_path = self.state_dir / "subscription.yaml"
        self.config_path = self.work_dir / "config.yaml"
        self.run_path = self.state_dir / "run.json"
        self.log_path = self.state_dir / "mihomo.log"

        for directory in (self.state_dir, self.work_dir, self.download_dir, self.bin_dir):
            directory.mkdir(parents=True, exist_ok=True)

        self._op_lock = threading.RLock()
        self._data_lock = threading.RLock()
        self._cache_lock = threading.RLock()
        self._settings_mtime = 0.0
        self._settings: Dict[str, Any] = dict(self._defaults())
        self._load_settings()
        self._ensure_secret()

        self._proc: Optional[subprocess.Popen] = None
        self._log_fh = None
        self._active: Optional[Dict[str, Any]] = None
        self._starting: Optional[Dict[str, Any]] = None
        self._monitor_stop = threading.Event()
        self._monitor_thread: Optional[threading.Thread] = None
        self._busy: Optional[str] = None
        self._progress: Optional[Dict[str, Any]] = None

        self._version_cache = ""
        self._sub_cache: Optional[Dict[str, Any]] = None
        self._live_cache: Optional[Dict[str, Any]] = None
        self._delays: Dict[str, int] = {}
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self._shutdown_done = False
        self._closing = False
        self._restart_lock = threading.Lock()
        self._restart_times: List[float] = []
        self._restart_thread: Optional[threading.Thread] = None
        self.progress_handler: Optional[Callable[..., None]] = None

    # -- 设置 ---------------------------------------------------------------
    @staticmethod
    def _defaults() -> Dict[str, Any]:
        return {
            "port": 7890,
            "controller_port": 9090,
            "secret": "",
            "mirror": "auto",
            "mode": "rule",
            "tun": False,
            "system_proxy": True,
            "auto_start": False,
            "stop_on_exit": True,
            "sub_url": "",
            "sub_name": "",
            "sub_updated_at": "",
            "sub_updated_ts": 0,
            "sub_auto_update_hours": 24,
            "auto_restart": True,
            "autostart": False,
            "resume_on_start": True,
            "resume_pending": False,
            "last_selection": {},
            "kernel_version": "",
            "installed_at": "",
            "proxy_owned": False,
            "proxy_backup": None,
            "proxy_server": "",
            "last_error": "",
        }

    @property
    def settings(self) -> Dict[str, Any]:
        return self._settings

    def _load_settings(self) -> None:
        with self._data_lock:
            raw = _read_json(self.settings_path)
            merged = self._defaults()
            if isinstance(raw, dict):
                merged.update(raw)
            try:
                merged["port"] = int(merged.get("port") or 7890)
                merged["controller_port"] = int(merged.get("controller_port") or 9090)
            except (TypeError, ValueError):
                merged["port"] = 7890
                merged["controller_port"] = 9090
            if not (1024 <= merged["port"] <= 65535):
                merged["port"] = 7890
            if not (1024 <= merged["controller_port"] <= 65535):
                merged["controller_port"] = 9090
            if merged.get("mode") not in ("rule", "global", "direct"):
                merged["mode"] = "rule"
            for key in ("tun", "system_proxy", "auto_start", "auto_restart",
                        "autostart", "resume_on_start", "resume_pending",
                        "stop_on_exit", "proxy_owned"):
                merged[key] = bool(merged.get(key))
            try:
                merged["sub_auto_update_hours"] = max(
                    0, min(168, int(merged.get("sub_auto_update_hours") or 0)))
            except (TypeError, ValueError):
                merged["sub_auto_update_hours"] = 24
            try:
                merged["sub_updated_ts"] = max(0, int(merged.get("sub_updated_ts") or 0))
            except (TypeError, ValueError):
                merged["sub_updated_ts"] = 0
            selection = merged.get("last_selection")
            merged["last_selection"] = (
                {str(k): str(v) for k, v in selection.items()
                 if str(k or "").strip() and str(v or "").strip()}
                if isinstance(selection, dict) else {})
            if not isinstance(merged.get("proxy_backup"), dict):
                merged["proxy_backup"] = None
            self._settings = merged
            try:
                self._settings_mtime = self.settings_path.stat().st_mtime
            except OSError:
                self._settings_mtime = 0.0

    def _reload_settings_if_changed(self) -> None:
        try:
            mtime = self.settings_path.stat().st_mtime
        except OSError:
            mtime = 0.0
        if mtime and mtime != self._settings_mtime:
            self._load_settings()

    def _save_settings(self) -> None:
        with self._data_lock:
            data = json.dumps(self._settings, ensure_ascii=False, indent=2)
            _atomic_write_text(self.settings_path, data + "\n")
            try:
                self._settings_mtime = self.settings_path.stat().st_mtime
            except OSError:
                pass

    def _ensure_secret(self) -> None:
        if not self._settings.get("secret"):
            self._settings["secret"] = secrets.token_hex(16)
            self._save_settings()

    def _set_busy(self, name: Optional[str]) -> None:
        self._busy = name
        if not name:
            self._progress = None

    def _set_last_error(self, message: str) -> None:
        self._settings["last_error"] = _redact(str(message))[:2000]

    # -- 进度 / 事件 --------------------------------------------------------
    def _emit(self, kind: str, **data: Any) -> None:
        if not self.events:
            return
        try:
            self.events.push(kind, **data)
        except Exception:  # noqa: BLE001
            self.log.debug("VPN 事件推送失败", exc_info=True)

    def _progress_cb(self, stage: str, percent: float, message: str, **extra: Any) -> None:
        try:
            pct = max(0.0, min(100.0, float(percent)))
        except (TypeError, ValueError):
            pct = 0.0
        payload = {"stage": stage, "percent": round(pct, 1), "message": message}
        for key, value in extra.items():
            if isinstance(value, (int, float, str, bool)) or value is None:
                payload[key] = value
        self._progress = dict(payload)
        self._emit("vpn_progress", **payload)
        if self.progress_handler:
            try:
                self.progress_handler(payload)
            except Exception:  # noqa: BLE001
                pass

    # -- 内核定位 -----------------------------------------------------------
    @property
    def exe_path(self) -> Optional[Path]:
        for candidate in (self.bin_dir / "mihomo.exe", self.root / "mihomo.exe"):
            try:
                if candidate.is_file() and candidate.stat().st_size > 1_000_000:
                    return candidate
            except OSError:
                continue
        found = shutil.which("mihomo")
        if found:
            path = Path(found)
            if path.suffix.lower() != ".exe":
                alt = path.with_name(path.name + ".exe")
                if alt.is_file():
                    path = alt
            try:
                if path.is_file() and path.stat().st_size > 1_000_000:
                    return path
            except OSError:
                pass
        return None

    def installed(self) -> bool:
        return self.exe_path is not None

    @property
    def version(self) -> str:
        exe = self.exe_path
        if not exe:
            return ""
        if self._version_cache:
            return self._version_cache
        cached = str(self._settings.get("kernel_version") or "")
        if cached:
            self._version_cache = cached
            return cached
        ver = self._probe_version(exe)
        if ver:
            self._version_cache = ver
        return ver

    def _probe_version(self, exe: Path) -> str:
        try:
            proc = subprocess.run([str(exe), "-v"], capture_output=True, timeout=10,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            text = (proc.stdout or b"").decode("utf-8", "replace") + \
                   (proc.stderr or b"").decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            return ""
        match = re.search(r"v\d+\.\d+\.\d+", text)
        return match.group(0) if match else ""

    # -- 运行状态 -----------------------------------------------------------
    def _run_info(self) -> Optional[Dict[str, Any]]:
        raw = _read_json(self.run_path)
        if not isinstance(raw, dict):
            return None
        try:
            int(raw.get("pid") or 0)
            int(raw.get("port") or 0)
            int(raw.get("controller_port") or 0)
        except (TypeError, ValueError):
            return None
        return raw

    def _write_run(self, info: Dict[str, Any]) -> None:
        _atomic_write_text(self.run_path, json.dumps(info, ensure_ascii=False, indent=2) + "\n")

    def _remove_run(self) -> None:
        try:
            self.run_path.unlink()
        except OSError:
            pass

    def is_running(self) -> bool:
        info = self._starting or self._run_info()
        if info and pid_alive(int(info.get("pid") or 0), info.get("exe")):
            return True
        if self._proc is not None and self._proc.poll() is None:
            return True
        return False

    def _api(self, method: str, path: str, payload: Optional[Dict[str, Any]] = None,
             timeout: float = 3.0) -> Dict[str, Any]:
        info = self._starting or self._run_info()
        if not info:
            raise VpnError("mihomo 未运行")
        base = "http://127.0.0.1:%d" % int(info.get("controller_port") or 9090)
        url = base + path
        data = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(url, data=data, method=method)
        request.add_header("Authorization", "Bearer %s" % (info.get("secret") or ""))
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with self._opener.open(request, timeout=timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read().decode("utf-8", "replace")
                parsed = json.loads(body)
                message = str(parsed.get("message") or body)
            except Exception:  # noqa: BLE001
                message = str(exc)
            raise VpnError("控制台返回 %s：%s" % (exc.code, message[:300])) from exc
        except Exception as exc:  # noqa: BLE001
            raise VpnError("控制台不可达：%s" % _short_exc(exc)) from exc
        if not raw:
            return {}
        try:
            parsed = json.loads(raw.decode("utf-8", "replace"))
        except ValueError as exc:
            raise VpnError("控制台返回了非 JSON 数据") from exc
        if not isinstance(parsed, dict):
            return {"data": parsed}
        # Clash API 的 /proxies 返回 {"proxies": {...}}，这里统一解包。
        if path.split("?", 1)[0].rstrip("/") == "/proxies" and isinstance(parsed.get("proxies"), dict):
            return parsed["proxies"]
        return parsed

    def _live_state(self, info: Dict[str, Any]) -> Dict[str, Any]:
        now = time.time()
        with self._cache_lock:
            cache = self._live_cache
            if cache and cache.get("pid") == info.get("pid") and now - cache.get("ts", 0) < 2.0:
                return cache
        result = {"mode": "", "current": ""}
        try:
            configs = self._api("GET", "/configs", timeout=1.5)
            result["mode"] = str(configs.get("mode") or "")
        except VpnError:
            pass
        try:
            proxies = self._api("GET", "/proxies", timeout=1.5)
            if str(result.get("mode") or "").lower() == "global":
                # 全局模式实际出口是 GLOBAL 的当前节点，不是命名策略组的 now。
                item = proxies.get("GLOBAL") or {}
            else:
                group_name = ""
                try:
                    group_name = pick_default_group(self._read_sub_config())
                except Exception:  # noqa: BLE001
                    group_name = "PROXY"
                item = proxies.get(group_name) or proxies.get("GLOBAL") or {}
            if isinstance(item, dict):
                result["current"] = str(item.get("now") or "")
        except VpnError:
            pass
        payload = dict(result)
        payload.update({"pid": info.get("pid"), "ts": now})
        with self._cache_lock:
            self._live_cache = payload
        return payload

    # -- 订阅 ---------------------------------------------------------------
    def _read_sub_config(self) -> Dict[str, Any]:
        if yaml is None:
            raise VpnError("缺少 PyYAML 依赖")
        if not self.sub_path.is_file():
            raise VpnError("尚未设置订阅")
        try:
            raw = self.sub_path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise VpnError("读取订阅失败：%s" % _short_exc(exc)) from exc
        try:
            cfg = yaml.safe_load(raw)
        except yaml.YAMLError as exc:
            raise VpnError("订阅 YAML 解析失败：%s" % _short_exc(exc)) from exc
        if not isinstance(cfg, dict):
            raise VpnError("订阅内容不是 YAML 字典")
        return cfg

    def route_for(self, host: str) -> Dict[str, Any]:
        """推算某个域名在当前 VPN 状态下的实际出口。

        只读本地信息（运行状态、模式、订阅规则），不发网络请求，所以定时任务
        每次触发前都能安全调用。返回的 ``via`` 取 off/proxy/direct/reject/unknown。
        """
        name = str(host or "").strip().lower()
        result: Dict[str, Any] = {
            "host": name, "running": False, "mode": "", "via": "off",
            "target": "", "rule": "", "note": "",
        }
        if not self.is_running():
            result["note"] = "VPN 未运行，流量走系统默认路由"
            return result
        result["running"] = True
        mode = "rule"
        try:
            info = self._run_info() or {}
            live = self._live_state(info) if info else {}
            mode = str(live.get("mode") or self._settings.get("mode") or "rule").lower()
        except Exception:  # noqa: BLE001
            mode = str(self._settings.get("mode") or "rule").lower()
        result["mode"] = mode
        if mode == "direct":
            result.update(via="direct", target="DIRECT", note="内核处于直连模式")
            return result
        if mode == "global":
            result.update(via="proxy", target="GLOBAL", note="内核处于全局模式")
            return result
        try:
            cfg = self._read_sub_config()
        except VpnError as exc:
            result.update(via="unknown", note="读取订阅规则失败：%s" % exc)
            return result
        target, rule = match_rule_target(name, cfg.get("rules") or [], mode)
        result["target"] = target
        result["rule"] = rule
        if target == "DIRECT":
            result.update(via="direct", note="命中规则 %s → 直连" % rule)
        elif target in ("REJECT", "REJECT-DROP"):
            result.update(via="reject", note="命中规则 %s → 拒绝（REJECT）" % rule)
        elif target == "UNKNOWN":
            result.update(via="unknown",
                          note="规则 %s 依赖 IP/GEO 数据，本地无法判断是否命中" % rule)
        elif target:
            result.update(via="proxy", note="命中规则 %s → %s" % (rule, target))
        else:
            result.update(via="unknown", note="订阅规则里没有命中该域名")
        return result

    def _sub_updated_ts(self) -> float:
        try:
            ts = int(self._settings.get("sub_updated_ts") or 0)
        except (TypeError, ValueError):
            ts = 0
        if ts > 0:
            return float(ts)
        text = str(self._settings.get("sub_updated_at") or "")
        if text:
            try:
                return time.mktime(time.strptime(text, "%Y-%m-%d %H:%M:%S"))
            except (ValueError, OverflowError):
                pass
        try:
            return float(self.sub_path.stat().st_mtime)
        except OSError:
            return 0.0

    def _backup_path(self, index: int) -> Path:
        return self.sub_path.with_name("%s.bak.%d" % (self.sub_path.name, int(index)))

    def backups(self) -> List[Dict[str, Any]]:
        result: List[Dict[str, Any]] = []
        for index in range(1, SUB_BACKUP_KEEP + 1):
            path = self._backup_path(index)
            try:
                st = path.stat()
            except OSError:
                continue
            result.append({
                "name": path.name,
                "bytes": int(st.st_size),
                "updated_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime)),
            })
        return result

    def _rotate_sub_backup(self) -> None:
        if not self.sub_path.is_file():
            return
        for index in range(SUB_BACKUP_KEEP - 1, 0, -1):
            older = self._backup_path(index)
            if older.is_file():
                try:
                    os.replace(older, self._backup_path(index + 1))
                except OSError:
                    pass
        try:
            shutil.copyfile(self.sub_path, self._backup_path(1))
        except OSError:
            self.log.warning("备份旧订阅失败", exc_info=True)

    def restore_backup(self, name: str) -> Dict[str, Any]:
        name = Path(str(name or "")).name
        if not re.fullmatch(r"%s\.bak\.[1-9]" % re.escape(self.sub_path.name), name):
            raise VpnError("备份文件名不合法：%s" % name)
        path = self.sub_path.with_name(name)
        if not path.is_file():
            raise VpnError("备份不存在：%s" % name)
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise VpnError("读取备份失败：%s" % _short_exc(exc)) from exc
        with self._op_lock:
            summary = self.save_subscription_text(
                text, source=str(self._settings.get("sub_url") or ""),
                name=str(self._settings.get("sub_name") or ""), rotate=False)
        self._progress_cb("sub", 100, "已回滚到备份：%s" % name)
        self.log.info("订阅已回滚到备份 %s", name)
        return summary

    def auto_update_due(self) -> bool:
        hours = int(self._settings.get("sub_auto_update_hours") or 0)
        url = str(self._settings.get("sub_url") or "")
        if hours <= 0 or not url.lower().startswith(("http://", "https://")):
            return False
        ts = self._sub_updated_ts()
        if ts <= 0:
            return True
        return (time.time() - ts) >= hours * 3600

    def subscription_summary(self) -> Dict[str, Any]:
        info = self._subscription_base()
        hours = int(self._settings.get("sub_auto_update_hours") or 0)
        ts = self._sub_updated_ts()
        age: Optional[float] = None
        if info.get("set") and ts > 0:
            age = round(max(0.0, (time.time() - ts) / 3600.0), 2)
        info["age_hours"] = age
        info["auto_update_hours"] = hours
        info["stale"] = bool(age is not None and age > (hours if hours > 0 else 168))
        info["backups"] = self.backups()
        return info

    def _subscription_base(self) -> Dict[str, Any]:
        self._reload_settings_if_changed()
        info: Dict[str, Any] = {
            "set": self.sub_path.is_file(),
            "name": str(self._settings.get("sub_name") or ""),
            "url": str(self._settings.get("sub_url") or ""),
            "updated_at": str(self._settings.get("sub_updated_at") or ""),
            "proxies": 0,
            "providers": 0,
            "groups": 0,
            "rules": 0,
            "bytes": 0,
            "error": "",
        }
        if not info["set"]:
            return info
        try:
            stat = self.sub_path.stat()
            info["bytes"] = int(stat.st_size)
            with self._cache_lock:
                cache = self._sub_cache
                if cache and cache.get("mtime") == stat.st_mtime:
                    info.update(cache["summary"])
                    return info
            cfg = self._read_sub_config()
            summary = config_summary(cfg)
            summary["proxies"] = len(cfg.get("proxies") or []) if isinstance(cfg.get("proxies"), list) else 0
            info.update(summary)
            with self._cache_lock:
                self._sub_cache = {"mtime": stat.st_mtime, "summary": summary}
        except VpnError as exc:
            info["error"] = str(exc)
        return info

    def _load_subscription_source(self, source: str) -> Tuple[str, str]:
        source = str(source or "").strip()
        if not source:
            raise VpnError("订阅地址为空")
        if source.lower().startswith("file://"):
            parsed = urllib.parse.urlsplit(source)
            path = urllib.parse.unquote(parsed.path)
            if re.match(r"^/[A-Za-z]:", path):
                path = path[1:]
            local = Path(path)
            if not local.is_file():
                raise VpnError("本地订阅文件不存在：%s" % local)
            raw = local.read_bytes()
            return decode_subscription(raw), "file:" + local.name
        local = Path(source)
        if local.is_file():
            return decode_subscription(local.read_bytes()), "file:" + local.name
        if self._looks_pasted(source):
            return decode_subscription(source.encode("utf-8")), "paste"
        if not source.lower().startswith(("http://", "https://")):
            raise VpnError("订阅地址必须是 http(s) URL、本机文件、file://，或直接粘贴订阅内容")
        raw = fetch_subscription(source, progress=self._download_progress,
                                 notify=self._download_notice)
        return decode_subscription(raw), "url"

    @staticmethod
    def _looks_pasted(text: str) -> bool:
        text = str(text or "").strip()
        if not text:
            return False
        if "\n" in text or "\r" in text:
            return True
        low = text.lower()
        if low.startswith(("http://", "https://", "file://")):
            return False
        # 单行 Base64 订阅动辄上千字符，本地路径不会这么长。
        return len(text) >= 256

    def _download_progress(self, received: int, total: int) -> None:
        if total > 0:
            percent = min(99.0, received * 100.0 / total)
            message = "正在下载订阅：%s / %s（%d%%）" % (
                _human_size(received), _human_size(total), int(percent))
        else:
            percent = 0.0
            message = "正在下载订阅：已接收 %s…" % _human_size(received)
        self._progress_cb("sub", percent, message, received=int(received), total=int(total or 0))

    def _download_notice(self, message: str, host: str = "") -> None:
        self._progress_cb("sub", 0, message)
        self.log.info("订阅下载重试（%s）：%s", host or "?", message)

    def _subscription_name(self, source: str) -> str:
        text = str(source or "").strip()
        if text.lower().startswith(("http://", "https://")):
            host = urllib.parse.urlsplit(text).hostname or "subscription"
            return _sanitize(host)
        if text.lower().startswith("file://"):
            text = urllib.parse.unquote(urllib.parse.urlsplit(text).path)
        return _sanitize(Path(text).stem or "subscription")

    def set_subscription(self, source: str) -> Dict[str, Any]:
        if yaml is None:
            raise VpnError("缺少 PyYAML 依赖")
        source = str(source or "").strip()
        if not source:
            raise VpnError("订阅地址为空")
        # 机场限速/线路抖动时下载可能持续几分钟，下载期间不能一直占着 _op_lock，
        # 否则状态查询、停止等操作都会被一起拖住。落盘仍在锁内完成。
        self._set_busy("订阅")
        try:
            text, kind = self._load_subscription_source(source)
            cfg = yaml.safe_load(text)
            if not isinstance(cfg, dict):
                raise VpnError("订阅解码后不是 YAML 字典")
            with self._op_lock:
                if kind == "paste":
                    summary = self.save_subscription_text(
                        text, source="", name="粘贴的订阅")
                else:
                    summary = self.save_subscription_text(
                        text, source=source, name=self._subscription_name(source))
            if not summary.get("proxies") and not summary.get("providers"):
                self.log.warning("订阅里没有任何节点（proxies/proxy-providers 都为空）")
            self.log.info("订阅已更新：%s 个节点，%s 个策略组（来源 %s）",
                          summary.get("proxies", 0), summary.get("groups", 0), kind)
            message = "订阅已更新：%s 个节点，%s 个策略组" % (
                summary.get("proxies", 0), summary.get("groups", 0))
            if self.is_running():
                # 内核只在启动时读取订阅，运行中换订阅需要重启才生效。
                message += "（重启 VPN 后生效）"
                self.log.info("mihomo 正在运行，新订阅需重启 VPN 后生效")
            self._progress_cb("sub", 100, message)
            return summary
        except Exception as exc:  # noqa: BLE001 - 统一转成可展示错误
            message = str(exc) if isinstance(exc, VpnError) else _short_exc(exc)
            self.log.warning("更新 VPN 订阅失败：%s", message)
            self._set_last_error(message)
            self._save_settings()
            if isinstance(exc, VpnError):
                raise
            raise VpnError(message) from exc
        finally:
            self._set_busy(None)

    def save_subscription_text(self, text: str, *, source: str = "", name: str = "",
                               rotate: bool = True) -> Dict[str, Any]:
        """保存原始 Clash 订阅（供测试/本地文件导入/回滚复用）。"""
        with self._op_lock:
            data = text.encode("utf-8") if isinstance(text, str) else bytes(text)
            if yaml is None:
                raise VpnError("缺少 PyYAML 依赖")
            try:
                cfg = yaml.safe_load(data.decode("utf-8", "replace"))
            except yaml.YAMLError as exc:
                raise VpnError("订阅 YAML 解析失败：%s" % _short_exc(exc)) from exc
            if not isinstance(cfg, dict):
                raise VpnError("订阅内容不是 YAML 字典")
            if rotate:
                self._rotate_sub_backup()
            _atomic_write(self.sub_path, data if data.endswith(b"\n") else data + b"\n")
            self._settings["sub_url"] = str(source or "")
            self._settings["sub_name"] = str(name or self._settings.get("sub_name") or "subscription")
            self._settings["sub_updated_at"] = _now()
            self._settings["sub_updated_ts"] = int(time.time())
            self._set_last_error("")
            self._save_settings()
            with self._cache_lock:
                self._sub_cache = None
            return self.subscription_summary()

    # -- 配置 ---------------------------------------------------------------
    def build_config(self, port: Optional[int] = None, controller_port: Optional[int] = None,
                     mode: Optional[str] = None, tun: Optional[bool] = None,
                     dns_port: int = 1053) -> Dict[str, Any]:
        with self._op_lock:
            sub = self._read_sub_config()
            self._ensure_secret()
            cfg = merge_config(
                sub,
                port=int(port or self._settings["port"]),
                controller_port=int(controller_port or self._settings["controller_port"]),
                secret=str(self._settings["secret"]),
                mode=str(mode or self._settings.get("mode") or "rule"),
                tun=bool(self._settings.get("tun") if tun is None else tun),
                dns_port=int(dns_port),
            )
            self.prefetch_providers(cfg)
            text = yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False, width=1000)
            _atomic_write_text(self.config_path, text)
            return cfg

    def prefetch_providers(self, cfg: Dict[str, Any]) -> None:
        providers = cfg.get("proxy-providers")
        if not isinstance(providers, dict) or not providers:
            return
        target_dir = self.work_dir / "providers"
        target_dir.mkdir(parents=True, exist_ok=True)
        for index, (name, provider) in enumerate(providers.items()):
            if index >= 12 or not isinstance(provider, dict):
                continue
            safe = _sanitize(name)
            rel = Path("providers") / (safe + ".yaml")
            target = self.work_dir / rel
            ptype = str(provider.get("type") or "").lower()
            if ptype != "http":
                # 本地文件 provider 必须落在 mihomo 的 home 目录内，否则会被拒绝加载。
                raw_path = str(provider.get("path") or "")
                if not raw_path:
                    continue
                src = Path(raw_path)
                if not src.is_absolute():
                    for candidate in (self.work_dir / raw_path, self.root / raw_path):
                        if candidate.is_file():
                            src = candidate
                            break
                try:
                    if not src.is_file():
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if src.resolve() != target.resolve():
                        shutil.copyfile(src, target)
                    provider["path"] = rel.as_posix()
                    self.log.info("已复制本地 proxy-provider：%s", name)
                except OSError as exc:
                    self.log.warning("复制本地 proxy-provider %s 失败：%s", name, _short_exc(exc))
                continue
            url = str(provider.get("url") or "")
            if not url:
                continue
            provider["path"] = rel.as_posix()
            if target.is_file() and target.stat().st_size > 100:
                continue
            try:
                # 同样用流式下载：provider 列表也可能被机场限速，20 秒总时限会误杀。
                _status, _headers, raw = http_get_streamed(
                    url, connect_timeout=10.0, stall_timeout=30.0,
                    deadline=45.0, max_bytes=SUB_MAX_BYTES)
                text = decode_subscription(raw)
                parsed = yaml.safe_load(text)
                if not isinstance(parsed, dict):
                    raise VpnError("provider 不是 YAML 字典")
                _atomic_write_text(target, text if text.endswith("\n") else text + "\n")
                self.log.info("已缓存 proxy-provider：%s", name)
            except Exception as exc:  # noqa: BLE001
                self.log.warning("proxy-provider %s 缓存失败，交给内核处理：%s", name, _short_exc(exc))

    def ensure_geo(self, cfg: Dict[str, Any]) -> None:
        rules_text = " ".join(str(r) for r in (cfg.get("rules") or [])).upper()
        need_ip = "GEOIP" in rules_text
        need_site = "GEOSITE" in rules_text
        if not need_ip and not need_site:
            return
        geodata_mode = bool(cfg.get("geodata-mode"))
        files: List[str] = []
        if need_ip:
            files.append("geoip.dat" if geodata_mode else "geoip.metadb")
        if need_site:
            files.append("geosite.dat")
        for filename in files:
            dest = self.work_dir / filename
            try:
                if dest.is_file() and dest.stat().st_size > 100_000:
                    continue
            except OSError:
                pass
            for name, base in GEO_BASES:
                url = base + filename
                try:
                    self._progress_cb("geo", 72, "下载 geo 数据（%s）…" % name)
                    self._download_one(url, dest, 0, None, name)
                    if dest.is_file() and dest.stat().st_size > 100_000:
                        self.log.info("geo 数据已就绪：%s（%s）", filename, name)
                        break
                except Exception as exc:  # noqa: BLE001
                    self.log.warning("geo 下载失败 %s %s：%s", name, filename, _short_exc(exc))
                    try:
                        if dest.is_file() and dest.stat().st_size < 100_000:
                            dest.unlink()
                    except OSError:
                        pass
            if not (dest.is_file() and dest.stat().st_size > 100_000):
                raise VpnError(
                    "缺少 geo 数据 %s，全部镜像下载失败。可手动下载后放到 %s，"
                    "或删除订阅里的 GEOIP/GEOSITE 规则。" % (filename, self.work_dir))

    # -- 内核安装 -----------------------------------------------------------
    def _resolve_latest(self) -> str:
        latest_url = "https://github.com/%s/releases/latest" % REPO
        errors: List[str] = []
        for name, url in mirror_urls(latest_url, str(self._settings.get("mirror") or "auto")):
            try:
                text = http_text(url, timeout=8, headers={"Range": "bytes=0-131072"})
            except Exception as exc:  # noqa: BLE001
                errors.append("%s:%s" % (name, _short_exc(exc)))
                continue
            match = re.search(r"/releases/tag/(v\d+\.\d+\.\d+)", text)
            if match:
                return match.group(1)
            version = latest_from_atom(text)
            if version:
                return version
        atom_url = "https://github.com/%s/releases.atom" % REPO
        for name, url in mirror_urls(atom_url, str(self._settings.get("mirror") or "auto")):
            try:
                version = latest_from_atom(http_text(url, timeout=8))
                if version:
                    return version
            except Exception as exc:  # noqa: BLE001
                errors.append("%s:%s" % (name, _short_exc(exc)))
        self.log.warning("在线解析最新版失败：%s", " | ".join(errors[-3:])[:500])
        return FALLBACK_VERSION

    def _probe_asset(self, tag: str, asset: str) -> List[Tuple[str, str, int]]:
        github_url = "https://github.com/%s/releases/download/%s/%s" % (REPO, tag, asset)
        candidates = mirror_urls(github_url, str(self._settings.get("mirror") or "auto"))
        found: List[Tuple[int, str, str, int]] = []
        # 顺序探测：curl_cffi 的 impersonate 在并发首次加载 CA 时会互相干扰。
        for index, (name, url) in enumerate(candidates):
            try:
                result = probe_url(url, 7.0)
            except Exception:  # noqa: BLE001
                result = None
            if not result:
                continue
            total, ctype = result
            if total <= 1_000_000:
                continue
            if "text/html" in ctype.lower():
                continue
            found.append((index, name, url, total))
        found.sort(key=lambda item: item[0])
        return [(name, url, total) for _index, name, url, total in found]

    def _download_one(self, url: str, dest: Path, total: int,
                      progress: Optional[Callable[[int, int, float, str], None]],
                      mirror_name: str = "") -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        offset = dest.stat().st_size if dest.is_file() else 0
        if total and offset == total:
            return
        if total and offset > total:
            try:
                dest.unlink()
            except OSError:
                pass
            offset = 0

        def _request(use_range: bool):
            headers = {"Accept-Encoding": "identity"}
            if use_range and offset:
                headers["Range"] = "bytes=%d-" % offset
            return http_get(url, timeout=60, headers=headers, stream=True)

        resp = _request(True)
        try:
            status = int(getattr(resp, "status_code", 0) or 0)
            if offset and status == 200:
                # 镜像不支持断点续传，删掉半成品重下。
                try:
                    resp.close()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    dest.unlink()
                except OSError:
                    pass
                offset = 0
                resp = _request(False)
                status = int(getattr(resp, "status_code", 0) or 0)
            if status not in (200, 206):
                raise VpnError("下载返回 HTTP %s" % status)
            headers = getattr(resp, "headers", {}) or {}
            resp_total = 0
            content_range = str(headers.get("content-range") or "")
            if status == 206 and "/" in content_range:
                try:
                    resp_total = int(content_range.rsplit("/", 1)[-1].strip())
                except ValueError:
                    resp_total = 0
            elif status == 200:
                try:
                    resp_total = int(headers.get("content-length") or 0)
                except (TypeError, ValueError):
                    resp_total = 0
            if resp_total:
                total = resp_total
            done = offset
            mode = "ab" if offset else "wb"
            started = time.time()
            last_emit = 0.0
            with open(dest, mode) as fh:
                for chunk in resp.iter_content(chunk_size=256 * 1024):
                    if not chunk:
                        continue
                    fh.write(chunk)
                    done += len(chunk)
                    now = time.time()
                    if progress and (now - last_emit >= 0.4 or (total and done >= total)):
                        elapsed = max(0.001, now - started)
                        speed = (done - offset) / elapsed if done >= offset else 0.0
                        progress(done, total, speed, mirror_name)
                        last_emit = now
                fh.flush()
                try:
                    os.fsync(fh.fileno())
                except OSError:
                    pass
            if total and done != total:
                raise VpnError("下载不完整：%s/%s 字节" % (done, total))
            if progress:
                progress(done, total, 0.0, mirror_name)
        finally:
            try:
                resp.close()
            except Exception:  # noqa: BLE001
                pass

    def _download_with_mirrors(self, asset: str, candidates: List[Tuple[str, str, int]],
                               progress: Optional[Callable[[int, int, float, str], None]]) -> Path:
        dest = self.download_dir / asset
        errors: List[str] = []
        for name, url, total in candidates:
            try:
                self._download_one(url, dest, total, progress, name)
                if total and dest.is_file() and dest.stat().st_size != total:
                    raise VpnError("文件大小不符")
                if not zipfile.is_zipfile(dest):
                    raise VpnError("下载内容不是 zip")
                return dest
            except Exception as exc:  # noqa: BLE001
                errors.append("%s:%s" % (name, _short_exc(exc)))
                self.log.warning("镜像 %s 下载失败：%s", name, _short_exc(exc))
                try:
                    if dest.is_file() and (not total or dest.stat().st_size >= total):
                        if not zipfile.is_zipfile(dest):
                            dest.unlink()
                except OSError:
                    pass
        raise VpnError("所有镜像均下载失败：%s" % " | ".join(errors[-4:]))

    @staticmethod
    def _safe_extract(zip_path: Path, target_dir: Path) -> List[Path]:
        out: List[Path] = []
        with zipfile.ZipFile(zip_path) as archive:
            bad = archive.testzip()
            if bad:
                raise VpnError("zip 校验失败：%s" % bad)
            for info in archive.infolist():
                if info.is_dir():
                    continue
                name = info.filename.replace("\\", "/")
                if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
                    raise VpnError("zip 包含绝对路径：%s" % name)
                parts = Path(name).parts
                if ".." in parts:
                    raise VpnError("zip 包含越界路径：%s" % name)
                suffix = Path(name).suffix.lower()
                if suffix not in (".exe", ".dll"):
                    continue
                dest = target_dir / Path(name)
                dest.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as src, open(dest, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                out.append(dest)
        return out

    def _install_zip(self, zip_path: Path) -> str:
        with tempfile.TemporaryDirectory(prefix="mihomo-install-", dir=str(self.state_dir)) as tmp:
            extracted = self._safe_extract(zip_path, Path(tmp))
            exes = [p for p in extracted if p.suffix.lower() == ".exe"]
            if not exes:
                raise VpnError("zip 中没有 exe")
            preferred = [p for p in exes if "mihomo" in p.name.lower()]
            source_exe = (preferred or exes)[0]

            if self.is_running():
                self.stop()

            target = self.bin_dir / "mihomo.exe"
            backup = target.with_name("mihomo.exe.old")
            try:
                if backup.exists():
                    backup.unlink()
            except OSError:
                pass
            moved_old = False
            if target.exists():
                try:
                    target.replace(backup)
                    moved_old = True
                except OSError as exc:
                    raise VpnError("无法替换正在使用的内核，请先停止 VPN：%s" % _short_exc(exc)) from exc
            try:
                shutil.copy2(source_exe, target)
                for dll in extracted:
                    if dll.suffix.lower() == ".dll":
                        try:
                            shutil.copy2(dll, self.bin_dir / dll.name)
                        except OSError:
                            pass
                version = self._probe_version(target)
                if not version:
                    raise VpnError("内核无法运行（-v 无输出），可能缺少运行库")
            except Exception:
                try:
                    if target.exists():
                        target.unlink()
                except OSError:
                    pass
                if moved_old and backup.exists():
                    try:
                        backup.replace(target)
                    except OSError:
                        pass
                raise
            try:
                if backup.exists():
                    backup.unlink()
            except OSError:
                pass
            self._version_cache = version
            self._settings["kernel_version"] = version
            self._settings["installed_at"] = _now()
            self._save_settings()
            return version

    def install(self, force: bool = False, version: str = "", mirror: str = "",
                progress: Optional[Callable[..., None]] = None) -> Dict[str, Any]:
        if yaml is None:
            raise VpnError("缺少 PyYAML 依赖")
        with self._op_lock:
            self._reload_settings_if_changed()
            if mirror:
                self._settings["mirror"] = str(mirror).strip() or "auto"
                self._save_settings()
            current = self.version
            wanted = str(version or "").strip()
            if wanted in ("", "latest"):
                wanted = ""
            elif not re.match(r"^v\d+\.\d+\.\d+$", wanted):
                raise VpnError("版本号格式应为 v1.2.3")
            if self.installed() and not force and (not wanted or wanted == current):
                return self.status()

            self._set_busy("install")
            cb = progress or self._progress_cb
            try:
                cb("version", 2, "解析最新版本…")
                tag = wanted or self._resolve_latest()
                if self.installed() and not force and current == tag:
                    cb("done", 100, "已是最新 %s" % tag)
                    self._set_busy(None)
                    return self.status()
                asset = ASSET_TEMPLATE.format(tag=tag)
                cb("probe", 5, "探测镜像（%s）…" % asset)
                candidates = self._probe_asset(tag, asset)
                if not candidates:
                    # Range 探测失败时仍尝试全部镜像，避免个别镜像不支持 Range。
                    github_url = "https://github.com/%s/releases/download/%s/%s" % (REPO, tag, asset)
                    candidates = [(name, url, 0) for name, url in
                                  mirror_urls(github_url, str(self._settings.get("mirror") or "auto"))]
                if not candidates:
                    raise VpnError("没有可用的下载镜像")

                def download_cb(done: int, total: int, speed: float, mirror_name: str) -> None:
                    ratio = (done / total) if total else 0.0
                    cb("download", 8 + 74 * ratio, "下载内核（%s）…" % mirror_name,
                       received=done, total=total, speed=round(speed / 1048576.0, 2),
                       mirror=mirror_name)

                cb("download", 8, "开始下载 %s…" % asset)
                zip_path = self._download_with_mirrors(asset, candidates, download_cb)
                cb("verify", 86, "校验并解压…")
                kernel_version = self._install_zip(zip_path)
                cb("done", 100, "内核已安装：%s" % kernel_version)
                self._set_last_error("")
                self._save_settings()
                self._set_busy(None)
                self.log.info("mihomo 内核安装完成：%s", kernel_version)
                return self.status()
            except Exception as exc:  # noqa: BLE001
                message = _short_exc(exc)
                self._set_last_error(message)
                self._save_settings()
                self.log.warning("内核安装失败：%s", message)
                raise VpnError(message) from exc
            finally:
                self._set_busy(None)

    # -- 系统代理 -----------------------------------------------------------
    def _proxy_port(self) -> int:
        info = self._starting or self._run_info()
        if info and info.get("port"):
            return int(info["port"])
        return int(self._settings.get("port") or 7890)

    def _enable_proxy(self, port: int, save_setting: bool = True) -> None:
        server = "127.0.0.1:%d" % int(port)
        current = read_system_proxy()
        if current.get("error"):
            raise VpnError("读取系统代理失败：%s" % current["error"])
        if not self._settings.get("proxy_owned"):
            # 没有归属记录时，无论当前代理是否恰好也监听这个端口，都先把它当成
            # 用户原有配置快照下来；否则会把用户自己跑在同端口的代理误关掉。
            backup = {
                "enabled": bool(current.get("enabled")),
                "server": str(current.get("server") or ""),
                "override": str(current.get("override") or ""),
            }
        else:
            backup = self._settings.get("proxy_backup")
            if not isinstance(backup, dict):
                backup = {
                    "enabled": False,
                    "server": "",
                    "override": str(current.get("override") or ""),
                }
        override = str(current.get("override") or "") or DEFAULT_OVERRIDE
        # 先写入注册表，成功后再记录备份；写失败时不要把未生效的备份留在设置里。
        write_system_proxy(True, server, override)
        self._settings["proxy_backup"] = backup
        self._settings["proxy_owned"] = True
        self._settings["proxy_server"] = server
        if save_setting:
            self._settings["system_proxy"] = True
        self._save_settings()

    def _disable_proxy(self) -> None:
        if not IS_WINDOWS:
            return
        current = read_system_proxy()
        owned = bool(self._settings.get("proxy_owned"))
        saved_server = str(self._settings.get("proxy_server") or "")
        ours = is_same_proxy(str(current.get("server") or ""), self._proxy_port())
        if not ours and saved_server:
            ours = saved_server.lower() in str(current.get("server") or "").lower()
        if not owned and not saved_server:
            # 没有“本模块写过代理”的记录时，即使当前代理恰好也监听 7890，也不能动它。
            self._settings["proxy_server"] = ""
            return
        backup = self._settings.get("proxy_backup")
        restored = False
        try:
            if owned and isinstance(backup, dict):
                if (not current.get("enabled")) or (not current.get("server")) or ours:
                    write_system_proxy(bool(backup.get("enabled")),
                                       str(backup.get("server") or ""),
                                       str(backup.get("override") or ""))
                # 用户期间手动改成了别的代理：保留用户设置，不覆盖。
                restored = True
            elif ours:
                write_system_proxy(False, str(current.get("server") or ""),
                                   str(current.get("override") or ""))
                restored = True
        except Exception as exc:  # noqa: BLE001
            message = "恢复系统代理失败：%s" % _short_exc(exc)
            self._set_last_error(message)
            self.log.warning(message)
        finally:
            if restored:
                self._settings["proxy_owned"] = False
                self._settings["proxy_backup"] = None
                self._settings["proxy_server"] = ""
            # 恢复失败时保留 owned/备份，下一次 stop 或手动 off 可以重试，
            # 避免误以为已经恢复、把用户留在指向死端口的系统代理上。
            self._save_settings()

    def set_system_proxy(self, enabled: bool) -> Dict[str, Any]:
        with self._op_lock:
            self._reload_settings_if_changed()
            if enabled:
                if not self.is_running():
                    raise VpnError("VPN 未运行，无法设置系统代理")
                self._enable_proxy(self._proxy_port(), save_setting=True)
            else:
                self._disable_proxy()
                self._settings["system_proxy"] = False
                self._save_settings()
            return self.status()

    def tun_support(self) -> Dict[str, Any]:
        dll = ""
        for candidate in (self.bin_dir / "wintun.dll",
                          self.work_dir / "wintun.dll",
                          Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32" / "wintun.dll",
                          self.root / "wintun.dll"):
            try:
                if candidate.is_file():
                    dll = str(candidate)
                    break
            except OSError:
                continue
        admin = is_admin()
        return {"admin": admin, "dll": dll, "ready": bool(admin and dll),
                "can_install": bool(admin and not dll and self._busy != "wintun")}

    def _extract_wintun(self, archive: bytes) -> Path:
        tmp = Path(tempfile.mkdtemp(prefix="jmvpn-wintun-"))
        try:
            zip_path = tmp / "wintun.zip"
            zip_path.write_bytes(archive)
            target = self.bin_dir / "wintun.dll"
            with zipfile.ZipFile(zip_path) as zf:
                names = [n for n in zf.namelist() if n.lower().endswith("wintun.dll")]
                if not names:
                    raise VpnError("下载的压缩包里没有 wintun.dll")
                # 优先取 amd64 目录，其次取最短路径（根目录的 dll）。
                names.sort(key=lambda n: (0 if "amd64" in n.lower() else 1, len(n)))
                with zf.open(names[0]) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
            return target
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def install_wintun(self) -> Dict[str, Any]:
        """下载 wintun.dll 到 bin/（TUN 模式必需，官方包约 300 KB）。"""
        existing = self.tun_support().get("dll") or ""
        if existing:
            return {"path": existing}
        if self._busy == "wintun":
            raise VpnError("wintun.dll 正在下载中")
        self._set_busy("wintun")
        last_error = ""
        try:
            self._progress_cb("wintun", 1, "准备下载 wintun.dll…")
            for index, url in enumerate(WINTUN_URLS):
                label = "wintun.net" if "wintun.net" in url else "GitHub"
                try:
                    _, _, archive = http_get_streamed(
                        url, connect_timeout=10.0, stall_timeout=30.0, deadline=180.0,
                        max_bytes=WINTUN_MAX_BYTES,
                        progress=lambda got, total: self._progress_cb(
                            "wintun", min(95.0, got * 100.0 / total) if total else 5.0,
                            "正在下载 wintun.dll（%s）：%s…" % (label, _human_size(got))))
                except VpnError as exc:
                    last_error = str(exc)
                    self.log.warning("从 %s 下载 wintun 失败：%s", label, last_error)
                    continue
                target = self._extract_wintun(archive)
                self._progress_cb("wintun", 100, "wintun.dll 已就绪：%s" % target)
                self.log.info("wintun.dll 已下载到 %s", target)
                self._emit("vpn", action="wintun", ok=True, path=str(target))
                return {"path": str(target)}
            message = ("下载 wintun.dll 失败：%s。可手动从 https://www.wintun.net/ 下载 "
                       "wintun-0.14.1.zip，解压出 amd64\\wintun.dll 放到 %s"
                       % (last_error or "网络不可用", self.bin_dir / "wintun.dll"))
            self.log.warning(message)
            self._emit("vpn", action="wintun", ok=False, error=message)
            raise VpnError(message)
        finally:
            self._set_busy(None)

    # -- 开机自启 -----------------------------------------------------------
    AUTOSTART_NAME = "JMComicHUD.cmd"
    # 启动项中间文件放这个子目录：Windows 开机只处理启动文件夹的顶层项，
    # 子目录里的遗留文件不会再被打开。
    AUTOSTART_TMP_DIR = ".jmhud-tmp"

    def autostart_path(self) -> Path:
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return (Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
                / "Startup" / self.AUTOSTART_NAME)

    def autostart_enabled(self) -> bool:
        try:
            return self.autostart_path().is_file()
        except OSError:
            return False

    def _autostart_leftover_paths(self) -> List[Path]:
        path = self.autostart_path()
        return [path.with_name(path.name + ".tmp"), path.parent / self.AUTOSTART_TMP_DIR]

    def cleanup_autostart_leftovers(self) -> List[str]:
        """清掉启动文件夹里的自启临时残留，返回被清掉的路径。

        旧版原子写直接在启动文件夹顶层写 ``JMComicHUD.cmd.tmp``：写入后
        ``os.replace`` 被占用（杀软/索引器）或进程被结束时就会留下这个文件，
        之后每次开机 Windows 都会试图打开它，弹出「你要如何打开这个文件？」。
        """
        removed: List[str] = []
        for target in self._autostart_leftover_paths():
            try:
                if not target.exists():
                    continue
                if target.is_dir():
                    for child in target.iterdir():
                        if child.is_file():
                            child.unlink()
                    target.rmdir()
                else:
                    target.unlink()
                removed.append(str(target))
            except OSError as exc:
                self.log.warning("清理自启临时文件失败 %s：%s", target, _short_exc(exc))
        if removed:
            self.log.warning("已清理开机自启临时残留（否则每次开机会弹「如何打开」）：%s",
                             "；".join(removed))
        return removed

    def set_autostart(self, enabled: bool) -> Dict[str, Any]:
        path = self.autostart_path()
        self.cleanup_autostart_leftovers()
        if enabled:
            launcher = self.root / "hud" / "start-hud.cmd"
            if not launcher.is_file():
                launcher = self.root / "启动HUD.cmd"
            if not launcher.is_file():
                raise VpnError("找不到 HUD 启动脚本（hud\\start-hud.cmd），无法设置开机自启")
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                _atomic_write_text(
                    path, '@echo off\r\nstart "" "%s"\r\n' % launcher,
                    tmp_dir=path.parent / self.AUTOSTART_TMP_DIR,
                )
            except OSError as exc:
                self.cleanup_autostart_leftovers()
                raise VpnError("写入启动项失败：%s" % _short_exc(exc)) from exc
            self.log.info("已设置开机自启：%s", path)
        else:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                raise VpnError("删除启动项失败：%s" % _short_exc(exc)) from exc
            self.log.info("已取消开机自启")
            self.cleanup_autostart_leftovers()
        self._settings["autostart"] = bool(enabled)
        self._save_settings()
        self._emit("vpn", action="autostart", ok=True, autostart=bool(enabled),
                   path=str(path))
        return {"autostart": bool(enabled), "path": str(path)}

    # -- 启动 / 停止 --------------------------------------------------------
    def _find_free_port(self, preferred: int) -> int:
        for candidate in [int(preferred)] + list(range(int(preferred) + 1, int(preferred) + 40)):
            if candidate > 65535:
                break
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                try:
                    sock.bind(("127.0.0.1", candidate))
                    return candidate
                except OSError:
                    continue
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            return int(sock.getsockname()[1])

    @staticmethod
    def _tcp_ready(port: int) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.35)
            try:
                return sock.connect_ex(("127.0.0.1", int(port))) == 0
            except OSError:
                return False

    def _rotate_log(self) -> None:
        try:
            if self.log_path.is_file() and self.log_path.stat().st_size > 5 * 1024 * 1024:
                old = self.log_path.with_name(self.log_path.name + ".1")
                try:
                    old.unlink()
                except OSError:
                    pass
                self.log_path.replace(old)
        except OSError:
            pass

    def _spawn(self, exe: Path, port: int, controller_port: int) -> subprocess.Popen:
        self._rotate_log()
        log_fh = open(self.log_path, "ab", buffering=0)
        header = "\n===== %s  mihomo %s  mixed-port=%s  controller=127.0.0.1:%s =====\n" % (
            _now(), self.version or "?", port, controller_port)
        try:
            log_fh.write(header.encode("utf-8", "replace"))
        except OSError:
            pass
        kwargs: Dict[str, Any] = {}
        if IS_WINDOWS:
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            kwargs["startupinfo"] = startupinfo
        try:
            proc = subprocess.Popen(
                [str(exe), "-d", str(self.work_dir), "-f", str(self.config_path)],
                cwd=str(self.work_dir), stdin=subprocess.DEVNULL,
                stdout=log_fh, stderr=subprocess.STDOUT, **kwargs)
        except Exception:
            log_fh.close()
            raise
        self._log_fh = log_fh
        return proc

    def _wait_ready(self, proc: subprocess.Popen, controller_port: int) -> None:
        deadline = time.time() + 35
        while time.time() < deadline:
            code = proc.poll()
            if code is not None:
                tail = self.log_tail(40)
                raise VpnError("mihomo 启动失败（退出码 %s）\n%s" % (code, tail[-1800:]))
            if self._tcp_ready(controller_port):
                try:
                    self._api("GET", "/version", timeout=1.5)
                    return
                except VpnError:
                    pass
            time.sleep(0.3)
        tail = self.log_tail(40)
        raise VpnError("等待内核就绪超时。\n%s" % tail[-1800:])

    def _monitor_loop(self, proc: subprocess.Popen, info: Dict[str, Any],
                      stop_event: threading.Event) -> None:
        while not stop_event.wait(2.0):
            code = proc.poll()
            if code is None:
                continue
            if self._run_info() and int(self._run_info().get("pid") or 0) == proc.pid:
                self._remove_run()
            self._disable_proxy()
            self._set_last_error("mihomo 已退出（退出码 %s），详见日志" % code)
            self._save_settings()
            self._emit("vpn", action="crashed", ok=False,
                       error="mihomo 已退出（退出码 %s）" % code)
            self._proc = None
            self._close_log()
            self.log.warning("mihomo 进程退出：%s", code)
            if not stop_event.is_set() and self._settings.get("auto_restart"):
                self._schedule_restart()
            return

    def _schedule_restart(self) -> None:
        with self._restart_lock:
            now = time.time()
            self._restart_times = [t for t in self._restart_times if now - t < 300]
            if len(self._restart_times) >= 2:
                self.log.warning("mihomo 5 分钟内已自动重启 %d 次，停止重试",
                                 len(self._restart_times))
                self._emit("vpn", action="crashed", ok=False,
                           error="mihomo 反复退出，已停止自动重启（详见内核日志）")
                return
            self._restart_times.append(now)
            if self._restart_thread and self._restart_thread.is_alive():
                return
            thread = threading.Thread(target=self._restart_worker, name="vpn-restart",
                                      daemon=True)
            self._restart_thread = thread
            thread.start()

    def _restart_worker(self) -> None:
        time.sleep(3.0)
        if self._shutdown_done:
            return
        try:
            status = self.start(tun=bool(self._settings.get("tun")),
                                system_proxy=bool(self._settings.get("system_proxy")))
        except Exception as exc:  # noqa: BLE001
            message = str(exc) if isinstance(exc, VpnError) else _short_exc(exc)
            self.log.warning("自动重启 mihomo 失败：%s", message)
            self._emit("vpn", action="crashed", ok=False,
                       error="自动重启失败：%s" % message)
            return
        self.log.info("mihomo 已自动重启")
        self._emit("vpn", action="restarted", ok=True, status=status)

    def start(self, *, tun: bool = False, system_proxy: bool = True) -> Dict[str, Any]:
        if yaml is None:
            raise VpnError("缺少 PyYAML 依赖")
        with self._op_lock:
            self._reload_settings_if_changed()
            if self.is_running():
                if system_proxy:
                    try:
                        self._enable_proxy(self._proxy_port(), save_setting=True)
                    except VpnError as exc:
                        self._set_last_error(str(exc))
                        self._save_settings()
                        raise
                return self.status()
            if not self.installed():
                raise VpnError("mihomo 内核未安装，请先执行安装（或 vpn.cmd install）")
            if not self.sub_path.is_file():
                raise VpnError("尚未设置订阅，请先导入机场订阅")
            support = self.tun_support()
            if tun and not support["ready"]:
                if not support["admin"]:
                    raise VpnError("TUN 模式需要以管理员身份运行（右键 HUD → 以管理员身份运行）")
                if not support["dll"]:
                    self._progress_cb("wintun", 1, "TUN 需要 wintun.dll，正在自动下载…")
                    try:
                        self.install_wintun()
                    except VpnError as exc:
                        raise VpnError("%s\n也可以手动下载 wintun.dll 放到 bin\\wintun.dll" % exc) from exc
                    support = self.tun_support()
                if not support["ready"]:
                    raise VpnError("TUN 模式需要 wintun.dll，请放到 bin\\wintun.dll 或 C:\\Windows\\System32")

            self._set_busy("start")
            try:
                self._progress_cb("config", 3, "生成 mihomo 配置…")
                port = self._find_free_port(int(self._settings["port"]))
                controller_port = self._find_free_port(int(self._settings["controller_port"]))
                dns_port = self._find_free_port(1053)
                self._settings["tun"] = bool(tun)
                cfg = self.build_config(port=port, controller_port=controller_port, tun=tun,
                                        dns_port=dns_port)
                self.ensure_geo(cfg)
                self._progress_cb("start", 82, "启动 mihomo（%s）…" % self.version)
                proc = self._spawn(self.exe_path, port, controller_port)  # type: ignore[arg-type]
                info = {
                    "pid": proc.pid,
                    "port": int(port),
                    "controller_port": int(controller_port),
                    "secret": str(cfg.get("secret") or ""),
                    "started_at": int(time.time()),
                    "started_text": _now(),
                    "exe": str(self.exe_path),
                    "owner": self.owner,
                    "tun": bool(tun),
                }
                self._proc = proc
                self._starting = info
                self._wait_ready(proc, controller_port)
                self._write_run(info)
                self._starting = None
                self._active = info
                try:
                    self.apply_saved_selection()
                except Exception:  # noqa: BLE001 - 恢复上次节点失败不影响启动
                    self.log.debug("恢复上次选择的节点失败", exc_info=True)
                self._settings["system_proxy"] = bool(system_proxy)
                self._set_last_error("")
                self._save_settings()
                if system_proxy:
                    try:
                        self._enable_proxy(port, save_setting=False)
                    except VpnError as exc:
                        self._set_last_error("已启动，但设置系统代理失败：%s" % exc)
                        self.log.warning("设置系统代理失败：%s", _short_exc(exc))
                        self._save_settings()
                self._start_monitor(proc, info)
                self._progress_cb("done", 100, "已启动")
                self._set_busy(None)
                self.log.info("mihomo 已启动 pid=%s port=%s", proc.pid, port)
                return self.status()
            except Exception as exc:  # noqa: BLE001
                message = _short_exc(exc)
                self._set_last_error(message)
                self._save_settings()
                self.log.warning("启动失败：%s", message)
                self._cleanup_failed_start()
                raise VpnError(message) from exc
            finally:
                self._set_busy(None)

    def _start_monitor(self, proc: subprocess.Popen, info: Dict[str, Any]) -> None:
        self._monitor_stop.set()
        thread = self._monitor_thread
        if thread and thread.is_alive():
            thread.join(timeout=2)
        self._monitor_stop = threading.Event()
        thread = threading.Thread(target=self._monitor_loop,
                                  args=(proc, info, self._monitor_stop),
                                  name="vpn-monitor", daemon=True)
        self._monitor_thread = thread
        thread.start()

    def _cleanup_failed_start(self) -> None:
        try:
            if self._proc is not None and self._proc.poll() is None:
                kill_pid(self._proc.pid)
        except Exception:  # noqa: BLE001
            pass
        self._proc = None
        self._starting = None
        self._active = None
        self._remove_run()
        self._disable_proxy()
        self._close_log()

    def _close_log(self) -> None:
        fh = self._log_fh
        self._log_fh = None
        if fh is not None:
            try:
                fh.close()
            except OSError:
                pass

    def stop(self) -> Dict[str, Any]:
        with self._op_lock:
            self._monitor_stop.set()
            info = self._run_info()
            self._disable_proxy()
            pid = 0
            if info and pid_alive(int(info.get("pid") or 0), info.get("exe")):
                pid = int(info.get("pid"))
            elif self._proc is not None and self._proc.poll() is None:
                pid = self._proc.pid
            if pid:
                kill_pid(pid)
                deadline = time.time() + 6
                while time.time() < deadline and pid_alive(pid):
                    time.sleep(0.2)
            if self._proc is not None:
                try:
                    self._proc.wait(timeout=3)
                except Exception:  # noqa: BLE001
                    pass
            self._proc = None
            self._starting = None
            self._active = None
            self._remove_run()
            self._close_log()
            # 系统代理未成功恢复时保留 last_error，提示用户手动处理。
            if not self._settings.get("proxy_owned"):
                self._settings["last_error"] = ""
            # 用户主动停止的，下次启动不要又自动拉起
            if not self._closing:
                self._settings["resume_pending"] = False
            self._save_settings()
            self.log.info("mihomo 已停止")
            return self.status()

    def shutdown(self) -> None:
        if self._shutdown_done:
            return
        self._shutdown_done = True
        try:
            with self._op_lock:
                info = self._run_info()
                owned = bool(info and info.get("owner") == self.owner)
                own_proc = self._proc is not None and self._proc.poll() is None
                if self._settings.get("stop_on_exit"):
                    try:
                        if owned or own_proc:
                            # 记下「退出 HUD 时 VPN 原本是在跑的」，下次启动自动恢复，
                            # 免得一进界面系统代理是直的、下载绕开 VPN。
                            self._settings["resume_pending"] = True
                            self._closing = True
                            self.stop()
                        elif info:
                            # 运行记录属于别的进程（例如 vpn.cmd / CLI 独立启动的内核）：
                            # 退出 HUD 不能杀别人的内核，也不能删它的运行记录，
                            # 否则关个 HUD 就把外部启动的 VPN 掐了。
                            self.log.info("VPN 运行记录属于其它进程（owner=%s），退出 HUD 不停止它",
                                          info.get("owner") or "?")
                    finally:
                        # stop() 可能因为内核已异常退出而提前返回；退出 HUD 时仍要把
                        # 本模块写过的系统代理恢复，避免用户断网。
                        self._disable_proxy()
        except Exception:  # noqa: BLE001
            self.log.warning("关闭 VPN 时出错", exc_info=True)

    def pending_resume(self) -> bool:
        """退出 HUD 前 VPN 还在跑、且这次允许自动恢复时返回 True。"""
        if not self._settings.get("resume_on_start", True):
            return False
        if not self._settings.get("resume_pending"):
            return False
        if self.is_running():
            return False
        return bool(self.installed() and self.sub_path.is_file())

    def clear_resume(self) -> None:
        """恢复成功（或用户明确停止）后清掉待恢复标记。"""
        if self._settings.get("resume_pending"):
            self._settings["resume_pending"] = False
            self._save_settings()

    # -- 运行时操作 ---------------------------------------------------------
    def nodes(self) -> Dict[str, Any]:
        proxies = self._api("GET", "/proxies", timeout=4)
        groups: List[Dict[str, Any]] = []
        for name, item in proxies.items():
            if not isinstance(item, dict):
                continue
            if str(name).upper() == "GLOBAL":
                continue
            if str(item.get("type") or "").lower() not in SELECTOR_TYPES:
                continue
            all_nodes = [str(x) for x in (item.get("all") or [])]
            delays = {}
            for node in all_nodes:
                delay = self._last_delay(proxies.get(node))
                if delay:
                    delays[node] = delay
            groups.append({
                "name": str(name),
                "type": str(item.get("type") or ""),
                "now": str(item.get("now") or ""),
                "all": all_nodes,
                "delays": delays,
            })
        groups.sort(key=lambda g: (0 if g["name"] in ("PROXY", "GLOBAL") else 1, g["name"]))
        try:
            mode = str(self._api("GET", "/configs", timeout=2).get("mode") or "")
        except VpnError:
            mode = str(self._settings.get("mode") or "")
        current = ""
        if str(mode or "").lower() == "global":
            global_item = proxies.get("GLOBAL")
            if isinstance(global_item, dict):
                current = str(global_item.get("now") or "")
        if not current:
            try:
                default_name = pick_default_group(self._read_sub_config())
                for group in groups:
                    if group["name"] == default_name:
                        current = group["now"]
                        break
            except VpnError:
                pass
        return {"groups": groups, "mode": mode, "current": current}

    @staticmethod
    def _last_delay(node: Any) -> int:
        if not isinstance(node, dict):
            return 0
        history = node.get("history")
        if isinstance(history, list) and history:
            last = history[-1]
            if isinstance(last, dict):
                try:
                    return int(last.get("delay") or 0)
                except (TypeError, ValueError):
                    return 0
        return 0

    def test_delays(self, group: str = "") -> Dict[str, Any]:
        proxies = self._api("GET", "/proxies", timeout=4)
        names: List[str]
        if group:
            item = proxies.get(group)
            if not isinstance(item, dict):
                raise VpnError("策略组不存在：%s" % group)
            names = [str(x) for x in (item.get("all") or [])]
        else:
            names = [str(name) for name, item in proxies.items()
                     if isinstance(item, dict)
                     and str(item.get("type") or "").lower() not in SELECTOR_TYPES | {"direct", "reject", "compatible"}]
        names = names[:80]
        if not names:
            return {"delays": {}, "errors": {}}
        delay_url = urllib.parse.quote("http://www.gstatic.com/generate_204", safe="")

        def probe(name: str) -> Tuple[str, int]:
            path = "/proxies/%s/delay?timeout=3000&url=%s" % (
                urllib.parse.quote(name, safe=""), delay_url)
            try:
                result = self._api("GET", path, timeout=8)
                return name, int(result.get("delay") or 0)
            except (VpnError, TypeError, ValueError):
                return name, 0

        delays: Dict[str, int] = {}
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(probe, name) for name in names]
            for future in as_completed(futures):
                try:
                    name, delay = future.result()
                except Exception:  # noqa: BLE001
                    continue
                delays[name] = delay
        with self._cache_lock:
            self._delays.update(delays)
        self._emit("vpn_delays", group=group, delays=delays)
        return {"delays": delays, "errors": {k: "超时" for k, v in delays.items() if not v}}

    def _global_name(self) -> str:
        """global 模式下默认策略组的名字（GLOBAL 默认取它的当前节点）。"""
        try:
            return pick_default_group(self._read_sub_config())
        except Exception:  # noqa: BLE001
            return "PROXY"

    def _set_global(self, node: str, proxies: Optional[Dict[str, Any]] = None) -> bool:
        """把 GLOBAL 切到指定节点；节点不在 GLOBAL 里时尝试取该组当前节点。"""
        node = str(node or "").strip()
        if not node:
            return False
        if proxies is None:
            proxies = self._api("GET", "/proxies", timeout=4)
        item = proxies.get("GLOBAL")
        if not isinstance(item, dict):
            return False
        allowed = [str(x) for x in (item.get("all") or [])]
        if node not in allowed:
            nested = proxies.get(node)
            target = str(nested.get("now") or "") if isinstance(nested, dict) else ""
            if target and target in allowed:
                node = target
            else:
                return False
        if str(item.get("now") or "") == node:
            return True
        self._api("PUT", "/proxies/GLOBAL", {"name": node})
        return True

    def _ensure_global(self, proxies: Optional[Dict[str, Any]] = None) -> str:
        """global 模式下 GLOBAL 还是 DIRECT/REJECT 时，把它切到默认组当前选的节点。"""
        try:
            if proxies is None:
                proxies = self._api("GET", "/proxies", timeout=4)
            mode = str(self._api("GET", "/configs", timeout=2).get("mode") or "")
        except VpnError:
            return ""
        if mode != "global":
            return ""
        item = proxies.get("GLOBAL")
        if not isinstance(item, dict):
            return ""
        now = str(item.get("now") or "")
        if now and now not in ("DIRECT", "REJECT"):
            return now
        default_name = self._global_name()
        selection = dict(self._settings.get("last_selection") or {})
        group_item = proxies.get(default_name)
        candidates: List[str] = []
        for cand in (selection.get(default_name),
                     (group_item or {}).get("now") if isinstance(group_item, dict) else ""):
            text = str(cand or "")
            if text and text not in candidates:
                candidates.append(text)
        if isinstance(group_item, dict):
            for cand in group_item.get("all") or []:
                text = str(cand)
                if text and text not in candidates:
                    candidates.append(text)
        allowed = [str(x) for x in (item.get("all") or [])]
        for cand in candidates:
            if cand in ("DIRECT", "REJECT") or cand not in allowed:
                continue
            try:
                self._api("PUT", "/proxies/GLOBAL", {"name": cand})
            except VpnError:
                continue
            with self._cache_lock:
                self._live_cache = None
            self.log.info("全局模式已把 GLOBAL 指向 %s", cand)
            return cand
        return ""

    def select(self, group: str, node: str) -> Dict[str, Any]:
        group = str(group or "").strip()
        node = str(node or "").strip()
        if not group or not node:
            raise VpnError("策略组和节点不能为空")
        proxies = self._api("GET", "/proxies", timeout=4)
        item = proxies.get(group)
        if not isinstance(item, dict):
            raise VpnError("策略组不存在：%s" % group)
        allowed = [str(x) for x in (item.get("all") or [])]
        if allowed and node not in allowed:
            raise VpnError("节点不在策略组中：%s" % node)
        self._api("PUT", "/proxies/%s" % urllib.parse.quote(group, safe=""), {"name": node})
        global_synced = False
        try:
            mode = str(self._api("GET", "/configs", timeout=2).get("mode") or "")
        except VpnError:
            mode = str(self._settings.get("mode") or "")
        if mode == "global" and node not in ("DIRECT", "REJECT"):
            try:
                global_synced = self._set_global(node, proxies)
            except VpnError:
                global_synced = False
        with self._cache_lock:
            self._live_cache = None
        selection = dict(self._settings.get("last_selection") or {})
        selection[group] = node
        self._settings["last_selection"] = selection
        self._save_settings()
        return {"group": group, "node": node, "global": global_synced}

    def apply_saved_selection(self) -> Dict[str, str]:
        """内核重启后把用户上次选的节点恢复回去（节点已不存在的跳过）。"""
        selection = dict(self._settings.get("last_selection") or {})
        try:
            proxies = self._api("GET", "/proxies", timeout=4)
        except VpnError:
            return {}
        applied: Dict[str, str] = {}
        if selection:
            for group, node in selection.items():
                item = proxies.get(group)
                if not isinstance(item, dict):
                    continue
                if node not in [str(x) for x in (item.get("all") or [])]:
                    continue
                if str(item.get("now") or "") == node:
                    continue
                try:
                    self._api("PUT", "/proxies/%s" % urllib.parse.quote(group, safe=""),
                              {"name": node})
                    applied[group] = node
                except VpnError:
                    continue
        try:
            # 即使没有保存过节点，global 模式下 GLOBAL 默认 DIRECT 也要切到默认组节点。
            self._ensure_global(proxies)
        except Exception:  # noqa: BLE001 - 同步 GLOBAL 失败不影响其它恢复
            self.log.debug("同步 GLOBAL 失败", exc_info=True)
        if applied:
            with self._cache_lock:
                self._live_cache = None
            self.log.info("已恢复上次选择的节点：%s", applied)
        return applied

    def best_nodes(self, group: str = "") -> Dict[str, Any]:
        """测速并为每个策略组挑最快的节点。"""
        if not self.is_running():
            raise VpnError("VPN 未运行，无法测速")
        result = self.test_delays(group)
        delays = {k: int(v) for k, v in (result.get("delays") or {}).items() if int(v or 0) > 0}
        if not delays:
            raise VpnError("所有节点测速都超时，可能是线路问题，请稍后重试")
        if group:
            groups = [str(group)]
        else:
            groups = []
            try:
                for item in self.nodes().get("groups") or []:
                    if item.get("all"):
                        groups.append(str(item["name"]))
            except VpnError:
                groups = []
        selected: Dict[str, str] = {}
        try:
            proxies = self._api("GET", "/proxies", timeout=4)
        except VpnError:
            proxies = {}
        for name in groups:
            item = proxies.get(name)
            if not isinstance(item, dict):
                continue
            members = [str(x) for x in (item.get("all") or [])]
            candidates = [(delays[m], m) for m in members if m in delays]
            if not candidates:
                continue
            candidates.sort()
            try:
                self.select(name, candidates[0][1])
                selected[name] = candidates[0][1]
            except VpnError:
                continue
        if not selected:
            raise VpnError("没有可切换的策略组（节点可能都在直连/拒绝组里）")
        try:
            if str(self._api("GET", "/configs", timeout=2).get("mode") or "") == "global":
                default_name = self._global_name()
                if default_name in selected:
                    self._set_global(selected[default_name])
        except VpnError:
            pass
        self._progress_cb("best", 100, "已切换到最快节点：%s" % "、".join(
            "%s→%s" % (g, n) for g, n in selected.items()))
        self._emit("vpn", action="best", ok=True, selected=selected)
        return {"selected": selected, "delays": delays}

    def set_mode(self, mode: str) -> Dict[str, Any]:
        mode = str(mode or "").strip().lower()
        if mode not in ("rule", "global", "direct"):
            raise VpnError("模式必须是 rule/global/direct")
        self._api("PATCH", "/configs", {"mode": mode})
        with self._cache_lock:
            self._live_cache = None
        self._settings["mode"] = mode
        self._save_settings()
        if mode == "global":
            try:
                self._ensure_global()
            except VpnError:
                pass
        return {"mode": mode}

    def set_settings(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(payload, dict):
            raise VpnError("参数必须是 JSON 对象")
        with self._op_lock:
            self._reload_settings_if_changed()
            changed = False
            if "port" in payload:
                try:
                    port = int(payload["port"])
                except (TypeError, ValueError):
                    raise VpnError("端口必须是整数")
                if not (1024 <= port <= 65535):
                    raise VpnError("端口范围应为 1024-65535")
                self._settings["port"] = port
                changed = True
            if "controller_port" in payload:
                try:
                    cport = int(payload["controller_port"])
                except (TypeError, ValueError):
                    raise VpnError("控制端口必须是整数")
                if not (1024 <= cport <= 65535):
                    raise VpnError("控制端口范围应为 1024-65535")
                self._settings["controller_port"] = cport
                changed = True
            if "mirror" in payload:
                mirror = str(payload["mirror"] or "auto").strip() or "auto"
                if mirror not in ("auto", "direct") and not mirror.startswith(("http://", "https://")):
                    raise VpnError("镜像必须是 auto/direct 或 http(s) 地址")
                self._settings["mirror"] = mirror
                changed = True
            for key in ("tun", "system_proxy", "auto_start", "auto_restart",
                    "resume_on_start", "stop_on_exit"):
                if key in payload:
                    self._settings[key] = bool(payload[key])
                    changed = True
            if "sub_auto_update_hours" in payload:
                try:
                    hours = int(payload["sub_auto_update_hours"])
                except (TypeError, ValueError):
                    raise VpnError("订阅自动更新间隔必须是整数小时")
                if not (0 <= hours <= 168):
                    raise VpnError("订阅自动更新间隔应在 0-168 小时之间")
                self._settings["sub_auto_update_hours"] = hours
                changed = True
            if changed:
                self._save_settings()
            return self.status()

    def open_dir(self) -> str:
        return str(self.state_dir)

    def log_tail(self, lines: int = 80) -> str:
        try:
            with open(self.log_path, "r", encoding="utf-8", errors="replace") as fh:
                data = fh.readlines()
        except OSError:
            return ""
        return "".join(data[-max(1, int(lines)):])

    # -- 诊断 ---------------------------------------------------------------
    def _public_ip(self, proxy: str = "") -> Tuple[str, str]:
        try:
            status, _headers, raw = http_get_streamed(
                TRACE_URL, connect_timeout=8.0, stall_timeout=10.0, deadline=18.0,
                max_bytes=64 * 1024, proxy=proxy)
        except VpnError as exc:
            return "", str(exc)
        if status >= 400:
            return "", "HTTP %s" % status
        for line in raw.decode("utf-8", "replace").splitlines():
            if line.startswith("ip="):
                return line[3:].strip(), ""
        return "", "返回内容里没有 ip 字段"

    def diagnose(self) -> Dict[str, Any]:
        """网络体检：把「为什么没网」拆成能逐条看的检查项。"""
        checks: List[Dict[str, Any]] = []

        def add(name: str, ok: bool, detail: str) -> None:
            checks.append({"name": str(name), "ok": bool(ok), "detail": str(detail)})

        status = self.status()
        running = bool(status.get("running"))
        port = int(status.get("port") or 0)
        add("内核文件", bool(status.get("installed")),
            "%s（%s）" % (status.get("version") or "未安装", status.get("exe") or ""))
        add("内核进程", running,
            "运行中 pid=%s，端口 %s" % (status.get("pid"), port) if running else "未运行")
        api_ok = False
        if running:
            try:
                info = self._api("GET", "/version", timeout=3)
                api_ok = True
                api_detail = "正常（%s）" % (info.get("version") or "?")
            except VpnError as exc:
                api_detail = str(exc)
            # 没运行时不单列这一项，上面「内核进程」已经说明问题
            add("控制台 API", api_ok, api_detail)
        proxy = status.get("system_proxy") or {}
        if proxy.get("enabled"):
            add("系统代理", bool(proxy.get("ours")),
                "已开启 %s%s" % (proxy.get("server") or "", "（本模块设置）"
                                 if proxy.get("ours") else "（不是本模块设置的地址）"))
        elif status.get("tun"):
            add("系统代理", True, "未开启（TUN 模式接管全部流量，无需系统代理）")
        else:
            add("系统代理", False, "未开启（System Proxy 模式下浏览器不会走代理）")
        sub = self.subscription_summary()
        if sub.get("set"):
            add("订阅", bool(sub.get("proxies") or sub.get("providers")),
                "%s 个节点 / %s 个策略组，更新于 %s" % (
                    sub.get("proxies") or 0, sub.get("groups") or 0,
                    sub.get("updated_at") or "未知"))
        else:
            add("订阅", False, "尚未导入订阅")
        current = str(status.get("current") or "")
        if running:
            add("当前节点", bool(current), current or "没有选中节点")

        direct, direct_err = self._public_ip("")
        add("直连出口", bool(direct), direct or direct_err)
        proxy_ip = ""
        proxy_err = ""
        if running and port:
            proxy_ip, proxy_err = self._public_ip("http://127.0.0.1:%d" % port)
            add("代理出口", bool(proxy_ip), proxy_ip or proxy_err)
        same = bool(direct and proxy_ip and direct == proxy_ip)
        if running and (direct or proxy_ip):
            add("出口一致性", not same,
                "代理出口与直连相同，流量可能没走代理（规则直连或 Mode=direct）"
                if same else "代理出口与直连不同，流量确实走了代理")

        ok = bool(status.get("installed") and running and api_ok and sub.get("set")
                  and (sub.get("proxies") or sub.get("providers")) and not same)
        lines = ["禁漫 HUD · VPN 诊断", "时间：%s" % _now(), ""]
        for item in checks:
            lines.append("%s %s：%s" % ("✔" if item["ok"] else "✘", item["name"], item["detail"]))
        if ok:
            lines.append("")
            lines.append("结论：链路正常，代理流量已生效。")
        else:
            lines.append("")
            lines.append("结论：发现异常，按上面 ✘ 的条目处理；出口 IP 相同说明规则把流量放回了直连。")
        return {
            "ok": ok,
            "generated_at": _now(),
            "checks": checks,
            "exit": {"direct": direct, "proxy": proxy_ip, "same": same,
                     "error": "; ".join(x for x in (direct_err, proxy_err) if x)},
            "report": "\n".join(lines),
        }

    # -- 状态 ---------------------------------------------------------------
    def status(self) -> Dict[str, Any]:
        self._reload_settings_if_changed()
        info = self._run_info()
        running = bool(info and pid_alive(int(info.get("pid") or 0), info.get("exe")))
        if info and not running and not self._busy:
            self._remove_run()
            info = None
        port = int(info["port"]) if running and info else int(self._settings.get("port") or 7890)
        controller_port = int(info["controller_port"]) if running and info else int(
            self._settings.get("controller_port") or 9090)
        mode = str(self._settings.get("mode") or "rule")
        current = ""
        if running and info:
            live = self._live_state(info)
            mode = live.get("mode") or mode
            current = live.get("current") or ""
        system_proxy = read_system_proxy()
        support = self.tun_support()
        current_server = str(system_proxy.get("server") or "")
        saved_server = str(self._settings.get("proxy_server") or "")
        proxy_ours = is_same_proxy(current_server, port) or bool(
            saved_server and saved_server.lower() in current_server.lower())
        return {
            "installed": self.installed(),
            "version": self.version,
            "exe": str(self.exe_path or ""),
            "running": running,
            "pid": int(info["pid"]) if running and info else 0,
            "uptime": int(time.time() - int(info.get("started_at") or time.time())) if running and info else 0,
            "port": port,
            "controller_port": controller_port,
            "mode": mode,
            "current": current,
            "system_proxy": {
                "enabled": bool(system_proxy.get("enabled")),
                "server": str(system_proxy.get("server") or ""),
                "ours": bool(proxy_ours),
                "owned": bool(self._settings.get("proxy_owned")),
                "error": str(system_proxy.get("error") or ""),
            },
            "proxy_owned": bool(self._settings.get("proxy_owned")),
            "subscription": self.subscription_summary(),
            "tun": bool(self._settings.get("tun")),
            "tun_support": support,
            "system_proxy_setting": bool(self._settings.get("system_proxy")),
            "admin": bool(support.get("admin")),
            "busy": self._busy,
            "progress": dict(self._progress) if self._progress else None,
            "last_error": str(self._settings.get("last_error") or ""),
            "mirror": str(self._settings.get("mirror") or "auto"),
            "workdir": str(self.work_dir),
            "log": str(self.log_path),
            "downloads": str(self.download_dir),
            "config": str(self.config_path),
            "stop_on_exit": bool(self._settings.get("stop_on_exit")),
            "auto_start": bool(self._settings.get("auto_start")),
            "auto_restart": bool(self._settings.get("auto_restart")),
            "autostart": self.autostart_enabled(),
            "resume_on_start": bool(self._settings.get("resume_on_start", True)),
            "resume_pending": bool(self._settings.get("resume_pending")),
            "last_selection": dict(self._settings.get("last_selection") or {}),
            "owner": str((info or {}).get("owner") or ""),
        }
