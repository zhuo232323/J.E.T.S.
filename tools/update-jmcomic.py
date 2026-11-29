# -*- coding: utf-8 -*-
"""把 HUD 内置的 jmcomic 内核库更新到上游最新发布版。

HUD 运行时用的是仓库里的 `src/jmcomic`（不是 site-packages 里的那份），
所以「用到上游最新的库」= 把 PyPI 上最新 wheel 里的 `jmcomic/` 覆盖进来。

用法（在仓库根目录）：

    .venv\\Scripts\\python.exe tools\\update-jmcomic.py            # 只检查，不改文件
    .venv\\Scripts\\python.exe tools\\update-jmcomic.py --apply    # 检查并覆盖
    .venv\\Scripts\\python.exe tools\\update-jmcomic.py --apply --version 2.7.13
    .venv\\Scripts\\python.exe tools\\update-jmcomic.py --apply --proxy http://127.0.0.1:7890

覆盖前会把旧版本整目录备份到 `.hud/backup/jmcomic-<版本>-<时间>/`，
出问题直接把备份拷回 `src/jmcomic` 即可回滚。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "jmcomic"
BACKUP_DIR = ROOT / ".hud" / "backup"
PYPI_JSON = "https://pypi.org/pypi/jmcomic/json"


def local_version() -> str:
    text = (SRC / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r"__version__\s*=\s*['\"]([^'\"]+)['\"]", text)
    return match.group(1) if match else "0.0.0"


def version_key(text: str) -> tuple:
    """把 2.7.12 这种版本号变成可比较的元组；非数字段按 0 处理。"""
    parts = []
    for chunk in re.split(r"[.+-]", text.strip()):
        if chunk.isdigit():
            parts.append(int(chunk))
        else:
            break
    return tuple(parts) or (0,)


def opener(proxy: str):
    handlers = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    else:
        handlers.append(urllib.request.ProxyHandler({}))  # 忽略系统代理设置，直连
    return urllib.request.build_opener(*handlers)


def fetch_json(proxy: str) -> dict:
    request = urllib.request.Request(PYPI_JSON, headers={"User-Agent": "jmcomic-hud-updater"})
    with opener(proxy).open(request, timeout=40) as response:
        return json.loads(response.read().decode("utf-8"))


def wheel_url(info: dict, version: str) -> str:
    files = info.get("releases", {}).get(version) or []
    if not files:  # 老版本可能不在 releases 里，退回 urls
        files = [item for item in info.get("urls", []) if version in item.get("filename", "")]
    for item in files:
        if item.get("filename", "").endswith(".whl"):
            return item["url"]
    raise SystemExit("PyPI 上没有 %s 的 wheel 包" % version)


def download(url: str, target: Path, proxy: str) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": "jmcomic-hud-updater"})
    with opener(proxy).open(request, timeout=120) as response, open(target, "wb") as handle:
        shutil.copyfileobj(response, handle)


def extract_package(wheel: Path, into: Path) -> Path:
    with zipfile.ZipFile(wheel) as archive:
        names = [n for n in archive.namelist() if n.startswith("jmcomic/") and not n.endswith("/")]
        if not names:
            raise SystemExit("wheel 里没有 jmcomic/ 包，可能不是预期的构建产物")
        archive.extractall(into)
    package = into / "jmcomic"
    if not (package / "__init__.py").is_file():
        raise SystemExit("解包后找不到 jmcomic/__init__.py")
    return package


def backup() -> Path:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    target = BACKUP_DIR / ("jmcomic-%s-%s" % (local_version(), time.strftime("%Y%m%d-%H%M%S")))
    shutil.copytree(SRC, target)
    return target


def replace(package: Path) -> None:
    for child in SRC.iterdir():
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()
    for child in package.iterdir():
        destination = SRC / child.name
        if child.is_dir():
            shutil.copytree(child, destination)
        else:
            shutil.copy2(child, destination)


def refresh_git_index() -> None:
    """覆盖后文件内容一致但 mtime 变了，git 会先报一堆 M；顺手刷新一下索引。"""
    try:
        subprocess.run(
            ["git", "update-index", "-q", "--refresh"],
            cwd=str(ROOT),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=60,
        )
    except Exception:  # 没装 git / 不是仓库都不影响更新本身
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description="更新 HUD 内置的 jmcomic 内核库")
    parser.add_argument("--apply", action="store_true", help="真正覆盖 src/jmcomic（默认只检查）")
    parser.add_argument("--version", default="", help="指定要安装的版本，默认取 PyPI 最新版")
    parser.add_argument("--proxy", default=os.environ.get("JM_UPDATE_PROXY", ""), help="HTTP 代理，例如 http://127.0.0.1:7890")
    args = parser.parse_args()

    if not SRC.is_dir():
        raise SystemExit("找不到 %s，请在仓库根目录运行" % SRC)

    current = local_version()
    print("本地 jmcomic: %s" % current)

    info = fetch_json(args.proxy)
    latest = args.version or info["info"]["version"]
    print("PyPI 最新   : %s" % info["info"]["version"])
    if args.version:
        print("指定安装    : %s" % latest)

    if not args.apply and version_key(latest) <= version_key(current):
        print("已经是最新（或更新），无需覆盖。加 --apply 可强制重装同一版本。")
        return 0

    url = wheel_url(info, latest)
    with tempfile.TemporaryDirectory() as tmp:
        wheel = Path(tmp) / "jmcomic.whl"
        print("下载        : %s" % url)
        download(url, wheel, args.proxy)
        package = extract_package(wheel, Path(tmp) / "unpacked")
        incoming = package / "__init__.py"
        text = incoming.read_text(encoding="utf-8")
        match = re.search(r"__version__\s*=\s*['\"]([^'\"]+)['\"]", text)
        incoming_version = match.group(1) if match else "?"

        if not args.apply:
            print("wheel 版本  : %s" % incoming_version)
            print("（只检查模式，没有改文件；加 --apply 覆盖）")
            return 0

        saved = backup()
        print("已备份到    : %s" % saved)
        replace(package)
        refresh_git_index()
        print("已覆盖      : %s -> %s" % (current, local_version()))
        print()
        print("接下来请验证：")
        print("  1) %s -c \"import jmcomic; print(jmcomic.__version__)\"" % sys.executable)
        print("  2) %s tests\\manual\\run_all.py" % sys.executable)
        print("  3) 打开 HUD，下载 1 本、跑一次定时任务，看进度与 VPN 是否正常")
        print("回滚：把 %s 拷回 src\\jmcomic 即可" % saved)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
