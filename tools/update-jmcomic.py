# -*- coding: utf-8 -*-
"""检查 / 更新 HUD 内置的 jmcomic 内核库（命令行入口）。

真正的逻辑在 ``hud/core_update.py``，HUD 界面上的「检查更新」按钮走的是同一套代码。

用法（在仓库根目录）：

    .venv\\Scripts\\python.exe tools\\update-jmcomic.py             # 只检查
    .venv\\Scripts\\python.exe tools\\update-jmcomic.py --apply     # 检查并覆盖
    .venv\\Scripts\\python.exe tools\\update-jmcomic.py --apply --version 2.7.13
    .venv\\Scripts\\python.exe tools\\update-jmcomic.py --apply --proxy http://127.0.0.1:7890

覆盖前会把旧版本整目录备份到 ``.hud/backup/jmcomic-<版本>-<时间>/``。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hud import core_update  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="检查/更新 HUD 内置的 jmcomic 内核库")
    parser.add_argument("--apply", action="store_true", help="真正覆盖 src/jmcomic（默认只检查）")
    parser.add_argument("--version", default="", help="指定要安装的版本，默认取 PyPI 最新版")
    parser.add_argument("--proxy", default="", help="HTTP 代理；缺省读 JM_UPDATE_PROXY，再缺省探测 127.0.0.1:7890")
    parser.add_argument("--force", action="store_true", help="即使版本相同也重新覆盖")
    args = parser.parse_args()

    if not core_update.SRC.is_dir():
        raise SystemExit("找不到 %s，请在仓库根目录运行" % core_update.SRC)

    found = core_update.check(args.proxy)
    print("本地 jmcomic: %s" % found["local"])
    print("PyPI 最新   : %s" % (found["latest"] or "查询失败"))
    if found.get("proxy"):
        print("使用代理    : %s" % found["proxy"])
    if found["error"]:
        print("查询失败    : %s" % found["error"])
        return 1
    if not found["newer"] and not args.version:
        print("已经是最新（或更新），无需覆盖。加 --apply --force 可强制重装。")
        if not args.apply:
            return 0

    def show(stage: str, percent: int, message: str) -> None:
        print("  [%3d%%] %s" % (percent, message))

    result = core_update.apply(
        args.version,
        proxy=args.proxy,
        progress=show,
        force=args.force or bool(args.version),
    )
    if result["error"]:
        print("更新失败    : %s" % result["error"])
        return 1
    if not result["changed"]:
        print("未改动      : 已经是 %s" % result["after"])
        return 0

    print("已备份到    : %s" % result["backup"])
    print("已覆盖      : %s -> %s" % (result["before"], result["after"]))
    print()
    print("接下来请验证：")
    print('  1) %s -c "import sys; sys.path.insert(0, \'src\'); import jmcomic; print(jmcomic.__version__)"' % sys.executable)
    print("  2) %s tests\\manual\\run_all.py" % sys.executable)
    print("  3) 打开 HUD，下载 1 本、跑一次定时任务，看进度与 VPN 是否正常")
    if result["backup"]:
        print("回滚：把 %s 拷回 src\\jmcomic 即可" % result["backup"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
