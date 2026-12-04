# -*- coding: utf-8 -*-
"""内置 jmcomic 内核库的版本检查与更新（纯标准库，HUD 与命令行脚本共用）。

HUD 运行时导入的是仓库里的 ``src/jmcomic``，不是 site-packages 里的那份。
所以「用上游最新的库」= 把 PyPI 最新发布版 wheel 里的 ``jmcomic/`` 覆盖进 ``src/jmcomic``。
覆盖前会把旧目录备份到 ``.hud/backup/jmcomic-<版本>-<时间>/``，可直接拷回来回滚。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import tempfile
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable, Dict, Optional

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "jmcomic"
BACKUP_DIR = ROOT / ".hud" / "backup"
PYPI_JSON = "https://pypi.org/pypi/jmcomic/json"
LOCAL_PROXY = "http://127.0.0.1:7890"
USER_AGENT = "jmcomic-hud-core-update/1.0"

Progress = Optional[Callable[[str, int, str], None]]


def local_version(src: Optional[Path] = None) -> str:
    init = Path(src or SRC) / "__init__.py"
    try:
        text = init.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "?"
    match = re.search(r"__version__\s*=\s*['\"]([^'\"]+)['\"]", text)
    return match.group(1) if match else "?"


def version_key(text: str) -> tuple:
    parts = []
    for chunk in str(text or "").strip().split("."):
        chunk = re.split(r"[^0-9]", chunk, 1)[0]
        if not chunk:
            break
        parts.append(int(chunk))
    return tuple(parts) or (0,)


def _proxy_alive(address: str, timeout: float = 0.3) -> bool:
    try:
        parsed = urllib.parse.urlsplit(address)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 7890
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def resolve_proxy(explicit: str = "") -> str:
    explicit = (explicit or "").strip()
    if explicit:
        return explicit
    env = (os.environ.get("JM_UPDATE_PROXY") or "").strip()
    if env:
        return env
    if _proxy_alive(LOCAL_PROXY):
        return LOCAL_PROXY
    return ""


def _opener(proxy: str):
    if proxy:
        handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy})
    else:
        handler = urllib.request.ProxyHandler({})  # 显式直连，忽略系统代理设置
    return urllib.request.build_opener(handler)


def _get(url: str, proxy: str, timeout: float = 40.0) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with _opener(proxy).open(request, timeout=timeout) as response:
        return response.read()


def _get_with_fallback(url: str, proxy: str, timeout: float = 40.0) -> bytes:
    """先用代理（若有），失败再直连一次；都没有就把最后一次错误抛出去。"""
    errors = []
    for candidate in ([proxy, ""] if proxy else [""]):
        try:
            return _get(url, candidate, timeout=timeout)
        except Exception as exc:  # noqa: BLE001 - 网络错误种类很多，统一汇总
            errors.append("%s%s" % ("（代理）" if candidate else "（直连）", exc))
    raise OSError("; ".join(errors) or "请求失败")


def _wheel_url(info: Dict, version: str) -> str:
    files = (info.get("releases") or {}).get(version) or []
    for item in files:
        if str(item.get("filename", "")).endswith(".whl"):
            return item["url"]
    for item in info.get("urls") or []:
        if str(item.get("filename", "")).endswith(".whl"):
            return item["url"]
    raise ValueError("PyPI 上没有 %s 的 wheel 包" % version)


def latest(proxy: str = "", timeout: float = 40.0) -> Dict:
    """查询 PyPI 最新发布版；返回 {version, url, error}。"""
    try:
        raw = _get_with_fallback(PYPI_JSON, proxy, timeout=timeout)
        info = json.loads(raw.decode("utf-8"))
        version = str(info["info"]["version"])
        return {"version": version, "url": _wheel_url(info, version), "error": ""}
    except Exception as exc:  # noqa: BLE001
        return {"version": "", "url": "", "error": str(exc)}


def check(proxy: str = "", timeout: float = 40.0) -> Dict:
    """对比本地与 PyPI，返回 HUD 需要的完整信息。"""
    proxy = resolve_proxy(proxy)
    current = local_version()
    found = latest(proxy, timeout=timeout)
    newer = bool(found["version"]) and version_key(found["version"]) > version_key(current)
    return {
        "local": current,
        "latest": found["version"],
        "newer": newer,
        "url": found["url"],
        "error": found["error"],
        "proxy": proxy,
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


def _wheel_version(package: Path) -> str:
    init = package / "__init__.py"
    match = re.search(r"__version__\s*=\s*['\"]([^'\"]+)['\"]", init.read_text(encoding="utf-8", errors="replace"))
    return match.group(1) if match else "?"


def _extract(wheel: Path, into: Path) -> Path:
    with zipfile.ZipFile(wheel) as archive:
        names = [n for n in archive.namelist() if n.startswith("jmcomic/") and not n.endswith("/")]
        if not names:
            raise ValueError("wheel 里没有 jmcomic/ 包")
        # 只解包 jmcomic/ 里的文件：wheel 里还有 dist-info 之类的条目，
        # 之前用 extractall() 会把它们一起写到临时目录里，白占空间也没人用。
        into.mkdir(parents=True, exist_ok=True)
        for name in names:
            archive.extract(name, into)
    package = into / "jmcomic"
    if not (package / "__init__.py").is_file():
        raise ValueError("解包后找不到 jmcomic/__init__.py")
    return package


def _backup(src: Path, backup_dir: Path) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    target = backup_dir / ("jmcomic-%s-%s" % (local_version(src), time.strftime("%Y%m%d-%H%M%S")))
    shutil.copytree(src, target)
    return target


def _replace(src: Path, package: Path) -> None:
    """用 package 的内容替换 src（失败时旧版本原样保留）。

    Windows 没法原子地「换掉一个目录」，所以分三步：先把新树完整铺到旁边的
    ``<name>.new-<pid>``（这一步失败时 src 一点没动），再把旧树改名为
    ``<name>.old-<pid>``，最后把新树改名成 src；改名失败就把旧树改回来。
    这样最坏情况也只是留下一个待清理目录，不会出现「src 被掏空成半成品、
    HUD 下次启动直接 import 失败」。
    """
    parent = src.parent
    staging = parent / ("%s.new-%d" % (src.name, os.getpid()))
    old = parent / ("%s.old-%d" % (src.name, os.getpid()))
    for leftover in (staging, old):
        if leftover.exists():
            shutil.rmtree(leftover, ignore_errors=True)
    try:
        shutil.copytree(package, staging)
        init = staging / "__init__.py"
        if not init.is_file():
            raise ValueError("新内核库缺少 jmcomic/__init__.py，已放弃覆盖")
        if "__version__" not in init.read_text(encoding="utf-8", errors="replace"):
            raise ValueError("新内核库的 __init__.py 里没有 __version__，已放弃覆盖")
        if not src.exists():
            os.replace(staging, src)
            return
        os.replace(src, old)
        try:
            os.replace(staging, src)
        except Exception:
            try:
                os.replace(old, src)
            except Exception:
                raise OSError(
                    "覆盖内核库失败，且旧版本退回失败；旧文件仍在 %s，"
                    "可手动改名为 %s（或从备份目录恢复）" % (old, src))
            raise
        shutil.rmtree(old, ignore_errors=True)
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        if old.exists() and src.exists():
            shutil.rmtree(old, ignore_errors=True)


def apply(
    version: str = "",
    *,
    proxy: str = "",
    progress: Progress = None,
    src: Optional[Path] = None,
    backup_dir: Optional[Path] = None,
    force: bool = False,
    timeout: float = 40.0,
) -> Dict:
    """下载并覆盖内置内核库。

    返回 {ok, changed, before, after, backup, version, error}。
    失败不抛异常（HUD 里调用更省事），错误放在 error 里。
    """
    src = Path(src or SRC)
    backup_dir = Path(backup_dir or BACKUP_DIR)

    def report(stage: str, percent: int, message: str) -> None:
        if progress:
            try:
                progress(stage, percent, message)
            except Exception:  # noqa: BLE001 - 进度回调不许影响更新
                pass

    result = {"ok": False, "changed": False, "before": local_version(src), "after": "", "backup": "", "version": "", "error": ""}
    try:
        proxy = resolve_proxy(proxy)
        report("core", 3, "正在查询 PyPI 上的最新版本…")
        found = latest(proxy, timeout=timeout)
        if found["error"]:
            result["error"] = "查询 PyPI 失败：%s" % found["error"]
            return result
        target = (version or found["version"]).strip()
        result["version"] = target
        if not force and version_key(target) <= version_key(result["before"]):
            result.update(ok=True, changed=False, after=result["before"])
            report("core", 100, "已经是最新版本 %s" % result["before"])
            return result

        report("core", 8, "正在下载 %s…" % target)
        with tempfile.TemporaryDirectory() as tmp:
            wheel = Path(tmp) / "jmcomic.whl"
            info = json.loads(_get_with_fallback(PYPI_JSON, proxy, timeout=timeout).decode("utf-8"))
            url = _wheel_url(info, target)
            raw = _get_with_fallback(url, proxy, timeout=180)
            wheel.write_bytes(raw)
            report("core", 55, "下载完成（%.1f MB），正在校验…" % (len(raw) / 1048576.0))
            package = _extract(wheel, Path(tmp) / "unpacked")
            incoming = _wheel_version(package)
            # 不论版本是用户指定还是 PyPI 最新，都要和实际解包出来的 wheel 对一遍：
            # 以前只在「用户指定版本」时校验，走「更新到最新」这条路时会静默装错版本。
            if version_key(incoming) != version_key(target):
                raise ValueError("wheel 版本 %s 与请求的 %s 不一致" % (incoming, target))

            report("core", 70, "正在备份当前版本 %s…" % result["before"])
            saved = _backup(src, backup_dir) if src.is_dir() else None
            result["backup"] = str(saved or "")
            report("core", 82, "正在覆盖 src\\jmcomic…")
            _replace(src, package)
            result["after"] = local_version(src)
            result.update(ok=True, changed=True)
            report("core", 100, "已更新到 %s，重启 HUD 后生效" % result["after"])
        return result
    except Exception as exc:  # noqa: BLE001
        result["error"] = str(exc)
        return result
