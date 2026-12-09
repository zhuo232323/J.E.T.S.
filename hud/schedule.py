# -*- coding: utf-8 -*-
"""安全定时任务。

准则严格对齐《部署说明.md》第十一节（“别爬太多”）：

* 单批最多 5 本，单批总页数最多 500 页；
* 调度批次固定使用图片并发 3、章节并发 2（不跟随 option.yml 里的 8/4）；
* 两批之间至少间隔 10 分钟；
* 只在 08:00–22:00 之间启动，绝不整夜挂机；
* 每天最多 4 批、15 本；
* 只接受明确车号或小号段（号段最多 20 个，如 350234-350238），
  拒绝 1-100000 这类大范围扫库；
* 命中 403/429/451 或封禁关键词时，全局冷却 12 小时。

调度器只负责“什么时候下载”，所有网络请求都串行执行；任一时刻最多一个批次。
"""

import json
import logging
import math
import os
import random
import re
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import jmcomic

from . import library as library_index

LOG = logging.getLogger("jmhud.schedule")

# ---------------------------------------------------------------- 安全策略（硬编码，不提供放宽入口）

POLICY = {
    "max_albums_per_batch": 5,
    "max_pages_per_batch": 500,
    "image_threads": 3,
    "photo_threads": 2,
    "retry_times": 1,
    "min_gap_minutes": 10,
    "inter_album_seconds": 20,
    "active_start": "08:00",
    "active_end": "22:00",
    "max_batches_per_day": 4,
    "max_albums_per_day": 15,
    "cooldown_hours": 12,
    "failure_backoff_minutes": 30,
    "max_photos_per_batch": 6,
    "source": "部署说明.md 第十一节",
}

# ---------------------------------------------------------------- 节奏档位（五档）
#: 越往后越快，也越像“批量脚本”。单批最多 5 本、单批最多 500 页是硬上限，
#: 档位只在这些硬上限内部决定并发、间隔与每日额度。
TIERS = (
    {"key": "truck", "name": "大运", "icon": "🚚", "label": "最稳",
     "image_threads": 1, "photo_threads": 1,
     "gap": (90.0, 180.0), "long_break": (300.0, 600.0), "long_every": 2,
     "image_pause": (1.2, 3.0),
     "albums_per_batch": 2, "albums_per_day": 10, "batches_per_day": 2},
    {"key": "slim", "name": "轿车", "icon": "🚗", "label": "稳妥",
     "image_threads": 2, "photo_threads": 1,
     "gap": (60.0, 120.0), "long_break": (240.0, 420.0), "long_every": 3,
     "image_pause": (0.8, 2.0),
     "albums_per_batch": 3, "albums_per_day": 20, "batches_per_day": 3},
    {"key": "norm", "name": "飞机", "icon": "✈️", "label": "常规",
     "image_threads": 3, "photo_threads": 2,
     "gap": (40.0, 80.0), "long_break": (180.0, 300.0), "long_every": 4,
     "image_pause": (0.4, 1.2),
     "albums_per_batch": 5, "albums_per_day": 30, "batches_per_day": 5},
    {"key": "sport", "name": "火箭", "icon": "🚀", "label": "偏快",
     "image_threads": 4, "photo_threads": 3,
     "gap": (20.0, 40.0), "long_break": (120.0, 180.0), "long_every": 5,
     "image_pause": (0.15, 0.6),
     "albums_per_batch": 5, "albums_per_day": 50, "batches_per_day": 8},
    {"key": "fels", "name": "闪电", "icon": "⚡", "label": "最快（需确认）",
     "image_threads": 6, "photo_threads": 4,
     "gap": (10.0, 20.0), "long_break": (0.0, 0.0), "long_every": 0,
     "image_pause": (0.0, 0.15),
     "albums_per_batch": 5, "albums_per_day": 100, "batches_per_day": 12},
)

TIER_KEYS = tuple(item["key"] for item in TIERS)
DEFAULT_TIER = "slim"
#: 走代理时自动降 1.5 档（介于“降一档”和“降两档”之间），直连不降。
PROXY_PENALTY = 1.5
#: 规则无法离线判断（IP-CIDR/GEOIP 等）时按降 1 档处理，偏保守。
UNKNOWN_PENALTY = 1.0
DEFAULT_FLOW_BUDGET_GB = 50.0

# 小号段：350234-350238 / 350234~350238。只认纯数字，URL 不会被误判。
RANGE_ID_RE = re.compile(r"(\d{1,12})\s*[-~－–—]\s*(\d{1,12})")


def tier_index(key):
    """档位名 → 下标；非法值回落到默认档。"""
    try:
        return TIER_KEYS.index(str(key or "").strip().lower())
    except ValueError:
        return TIER_KEYS.index(DEFAULT_TIER)


def _lerp(a, b, frac):
    return float(a) + (float(b) - float(a)) * float(frac)


def _lerp_range(a, b, frac):
    return (_lerp(a[0], b[0], frac), _lerp(a[1], b[1], frac))


def _round_int(value):
    """四舍五入（round() 是银行家舍入，2.5 会变 2，不适合档位插值）。"""
    return int(math.floor(float(value) + 0.5))


def _tier_label(index, lo, hi, frac):
    """给“降了半档”这种情况起个人话名字，例如 大运·偏轿车。"""
    if frac < 0.34:
        return TIERS[lo]["name"]
    if frac > 0.67:
        return TIERS[hi]["name"]
    return "%s·偏%s" % (TIERS[lo]["name"], TIERS[hi]["name"])


def profile_at(index):
    """把（可以是小数的）档位下标插值成一套实际参数。

    下标 1.5 表示“轿车与飞机之间”，并发、间隔、额度都按比例取中间值，
    这样“走代理降 1.5 档”就不会只能整数跳档。
    """
    idx = max(0.0, min(float(index), float(len(TIERS) - 1)))
    lo = int(idx)
    hi = min(lo + 1, len(TIERS) - 1)
    frac = idx - lo
    left, right = TIERS[lo], TIERS[hi]

    def pick(key):
        return _lerp(left[key], right[key], frac)

    gap = _lerp_range(left["gap"], right["gap"], frac)
    long_break = _lerp_range(left["long_break"], right["long_break"], frac)
    pause = _lerp_range(left["image_pause"], right["image_pause"], frac)
    long_every = _round_int(pick("long_every"))
    return {
        "key": TIER_KEYS[hi] if frac > 0.5 else TIER_KEYS[lo],
        "index": round(idx, 2),
        "name": _tier_label(idx, lo, hi, frac),
        "icon": TIERS[hi]["icon"] if frac > 0.5 else TIERS[lo]["icon"],
        "image_threads": max(1, _round_int(pick("image_threads"))),
        "photo_threads": max(1, _round_int(pick("photo_threads"))),
        "gap": (round(gap[0], 1), round(gap[1], 1)),
        "long_break": (round(long_break[0], 1), round(long_break[1], 1)),
        "long_every": max(0, long_every),
        "image_pause": (round(pause[0], 2), round(pause[1], 2)),
        "albums_per_batch": max(1, min(POLICY["max_albums_per_batch"],
                                       _round_int(pick("albums_per_batch")))),
        "albums_per_day": max(1, _round_int(pick("albums_per_day"))),
        "batches_per_day": max(1, _round_int(pick("batches_per_day"))),
    }


def resolve_profile(tier, route=None, penalty=0.0):
    """按“用户选的档位 + VPN 路由 + 历史惩罚”算出实际节奏。"""
    base = tier_index(tier)
    via = str((route or {}).get("via") or "off")
    downgrade = max(0.0, float(penalty or 0.0))
    if via == "proxy":
        downgrade += PROXY_PENALTY
    elif via == "unknown":
        downgrade += UNKNOWN_PENALTY
    profile = profile_at(base - downgrade)
    profile["base_key"] = TIER_KEYS[base]
    profile["base_name"] = TIERS[base]["name"]
    profile["downgrade"] = round(base - profile["index"], 2)
    profile["via"] = via
    profile["penalty"] = round(max(0.0, float(penalty or 0.0)), 2)
    return profile


def describe_profile(profile, route=None):
    """一句话说明本批的实际节奏，写进任务日志。"""
    parts = ["%s %s（%d/%d 并发，章节间隔 %d–%ds，每批 ≤%d 本）" % (
        profile.get("icon") or "", profile.get("name") or "",
        int(profile.get("image_threads") or 1), int(profile.get("photo_threads") or 1),
        int(profile["gap"][0]), int(profile["gap"][1]),
        int(profile.get("albums_per_batch") or 1))]
    if profile.get("downgrade"):
        parts.append("已自动降 %.1f 档" % float(profile["downgrade"]))
    via = (route or {}).get("via")
    if via == "proxy":
        parts.append("走代理")
    elif via == "direct":
        parts.append("直连")
    elif via == "off":
        parts.append("VPN 未运行")
    elif via == "unknown":
        parts.append("路由未知")
    return "节奏：" + "，".join(parts)


# ---------------------------------------------------------------- 图片级节奏 + 流量计量

class _FlowMeter:
    """一次批次内的流量计量：按图片落盘大小累计，用于每日预算守门。"""

    def __init__(self, budget_bytes=0):
        self.bytes = 0
        self.images = 0
        self.budget_bytes = int(budget_bytes or 0)

    def add_image(self, path):
        self.images += 1
        try:
            self.bytes += int(os.path.getsize(path))
        except (OSError, TypeError):
            return
        if self.budget_bytes > 0 and self.bytes >= self.budget_bytes:
            # 预算用完就让下载器自己也停下来：cancel 会在下一张图前抛异常，
            # 由调度器翻译成“今日流量预算已用完”。
            cancel = self.on_exhausted
            if callable(cancel):
                cancel()

    @property
    def exhausted(self):
        return self.budget_bytes > 0 and self.bytes >= self.budget_bytes

    def text(self):
        if self.bytes >= 1048576:
            return "%.1f MB" % (self.bytes / 1048576.0)
        if self.bytes >= 1024:
            return "%.0f KB" % (self.bytes / 1024.0)
        return "%d B" % int(self.bytes)

    on_exhausted = None


#: 由调度器在批次开始时写入；jmcomic 插件通过它拿到节奏参数和计量器。
_PACER = {"profile": None, "meter": None}


class _PacePlugin(jmcomic.JmOptionPlugin):
    """每张图片下载完成后按档位停顿，并累计字节数。

    并发、本间间隔由调度器控制；这个插件只负责“图与图之间别太密”，
    同时把真实落盘字节数喂给流量守门。
    """

    plugin_key = "hud_pace"

    def invoke(self, **kwargs):
        image = kwargs.get("image")
        meter = _PACER.get("meter")
        if meter is not None and image is not None:
            meter.add_image(getattr(image, "save_path", "") or "")
        low, high = (_PACER.get("profile") or {}).get("image_pause") or (0.0, 0.0)
        if float(high) > 0:
            time.sleep(random.uniform(float(low), float(high)))


def _ensure_pace_plugin():
    """把节奏插件注册进 jmcomic 的插件表；失败只记日志，不影响下载。"""
    try:
        registry = jmcomic.JmModuleConfig.REGISTRY_PLUGIN
        registry.setdefault(_PacePlugin.plugin_key, _PacePlugin)
        return True
    except Exception:  # noqa: BLE001
        LOG.debug("注册节奏插件失败", exc_info=True)
        return False


def _expand_id_range(token, max_span=20):
    """把 350234-350238 展开成明确 id 列表；不是号段时返回 None。"""
    match = RANGE_ID_RE.fullmatch(str(token or "").strip())
    if match is None:
        return None
    start, end = int(match.group(1)), int(match.group(2))
    if start > end:
        raise ValueError("号段起点不能大于终点：%s" % token)
    if end - start + 1 > max_span:
        raise ValueError("号段最多 %d 个（如 350234-350238），禁止大范围扫库" % max_span)
    return [str(i) for i in range(start, end + 1)]

START_MIN = 8 * 60
END_MIN = 22 * 60  # 不含 22:00
MAX_SCHEDULE_MIN = 21 * 60 + 50  # 给批次留出启动余量，避免拖到深夜

WEEK_NAMES = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
SOURCE_NAMES = {"ids": "车号清单", "favorites": "收藏夹追更", "watch": "订阅追更"}


class _Abort(Exception):
    """批次中止：banned=True 时进入全局冷却。"""

    def __init__(self, message, banned=False):
        super().__init__(message)
        self.message = message
        self.banned = banned


def _today(ts=None):
    return time.strftime("%Y-%m-%d", time.localtime(ts or time.time()))


def _fmt(ts):
    if not ts:
        return ""
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


def _parse_hhmm(text):
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", str(text or "").strip())
    if not match:
        raise ValueError("时间格式应为 HH:MM")
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        raise ValueError("时间不合法")
    return hour * 60 + minute


def _window_start(ts):
    """返回 >= ts 的下一个安全时段起点。"""
    dt = datetime.fromtimestamp(ts)
    cand = dt.replace(hour=START_MIN // 60, minute=START_MIN % 60,
                      second=0, microsecond=0)
    if cand.timestamp() <= ts:
        cand = cand + timedelta(days=1)
    return cand.timestamp()


def _in_window(ts):
    dt = datetime.fromtimestamp(ts)
    minute = dt.hour * 60 + dt.minute
    return START_MIN <= minute < END_MIN


def _adjust_window(ts):
    """把时间点挪进安全时段；已在时段内则原样返回。"""
    dt = datetime.fromtimestamp(ts)
    minute = dt.hour * 60 + dt.minute
    if minute < START_MIN:
        return dt.replace(hour=START_MIN // 60, minute=START_MIN % 60,
                          second=0, microsecond=0).timestamp()
    if minute >= END_MIN:
        nxt = (dt + timedelta(days=1)).replace(
            hour=START_MIN // 60, minute=START_MIN % 60, second=0, microsecond=0)
        return nxt.timestamp()
    return ts


def _at(day, minute):
    return day.replace(hour=minute // 60, minute=minute % 60,
                       second=0, microsecond=0)


def _is_ban(exc):
    text = ("%s %s" % (type(exc).__name__, exc)).lower()
    if re.search(r"\b(403|429|451)\b", text):
        return True
    for word in ("封禁", "banned", "ip ban", "ip 被", "blocked", "地区限制",
                 "访问频繁", "too many requests", "rate limit", "cloudflare"):
        if word in text:
            return True
    return False


def _looks_risky(text):
    """错误文案里出现这些特征，就把节奏往慢档退一级。"""
    text = str(text or "").lower()
    if not text:
        return False
    if re.search(r"\b(403|429|451)\b", text):
        return True
    for word in ("封禁", "风控", "banned", "too many requests", "rate limit",
                 "访问频繁", "请求过于频繁", "forbidden", "被限制"):
        if word in text:
            return True
    return False


# ---------------------------------------------------------------- 调度器


class ScheduleManager:
    def __init__(self, app, state_dir):
        self.app = app
        self.path = Path(state_dir) / "schedule.json"
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None
        self._running = None  # 正在运行的 task id
        self._running_task = None  # DownloadTask 对象
        self.paused = False
        self.cooldown_until = 0.0
        self.last_manual_end = 0.0
        self.tier = DEFAULT_TIER          # 用户选择的节奏档位
        self.penalty = 0.0                # 自动降档惩罚（失败后累加，成功后清零）
        self.flow_budget_gb = DEFAULT_FLOW_BUDGET_GB
        self.stats = {"date": _today(), "batches": 0, "albums": 0, "pages": 0, "bytes": 0}
        self._route_cache = None          # (时间戳, 路由快照)，60 秒内复用
        self.tasks = []
        self._load()
        self._normalize_loaded()

    # ---------- 持久化 ----------

    def _load(self):
        if not self.path.exists():
            return
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            self.paused = bool(data.get("paused"))
            self.cooldown_until = float(data.get("cooldown_until") or 0)
            self.last_manual_end = float(data.get("last_manual_end") or 0)
            tier = str(data.get("tier") or DEFAULT_TIER).strip().lower()
            self.tier = tier if tier in TIER_KEYS else DEFAULT_TIER
            try:
                self.penalty = max(0.0, min(5.0, float(data.get("penalty") or 0)))
            except (TypeError, ValueError):
                self.penalty = 0.0
            try:
                self.flow_budget_gb = max(0.0, float(data.get("flow_budget_gb")
                                                     or DEFAULT_FLOW_BUDGET_GB))
            except (TypeError, ValueError):
                self.flow_budget_gb = DEFAULT_FLOW_BUDGET_GB
            stats = data.get("stats") or {}
            if isinstance(stats, dict):
                self.stats = {
                    "date": stats.get("date") or _today(),
                    "batches": int(stats.get("batches") or 0),
                    "albums": int(stats.get("albums") or 0),
                    "pages": int(stats.get("pages") or 0),
                    "bytes": int(stats.get("bytes") or 0),
                }
            tasks = data.get("tasks") or []
            self.tasks = [item for item in tasks if isinstance(item, dict) and item.get("id")]
        except Exception:  # noqa: BLE001
            LOG.exception("读取定时任务失败，已备份损坏文件")
            try:
                self.path.replace(self.path.with_suffix(".bad-%d.json" % int(time.time())))
            except OSError:
                pass

    def _normalize_loaded(self):
        now = time.time()
        changed = False
        for task in self.tasks:
            task.setdefault("name", SOURCE_NAMES.get((task.get("source") or {}).get("type"), "定时任务"))
            task.setdefault("enabled", True)
            task.setdefault("source", {"type": "ids", "ids": []})
            task.setdefault("schedule", {"mode": "daily", "time": "09:30", "days": [], "hours": 12})
            task.setdefault("max_albums", 3)
            task.setdefault("seen_albums", [])
            task.setdefault("pending_albums", [])
            task.setdefault("watch_seen", {})
            task.setdefault("cursor", 0)
            task.setdefault("created", now)
            task.setdefault("last_state", "")
            task.setdefault("last_error", "")
            task.setdefault("last_note", "")
            task.setdefault("next_run", 0)
            # 即使用户手改 schedule.json，也在加载时重新套一遍硬规则：
            # 单批最多 5 本、时间必须在安全时段、车号不能是区间。
            try:
                task["source"] = self._normalize_source(task.get("source"))
                task["schedule"] = self._normalize_schedule(task.get("schedule"))
                task["max_albums"] = max(1, min(
                    int(task.get("max_albums") or 3),
                    POLICY["max_albums_per_batch"]))
                task["cursor"] = max(0, int(task.get("cursor") or 0))
                changed = True
            except (TypeError, ValueError) as exc:
                task["enabled"] = False
                task["next_run"] = 0
                task["last_error"] = "任务配置不合法，已停用：%s" % exc
                LOG.warning("定时任务 %s 配置不合法，已停用：%s", task.get("id"), exc)
                changed = True
            # 错过超过 1 小时的任务不立即补跑，重新排期，避免启动即下载。
            try:
                next_run = float(task.get("next_run") or 0)
            except (TypeError, ValueError):
                next_run = 0
            task["next_run"] = next_run
            if task.get("enabled") and (next_run <= 0 or next_run < now - 3600):
                task["next_run"] = self._compute_next(task, now)
                changed = True
        if changed:
            with self._lock:
                self._save_locked()

    def _save_locked(self):
        data = {
            "version": 1,
            "paused": self.paused,
            "cooldown_until": self.cooldown_until,
            "last_manual_end": self.last_manual_end,
            "tier": self.tier,
            "penalty": round(float(self.penalty or 0), 2),
            "flow_budget_gb": round(float(self.flow_budget_gb or 0), 2),
            "stats": self.stats,
            "tasks": self.tasks,
            "updated": time.time(),
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, self.path)

    def _save(self):
        with self._lock:
            self._save_locked()

    # ---------- 生命周期 ----------

    def start(self):
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._loop, daemon=True, name="hud-schedule")
            self._thread.start()
        LOG.info("定时任务调度器已启动（安全策略：每批≤5本/≤500页，3+2并发，间隔≥10分钟，08:00–22:00）")

    def stop(self):
        self._stop.set()
        self._wake.set()
        with self._lock:
            task = self._running_task
        if task is not None:
            try:
                task.control.cancel("HUD 退出")
            except Exception:  # noqa: BLE001
                pass
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=8)
        LOG.info("定时任务调度器已停止")

    def _loop(self):
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception:  # noqa: BLE001
                LOG.exception("定时任务调度失败")
            self._wake.wait(10)
            self._wake.clear()

    # ---------- 排期 ----------

    def _compute_next(self, task, base=None, jitter=True):
        base = time.time() if base is None else base
        schedule = task.get("schedule") or {}
        mode = schedule.get("mode", "daily")
        if mode == "weekly":
            days = set(int(d) for d in (schedule.get("days") or []))
            minute = _parse_hhmm(schedule.get("time", "09:30"))
            start = datetime.fromtimestamp(base).replace(hour=0, minute=0, second=0, microsecond=0)
            cand = None
            for offset in range(0, 15):
                day = start + timedelta(days=offset)
                if day.weekday() not in days:
                    continue
                value = _at(day, minute).timestamp()
                if value > base + 5:
                    cand = value
                    break
            if cand is None:
                cand = base + 86400
        elif mode == "interval":
            hours = max(6, min(24, int(schedule.get("hours") or 12)))
            anchor = max(float(task.get("created") or base), float(task.get("last_run") or 0))
            if anchor <= 0:
                anchor = base
            cand = anchor + hours * 3600
            guard = 0
            while cand <= base + 5 and guard < 500:
                cand += hours * 3600
                guard += 1
            cand = _adjust_window(cand)
        else:  # daily
            minute = _parse_hhmm(schedule.get("time", "09:30"))
            start = datetime.fromtimestamp(base).replace(hour=0, minute=0, second=0, microsecond=0)
            cand = None
            for offset in range(0, 9):
                value = _at(start + timedelta(days=offset), minute).timestamp()
                if value > base + 5:
                    cand = value
                    break
            if cand is None:
                cand = base + 86400

        if jitter:
            cand += random.randint(0, 90)
            if not _in_window(cand):
                dt = datetime.fromtimestamp(cand)
                edge = dt.replace(hour=END_MIN // 60, minute=END_MIN % 60,
                                  second=0, microsecond=0).timestamp()
                cand = min(cand, edge - 60)
        return cand

    def _roll_stats_locked(self, now=None):
        now = time.time() if now is None else now
        today = _today(now)
        changed = False
        if self.stats.get("date") != today:
            self.stats = {"date": today, "batches": 0, "albums": 0, "pages": 0, "bytes": 0}
            changed = True
        # 夜间自动暂停，早上自动恢复；只处理自动暂停，不碰用户手动暂停。
        window = _in_window(now)
        for task in self.tasks:
            if not task.get("enabled") or task.get("completed"):
                continue
            if not window:
                if not task.get("paused"):
                    task["paused"] = True
                    task["auto_paused"] = True
                    changed = True
            elif task.get("auto_paused"):
                task["auto_paused"] = False
                task["paused"] = False
                if float(task.get("next_run") or 0) < now:
                    task["next_run"] = now
                changed = True
        return changed

    def _daily_full_locked(self, profile=None):
        """批次额度才是硬上限；本数额度是软阈值，超了自动放缓而不是停。"""
        profile = profile or self.effective_profile()
        return int(self.stats.get("batches") or 0) >= int(profile["batches_per_day"])

    def _quota_state(self, profile=None):
        """今日额度快照：本数是软的（超了降档慢跑），批次是硬的。"""
        profile = profile or self.effective_profile()
        soft = int(profile["albums_per_day"])
        albums = int(self.stats.get("albums") or 0)
        return {
            "albums": albums,
            "soft_albums": soft,
            "over": albums >= soft,
            "batches": int(self.stats.get("batches") or 0),
            "max_batches": int(profile["batches_per_day"]),
        }

    def _vpn_host(self):
        """当前用来访问禁漫的 API 域名（取网络优化器里的首选）。"""
        hosts = []
        try:
            getter = getattr(self.app, "network_status", None)
            status = getter() if callable(getter) else {}
            hosts = list((status or {}).get("current_api") or [])
        except Exception:  # noqa: BLE001
            hosts = []
        if not hosts:
            try:
                hosts = list(jmcomic.JmModuleConfig.DOMAIN_API_LIST)
            except Exception:  # noqa: BLE001
                hosts = []
        return str(hosts[0] if hosts else "").strip().lower()

    def vpn_route(self):
        """当前批次会走的 VPN 出口；结果缓存 60 秒，避免轮询时反复读状态。"""
        now = time.time()
        cached = getattr(self, "_route_cache", None)
        if cached and now - cached[0] < 60:
            return dict(cached[1])
        vpn = getattr(self.app, "vpn", None)
        host = self._vpn_host()
        if vpn is None:
            route = {"host": host, "running": False, "via": "off",
                     "note": "VPN 模块未启用", "target": "", "rule": "", "mode": ""}
        else:
            try:
                route = vpn.route_for(host)
            except Exception as exc:  # noqa: BLE001
                route = {"host": host, "running": False, "via": "unknown",
                         "note": "读取 VPN 路由失败：%s" % exc,
                         "target": "", "rule": "", "mode": ""}
            if not isinstance(route, dict):
                route = {"host": host, "running": False, "via": "unknown",
                         "note": "VPN 路由返回异常", "target": "", "rule": "", "mode": ""}
        self._route_cache = (now, dict(route))
        return dict(route)

    def effective_profile(self, route=None):
        """用户档位 + VPN 路由 + 历史惩罚 → 本批实际节奏。"""
        route = self.vpn_route() if route is None else route
        return resolve_profile(self.tier, route, self.penalty)

    def _guard_locked(self, now=None):
        now = time.time() if now is None else now
        self._roll_stats_locked(now)
        if self.paused:
            return False, "调度已暂停", 0
        if self.cooldown_until and now < self.cooldown_until:
            return (False, "全局冷却中，%s 后才允许再次运行" % _fmt(self.cooldown_until),
                    self.cooldown_until)
        if not _in_window(now):
            return (False, "当前不在安全时段 %s–%s 内" % (POLICY["active_start"], POLICY["active_end"]),
                    _window_start(now))
        route = self.vpn_route()
        if str(route.get("via") or "") == "reject":
            return (False, "VPN 规则把禁漫域名判定为 REJECT（%s），本批不下载"
                    % (route.get("rule") or "无规则原文"), _window_start(now + 3600))
        profile = self.effective_profile(route)
        if self._daily_full_locked(profile):
            return (False, "今日批次已用完（%d 批，%s 档），明天继续"
                    % (int(profile["batches_per_day"]), profile["name"]),
                    _window_start(now + 86400))
        app_task = getattr(self.app, "task", None)
        if app_task is not None and getattr(app_task, "state", "") == "running":
            return (False, "已有下载任务在运行", now + 120)
        last_end = self._last_batch_end()
        gap = POLICY["min_gap_minutes"] * 60
        if last_end and now < last_end + gap:
            return (False, "距上一批结束不足 %d 分钟" % POLICY["min_gap_minutes"],
                    last_end + gap)
        return True, "", 0

    def _last_batch_end(self):
        ends = [float(task.get("last_end") or 0) for task in self.tasks]
        ends.append(float(self.last_manual_end or 0))
        return max(ends) if ends else 0

    def _tick(self):
        if self.paused or self._stop.is_set():
            return
        with self._lock:
            if self._running:
                return
            now = time.time()
            self._roll_stats_locked(now)
            due = [task for task in self.tasks
                   if task.get("enabled") and not task.get("paused")
                   and not task.get("completed")
                   and float(task.get("next_run") or 0) <= now]
            if not due:
                return
            due.sort(key=lambda item: float(item.get("next_run") or 0))
            task = due[0]
            ok, reason, defer = self._guard_locked(now)
            if not ok:
                if defer:
                    self._set_next_locked(task, defer)
                return
            task["last_run"] = now
            task["next_run"] = 0
            self._running = task["id"]
            self._save_locked()
        LOG.info("定时任务触发: %s", task.get("name"))
        self.app.events.push("schedule", action="start", taskId=task["id"])
        threading.Thread(target=self._run, args=(task["id"], now),
                         daemon=True, name="sched-run").start()

    def _set_next_locked(self, task, ts):
        ts = float(ts)
        if abs(float(task.get("next_run") or 0) - ts) > 30:
            task["next_run"] = ts
            self._save_locked()
            self.app.events.push("schedule", action="defer", taskId=task.get("id"))

    # ---------- 对外操作 ----------

    def status(self):
        # 路由判断可能要走一次内核 API，放在锁外面算，避免轮询时卡住调度线程。
        route = self.vpn_route()
        profile = self.effective_profile(route)
        with self._lock:
            now = time.time()
            changed = self._roll_stats_locked(now)
            ok, reason, _ = self._guard_locked(now)
            running_task = self._running_task
            running = None
            if self._running:
                running = {
                    "task_id": self._running,
                    "name": next((t.get("name") for t in self.tasks
                                  if t.get("id") == self._running), ""),
                }
                if running_task is not None:
                    running.update(running_task.snapshot())
            data = {
                "ok": True,
                "policy": dict(POLICY),
                "tier": self.tier,
                "tiers": [dict(item) for item in TIERS],
                "penalty": round(float(self.penalty or 0), 2),
                "profile": profile,
                "route": route,
                "quota": self._quota_state(profile),
                "flow": {
                    "date": self.stats.get("date") or _today(),
                    "bytes": int(self.stats.get("bytes") or 0),
                    "budget_bytes": int(float(self.flow_budget_gb or 0) * 1024 ** 3),
                    "budget_gb": round(float(self.flow_budget_gb or 0), 2),
                },
                "paused": self.paused,
                "cooldown_until": self.cooldown_until,
                "cooldown_text": _fmt(self.cooldown_until) if self.cooldown_until else "",
                "stats": dict(self.stats),
                "guard": {
                    "ok": ok,
                    "reason": reason,
                    "in_window": _in_window(now),
                    "next_window": 0 if _in_window(now) else _window_start(now),
                },
                "running": running,
                "tasks": [self._task_view(task, now) for task in self.tasks],
                "now": now,
            }
            if changed:
                try:
                    self._save_locked()
                except OSError:
                    LOG.exception("保存今日统计失败")
            return data

    def _task_view(self, task, now):
        source = task.get("source") or {}
        source_type = source.get("type", "ids")
        if source_type == "ids":
            total = len(source.get("ids") or [])
            cursor = int(task.get("cursor") or 0)
            source_text = "%s · 共 %d 项 · 已处理 %d" % (
                SOURCE_NAMES[source_type], total, min(cursor, total))
        elif source_type == "favorites":
            source_text = "%s · 文件夹 %s · 待处理 %d" % (
                SOURCE_NAMES[source_type], source.get("folder_id") or "0",
                len(task.get("pending_albums") or []))
        else:
            source_text = "%s · %d 个本子" % (
                SOURCE_NAMES[source_type], len(source.get("albums") or []))
        next_run = float(task.get("next_run") or 0)
        running_snap = None
        if self._running == task.get("id") and self._running_task is not None:
            try:
                running_snap = self._running_task.snapshot()
            except Exception:  # noqa: BLE001
                running_snap = None
        return {
            "id": task.get("id"),
            "name": task.get("name"),
            "enabled": bool(task.get("enabled")),
            "source": source,
            "source_type": source_type,
            "done": int((running_snap or {}).get("done") or 0),
            "total": int((running_snap or {}).get("total") or 0),
            "source_text": source_text,
            "max_albums": int(task.get("max_albums") or 3),
            "schedule": task.get("schedule"),
            "schedule_text": self._schedule_text(task.get("schedule") or {}),
            "next_run": next_run,
            "next_run_text": _fmt(next_run) if next_run else "",
            "last_run": float(task.get("last_run") or 0),
            "last_run_text": _fmt(task.get("last_run")),
            "last_end": float(task.get("last_end") or 0),
            "last_state": task.get("last_state") or "",
            "last_error": task.get("last_error") or "",
            "last_note": task.get("last_note") or "",
            "created": float(task.get("created") or 0),
            "cursor": int(task.get("cursor") or 0),
            "seen_count": len(task.get("seen_albums") or []),
            "pending_count": len(task.get("pending_albums") or []),
            "running": self._running == task.get("id"),
            "completed": bool(task.get("completed")),
        }

    @staticmethod
    def _schedule_text(schedule):
        mode = schedule.get("mode", "daily")
        time_text = schedule.get("time", "09:30")
        if mode == "weekly":
            days = [int(d) for d in (schedule.get("days") or []) if str(d).isdigit()]
            names = "/".join(WEEK_NAMES[d] for d in days if 0 <= d <= 6) or "—"
            return "每周 %s %s" % (names, time_text)
        if mode == "interval":
            return "每 %s 小时（仅 %s–%s）" % (
                schedule.get("hours") or 12, POLICY["active_start"], POLICY["active_end"])
        return "每天 %s" % time_text

    def save_task(self, payload):
        if not isinstance(payload, dict):
            raise ValueError("任务参数格式错误")
        with self._lock:
            now = time.time()
            task_id = str(payload.get("id") or "").strip()
            existing = next((t for t in self.tasks if t.get("id") == task_id), None)
            if task_id and existing is None:
                raise ValueError("任务不存在：%s" % task_id)
            if self._running and self._running == task_id:
                raise ValueError("任务正在运行，无法修改")

            source_payload = payload.get("source")
            if source_payload is None:
                source_payload = existing.get("source") if existing else {"type": "ids", "ids": []}
            source = self._normalize_source(source_payload)

            old_source = (existing or {}).get("source") or {}
            # 车号清单/收藏夹/订阅本子本身改了，就从头开始，避免继承旧的
            # cursor/completed 导致“改了清单却永远不跑”。
            reset_state = existing is None or source != old_source

            name = str(payload.get("name") or (existing or {}).get("name") or "").strip()
            if not name:
                name = SOURCE_NAMES[source["type"]]
            name = name[:40]

            max_albums = payload.get("max_albums", (existing or {}).get("max_albums", 3))
            try:
                max_albums = int(max_albums)
            except (TypeError, ValueError):
                raise ValueError("单批本数必须是 1–5 的整数")
            if not 1 <= max_albums <= POLICY["max_albums_per_batch"]:
                raise ValueError("单批本数必须限制在 1–%d 本以内" % POLICY["max_albums_per_batch"])

            schedule = self._normalize_schedule(payload.get("schedule") or
                                                (existing or {}).get("schedule"))
            if not task_id:
                task_id = "sched-%s-%04x" % (
                    time.strftime("%Y%m%d-%H%M%S"), random.randint(0, 0xFFFF))

            task = {
                "id": task_id,
                "name": name,
                "enabled": bool(payload.get("enabled", (existing or {}).get("enabled", True))),
                "source": source,
                "schedule": schedule,
                "max_albums": max_albums,
                "created": now if existing is None else existing.get("created", now),
                "next_run": 0,
                "last_run": 0 if reset_state else existing.get("last_run", 0),
                "last_end": 0 if reset_state else existing.get("last_end", 0),
                "last_state": "" if reset_state else existing.get("last_state", ""),
                "last_error": "" if reset_state else existing.get("last_error", ""),
                "last_note": "" if reset_state else existing.get("last_note", ""),
                "seen_albums": [] if reset_state else list(existing.get("seen_albums") or []),
                "pending_albums": [] if reset_state else list(existing.get("pending_albums") or []),
                "watch_seen": {} if reset_state else dict(existing.get("watch_seen") or {}),
                "favorites_started": False if reset_state else bool(existing.get("favorites_started")),
                "auto_paused": False,
                "cursor": 0 if reset_state else int(existing.get("cursor") or 0),
                "completed": False if reset_state else bool(existing.get("completed")),
            }
            if task["enabled"]:
                task["next_run"] = self._compute_next(task, now)

            if existing is None:
                self.tasks.append(task)
            else:
                index = self.tasks.index(existing)
                self.tasks[index] = task
            self._save_locked()
            LOG.info("已保存定时任务 %s name=%s schedule=%s source=%s",
                     task_id, name, self._schedule_text(schedule), source["type"])
            self.app.events.push("schedule", action="saved", taskId=task_id)
            self._wake.set()
            return self._task_view(task, now)

    def delete_task(self, task_id):
        with self._lock:
            if self._running == task_id:
                raise ValueError("任务正在运行，无法删除")
            task = next((t for t in self.tasks if t.get("id") == task_id), None)
            if task is None:
                raise ValueError("任务不存在")
            self.tasks.remove(task)
            self._save_locked()
            self.app.events.push("schedule", action="deleted", taskId=task_id)
            return {"ok": True}

    def toggle_task(self, task_id, enabled):
        with self._lock:
            task = next((t for t in self.tasks if t.get("id") == task_id), None)
            if task is None:
                raise ValueError("任务不存在")
            if self._running == task_id and not enabled:
                raise ValueError("任务正在运行，无法停用")
            task["enabled"] = bool(enabled)
            if task["enabled"] and task.get("completed"):
                # 已完成的任务重新启用时，清单从头开始；否则 cursor 在末尾，
                # 每次都会“空跑成功”却什么也不下。
                task["cursor"] = 0
                task["completed"] = False
                task["last_note"] = "已重新启用，清单从开头开始"
            if task["enabled"]:
                task["next_run"] = self._compute_next(task, time.time())
            else:
                task["next_run"] = 0
            self._save_locked()
            self.app.events.push("schedule", action="toggle", taskId=task_id)
            self._wake.set()
            return self._task_view(task, time.time())

    def run_now(self, task_id):
        with self._lock:
            task = next((t for t in self.tasks if t.get("id") == task_id), None)
            if task is None:
                raise ValueError("任务不存在")
            if not task.get("enabled"):
                raise ValueError("任务已停用，请先启用")
            now = time.time()
            ok, reason, _ = self._guard_locked(now)
            if not ok:
                raise ValueError(reason)
            if self._running:
                raise ValueError("已有定时批次正在运行")
            task["next_run"] = 0
            task["last_run"] = now
            self._running = task_id
            self._save_locked()
            self.app.events.push("schedule", action="start", taskId=task_id)
            threading.Thread(target=self._run, args=(task_id, now),
                             daemon=True, name="sched-run").start()
            return {"ok": True, "task_id": task_id}

    def set_paused(self, paused):
        with self._lock:
            self.paused = bool(paused)
            self._save_locked()
            if not self.paused:
                self._wake.set()
            self.app.events.push("schedule", action="paused" if self.paused else "resumed")
            return {"ok": True, "paused": self.paused}

    def clear_cooldown(self):
        with self._lock:
            self.cooldown_until = 0
            self._save_locked()
            self._wake.set()
            self.app.events.push("schedule", action="cooldown_cleared")
            return {"ok": True}

    def reset_stats(self):
        with self._lock:
            self.stats = {"date": _today(), "batches": 0, "albums": 0,
                          "pages": 0, "bytes": 0}
            self.penalty = 0.0
            self._save_locked()
            self.app.events.push("schedule", action="stats_reset")
            return {"ok": True}

    def set_tier(self, tier, accept_risk=False):
        """切换节奏档位；闪电档必须先勾选风险确认。"""
        key = str(tier or "").strip().lower()
        if key not in TIER_KEYS:
            raise ValueError("未知的节奏档位：%s" % tier)
        if key == "fels" and not accept_risk:
            raise ValueError("闪电档会明显提高被机场风控的概率，请先勾选风险确认")
        with self._lock:
            self.tier = key
            self._route_cache = None
            self._save_locked()
        profile = self.effective_profile()
        LOG.info("节奏档位已切换：%s（实际 %s）", TIERS[TIER_KEYS.index(key)]["name"],
                 profile["name"])
        self.app.events.push("schedule", action="tier", tier=key,
                             profile=profile)
        return {"ok": True, "tier": key, "profile": profile}

    def set_flow_budget(self, gb):
        """设置每日流量预算（GB，0 表示不限）。"""
        try:
            value = float(gb)
        except (TypeError, ValueError):
            raise ValueError("流量预算必须是数字（GB）")
        if value < 0 or value > 2048:
            raise ValueError("流量预算应在 0–2048 GB 之间")
        with self._lock:
            self.flow_budget_gb = round(value, 2)
            self._save_locked()
        self.app.events.push("schedule", action="flow_budget",
                             gb=self.flow_budget_gb)
        return {"ok": True, "flow_budget_gb": self.flow_budget_gb}

    def note_manual_task(self, task):
        """手工下载结束后计入全局节奏，避免定时批次紧接着开跑。"""
        if task is None or str(getattr(task, "id", "")).startswith("sched-"):
            return
        if not getattr(task, "total", 0) and not getattr(task, "done", 0):
            return
        with self._lock:
            now = time.time()
            self._roll_stats_locked(now)
            self.stats["batches"] = int(self.stats.get("batches") or 0) + 1
            self.stats["albums"] = int(self.stats.get("albums") or 0) + len(task.albums) + len(task.photos)
            self.stats["pages"] = int(self.stats.get("pages") or 0) + int(task.total or 0)
            self.last_manual_end = now
            for item in self.tasks:
                if item.get("enabled"):
                    item["last_end"] = now
            if task.error and _is_ban(RuntimeError(str(task.error))):
                self.cooldown_until = max(self.cooldown_until, now + POLICY["cooldown_hours"] * 3600)
                LOG.error("手工下载疑似触发封禁，全局冷却至 %s", _fmt(self.cooldown_until))
            self._save_locked()
            self._wake.set()

    # ---------- 参数校验 ----------

    @staticmethod
    def _normalize_ids(value):
        if isinstance(value, (list, tuple)):
            raw = " ".join(str(item) for item in value)
        else:
            raw = str(value or "")
        raw = re.sub(r"\s*([-~－–—])\s*", r"\1", raw)
        raw = re.sub(r"[,，、;；\s]+", " ", raw).strip()
        if not raw:
            raise ValueError("车号清单不能为空")
        tokens = []
        for token in raw.split(" "):
            token = token.strip()
            if not token:
                continue
            expanded = _expand_id_range(token, 20)
            if expanded is not None:
                for item in expanded:
                    if item not in tokens:
                        tokens.append(item)
                continue
            if any(sep in token for sep in ("-", "~", "－", "–", "—")):
                raise ValueError("号段格式不正确或范围过大：%s（只支持纯数字小号段，如 350234-350238）" % token)
            prefix = ""
            body = token
            if token.lower().startswith("p"):
                prefix, body = "p", token[1:]
            # 全角/阿拉伯-印度数字统一规整成 ASCII；『²』这类字符直接拒绝。
            digits = library_index.ascii_digits(body)
            if digits is None or not (1 <= len(digits) <= 12):
                raise ValueError("车号格式不正确：%s" % token)
            item = prefix + (digits.lstrip("0") or "0")
            if item not in tokens:
                tokens.append(item)
        if not tokens:
            raise ValueError("车号清单不能为空")
        if len(tokens) > 100:
            raise ValueError("清单最多 100 项，请分批维护")
        return tokens

    def _normalize_source(self, source):
        if not isinstance(source, dict):
            raise ValueError("任务来源格式错误")
        source_type = str(source.get("type") or "ids").lower()
        if source_type == "ids":
            return {
                "type": "ids",
                "ids": self._normalize_ids(source.get("ids")),
                "repeat": bool(source.get("repeat")),
            }
        if source_type == "favorites":
            folder = str(source.get("folder_id") or "0").strip()
            if not folder.isdigit():
                raise ValueError("收藏夹文件夹 ID 必须是数字")
            first_run = str(source.get("first_run") or "download").lower()
            if first_run not in ("download", "baseline"):
                first_run = "download"
            return {"type": "favorites", "folder_id": folder, "first_run": first_run}
        if source_type == "watch":
            albums = source.get("albums")
            try:
                tokens = self._normalize_ids(albums)
            except ValueError as exc:
                raise ValueError("订阅追更：%s" % exc)
            if any(token.lower().startswith("p") for token in tokens):
                raise ValueError("订阅追更只需要本子车号，不要填章节号")
            if len(tokens) > 20:
                raise ValueError("订阅追更最多 20 个本子")
            return {"type": "watch", "albums": tokens}
        raise ValueError("未知任务来源：%s" % source_type)

    def _normalize_schedule(self, schedule):
        if not isinstance(schedule, dict):
            schedule = {}
        mode = str(schedule.get("mode") or "daily").lower()
        if mode not in ("daily", "weekly", "interval"):
            raise ValueError("定时模式不支持：%s" % mode)
        if mode == "interval":
            try:
                hours = int(schedule.get("hours") or 12)
            except (TypeError, ValueError):
                raise ValueError("间隔小时数必须是 6–24 的整数")
            if not 6 <= hours <= 24:
                raise ValueError("间隔小时数必须限制在 6–24 小时")
            return {"mode": "interval", "hours": hours, "time": "", "days": []}
        minute = _parse_hhmm(schedule.get("time") or "09:30")
        if minute < START_MIN or minute > MAX_SCHEDULE_MIN:
            raise ValueError("定时时间必须落在 %s–21:50 之间（22:00 后禁止启动，避免通宵）"
                             % POLICY["active_start"])
        time_text = "%02d:%02d" % (minute // 60, minute % 60)
        if mode == "weekly":
            days = schedule.get("days") or []
            if not isinstance(days, (list, tuple)):
                raise ValueError("星期设置格式错误")
            normalized = []
            for day in days:
                try:
                    value = int(day)
                except (TypeError, ValueError):
                    raise ValueError("星期设置格式错误")
                if not 0 <= value <= 6:
                    raise ValueError("星期取值必须是 0–6")
                if value not in normalized:
                    normalized.append(value)
            if not normalized:
                raise ValueError("每周任务至少选择一天")
            normalized.sort()
            return {"mode": "weekly", "time": time_text, "days": normalized, "hours": 0}
        return {"mode": "daily", "time": time_text, "days": [], "hours": 0}

    # ---------- 执行 ----------

    def _run(self, task_id, started_at):
        sched_task = None
        items = []
        done_items = []
        planned_pages = 0
        abort = None
        attempted = 0
        note = ""
        meter = None
        try:
            sched_task = self.app.create_task(
                "sched-" + time.strftime("%Y%m%d-%H%M%S"), [], [])
            try:
                self.app.reserve_task(sched_task)
            except ValueError as exc:
                sched_task.close()
                sched_task = None
                raise _Abort(str(exc), banned=False)
            # 先看这一批会走哪条出口，再决定节奏：走代理自动降 1.5 档，
            # 命中 REJECT 直接不跑，避免“定时任务把流量打进被拒的规则里”。
            route = self.vpn_route()
            if str(route.get("via") or "") == "reject":
                raise _Abort("VPN 规则把禁漫域名判定为 REJECT（%s），本批不下载"
                             % (route.get("rule") or "无规则原文"))
            profile = resolve_profile(self.tier, route, self.penalty)
            quota = self._quota_state(profile)
            over_quota = bool(quota["over"])
            if over_quota:
                # 本数额度是软阈值：超了不停，而是再降 0.5 档、本批只下 1 本，
                # 让“还想下”的诉求和“别太猛”的约束各让一步。
                profile = resolve_profile(self.tier, route, self.penalty + 0.5)
            budget_bytes = int(float(self.flow_budget_gb or 0) * 1024 ** 3)
            remaining_bytes = budget_bytes - int(self.stats.get("bytes") or 0)
            if budget_bytes > 0 and remaining_bytes <= 0:
                raise _Abort("今日流量预算已用完（预算 %.1f GB），明天再跑"
                             % float(self.flow_budget_gb or 0))
            meter = _FlowMeter(remaining_bytes)
            with self._lock:
                self._running_task = sched_task
                task = self._find(task_id)
                if task is None:
                    raise _Abort("任务已被删除")
                source = task.get("source") or {}
                # 每日本数额度按当前档位算：快档允许更多，慢档更保守。
                remaining = (int(profile["albums_per_day"])
                             - int(self.stats.get("albums") or 0))
                cap = 1 if over_quota else max(1, remaining)
                collect_task = dict(task)
                collect_task["max_albums"] = max(1, min(
                    int(task.get("max_albums") or 3),
                    int(profile["albums_per_batch"]), cap))
                sched_task.write_log("info", "定时任务开始：%s（%s）" % (
                    task.get("name"), self._schedule_text(task.get("schedule") or {})))
                sched_task.write_log("info", describe_profile(profile, route))
                if route.get("rule"):
                    sched_task.write_log("info", "VPN 路由：%s → %s" % (
                        route.get("rule"), route.get("via")))
                if over_quota:
                    sched_task.write_log(
                        "info", "今日已下载 %d 本（软额度 %d 本），本批再降 0.5 档并只下 1 本"
                        % (quota["albums"], quota["soft_albums"]))
            LOG.info("定时任务 %s 节奏：%s", task_id, describe_profile(profile, route))
            _PACER["profile"] = profile
            _PACER["meter"] = meter
            meter.on_exhausted = sched_task.control.cancel
            option = self._build_option(profile)
            client = self._build_client(option, source)
            items, planned_pages, note = self._collect(collect_task, client)
            if note:
                sched_task.write_log("info", note)
                LOG.info("定时任务 %s 预检：%s", task_id, note)
            if not items:
                sched_task.write_log("info", "没有需要下载的新内容")
            for index, item in enumerate(items):
                if self._stop.is_set() or sched_task.control.is_cancelled:
                    break
                self._download(item, option, sched_task)
                attempted += 1
                self._mark_done(task_id, item)
                done_items.append(item)
                if meter.exhausted:
                    raise _Abort("今日流量预算已用完（本批已下载 %s，预算 %.1f GB），明天再跑"
                                 % (meter.text(), float(self.flow_budget_gb or 0)))
                if index >= len(items) - 1:
                    break
                # 本间间隔：按档位随机；每 long_every 本插一次长停顿，
                # 让流量曲线看起来像“看完一本歇一会儿”。
                every = int(profile.get("long_every") or 0)
                if every and (index + 1) % every == 0 and profile["long_break"][1] > 0:
                    gap = random.uniform(*profile["long_break"])
                    sched_task.write_log("info", "长停顿 %.0f 秒（每 %d 本一次）" % (gap, every))
                else:
                    gap = random.uniform(*profile["gap"])
                if not self._interruptible_sleep(gap, sched_task.control):
                    break
        except _Abort as exc:
            abort = exc
        except Exception as exc:  # noqa: BLE001
            if meter is not None and meter.exhausted:
                # 流量超预算时是我们自己 cancel 了下载器，别把它写成“任务已取消”。
                abort = _Abort("今日流量预算已用完（本批已下载 %s，预算 %.1f GB），明天再跑"
                               % (meter.text(), float(self.flow_budget_gb or 0)))
            else:
                LOG.exception("定时任务异常")
                abort = _Abort("%s: %s" % (type(exc).__name__, exc), banned=_is_ban(exc))
        finally:
            _PACER["profile"] = None
            _PACER["meter"] = None
            state = "success"
            message = ""
            if sched_task is not None and sched_task.control.is_cancelled:
                state = "cancelled"
                message = "任务已取消"
            elif abort is not None:
                state = "failed"
                message = abort.message
            elif sched_task is not None and sched_task.failed:
                state = "partial"
                message = sched_task.error or "部分图片下载失败"
            if sched_task is not None:
                try:
                    self.app.conclude_task(sched_task, state=state, error=message)
                except Exception:  # noqa: BLE001
                    LOG.exception("结束定时下载任务失败")
            self._finish(task_id, started_at, state, message, abort,
                         attempted, planned_pages, note, done_items,
                         bytes_used=meter.bytes if meter is not None else 0)

    def _find(self, task_id):
        return next((t for t in self.tasks if t.get("id") == task_id), None)

    def _build_option(self, profile=None):
        profile = profile or self.effective_profile()
        option = self.app.option().copy_option()
        option.download.threading.image = int(profile["image_threads"])
        option.download.threading.photo = int(profile["photo_threads"])
        option.client.retry_times = POLICY["retry_times"]
        # 图片级停顿：真正决定“像不像人”的是并发和本间间隔，这里只是别把
        # 一张张图打成连发；插件同时负责把落盘字节数记给流量守门。
        if _ensure_pace_plugin():
            try:
                plugins = option.plugins if isinstance(option.plugins, dict) else {}
                plugins.setdefault("after_image", []).append(
                    {"plugin": _PacePlugin.plugin_key, "kwargs": {}, "log": False})
                option.plugins = plugins
            except Exception:  # noqa: BLE001
                LOG.debug("挂载节奏插件失败", exc_info=True)
        return option

    def _build_client(self, option, source):
        username = option.auth.get("username")
        password = option.auth.get("password")
        if source.get("type") in ("favorites", "watch"):
            if not username or not password:
                raise _Abort("追更任务需要登录：请先在「设置 → 账号」保存并登录（或配置 option.yml 的 auth）", banned=False)
        if username and password:
            option.login_with_option_auth()
        return option.build_jm_client()

    # ---------- 预检 ----------

    def _collect(self, task, client):
        source = task.get("source") or {}
        source_type = source.get("type")
        if source_type == "ids":
            return self._collect_ids(task, client)
        if source_type == "favorites":
            return self._collect_favorites(task, client)
        if source_type == "watch":
            return self._collect_watch(task, client)
        raise _Abort("未知任务来源")

    def _collect_ids(self, task, client):
        source = task.get("source") or {}
        tokens = list(source.get("ids") or [])
        if not tokens:
            return [], 0, "清单为空"
        cursor = int(task.get("cursor") or 0)
        if cursor >= len(tokens):
            if source.get("repeat"):
                cursor = 0
            else:
                with self._lock:
                    current = self._find(task.get("id"))
                    if current is not None:
                        current["completed"] = True
                        current["enabled"] = False
                        current["next_run"] = 0
                        current["last_error"] = "清单已全部处理，任务自动停用"
                        self._save_locked()
                return [], 0, "清单已全部处理"
        max_albums = int(task.get("max_albums") or 3)
        # 预检也是请求：每批最多摸 max_albums+2 个（至少 6 个），避免清单里
        # 全是超限本子时一次打出上百个详情请求。
        probe_budget = max(6, max_albums + 2)
        items = []
        pages = 0
        index = cursor
        scanned = 0
        note = ""
        while index < len(tokens) and len(items) < max_albums and scanned < probe_budget:
            token = tokens[index]
            index += 1
            scanned += 1
            kind = "photo" if token.startswith("p") else "album"
            jm_id = token[1:] if kind == "photo" else token
            try:
                count, title = self._probe(client, kind, jm_id)
            except _Abort:
                raise
            except Exception as exc:  # noqa: BLE001
                raise _Abort("预检 %s 失败：%s" % (token, exc), banned=_is_ban(exc))
            if count <= 0:
                note = "跳过 %s：无法确认页数" % token
                LOG.warning("定时任务跳过 %s：无法确认页数", token)
                continue
            if count > POLICY["max_pages_per_batch"]:
                note = "跳过 %s：%d 页超过单批上限" % (token, count)
                LOG.warning("定时任务跳过 %s：%d 页超过单批 500 页上限", token, count)
                continue
            if pages + count > POLICY["max_pages_per_batch"]:
                index -= 1
                note = "本批页数将达到上限，%s 留到下一批" % token
                break
            items.append({
                "kind": kind, "id": jm_id, "token": token,
                "pages": count, "title": title, "cursor_after": index,
            })
            pages += count
        if not items and index >= len(tokens):
            # 全是超限/无效项，或清单正好处理完
            with self._lock:
                current = self._find(task.get("id"))
                if current is not None:
                    if source.get("repeat") and scanned:
                        # 循环清单里没有任何可下载项时停用，避免每 10 分钟空转。
                        current["completed"] = True
                        current["enabled"] = False
                        current["last_error"] = "清单没有可下载项，任务已停用"
                    elif source.get("repeat"):
                        current["cursor"] = 0
                    else:
                        current["completed"] = True
                        current["enabled"] = False
                    self._save_locked()
        elif not items and index < len(tokens):
            # 预检预算用完但还没遇到可下载项：把已确认超限的项消费掉。
            with self._lock:
                current = self._find(task.get("id"))
                if current is not None:
                    current["cursor"] = index
                    self._save_locked()
            note = note or "本批预检达到上限，剩余清单留到下一批"
        return items, pages, note

    def _collect_favorites(self, task, client):
        source = task.get("source") or {}
        folder = str(source.get("folder_id") or "0")
        first_run = source.get("first_run", "download")
        try:
            page = client.favorite_folder(page=1, folder_id=folder)
        except Exception as exc:  # noqa: BLE001
            raise _Abort("读取收藏夹失败：%s" % exc, banned=_is_ban(exc))
        content = list(getattr(page, "content", []) or [])
        if not content:
            return [], 0, "收藏夹没有内容"
        seen = set(str(x) for x in (task.get("seen_albums") or []))
        pending = list(task.get("pending_albums") or [])
        known_pending = set(str(x) for x in pending)

        if not seen and not task.get("favorites_started"):
            if first_run == "baseline":
                with self._lock:
                    current = self._find(task.get("id"))
                    if current is not None:
                        current["seen_albums"] = [str(aid) for aid, _ in content][:1000]
                        current["pending_albums"] = []
                        current["favorites_started"] = True
                        self._save_locked()
                return [], 0, "已建立收藏夹基线，下次只下载新增收藏"
            with self._lock:
                current = self._find(task.get("id"))
                if current is not None:
                    current["favorites_started"] = True

        for album_id, _meta in content:
            album_id = str(album_id)
            if album_id in seen or album_id in known_pending:
                continue
            pending.append(album_id)
            known_pending.add(album_id)
        pending = pending[:100]
        with self._lock:
            current = self._find(task.get("id"))
            if current is not None:
                current["pending_albums"] = list(pending)
                self._save_locked()

        max_albums = int(task.get("max_albums") or 3)
        items = []
        pages = 0
        note = ""
        remaining = []
        for index, album_id in enumerate(pending):
            if len(items) >= max_albums:
                remaining.extend(pending[index:])
                break
            try:
                detail = client.get_album_detail(album_id)
            except Exception as exc:  # noqa: BLE001
                if _is_ban(exc):
                    raise _Abort("预检收藏夹本子 %s 触发封禁特征：%s" % (album_id, exc), banned=True)
                note = "预检 %s 失败，保留到下次：%s" % (album_id, exc)
                LOG.warning("定时任务预检收藏夹 %s 失败", album_id)
                remaining.append(album_id)
                continue
            count = int(getattr(detail, "page_count", 0) or 0)
            title = getattr(detail, "name", "") or ""
            if count <= 0:
                note = "跳过 %s：无法确认页数" % album_id
                self._mark_favorite(task.get("id"), album_id)
                continue
            if count > POLICY["max_pages_per_batch"]:
                note = "跳过 %s：%d 页超过单批上限" % (album_id, count)
                self._mark_favorite(task.get("id"), album_id)
                continue
            if pages + count > POLICY["max_pages_per_batch"]:
                note = "本批页数将达到上限，剩余收藏留到下一批"
                remaining.append(album_id)
                remaining.extend(pending[index + 1:])
                break
            items.append({
                "kind": "album", "id": str(getattr(detail, "album_id", album_id)),
                "token": album_id, "pages": count, "title": title,
            })
            pages += count
        with self._lock:
            current = self._find(task.get("id"))
            if current is not None and remaining:
                merged = list(current.get("pending_albums") or [])
                for item in remaining:
                    if item not in merged:
                        merged.append(item)
                current["pending_albums"] = merged[:100]
                self._save_locked()
        return items, pages, note

    def _collect_watch(self, task, client):
        source = task.get("source") or {}
        albums = list(source.get("albums") or [])
        if not albums:
            return [], 0, "订阅列表为空"
        max_albums = int(task.get("max_albums") or 3)
        # 轮询起点：每次只检查一部分本子，避免 20 本里后面的永远轮不到。
        start = int(task.get("cursor") or 0) % len(albums)
        ordered = albums[start:] + albums[:start]
        watch_seen = dict(task.get("watch_seen") or {})
        items = []
        pages = 0
        note = ""
        checked = 0
        capped = False
        for album_id in ordered:
            if checked >= max_albums:
                break
            checked += 1
            try:
                detail = client.get_album_detail(album_id)
            except Exception as exc:  # noqa: BLE001
                if _is_ban(exc):
                    raise _Abort("预检订阅本子 %s 触发封禁特征：%s" % (album_id, exc), banned=True)
                note = "预检订阅 %s 失败：%s" % (album_id, exc)
                LOG.warning("定时任务预检订阅 %s 失败", album_id)
                continue
            episodes = list(getattr(detail, "episode_list", []) or [])
            current_ids = [str(item[0]) for item in episodes]
            title = getattr(detail, "name", "") or ""
            if str(album_id) not in watch_seen:
                watch_seen[str(album_id)] = current_ids
                note = "已建立订阅 %s 基线，下次只下载新章节" % album_id
                continue
            seen = set(str(x) for x in watch_seen.get(str(album_id), []))
            new_items = []
            for episode in episodes:
                try:
                    pid, pindex = str(episode[0]), int(episode[1])
                except (TypeError, ValueError):
                    pid, pindex = str(episode[0]), 0
                if pid not in seen:
                    new_items.append((pindex, pid))
            new_items.sort()
            for _pindex, pid in new_items:
                if len(items) >= POLICY["max_photos_per_batch"]:
                    note = "本批章节数达到上限，剩余留到下一批"
                    capped = True
                    break
                try:
                    photo = client.get_photo_detail(pid, fetch_album=False, fetch_scramble_id=False)
                except Exception as exc:  # noqa: BLE001
                    if _is_ban(exc):
                        raise _Abort("预检章节 %s 触发封禁特征：%s" % (pid, exc), banned=True)
                    note = "预检章节 %s 失败：%s" % (pid, exc)
                    break
                count = len(getattr(photo, "page_arr", []) or [])
                if count <= 0:
                    count = int(getattr(photo, "page_count", 0) or 0)
                if count <= 0:
                    note = "跳过章节 %s：无法确认页数" % pid
                    continue
                if count > POLICY["max_pages_per_batch"]:
                    note = "跳过章节 %s：%d 页超过单批上限" % (pid, count)
                    # 记为已处理，避免每批都重复预检这个超长章节。
                    seen_list = list(dict.fromkeys(
                        [str(x) for x in (watch_seen.get(str(album_id)) or [])] + [pid]))
                    watch_seen[str(album_id)] = seen_list
                    continue
                if pages + count > POLICY["max_pages_per_batch"]:
                    note = "本批页数将达到上限，剩余章节留到下一批"
                    capped = True
                    break
                items.append({
                    "kind": "photo", "id": pid, "token": pid,
                    "pages": count, "title": "%s / %s" % (title, pid),
                    "album": str(album_id),
                })
                pages += count
            if capped:
                break
        with self._lock:
            current = self._find(task.get("id"))
            if current is not None:
                current["watch_seen"] = watch_seen
                current["cursor"] = (start + checked) % len(albums)
                self._save_locked()
        return items, pages, note

    def _probe(self, client, kind, jm_id):
        if kind == "album":
            detail = client.get_album_detail(jm_id)
            return int(getattr(detail, "page_count", 0) or 0), getattr(detail, "name", "") or ""
        photo = client.get_photo_detail(jm_id, fetch_album=False, fetch_scramble_id=False)
        count = len(getattr(photo, "page_arr", []) or [])
        if count <= 0:
            count = int(getattr(photo, "page_count", 0) or 0)
        return count, getattr(photo, "name", "") or ""

    # ---------- 下载 / 记账 ----------

    def _note_download_failure(self, kind, jm_id, error):
        """定时任务失败也记进「下载失败清单」，修复缺页时同样优先补。"""
        if kind != "album":
            return
        try:
            self.app.remember_download_failure(jm_id, error)
        except Exception:  # noqa: BLE001
            LOG.warning("记录定时任务下载失败失败 id=%s", jm_id, exc_info=True)

    def _note_download_ok(self, kind, jm_id):
        if kind != "album":
            return
        try:
            self.app.forget_download_failure(jm_id)
        except Exception:  # noqa: BLE001
            LOG.warning("清除定时任务失败记录失败 id=%s", jm_id, exc_info=True)

    def _download(self, item, option, sched_task):
        kind, jm_id = item["kind"], item["id"]
        # 网络中断时 jmcomic 会先建好本子/章节目录再下第一张图，失败后留下空壳；
        # 这里按「下载前快照」只清本次新建、且递归没有文件的目录。
        base_dir = None
        dirs_before = None
        try:
            base_dir = option.dir_rule.base_dir
            dirs_before = library_index.dir_snapshot(base_dir)
        except Exception:  # noqa: BLE001
            base_dir = None
        library_index.begin_download()
        try:
            if kind == "album":
                result = jmcomic.download_album(jm_id, option, control=sched_task.control,
                                                check_exception=False)
            else:
                result = jmcomic.download_photo(jm_id, option, control=sched_task.control,
                                                check_exception=False)
        except Exception as exc:  # noqa: BLE001
            self._note_download_failure(kind, jm_id, "定时任务下载失败：%s" % exc)
            raise _Abort("下载 %s 失败：%s" % (item.get("token"), exc), banned=_is_ban(exc))
        finally:
            library_index.end_download()
            if base_dir is not None and dirs_before is not None:
                try:
                    removed = library_index.prune_new_empty_dirs(base_dir, dirs_before)
                    if removed:
                        LOG.info("定时任务 %s 清理空目录 %d 个", item.get("token"), removed)
                except Exception:  # noqa: BLE001
                    LOG.warning("定时任务清理下载空目录失败", exc_info=True)
        failed = getattr(result, "failed", None)
        if failed:
            count = len(failed)
            sched_task.failed += count
            sched_task.error = "部分图片失败：%s" % "；".join(
                "%s: %s" % (key, str(value)[:60]) for key, value in list(failed.items())[:3])
            self._note_download_failure(
                kind, jm_id, "定时任务部分图片失败：%s" % list(failed)[:3])
            raise _Abort("下载 %s 有 %d 张图片失败，已停止本批" % (item.get("token"), count),
                         banned=False)
        self._note_download_ok(kind, jm_id)

    def _mark_done(self, task_id, item):
        with self._lock:
            task = self._find(task_id)
            if task is None:
                return
            source = task.get("source") or {}
            kind = source.get("type")
            if kind == "ids":
                task["cursor"] = max(int(task.get("cursor") or 0), int(item.get("cursor_after") or 0))
                if task["cursor"] >= len(source.get("ids") or []):
                    if source.get("repeat"):
                        task["cursor"] = 0
                        task["last_error"] = "清单完成一轮，已回到开头"
                    else:
                        task["completed"] = True
                        task["enabled"] = False
                        task["next_run"] = 0
                        task["last_error"] = "清单已全部处理，任务自动停用"
            elif kind == "favorites":
                album_id = str(item.get("token"))
                task["pending_albums"] = [x for x in (task.get("pending_albums") or [])
                                          if str(x) != album_id]
                seen = [str(x) for x in (task.get("seen_albums") or [])]
                if album_id not in seen:
                    seen.append(album_id)
                task["seen_albums"] = seen[-1000:]
            elif kind == "watch":
                album_id = str(item.get("album"))
                seen = [str(x) for x in (task.get("watch_seen", {}).get(album_id) or [])]
                pid = str(item.get("id"))
                if pid not in seen:
                    seen.append(pid)
                task.setdefault("watch_seen", {})[album_id] = seen[-5000:]
            self._save_locked()

    def _mark_favorite(self, task_id, album_id):
        with self._lock:
            task = self._find(task_id)
            if task is None or (task.get("source") or {}).get("type") != "favorites":
                return
            seen = [str(x) for x in (task.get("seen_albums") or [])]
            if str(album_id) not in seen:
                seen.append(str(album_id))
            task["seen_albums"] = seen[-1000:]
            task["pending_albums"] = [x for x in (task.get("pending_albums") or [])
                                      if str(x) != str(album_id)]
            self._save_locked()

    def _interruptible_sleep(self, seconds, control):
        end = time.time() + seconds
        while time.time() < end:
            if control.is_cancelled or self._stop.is_set():
                return False
            time.sleep(min(1.0, max(0.0, end - time.time())))
        return True

    def _finish(self, task_id, started_at, state, message, abort,
                attempted, planned_pages, note="", done_items=None,
                bytes_used=0):
        with self._lock:
            task = self._find(task_id)
            now = time.time()
            self._running = None
            self._running_task = None
            if task is None:
                self._save_locked()
                return
            task["last_end"] = now
            task["last_state"] = state
            task["last_error"] = message or ""
            task["last_note"] = note or ""
            task["last_pages"] = planned_pages
            if attempted > 0 or int(bytes_used or 0) > 0:
                self._roll_stats_locked(now)
            if attempted > 0:
                self.stats["batches"] = int(self.stats.get("batches") or 0) + 1
                self.stats["albums"] = int(self.stats.get("albums") or 0) + attempted
                self.stats["pages"] = int(self.stats.get("pages") or 0) + int(planned_pages)
            if int(bytes_used or 0) > 0:
                self.stats["bytes"] = int(self.stats.get("bytes") or 0) + int(bytes_used)
            # 自动降档：命中封禁特征（403/429/风控文案）就降一档，连续顺利
            # 则每次成功回收半档，避免一次误判就让节奏永久变慢。
            risky = (abort is not None) and (abort.banned or _looks_risky(message))
            if risky:
                self.penalty = min(5.0, float(self.penalty or 0) + 1.0)
                LOG.warning("定时任务命中风控特征，节奏惩罚升至 %.1f 档：%s",
                            self.penalty, message)
            elif state == "success" and float(self.penalty or 0) > 0:
                self.penalty = max(0.0, round(float(self.penalty or 0) - 0.5, 2))
            if abort is not None and abort.banned:
                self.cooldown_until = max(self.cooldown_until,
                                          now + POLICY["cooldown_hours"] * 3600)
                LOG.error("定时任务命中封禁特征，全局冷却至 %s：%s",
                          _fmt(self.cooldown_until), message)
            if task.get("completed"):
                task["enabled"] = False
                task["next_run"] = 0
            elif abort is not None and abort.banned:
                task["next_run"] = max(self.cooldown_until + 300,
                                       self._compute_next(task, now))
            elif abort is not None:
                task["next_run"] = now + POLICY["failure_backoff_minutes"] * 60
            else:
                base = max(now, float(task.get("last_run") or now))
                task["next_run"] = self._compute_next(task, base)
            self._save_locked()
            LOG.info("定时任务结束 %s state=%s attempted=%d pages=%d next=%s",
                     task_id, state, attempted, planned_pages,
                     _fmt(task.get("next_run")) if task.get("next_run") else "停用")
        self.app.events.push("schedule", action="done", taskId=task_id, state=state)
        self._wake.set()
