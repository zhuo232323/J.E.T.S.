# -*- coding: utf-8 -*-
"""JMComic HUD 后端核心：搜索、下载任务、本地库、代理、设置、导出。"""
import base64
import ctypes
import hashlib
import json
import logging
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
import zipfile
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import __version__ as HUD_VERSION
from .logging_setup import (
    install_exception_hooks,
    level_name,
    log_dir,
    log_file,
    reset_request_id,
    set_level as set_log_level,
    set_request_id,
    setup as setup_logging,
)

# ---------------------------------------------------------------- 路径

FROZEN = bool(getattr(sys, "frozen", False))
if FROZEN:
    ROOT = Path(sys.executable).resolve().parent
    WEB_DIR = Path(getattr(sys, "_MEIPASS", ROOT)) / "web"
else:
    ROOT = Path(__file__).resolve().parents[1]
    WEB_DIR = Path(__file__).resolve().parent / "web"

OPTION_PATH = ROOT / "option.yml"
STATE_DIR = ROOT / ".hud"
THUMB_DIR = STATE_DIR / "thumbs"
COVER_DIR = STATE_DIR / "covers"
# 日志独立放在项目根目录 logs/，不混在 .hud 状态目录里。
LOG_DIR = ROOT / "logs"
TASK_LOG_DIR = LOG_DIR / "tasks"
for _d in (STATE_DIR, THUMB_DIR, COVER_DIR, LOG_DIR, TASK_LOG_DIR):
    _d.mkdir(parents=True, exist_ok=True)

setup_logging(ROOT)
LOG = logging.getLogger("jmhud.core")

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "_tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "_tools"))
os.environ.setdefault("JM_OPTION_PATH", str(OPTION_PATH))

import jmcomic  # noqa: E402
import jmsearch  # noqa: E402
import proxy_doctor as proxy_tool  # noqa: E402
from jmcomic import DownloadControl, JmOption, JmcomicText  # noqa: E402
from jmcomic.common import ProxyBuilder, fix_filepath, fix_windir_name  # noqa: E402
from jmcomic.jm_exception import JmcomicException, MissingAlbumPhotoException  # noqa: E402
from jmcomic.jm_option import DirRule  # noqa: E402
from PIL import Image, ImageOps  # noqa: E402

from .vpn import VpnError, VpnManager  # noqa: E402
from .schedule import ScheduleManager  # noqa: E402
from .covers import CoverCache, CoverError  # noqa: E402
from .translate import LocalTranslator, TranslationError  # noqa: E402
from .network import NetworkOptimizer, NetworkError  # noqa: E402
from .checkin import CheckinError, CheckinManager  # noqa: E402
from .webcheckin import WebCheckin  # noqa: E402
from .memory import LIMIT_RANGES, MemoryError, MemoryStore  # noqa: E402
from . import library as library_index  # noqa: E402
from . import recommend as recommend_book  # noqa: E402
from . import core_update as core_update_tool  # noqa: E402
from . import tags as tagbook  # noqa: E402
from . import net as net_ext  # noqa: E402
from . import repair as repair_tool  # noqa: E402
from . import treefix as treefix_tool  # noqa: E402
from . import video_jobs as video_jobs_tool  # noqa: E402
from . import video_import as video_import_tool  # noqa: E402
from . import hotkey as hotkey_tool  # noqa: E402
from .download_failures import DownloadFailureStore  # noqa: E402
from .prefs import Prefs, clean_bool, clean_log_level, clean_network_mode  # noqa: E402

# 线路顺序由 hud/network.py 负责，别再让 jmcomic 在建客户端时同步拉域名列表。
net_ext.own_domains()

IMAGE_EXTS = jmsearch.IMAGE_EXTS
TEST_ALBUM = 350234
VERSION = HUD_VERSION

# 启动后延迟这么久再做后台线路重测，先让界面和缓存数据出来。
AUTO_NETWORK_DELAY = 25.0

# 队列里两个任务之间留一点间隔，别把站点当测速靶子（准则：单次 5~10 本）。
QUEUE_GAP_SECONDS = 3.0
# 单个任务最多装几个车号（手输、库内多选、一键修复都按这个数均分）。
MAX_TASK_IDS = 5
# 一次提交的总数上限：超过就先拆任务，而不是直接拒绝。
MAX_SUBMIT_IDS = 200
# 窗口最小尺寸：普通模式要装得下标题栏 46 + 页签 40 + 控制台 132 和至少一行内容，
# 否则 .main（overflow:hidden）会被挤成 0 高度，界面看着就像「打不开」。
# 精简模式只留标题栏，所以只在切换时临时把最小高度压到 84。
NORMAL_MIN_SIZE = (520, 260)
COMPACT_MIN_SIZE = (520, 84)
# 一键修复的扫描并发：只查详情页（一个请求），4 路够了，也不至于把站点打疼。
REPAIR_SCAN_WORKERS = 4
# 并发上限按《部署说明》第十一节：图上 8、章节 4，走代理时由用户再减半。
MAX_IMAGE_THREADS = 8
MAX_PHOTO_THREADS = 4

# 只认纯数字的小号段，避免把 URL 里的连字符误判成区间。
RANGE_ID_RE = re.compile(r"(\d{1,12})\s*[-~－–—]\s*(\d{1,12})")
ALBUM_DIR_RE = re.compile(r"^(?:JM)?([0-9]{4,})$", re.I)
ALBUM_ID_MARK_RE = re.compile(r"\[JM(\d{4,})\]", re.I)
AUTH_CACHE_PATH = STATE_DIR / "auth.json"
# 保护 auth.json 的「读-改-写」，见 _update_auth_cache()
_AUTH_CACHE_LOCK = threading.Lock()
COVER_SETTINGS_PATH = STATE_DIR / "cover.json"
IMPORT_SETTINGS_PATH = STATE_DIR / "import.json"
NAMING_SETTINGS_PATH = STATE_DIR / "naming.json"
MEMORY_DIR = ROOT / "memory"
MEMORY_SETTINGS_PATH = STATE_DIR / "memory.json"

# ------------------------------------------------- 版本与界面指纹

# 界面静态文件：内容一变（多半是 HUD 更新了），已打开的窗口就自动重载，
# 免得像以前那样一直跑着启动时加载的旧页面，还以为新功能没生效。
WEB_FILES = ("index.html", "app.js", "style.css")


def web_build():
    """hud/web 下界面文件的内容指纹，前端据此判断自己是不是旧页面。"""
    digest = hashlib.sha1()
    for name in WEB_FILES:
        digest.update(name.encode("utf-8"))
        try:
            digest.update((WEB_DIR / name).read_bytes())
        except OSError:
            digest.update(b":missing")
    return digest.hexdigest()[:16]


def version_on_disk(path=None):
    """磁盘上 hud/__init__.py 的版本号；与运行中的 VERSION 不一致说明更新了但还没重启。"""
    target = Path(path) if path else Path(__file__).resolve().parent / "__init__.py"
    try:
        text = target.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    match = re.search(r"__version__\s*=\s*[\"']([^\"']+)[\"']", text)
    return match.group(1) if match else None


# 导入分析只查元数据，可以并行；并发和重试都比下载任务更保守。
IMPORT_META_WORKERS = 4
IMPORT_META_TIMEOUT = 8
IMPORT_META_RETRIES = 1
# 网络整体不可用时，不要让每个本子都等满 16 秒；连续失败几个后直接
# 中止剩余查询，把“网络挂了”尽快反馈给用户。
IMPORT_NETWORK_BREAKER = 4
IMPORT_SCAN_DEADLINE = 120.0

_IMPORT_NETWORK_MARKS = (
    "timeout", "timed out", "connection", "failed to perform",
    "curl: (7)", "curl: (28)", "curl: (35)", "curl: (52)", "curl: (56)",
    "请求重试全部失败", "http 502", "http 503", "http 504",
    "proxy", "ssl", "eof occurred",
)


def _is_import_network_error(exc):
    text = str(exc or "").lower()
    return any(mark in text for mark in _IMPORT_NETWORK_MARKS)


# ---------------------------------------------------------------- 工具


def _read_auth_cache():
    try:
        data = json.loads(AUTH_CACHE_PATH.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    return data if isinstance(data, dict) else {}


def _write_text_atomic(path, text, encoding="utf-8"):
    """同目录唯一临时文件 + 原子替换：写失败不会留下半截配置。

    临时名带 pid，避免与其它进程（例如 vpn.cmd / 命令行工具）撞名。
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("%s.%d.tmp" % (path.name, os.getpid()))
    try:
        tmp.write_text(text, encoding=encoding)
        os.replace(tmp, path)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
    return path


def _write_auth_cache(data):
    payload = dict(data or {})
    _write_text_atomic(
        AUTH_CACHE_PATH, json.dumps(payload, ensure_ascii=False, indent=2))
    try:
        os.chmod(AUTH_CACHE_PATH, 0o600)
    except OSError:
        pass


def _update_auth_cache(**fields):
    # 登录写 cookies 与「自动登录」开关可能并发改同一份 auth.json，
    # 读改写必须串行，否则后写的一方会用旧快照覆盖刚写好的字段。
    with _AUTH_CACHE_LOCK:
        data = _read_auth_cache()
        data.update(fields)
        _write_auth_cache(data)
        return data


def _read_cover_settings():
    try:
        data = json.loads(COVER_SETTINGS_PATH.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {"enabled": False}
    if not isinstance(data, dict):
        return {"enabled": False}
    return {"enabled": bool(data.get("enabled", False))}


def _write_cover_settings(enabled):
    COVER_SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = COVER_SETTINGS_PATH.with_name(COVER_SETTINGS_PATH.name + ".tmp")
    tmp.write_text(json.dumps({"enabled": bool(enabled)}, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    os.replace(tmp, COVER_SETTINGS_PATH)


def _read_import_settings():
    """导入设置：max_albums=0 表示不限制。"""
    try:
        data = json.loads(IMPORT_SETTINGS_PATH.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        data = {}
    if not isinstance(data, dict):
        data = {}
    try:
        value = int(data.get("max_albums", 0) or 0)
    except (TypeError, ValueError):
        value = 0
    return {"max_albums": max(0, min(value, 10000))}


def _write_import_settings(max_albums):
    value = max(0, min(int(max_albums or 0), 10000))
    IMPORT_SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = IMPORT_SETTINGS_PATH.with_name(IMPORT_SETTINGS_PATH.name + ".tmp")
    tmp.write_text(json.dumps({"max_albums": value}, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    os.replace(tmp, IMPORT_SETTINGS_PATH)
    return value


def _read_naming_settings():
    """文件/目录命名设置：默认在末尾追加车号 [JM<id>]。"""
    try:
        data = json.loads(NAMING_SETTINGS_PATH.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        data = {}
    if not isinstance(data, dict):
        data = {}
    return {"append_id": bool(data.get("append_id", True))}


def _write_naming_settings(append_id):
    if isinstance(append_id, str):
        append_id = append_id.strip().lower() not in ("0", "false", "no", "off", "")
    NAMING_SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = NAMING_SETTINGS_PATH.with_name(NAMING_SETTINGS_PATH.name + ".tmp")
    tmp.write_text(json.dumps({"append_id": bool(append_id)},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, NAMING_SETTINGS_PATH)
    return bool(append_id)


def _yaml_scalar(value):
    if value is None:
        return "null"
    return json.dumps(str(value), ensure_ascii=False)


def _set_auth_line(lines, key, value):
    """在 option.yml 的 auth 段中改一个标量，保留注释和其余内容。"""
    in_auth = False
    auth_index = None
    insert_at = None
    for i, line in enumerate(lines):
        stripped = line.strip()
        indent = len(line) - len(line.lstrip(" "))
        if not stripped or stripped.startswith("#"):
            continue
        if indent == 0:
            if stripped.startswith("auth:"):
                in_auth = True
                auth_index = i
                insert_at = i + 1
                continue
            if in_auth:
                break
        if in_auth and indent == 2 and ":" in stripped:
            key_name = stripped.split(":", 1)[0].strip()
            insert_at = i + 1
            if key_name == key:
                body = line.split(":", 1)[1]
                comment = ""
                match = re.search(r"\s{2,}#.*$", body)
                if match:
                    comment = body[match.start():].rstrip("\n")
                lines[i] = "  %s: %s%s\n" % (key, _yaml_scalar(value), comment)
                return
    if auth_index is None:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        lines.extend(["auth:\n", "  %s: %s\n" % (key, _yaml_scalar(value))])
        return
    lines.insert(insert_at or auth_index + 1, "  %s: %s\n" % (key, _yaml_scalar(value)))


def _plain_cookies(value):
    if hasattr(value, "src_dict"):
        value = value.src_dict
    return dict(value) if isinstance(value, dict) else {}


# ---------------------------------------------------------------- 工具


def jsonable(value):
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [jsonable(v) for v in value]
    return str(value)


def split_evenly(items, limit=MAX_TASK_IDS):
    """把一串 id 平均拆成若干份，每份不超过 limit。

    「取整平均分」而不是「按 limit 切」：12 个 / 上限 5 → 3 份各 4 个，
    而不是 5+5+2（最后一份太少，白占一次任务启动和队列间隔）。
    """
    items = list(items)
    if not items:
        return []
    limit = max(1, int(limit or 1))
    parts = -(-len(items) // limit)  # 向上取整
    base, extra = divmod(len(items), parts)
    chunks, start = [], 0
    for index in range(parts):
        size = base + (1 if index < extra else 0)
        chunks.append(items[start:start + size])
        start += size
    return chunks


def page_gap(local_count, remote_count):
    """页数差：远端有、本地没有的张数；本地比远端多时返回 0（不算问题）。"""
    try:
        local = int(local_count or 0)
        remote = int(remote_count or 0)
    except (TypeError, ValueError):
        return 0
    return max(0, remote - local)


def _repair_failure_text(album_failed, page_failed, conflict_pages):
    """修复任务的失败文案。

    「整本没读到」和「某页没补回」是两回事，混在一个计数里会显示成
    「有 1 页没能补回」，让用户以为只差一页。
    """
    parts = []
    if album_failed:
        parts.append("%d 个本子读取失败" % album_failed)
    if page_failed:
        parts.append("%d 页没能补回" % page_failed)
    if conflict_pages:
        parts.append("%d 页因路径冲突无法定位" % conflict_pages)
    return "，".join(parts) + "，详见任务日志"


def _short_error_text(exc, fallback):
    """把 jmcomic/网络异常压成一行能放进提示框的文案。"""
    text = str(exc or "").strip()
    if not text:
        return fallback
    line = text.splitlines()[0].strip()
    return line[:300] or fallback


def parse_ids(text):
    raw = str(text or "").strip()
    # 允许「350234 - 350238」这种带空格的号段写法。
    raw = re.sub(r"\s*([-~－–—])\s*", r"\1", raw)
    tokens = [t for t in re.split(r"[\s,，]+", raw) if t]
    if not tokens:
        raise ValueError("请输入车号")
    albums, photos = [], []
    ranged = False
    for token in tokens:
        lower = token.lower()
        if lower[:1] in ("p", "a") and token[1:].isdigit():
            # 全角数字也要收下（输入法很容易打出１２３），但『²』这类字符拒绝。
            digits = library_index.ascii_digits(token[1:])
            if digits is None:
                raise ValueError("车号只能是数字：%s" % token)
            if lower.startswith("p"):
                photos.append(digits)
            else:
                albums.append(digits)
            continue
        range_match = RANGE_ID_RE.fullmatch(token)
        if range_match:
            # int() 会把全角/阿拉伯-印度数字一并规整成 ASCII。
            start, end = (int(part) for part in range_match.groups())
            if start > end:
                raise ValueError("号段起点不能大于终点：%s" % token)
            if end - start + 1 > MAX_SUBMIT_IDS:
                raise ValueError("号段一次最多 %d 个；更大的范围请拆开下载" % MAX_SUBMIT_IDS)
            albums.extend(str(i) for i in range(start, end + 1))
            ranged = True
            continue
        value = JmcomicText.parse_to_jm_id(token)
        digits = library_index.ascii_digits(value)
        if digits is not None:
            albums.append(digits)
        elif str(value).isdigit():
            raise ValueError("车号只能是数字：%s" % token)
        else:
            albums.append(value)
    if ranged and len(albums) + len(photos) > MAX_SUBMIT_IDS:
        raise ValueError("号段一次最多 %d 个；更大的范围请拆开下载" % MAX_SUBMIT_IDS)
    if len(albums) + len(photos) > MAX_SUBMIT_IDS:
        raise ValueError("一次最多提交 %d 个；这么多请分批，或交给定时任务" % MAX_SUBMIT_IDS)
    return albums, photos


def natural_key(text):
    return [int(part) if part.isdigit() else part.lower()
            for part in re.split(r"(\d+)", str(text))]


def human_size(size):
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return ("%d B" % int(value)) if unit == "B" else ("%.1f %s" % (value, unit))
        value /= 1024
    return "%.1f TB" % value


def first_image(folder):
    try:
        for dirpath, dirnames, filenames in os.walk(folder):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            images = sorted(
                (f for f in filenames if f.lower().endswith(IMAGE_EXTS)),
                key=natural_key,
            )
            if images:
                return Path(dirpath) / images[0]
    except OSError:
        pass
    return None


def list_images(folder):
    folder = Path(folder)
    images = sorted(
        (p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTS),
        key=lambda p: natural_key(p.name),
    )
    return images


def image_info(path):
    try:
        with Image.open(path) as im:
            return im.width, im.height
    except Exception:  # noqa: BLE001
        return 0, 0


# ---------------------------------------------------------------- 文件管理

_INVALID_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
}


def validate_filename(name):
    name = str(name or "").strip()
    if not name:
        raise ValueError("名称不能为空")
    if len(name) > 120:
        raise ValueError("名称太长（最多 120 字）")
    if name in (".", ".."):
        raise ValueError("名称不合法")
    if _INVALID_NAME.search(name):
        raise ValueError('名称不能包含 \\ / : * ? " < > |')
    if name[-1] in " .":
        raise ValueError("名称不能以点或空格结尾")
    if name.split(".")[0].upper() in _RESERVED_NAMES:
        raise ValueError("系统保留名称，换一个吧")
    return name


def sanitize_folder_name(name):
    name = re.sub(r'[\\/:*?"<>|]', "_", str(name or ""))
    name = re.sub(r"\s+", " ", name).strip().strip(". ")
    name = name[:100].strip(". ")
    return name or "未命名"


def album_folder_name(title, album_id, append_id=True):
    """生成本子一级目录名；开启时在末尾追加 `` [JM<id>]``。"""
    name = sanitize_folder_name(title)
    # 全角/阿拉伯-印度数字统一写成 ASCII，避免出现 [JM１２３４] 这种目录名。
    album_id = library_index.ascii_digits(str(album_id or "").strip())
    if not append_id or not album_id:
        return name
    if ALBUM_ID_MARK_RE.search(name):
        return name
    suffix = " [JM%s]" % album_id
    if len(name) + len(suffix) > 100:
        name = name[:max(1, 100 - len(suffix))].rstrip(" .") or "未命名"
    return name + suffix


def _is_single_chapter(album):
    """本子只有一个章节时，jmcomic 会用本子名当章节名，导致目录重复一层。"""
    episodes = getattr(album, "episode_list", None)
    if not episodes:
        return True
    try:
        return len(episodes) <= 1
    except TypeError:
        return False


class _AlbumSuffixDirRule(DirRule):
    """下载规则会带 ``{...}`` 前缀，需让本子根目录也包含该段。

    jmcomic 默认的 ``only_album_rules`` 只认以 A 开头的段；这里显式拼
    Bd + 非章节段，保证 zip/img2pdf 等插件拿到正确的本子根目录。
    单章节本子的 ``Ptitle`` 与 ``Atitle`` 相同，这里把重复的一层目录去掉，
    图片直接落在本子目录里（与历史下载的目录形态一致）。
    """

    def decide_album_root_dir(self, album):
        parts = []
        for rule, parser in self.parser_list:
            if rule.startswith("P"):
                continue
            path = parser(album, None, rule)
            if parser != self.parse_bd_rule:
                path = JmcomicText.to_zh(str(path), self.normalize_zh)
                path = fix_windir_name(path).strip()
            parts.append(path)
        return fix_filepath("/".join(parts))

    def decide_image_save_dir(self, album, photo):
        save_dir = super().decide_image_save_dir(album, photo)
        if photo is None or album is None or not _is_single_chapter(album):
            return save_dir
        try:
            root = self.decide_album_root_dir(album)
        except Exception:  # noqa: BLE001
            # 只有章节信息、拿不到本子属性时（例如仅下载单章）保持原样即可
            return save_dir
        root_text = str(root).rstrip("/\\")
        text = str(save_dir)
        if not text.startswith(root_text):
            return save_dir
        # 只折叠「本子目录下的直接子目录」这一层，避免误伤多级自定义规则。
        rest = text[len(root_text):].strip("/\\")
        if rest and "/" not in rest and "\\" not in rest:
            return root
        return save_dir


class _SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("wFunc", ctypes.c_uint),
        ("pFrom", ctypes.c_wchar_p),
        ("pTo", ctypes.c_wchar_p),
        ("fFlags", ctypes.c_ushort),
        ("fAnyOperationsAborted", ctypes.c_int),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", ctypes.c_wchar_p),
    ]


def recycle_paths(paths):
    """用 Windows 回收站删除，避免误删无法恢复。"""
    paths = [str(Path(p).resolve()) for p in paths]
    if not paths:
        return
    from_path = "\0".join(paths) + "\0\0"
    # FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
    flags = 0x40 | 0x10 | 0x04 | 0x400
    operation = _SHFILEOPSTRUCTW(
        None, 3, from_path, None, flags, False, None, None)
    result = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(operation))
    if result != 0:
        raise OSError("移入回收站失败（错误码 %s）" % result)


# ---------------------------------------------------------------- 事件


class EventBus:
    def __init__(self, limit=4000):
        self._events = deque(maxlen=limit)
        self._seq = 0
        self._lock = threading.Lock()

    @property
    def seq(self):
        with self._lock:
            return self._seq

    def push(self, kind, **data):
        with self._lock:
            self._seq += 1
            event = {"seq": self._seq, "kind": kind}
            event.update(jsonable(data))
            self._events.append(event)
            return self._seq

    def snapshot(self, since=0):
        """在同一临界区里取「事件列表 + 游标」，避免前端重复收到同一条事件。

        分成 seq 和 since() 两次调用时，恰好在中间 push 的事件会既不在本轮
        响应的 events 里、又小于等于前端记下的 seq，于是下一轮又被返回一次。
        """
        with self._lock:
            return self._seq, [e for e in self._events if e["seq"] > since]

    def since(self, seq):
        with self._lock:
            return [e for e in self._events if e["seq"] > seq]


# ---------------------------------------------------------------- 任务


class DownloadTask:
    def __init__(self, task_id, albums, photos, state="running", kind="download", rels=None):
        self.id = task_id
        self.kind = kind
        self.rels = list(rels or [])
        self.albums = albums
        self.photos = photos
        self.state = state
        self.total = 0
        self.done = 0
        self.failed = 0
        self.failed_albums = 0
        # 章节/图片两级计数：章节数用于估算整批进度，图片数是真实工作量。
        self.chapters_total = 0
        self.chapters_done = 0
        self.photo_total = 0
        self.photo_done = 0
        self.photo_closed = False
        self.albums_seen = set()
        self.photos_seen = set()
        self.error = None
        self.started = time.time() if state == "running" else None
        self.queued_at = time.time()
        self.finished = None
        self.control = DownloadControl()
        self.log_path = TASK_LOG_DIR / ("%s.log" % task_id)
        self._log_file = None

    @property
    def ids(self):
        if self.kind == "repair":
            return list(self.rels)
        return list(self.albums) + ["p" + p for p in self.photos]

    def _photo_fraction(self):
        """当前章节内部的图片进度（0~1），用来让进度条在章节内部平滑移动。

        章节已经下完（photo.after）时返回 0：完整章节由 chapters_done 计数，
        再叠加一次会让进度条在换章瞬间跳两格（曾经 1/3 章显示成 66.7%）。
        """
        if self.photo_total <= 0 or self.photo_closed:
            return 0.0
        return min(0.99, max(0.0, self.photo_done / float(self.photo_total)))

    def percent(self):
        """0~100 的进度。优先用章节数（整批总量稳定），没有章节信息时退回图片数。"""
        if self.chapters_total > 0:
            if self.state in ("success", "partial"):
                return 100.0
            done = self.chapters_done + self._photo_fraction()
            return round(min(1.0, max(0.0, done / self.chapters_total)) * 100, 1)
        if self.total <= 0:
            return 0.0
        return round(min(1.0, max(0.0, self.done / float(self.total))) * 100, 1)

    def snapshot(self):
        # 排队中的任务 elapsed 表示“已等待时长”（队列列表用），下载耗时从 started 起算。
        elapsed = round((self.finished or time.time()) - (self.started or self.queued_at), 1)
        return {
            "id": self.id,
            "kind": self.kind,
            "ids": self.ids,
            "state": self.state,
            "total": self.total,
            "done": self.done,
            "failed": self.failed,
            "failed_albums": self.failed_albums,
            "chapters_total": self.chapters_total,
            "chapters_done": self.chapters_done,
            "photos_total": self.photo_total,
            "photos_done": self.photo_done,
            "percent": self.percent(),
            "error": self.error,
            "started": self.started,
            "queued_at": self.queued_at,
            "finished": self.finished,
            "elapsed": elapsed,
        }

    def _ensure_log(self):
        if self._log_file is None:
            try:
                self._log_file = open(self.log_path, "a", encoding="utf-8")
            except OSError:
                self._log_file = False
        return self._log_file

    def write_log(self, level, text):
        handle = self._ensure_log()
        if not handle:
            return
        try:
            handle.write("[%s] %s %s\n" % (
                time.strftime("%H:%M:%S"), level.upper(), text))
            handle.flush()
        except Exception:  # noqa: BLE001
            pass

    def close(self):
        try:
            if self._log_file:
                self._log_file.close()
        except Exception:  # noqa: BLE001
            pass
        self._log_file = None


# ---------------------------------------------------------------- 主应用


class HudApp:
    def __init__(self):
        self.events = EventBus()
        self._option = None
        self._option_mtime = 0
        self._client = None
        self._client_mtime = 0
        self._client_lock = threading.RLock()
        self.task = None
        self._task_lock = threading.Lock()
        self.queue = []
        self._queue_lock = threading.RLock()
        self._pump_running = False
        self._task_seq = 0
        # 一键修复的扫描状态：只存内存，重启后重新扫。
        self._repair_scan = None
        self._repair_scan_lock = threading.RLock()
        self._repair_scan_thread = None
        self._thumb_lock = threading.Lock()
        self._cover_lock = threading.RLock()
        self._cover_client = None
        self._cover_client_mtime = 0
        # 大图预览要原尺寸封面，单独一把锁，避免和缩略图互相阻塞。
        self._cover_orig_lock = threading.Lock()
        # 推荐结果在内存里放 30 分钟：画像和候选都从记忆/站内来，没必要每次点开都重算。
        self._recommend_lock = threading.RLock()
        self._recommend_cache = None
        # 推荐要能「换一批」：搜索客户端不能复用带缓存的封面客户端（见 _recommend_http）。
        self._recommend_client = None
        self._recommend_client_mtime = 0
        self._recommend_client_lock = threading.RLock()
        # 每次「换一批」递增 turn 用来错开翻页，并记下上一批出过的本子，
        # 下一批优先换新血。
        self._recommend_turn = 0
        self._recommend_last_ids = []
        # 文件树修复是离线重操作：扫描 + 执行共用一把锁，避免两个窗口同时动文件。
        self._treefix_lock = threading.RLock()
        # 发评论必须走网页端客户端，和上面取封面/详情用的 API 客户端分开建。
        self._comment_lock = threading.RLock()
        self._comment_client = None
        self._comment_client_mtime = 0
        self._cover_enabled = bool(_read_cover_settings().get("enabled", False))
        # 界面偏好（日志级别/库页封面开关）单独存 .hud/prefs.json，重启后继续生效。
        self.prefs = Prefs(STATE_DIR / "prefs.json")
        # 下载失败记录：默认常开、无开关；「一键修复缺页」按它优先补这些本子。
        self.failures = DownloadFailureStore(STATE_DIR / "download-failures.json")
        self._apply_saved_log_level()
        self._restore_network_mode()
        self._cover_cache = CoverCache(STATE_DIR, self._fetch_cover)
        self._translator = LocalTranslator(
            ROOT / "models",
            STATE_DIR / "translate_cache.json",
            STATE_DIR / "translate.json",
        )
        self.memory = None
        try:
            self.memory = MemoryStore(MEMORY_DIR, MEMORY_SETTINGS_PATH)
        except Exception:  # noqa: BLE001
            LOG.exception("初始化记忆文件夹失败（搜索/详情/封面仍可正常使用）")
        self._memory_refresh_lock = threading.Lock()
        self._memory_refreshing = set()
        self._prune_stop = threading.Event()
        self._enrich_lock = threading.Lock()
        self._enrich_running = False
        self.window = None
        # 老板键：全局快捷键，按下隐藏窗口、再按恢复；换键在设置页做。
        self._boss_lock = threading.RLock()
        self._boss_key = None
        self._boss_spec = ""
        self._boss_hidden = False
        self._normal_size = (940, 660)
        self._compact = False
        self._min_size_applied = False
        self._min_scale = None
        self.import_task = None
        self._import_lock = threading.Lock()
        self.video_import_task = None
        self._video_import_lock = threading.Lock()
        self._import_scan_lock = threading.Lock()
        self._import_meta_lock = threading.RLock()
        self._import_meta_cached = None
        self._import_meta_mtime = 0
        self._account_lock = threading.RLock()
        # 保护 option.yml 的「读-改-写」和跨文件设置提交，见 save_settings()
        self._settings_lock = threading.RLock()
        self._login_state = "idle"
        self._login_error = ""
        _auth_cache = _read_auth_cache()
        try:
            self._login_at = float(_auth_cache.get("saved_at") or 0)
        except (TypeError, ValueError):
            self._login_at = 0
        self._account_auto = bool(_auth_cache.get("auto_login", True))
        self._proxy_alive_cache = {}
        self._core_lock = threading.RLock()
        self._core_cache = None
        self._core_updating = False
        self.vpn = None
        try:
            self.vpn = VpnManager(ROOT, events=self.events.push)
            # 旧版本可能在启动文件夹遗留 JMComicHUD.cmd.tmp，每次开机都会弹
            # 「你要如何打开这个文件？」；启动时顺手清掉，用户不用自己去翻。
            self.vpn.cleanup_autostart_leftovers()
        except Exception:  # noqa: BLE001
            LOG.exception("初始化 VPN 模块失败（HUD 其他功能不受影响）")
        self.schedule = None
        self.network = None
        self.checkin = None
        self.webcheckin = None
        self._install_log_handler()
        install_exception_hooks()
        self.events.push("hello", version=VERSION)
        # 自动登录/签到/测速/记忆清理都要等 VPN 自动恢复有结果再联网：VPN 拉起
        # 需要几秒，过早联网会走 127.0.0.1 代理直接失败（日志里签到整片 connection refused）。
        self._vpn_ready = threading.Event()
        self._vpn_resume_async()
        LOG.info(
            "HUD 启动 version=%s python=%s frozen=%s admin=%s root=%s",
            VERSION, sys.version.split()[0], FROZEN, is_admin(), ROOT,
        )
        LOG.info(
            "运行环境 system=%s cwd=%s webview_profile=%s",
            platform.platform(), os.getcwd(), STATE_DIR / "webview",
        )
        try:
            option = self.option()
            LOG.info(
                "配置加载 option=%s impl=%s threads=%s/%s base_dir=%s proxies=%s",
                OPTION_PATH, option.client.impl,
                option.download.threading.image, option.download.threading.photo,
                option.dir_rule.base_dir, option.client.postman.meta_data.proxies,
            )
        except Exception:  # noqa: BLE001
            LOG.exception("初始化时读取 option.yml 失败")
        try:
            self.network = NetworkOptimizer(STATE_DIR, self.option)
            self.network.apply_cached()
        except Exception:  # noqa: BLE001
            LOG.exception("初始化网络线路模块失败（使用 jmcomic 默认域名）")
        try:
            self.webcheckin = WebCheckin(STATE_DIR, self.option)
        except Exception:  # noqa: BLE001
            self.webcheckin = None
            LOG.exception("初始化网页签到模块失败（移动端签到仍可用）")
        try:
            self.checkin = CheckinManager(STATE_DIR, self._checkin_client,
                                          web=self.webcheckin)
        except Exception:  # noqa: BLE001
            LOG.exception("初始化签到模块失败（不影响登录和下载）")
        # 定时任务放在最后启动，确保 option/日志都已就绪。
        try:
            self.schedule = ScheduleManager(self, STATE_DIR)
            self.schedule.start()
        except Exception:  # noqa: BLE001
            LOG.exception("初始化定时任务模块失败（手动下载不受影响）")
        # 账号自动登录放后台，避免网络慢时卡住 HUD 启动。
        threading.Thread(target=self._auto_login_worker, daemon=True,
                         name="auth-auto").start()
        # 线路缓存过期时在后台重测，避免开局的请求全打在最慢/已失效的域名上。
        threading.Thread(target=self._auto_network_worker, daemon=True,
                         name="net-auto").start()
        # 记忆默认无上限，靠后台定期清理失效记录（过期缓存、已下架本子、失效导入记录）。
        threading.Thread(target=self._memory_prune_worker, daemon=True,
                         name="memory-prune").start()

    # ---------- 配置 / 客户端

    def _apply_saved_log_level(self):
        """把上次「应用日志级别」的选择在启动时恢复（环境变量优先）。"""
        name = clean_log_level(self.prefs.get("log_level"))
        if not name or os.environ.get("JM_HUD_LOG_LEVEL"):
            return
        try:
            if level_name() != name:
                set_log_level(name)
                LOG.info("应用已保存的日志级别: %s", name)
        except Exception:  # noqa: BLE001
            LOG.warning("应用已保存的日志级别失败: %r", name)

    @property
    def library_cover(self):
        """库页是否展示封面（默认开）。"""
        return clean_bool(self.prefs.get("library_cover"), True)

    def save_prefs(self, values):
        """保存界面偏好；返回最新偏好 + 设置页快照。"""
        for key, value in (values or {}).items():
            if key == "log_level":
                name = clean_log_level(value)
                if name is None:
                    continue
                self.prefs.set("log_level", name)
                set_log_level(name)
            elif key == "library_cover":
                self.prefs.set("library_cover", clean_bool(value, True))
            elif key == "boss_key":
                self.prefs.set("boss_key", self.apply_boss_key(value))
        return {"prefs": self.prefs.all(), "settings": self.settings()}

    def option(self):
        mtime = OPTION_PATH.stat().st_mtime
        if self._option is None or mtime != self._option_mtime:
            self._option = JmOption.from_file(str(OPTION_PATH))
            self._option_mtime = mtime
            self._hydrate_auth(self._option)
            self._client = None
            LOG.info("已加载 option.yml: %s", OPTION_PATH)
        return self._option

    def _hydrate_auth(self, option):
        """option.yml 没写 cookies 时，用 .hud/auth.json 里上次的登录态续用。"""
        if option.auth.get("cookies"):
            return
        cache = _read_auth_cache()
        if not cache.get("cookies"):
            return
        if str(cache.get("username") or "") != str(option.auth.get("username") or ""):
            return
        option.auth.cookies = _plain_cookies(cache.get("cookies"))
        if cache.get("user_id") is not None:
            option.auth.user_id = str(cache.get("user_id"))

    def client(self):
        with self._client_lock:
            option = self.option()
            if self._client is None or self._client_mtime != self._option_mtime:
                self._client = net_ext.wrap_client(option.new_jm_client())
                self._client_mtime = self._option_mtime
                LOG.info("创建 jmcomic 客户端: %s", type(self._client).__name__)
            return self._client

    def invalidate(self):
        with self._client_lock:
            self._option = None
            self._client = None
        with self._cover_lock:
            self._cover_client = None
            self._cover_client_mtime = 0
        with self._comment_lock:
            self._comment_client = None
            self._comment_client_mtime = 0
        with self._import_meta_lock:
            self._import_meta_cached = None
            self._import_meta_mtime = 0

    @property
    def base_dir(self):
        return Path(self.option().dir_rule.base_dir)

    def _resolve(self, rel):
        base = self.base_dir.resolve()
        target = (base / str(rel)).resolve()
        if target != base and base not in target.parents:
            raise ValueError("非法路径")
        return target

    def _rel(self, path):
        return str(Path(path).resolve().relative_to(self.base_dir.resolve()))

    # ---------- 状态

    @staticmethod
    def _proxy_targets(value):
        """把 proxies 配置（字符串 / dict / JSON 字符串）摊平成 [(scheme, url)]。

        `ProxyBuilder.build_by_str("null")` 会返回 {"http": "null"} 这种占位值，
        requests 拿它当代理地址会直接报错，所以这里先把无意义的占位值过滤掉。
        """
        _PLACEHOLDERS = ("", "null", "none", "off", "{}", "auto", "system")
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return []
            if text.startswith("{"):
                try:
                    value = json.loads(text)
                except Exception:  # noqa: BLE001
                    return [] if text.lower() in _PLACEHOLDERS else [("http", text)]
            else:
                return [] if text.lower() in _PLACEHOLDERS else [("http", text)]
        if not isinstance(value, dict):
            return []
        items = []
        for scheme, url in value.items():
            text = str(url or "").strip()
            if text.lower() not in _PLACEHOLDERS:
                items.append((str(scheme), text))
        return items

    @staticmethod
    def _proxy_addr(text):
        """从 http://127.0.0.1:7890 / socks5h://user@host:1080 里抽出 (host, port)。"""
        raw = str(text or "").strip()
        if "://" in raw:
            raw = raw.split("://", 1)[1]
        raw = raw.split("/", 1)[0]
        if "@" in raw:
            raw = raw.rsplit("@", 1)[1]
        if raw.startswith("["):
            host, _, rest = raw[1:].partition("]")
            port = rest.lstrip(":") or "0"
        elif ":" in raw:
            host, _, port = raw.rpartition(":")
        else:
            host, port = raw, "0"
        try:
            return host, int(port)
        except ValueError:
            return host, 0

    def _proxy_alive(self, address, timeout=0.35):
        """代理端口有没有在监听；结果缓存 5 秒，避免每 12 秒轮询都建连。

        返回 None 表示地址无法解析出端口（例如 "clash" 这类别名），此时不做判断。
        """
        host, port = self._proxy_addr(address)
        if not host or port <= 0:
            return None
        key = "%s:%d" % (host, port)
        cached = self._proxy_alive_cache.get(key)
        if cached and time.time() - cached[0] < 5:
            return cached[1]
        try:
            with socket.create_connection((host, port), timeout=timeout):
                alive = True
        except OSError:
            alive = False
        self._proxy_alive_cache[key] = (time.time(), alive)
        return alive

    def net_mode(self):
        """顶栏「网络状态」：JMComic 的下载实际走代理、系统代理，还是直连。"""
        option = self.option()
        configured = option.client.postman.meta_data.proxies
        follow_system = isinstance(configured, str) and configured.strip().lower() in ("system", "auto")
        try:
            effective = ProxyBuilder.build_by_str(configured) if isinstance(configured, str) else configured
        except Exception:  # noqa: BLE001
            effective = configured
        targets = self._proxy_targets(effective)
        try:
            system_targets = self._proxy_targets(ProxyBuilder.system_proxy())
        except Exception:  # noqa: BLE001
            system_targets = []
        vpn_running = False
        vpn_system = False
        try:
            if self.vpn is not None:
                vpn_running = bool(self.vpn.is_running())
                vpn_system = bool((self.vpn.settings or {}).get("system_proxy"))
        except Exception:  # noqa: BLE001
            vpn_running = vpn_system = False

        def _addr(items):
            return items[0][1] if items else ""

        try:
            desired = clean_network_mode(self.prefs.get("network_mode")) or ""
        except Exception:  # noqa: BLE001
            desired = ""
        tun_on = False
        if vpn_running:
            try:
                tun_on = bool((self.vpn.settings or {}).get("tun"))
            except Exception:  # noqa: BLE001
                tun_on = False

        def _direct_note():
            # 「直连」只对 JMComic 自己的请求生效；TUN 在内核层抓流量，别谎报成直连。
            if tun_on:
                return "（注意：VPN 的 TUN 模式开着，系统层流量仍会被内核接管）"
            return ""

        base = {
            "configured": configured if isinstance(configured, str) else jsonable(configured),
            "follow_system": follow_system,
            "system": _addr(system_targets),
            "vpn_running": vpn_running,
            "vpn_system_proxy": vpn_system,
            "vpn_tun": tun_on,
            # desired：用户在界面三档开关上选的档位（prefs 记忆），
            # mode：option.yml 与系统现状算出来的实际结果。两者不一致时界面要提示。
            "desired": desired,
            "trust_env": net_ext.trust_env(),
        }
        if targets:
            addr = _addr(targets)
            alive = self._proxy_alive(addr)
            dead = alive is False
            if follow_system:
                detail = "JMComic 跟随系统代理 %s（option.yml: proxies: system）" % addr
            else:
                detail = "JMComic 的请求经代理 %s" % addr
            if dead:
                detail += "；但这个端口没有在监听，下载会失败——先启动 VPN 或本机代理"
            elif vpn_running:
                detail += "（VPN 内核运行中）"
            return dict(base, mode="proxy", label="代理未连通" if dead else "代理",
                        warn=dead, proxy=addr, detail=detail)
        if follow_system:
            # proxies: system 但系统代理没开 → requests 会退回直连
            detail = "option.yml 写的是跟随系统代理，但系统代理没有开启，JMComic 实际直连"
            if vpn_running:
                detail += "；VPN 正在运行，可以点「接管 JMComic」把下载指向内核端口"
            detail += _direct_note()
            return dict(base, mode="direct", label="直连", warn=False, proxy="", detail=detail)
        if system_targets:
            addr = _addr(system_targets)
            alive = self._proxy_alive(addr)
            dead = alive is False
            detail = "系统代理指向 %s" % addr
            if dead:
                detail += "，但端口没有在监听"
            detail += "；JMComic 未接管系统代理，下载仍走直连——想走代理请点 VPN 卡片的「接管 JMComic」"
            return dict(base, mode="system", label="系统代理", warn=dead, proxy="", detail=detail)
        return dict(base, mode="direct", label="直连", warn=False, proxy="",
                    detail="JMComic 的请求直接连站点，没有使用代理" + _direct_note())

    # ---------- 内置内核库（jmcomic） ----------

    def core_info(self, force=False):
        """内置 jmcomic 的版本检查：10 分钟内复用缓存，force=True 时强制联网。"""
        now = time.time()
        with self._core_lock:
            cached = dict(self._core_cache) if self._core_cache else None
        if not force and cached and now - float(cached.get("_at") or 0) < 600:
            cached.pop("_at", None)
            cached["cached"] = True
            return cached
        if not force:
            # 没缓存又没要求强制检查：只报本地版本，不联网（启动时不拖慢界面）
            return {
                "local": core_update_tool.local_version(), "latest": "", "newer": False,
                "url": "", "error": "", "proxy": "", "checked_at": "", "cached": False,
            }
        info = core_update_tool.check()
        info["cached"] = False
        with self._core_lock:
            self._core_cache = dict(info, _at=now)
        if info.get("error"):
            LOG.warning("检查内核库版本失败：%s", info["error"])
        else:
            LOG.info("检查内核库：本地 %s，PyPI %s", info.get("local"), info.get("latest"))
        return dict(info)

    def core_update_async(self, version=""):
        """后台把内置内核库更新到 PyPI 最新版；结束时 push `core` 事件。"""
        if self._core_updating:
            raise ValueError("内核库正在更新，请稍候")
        if self.task is not None or self.queue:
            raise ValueError("下载队列还没清空，等下载结束再更新内核库")
        self._core_updating = True
        target = str(version or "").strip()

        def _run():
            def progress(stage, percent, message):
                self.events.push("core", action="progress", percent=percent, message=message)

            try:
                LOG.info("开始更新内置内核库（目标：%s）", target or "PyPI 最新")
                self.events.push("log", level="info", source="hud", text="开始更新内置内核库（jmcomic）…")
                result = core_update_tool.apply(target, progress=progress)
                if result.get("error"):
                    message = "更新内核库失败：%s" % result["error"]
                    LOG.warning(message)
                    self.events.push("log", level="warning", source="hud", text=message)
                    self.events.push("core", action="update", ok=False, error=result["error"])
                    return
                info = {
                    "local": result.get("after") or core_update_tool.local_version(),
                    "latest": result.get("version") or "",
                    "newer": False,
                    "url": "",
                    "error": "",
                    "proxy": core_update_tool.resolve_proxy(),
                    "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "cached": False,
                }
                with self._core_lock:
                    self._core_cache = dict(info, _at=time.time())
                if result.get("changed"):
                    text = "内核库已更新：%s → %s，重启 HUD 后生效（备份 %s）" % (
                        result.get("before"), result.get("after"), result.get("backup") or "无")
                    LOG.info(text)
                    self.events.push("log", level="info", source="hud", text=text)
                self.events.push("core", action="update", ok=True, changed=bool(result.get("changed")),
                                 info=info, backup=result.get("backup") or "")
            except Exception as exc:  # noqa: BLE001
                LOG.exception("更新内核库异常")
                self.events.push("log", level="error", source="hud", text="更新内核库异常：%s" % exc)
                self.events.push("core", action="update", ok=False, error=str(exc))
            finally:
                self._core_updating = False

        threading.Thread(target=_run, name="core-update", daemon=True).start()

    def status(self):
        option = self.option()
        configured = option.client.postman.meta_data.proxies
        try:
            effective = ProxyBuilder.build_by_str(configured) if isinstance(configured, str) else configured
        except Exception:  # noqa: BLE001
            effective = configured
        task = self.task.snapshot() if self.task else None
        return {
            "version": VERSION,
            # 磁盘上的版本：比运行中的新就说明更新过还没重启，前端会提示。
            "version_disk": version_on_disk(),
            # 界面文件指纹：变了就让已经开着的窗口自动重载。
            "web_build": web_build(),
            "jmcomic": getattr(jmcomic, "__version__", "?"),
            "source": os.path.dirname(jmcomic.__file__),
            "frozen": FROZEN,
            "option": str(OPTION_PATH),
            "base_dir": str(self.base_dir),
            "impl": option.client.impl,
            "proxies": jsonable(configured),
            "effective_proxies": jsonable(effective),
            "net_mode": self.net_mode(),
            "system_proxies": jsonable(ProxyBuilder.system_proxy()),
            "threads": [option.download.threading.image, option.download.threading.photo],
            "seq": self.events.seq,
            "task": task,
            "log_level": level_name(),
            "log_file": str(log_file(ROOT)),
            "import": self._import_snapshot(self.import_task) if self.import_task else None,
            "account": self.account_status(),
            "translate": self._translator.status(),
            "cover": self.cover_status(),
            "network": self.network_status(),
            "memory": self.memory_status(),
        }

    # ---------- 搜索

    def _search_fetch(self, query, search_type, page, order, time_, category, sub_category):
        page_obj = jmsearch.fetch_search_page(
            self.client(), search_type, query, page, order, time_, category, sub_category)
        LOG.info("搜索结果 query=%r 共 %s 条 / %s 页", query,
                 page_obj.total, max(1, page_obj.page_count))
        return jmsearch.online_json(
            page_obj, query, search_type, page, order, time_, category, sub_category)

    def _search_refresh_bg(self, key, args):
        try:
            data = self._search_fetch(*args)
            data["memory_key"] = key
            if self.memory is not None:
                self.memory.put_search(key, data)
                self.memory.remember_search(data.get("items") or [])
            # 推给前端的必须是标注过「已入库」的副本：记忆里仍存原始条目，
            # 但前端会用它整页重绘，漏标注会让整页的「已入库」标记全部消失。
            self.events.push("memory_refresh", type="search", key=key,
                             ok=True, data=self._annotate_library(data))
            LOG.info("搜索记忆后台刷新完成 key=%s 共 %s 条", key,
                     len(data.get("items") or []))
        except Exception as exc:  # noqa: BLE001
            LOG.warning("搜索记忆后台刷新失败 key=%s: %s", key, exc)
            self.events.push("memory_refresh", type="search", key=key,
                             ok=False, error=str(exc))

    def search(self, query, search_type="site", page=1, order="mr", time_="a",
               category="0", sub_category=None, force=False):
        page = max(1, int(page or 1))
        args = (query, search_type, page, order, time_, category, sub_category)
        key = None
        if self.memory is not None:
            key = MemoryStore.search_key(
                search_type, query, page, order, time_, category, sub_category)
            if not force:
                state = self.memory.get_search_state(key)
                if state is not None:
                    cached, stale = state
                    cached = dict(cached)
                    cached["memory_hit"] = True
                    cached["memory_key"] = key
                    cached["stale"] = bool(stale)
                    LOG.info("在线搜索命中记忆 query=%r type=%s page=%s 共 %s 条%s",
                             query, search_type, page, len(cached.get("items") or []),
                             "（后台校验）" if stale else "")
                    if stale:
                        self._schedule_memory_refresh("search", key, self._search_refresh_bg, key, args)
                    return self._annotate_library(cached)
        LOG.info("在线搜索 query=%r type=%s page=%s order=%s time=%s category=%s force=%s",
                 query, search_type, page, order, time_, category, force)
        data = self._search_fetch(*args)
        if self.memory is not None:
            data["memory_key"] = key
            try:
                self.memory.put_search(key, data)
                self.memory.remember_search(data.get("items") or [])
            except Exception as exc:  # noqa: BLE001
                LOG.warning("写入搜索记忆失败 query=%r: %s", query, exc)
        return self._annotate_library(data)

    def ranking(self, time_="w", order="mv", category="0", page=1):
        page = max(1, int(page or 1))
        page_obj = self.client().categories_filter(
            page=page, time=time_, category=category, order_by=order)
        data = jmsearch.online_json(page_obj, "排行榜", "ranking", page, order, time_, category, None)
        data["title"] = "排行榜"
        return self._annotate_library(data)

    def _library_album_ids(self, force=False):
        """本地库里已有车号的目录映射 {车号: 目录名}，60 秒缓存。

        只 scandir 顶层目录、不数图片，成本可以忽略；搜索结果每次都要标注是否入库。
        """
        now = time.time()
        cache = getattr(self, "_library_ids_cache", None)
        if not force and cache and now - cache[0] < 60:
            return cache[1]
        mapping = {}
        try:
            base = Path(self.base_dir)
        except Exception:  # noqa: BLE001 - 还没加载 option.yml 时不要拖垮搜索
            LOG.debug("拿不到本地库路径，跳过「已入库」标注")
            return mapping
        try:
            for child in os.scandir(str(base)):
                if not child.is_dir() or child.name.startswith("."):
                    continue
                album_id = library_index.album_id_of(child.name)
                if album_id and str(album_id) not in mapping:
                    mapping[str(album_id)] = child.name
        except OSError:
            LOG.exception("扫描本地库车号失败: %s", self.base_dir)
        self._library_ids_cache = (now, mapping)
        return mapping

    def _annotate_library(self, data):
        """给搜索结果补 in_library / library_rel（不污染记忆缓存里的原始条目）。"""
        if not isinstance(data, dict):
            return data
        mapping = self._library_album_ids()
        rows = []
        for item in data.get("items") or []:
            if not isinstance(item, dict):
                rows.append(item)
                continue
            row = dict(item)
            rel = mapping.get(str(row.get("id") or ""))
            row["in_library"] = bool(rel)
            row["library_rel"] = rel or ""
            rows.append(row)
        data = dict(data)
        data["items"] = rows
        return data

    def search_local(self, query):
        """本地搜索：目录名、车号、标题、作者、TAG 一起匹配。

        先全量索引再过滤，这样「tag:xxx」和「作者名」也能命中——jmsearch 原生
        只按目录名匹配，缺一块能力。
        """
        base = self.base_dir
        albums = {}
        if self.memory is not None:
            try:
                albums = self.memory.albums_snapshot()
            except Exception:  # noqa: BLE001
                LOG.exception("读取本子记忆失败，本地搜索降级为仅目录名匹配")
        raw = jmsearch.scan_local(str(base), "")
        for item in raw:
            cover = first_image(item["path"])
            item["cover"] = self._rel(cover) if cover else None
        entries = library_index.build_items(raw, albums)
        hits = library_index.filter_items(entries, query or "", "")
        hits = library_index.sort_items(hits, "time", "desc")
        items = [dict(item, image_count=item["count"],
                      in_library=True, library_rel=item.get("rel") or "")
                 for item in hits]
        LOG.info("本地搜索 query=%r 命中 %s 个目录（%s）", query, len(items), base)
        return {"query": query, "base_dir": str(base), "count": len(items), "items": items}

    def _album_fetch(self, album_id):
        album = self.client().get_album_detail(album_id)
        LOG.debug("获取本子详情 id=%s title=%r", album.album_id, album.name)
        return {
            "id": album.album_id,
            "title": album.name,
            "author": "、".join(album.authors) or album.author,
            "tags": album.tags,
            "works": album.works,
            "actors": album.actors,
            "description": album.description,
            "pages": album.page_count,
            "episodes": len(album.episode_list),
            "pub_date": album.pub_date,
            "update_date": album.update_date,
            "views": album.views,
            "likes": album.likes,
            "comments": album.comment_count,
        }

    @staticmethod
    def _album_gone(exc):
        resp = getattr(exc, "resp", None)
        code = getattr(resp, "status_code", None)
        if code in (404, 410):
            return True
        if isinstance(exc, MissingAlbumPhotoException):
            return True
        text = str(exc)
        return any(mark in text for mark in ("404", "410", "不存在本子", "本子不存在", "已被删除", "已下架"))

    def _album_refresh_bg(self, album_id):
        try:
            data = self._album_fetch(album_id)
            if self.memory is not None:
                self.memory.put_album(data)
            # 同搜索：前端拿它重绘详情弹窗，未标注会让「重新下载」变回「下载」。
            self.events.push("memory_refresh", type="album", id=album_id,
                             ok=True, data=self._annotate_library_album(data))
            LOG.info("本子详情记忆后台刷新完成 id=%s title=%r", album_id, data.get("title"))
        except Exception as exc:  # noqa: BLE001
            if self._album_gone(exc):
                if self.memory is not None:
                    self.memory.remove_album(album_id)
                self.events.push("memory_refresh", type="album", id=album_id,
                                 ok=True, deleted=True,
                                 error="本子可能已下架")
                LOG.warning("本子详情记忆后台校验发现已下架 id=%s: %s", album_id, exc)
                return
            LOG.warning("本子详情记忆后台刷新失败 id=%s: %s", album_id, exc)
            self.events.push("memory_refresh", type="album", id=album_id,
                             ok=False, error=str(exc))

    def album(self, album_id, force=False):
        album_id = str(album_id or "").strip()
        if self.memory is not None and not force:
            state = self.memory.album_state(album_id)
            if state is not None:
                cached, stale = state
                cached = dict(cached)
                cached["memory_hit"] = True
                cached["stale"] = bool(stale)
                LOG.debug("命中本子记忆 id=%s title=%r%s", album_id,
                          cached.get("title"), "（后台校验）" if stale else "")
                if stale:
                    self._schedule_memory_refresh("album", album_id,
                                                  self._album_refresh_bg, album_id)
                return self._annotate_library_album(cached)
        try:
            data = self._album_fetch(album_id)
        except Exception as exc:  # noqa: BLE001
            if self._album_gone(exc) and self.memory is not None:
                self.memory.remove_album(album_id)
            raise
        if self.memory is not None:
            try:
                self.memory.put_album(data)
            except Exception as exc:  # noqa: BLE001
                LOG.warning("写入本子记忆失败 id=%s: %s", album_id, exc)
        return self._annotate_library_album(data)

    # ---------- 推荐

    def _recommend_http(self):
        # 推荐是锦上添花，用独立的轻量客户端：只试 1 次、超时 5 秒。
        # 关键是 cache=False：默认 client.cache=True 会把 search 结果永久缓存在
        # client 里，常驻进程里「换一批」随机翻页全部命中缓存，候选池永远
        # 不变，也就换不出新本子。
        with self._recommend_client_lock:
            mtime = OPTION_PATH.stat().st_mtime if OPTION_PATH.exists() else 0
            if self._recommend_client is None or mtime != self._recommend_client_mtime:
                option = self.option().copy_option()
                option.client.retry_times = 1
                client = net_ext.wrap_client(option.new_jm_client(cache=False))
                try:
                    client.postman.meta_data["timeout"] = 5
                except Exception:  # noqa: BLE001
                    pass
                self._recommend_client = client
                self._recommend_client_mtime = mtime
            return self._recommend_client

    def _recommend_profile(self):
        """用「已入库 + 记忆里有 TAG」的本子算画像。"""
        mapping = self._library_album_ids()
        albums = []
        if self.memory is not None:
            try:
                snapshot = self.memory.albums_snapshot()
            except Exception as exc:  # noqa: BLE001 - 记忆坏了不能拖垮推荐
                LOG.warning("读取记忆失败，推荐画像按空处理: %s", exc)
                snapshot = {}
            for album_id, meta in (snapshot or {}).items():
                if str(album_id) not in mapping or not isinstance(meta, dict):
                    continue
                if not (meta.get("tags") or meta.get("author") or meta.get("works")):
                    continue
                albums.append(meta)
        profile = recommend_book.build_profile(albums)
        profile["library_total"] = len(mapping)
        profile["tagged"] = len(albums)
        return profile, mapping

    @staticmethod
    def _recommend_item(album_id, info):
        info = info or {}
        # api 版字段是 category/category_sub，值可能是 dict 也可能是字符串；
        # html 版只给 name/tags，所以这里全部按缺省处理。
        category = info.get("category") or {}
        sub = info.get("category_sub") or info.get("sub_category") or {}

        def _title(value):
            if isinstance(value, dict):
                return str(value.get("title") or "")
            return str(value or "")

        return {
            "id": str(album_id),
            "title": str(info.get("name") or ""),
            "author": str(info.get("author") or ""),
            "tags": recommend_book._clean_list(info.get("tags")),
            "category": _title(category),
            "sub_category": _title(sub),
        }

    def _recommend_fetch(self, profile, turn=0):
        """按画像取候选：前 4 个 TAG + 前 2 个作者，各取一页。

        turn 是「换一批」次数：每个来源的页码按 (turn + 序号) 轮转，
        让每次刷新都换到不同的页，而不是每次随机撞同一页。
        """
        client = self._recommend_http()
        groups, errors = [], []
        plan = [("tag", row["name"]) for row in (profile.get("tags") or [])[:4]]
        plan += [("author", row["name"]) for row in (profile.get("authors") or [])[:2]]
        try:
            turn = int(turn or 0)
        except (TypeError, ValueError):
            turn = 0
        for index, (kind, value) in enumerate(plan):
            try:
                # 页码在 1..5 之间轮转，并叠加序号，避免所有来源永远同一页。
                page_no = ((turn + index) % 5) + 1
                page_obj = jmsearch.fetch_search_page(
                    client, kind, value, page_no, "mr", "a", "0", None)
                items = []
                for album_id, info in (page_obj.content or []):
                    item = self._recommend_item(album_id, info)
                    # 移动端 API 的搜索结果不带 tags 字段：按搜索词补进去，
                    # 否则这些候选打分为 0，会被 rank 全部丢掉。
                    if kind == "tag" and value not in item["tags"]:
                        item["tags"] = [value] + item["tags"][:3]
                    if kind == "author" and not item["author"]:
                        item["author"] = value
                    items.append(item)
                groups.append({"kind": kind, "value": value, "items": items})
            except Exception as exc:  # noqa: BLE001 - 单个来源失败就跳过
                label = "TAG" if kind == "tag" else "作者"
                errors.append("%s「%s」：%s" % (label, value, exc))
                LOG.warning("推荐取候选失败 %s=%r: %s", kind, value, exc)
        return groups, errors

    def recommend(self, force=False, limit=36):
        try:
            limit = max(6, min(int(limit or 36), 120))
        except (TypeError, ValueError):
            limit = 36
        profile, mapping = self._recommend_profile()
        if not profile.get("tags") and not profile.get("authors"):
            LOG.info("推荐跳过：本地库还没有可用的 TAG/作者画像（入库 %d）",
                     len(mapping))
            return {"ok": True, "need_tags": True, "profile": profile,
                    "items": [], "errors": [], "cached": False}
        signature = hashlib_key(repr((sorted(mapping), profile.get("tags"),
                                      profile.get("authors"))))
        now = time.time()
        with self._recommend_lock:
            cache = self._recommend_cache
            if not force and cache and cache.get("signature") == signature \
                    and now - cache.get("at", 0) < 1800:
                data = dict(cache["data"])
                data["cached"] = True
                return data
            turn = int(getattr(self, "_recommend_turn", 0) or 0)
            if force:
                turn += 1
                self._recommend_turn = turn
            last_ids = list(getattr(self, "_recommend_last_ids", []) or [])
        # 「换一批」时避开上一批出过的本子；候选不够时 rank 会自动回填。
        exclude_ids = set(last_ids) if force else set()
        groups, errors = self._recommend_fetch(profile, turn)
        items = recommend_book.rank(profile, groups, list(mapping), limit=limit,
                                    exclude_ids=exclude_ids)
        offline = False
        if not items:
            # 站内全失败或候选都被排除了：退到记忆里「看过但没入库」的本子。
            offline = True
            albums = []
            if self.memory is not None:
                try:
                    albums = [meta for meta in self.memory.albums_snapshot().values()
                              if isinstance(meta, dict)]
                except Exception:  # noqa: BLE001
                    albums = []
            items = recommend_book.rank_local(profile, albums, list(mapping),
                                              limit=limit,
                                              exclude_ids=exclude_ids)
        if items:
            # 记下这一批出过的本子，下次「换一批」优先避开它们。
            with self._recommend_lock:
                self._recommend_last_ids = [str(row.get("id") or "") for row in items
                                            if row.get("id")][:200]
        profile["categories"] = recommend_book.summarize_categories(items)
        data = {"ok": True, "need_tags": False, "offline": offline,
                "online": bool(groups), "profile": profile, "items": items,
                "errors": errors[:3], "at": now, "cached": False}
        if not offline and items:
            with self._recommend_lock:
                self._recommend_cache = {"signature": signature, "at": now,
                                         "data": data}
        LOG.info("推荐完成 画像TAG=%d 作者=%d 候选=%d 输出=%d 离线=%s 失败=%d",
                 len(profile.get("tags") or []), len(profile.get("authors") or []),
                 sum(len(group["items"]) for group in groups), len(items),
                 offline, len(errors))
        return data

    # ---------- 评论

    def _comment_http(self):
        """写评论只有网页端接口能用：API 客户端里 album_comment 直接未实现。

        网页域名用 WebCheckin 的探测结果（带缓存、跟当前代理开关一致），
        免得这里走 jmcomic 自带的永久网域跳转——那条路径不认 HUD 的直连开关。
        """
        with self._comment_lock:
            mtime = OPTION_PATH.stat().st_mtime if OPTION_PATH.exists() else 0
            if self._comment_client is not None and mtime == self._comment_client_mtime:
                return self._comment_client
            option = self.option().copy_option()
            option.client.impl = "html"
            domain = ""
            try:
                if self.webcheckin is not None:
                    domain = self.webcheckin.resolve_domain()
            except Exception:  # noqa: BLE001
                LOG.info("解析网页域名失败，退回 jmcomic 自动跳转", exc_info=True)
            if domain:
                jmcomic.JmModuleConfig.DOMAIN_HTML_LIST = [domain]
            elif not jmcomic.JmModuleConfig.DOMAIN_HTML_LIST:
                raise ValueError(
                    "网页端不可用：连不上禁漫网页域名，先在「设置 → 网络」检查代理/VPN 后再发评论")
            try:
                option.client.retry_times = 1
                option.client.postman.meta_data["timeout"] = 12
            except Exception:  # noqa: BLE001
                pass
            try:
                client = net_ext.wrap_client(option.new_jm_client())
            except Exception as exc:  # noqa: BLE001
                LOG.warning("创建网页端客户端失败: %s", exc)
                raise ValueError("网页端不可用：%s" % _short_error_text(exc, "创建网页端客户端失败"))
            self._comment_client = client
            self._comment_client_mtime = mtime
            LOG.info("创建网页端客户端（写评论用）domain=%s", domain or "自动")
            return self._comment_client

    def _reset_comment_client(self):
        with self._comment_lock:
            self._comment_client = None
            self._comment_client_mtime = 0

    @staticmethod
    def _comment_item(comment):
        return {
            "id": str(comment.comment_id or ""),
            "parent_id": None if comment.parent_comment_id is None
                         else str(comment.parent_comment_id),
            "nickname": comment.nickname or comment.username or "",
            "content": comment.content or "",
            "at": comment.created_at or "",
            "likes": comment.likes,
            "spoiler": bool(comment.is_spoiler),
            "replies": [HudApp._comment_item(reply) for reply in (comment.replies or [])],
        }

    def album_comments(self, album_id, page=1):
        album_id = str(album_id or "").strip()
        if not album_id:
            raise ValueError("缺少车号")
        try:
            page_no = max(1, int(page or 1))
        except (TypeError, ValueError):
            page_no = 1
        client = self.client()
        try:
            result = client.album_pagination(album_id, page=page_no)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("获取评论失败 album=%s page=%s: %s", album_id, page_no, exc)
            raise ValueError(_short_error_text(exc, "获取评论失败"))
        total = result.total
        if total is None:
            try:
                total = self.album(album_id).get("comments")
            except Exception:  # noqa: BLE001
                total = None
        return {
            "album_id": album_id,
            "page": page_no,
            "total": int(total or 0),
            "pages": result.page_count or 1,
            "items": [self._comment_item(item) for item in (result.content or [])],
        }

    def post_comment(self, album_id, content, reply_to=None):
        album_id = str(album_id or "").strip()
        content = str(content or "").strip()
        if not album_id:
            raise ValueError("缺少车号")
        if not content:
            raise ValueError("评论内容不能为空")
        if len(content) > 500:
            content = content[:500]
        if not _plain_cookies(self.option().auth.get("cookies")):
            raise ValueError("请先在「设置 → 账号」登录，登录后才能发表评论")
        reply_to = str(reply_to or "").strip() or None
        try:
            ret = self._comment_http().album_comment(album_id, content, comment_id=reply_to)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("发表评论失败 album=%s: %s", album_id, exc)
            raise ValueError(_short_error_text(exc, "发表评论失败"))
        try:
            cid = str(ret.model().cid or "")
        except Exception:  # noqa: BLE001
            cid = ""
        LOG.info("发表评论 album=%s reply_to=%s cid=%s", album_id, reply_to, cid)
        return {"album_id": album_id, "comment_id": cid, "reply_to": reply_to}

    def _annotate_library_album(self, data):
        """本子详情也带上 in_library，详情弹窗里的按钮可以跟着变。"""
        if not isinstance(data, dict):
            return data
        rel = self._library_album_ids().get(str(data.get("id") or ""))
        data = dict(data)
        data["in_library"] = bool(rel)
        data["library_rel"] = rel or ""
        return data

    def _publish_library_change(self, reason=""):
        """本地库目录变了：作废车号缓存，并把最新车号集合推给前端。

        前端据此就地刷新搜索结果的「已入库」标记（下载完成后不用重新搜索），
        也顺手解决 rename/delete/导入之后 60 秒缓存仍然陈旧的问题。
        库路径不可用时只清缓存、不推事件，免得把界面上的标记误清空。
        """
        self._library_ids_cache = None
        try:
            base = Path(self.base_dir)
            available = base.is_dir()
        except Exception:  # noqa: BLE001 - 还没加载 option.yml 时不要拖垮主流程
            available = False
            base = getattr(self, "base_dir", None)
        if not available:
            LOG.debug("本地库路径不可用，跳过「已入库」标记广播: %s", base)
            return False
        try:
            ids = sorted(self._library_album_ids(force=True))
        except Exception:  # noqa: BLE001 - 扫描失败不影响主流程
            LOG.exception("重新扫描本地库车号失败: %s", base)
            return False
        LOG.info("本地库车号更新（%s）: %s 个", reason or "-", len(ids))
        self.events.push("library_changed", ids=ids)
        return True

    def _schedule_memory_refresh(self, kind, key, func, *args):
        """同一类同一 key 只跑一个后台刷新线程，避免重复请求。"""
        token = (kind, str(key))
        with self._memory_refresh_lock:
            if token in self._memory_refreshing:
                return False
            self._memory_refreshing.add(token)

        def runner():
            try:
                func(*args)
            except Exception:  # noqa: BLE001
                LOG.exception("记忆后台刷新异常 kind=%s key=%s", kind, key)
            finally:
                with self._memory_refresh_lock:
                    self._memory_refreshing.discard(token)

        threading.Thread(target=runner, daemon=True,
                         name="hud-memory-%s" % kind).start()
        return True

    # ---------- 本地库 / 阅读

    def _video_library_entries(self):
        """已下载的 H 站视频（videos/）也并入本地库；只读文件，不访问网络。"""
        try:
            rows = video_jobs_tool.library_videos(ROOT / "videos")
        except Exception:  # noqa: BLE001
            LOG.exception("扫描视频目录失败")
            return []
        for row in rows:
            filename = row.get("filename") or ""
            if filename:
                row["rel"] = "videos/" + filename
        return library_index.build_video_items(rows)

    def _library_entries(self):
        """扫描下载根目录并合成条目（车号/标题/TAG/日期），列表与去重共用。"""
        base = self.base_dir
        raw = jmsearch.scan_local(str(base), "")
        listed = {item["rel"] for item in raw}
        try:
            for child in sorted(base.iterdir(), key=lambda p: natural_key(p.name)):
                if child.is_dir() and not child.name.startswith(".") and child.name not in listed:
                    raw.append({
                        "rel": child.name, "path": str(child),
                        "image_count": 0, "size": 0,
                    })
        except OSError:
            LOG.exception("扫描下载根目录失败: %s", base)
        albums = {}
        if self.memory is not None:
            try:
                albums = self.memory.albums_snapshot()
            except Exception:  # noqa: BLE001
                LOG.exception("读取本子记忆失败（本地库只显示目录名）")
        scanned = []
        for item in raw:
            cover = first_image(item["path"])
            entry = dict(item)
            entry["cover"] = self._rel(cover) if cover else None
            scanned.append(entry)
        items = library_index.build_items(scanned, albums)
        get_videos = getattr(self, "_video_library_entries", None)
        if get_videos is not None:
            items.extend(get_videos())
        return items

    def library(self, sort="time", order="desc", tag="", q=""):
        """本地库列表：车号/标题/TAG/日期 + 排序 + 关键词与 TAG 过滤。"""
        base = self.base_dir
        entries = self._library_entries()
        # TAG 面板基于关键词过滤后的全集统计：切换 TAG 时标签不会忽隐忽现。
        scoped = library_index.filter_items(entries, q, "")
        groups = library_index.facets(scoped)
        sort_name, order_name = library_index.normalize_sort(sort, order)
        visible = library_index.filter_items(scoped, "", tag)
        visible = library_index.sort_items(visible, sort_name, order_name)
        return {
            "base_dir": str(base),
            "items": visible,
            "count": len(visible),
            "total": len(entries),
            "tags": groups,
            "stats": library_index.stats(entries),
            "sort": sort_name,
            "order": order_name,
            "tag_keys": library_index.split_tags(tag),
            "query": str(q or ""),
        }

    def library_tags(self, query="", limit=12):
        """TAG 词表 + 记忆里出现过的 TAG + 输入建议。"""
        try:
            limit = max(1, min(int(limit or 12), 200))
        except (TypeError, ValueError):
            limit = 12
        extra = []
        seen = set()
        if self.memory is not None:
            try:
                for record in self.memory.albums_snapshot().values():
                    for name in library_index.clean_tags(record.get("tags")):
                        key = tagbook.normalize(name)
                        if key and key not in seen:
                            seen.add(key)
                            extra.append(name)
            except Exception:  # noqa: BLE001
                LOG.exception("读取本子记忆 TAG 失败")
        get_videos = getattr(self, "_video_library_entries", None)
        for item in (get_videos() if get_videos is not None else []):
            for name in item.get("tags") or []:
                key = tagbook.normalize(name)
                if key and key not in seen:
                    seen.add(key)
                    extra.append(name)
        return {
            "catalog": tagbook.catalog(),
            "categories": [name for name, _ in tagbook.CATEGORIES],
            "extra": extra[:200],
            "popular": [tagbook.display(name) for name in tagbook.POPULAR],
            "suggest": tagbook.suggest(query, extra, limit),
            "count": len(tagbook.all_tags()),
        }

    def enrich_library(self, limit=0):
        """后台给还没有 TAG 的车号目录补详情；limit=0 表示把缺的全补完。"""
        with self._enrich_lock:
            if self._enrich_running:
                return {"ok": True, "running": True, "queued": 0}
            self._enrich_running = True
        try:
            count = max(0, min(int(limit or 0), 2000))
        except (TypeError, ValueError):
            count = 0
        threading.Thread(target=self._enrich_worker, args=(count,), daemon=True,
                         name="hud-library-enrich").start()
        return {"ok": True, "running": True, "queued": count or "all"}

    def _enrich_worker(self, limit):
        done = failed = total = 0
        started = time.time()
        state = {"n": 0}
        guard = threading.Lock()
        error = ""
        try:
            albums = self.memory.albums_snapshot() if self.memory is not None else {}
            raw = jmsearch.scan_local(str(self.base_dir), "")
            entries = library_index.build_items(raw, albums)
            todo = []
            for item in entries:
                if not item.get("id"):
                    continue
                record = albums.get(item["id"]) or {}
                if record.get("complete"):
                    continue
                todo.append(item)
            if limit:
                todo = todo[:limit]
            total = len(todo)
            self.events.push("library_enrich", done=0, total=total, failed=0, running=True)
            if not todo:
                LOG.info("本地库没有需要补全 TAG 的车号")
                return

            def work(item):
                nonlocal done, failed
                try:
                    self.album(item["id"], force=False)
                    with guard:
                        done += 1
                except Exception as exc:  # noqa: BLE001
                    with guard:
                        failed += 1
                    LOG.warning("补全本子详情失败 id=%s: %s", item.get("id"), exc)
                with guard:
                    state["n"] += 1
                    now = state["n"]
                if now % 5 == 0 or now == total:
                    self.events.push("library_enrich", done=done, total=total,
                                     failed=failed, running=True)

            # 小幅并发：3 个线程足够把 172 本压到一两分钟，又不至于把站方打急
            with ThreadPoolExecutor(max_workers=3, thread_name_prefix="enrich") as pool:
                list(pool.map(work, todo))
            LOG.info("本地库 TAG 补全结束 成功=%s 失败=%s 用时=%.1fs", done, failed, time.time() - started)
        except Exception as exc:  # noqa: BLE001
            error = str(exc)
            LOG.exception("本地库 TAG 补全异常")
        finally:
            with self._enrich_lock:
                self._enrich_running = False
            self.events.push("library_enrich", done=done, total=total,
                             failed=failed, ok=not bool(error), finished=True,
                             error=error)

    def rename_library(self, rel, name):
        source = self._resolve(rel)
        base = self.base_dir.resolve()
        if source == base:
            raise ValueError("不能重命名下载根目录")
        name = validate_filename(name)
        target = source.parent / name
        if target.exists():
            raise ValueError("同名文件/目录已存在")
        os.rename(str(source), str(target))
        new_rel = self._rel(target)
        LOG.info("重命名: %s -> %s", rel, new_rel)
        self._publish_library_change("重命名目录")
        return {"ok": True, "rel": new_rel, "name": name}

    def delete_library(self, rels):
        if isinstance(rels, str):
            rels = [rels]
        if not isinstance(rels, (list, tuple)):
            raise ValueError("参数错误")
        base = self.base_dir.resolve()
        targets = []
        for rel in dict.fromkeys(str(item) for item in rels if str(item).strip()):
            path = self._resolve(rel)
            if path == base:
                raise ValueError("不能删除下载根目录")
            if path.exists():
                targets.append((rel, path))
        if not targets:
            raise ValueError("没有可删除的目录")
        recycle_paths([path for _, path in targets])
        deleted = []
        for rel, path in targets:
            if path.exists():
                raise OSError("移入回收站失败：%s" % rel)
            deleted.append(rel)
        LOG.info("移入回收站: %s", ", ".join(deleted))
        self._publish_library_change("删除目录")
        return {"ok": True, "deleted": deleted}

    @staticmethod
    def _duplicate_item(item):
        """重复车号报告里给前端看的精简条目。"""
        return {
            "rel": str(item.get("rel") or ""),
            "title": item.get("album_title") or item.get("title") or "",
            "count": int(item.get("count") or 0),
            "expect": int(item.get("expect") or 0),
            "size": int(item.get("size") or 0),
            "size_human": item.get("size_human") or library_index.human_size(item.get("size")),
            "added": item.get("added") or "",
        }

    def library_duplicates(self):
        """列出同一车号出现多个目录的分组：保留最完整的一份，其余可清理。

        只读操作：不改动文件，前端拿这份报告给用户确认。
        """
        try:
            entries = self._library_entries()
        except Exception:  # noqa: BLE001
            LOG.exception("扫描本地库查找重复车号失败")
            return {"ok": True, "groups": [], "ids": [], "removable": 0,
                    "size": 0, "size_human": "0 B"}
        groups = []
        removable = 0
        total_size = 0
        for row in library_index.duplicate_groups(entries):
            keep = self._duplicate_item(row["keep"])
            others = [self._duplicate_item(item) for item in row["others"]]
            size = sum(item["size"] for item in others)
            removable += len(others)
            total_size += size
            groups.append({
                "id": row["id"],
                "title": keep["title"],
                "keep": keep,
                "others": others,
                "count": len(others),
                "size": size,
                "size_human": library_index.human_size(size),
            })
        return {
            "ok": True,
            "groups": groups,
            "ids": [row["id"] for row in groups],
            "removable": removable,
            "size": total_size,
            "size_human": library_index.human_size(total_size),
        }

    def delete_library_duplicates(self, ids=None):
        """把「同一车号的多余目录」移入回收站，每个车号保留最完整的一份。

        `ids` 为空时处理全部重复车号；服务端重新扫描，不信任前端传来的 rel。
        """
        wanted = {str(item).strip() for item in (ids or []) if str(item).strip()}
        report = self.library_duplicates()
        rels = []
        kept = []
        for group in report["groups"]:
            if wanted and group["id"] not in wanted:
                continue
            kept.append({"id": group["id"], "rel": group["keep"]["rel"]})
            rels.extend(item["rel"] for item in group["others"])
        if not rels:
            raise ValueError("没有重复车牌号的目录")
        result = self.delete_library(rels)
        result["kept"] = kept
        result["groups"] = len(kept)
        LOG.info("清理重复车号：%s 组，移入回收站 %s 个", len(kept), len(rels))
        return result

    # ---------- 文件树修复（离线）

    def _treefix_items(self):
        """把库条目压成 treefix 需要的 {rel, id, count}，不带封面等展示字段。"""
        return [{"rel": item.get("rel"), "id": item.get("id"),
                 "count": item.get("count")} for item in self._library_entries()]

    def library_tree_scan(self):
        """只读扫描下载目录：重复车号、同本子内重复文件、空目录。"""
        with self._treefix_lock:
            items = self._treefix_items()
            try:
                return treefix_tool.scan(self.base_dir, items)
            except treefix_tool.TreeFixError as exc:
                raise ValueError(str(exc))

    def library_tree_fix(self):
        """执行修复：合并重复车号、去掉同本子内重复文件、清空目录。

        所有被移除的内容进 `<下载目录>/.hud-treefix/<时间戳>/`，附清单和还原脚本。
        下载进行中会拒绝执行，避免和下载线程抢同一个目录。
        """
        with self._treefix_lock:
            if library_index.active_downloads() > 0:
                raise ValueError("正在下载，等当前任务结束再修复文件树")
            items = self._treefix_items()
            try:
                result = treefix_tool.apply(self.base_dir, items)
            except treefix_tool.TreeFixError as exc:
                raise ValueError(str(exc))
            stats = result.get("stats") or {}
            LOG.info("一键修复文件树：重复车号 %s 组、去重文件 %s 个、空目录 %s 个",
                     stats.get("dup_groups", 0), stats.get("drop_files", 0),
                     stats.get("empty_dirs", 0))
            self.events.push("library_tree", ok=True, stats=stats,
                             backup=result.get("backup") or "")
            return result

    def _treefix_titles(self):
        """车号 → 记忆里的本子标题，用来把目录名统一成「标题 [JM车号]」。"""
        titles = {}
        if self.memory is None:
            return titles
        try:
            for album_id, row in self.memory.albums_snapshot().items():
                title = str(row.get("title") or "").strip()
                if title:
                    titles[str(album_id)] = title
        except Exception:  # noqa: BLE001
            LOG.exception("读取本子标题失败（整理时只用目录名）")
        return titles

    def library_tree_organize_scan(self):
        """只读扫描：目录名要统一的、页号要规范的（保留章节结构）。"""
        with self._treefix_lock:
            items = self._treefix_items()
            try:
                return treefix_tool.organize_scan(self.base_dir, items,
                                                  self._treefix_titles())
            except treefix_tool.TreeFixError as exc:
                raise ValueError(str(exc))

    def library_tree_organize(self):
        """执行整理：目录名统一成「标题 [JM车号]」，页号规范为 `00001.ext`（保留章节结构）。

        改名和页号规范都记进 `.hud-treefix/<时间戳>/manifest.json`，restore.py 可还原。
        下载进行中拒绝执行，避免和下载线程抢同一个目录。
        """
        with self._treefix_lock:
            if library_index.active_downloads() > 0:
                raise ValueError("正在下载，等当前任务结束再整理文件树")
            items = self._treefix_items()
            try:
                result = treefix_tool.organize(self.base_dir, items,
                                               self._treefix_titles())
            except treefix_tool.TreeFixError as exc:
                raise ValueError(str(exc))
            stats = result.get("stats") or {}
            LOG.info("整理文件树：目录改名 %s 个、页号规范 %s 个目录 / %s 张图",
                     stats.get("rename", 0), stats.get("renumber", 0),
                     stats.get("renumber_images", 0))
            self.events.push("library_tree", action="organize", ok=True,
                             stats=stats, backup=result.get("backup") or "")
            return result

    def library_tree_maintain_scan(self):
        """只读合并扫描：修复（重复车号/重复文件/空目录）+ 整理（目录名 + 页号规范）。"""
        with self._treefix_lock:
            items = self._treefix_items()
            try:
                return treefix_tool.maintain_scan(self.base_dir, items,
                                                  self._treefix_titles())
            except treefix_tool.TreeFixError as exc:
                raise ValueError(str(exc))

    def library_tree_maintain(self):
        """一键修复并整理文件树（库页合并按钮 / 旧版「修复」「整理」的合体）。

        顺序：合并重复车号 → 去重同本重复文件 → 清空目录 → 统一目录名 →
        页号规范为 `00001.ext`（保留章节层级，不拍平）。全部动作记进同一个
        `.hud-treefix/<时间戳>/` 备份，附清单和 restore.py；下载进行中拒绝执行。
        """
        with self._treefix_lock:
            if library_index.active_downloads() > 0:
                raise ValueError("正在下载，等当前任务结束再整理文件树")
            items = self._treefix_items()
            try:
                result = treefix_tool.maintain(self.base_dir, items,
                                               self._treefix_titles())
            except treefix_tool.TreeFixError as exc:
                raise ValueError(str(exc))
            stats = result.get("stats") or {}
            LOG.info("修复并整理文件树：重复车号 %s 组、去重文件 %s 个、空目录 %s 个、"
                     "目录改名 %s 个、页号规范 %s 个目录 / %s 张图",
                     stats.get("dup_groups", 0), stats.get("drop_files", 0),
                     stats.get("empty_dirs", 0), stats.get("rename", 0),
                     stats.get("renumber", 0), stats.get("renumber_images", 0))
            self.events.push("library_tree", action="maintain", ok=True,
                             stats=stats, backup=result.get("backup") or "")
            return result

    def mkdir_library(self, parent_rel, name):
        parent = self._resolve(parent_rel) if parent_rel else self.base_dir
        if not parent.is_dir():
            raise ValueError("父目录不存在")
        name = validate_filename(name)
        target = parent / name
        if target.exists():
            raise ValueError("同名目录已存在")
        target.mkdir()
        new_rel = self._rel(target)
        LOG.info("新建目录: %s", new_rel)
        return {"ok": True, "rel": new_rel}

    def reveal_library(self, rel):
        target = self._resolve(rel)
        if target.is_file():
            target = target.parent
        os.startfile(str(target))
        return {"ok": True}

    @staticmethod
    def _album_title_key(name):
        name = ALBUM_ID_MARK_RE.sub("", str(name or ""))
        name = re.sub(r"\s*\(\d+\)\s*$", "", name)
        return sanitize_folder_name(name)

    def _naming_index(self):
        """从记忆记录和旧导入日志里收集“目录名/标题 -> 车号”。"""
        by_name = {}
        title_ids = {}

        def add_title(title, album_id):
            key = self._album_title_key(title)
            if not key or not album_id:
                return
            old = title_ids.get(key)
            if old and old != album_id:
                title_ids[key] = ""  # 同名不同车号，不能靠标题猜
            else:
                title_ids[key] = album_id

        try:
            data = json.loads((MEMORY_DIR / "imported.json").read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for key, record in data.items():
                    if not isinstance(record, dict):
                        continue
                    album_id = str(record.get("id") or key or "").strip()
                    if not album_id.isdigit():
                        continue
                    target = str(record.get("target") or "").strip()
                    if target:
                        by_name[target] = album_id
                    add_title(record.get("title"), album_id)
        except Exception:  # noqa: BLE001
            pass

        try:
            data = json.loads((MEMORY_DIR / "albums.json").read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for key, record in data.items():
                    if not isinstance(record, dict):
                        continue
                    album_id = str(record.get("id") or key or "").strip()
                    if album_id.isdigit() and record.get("title"):
                        add_title(record.get("title"), album_id)
        except Exception:  # noqa: BLE001
            pass

        # 旧日志里“开始导入 源目录\车号 -> 目标目录”是最可靠的历史映射。
        log_paths = list(LOG_DIR.glob("hud-*.log"))
        legacy = STATE_DIR / "logs" / "hud.log"
        if legacy.is_file():
            log_paths.append(legacy)
        for log_path in log_paths:
            try:
                text = log_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for line in text.splitlines():
                if "开始导入" not in line or "->" not in line:
                    continue
                try:
                    source_text, target_text = line.split("->", 1)
                except ValueError:
                    continue
                source_name = re.split(r"[\\/]", source_text.strip().rstrip("\\/ "))[-1]
                if not source_name.isdigit():
                    continue
                target_name = re.split(r"[\\/]", target_text.strip().rstrip("\\/ "))[-1]
                if target_name:
                    by_name.setdefault(target_name, source_name)

        by_title = {key: value for key, value in title_ids.items() if value}
        return by_name, by_title

    def append_library_ids(self, rels=None):
        """给库中缺少车号的一级目录补 `` [JM<id>]`` 后缀。"""
        base = self.base_dir.resolve()
        if rels:
            if isinstance(rels, str):
                rels = [rels]
            paths = []
            for rel in rels:
                try:
                    path = self._resolve(rel)
                except ValueError:
                    continue
                if path.is_dir() and path != base and path.parent == base:
                    paths.append(path)
        else:
            try:
                paths = [p for p in base.iterdir()
                         if p.is_dir() and not p.name.startswith(".")]
            except OSError as exc:
                raise ValueError("读取下载目录失败：%s" % exc)
        paths.sort(key=lambda p: natural_key(p.name))
        by_name, by_title = self._naming_index()
        renamed, skipped, unresolved = [], [], []
        for path in paths:
            name = path.name
            if ALBUM_ID_MARK_RE.search(name) or ALBUM_DIR_RE.match(name):
                skipped.append({"name": name, "reason": "已带车号"})
                continue
            album_id = by_name.get(name) or by_title.get(self._album_title_key(name))
            if not album_id:
                unresolved.append(name)
                continue
            new_name = album_folder_name(name, album_id, True)
            if new_name == name:
                skipped.append({"name": name, "reason": "已带车号"})
                continue
            target = path.with_name(new_name)
            if target.exists():
                skipped.append({"name": name, "reason": "目标目录已存在"})
                continue
            try:
                os.rename(str(path), str(target))
            except OSError as exc:
                skipped.append({"name": name, "reason": "重命名失败：%s" % exc})
                continue
            renamed.append({"from": name, "to": new_name, "id": album_id})
        LOG.info("库补车号: 改名=%d 跳过=%d 未识别=%d",
                 len(renamed), len(skipped), len(unresolved))
        if renamed:
            self._publish_library_change("补车号")
        return {
            "base_dir": str(base),
            "renamed": renamed,
            "skipped": skipped,
            "unresolved": unresolved[:200],
            "counts": {
                "renamed": len(renamed),
                "skipped": len(skipped),
                "unresolved": len(unresolved),
            },
        }

    # ---------- 导入外部文件夹

    def pick_folder(self):
        if not self.window:
            raise ValueError("窗口未就绪")
        script = (
            "Add-Type -AssemblyName System.Windows.Forms;"
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8;"
            "$d = New-Object System.Windows.Forms.FolderBrowserDialog;"
            "$d.Description = '选择本子文件夹，或包含多个车号子文件夹的上层目录';"
            "$d.ShowNewFolderButton = $false;"
            "if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) {"
            "[Console]::Out.Write($d.SelectedPath) }"
        )
        encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        powershell = Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        try:
            completed = subprocess.run(
                [str(powershell), "-NoProfile", "-STA", "-EncodedCommand", encoded],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=180, creationflags=0x08000000,
            )
        except subprocess.TimeoutExpired:
            raise ValueError("选择文件夹超时")
        path = (completed.stdout or "").strip()
        if not path:
            return {"path": "", "canceled": True}
        return {"path": path, "canceled": False}

    @staticmethod
    def _import_paths(paths):
        if isinstance(paths, str):
            paths = paths.splitlines()
        if not isinstance(paths, (list, tuple)):
            raise ValueError("参数错误")
        result = []
        for raw in paths:
            value = str(raw or "").strip().strip('"')
            if value and value not in result:
                result.append(value)
        if not result:
            raise ValueError("请先选择或填写文件夹路径")
        return result

    @staticmethod
    def _unique_target(base, title, used):
        candidate = base / title
        index = 2
        while candidate.exists() or candidate.name in used:
            candidate = base / ("%s (%d)" % (title, index))
            index += 1
        return candidate

    def _library_folder_names(self):
        """下载根目录下的一级目录名，用于判断同标题本子是否已入库。"""
        names = set()
        try:
            for child in self.base_dir.iterdir():
                if child.is_dir() and not child.name.startswith("."):
                    names.add(child.name)
        except OSError as exc:
            LOG.warning("读取下载目录失败: %s", exc)
        return names

    def _import_existing_info(self, album_id, title, folder_names):
        """返回 (已入库目标, 原因)；未入库返回 None。

        优先使用记忆里成功导入的记录，其次识别 [JM车号]/纯车号目录，
        最后按下载规则生成的标题目录名比较。标题比较可能有同名不同车号，
        因此只作为“请用户确认”的提示，不自动删除或覆盖。
        """
        album_id = str(album_id or "").strip()
        memory = getattr(self, "memory", None)
        if memory is not None:
            try:
                record = memory.get_imported(album_id)
            except Exception:  # noqa: BLE001
                record = None
            if record and record.get("target"):
                target = self.base_dir / str(record["target"])
                if target.is_dir():
                    return str(record["target"]), "记忆记录显示已导入"
        if album_id.isdigit():
            needle = "[jm%s]" % album_id
            for name in folder_names:
                if name == album_id or needle in name.lower():
                    return name, "库中已有车号目录"
        title_name = sanitize_folder_name(title)
        if title_name and title_name in folder_names:
            return title_name, "库中已有同名目录"
        return None

    @staticmethod
    def _is_album_dir(path, digits):
        """判断一个车号目录是本子还是“年份/分类”容器。

        本子目录通常直接有图片，或只有章节目录（章节号一般比本子 id 短）；
        年份/分类目录没有图片，且包含位数更长的车号子目录。
        """
        has_image = False
        has_longer_album_child = False
        try:
            with os.scandir(path) as entries:
                for entry in entries:
                    if entry.name.startswith("."):
                        continue
                    try:
                        if entry.is_file(follow_symlinks=False):
                            if entry.name.lower().endswith(IMAGE_EXTS):
                                has_image = True
                                break
                        elif entry.is_dir(follow_symlinks=False):
                            match = ALBUM_DIR_RE.match(entry.name)
                            if match and len(match.group(1)) > digits:
                                has_longer_album_child = True
                    except OSError:
                        continue
        except OSError:
            return True
        if has_image:
            return True
        return not has_longer_album_child

    def _smart_import_children(self, source):
        """递归扫描目录树，返回所有以车号命名的目录。

        识别到车号目录后不再向下扫描，避免把本子内部的章节目录误当成新本子；
        隐藏目录和符号链接目录会跳过。
        """
        children = []
        stack = [source]
        first = True
        while stack:
            current = stack.pop()
            try:
                with os.scandir(current) as it:
                    entries = list(it)
            except OSError as exc:
                if first and current == source:
                    raise ValueError("无法读取目录：%s" % exc)
                LOG.warning("导入扫描跳过无法读取的目录 %s: %s", current, exc)
                continue
            first = False
            for entry in sorted(entries, key=lambda e: natural_key(e.name)):
                try:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                if entry.name.startswith("."):
                    continue
                path = Path(entry.path)
                match = ALBUM_DIR_RE.match(entry.name)
                if match and self._is_album_dir(path, len(match.group(1))):
                    children.append(path)
                else:
                    stack.append(path)
        children.sort(key=lambda p: natural_key(str(p.relative_to(source))))
        return children

    def _expand_import_sources(self, paths, smart):
        """展开导入路径；smart=True 时递归把上层目录展开成多个车号子目录。"""
        base = self.base_dir.resolve()
        candidates = []
        seen = set()
        errors = []
        for raw in self._import_paths(paths):
            try:
                source = Path(raw).expanduser()
                if not source.is_dir():
                    raise ValueError("文件夹不存在")
                source = source.resolve()
                if source == base or base in source.parents:
                    raise ValueError("这个文件夹已经在库里了")
                if smart:
                    match = ALBUM_DIR_RE.match(source.name)
                    single = bool(match) and self._is_album_dir(source, len(match.group(1)))
                    if not single:
                        children = self._smart_import_children(source)
                        if not children:
                            raise ValueError(
                                "没有识别到以车号命名的子文件夹（如 350234）；"
                                "也可以取消“智能识别子目录”后单独选择本子文件夹")
                        for child in children:
                            key = str(child)
                            if key not in seen:
                                seen.add(key)
                                candidates.append((child, raw))
                    else:
                        key = str(source)
                        if key not in seen:
                            seen.add(key)
                            candidates.append((source, raw))
                else:
                    if not ALBUM_DIR_RE.match(source.name):
                        raise ValueError("文件夹名必须是纯车号（如 350234）")
                    key = str(source)
                    if key not in seen:
                        seen.add(key)
                        candidates.append((source, raw))
            except Exception as e:  # noqa: BLE001
                LOG.warning("导入路径展开失败 %s: %s", raw, e)
                errors.append({
                    "source": raw,
                    "ok": False,
                    "error": "%s: %s" % (type(e).__name__, e),
                })
        return candidates, errors

    def analyze_imports(self, paths, smart=True):
        lock = getattr(self, "_import_scan_lock", None)
        if lock is None:
            lock = threading.Lock()
            self._import_scan_lock = lock
        if not lock.acquire(blocking=False):
            raise ValueError("导入分析正在进行，请等待当前分析完成")
        try:
            return self._analyze_imports(paths, smart)
        finally:
            lock.release()

    def _import_scan_client(self):
        """导入分析专用客户端：短超时、少重试，避免一个本子卡 90 秒。"""
        if not hasattr(self, "_option"):
            return self.client()
        try:
            option = self.option()
            with self._import_meta_lock:
                if (self._import_meta_cached is None
                        or self._import_meta_mtime != self._option_mtime):
                    sub = option.copy_option()
                    sub.client.retry_times = IMPORT_META_RETRIES
                    client = net_ext.wrap_client(sub.new_jm_client())
                    client.postman.meta_data["timeout"] = IMPORT_META_TIMEOUT
                    self._import_meta_cached = client
                    self._import_meta_mtime = self._option_mtime
                return self._import_meta_cached
        except Exception as e:  # noqa: BLE001
            LOG.warning("创建导入分析客户端失败，回退主客户端: %s", e)
            return self.client()

    def _analyze_imports(self, paths, smart):
        started = time.time()
        base = self.base_dir.resolve()
        max_albums = _read_import_settings()["max_albums"]
        self._push_import_scan(
            state="running", phase="walk", done=0, total=0,
            current="正在扫描目录…", max_albums=max_albums)
        try:
            candidates, items = self._expand_import_sources(paths, bool(smart))
        except Exception as exc:  # noqa: BLE001
            self._push_import_scan(
                state="error", phase="walk", done=0, total=0,
                current="", error=str(exc), max_albums=max_albums)
            raise
        truncated = 0
        if max_albums and len(candidates) > max_albums:
            truncated = len(candidates) - max_albums
            candidates = candidates[:max_albums]
            LOG.info("导入分析达到上限 %s，忽略 %s 个本子", max_albums, truncated)
        total = len(candidates) + len(items)
        done = len(items)
        LOG.info(
            "导入分析开始: 候选=%s 上限=%s 并发=%s",
            len(candidates), max_albums or "不限制",
            min(IMPORT_META_WORKERS, len(candidates)) if candidates else 0)
        self._push_import_scan(
            state="running", phase="query", done=done, total=total,
            current="", truncated=truncated, max_albums=max_albums)

        results = [None] * len(candidates)
        aborted = False
        abort_reason = ""
        if candidates:
            client = self._import_scan_client()
            workers = min(IMPORT_META_WORKERS, len(candidates))
            scan_deadline = started + IMPORT_SCAN_DEADLINE
            scan_state = {"consecutive": 0, "aborted": False, "reason": ""}
            scan_lock = threading.Lock()

            def mark_aborted(reason):
                with scan_lock:
                    if not scan_state["aborted"]:
                        scan_state["aborted"] = True
                        scan_state["reason"] = reason
                    return scan_state["reason"]

            def abort_status():
                with scan_lock:
                    return scan_state["aborted"], scan_state["reason"]

            def fetch_one(index, source, parent):
                item = {"source": str(source), "ok": False}
                if str(source) != str(parent):
                    item["parent"] = str(parent)
                folder_id = ""
                try:
                    match = ALBUM_DIR_RE.match(source.name)
                    if not match:
                        raise ValueError("文件夹名必须是纯车号（如 350234）")
                    folder_id = match.group(1)
                    stopped, reason = abort_status()
                    if stopped:
                        raise RuntimeError("导入分析已中止：%s" % reason)
                    if time.time() > scan_deadline:
                        reason = mark_aborted(
                            "分析超过 %d 秒，已停止剩余查询" % int(IMPORT_SCAN_DEADLINE))
                        raise RuntimeError("导入分析已中止：%s" % reason)
                    memory = getattr(self, "memory", None)
                    cached = None
                    if memory is not None:
                        getter = getattr(memory, "get_album", None)
                        if callable(getter):
                            try:
                                cached = getter(folder_id)
                            except Exception:  # noqa: BLE001
                                cached = None
                    if cached is not None:
                        # 命中 30 天详情记忆时不再联网；导入扫描也复用同一份数据。
                        with scan_lock:
                            scan_state["consecutive"] = 0
                        item.update({
                            "ok": True,
                            "id": str(cached.get("id") or folder_id),
                            "title": cached.get("title") or "",
                            "author": cached.get("author") or "",
                            "pages": cached.get("pages"),
                            "episodes": cached.get("episodes"),
                            "memory_hit": True,
                        })
                        if memory is not None:
                            try:
                                memory.forget_failure(folder_id)
                                memory.forget_failure(item["id"])
                            except Exception:  # noqa: BLE001
                                pass
                        return index, item
                    album = client.get_album_detail(folder_id)
                    with scan_lock:
                        scan_state["consecutive"] = 0
                    item.update({
                        "ok": True,
                        "id": str(album.album_id),
                        "title": album.name,
                        "author": album.author,
                        "pages": album.page_count,
                        "episodes": len(album.episode_list),
                    })
                    if memory is not None:
                        try:
                            memory.forget_failure(folder_id)
                            memory.forget_failure(item["id"])
                        except Exception:  # noqa: BLE001
                            pass
                        try:
                            putter = getattr(memory, "put_album", None)
                            if callable(putter):
                                putter({
                                    "id": str(album.album_id),
                                    "title": album.name,
                                    "author": "、".join(album.authors) or album.author,
                                    "tags": album.tags,
                                    "works": album.works,
                                    "actors": album.actors,
                                    "description": album.description,
                                    "pages": album.page_count,
                                    "episodes": len(album.episode_list),
                                    "pub_date": album.pub_date,
                                    "update_date": album.update_date,
                                    "views": album.views,
                                    "likes": album.likes,
                                    "comments": album.comment_count,
                                })
                        except Exception as mem_exc:  # noqa: BLE001
                            LOG.warning("写入导入详情记忆失败 id=%s: %s",
                                        folder_id, mem_exc)
                except Exception as e:  # noqa: BLE001
                    LOG.warning("导入分析失败 %s: %s", source, e)
                    item["error"] = "%s: %s" % (type(e).__name__, e)
                    if _is_import_network_error(e):
                        with scan_lock:
                            scan_state["consecutive"] += 1
                            if (scan_state["consecutive"] >= IMPORT_NETWORK_BREAKER
                                    and not scan_state["aborted"]):
                                scan_state["aborted"] = True
                                scan_state["reason"] = (
                                    "连续 %d 个本子网络请求失败，已停止剩余查询"
                                    % scan_state["consecutive"])
                    else:
                        # 404/解析错误等说明连接本身是通的，不应算进网络熔断。
                        with scan_lock:
                            scan_state["consecutive"] = 0
                    if folder_id and getattr(self, "memory", None) is not None:
                        try:
                            self.memory.remember_failure(
                                folder_id, item["error"], str(source))
                        except Exception as mem_exc:  # noqa: BLE001
                            LOG.warning("记录导入失败记忆失败 id=%s: %s",
                                        folder_id, mem_exc)
                return index, item

            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="import-meta") as pool:
                futures = [
                    pool.submit(fetch_one, i, source, parent)
                    for i, (source, parent) in enumerate(candidates)
                ]
                for future in as_completed(futures):
                    try:
                        index, item = future.result()
                    except Exception as e:  # noqa: BLE001
                        LOG.exception("导入分析任务异常")
                        index = futures.index(future)
                        source, parent = candidates[index]
                        item = {"source": str(source), "ok": False,
                                "error": "%s: %s" % (type(e).__name__, e)}
                        if str(source) != str(parent):
                            item["parent"] = str(parent)
                    results[index] = item
                    done += 1
                    self._push_import_scan(
                        state="running", phase="query", done=done, total=total,
                        current=Path(item.get("source", "")).name,
                        last_ok=bool(item.get("ok")),
                        last_error=item.get("error", ""), truncated=truncated,
                        max_albums=max_albums)
            aborted, abort_reason = abort_status()
            if aborted:
                LOG.warning("导入分析中止: %s", abort_reason)

        # 标题和目标目录按原始顺序串行分配，避免并发时重名/顺序不稳定。
        used = set()
        append_id = _read_naming_settings()["append_id"]
        folder_names = self._library_folder_names()
        for item in results:
            if item is None:
                continue
            if item.get("ok"):
                title = album_folder_name(item["title"], item.get("id"), append_id)
                target = self._unique_target(base, title, used)
                used.add(target.name)
                item["target"] = target.name
                existing = self._import_existing_info(
                    item.get("id"), item.get("title"), folder_names)
                if existing:
                    item["existing"] = True
                    item["existing_target"] = existing[0]
                    item["existing_reason"] = existing[1]
            items.append(item)
        self._push_import_scan(
            state="done", phase="query", done=done, total=total,
            current="", truncated=truncated, max_albums=max_albums,
            aborted=aborted, abort_reason=abort_reason)
        ok_count = sum(1 for item in items if item.get("ok"))
        existing_count = sum(1 for item in items if item.get("existing"))
        LOG.info(
            "导入分析完成: 成功=%s 失败=%s 已入库=%s 用时=%.1fs%s",
            ok_count, len(items) - ok_count, existing_count, time.time() - started,
            ("（已中止: %s）" % abort_reason) if aborted else "")
        return {
            "base_dir": str(base),
            "items": items,
            "truncated": truncated,
            "max_albums": max_albums,
            "existing": existing_count,
            "aborted": aborted,
            "abort_reason": abort_reason,
        }

    def _push_import_scan(self, **task):
        events = getattr(self, "events", None)
        if events is not None:
            events.push("import_scan", task=task)

    @staticmethod
    def _collect_files(source):
        files = []
        for dirpath, dirnames, filenames in os.walk(source):
            dirnames[:] = [d for d in dirnames if d not in (".git", "__pycache__")]
            for name in filenames:
                path = Path(dirpath) / name
                try:
                    size = path.stat().st_size
                except OSError:
                    size = 0
                files.append((path, path.relative_to(source), size))
        return files

    def _items_from_scan(self, items):
        base = self.base_dir.resolve()
        result = []
        used = set()
        append_id = _read_naming_settings()["append_id"]
        for item in items or []:
            if not isinstance(item, dict) or not item.get("ok"):
                continue
            try:
                source = Path(item.get("source", "")).expanduser().resolve()
                if not source.is_dir() or source == base or base in source.parents:
                    continue
                raw_name = item.get("target") or item.get("title") or source.name
                title = album_folder_name(raw_name, item.get("id"), append_id)
                target = self._unique_target(base, title, used)
                used.add(target.name)
                result.append({
                    "source": str(source),
                    "ok": True,
                    "id": str(item.get("id", "")),
                    "title": item.get("title", ""),
                    "author": item.get("author", ""),
                    "pages": item.get("pages", 0),
                    "episodes": item.get("episodes", 0),
                    "target": target.name,
                    "existing": bool(item.get("existing")),
                    "existing_target": item.get("existing_target", ""),
                    "existing_reason": item.get("existing_reason", ""),
                })
            except Exception:  # noqa: BLE001
                LOG.exception("导入预览项校验失败: %r", item)
        return {"items": result}

    def start_import(self, paths, items=None, smart=True, skip_existing=True):
        with self._import_lock:
            if self.import_task and self.import_task.get("state") == "running":
                raise ValueError("已有导入任务在运行")
            if isinstance(skip_existing, str):
                skip_existing = skip_existing.strip().lower() not in (
                    "0", "false", "no", "off")
            analysis = self._items_from_scan(items) if items else self.analyze_imports(paths, smart)
            items = [item for item in analysis["items"] if item.get("ok")]
            skipped_existing = 0
            if skip_existing:
                existing_items = [item for item in items if item.get("existing")]
                skipped_existing = len(existing_items)
                if skipped_existing:
                    items = [item for item in items if not item.get("existing")]
                    LOG.info("导入跳过已入库本子: %s 个", skipped_existing)
            max_albums = _read_import_settings()["max_albums"]
            if max_albums and len(items) > max_albums:
                LOG.info("导入任务达到上限 %s，忽略 %s 个本子", max_albums, len(items) - max_albums)
                items = items[:max_albums]
            if not items:
                if skipped_existing:
                    raise ValueError(
                        "没有可导入的文件夹：%d 个已入库的本子已跳过" % skipped_existing)
                errors = "；".join(
                    item.get("error", "") for item in analysis["items"] if item.get("error"))
                raise ValueError("没有可导入的文件夹：" + errors)
            task = {
                "id": time.strftime("%Y%m%d-%H%M%S"),
                "state": "running",
                "items": items,
                "current": "",
                "done_files": 0,
                "total_files": 0,
                "done_bytes": 0,
                "total_bytes": 0,
                "started": time.time(),
                "finished": None,
                "errors": [],
                "skipped_existing": skipped_existing,
            }
            for item in items:
                item["_files"] = self._collect_files(Path(item["source"]))
                task["total_files"] += len(item["_files"])
                task["total_bytes"] += sum(size for _, _, size in item["_files"])
            self.import_task = task
            LOG.info("创建导入任务 %s: %s", task["id"], [item["source"] for item in items])
            self.events.push("import", task=self._import_snapshot(task))
            threading.Thread(
                target=self._import_worker, args=(task,), daemon=True,
                name="import-%s" % task["id"],
            ).start()
            return self._import_snapshot(task)

    def _import_worker(self, task):
        token = set_request_id("im-" + task["id"][-6:])
        base = self.base_dir
        for item in task["items"]:
            source = Path(item["source"])
            target = base / item["target"]
            task["current"] = source.name
            LOG.info("开始导入 %s -> %s", source, target)
            try:
                target.mkdir(parents=False, exist_ok=False)
                for path, relative, size in item["_files"]:
                    destination = target / relative
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(str(path), str(destination))
                    task["done_files"] += 1
                    task["done_bytes"] += size
                    if task["done_files"] % 5 == 0 or task["done_files"] == task["total_files"]:
                        self.events.push("import", task=self._import_snapshot(task))
                item["done"] = True
                memory = getattr(self, "memory", None)
                if memory is not None and item.get("id"):
                    try:
                        memory.remember_import(
                            item.get("id"), item.get("title"), item.get("target"))
                        memory.forget_failure(item.get("id"))
                    except Exception as mem_exc:  # noqa: BLE001
                        LOG.warning("记录导入成功记忆失败 id=%s: %s",
                                    item.get("id"), mem_exc)
                LOG.info("导入完成 %s -> %s", source, target)
            except Exception as e:  # noqa: BLE001
                item["error"] = "%s: %s" % (type(e).__name__, e)
                task["errors"].append(item["error"])
                LOG.exception("导入失败 %s -> %s", source, target)
                shutil.rmtree(str(target), ignore_errors=True)
            self.events.push("import", task=self._import_snapshot(task))
        task["finished"] = time.time()
        done_count = sum(1 for item in task["items"] if item.get("done"))
        if done_count == len(task["items"]):
            task["state"] = "success"
        elif done_count:
            task["state"] = "partial"
        else:
            task["state"] = "failed"
        LOG.info("导入任务 %s 结束: state=%s files=%d/%d errors=%d",
                 task["id"], task["state"], task["done_files"], task["total_files"], len(task["errors"]))
        self.events.push("import_done", task=self._import_snapshot(task))
        self._publish_library_change("导入结束")
        reset_request_id(token)

    @staticmethod
    def _import_snapshot(task):
        if not task:
            return None
        return {
            "id": task["id"],
            "state": task["state"],
            "current": task["current"],
            "done_files": task["done_files"],
            "total_files": task["total_files"],
            "done_bytes": task["done_bytes"],
            "total_bytes": task["total_bytes"],
            "elapsed": round((task["finished"] or time.time()) - task["started"], 1),
            "skipped_existing": task.get("skipped_existing", 0),
            "items": [
                {
                    "source": item.get("source"),
                    "target": item.get("target"),
                    "id": item.get("id"),
                    "title": item.get("title"),
                    "ok": item.get("ok"),
                    "done": item.get("done", False),
                    "error": item.get("error"),
                }
                for item in task["items"]
            ],
            "errors": list(task["errors"]),
        }

    # ---------- 视频库 / 导入视频

    def _video_dir(self):
        return ROOT / "videos"

    def video_library(self):
        """视频库：videos/ 下已下载和导入的视频（与本地库条目同构，含 rel/大小/作者/TAG）。"""
        try:
            rows = video_jobs_tool.library_videos(self._video_dir())
        except Exception:  # noqa: BLE001
            LOG.exception("扫描视频目录失败")
            rows = []
        missing = 0
        for row in rows:
            filename = row.get("filename") or ""
            if filename:
                row["rel"] = "videos/" + filename
            if not row.get("has_meta"):
                missing += 1
        entries = library_index.build_video_items(rows)
        return {
            "ok": True,
            "items": entries,
            "total": len(entries),
            "meta_missing": missing,
        }

    def _video_dialog(self, script, timeout_message):
        """运行一个 PowerShell WinForms 选择框，返回标准输出（调用方解析）。"""
        if not self.window:
            raise ValueError("窗口未就绪")
        encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        powershell = Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        try:
            completed = subprocess.run(
                [str(powershell), "-NoProfile", "-STA", "-EncodedCommand", encoded],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=180, creationflags=0x08000000,
            )
        except subprocess.TimeoutExpired:
            raise ValueError(timeout_message)
        return (completed.stdout or "").strip()

    def pick_video_files(self):
        """弹出系统文件选择框，可多选视频文件（导入视频库）。"""
        script = (
            "Add-Type -AssemblyName System.Windows.Forms;"
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8;"
            "$d = New-Object System.Windows.Forms.OpenFileDialog;"
            "$d.Title = '选择要导入视频库的视频文件（可多选）';"
            "$d.Multiselect = $true;"
            "$d.Filter = '视频文件|*.mp4;*.m4v;*.webm;*.mov;*.mkv;*.avi;*.flv;*.wmv;*.ts|所有文件|*.*';"
            "if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) {"
            "[Console]::Out.Write(($d.FileNames -join \"`n\")) }"
        )
        output = self._video_dialog(script, "选择视频文件超时")
        paths = [line.strip() for line in output.splitlines() if line.strip()]
        return {"paths": paths, "canceled": not paths}

    def pick_video_folder(self):
        """弹出文件夹选择框（按文件夹导入视频库）。"""
        script = (
            "Add-Type -AssemblyName System.Windows.Forms;"
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8;"
            "$d = New-Object System.Windows.Forms.FolderBrowserDialog;"
            "$d.Description = '选择包含视频文件的文件夹（导入视频库）';"
            "$d.ShowNewFolderButton = $false;"
            "if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) {"
            "[Console]::Out.Write($d.SelectedPath) }"
        )
        path = self._video_dialog(script, "选择文件夹超时")
        if not path:
            return {"path": "", "canceled": True}
        return {"path": path, "canceled": False}

    @staticmethod
    def _video_import_paths(paths):
        if isinstance(paths, str):
            paths = paths.splitlines()
        if not isinstance(paths, (list, tuple)):
            raise ValueError("参数错误")
        result = []
        for raw in paths:
            value = str(raw or "").strip().strip('"')
            if value and value not in result:
                result.append(value)
        if not result:
            raise ValueError("请先选择或填写视频文件/文件夹路径")
        return result

    def analyze_video_import(self, paths, workers=4):
        """扫描待导入视频并按编号/标题特征匹配 H 站（只读，不改视频库）。

        用户要求：能识别出数字就按数字搜索，否则按文件名清理出的标题特征搜索匹配。
        """
        paths = self._video_import_paths(paths)
        proxy = ""
        try:
            proxy = self.hanime_proxy() or ""
        except Exception:  # noqa: BLE001
            proxy = ""
        report = video_import_tool.scan_videos(
            paths, self._video_dir(), proxy=proxy, workers=workers)
        LOG.info("视频导入扫描: 共 %d 个，匹配 %d，未匹配 %d，已存在 %d",
                 report["total"], report["matched"], report["unmatched"], report["existing"])
        return report

    def start_video_import(self, items, skip_existing=True):
        """开始后台导入视频：匹配到编号的统一成 H1-<编号>-<标题> 并写元数据索引。"""
        if isinstance(skip_existing, str):
            skip_existing = skip_existing.strip().lower() not in (
                "0", "false", "no", "off")
        if not isinstance(items, list):
            raise ValueError("参数错误")
        selected = [dict(item) for item in items if isinstance(item, dict) and item.get("path")]
        if not selected:
            raise ValueError("没有可导入的视频")
        with self._video_import_lock:
            if self.video_import_task and self.video_import_task.get("state") == "running":
                raise ValueError("已有视频导入任务在运行")
            task = {
                "id": time.strftime("%Y%m%d-%H%M%S"),
                "state": "running",
                "items": selected,
                "skip_existing": bool(skip_existing),
                "current": "",
                "done": 0,
                "total": len(selected),
                "imported": [],
                "skipped": [],
                "errors": [],
                "started": time.time(),
                "finished": None,
            }
            self.video_import_task = task
            LOG.info("创建视频导入任务 %s: %d 个文件", task["id"], len(selected))
            self.events.push("video_import", task=self._video_import_snapshot(task))
            threading.Thread(
                target=self._video_import_worker, args=(task,), daemon=True,
                name="video-import-%s" % task["id"],
            ).start()
            return self._video_import_snapshot(task)

    def _video_import_worker(self, task):
        token = set_request_id("vi-" + task["id"][-6:])
        try:
            def progress(done, total, current):
                task["current"] = current
                task["done"] = int(done)
                task["total"] = int(total)
                self.events.push("video_import", task=self._video_import_snapshot(task))

            result = video_import_tool.import_videos(
                task["items"], self._video_dir(),
                skip_existing=task["skip_existing"],
                on_progress=progress,
            )
            task["imported"] = result["imported"]
            task["skipped"] = result["skipped"]
            task["errors"].extend(result["errors"])
            task["done"] = result["total"]
            task["total"] = result["total"]
            if result["imported"] and not result["errors"]:
                task["state"] = "success"
            elif result["imported"]:
                task["state"] = "partial"
            else:
                task["state"] = "failed"
            LOG.info("视频导入任务 %s 结束: state=%s 导入=%d 跳过=%d 错误=%d",
                     task["id"], task["state"], len(result["imported"]),
                     len(result["skipped"]), len(result["errors"]))
        except Exception as exc:  # noqa: BLE001
            task["errors"].append("%s: %s" % (type(exc).__name__, exc))
            task["state"] = "failed"
            LOG.exception("视频导入任务失败 %s", task["id"])
        finally:
            task["finished"] = time.time()
            task["current"] = ""
            self.events.push("video_import_done", task=self._video_import_snapshot(task))
            self._publish_library_change("视频导入结束")
            reset_request_id(token)

    @staticmethod
    def _video_import_snapshot(task):
        if not task:
            return None
        imported = task.get("imported") or []
        skipped = task.get("skipped") or []
        return {
            "id": task["id"],
            "state": task["state"],
            "current": task["current"],
            "done": task["done"],
            "total": task["total"],
            "imported_count": len(imported),
            "skipped_count": len(skipped),
            "imported": [{
                "source": row.get("source"),
                "filename": row.get("filename"),
                "target": row.get("target"),
                "id": row.get("id"),
                "title": row.get("title"),
                "size": row.get("size"),
                "matched": row.get("matched"),
                "url": row.get("url"),
            } for row in imported],
            "skipped": [{
                "source": row.get("source"),
                "filename": row.get("filename"),
                "target": row.get("target"),
                "reason": row.get("reason"),
            } for row in skipped],
            "errors": list(task.get("errors") or []),
            "elapsed": round((task.get("finished") or time.time()) - task["started"], 1),
        }

    def video_import_snapshot(self):
        """当前（或最近一次）视频导入任务快照。"""
        return self._video_import_snapshot(getattr(self, "video_import_task", None))

    def video_file(self, rel):
        """定位视频库中的视频文件（只允许 videos/ 下的一层文件名）。"""
        value = str(rel or "").strip().replace("\\", "/")
        if value.startswith("videos/"):
            value = value[len("videos/"):]
        if not value or "/" in value or value in (".", "..") or Path(value).name != value:
            raise ValueError("参数错误")
        if Path(value).suffix.lower() not in video_jobs_tool.VIDEO_SUFFIXES:
            raise ValueError("不是视频文件")
        target = self._video_dir() / value
        try:
            resolved = target.resolve()
            root = self._video_dir().resolve()
        except OSError:
            raise ValueError("视频不存在")
        if resolved.parent != root or not resolved.is_file():
            raise ValueError("视频不存在")
        return resolved, resolved.stat().st_size

    def chapters(self, rel):
        folder = self._resolve(rel)
        if not folder.is_dir():
            raise ValueError("目录不存在")
        # 根目录有图时先算一章，再把每个有图的子目录各算一章：本子目录里
        # 又嵌套了章节/其它版本时，库卡片上的页数（递归统计）才能和阅读
        # 器真正能读到的页数对上，不会出现「显示 1064 页只能看 362 页」。
        chapters = []
        images = list_images(folder)
        if images:
            chapters.append({"rel": self._rel(folder), "title": folder.name,
                             "count": len(images)})
        for child in sorted(folder.iterdir(), key=lambda p: natural_key(p.name)):
            if child.is_dir() and not child.name.startswith("."):
                child_images = list_images(child)
                if child_images:
                    chapters.append({"rel": self._rel(child), "title": child.name,
                                     "count": len(child_images)})
        return {"rel": rel, "title": folder.name, "chapters": chapters}

    def pages(self, rel):
        folder = self._resolve(rel)
        images = list_images(folder)
        pages = []
        for image in images:
            width, height = image_info(image)
            pages.append({
                "name": image.name,
                "url": "/api/image?path=%s" % _quote(self._rel(image)),
                "w": width,
                "h": height,
            })
        return {"rel": rel, "title": folder.name, "pages": pages}

    def thumb(self, rel, width=360):
        source = self._resolve(rel)
        if not source.is_file():
            raise ValueError("文件不存在")
        width = max(64, min(int(width or 360), 1200))
        key = "%s|%d|%d" % (source, width, int(source.stat().st_mtime))
        target = THUMB_DIR / (hashlib_key(key) + ".jpg")
        if target.exists() and target.stat().st_mtime >= source.stat().st_mtime:
            return target
        with self._thumb_lock:
            if target.exists() and target.stat().st_mtime >= source.stat().st_mtime:
                return target
            with Image.open(source) as im:
                im = ImageOps.exif_transpose(im)
                im.thumbnail((width, width * 3))
                if im.mode not in ("RGB", "L"):
                    im = im.convert("RGB")
                im.save(target, "JPEG", quality=82)
        return target

    def _cover_http(self):
        # 封面预览用独立的轻量客户端：只试 1 次、单次 5 秒超时。
        # 主客户端 retry_times=5，遇到慢图床会跨 6 个域名连续 30 秒超时，
        # 一张封面能拖到两分钟；预览不能占着服务线程那么久。
        with self._cover_lock:
            mtime = OPTION_PATH.stat().st_mtime if OPTION_PATH.exists() else 0
            if self._cover_client is None or mtime != self._cover_client_mtime:
                option = self.option().copy_option()
                option.client.retry_times = 1
                client = net_ext.wrap_client(option.new_jm_client())
                try:
                    client.postman.meta_data["timeout"] = 5
                except Exception:  # noqa: BLE001
                    pass
                self._cover_client = client
                self._cover_client_mtime = mtime
            return self._cover_client

    def _fetch_cover(self, album_id, target):
        # 走 jmcomic 的图片客户端，带正确的 referer/图床域名；只取搜索列表
        # 用的 3:4 小图，不碰本子首页大图。
        self._cover_http().download_album_cover(str(album_id), str(target), size="_3x4")

    def cover(self, album_id, width=96):
        if not self._cover_enabled:
            raise CoverError("封面预览未开启")
        try:
            width = int(width or 96)
        except (TypeError, ValueError):
            width = 96
        album_id = str(album_id or "").strip()
        if self.memory is not None:
            cached = self.memory.get_cover(album_id, width)
            if cached is not None:
                return cached
        target = self._cover_cache.get(album_id, width)
        if self.memory is not None:
            try:
                self.memory.put_cover(album_id, width, target)
            except Exception as exc:  # noqa: BLE001
                LOG.warning("写入封面记忆失败 id=%s: %s", album_id, exc)
        return target

    def cover_original(self, album_id):
        """原尺寸封面，只给大图预览用：不走封面缩略图那条限流/退避链路。"""
        album_id = CoverCache._album_id(album_id)
        target = COVER_DIR / ("%s_orig.jpg" % album_id)
        with self._cover_orig_lock:
            try:
                if target.is_file() and target.stat().st_size > 256:
                    return target
            except OSError:
                pass
            tmp = COVER_DIR / (".%s.%s.orig.jpg" % (album_id, threading.get_ident()))
            try:
                self._cover_http().download_album_cover(album_id, str(tmp), size="")
                if not tmp.is_file() or tmp.stat().st_size < 256:
                    raise ValueError("暂无封面大图")
                os.replace(tmp, target)
            except ValueError:
                raise
            except Exception as exc:  # noqa: BLE001
                LOG.warning("封面大图抓取失败 album=%s: %s", album_id, exc)
                raise ValueError("封面大图获取失败") from exc
            finally:
                try:
                    tmp.unlink()
                except OSError:
                    pass
        return target

    def cover_status(self):
        return {"enabled": bool(self._cover_enabled),
                "cache": str(COVER_DIR)}

    def set_cover_enabled(self, enabled):
        self._cover_enabled = bool(enabled)
        try:
            _write_cover_settings(self._cover_enabled)
        except OSError as exc:
            LOG.warning("保存封面开关失败: %s", exc)
        status = self.cover_status()
        LOG.info("搜索封面预览: %s", "开启" if self._cover_enabled else "关闭")
        self.events.push("cover", **status)
        return status

    # ---------- 记忆文件夹

    @staticmethod
    def _memory_default_status():
        return {
            "enabled": False,
            "path": str(MEMORY_DIR),
            "albums": 0, "searches": 0, "covers": 0,
            "imported": 0, "failures": 0, "recent_failures": [],
            "size": 0, "size_human": "0 B",
            "album_ttl_hours": 720.0, "search_ttl_hours": 6.0,
            "max_albums": 0, "max_searches": 0,
            "max_covers": 0, "max_failures": 0,
            "unlimited": {name: True for name in LIMIT_RANGES},
            "cover_ttl_days": 90.0, "failure_ttl_days": 30.0,
            "auto_prune": None,
            "limit_ranges": {name: list(rng) for name, rng in LIMIT_RANGES.items()},
        }

    def memory_status(self):
        if self.memory is None:
            return self._memory_default_status()
        try:
            return self.memory.status()
        except Exception:  # noqa: BLE001
            LOG.exception("读取记忆文件夹状态失败")
            return self._memory_default_status()

    def set_memory_enabled(self, enabled):
        if self.memory is None:
            raise MemoryError("记忆文件夹模块未启用")
        status = self.memory.set_enabled(enabled)
        LOG.info("记忆文件夹: %s", "开启" if status.get("enabled") else "关闭")
        self.events.push("memory", **status)
        return status

    def set_memory_limits(self, max_albums=None, max_searches=None,
                          max_covers=None, max_failures=None):
        if self.memory is None:
            raise MemoryError("记忆文件夹模块未启用")
        status = self.memory.set_limits(
            max_albums=max_albums, max_searches=max_searches,
            max_covers=max_covers, max_failures=max_failures)
        LOG.info("记忆文件夹上限已更新: 车号=%s 搜索页=%s 封面=%s 失败记录=%s",
                 status.get("max_albums"), status.get("max_searches"),
                 status.get("max_covers"), status.get("max_failures"))
        self.events.push("memory", **status)
        return status

    def clear_memory(self):
        if self.memory is None:
            raise MemoryError("记忆文件夹模块未启用")
        status = self.memory.clear()
        LOG.info("记忆文件夹已清空: %s", status.get("path"))
        self.events.push("memory", **status)
        return status

    def prune_memory(self, verify_limit=12):
        """清理失效记忆：过期缓存、官网已下架的本子、目标目录已不存在的导入记录。"""
        if self.memory is None:
            return None
        try:
            library_ids = list(self._library_album_ids().keys())
        except Exception:  # noqa: BLE001
            LOG.debug("清理记忆时读取本地库车号失败", exc_info=True)
            library_ids = []
        status = self.memory.prune_expired(
            library_ids=library_ids, verify=self._memory_verify_gone,
            verify_limit=verify_limit)
        if any((status.get("removed") or {}).values()):
            self.events.push("memory", **self.memory_status())
        return status

    def _memory_verify_gone(self, album_id):
        """反查详情判断本子是否已被官网删除；网络错误返回 None（这次不删）。"""
        stop = getattr(self, "_prune_stop", None)
        if stop is not None and stop.is_set():
            # 正在退出 HUD：不再发起新的详情请求，避免关闭时还卡在网络等待。
            return None
        try:
            # 复用封面预览的轻量客户端：只试 1 次、单次 5 秒超时，
            # 抽查十几条详情也不会把后台线程拖住。
            self._cover_http().get_album_detail(str(album_id))
        except Exception as exc:  # noqa: BLE001
            if self._album_gone(exc):
                return True
            LOG.debug("核对详情记忆失败 id=%s: %s", album_id, exc)
            return None
        return False

    def _memory_prune_worker(self):
        """启动 25 秒后清理一次，之后每 30 分钟一次；退出时立即结束等待。"""
        stop = self._prune_stop
        if stop.wait(25):
            return
        while not stop.is_set():
            # 等 VPN 自动恢复完再反查详情，否则每条都会因代理未就绪而超时/失败。
            self._wait_vpn_ready(stop=stop)
            if stop.is_set():
                return
            try:
                self.prune_memory()
            except Exception:  # noqa: BLE001
                LOG.exception("自动清理记忆失败")
            if stop.wait(30 * 60):
                return

    # ---------- 网络线路

    def network_status(self):
        if self.network is None:
            return {
                "available": False, "busy": False,
                "last_error": "网络线路模块未启用",
                "api": [], "image": [], "api_order": [], "image_order": [],
                "current_api": [], "current_image": [],
            }
        return self.network.status()

    def optimize_network_async(self):
        if self.network is None:
            raise NetworkError("网络线路模块未启用")
        return self.network.start(self._on_network_result)

    def _auto_network_worker(self):
        """缓存过期时在后台重测一次线路。

        打开 HUD 的那一刻，用户通常会马上搜索/打开详情；如果缓存里的首选域名
        已经失效，每次请求都要先等满连接超时才切到下一条。这里在后台提前把
        线路顺序换成当下真正能用的。
        """
        if str(os.environ.get("JM_HUD_AUTO_NETWORK", "1")).strip() == "0":
            return
        network = self.network
        if network is None or not network.should_refresh():
            return
        time.sleep(AUTO_NETWORK_DELAY)
        self._wait_vpn_ready()
        try:
            self.optimize_network_async()
            LOG.info("后台网络测速已启动（缓存过期或线路全部不可用）")
        except Exception as exc:  # noqa: BLE001
            LOG.info("后台网络测速未启动: %s", exc)

    def _on_network_result(self, data, error):
        if error:
            self.events.push("network", ok=False, error=error,
                             network=self.network_status())
            return
        try:
            self._apply_network(data)
        except Exception:  # noqa: BLE001
            LOG.exception("应用网络测速结果失败")
        self.events.push("network", ok=True, network=self.network_status())

    def _apply_network(self, data):
        """把测速顺序套到已经存在的客户端；新客户端由 JmModuleConfig 生效。"""
        order = list(data.get("api_order") or [])
        if order and self._client is not None:
            with self._client_lock:
                try:
                    self._client.set_domain_list(order)
                except Exception:  # noqa: BLE001
                    LOG.exception("更新现有客户端域名顺序失败")
        # 封面客户端可能是在旧域名顺序下创建的，清掉让它下次重建。
        with self._cover_lock:
            self._cover_client = None
            self._cover_client_mtime = 0
        with self._comment_lock:
            self._comment_client = None
            self._comment_client_mtime = 0
        # 导入元数据客户端也一样，避免继续用旧线路。
        with self._import_meta_lock:
            self._import_meta_cached = None
            self._import_meta_mtime = 0
        api = data.get("api") or []
        image = data.get("image") or []
        LOG.info(
            "应用网络线路顺序: api=%s image=%s",
            [row.get("domain") for row in api[:3]],
            [row.get("domain") for row in image[:3]],
        )

    def set_network_manual(self, api=None, image=None, reset=False):
        """手动选择 API / 图床线路；reset=True 时恢复自动结果。"""
        if self.network is None:
            raise NetworkError("网络线路模块未启用")
        if reset:
            status = self.network.reset_manual()
        else:
            status = self.network.set_manual(api=api, image=image)
        # 让已存在的客户端立即改用新顺序；新客户端读 JmModuleConfig。
        self._apply_network({"api_order": status.get("current_api") or []})
        LOG.info(
            "网络线路已手动%s: api=%s image=%s",
            "恢复自动" if reset else "应用",
            (status.get("current_api") or [])[:2],
            (status.get("current_image") or [])[:2],
        )
        self.events.push("network", ok=True, network=self.network_status())
        return self.network_status()

    # ---------- 下载任务

    def create_task(self, task_id, albums, photos):
        """只创建任务对象，不占位、不启动线程；供定时调度器使用。"""
        return DownloadTask(task_id, list(albums), list(photos))

    def reserve_task(self, task):
        """原子地占用唯一任务槽；已有任务在跑则拒绝。"""
        with self._task_lock:
            if self.task and self.task.state == "running":
                raise ValueError("已有下载任务在运行")
            self.task = task
            LOG.info("占用下载任务槽 %s: %s", task.id, " ".join(task.ids))
            self.events.push("task", task=task.snapshot())
            return task.snapshot()

    def conclude_task(self, task, state="success", error=None):
        """统一收尾：写状态、关闭日志、推送 UI 事件。"""
        task.finished = task.finished or time.time()
        task.state = state
        if error:
            task.error = error
        LOG.info("下载任务 %s 结束: state=%s done=%d/%d failed=%d",
                 task.id, task.state, task.done, task.total, task.failed)
        if task.error:
            LOG.warning("下载任务 %s 错误信息: %s", task.id, task.error)
        task.write_log("info", "任务结束：%s（完成 %d/%d）" % (state, task.done, task.total))
        task.close()
        # 下载完可能多出目录：清缓存并把最新车号推给前端，搜索结果的「已入库」立刻更新
        self._publish_library_change("下载结束")
        self.events.push("task", task=task.snapshot())
        self.events.push("log", level="info", source="hud",
                         text="下载%s：%s" % (state, " ".join(task.ids)))
        self.events.push("queue", queue=self.queue_snapshot())
        self._kick_queue()

    def queue_snapshot(self):
        with self._queue_lock:
            items = []
            for index, task in enumerate(self.queue):
                item = task.snapshot()
                item["position"] = index + 1
                items.append(item)
            running = self.task.snapshot() if self.task and self.task.state == "running" else None
        return {"running": running, "items": items, "count": len(items)}

    def _kick_queue(self):
        """队列有空闲时启动泵线程；已在跑或已有任务在跑就什么都不做。"""
        with self._queue_lock:
            if self._pump_running:
                return
            if self.task and self.task.state == "running":
                return
            if not self.queue:
                return
            self._pump_running = True
        threading.Thread(target=self._queue_pump, daemon=True, name="dl-queue").start()

    def _queue_pump(self):
        try:
            while True:
                with self._queue_lock:
                    if not self.queue:
                        break
                    if self.task and self.task.state == "running":
                        break
                    task = self.queue.pop(0)
                    task.state = "running"
                    task.started = time.time()
                    self.task = task
                    LOG.info("队列启动下载任务 %s: %s", task.id, " ".join(task.ids))
                self.events.push("task", task=task.snapshot())
                self.events.push("queue", queue=self.queue_snapshot())
                if task.kind == "repair":
                    self._repair_worker(task)
                else:
                    self._download_worker(task)
                time.sleep(QUEUE_GAP_SECONDS)
        finally:
            with self._queue_lock:
                self._pump_running = False
            with self._queue_lock:
                pending = bool(self.queue) and not (
                    self.task and self.task.state == "running")
            if pending:
                self._kick_queue()

    def start_repair(self, rels):
        """把选中的本子排进队列，补回本地缺的页面。

        超过单任务上限时平均拆开：12 本 / 上限 5 → 3 个任务各 4 本。
        """
        rels = repair_tool.parse_rels(rels)
        resolved = []
        for rel in rels:
            try:
                path = self._resolve(rel)
            except ValueError as exc:
                raise ValueError(str(exc))
            if not path.is_dir():
                raise ValueError("目录不存在：%s" % rel)
            resolved.append(rel)
        tasks, positions = self._queue_repairs(split_evenly(resolved, MAX_TASK_IDS))
        first = tasks[0]
        return {"task": first.snapshot(), "position": positions[0],
                "tasks": [task.snapshot() for task in tasks], "count": len(tasks),
                "queue": self.queue_snapshot()}

    def _queue_repairs(self, chunks):
        """把若干 rel 分片依次塞进队列；调用方保证每片不超过 MAX_TASK_IDS。"""
        tasks = []
        with self._queue_lock:
            base = len(self.queue) + (
                1 if self.task and self.task.state == "running" else 0)
            for chunk in chunks:
                if not chunk:
                    continue
                task = DownloadTask(self._new_task_id(), [], [], state="queued",
                                    kind="repair", rels=list(chunk))
                self.queue.append(task)
                tasks.append(task)
        if not tasks:
            raise ValueError("没有要修复的本子")
        positions = [base + index + 1 for index in range(len(tasks))]
        LOG.info("修复任务入队 %d 个: %s", len(tasks),
                 " | ".join(" ".join(task.rels) for task in tasks))
        self.events.push("queue", queue=self.queue_snapshot())
        self.events.push("log", level="info", source="hud",
                         text="已加入修复队列（%d 个任务，共 %d 本）"
                              % (len(tasks), sum(len(task.rels) for task in tasks)))
        self._kick_queue()
        return tasks, positions

    # ---------- 一键修复：全库比对页数

    def repair_scan_status(self):
        base = {"running": False, "phase": "idle", "done": 0, "total": 0,
                "checked": 0, "needs": [], "queued": 0, "tasks": [],
                "cancelled": False, "error": None,
                "started_at": None, "finished_at": None}
        with self._repair_scan_lock:
            state = dict(self._repair_scan or {})
        base.update(state)
        # 列表要复制：调用方（HTTP 序列化 / 测试）append 不该改到内部状态。
        base["needs"] = list(base.get("needs") or [])
        base["tasks"] = list(base.get("tasks") or [])
        return base

    def start_repair_scan(self, auto_queue=True):
        """扫全库：按车号并查详情页，比对本地图片数，把缺页的本子排队修复。

        只发「详情页」请求（一本一个），真正的缺页判断留给修复任务自己，
        这样扫描不会为了数页数把每章都拉一遍。
        """
        with self._repair_scan_lock:
            if self._repair_scan and self._repair_scan.get("running"):
                raise ValueError("已经在比对了，等它跑完或先点停止")
            self._repair_scan = {
                "running": True, "phase": "collect", "done": 0, "total": 0,
                "checked": 0, "needs": [], "queued": 0, "tasks": 0,
                "auto_queue": bool(auto_queue), "cancelled": False,
                "error": None, "started_at": time.time(), "finished_at": None,
            }
        self._repair_scan_thread = threading.Thread(
            target=self._repair_scan_worker, daemon=True, name="repair-scan")
        self._repair_scan_thread.start()
        self.events.push("log", level="info", source="hud",
                         text="开始比对本地库页数（一本一次详情请求）")
        return self.repair_scan_status()

    def cancel_repair_scan(self):
        with self._repair_scan_lock:
            if not self._repair_scan or not self._repair_scan.get("running"):
                raise ValueError("没有正在进行的比对")
            self._repair_scan["cancelled"] = True
        self.events.push("log", level="warning", text="已请求停止页数比对")
        return self.repair_scan_status()

    # ---------- 下载失败记录（默认开启，无开关）

    def _album_title_hint(self, album_id):
        """从记忆库里拿标题，给失败清单显示用；拿不到就留空。"""
        try:
            if self.memory is not None:
                snap = self.memory.albums_snapshot()
                rec = snap.get(str(album_id)) or {}
                return str(rec.get("title") or "")
        except Exception:  # noqa: BLE001
            LOG.debug("读取本子标题失败 id=%s", album_id, exc_info=True)
        return ""

    def _library_rel_of(self, album_id):
        try:
            return self._library_album_ids().get(str(album_id)) or ""
        except Exception:  # noqa: BLE001
            return ""

    def _download_failure_map(self):
        try:
            return {str(item["album_id"]): item for item in self.failures.all()}
        except Exception:  # noqa: BLE001
            LOG.warning("读取下载失败记录失败", exc_info=True)
            return {}

    def remember_download_failure(self, album_id, error="", *, title="", rel="", missing=0):
        """记一笔下载失败；同一车号重复失败只累加次数与时间。"""
        album_id = str(album_id or "").strip()
        if not album_id.isdigit():
            return None
        try:
            book = self.failures.remember(
                album_id, title=title or self._album_title_hint(album_id),
                rel=rel or self._library_rel_of(album_id),
                error=error, missing=missing)
        except Exception:  # noqa: BLE001
            LOG.warning("记录下载失败失败 id=%s", album_id, exc_info=True)
            return None
        LOG.info("下载失败已记录 id=%s attempts=%s error=%s",
                 album_id, book.get("attempts"), (error or "")[:120])
        self.events.push("download_failure", ok=True, count=self.failures.count())
        return book

    def forget_download_failure(self, album_id):
        """本子下完整/修完整后清掉记录，避免失败清单越积越多。"""
        try:
            removed = self.failures.forget(album_id)
        except Exception:  # noqa: BLE001
            LOG.warning("清除下载失败记录失败 id=%s", album_id, exc_info=True)
            return False
        if removed:
            self.events.push("download_failure", ok=True, count=self.failures.count())
        return removed

    def download_failures(self):
        """给界面的失败清单：补上 in_library/rel，方便按目录核对。"""
        items = self.failures.all()
        lib = self._library_album_ids()
        for item in items:
            rel = lib.get(str(item.get("album_id"))) or item.get("rel") or ""
            item["rel"] = rel
            item["in_library"] = str(item.get("album_id")) in lib
        return {"items": items, "count": len(items)}

    def clear_download_failures(self):
        count = self.failures.clear()
        LOG.info("清空下载失败记录 %d 条", count)
        self.events.push("download_failure", ok=True, count=0)
        return {"cleared": count, "count": 0}

    def _prioritize_repair_needs(self, needs):
        """给缺页清单标注「上次下载失败过」并排到最前，返回 (清单, 失败本数)。"""
        failures = self._download_failure_map()
        for row in needs:
            rec = failures.get(str(row.get("id") or ""))
            if not rec:
                continue
            row["failed_before"] = True
            row["failed_at"] = rec.get("at")
            row["last_error"] = rec.get("error") or ""
        ordered = repair_tool.prioritize(needs, failures.keys())
        return ordered, sum(1 for row in ordered if row.get("failed_before"))

    def _repair_scan_entries(self):
        """从本地库整理出「目录 + 车号 + 本地图片数」，按车号去重。"""
        entries, seen = [], set()
        for item in self.library().get("items") or []:
            rel = str(item.get("rel") or "")
            album_id = library_index.album_id_of(rel)
            if not album_id and rel.strip().isdigit():
                album_id = library_index.bare_id(rel)
            if not album_id or str(album_id) in seen:
                continue
            seen.add(str(album_id))
            # 本地库条目的图片数字段是 count；老数据可能叫 image_count
            local = int(item.get("count") or item.get("image_count") or 0)
            entries.append({"rel": rel, "id": str(album_id), "local": local,
                            "expect": int(item.get("expect") or 0)})
        return entries

    def _check_album_pages(self, entry):
        """单独查一个本子的详情，算出「远端有、本地缺」的张数。"""
        expect = int(entry.get("expect") or 0)
        if expect and expect <= int(entry.get("local") or 0):
            # 记忆库里记得官网页数，且本地已够：不必再发详情请求
            return {"entry": entry, "remote": expect, "gap": 0, "error": None,
                    "cached": True}
        try:
            album = self.client().get_album_detail(entry["id"])
            remote = int(getattr(album, "page_count", 0) or 0)
        except Exception as exc:  # noqa: BLE001
            return {"entry": entry, "remote": 0, "gap": 0, "error": "%s: %s" % (type(exc).__name__, exc)}
        return {"entry": entry, "remote": remote,
                "gap": page_gap(entry["local"], remote), "error": None}

    def _repair_scan_progress(self):
        scan = self._repair_scan or {}
        payload = self.repair_scan_status()
        self.events.push("repair_scan", scan=payload)
        return payload

    def _repair_scan_worker(self):
        scan = self._repair_scan
        last_push = 0.0
        try:
            entries = self._repair_scan_entries()
            with self._repair_scan_lock:
                scan["phase"] = "check"
                scan["total"] = len(entries)
            LOG.info("一键修复：待比对 %d 本", len(entries))
            if not entries:
                with self._repair_scan_lock:
                    scan["phase"] = "done"
                    scan["finished_at"] = time.time()
                    scan["running"] = False
                self._repair_scan_progress()
                self.events.push("log", level="warning", source="hud",
                                 text="本地库里没有找到带车号的目录，无法比对")
                return

            results = []
            cancelled = False
            pool = ThreadPoolExecutor(max_workers=REPAIR_SCAN_WORKERS,
                                      thread_name_prefix="repair-scan")
            try:
                futures = [pool.submit(self._check_album_pages, entry)
                           for entry in entries]
                for future in as_completed(futures):
                    if self._repair_scan["cancelled"]:
                        cancelled = True
                        for rest in futures:
                            rest.cancel()
                        break
                    try:
                        results.append(future.result())
                    except Exception:  # noqa: BLE001
                        LOG.exception("一键修复：比对单个本子时出错")
                    with self._repair_scan_lock:
                        scan["done"] = len(results)
                        scan["checked"] = len(results)
                    now = time.time()
                    if now - last_push >= 0.4:
                        last_push = now
                        self._repair_scan_progress()
            finally:
                try:
                    pool.shutdown(wait=not cancelled, cancel_futures=True)
                except TypeError:  # pragma: no cover - 老版本没有 cancel_futures
                    pool.shutdown(wait=False)

            needs = []
            errors = []
            for item in results:
                if item.get("error"):
                    errors.append({"rel": item["entry"]["rel"], "id": item["entry"]["id"],
                                   "error": item["error"]})
                    continue
                if item["gap"] > 0:
                    needs.append({"rel": item["entry"]["rel"], "id": item["entry"]["id"],
                                  "local": item["entry"]["local"],
                                  "remote": item["remote"], "missing": item["gap"]})
            ordered, failed_needs = self._prioritize_repair_needs(needs)
            # 已经在库里、页数也够了的本子，历史失败记录可以清掉。
            for item in results:
                if not item.get("error") and item["gap"] <= 0:
                    self.forget_download_failure(item["entry"]["id"])
            with self._repair_scan_lock:
                scan["needs"] = ordered
                scan["failed"] = failed_needs
                scan["errors"] = errors
                scan["phase"] = "queue" if (scan["auto_queue"] and needs) else "done"

            if needs and scan["auto_queue"] and not cancelled:
                self.events.push("log", level="info", source="hud",
                                 text="页数比对完成：%d 本缺页，开始排队修复" % len(needs))
                try:
                    queued = self.start_repair([row["rel"] for row in needs])
                except Exception as exc:  # noqa: BLE001
                    LOG.exception("一键修复：排队失败")
                    with self._repair_scan_lock:
                        scan["error"] = "排队修复失败：%s" % exc
                else:
                    with self._repair_scan_lock:
                        scan["queued"] = queued.get("count") or 0
                        scan["tasks"] = [task.get("id") for task in queued.get("tasks") or []]
            elif needs:
                self.events.push("log", level="warning", source="hud",
                                 text="页数比对完成：%d 本缺页（已停止，未排队）" % len(needs))
            else:
                self.events.push("log", level="info", source="hud",
                                 text="页数比对完成：没有发现页数缺口的本子")
        except Exception as exc:  # noqa: BLE001
            LOG.exception("一键修复：比对失败")
            with self._repair_scan_lock:
                scan["error"] = "%s: %s" % (type(exc).__name__, exc)
        finally:
            with self._repair_scan_lock:
                scan["running"] = False
                scan["phase"] = "done"
                scan["finished_at"] = time.time()
                scan["cancelled"] = bool(scan.get("cancelled"))
            self._repair_scan_progress()

    def _repair_option(self):
        """修复同样要落进带车号的目录，规则与下载保持一致。"""
        option = self.option()
        if not _read_naming_settings()["append_id"]:
            return option
        option = option.copy_option()
        option.dir_rule = _AlbumSuffixDirRule(
            "Bd / {Atitle} [JM{Aid}] / Ptitle",
            option.dir_rule.base_dir, option.dir_rule.normalize_zh)
        return option

    def _repair_worker(self, task):
        token = set_request_id("rp-" + task.id[-6:])
        LOG.info("修复任务 %s 开始: %s", task.id, " ".join(task.ids))
        task.write_log("info", "开始修复 %s" % " ".join(task.ids))
        error = None
        repaired = 0
        failed = 0
        album_failed = 0
        page_failed = 0
        conflict_pages = 0
        try:
            option = self._repair_option()
            client = self.client()
            for rel in task.rels:
                if task.control.is_cancelled:
                    break
                album_dir = self._resolve(rel)
                album_id = library_index.album_id_of(rel) or (
                    library_index.bare_id(rel) if rel.strip().isdigit() else None)
                if not album_id:
                    failed += 1
                    album_failed += 1
                    task.failed += 1
                    task.write_log("warn", "跳过（目录名里没有车号）：%s" % rel)
                    continue
                try:
                    album = client.get_album_detail(album_id)
                    plan = repair_tool.plan(album, option, album_dir, client=client)
                    missing = plan["missing"]
                    conflicts = plan.get("conflicts") or []
                except Exception as exc:  # noqa: BLE001
                    failed += 1
                    album_failed += 1
                    task.failed += 1
                    task.write_log("error", "读取 %s 失败：%s" % (album_id, exc))
                    LOG.warning("修复任务 %s 读取本子 %s 失败: %s", task.id, album_id, exc)
                    continue
                album_conflicts = sum(int(item.get("pages") or 0) for item in conflicts)
                if conflicts:
                    conflict_pages += album_conflicts
                    failed += album_conflicts
                    task.failed += album_conflicts
                    for item in conflicts[:3]:
                        task.write_log("warn", "多页会写到同一个文件，已跳过：%s（%d 页）"
                                       % (item.get("path"), item.get("pages") or 0))
                    LOG.warning("修复任务 %s 本子 %s 有 %d 处路径冲突: %s",
                                task.id, album_id, len(conflicts), conflicts[:3])
                task.total += len(missing) + album_conflicts
                self.events.push("task", task=task.snapshot())
                task.write_log("info", "本子 %s：共 %d 页，缺 %d 页"
                               % (album_id, plan["total"], len(missing)))
                if not missing:
                    # 本地已经齐了：以前的失败记录可以清掉，不用再排到修复队首。
                    self.forget_download_failure(album_id)
                    continue

                def progress(done, total, failed_count, _rel=rel):
                    task.done = repaired + done
                    if not task.control.is_cancelled:
                        self.events.push("task", task=task.snapshot())

                ok, fails = repair_tool.download_missing(
                    client, option, missing,
                    cancelled=lambda: task.control.is_cancelled,
                    on_progress=progress, workers=2)
                repaired += ok
                task.done = repaired
                failed += len(fails)
                page_failed += len(fails)
                task.failed += len(fails)
                if fails:
                    # 修完还缺：继续留在失败清单里，下次仍然优先补。
                    self.remember_download_failure(
                        album_id, "修复缺页仍有 %d 页失败" % len(fails),
                        rel=rel, missing=len(fails))
                else:
                    self.forget_download_failure(album_id)
                for item in fails[:3]:
                    task.write_log("error", "%s：%s" % (item["path"], item["error"]))
                LOG.info("修复任务 %s 本子 %s：补回 %d 页，失败 %d 页",
                         task.id, album_id, ok, len(fails))
        except Exception as exc:  # noqa: BLE001
            error = exc
            LOG.exception("修复任务 %s 失败", task.id)
            task.write_log("error", "%s: %s" % (type(exc).__name__, exc))

        task.finished = time.time()
        if task.control.is_cancelled:
            state = "cancelled"
            error_text = None
        elif error is not None:
            state = "failed"
            error_text = "%s: %s" % (type(error).__name__, error)
        elif failed:
            state = "partial"
            error_text = _repair_failure_text(album_failed, page_failed, conflict_pages)
        else:
            state = "success"
            error_text = None
        task.error = error_text or ""
        LOG.info("修复任务 %s 结束: state=%s done=%d/%d failed=%d",
                 task.id, state, task.done, task.total, task.failed)
        self.conclude_task(task, state=state, error=error_text)
        reset_request_id(token)

    def _new_task_id(self):
        """秒级时间戳 + 进程内序号：同一秒连续入队也不会撞 id。"""
        with self._task_lock:
            self._task_seq += 1
            seq = self._task_seq
        return "%s-%03d" % (time.strftime("%Y%m%d-%H%M%S"), seq)

    def start_download(self, text):
        try:
            albums, photos = parse_ids(text)
        except JmcomicException as exc:
            raise ValueError(str(exc))
        entries = ([("album", album_id) for album_id in albums]
                   + [("photo", photo_id) for photo_id in photos])
        # 平均拆任务：12 个 / 上限 5 → 3 个任务各 4 个，而不是 5+5+2。
        chunks = split_evenly(entries, MAX_TASK_IDS)
        tasks = []
        with self._queue_lock:
            base = len(self.queue) + (
                1 if self.task and self.task.state == "running" else 0)
            for chunk in chunks:
                task_albums = [value for kind, value in chunk if kind == "album"]
                task_photos = [value for kind, value in chunk if kind == "photo"]
                task = DownloadTask(self._new_task_id(), task_albums, task_photos,
                                    state="queued")
                self.queue.append(task)
                tasks.append(task)
        positions = [base + index + 1 for index in range(len(tasks))]
        LOG.info("下载任务入队 %d 个（共 %d 个 id）: %s", len(tasks), len(entries),
                 " | ".join(" ".join(task.ids) for task in tasks))
        self.events.push("queue", queue=self.queue_snapshot())
        self.events.push("log", level="info", source="hud",
                         text="已加入下载队列（%d 个任务，共 %d 个）：%s"
                              % (len(tasks), len(entries), " ".join(tasks[0].ids)))
        self._kick_queue()
        return {"task": tasks[0].snapshot(), "position": positions[0],
                "tasks": [task.snapshot() for task in tasks], "count": len(tasks),
                "queue": self.queue_snapshot()}

    def cancel_download(self, task_id=None):
        """取消指定任务：排队中直接移出队列，运行中请求停止。不传 id 则取消当前任务。"""
        if task_id:
            with self._queue_lock:
                for index, task in enumerate(self.queue):
                    if task.id == task_id:
                        self.queue.pop(index)
                        task.state = "cancelled"
                        task.finished = time.time()
                        LOG.warning("移出排队中的下载任务 %s", task_id)
                        break
                else:
                    task = None
                running = self.task if self.task and self.task.id == task_id else None
            if task is not None:
                self.events.push("queue", queue=self.queue_snapshot())
                self.events.push("log", level="warning", text="已移出下载队列：%s" % " ".join(task.ids))
                return {"canceled": task_id, "queue": self.queue_snapshot()}
            if running and running.state == "running":
                running.control.cancel("用户取消")
                self.events.push("log", level="warning", text="已请求取消下载，等待当前文件结束…")
                return {"canceled": task_id, "task": running.snapshot(),
                        "queue": self.queue_snapshot()}
            raise ValueError("任务不在队列中")
        task = self.task
        if not task or task.state != "running":
            raise ValueError("没有正在运行的下载")
        LOG.warning("请求取消下载任务 %s", task.id)
        task.control.cancel("用户取消")
        self.events.push("log", level="warning", text="已请求取消下载，等待当前文件结束…")
        return {"canceled": task.id, "task": task.snapshot(),
                "queue": self.queue_snapshot()}

    def clear_queue(self):
        with self._queue_lock:
            removed = list(self.queue)
            self.queue.clear()
            for task in removed:
                task.state = "cancelled"
                task.finished = time.time()
        if removed:
            LOG.warning("清空下载队列，移除 %d 个任务", len(removed))
            self.events.push("log", level="warning",
                             text="已清空下载队列（%d 个）" % len(removed))
        self.events.push("queue", queue=self.queue_snapshot())
        return {"removed": len(removed), "queue": self.queue_snapshot()}

    def _note_task_download_result(self, task, state, result, error_text):
        """按任务结果维护失败清单：整单失败记全部车号，部分失败只记失败的本子。"""
        albums = [str(album_id) for album_id in (getattr(task, "albums", None) or [])]
        if state == "failed":
            for album_id in albums:
                self.remember_download_failure(album_id, error_text or "下载失败")
            return
        if state == "partial" and result is not None:
            failed_map = getattr(result, "failed", None) or {}
            by_id = {str(key): value for key, value in failed_map.items()}
            stayed = set()
            for album_id in albums:
                if album_id in by_id:
                    stayed.add(album_id)
                    self.remember_download_failure(
                        album_id, str(by_id.get(album_id) or "部分图片失败"))
            for album_id in albums:
                if album_id not in stayed:
                    self.forget_download_failure(album_id)
            return
        if state == "success":
            for album_id in albums:
                self.forget_download_failure(album_id)

    def _download_worker(self, task):
        token = set_request_id("dl-" + task.id[-6:])
        LOG.info("下载任务 %s 开始: %s", task.id, " ".join(task.ids))
        task.write_log("info", "开始下载 %s" % " ".join(task.ids))
        error = None
        result = None
        # 记录下载前的目录：任务失败/取消时，把 jmcomic 提前建好、一张图都没写进去的
        # 空目录收掉，避免库里多出 0 页的空壳。
        base_dir = None
        dirs_before = None
        try:
            base_dir = Path(self.option().dir_rule.base_dir)
            dirs_before = library_index.dir_snapshot(base_dir)
        except Exception:  # noqa: BLE001
            LOG.debug("下载前记录目录失败，跳过空目录清理", exc_info=True)
        library_index.begin_download()
        try:
            option = self.option()
            if task.albums and _read_naming_settings()["append_id"]:
                # 只改本次下载任务的目录规则，不动用户 option.yml。
                option = option.copy_option()
                base_dir = option.dir_rule.base_dir
                normalize_zh = option.dir_rule.normalize_zh
                option.dir_rule = _AlbumSuffixDirRule(
                    "Bd / {Atitle} [JM{Aid}] / Ptitle", base_dir, normalize_zh)
            if task.albums:
                result = jmcomic.download_album(task.albums, option, control=task.control)
            if task.photos:
                result2 = jmcomic.download_photo(task.photos, option, control=task.control)
                if result is None:
                    result = result2
        except Exception as e:  # noqa: BLE001
            error = e
            LOG.exception("下载任务 %s 失败", task.id)
            task.write_log("error", "%s: %s" % (type(e).__name__, e))
        finally:
            library_index.end_download()

        if base_dir is not None and dirs_before is not None:
            try:
                removed = library_index.prune_new_empty_dirs(base_dir, dirs_before)
                if removed:
                    LOG.info("下载任务 %s 清理空目录 %d 个", task.id, removed)
                    task.write_log("info", "清理下载中断留下的空目录 %d 个" % removed)
            except Exception:  # noqa: BLE001
                LOG.warning("清理下载空目录失败", exc_info=True)

        task.finished = time.time()
        state = "success"
        error_text = None
        if task.control.is_cancelled:
            state = "cancelled"
        elif error is not None:
            state = "failed"
            error_text = "%s: %s" % (type(error).__name__, error)
        elif result is not None and getattr(result, "failed", None):
            state = "partial"
            # 这里是“有失败的专辑数”，图片失败数由 image.failed 事件累计，不能互相覆盖。
            task.failed_albums = len(result.failed)
            error_text = "；".join("%s: %s" % (k, str(v)[:80])
                                   for k, v in list(result.failed.items())[:3])
        # 记录失败任务：下次「一键修复缺页」优先补这些本子；下完整的顺手清掉旧记录。
        try:
            self._note_task_download_result(task, state, result, error_text)
        except Exception:  # noqa: BLE001
            LOG.warning("更新下载失败记录失败 task=%s", task.id, exc_info=True)
        # 先记“上一批结束时间”，再释放任务槽，避免调度器在两步之间抢跑。
        task.error = error_text or ""
        try:
            if self.schedule is not None:
                self.schedule.note_manual_task(task)
        except Exception:  # noqa: BLE001
            LOG.exception("记录手工下载批次失败")
        self.conclude_task(task, state=state, error=error_text)
        reset_request_id(token)

    # ---------- 网络模式（直连 / 系统代理 / VPN 接管）

    def _remember_network_mode(self, alias):
        """按写入 option.yml 的代理值记忆「网络模式」，供三档开关显示。"""
        text = str(alias or "").strip().lower()
        if text in ("{}", "null", "none", "off", ""):
            mode = "direct"
        elif text == "system":
            mode = "system"
        else:
            mode = ""
        try:
            self.prefs.set("network_mode", mode)
        except Exception:  # noqa: BLE001
            LOG.exception("记忆网络模式失败")
        net_ext.set_direct(mode == "direct")

    def _persist_network_mode(self, mode, fallback=None):
        """记录网络模式；切到 vpn 档时把上一个可用模式存成回落目标。"""
        try:
            if mode == "vpn":
                previous = clean_network_mode(self.prefs.get("network_mode")) or ""
                keep = previous if previous in ("system", "direct") else (fallback or "system")
                self.prefs.set("network_fallback", keep)
                self.prefs.set("network_mode", "vpn")
            else:
                self.prefs.set("network_mode", mode)
        except Exception:  # noqa: BLE001
            LOG.exception("记忆网络模式失败")
        net_ext.set_direct(mode == "direct")

    def set_network_mode(self, mode):
        """三档网络开关：direct=显式直连 / system=系统代理 / vpn=启动内核并接管。

        - direct：option.yml 写 proxies: {}，同时关掉环境变量代理
          （trust_env=False）——用户机器上残留的 HTTP_PROXY 等不再劫持流量；
        - system：proxies: system，跟随系统代理；
        - vpn：先确保 mihomo 内核在跑，再把 proxies 指向本地内核端口。
        切换后立刻重建客户端、清测速元数据缓存，避免旧出口继续生效。
        """
        mode = clean_network_mode(mode)
        if mode not in ("direct", "system", "vpn"):
            raise ValueError("不支持的网络模式: %s" % mode)

        if mode == "vpn":
            if self.vpn is None:
                raise ValueError("VPN 模块不可用，无法切换 VPN 接管")
            vpn = self.vpn
            try:
                running = vpn.is_running()
            except Exception:  # noqa: BLE001
                running = False
            if not running:
                try:
                    vpn.start(tun=bool(vpn.settings.get("tun")),
                              system_proxy=bool(vpn.settings.get("system_proxy")))
                except Exception as exc:  # noqa: BLE001
                    raise ValueError("VPN 启动失败：%s" % exc) from exc
            try:
                port = int(vpn._proxy_port() or 7890)
            except (TypeError, ValueError):
                port = 7890
            target = "http://127.0.0.1:%d" % port
        elif mode == "direct":
            target = "{}"
        else:
            target = "system"

        try:
            applied = proxy_tool.apply_proxy(str(OPTION_PATH), target)
        except Exception as exc:  # noqa: BLE001
            raise ValueError("写入 option.yml 失败：%s" % exc) from exc
        if not applied:
            raise ValueError("写入 option.yml 失败（找不到 proxies: 这一行）")

        self._persist_network_mode(mode, fallback="system")
        self.invalidate()
        if self.network is not None:
            self.network.invalidate_meta()
        LOG.info("网络模式已切换: %s -> option.yml proxies: %s", mode, target)
        self.events.push("network_mode", mode=mode, target=target,
                         status=self.proxy_status())
        self.events.push("log", level="info", source="hud",
                         text="网络模式已切换：%s（proxies: %s）" % (mode, target))
        return {"mode": mode, "target": target,
                "status": self.proxy_status(), "net_mode": self.net_mode()}

    def _restore_network_mode(self):
        """启动时恢复显式直连开关：prefs 记忆的档位 + option.yml 实际没配代理。"""
        try:
            mode = clean_network_mode(self.prefs.get("network_mode")) or ""
            try:
                configured = self.option().client.postman.meta_data.proxies
            except Exception:  # noqa: BLE001
                configured = None
            empty = str(configured or "").strip().lower() in ("{}", "null", "none", "off", "")
            net_ext.set_direct(mode == "direct" or empty)
            if empty and mode != "direct":
                LOG.info("option.yml 未配置代理，按显式直连处理")
        except Exception:  # noqa: BLE001
            LOG.exception("恢复网络模式失败")

    def _rollback_option_proxy_after_vpn_stop(self, port):
        """option.yml 还指向内核端口时（切过「VPN 接管」），停内核后回落。

        否则 proxies: http://127.0.0.1:<port> 指向已死的端口，下载必失败。
        回落目标是切换前记下的模式（network_fallback），默认跟随系统代理。
        """
        try:
            if self.prefs.get("network_mode") != "vpn":
                return
            expected = "http://127.0.0.1:%d" % int(port or 7890)
            option = self.option()
            configured = option.client.postman.meta_data.proxies
            if str(configured).strip().lower() != expected:
                LOG.info("option.yml 代理 %r 与内核端口 %s 不符，不回滚",
                         configured, expected)
                return
            fallback = clean_network_mode(self.prefs.get("network_fallback")) or "system"
            if not proxy_tool.apply_proxy(str(OPTION_PATH), fallback):
                LOG.warning("停 VPN 后回写 option.yml 失败")
                return
            try:
                self.prefs.set("network_mode", fallback)
            except Exception:  # noqa: BLE001
                LOG.exception("记录回落模式失败")
            net_ext.set_direct(fallback == "direct")
            self.invalidate()
            if self.network is not None:
                self.network.invalidate_meta()
            LOG.info("停 VPN 后 option.yml 回落为 %s", fallback)
            self.events.push("network_mode", mode=fallback, target=fallback,
                             status=self.proxy_status())
        except Exception:  # noqa: BLE001
            LOG.exception("停 VPN 后回滚 option.yml 失败")

    # ---------- 代理

    def proxy_status(self):
        option = self.option()
        configured = option.client.postman.meta_data.proxies
        return {
            "configured": jsonable(configured),
            "system": jsonable(ProxyBuilder.system_proxy()),
            "env": jsonable(proxy_tool.detect_env()),
        }

    def proxy_scan_async(self):
        def run():
            try:
                candidates = proxy_tool.collect(_Args())
                results = []
                for item in candidates:
                    tcp_ok = proxy_tool.tcp_check(item["addr"])
                    ok, use, message = (False, None, "端口未监听")
                    if tcp_ok:
                        ok, use, message = proxy_tool.probe(item["addr"], timeout=8)
                    results.append({
                        "source": item["source"], "addr": item["addr"],
                        "tcp": tcp_ok, "ok": ok, "use": use or item["addr"],
                        "message": message,
                    })
                LOG.info("代理扫描完成: %d 个候选, %d 个可用",
                         len(results), sum(1 for item in results if item["ok"]))
                self.events.push("proxy_scan", items=results)
            except Exception as e:  # noqa: BLE001
                LOG.exception("代理扫描失败")
                self.events.push("proxy_scan", items=[], error="%s: %s" % (type(e).__name__, e))

        LOG.info("开始扫描代理")
        self.events.push("log", level="info", source="hud", text="开始扫描代理…")
        threading.Thread(target=run, daemon=True).start()

    def proxy_apply_async(self, value):
        def run():
            target = str(value or "").strip()
            alias = proxy_tool.ALIASES.get(target.lower(), target)
            try:
                if alias not in ("system", "null", "{}") and "://" not in alias and ":" in alias:
                    ok, use, message = proxy_tool.probe(alias, timeout=8)
                    if not ok:
                        LOG.warning("代理 %s 实测不可用: %s", alias, message)
                        self.events.push("proxy_apply", ok=False,
                                         error="代理不可用：%s" % message)
                        return
                    alias = use
                if proxy_tool.apply_proxy(str(OPTION_PATH), alias):
                    # 同步三档网络开关的记忆，让界面上的开关与 option.yml 一致。
                    self._remember_network_mode(alias)
                    self.invalidate()
                    if self.network is not None:
                        self.network.invalidate_meta()
                    LOG.info("代理已写入 option.yml: %s", alias)
                    self.events.push("proxy_apply", ok=True, value=alias,
                                     status=self.proxy_status())
                    self.events.push("log", level="info", source="hud",
                                     text="代理已写入 option.yml：%s" % alias)
                else:
                    self.events.push("proxy_apply", ok=False, error="写入 option.yml 失败")
            except Exception as e:  # noqa: BLE001
                LOG.exception("应用代理失败: %r", value)
                self.events.push("proxy_apply", ok=False, error="%s: %s" % (type(e).__name__, e))

        threading.Thread(target=run, daemon=True).start()

    def proxy_test_async(self):
        def run():
            started = time.time()
            try:
                album = self.client().get_album_detail(TEST_ALBUM)
                LOG.info("网络实测成功: 本子 %s, %d 页, %.1fs",
                         album.album_id, album.page_count, time.time() - started)
                self.events.push("proxy_test", ok=True,
                                 message="连接正常：本子 %s，%d 页，用时 %.1fs" % (
                                     album.album_id, album.page_count, time.time() - started))
            except Exception as e:  # noqa: BLE001
                LOG.exception("网络实测失败")
                self.events.push("proxy_test", ok=False,
                                 error="%s: %s" % (type(e).__name__, str(e)[:160]))

        self.events.push("log", level="info", text="正在实测网络（本子 %s）…" % TEST_ALBUM)
        threading.Thread(target=run, daemon=True).start()

    # ---------- VPN

    def _vpn_or_raise(self):
        if self.vpn is None:
            raise VpnError("VPN 模块未初始化，请查看 HUD 日志")
        return self.vpn

    def vpn_status(self):
        self._vpn_maybe_background()
        return self._vpn_or_raise().status()

    def hanime_proxy(self):
        """H 站（hanime1.me 与视频 CDN）使用的 HTTP 代理地址；无可用代理返回空串。

        优先级：VPN 运行中的本地端口 → option.yml 的 proxies → 系统代理。
        H 站与媒体 CDN 不走 curl_cffi 的默认直连，必须显式带上代理才能访问。
        """
        try:
            if self.vpn is not None and self.vpn.is_running():
                port = int(self.vpn.status().get("port") or 0)
                if port > 0:
                    return "http://127.0.0.1:%d" % port
        except Exception:  # noqa: BLE001
            LOG.debug("读取 VPN 端口失败", exc_info=True)
        try:
            option = self.option()
            configured = option.client.postman.meta_data.proxies
            if isinstance(configured, str) and configured.strip().lower() in ("system", "auto"):
                effective = ProxyBuilder.system_proxy()
            elif isinstance(configured, str):
                effective = ProxyBuilder.build_by_str(configured)
            else:
                effective = configured
            for _scheme, url in self._proxy_targets(effective):
                if self._proxy_alive(url) is not False:
                    return url
        except Exception:  # noqa: BLE001
            LOG.debug("读取 option 代理失败", exc_info=True)
        try:
            for _scheme, url in self._proxy_targets(ProxyBuilder.system_proxy()):
                if self._proxy_alive(url) is not False:
                    return url
        except Exception:  # noqa: BLE001
            LOG.debug("读取系统代理失败", exc_info=True)
        return ""

    def _vpn_resume_async(self):
        """退出 HUD 时 VPN 还在跑的，下次进界面自动拉起，避免一进来是系统直连。

        没有待恢复标记但开了 auto_start 时也在这里启动（原本要等页面轮询
        /api/vpn/status 才触发，会与自动登录/签到抢跑）。后台任务通过
        `_vpn_ready` 等这里出结果再联网。
        """
        ready = getattr(self, "_vpn_ready", None)
        if ready is None:
            ready = self._vpn_ready = threading.Event()
        vpn = self.vpn
        if vpn is None:
            ready.set()
            return
        pending = False
        try:
            pending = bool(vpn.pending_resume())
        except Exception:  # noqa: BLE001
            LOG.debug("检查 VPN 自动恢复失败", exc_info=True)
        auto = False
        if not pending:
            try:
                auto = bool(
                    vpn.settings.get("auto_start")
                    and not getattr(self, "_vpn_autostart_done", False)
                    and not vpn.is_running()
                    and vpn.installed()
                    and vpn.sub_path.is_file()
                )
            except Exception:  # noqa: BLE001
                LOG.debug("检查 VPN 自动启动失败", exc_info=True)
        if not pending and not auto:
            ready.set()
            return
        if auto:
            # 已由这里负责启动，避免页面轮询再触发一次 vpn-autostart。
            self._vpn_autostart_done = True

        def worker():
            time.sleep(2.0)  # 等 HUD 的页面和日志先就绪
            resumed = False
            try:
                cfg = vpn.settings
                if pending:
                    LOG.info("检测到上次退出时 VPN 正在运行，自动恢复")
                else:
                    LOG.info("VPN 已开启自动启动，正在启动")
                vpn.start(tun=bool(cfg.get("tun")), system_proxy=bool(cfg.get("system_proxy")))
                resumed = True
                self.events.push("vpn", action="resumed" if pending else "start",
                                 ok=True, status=vpn.status())
                LOG.info("VPN 已自动恢复" if pending else "VPN 已自动启动")
            except Exception as exc:  # noqa: BLE001
                LOG.warning("自动恢复 VPN 失败：%s", exc)
                self.events.push("vpn", action="crashed", ok=False, error=str(exc))
            finally:
                ready.set()
            if pending and resumed:
                # 只有真正恢复成功才清标记：自动恢复失败（端口/权限/内核等暂时性故障）
                # 要留着标记，下次启动还能再试，否则用户会一直停在直连上。
                try:
                    vpn.clear_resume()
                except Exception:  # noqa: BLE001
                    LOG.debug("清理 VPN 恢复标记失败", exc_info=True)

        threading.Thread(target=worker, name="vpn-resume", daemon=True).start()

    def _wait_vpn_ready(self, timeout=90.0, stop=None):
        """等启动时的 VPN 自动恢复/自动启动有结果再联网，最多等 timeout 秒。

        没有 VPN、不需要自动启动或已就绪时立即返回 True；传 stop（Event）时
        收到停止信号也立即返回 False，避免退出 HUD 时被拖住。
        默认 90 秒：`VpnManager._wait_ready` 自身最长等 35 秒，实测 mihomo 偶尔
        要 28 秒才就绪，30 秒会卡在边缘。
        """
        ready = getattr(self, "_vpn_ready", None)
        if ready is None or ready.is_set():
            return True
        try:
            timeout = max(0.0, float(timeout))
        except (TypeError, ValueError):
            timeout = 90.0
        deadline = time.monotonic() + timeout
        while True:
            if stop is not None and stop.is_set():
                return False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if ready.wait(min(0.5, remaining)):
                return True
        LOG.warning("等待 VPN 自动恢复超时（%.0f 秒），后台任务先继续", timeout)
        return False

    def _vpn_maybe_background(self):
        """状态轮询顺带做两件低频事：订阅到期自动更新、auto_start 自动启动。

        每 2 分钟最多检查一次，且不在 VPN 忙的时候插手，避免和用户操作打架。
        """
        vpn = self.vpn
        if vpn is None:
            return
        now = time.time()
        if now - float(getattr(self, "_vpn_tick_at", 0) or 0) < 120:
            return
        self._vpn_tick_at = now
        if getattr(self, "_vpn_auto_busy", False):
            return
        try:
            if vpn.status().get("busy"):
                return
            if vpn.auto_update_due():
                self._vpn_auto_busy = True

                def run():
                    try:
                        vpn.set_subscription(str(vpn.settings.get("sub_url") or ""))
                        status = vpn.status()
                        self.events.push("vpn", action="sub", ok=True,
                                         subscription=status.get("subscription"), status=status)
                        self.events.push("log", level="info", source="vpn",
                                         text="订阅已自动更新")
                    except Exception as exc:  # noqa: BLE001
                        LOG.warning("VPN 订阅自动更新失败：%s", exc)
                        self.events.push("log", level="warning", source="vpn",
                                         text="订阅自动更新失败：%s" % exc)
                    finally:
                        self._vpn_auto_busy = False

                threading.Thread(target=run, daemon=True, name="vpn-autosub").start()
                return
            if (not getattr(self, "_vpn_autostart_done", False)
                    and vpn.settings.get("auto_start")
                    and not vpn.is_running()
                    and vpn.installed() and vpn.sub_path.is_file()):
                self._vpn_autostart_done = True

                def start_run():
                    try:
                        status = vpn.start(tun=bool(vpn.settings.get("tun")),
                                           system_proxy=bool(vpn.settings.get("system_proxy")))
                        self.events.push("vpn", action="start", ok=True, status=status)
                    except Exception as exc:  # noqa: BLE001
                        LOG.warning("自动启动 VPN 失败：%s", exc)
                        self.events.push("log", level="warning", source="vpn",
                                         text="自动启动 VPN 失败：%s" % exc)

                threading.Thread(target=start_run, daemon=True,
                                 name="vpn-autostart").start()
        except Exception:  # noqa: BLE001
            LOG.debug("VPN 后台检查失败", exc_info=True)

    def vpn_install_async(self, version="", mirror="", force=False):
        vpn = self._vpn_or_raise()
        if vpn.status().get("busy"):
            raise ValueError("VPN 正在执行其他操作，请稍候")

        def run():
            try:
                status = vpn.install(force=bool(force), version=str(version or ""),
                                     mirror=str(mirror or ""))
                self.events.push("vpn", action="install", ok=True, status=status)
                self.events.push("log", level="info", source="vpn",
                                 text="mihomo 内核已安装：%s" % status.get("version"))
            except Exception as exc:  # noqa: BLE001
                LOG.exception("安装 mihomo 内核失败")
                self.events.push("vpn", action="install", ok=False,
                                 error="%s: %s" % (type(exc).__name__, exc))

        threading.Thread(target=run, daemon=True, name="vpn-install").start()
        return {"ok": True}

    def vpn_start(self, tun=None, system_proxy=None):
        vpn = self._vpn_or_raise()
        payload = {}
        if tun is not None:
            payload["tun"] = bool(tun)
        if system_proxy is not None:
            payload["system_proxy"] = bool(system_proxy)
        if payload:
            vpn.set_settings(payload)
        status = vpn.start(tun=bool(vpn.settings.get("tun")),
                           system_proxy=bool(vpn.settings.get("system_proxy")))
        self.events.push("vpn", action="start", ok=True, status=status)
        self.events.push("log", level="info", source="vpn",
                         text="mihomo 已启动，端口 %s" % status.get("port"))
        return status

    def vpn_stop(self):
        vpn = self._vpn_or_raise()
        # 端口要在 stop 之前取：停掉内核后 run_info 会被清空，拿不到当时的端口。
        try:
            port = int(vpn._proxy_port() or 7890)
        except (TypeError, ValueError):
            port = 7890
        status = vpn.stop()
        self.events.push("vpn", action="stop", ok=True, status=status)
        self.events.push("log", level="info", source="vpn", text="mihomo 已停止")
        self._rollback_option_proxy_after_vpn_stop(port)
        return status

    def vpn_set_subscription_async(self, source):
        vpn = self._vpn_or_raise()
        source = str(source or "").strip()
        if not source:
            raise ValueError("请输入订阅地址")

        def run():
            try:
                summary = vpn.set_subscription(source)
                status = vpn.status()
                self.events.push("vpn", action="sub", ok=True,
                                 subscription=summary, status=status)
                self.events.push("log", level="info", source="vpn",
                                 text="订阅已更新：%s" % summary.get("name"))
            except Exception as exc:  # noqa: BLE001
                LOG.exception("更新 VPN 订阅失败")
                self.events.push("vpn", action="sub", ok=False,
                                 error="%s: %s" % (type(exc).__name__, exc))

        threading.Thread(target=run, daemon=True, name="vpn-sub").start()
        return {"ok": True}

    def vpn_nodes(self):
        return self._vpn_or_raise().nodes()

    def vpn_delays_async(self, group=""):
        vpn = self._vpn_or_raise()

        def run():
            try:
                result = vpn.test_delays(str(group or ""))
                self.events.push("vpn", action="delays", ok=True, **result)
            except Exception as exc:  # noqa: BLE001
                self.events.push("vpn", action="delays", ok=False,
                                 error="%s: %s" % (type(exc).__name__, exc))

        threading.Thread(target=run, daemon=True, name="vpn-delays").start()
        return {"ok": True}

    def vpn_select(self, group, node):
        result = self._vpn_or_raise().select(group, node)
        self.events.push("vpn", action="select", ok=True, **result)
        return result

    def vpn_set_mode(self, mode):
        result = self._vpn_or_raise().set_mode(mode)
        self.events.push("vpn", action="mode", ok=True, **result)
        return result

    def vpn_save_settings(self, payload):
        status = self._vpn_or_raise().set_settings(payload or {})
        self.events.push("vpn", action="settings", ok=True, status=status)
        return status

    def vpn_set_system_proxy(self, enabled):
        status = self._vpn_or_raise().set_system_proxy(bool(enabled))
        self.events.push("vpn", action="settings", ok=True, status=status)
        return status

    def vpn_apply_jmcomic(self, action="on"):
        """把 option.yml 的代理指向 VPN 端口，或恢复跟随系统。"""
        vpn = self._vpn_or_raise()
        if str(action or "on").lower() in ("off", "system", "reset"):
            value = "system"
            mode = "system"
        else:
            status = vpn.status()
            if not status.get("running"):
                raise VpnError("VPN 尚未启动，无法让 JMComic 走 VPN 端口")
            value = "http://127.0.0.1:%d" % int(status.get("port") or 7890)
            mode = "vpn"
        if not proxy_tool.apply_proxy(str(OPTION_PATH), value):
            raise VpnError("写入 option.yml 失败")
        self._persist_network_mode(mode, fallback="system")
        self.invalidate()
        if self.network is not None:
            self.network.invalidate_meta()
        self.events.push("log", level="info", source="vpn",
                         text="JMComic 代理已设置为 %s" % value)
        self.events.push("network_mode", mode=mode, target=value,
                         status=self.proxy_status())
        return {"ok": True, "value": value, "status": self.proxy_status()}

    def vpn_open_dir(self):
        path = self._vpn_or_raise().open_dir()
        os.startfile(path)
        return {"ok": True, "path": path}

    def vpn_diagnose(self):
        vpn = self._vpn_or_raise()
        self.events.push("vpn_progress", stage="diagnose", percent=5,
                         message="正在诊断网络（直连 / 代理出口对比）…")
        result = vpn.diagnose()
        self.events.push("vpn_progress", stage="diagnose", percent=100,
                         message="诊断完成" if result.get("ok") else "诊断完成，发现问题")
        self.events.push("log", level="info", source="vpn",
                         text="VPN 诊断完成：%s" % ("正常" if result.get("ok") else "有异常"))
        return result

    def vpn_log(self, lines=200):
        vpn = self._vpn_or_raise()
        try:
            count = max(1, min(2000, int(lines or 200)))
        except (TypeError, ValueError):
            count = 200
        text = vpn.log_tail(count)
        return {"lines": text.splitlines(), "path": str(vpn.log_path)}

    def vpn_backups(self):
        vpn = self._vpn_or_raise()
        return {"backups": vpn.backups(), "max": 3}

    def vpn_restore(self, name):
        vpn = self._vpn_or_raise()
        summary = vpn.restore_backup(str(name or ""))
        status = vpn.status()
        self.events.push("vpn", action="sub", ok=True, subscription=summary, status=status)
        self.events.push("log", level="info", source="vpn",
                         text="订阅已回滚：%s" % (summary.get("name") or name))
        return {"ok": True, "summary": summary, "status": status}

    def vpn_best_async(self, group=""):
        vpn = self._vpn_or_raise()
        if not vpn.is_running():
            raise VpnError("VPN 未运行，无法测速")

        def run():
            try:
                result = vpn.best_nodes(str(group or ""))
                self.events.push("vpn", action="best", ok=True, **result)
                self.events.push("log", level="info", source="vpn",
                                 text="已切到最快节点：%s" % result.get("selected"))
            except Exception as exc:  # noqa: BLE001
                LOG.warning("自动选择最快节点失败：%s", exc)
                self.events.push("vpn", action="best", ok=False,
                                 error="%s: %s" % (type(exc).__name__, exc))

        threading.Thread(target=run, daemon=True, name="vpn-best").start()
        return {"ok": True}

    def vpn_install_wintun_async(self):
        vpn = self._vpn_or_raise()
        if vpn.status().get("busy"):
            raise ValueError("VPN 正在执行其他操作，请稍候")

        def run():
            try:
                result = vpn.install_wintun()
                self.events.push("vpn", action="wintun", ok=True, **result)
            except Exception as exc:  # noqa: BLE001
                LOG.warning("下载 wintun.dll 失败：%s", exc)
                self.events.push("vpn", action="wintun", ok=False,
                                 error="%s: %s" % (type(exc).__name__, exc))

        threading.Thread(target=run, daemon=True, name="vpn-wintun").start()
        return {"ok": True}

    def vpn_set_autostart(self, enabled):
        result = self._vpn_or_raise().set_autostart(bool(enabled))
        self.events.push("log", level="info", source="vpn",
                         text="开机自启已%s" % ("开启" if enabled else "关闭"))
        return {"ok": True, **result}

    # ---------- 设置

    def settings(self):
        option = self.option()
        return {
            "impl": option.client.impl,
            "image": option.download.threading.image,
            "photo": option.download.threading.photo,
            "import_max": _read_import_settings()["max_albums"],
            "append_id": _read_naming_settings()["append_id"],
            "library_cover": self.library_cover,
            "boss_key": self.boss_key,
            "boss_key_default": hotkey_tool.DEFAULT_SPEC,
            "log_level": level_name(),
            "base_dir": str(self.base_dir),
            "option": str(OPTION_PATH),
        }

    def save_settings(self, impl=None, image=None, photo=None, import_max=None,
                      append_id=None, library_cover=None, boss_key=None):
        # 两个设置保存请求可能同时到达（多线程 HTTP 服务器）：读改写 option.yml
        # 必须串行，否则一方刚写好的键会被另一方的旧快照覆盖。
        with self._settings_lock:
            return self._save_settings(impl=impl, image=image, photo=photo,
                                       import_max=import_max, append_id=append_id,
                                       library_cover=library_cover, boss_key=boss_key)

    def _save_settings(self, impl=None, image=None, photo=None, import_max=None,
                       append_id=None, library_cover=None, boss_key=None):
        # 并发只允许在准则范围内调整：图 ≤8、章节 ≤4（走代理时用户自行再减半）。
        if image is not None:
            try:
                image = int(image)
            except (TypeError, ValueError):
                raise ValueError("图片并发必须是 1～%d 的整数" % MAX_IMAGE_THREADS)
            if not 1 <= image <= MAX_IMAGE_THREADS:
                raise ValueError("图片并发必须在 1～%d 之间（准则上限，走代理建议再减半）"
                                 % MAX_IMAGE_THREADS)
        if photo is not None:
            try:
                photo = int(photo)
            except (TypeError, ValueError):
                raise ValueError("章节并发必须是 1～%d 的整数" % MAX_PHOTO_THREADS)
            if not 1 <= photo <= MAX_PHOTO_THREADS:
                raise ValueError("章节并发必须在 1～%d 之间（准则上限，走代理建议再减半）"
                                 % MAX_PHOTO_THREADS)
        saved_append_id = None
        if append_id is not None:
            saved_append_id = _write_naming_settings(append_id)
            LOG.info("本子目录补车号: %s", "开启" if saved_append_id else "关闭")
        if library_cover is not None:
            self.prefs.set("library_cover", clean_bool(library_cover, True))
            LOG.info("库页封面展示: %s", "开启" if self.library_cover else "关闭")
        if boss_key is not None:
            normalized = self.apply_boss_key(boss_key)
            self.prefs.set("boss_key", normalized)
            LOG.info("老板键: %s", normalized or "不启用")
        saved_import_max = None
        if import_max is not None:
            try:
                saved_import_max = int(import_max)
            except (TypeError, ValueError):
                raise ValueError("导入本子上限必须是 0～10000 的整数（0 表示不限制）")
            if saved_import_max < 0 or saved_import_max > 10000:
                raise ValueError("导入本子上限必须是 0～10000 的整数（0 表示不限制）")
        text = OPTION_PATH.read_text(encoding="utf-8")
        lines = text.splitlines(keepends=True)
        section = None
        for i, line in enumerate(lines):
            stripped = line.strip()
            indent = len(line) - len(line.lstrip(" "))
            if not stripped or stripped.startswith("#"):
                continue
            if indent == 2 and stripped.endswith(":"):
                section = stripped[:-1]
                continue
            if indent == 2 and ":" in stripped:
                key = stripped.split(":", 1)[0].strip()
                if key == "impl" and impl in ("api", "html"):
                    lines[i] = re.sub(r"^(\s*impl:\s*).*?(\s*)$", r"\g<1>%s\g<2>" % impl, line)
            elif section == "threading" and indent == 4:
                key = stripped.split(":", 1)[0].strip()
                if key in ("image", "photo"):
                    value = image if key == "image" else photo
                    if value is not None:
                        value = int(value)
                        lines[i] = re.sub(r"^(\s*%s:\s*).*?(\s*)$" % key,
                                          r"\g<1>%d\g<2>" % value, line)
        _write_text_atomic(OPTION_PATH, "".join(lines))
        if saved_import_max is not None:
            _write_import_settings(saved_import_max)
            LOG.info("导入本子上限: %s", saved_import_max or "不限制")
        else:
            saved_import_max = _read_import_settings()["max_albums"]
        self.invalidate()
        LOG.info("保存设置: impl=%r image=%r photo=%r import_max=%r append_id=%r",
                 impl, image, photo, saved_import_max, saved_append_id)
        self.events.push("log", level="info", source="hud", text="配置已保存")
        return self.settings()

    # ---------- 搜索翻译

    def translate_status(self):
        return self._translator.status()

    def set_translate_enabled(self, enabled):
        status = self._translator.set_enabled(bool(enabled))
        LOG.info("搜索翻译: %s", "开启" if enabled else "关闭")
        self.events.push("translate", **status)
        return status

    def translate_texts(self, texts):
        return self._translator.translate_many(texts)

    # ---------- 账号

    def account_status(self):
        option = self.option()
        username = str(option.auth.get("username") or "")
        cookies = _plain_cookies(option.auth.get("cookies"))
        user_id = option.auth.get("user_id")
        is_api = str(option.client.impl).lower() == "api"
        logged_in = bool(cookies) and (user_id is not None if is_api else bool(username))
        state = self._login_state
        if logged_in and state in ("idle", "unconfigured"):
            state = "ok"
        if self.checkin is not None:
            checkin = self.checkin.status()
        else:
            checkin = {
                "auto": True, "state": "idle", "message": "", "at": 0,
                "date": "", "user_id": "", "today": "", "busy": False,
            }
        return {
            "username": username,
            "has_password": bool(option.auth.get("password")),
            "logged_in": logged_in,
            "user_id": "" if user_id is None else str(user_id),
            "cookie_count": len(cookies),
            "impl": option.client.impl,
            "auto_login": bool(self._account_auto),
            "auto_checkin": bool(checkin.get("auto", True)),
            "checkin": checkin,
            "login_state": state,
            "login_error": self._login_error,
            "last_login": self._login_at or 0,
            "cache": str(AUTH_CACHE_PATH),
        }

    def _push_account(self):
        self.events.push("account", account=self.account_status())

    def _auto_login_worker(self):
        try:
            if not self._account_auto:
                self._set_login_state("idle", "")
                return
            option = self.option()
            username = str(option.auth.get("username") or "").strip()
            password = option.auth.get("password")
            if not username or not password:
                self._set_login_state("unconfigured", "")
                return
            # 先等 VPN 自动恢复/启动完成：否则登录后的自动签到会走 127.0.0.1 代理失败。
            ready = getattr(self, "_vpn_ready", None)
            if ready is not None and not ready.is_set():
                LOG.info("等待 VPN 自动恢复/启动完成后再自动登录")
                self._set_login_state("running", "")
            self._wait_vpn_ready()
            self.login(force=False, auto=True)
        except Exception as e:  # noqa: BLE001
            LOG.warning("自动登录失败: %s", e)
            self._login_state = "error"
            self._login_error = str(e)
            self._push_account()

    def _set_login_state(self, state, error=""):
        self._login_state = state
        self._login_error = error
        try:
            self._push_account()
        except Exception:  # noqa: BLE001
            LOG.exception("推送账号状态失败")

    def login(self, force=True, auto=False):
        with self._account_lock:
            option = self.option()
            username = str(option.auth.get("username") or "").strip()
            password = option.auth.get("password")
            if not username or not password:
                self._set_login_state("unconfigured", "未配置账号密码")
                raise ValueError("请先在「设置 → 账号」填写用户名和密码")
            self._set_login_state("running", "")
            LOG.info("开始登录 JM 账号 username=%r force=%s auto=%s", username, bool(force), auto)
            try:
                option.login_with_option_auth(force=bool(force))
            except Exception as e:  # noqa: BLE001
                message = "%s: %s" % (type(e).__name__, e)
                self._login_state = "error"
                self._login_error = message
                LOG.warning("登录失败 username=%r: %s", username, message)
                self._push_account()
                raise ValueError("登录失败：%s" % message)
            cookies = _plain_cookies(option.auth.get("cookies"))
            user_id = option.auth.get("user_id")
            self._option = option
            try:
                self._option_mtime = OPTION_PATH.stat().st_mtime
            except OSError:
                self._option_mtime = time.time()
            with self._client_lock:
                self._client = None
            self._reset_comment_client()
            self._login_at = time.time()
            self._login_state = "ok"
            self._login_error = ""
            try:
                _update_auth_cache(
                    username=username,
                    user_id=None if user_id is None else str(user_id),
                    cookies=cookies,
                    saved_at=self._login_at,
                    auto_login=bool(self._account_auto),
                )
            except OSError:
                LOG.warning("登录成功但写入 .hud/auth.json 失败", exc_info=True)
            LOG.info("登录成功 username=%r uid=%r cookies=%d", username, user_id, len(cookies))
            self.events.push("log", level="info", source="account",
                             text="账号已登录：%s" % username)
            self._push_account()
            self._auto_checkin_after_login(user_id, username)
            return self.account_status()

    def save_account(self, username=None, password=None, auto_login=None):
        username = str(username or "").strip()
        if not username:
            raise ValueError("用户名不能为空")
        with self._account_lock:
            current = self.option()
            old_user = str(current.auth.get("username") or "")
            old_pass = current.auth.get("password")
            if password is None:
                password = old_pass
            if password is None:
                raise ValueError("密码不能为空")
            password = str(password)
            if not password:
                raise ValueError("密码不能为空")
            changed = username != old_user or password != old_pass
            lines = OPTION_PATH.read_text(encoding="utf-8").splitlines(keepends=True)
            _set_auth_line(lines, "username", username)
            _set_auth_line(lines, "password", password)
            if changed:
                _set_auth_line(lines, "cookies", None)
            OPTION_PATH.write_text("".join(lines), encoding="utf-8")
            if auto_login is not None:
                self._account_auto = bool(auto_login)
            if changed:
                # 账号或密码变了，旧会话作废。
                _write_auth_cache({"auto_login": bool(self._account_auto)})
            else:
                _update_auth_cache(auto_login=bool(self._account_auto))
            self.invalidate()
            LOG.info("保存账号 username=%r changed=%s auto_login=%s",
                     username, changed, self._account_auto)
            login_error = ""
            try:
                self.login(force=True)
            except ValueError as e:
                login_error = str(e)
                LOG.warning("账号已保存但登录失败: %s", e)
            return {"account": self.account_status(), "login_error": login_error}

    def logout(self):
        with self._account_lock:
            # 退出登录必须先把磁盘上的 cookies 清掉：写失败就必须报错，
            # 否则界面显示已退出、重启后又从 option.yml 读回旧登录态。
            try:
                lines = OPTION_PATH.read_text(encoding="utf-8").splitlines(keepends=True)
                _set_auth_line(lines, "cookies", None)
                _write_text_atomic(OPTION_PATH, "".join(lines))
            except OSError as exc:
                LOG.warning("退出登录时写入 option.yml 失败", exc_info=True)
                raise ValueError(
                    "退出登录失败：无法写入配置文件（%s），请检查 option.yml 是否只读或磁盘是否已满"
                    % type(exc).__name__)
            option = self.option()
            option.auth.cookies = None
            option.auth.user_id = None
            self._login_state = "idle"
            self._login_error = ""
            self._login_at = 0
            _write_auth_cache({"auto_login": bool(self._account_auto)})
            self._option = option
            try:
                self._option_mtime = OPTION_PATH.stat().st_mtime
            except OSError:
                self._option_mtime = time.time()
            with self._client_lock:
                self._client = None
            self._reset_comment_client()
            if self.checkin is not None:
                try:
                    self.checkin.reset()
                except OSError:
                    LOG.warning("重置签到状态失败", exc_info=True)
            LOG.info("已退出 JM 账号登录（保留用户名密码）")
            self.events.push("log", level="info", source="account", text="账号已退出登录")
            self._push_account()
            return self.account_status()

    def clear_account(self):
        with self._account_lock:
            lines = OPTION_PATH.read_text(encoding="utf-8").splitlines(keepends=True)
            _set_auth_line(lines, "username", None)
            _set_auth_line(lines, "password", None)
            _set_auth_line(lines, "cookies", None)
            _write_text_atomic(OPTION_PATH, "".join(lines))
            _write_auth_cache({"auto_login": bool(self._account_auto)})
            self._login_state = "unconfigured"
            self._login_error = ""
            self._login_at = 0
            self.invalidate()
            if self.checkin is not None:
                try:
                    self.checkin.reset()
                except OSError:
                    LOG.warning("重置签到状态失败", exc_info=True)
            LOG.info("已清除账号配置")
            self.events.push("log", level="warning", source="account",
                             text="已清除账号用户名、密码和登录态")
            self._push_account()
            return self.account_status()

    def set_auto_login(self, enabled):
        # 与 login() 里写 cookies 的读改写串行，避免互相覆盖 auth.json
        with self._account_lock:
            self._account_auto = bool(enabled)
            _update_auth_cache(auto_login=self._account_auto)
        LOG.info("自动登录开关: %s", self._account_auto)
        self._push_account()
        return self.account_status()

    # ---------- 每日签到

    def _checkin_client(self):
        """隔离的签到客户端：1 次重试、10 秒超时，避免拖慢登录。"""
        option = self.option().copy_option()
        option.client.retry_times = 1
        try:
            option.client.postman.meta_data["timeout"] = 10
        except (AttributeError, TypeError):
            pass
        return net_ext.wrap_client(option.new_jm_client())

    def _account_checkin_key(self):
        option = self.option()
        user_id = option.auth.get("user_id")
        if user_id:
            return str(user_id)
        return str(option.auth.get("username") or "").strip()

    def checkin_status(self):
        if self.checkin is None:
            return {
                "auto": True, "state": "idle", "message": "", "at": 0,
                "date": "", "user_id": "", "today": "", "busy": False,
            }
        return self.checkin.status()

    def set_auto_checkin(self, enabled):
        if self.checkin is None:
            raise CheckinError("签到模块未启用")
        status = self.checkin.set_auto(bool(enabled))
        self.events.push("log", level="info", source="account",
                         text="自动签到已%s" % ("开启" if enabled else "关闭"))
        self._push_account()
        return status

    def checkin_now(self):
        if self.checkin is None:
            raise CheckinError("签到模块未启用")
        account = self.account_status()
        if not account.get("logged_in"):
            raise CheckinError("请先登录账号后再签到")
        key = self._account_checkin_key()
        if not key:
            raise CheckinError("缺少账号标识，无法签到")
        result = self.checkin.run(key, force=True)
        if result.get("performed"):
            if result.get("state") == "ok":
                self.events.push("log", level="info", source="account",
                                 text="签到成功：%s" % (result.get("message") or ""))
            elif result.get("state") == "already":
                self.events.push("log", level="info", source="account",
                                 text="今天已经签到过了")
        else:
            self.events.push("log", level="info", source="account",
                             text=result.get("skipped") or "今天已签到")
        self._push_account()
        return result

    def _auto_checkin_after_login(self, user_id, username):
        if self.checkin is None:
            return
        key = str(user_id or "").strip() or str(username or "").strip()
        if not key:
            LOG.warning("登录成功但没有 uid/username，跳过自动签到")
            return
        # 手动登录也可能发生在启动后 VPN 还没恢复完的窗口里，等它起来再签到。
        self._wait_vpn_ready()
        try:
            result = self.checkin.run(key, force=False)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("自动签到失败 uid=%r: %s", key, exc)
            self.events.push("log", level="warning", source="account",
                             text="自动签到失败：%s" % exc)
            self._push_account()
            return
        if result.get("performed"):
            if result.get("state") == "already":
                text = "今天已经签到过了"
            else:
                text = "自动签到成功：%s" % (result.get("message") or "")
            self.events.push("log", level="info", source="account", text=text)
        else:
            LOG.info("跳过自动签到 uid=%r: %s", key, result.get("skipped") or "")
        self._push_account()

    # ---------- 导出

    def postprocess(self, rel, kind):
        folder = self._resolve(rel)
        if folder.is_file():
            folder = folder.parent
        images = list_images(folder)
        if not images:
            for child in sorted(folder.iterdir(), key=lambda p: natural_key(p.name)):
                if child.is_dir():
                    images.extend(list_images(child))
        if not images:
            raise ValueError("目录里没有图片")
        export_dir = ROOT / "export"
        export_dir.mkdir(exist_ok=True)
        name = re.sub(r'[\\/:*?"<>|]+', "_", folder.name)[:80] or "album"
        if kind == "pdf":
            import img2pdf
            target = export_dir / (name + ".pdf")
            with open(target, "wb") as f:
                f.write(img2pdf.convert([str(p) for p in images]))
        elif kind == "zip":
            target = export_dir / (name + ".zip")
            with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
                for p in images:
                    zf.write(p, p.name)
        elif kind == "long":
            target = export_dir / (name + "_long.jpg")
            opened = []
            width = 0
            total = 0
            try:
                for p in images:
                    im = Image.open(p)
                    im = ImageOps.exif_transpose(im)
                    if im.mode not in ("RGB", "L"):
                        im = im.convert("RGB")
                    opened.append(im)
                    width = max(width, im.width)
                    total += im.height
                scale = min(1.0, 20000.0 / max(total, 1))
                canvas = Image.new("RGB", (max(1, int(width * scale)), max(1, int(total * scale))), "white")
                y = 0
                for im in opened:
                    if scale != 1.0:
                        im = im.resize((max(1, int(im.width * scale)), max(1, int(im.height * scale))))
                    canvas.paste(im, ((canvas.width - im.width) // 2, y))
                    y += im.height
                canvas.save(target, "JPEG", quality=85)
            finally:
                for im in opened:
                    try:
                        im.close()
                    except Exception:  # noqa: BLE001
                        pass
        else:
            raise ValueError("不支持的导出格式")
        LOG.info("导出完成: %s -> %s", kind, target)
        return {"ok": True, "path": str(target), "size_human": human_size(target.stat().st_size)}

    # ---------- 窗口控制（经 HTTP 调用，避免 pywebview js_api 的原生对象递归）

    def _set_window_min_size(self, win, size):
        """动态调整窗口最小尺寸（Windows 下直接改 winforms 的 MinimumSize）。

        pywebview 只在 create_window 时把 min_size 交给后端，运行期改
        win.min_size 不会生效；切精简/普通模式必须自己改后端尺寸，失败时
        （非 Windows 后端或 pywebview 改动）只记日志并退回建窗时的最小尺寸。
        """
        try:
            win.min_size = tuple(size)
        except Exception:  # noqa: BLE001
            pass
        gui = getattr(win, "gui", None)
        current = getattr(gui, "MinimumSize", None)
        if current is None or not getattr(current, "Width", 0) or not getattr(current, "Height", 0):
            return False
        scale = self._min_scale
        if not scale:
            scale = current.Height / max(1, int(COMPACT_MIN_SIZE[1]))
            self._min_scale = scale
        try:
            gui.MinimumSize = type(current)(int(round(size[0] * scale)),
                                            int(round(size[1] * scale)))
        except Exception:  # noqa: BLE001
            LOG.debug("调整窗口最小尺寸失败（此后端不支持运行时修改）", exc_info=True)
            return False
        return True

    def _ensure_window_min_size(self, win):
        """首次交互时把普通模式的最小高度提上来（建窗时用的是精简尺寸）。"""
        if self._min_size_applied:
            return True
        self._min_size_applied = True
        return self._set_window_min_size(
            win, COMPACT_MIN_SIZE if self._compact else NORMAL_MIN_SIZE)

    def window_action(self, action, value=None):
        win = self.window
        if win is None:
            return {"ok": False, "error": "窗口未就绪"}
        try:
            self._ensure_window_min_size(win)
            if action == "minimize":
                win.minimize()
            elif action == "close":
                threading.Thread(target=win.destroy, daemon=True).start()
            elif action == "toggle_top":
                win.on_top = not bool(win.on_top)
                return {"ok": True, "on_top": bool(win.on_top)}
            elif action == "set_compact":
                compact = bool(value)
                if compact != self._compact:
                    if compact:
                        self._normal_size = (win.width, win.height)
                        self._set_window_min_size(win, COMPACT_MIN_SIZE)
                        win.resize(*COMPACT_MIN_SIZE)
                    else:
                        target = self._normal_size or NORMAL_MIN_SIZE
                        target = (max(NORMAL_MIN_SIZE[0], int(target[0])),
                                  max(NORMAL_MIN_SIZE[1], int(target[1])))
                        win.resize(*target)
                        self._set_window_min_size(win, NORMAL_MIN_SIZE)
                    self._compact = compact
                return {"ok": True, "compact": compact,
                        "min_size": list(COMPACT_MIN_SIZE if compact else NORMAL_MIN_SIZE)}
            elif action == "state":
                return {"ok": True, "on_top": bool(win.on_top), "compact": self._compact}
            else:
                return {"ok": False, "error": "未知窗口操作"}
            return {"ok": True}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}

    # ---------- 老板键

    @property
    def boss_key(self):
        """当前老板键；没设置过用默认值，空串表示不启用。"""
        value = self.prefs.get("boss_key")
        return hotkey_tool.DEFAULT_SPEC if value is None else str(value)

    def apply_boss_key(self, spec):
        """注册/换绑老板键；失败时保留原来的键继续可用。"""
        with self._boss_lock:
            previous = self._boss_spec or self.boss_key
            if self._boss_key is None:
                self._boss_key = hotkey_tool.BossKeyManager(self._toggle_boss_window)
            try:
                normalized = self._boss_key.apply(spec)
            except hotkey_tool.HotkeyError as exc:
                if previous:
                    try:
                        self._boss_key.apply(previous)
                    except hotkey_tool.HotkeyError:
                        LOG.warning("恢复原老板键失败: %s", previous)
                raise ValueError(str(exc))
            self._boss_spec = normalized
            return normalized

    def start_boss_key(self):
        """窗口就绪后按偏好注册老板键；失败只记日志，不影响 HUD 启动。"""
        try:
            self.apply_boss_key(self.boss_key)
        except ValueError as exc:
            LOG.warning("老板键未启用: %s", exc)

    def _toggle_boss_window(self):
        win = self.window
        if win is None:
            return
        with self._boss_lock:
            try:
                if self._boss_hidden:
                    win.show()
                    self._boss_hidden = False
                    LOG.debug("老板键：恢复窗口")
                else:
                    win.hide()
                    self._boss_hidden = True
                    LOG.debug("老板键：隐藏窗口")
            except Exception:  # noqa: BLE001
                LOG.exception("老板键切换窗口失败")
                self._boss_hidden = False

    def stop_boss_key(self):
        with self._boss_lock:
            if self._boss_key is not None:
                self._boss_key.stop()
            self._boss_hidden = False

    # ---------- 其它

    def open_path(self, rel=None, kind="downloads"):
        rel_text = str(rel or "").replace("\\", "/")
        if kind == "videos" or rel_text == "videos":
            target = ROOT / "videos"
        elif kind == "option":
            target = OPTION_PATH
        elif kind == "export":
            target = ROOT / "export"
            target.mkdir(exist_ok=True)
        elif rel_text.startswith("videos/"):
            name = rel_text[len("videos/"):]
            if not name or "/" in name or name in (".", ".."):
                raise ValueError("非法路径：%s" % rel)
            target = ROOT / "videos" / name
        elif rel:
            target = self._resolve(rel)
        else:
            target = self.base_dir
        if not target.exists():
            raise ValueError("路径不存在：%s" % target)
        LOG.debug("打开路径: %s", target)
        os.startfile(str(target))
        return {"ok": True}

    # ---------- 日志 / 诊断

    def shutdown(self):
        """HUD 退出时停止定时调度、VPN（按 stop_on_exit）并恢复系统代理。"""
        try:
            self.stop_boss_key()
        except Exception:  # noqa: BLE001
            LOG.exception("注销老板键失败")
        stop = getattr(self, "_prune_stop", None)
        if stop is not None:
            stop.set()
        schedule = getattr(self, "schedule", None)
        if schedule is not None:
            try:
                schedule.stop()
            except Exception:  # noqa: BLE001
                LOG.exception("关闭定时任务模块失败")
        vpn = self.vpn
        if vpn is None:
            return
        try:
            vpn.shutdown()
        except Exception:  # noqa: BLE001
            LOG.exception("关闭 VPN 模块失败")

    def log_tail(self, lines=200):
        path = log_file(ROOT)
        try:
            lines = max(10, min(int(lines), 2000))
        except (TypeError, ValueError):
            lines = 200
        if not path.exists():
            return {"path": str(path), "lines": []}
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            tail = list(deque(handle, maxlen=lines))
        return {"path": str(path), "lines": tail}

    def open_logs(self):
        target = log_dir(ROOT)
        os.startfile(str(target))
        return {"ok": True, "path": str(target)}

    def set_log_level(self, level):
        name = set_log_level(level)
        try:
            self.prefs.set("log_level", name)
        except Exception:  # noqa: BLE001
            LOG.warning("保存日志级别偏好失败: %r", name)
        LOG.info("日志级别已切换为 %s", name)
        return {"ok": True, "level": name}

    def diagnostics(self):
        status = self.status()
        tail = self.log_tail(200)["lines"]
        log_path = log_file(ROOT)
        vpn_line = "未初始化"
        try:
            if self.vpn is not None:
                vpn = self.vpn.status()
                vpn_line = "内核=%s 运行=%s 端口=%s 系统代理=%s TUN=%s 订阅=%s" % (
                    vpn.get("version") or "未安装",
                    "是" if vpn.get("running") else "否",
                    vpn.get("port"),
                    "是" if (vpn.get("system_proxy") or {}).get("ours") else "否",
                    "是" if vpn.get("tun") else "否",
                    (vpn.get("subscription") or {}).get("name") or "未设置",
                )
        except Exception as exc:  # noqa: BLE001
            vpn_line = "%s: %s" % (type(exc).__name__, exc)
        lines = [
            "JMComic HUD 诊断报告",
            "生成时间: " + time.strftime("%Y-%m-%d %H:%M:%S"),
            "HUD 版本: %s" % VERSION,
            "jmcomic: %s" % status.get("jmcomic"),
            "源码: %s" % status.get("source"),
            "Python: %s" % sys.version.split()[0],
            "系统: %s" % platform.platform(),
            "管理员: %s" % is_admin(),
            "frozen: %s" % FROZEN,
            "ROOT: %s" % ROOT,
            "option: %s" % OPTION_PATH,
            "下载目录: %s" % status.get("base_dir"),
            "客户端: %s" % status.get("impl"),
            "并发: %s" % status.get("threads"),
            "代理配置: %s" % status.get("proxies"),
            "系统代理: %s" % status.get("system_proxies"),
            "VPN: %s" % vpn_line,
            "日志级别: %s" % status.get("log_level"),
            "日志文件: %s (%s bytes)" % (
                log_path, log_path.stat().st_size if log_path.exists() else 0),
            "WebView2 profile: %s" % (STATE_DIR / "webview"),
            "任务: %s" % (self.task.snapshot() if self.task else "无"),
            "",
            "---- 最近 %d 行日志 ----" % len(tail),
        ]
        lines.extend(line.rstrip("\n") for line in tail)
        text = "\n".join(lines)
        path = log_dir(ROOT) / ("diagnostics-%s.txt" % time.strftime("%Y%m%d-%H%M%S"))
        path.write_text(text, encoding="utf-8")
        LOG.info("生成诊断报告: %s", path)
        return {"ok": True, "text": text, "path": str(path)}

    # ---------- 日志

    def _install_log_handler(self):
        logger = logging.getLogger("jmcomic")
        # jmcomic 默认挂一个 StreamHandler(sys.stdout)；HUD 无控制台时 stdout 被重定向到
        # 会话日志，会让同一行以 jmcomic 原始格式再写一遍。这里改为只走本程序的 handler。
        for existing in list(logger.handlers):
            if (isinstance(existing, logging.StreamHandler)
                    and not isinstance(existing, logging.FileHandler)):
                logger.removeHandler(existing)
                try:
                    existing.close()
                except Exception:  # noqa: BLE001
                    pass
        logger.propagate = False
        if not any(isinstance(item, _JmNoiseFilter) for item in logger.filters):
            # 挂在 logger 上而不是单个 handler 上：任务日志、界面事件也走同一份截断后的文本。
            # drop_images=False：图片记录必须继续传给 _JmLogHandler 做进度计数。
            logger.addFilter(_JmNoiseFilter(drop_images=False))

        handler = _JmLogHandler(self)
        handler.setLevel(logging.INFO)
        logger.addHandler(handler)
        if logger.level == logging.NOTSET or logger.level > logging.INFO:
            logger.setLevel(logging.INFO)

        # jmcomic 的日志也写入本次会话日志，方便离线排查
        for file_handler in logging.getLogger("jmhud").handlers:
            if (getattr(file_handler, "_jmhud_handler", False)
                    and isinstance(file_handler, logging.FileHandler)
                    and file_handler not in logger.handlers):
                if not any(isinstance(f, _JmNoiseFilter) for f in file_handler.filters):
                    file_handler.addFilter(_JmNoiseFilter())
                logger.addHandler(file_handler)

        hud_handler = _HudLogHandler(self)
        hud_handler.setLevel(logging.DEBUG)
        hud_logger = logging.getLogger("jmhud")
        if not any(getattr(existing, "_jmhud_bus", False) for existing in hud_logger.handlers):
            hud_handler._jmhud_bus = True
            hud_logger.addHandler(hud_handler)

    def on_jm_log(self, topic, msg, level):
        if topic not in ("image.before", "image.after"):
            ui_level = level
            if topic in ("req.retry", "req.error", "api.update_domain.error") and level == "info":
                ui_level = "warning"
            self.events.push("log", level=ui_level, text=msg, topic=topic, source="jmcomic")
        task = self.task
        if not task or task.state != "running":
            return
        task.write_log(level, msg)
        if topic == "album.before":
            album = re.search(r"本子获取成功: \[(\d+)\]", msg)
            if album:
                task.albums_seen.add(album.group(1))
            chapters = re.search(r"章节数: \[(\d+)\]", msg)
            if chapters:
                task.chapters_total += int(chapters.group(1))
            pages = re.search(r"总页数: \[(\d+)\]", msg)
            if pages:
                # 专辑详情里的“总页数”就是整本图片数，逐章节的“图片数为”是它的拆分，
                # 两者都累加会让分母翻倍（曾出现 944 = 472×2 的假总数）。
                task.total += int(pages.group(1))
        elif topic == "photo.before":
            match = re.search(r"图片数为\[(\d+)\]", msg)
            if match:
                count = int(match.group(1))
                photo = re.search(r"开始下载章节: (\d+)", msg)
                album = re.search(r"\((\d+)\[", msg)
                album_id = album.group(1) if album else ""
                photo_id = photo.group(1) if photo else ""
                known_album = bool(album_id) and album_id in task.albums_seen
                known_photo = bool(photo_id) and photo_id in task.photos_seen
                if not known_album and not known_photo:
                    # 只下章节（没有专辑详情）时，用章节图片数兜底当总量。
                    task.total += count
                    if photo_id:
                        task.photos_seen.add(photo_id)
                task.photo_total = count
                task.photo_done = 0
                task.photo_closed = False
        elif topic == "photo.after":
            task.chapters_done += 1
            task.photo_done = max(task.photo_done, task.photo_total)
            task.photo_closed = True
        elif topic == "image.after":
            task.done += 1
            task.photo_done += 1
        elif topic == "image.failed":
            task.failed += 1
            task.done += 1
            task.photo_done += 1
        else:
            return
        self.events.push("task", task=task.snapshot())


class _JmNoiseFilter(logging.Filter):
    """会话日志去噪：逐张图片的 INFO 只写任务日志，不写会话日志；重试/域名错误升为 WARNING。

    注意：这个过滤器不能挂在 logger 上丢弃 image.* 记录。挂在 logger 上时
    ``Logger.filter()`` 返回 False 会让记录连 ``_JmLogHandler`` 都收不到，
    进度计数就永远停在 0（曾经的现象是下载几乎所有图片却显示 7/944）。
    """

    MAX_MESSAGE = 400

    def __init__(self, name="", drop_images=True):
        super().__init__(name)
        self.drop_images = drop_images

    def filter(self, record):
        topic = getattr(record, "topic", "")
        if self.drop_images and topic in ("image.before", "image.after"):
            return False
        if topic in ("req.retry", "req.error", "api.update_domain.error"):
            if record.levelno == logging.INFO:
                record.levelno = logging.WARNING
                record.levelname = "WARNING"
        if record.name == "jmcomic":
            # 重试日志会整段打印请求参数（UA/headers），单条能到 1KB+，会话日志里截断。
            try:
                text = record.getMessage()
            except Exception:  # noqa: BLE001
                return True
            if len(text) > self.MAX_MESSAGE:
                record.msg = text[:self.MAX_MESSAGE] + " …（超长已截断）"
                record.args = ()
        return True


class _JmLogHandler(logging.Handler):
    def __init__(self, app):
        super().__init__()
        self.app = app

    def emit(self, record):
        try:
            self.app.on_jm_log(
                getattr(record, "topic", ""),
                record.getMessage(),
                record.levelname.lower(),
            )
        except Exception:  # noqa: BLE001
            pass


class _HudLogHandler(logging.Handler):
    """把 jmhud 自己的日志推到界面。"""

    def __init__(self, app):
        super().__init__()
        self.app = app

    def emit(self, record):
        try:
            text = record.getMessage()
            if record.exc_info:
                text += "\n" + logging.Formatter().formatException(record.exc_info)
            source = "http" if record.name.endswith(".http") else "hud"
            self.app.events.push(
                "log", level=record.levelname.lower(), text=text, source=source)
        except Exception:  # noqa: BLE001
            pass


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


class _Args:
    probe = None
    option = None


def hashlib_key(text):
    import hashlib
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def _quote(text):
    from urllib.parse import quote
    return quote(str(text), safe="")
