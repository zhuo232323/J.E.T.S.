"""补回缺失页面：只下载本地没有的图片，已存在的（任意后缀）一律跳过。

设计要点：
- 目录以「库里实际存在的那个目录」为准，不用 option.yml 的规则重新推算，避免
  历史命名（`[JM123]`、中文标题）与新规则（`标题 [JM123]`）不一致时下到别处去。
- 判断「已下载」按文件名主干比较，忽略后缀：早期下载是 .webp，现在是 .jpg，
  同一页不应重复下载。
"""

from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from jmcomic.common import fix_windir_name

IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp", ".gif")

# 准则：一次别爬太多。修复也是下载，超过单任务上限时由 core 平均拆成多个任务。
MAX_ALBUMS = 5
# 单次提交的总量上限（超出由 core 拆任务；这里只挡住离谱的请求）。
MAX_SUBMIT = 200
DEFAULT_WORKERS = 3


class RepairError(ValueError):
    """参数不合法，接口按 HTTP 400 返回。"""


class _Cancelled(Exception):
    """用户取消时用来中断单个下载任务。"""


def parse_rels(value):
    """校验界面传来的 rel 列表。"""
    if isinstance(value, str):
        items = [value]
    elif isinstance(value, (list, tuple)):
        items = [str(item) for item in value]
    else:
        raise RepairError("参数 rels 必须是字符串数组")

    cleaned = []
    seen = set()
    for item in items:
        rel = str(item or "").strip().strip("/\\")
        if not rel or rel in seen:
            continue
        if rel.startswith("..") or "/../" in rel.replace("\\", "/"):
            raise RepairError("目录名不合法：%s" % rel)
        seen.add(rel)
        cleaned.append(rel)
    if not cleaned:
        raise RepairError("请先在库里选择要修复的本子")
    if len(cleaned) > MAX_SUBMIT:
        raise RepairError("一次最多修复 %d 本；超出的部分请分批处理" % MAX_SUBMIT)
    return cleaned


def existing_variant(path):
    """同一页是否已有文件（后缀可能不同）。返回已存在的路径或 None。"""
    path = Path(path)
    if path.is_file() and path.stat().st_size > 0:
        return path
    parent = path.parent
    if not parent.is_dir():
        return None
    stem = path.stem
    try:
        for child in parent.iterdir():
            if not child.is_file() or child.stem != stem:
                continue
            if child.suffix.lower() in IMAGE_SUFFIXES and child.stat().st_size > 0:
                return child
    except OSError:
        return None
    return None


def _image_filepath(option, image):
    """纯计算图片路径，不触发 jmcomic 的隐式建目录副作用。

    `JmOption.decide_image_filepath()` 内部走 `decide_image_save_dir(photo)`，
    默认 `ensure_exists=True`，会在纯计算阶段把标准目录建出来。修复时目录
    以库里真实目录为准，这些标准目录最终没有图片，只会留下同名空壳，所以
    这里显式传 `ensure_exists=False`，自己拼文件名。
    """
    save_dir_of = getattr(option, "decide_image_save_dir", None)
    if save_dir_of is None:
        return Path(option.decide_image_filepath(image))
    try:
        save_dir = save_dir_of(image.from_photo, ensure_exists=False)
    except TypeError:
        # 旧签名没有 ensure_exists 参数，退回原入口，路径结果仍然正确。
        return Path(option.decide_image_filepath(image))
    suffix = option.decide_image_suffix(image)
    filename = fix_windir_name(option.decide_image_filename(image)) + suffix
    return Path(os.path.join(save_dir, filename))


def image_target(option, image, album, album_dir):
    """把 jmcomic 算出的路径「重定基」到库里真实的目录上。

    例：option 规则算出 `downloads/标题 [JM1]/第01话/00003.jpg`，
    实际目录是 `downloads/[JM1]`，则返回 `downloads/[JM1]/第01话/00003.jpg`。
    路径计算本身不会创建标准目录；只有真正下载缺页时才创建目标父目录。
    """
    full = _image_filepath(option, image)
    try:
        computed_root = Path(option.dir_rule.decide_album_root_dir(album))
        rel = full.parent.relative_to(computed_root)
    except (ValueError, OSError, AttributeError):
        return full
    base = Path(album_dir)
    if rel.parts:
        base = base.joinpath(*rel.parts)
    return base / full.name


def plan(album, option, album_dir, client=None):
    """列出这个本子里「本地没有」的页面。

    album 详情接口只回章节列表，不包含每章的图片列表（`page_arr` 为 None），
    所以需要时按章节再取一次 photo 详情；传了 client 才会补取。
    """
    missing = []
    total = 0
    known = set()
    for photo in album:
        if getattr(photo, "page_arr", None) is None and client is not None:
            photo = client.get_photo_detail(photo.photo_id)
        if getattr(photo, "page_arr", None) is None:
            continue
        for image in photo:
            total += 1
            target = image_target(option, image, album, album_dir)
            if existing_variant(target) is not None:
                continue
            if str(target) in known:
                continue
            known.add(str(target))
            missing.append({"image": image, "path": target})
    return {"total": total, "missing": missing}


def download_missing(client, option, entries, cancelled=None, on_progress=None,
                     workers=DEFAULT_WORKERS):
    """并发下载缺失页面，返回 (done, failed)。"""
    cancelled = cancelled or (lambda: False)
    done = [0]
    failed = []
    lock = threading.Lock()
    total = len(entries)

    def report():
        if on_progress is not None:
            try:
                on_progress(done[0], total, len(failed))
            except Exception:  # noqa: BLE001
                pass

    def one(entry):
        if cancelled():
            raise _Cancelled()
        target = Path(entry["path"])
        target.parent.mkdir(parents=True, exist_ok=True)
        client.download_by_image_detail(
            entry["image"], str(target),
            decode_image=bool(option.download.image.decode))
        if target.is_file() and target.stat().st_size > 0:
            return None
        return "%s（下载后文件为空）" % target.name

    if not entries:
        return 0, []

    with ThreadPoolExecutor(max_workers=max(1, min(int(workers or 1), total))) as pool:
        future_map = {pool.submit(one, entry): entry for entry in entries}
        for future in as_completed(future_map):
            entry = future_map[future]
            try:
                error = future.result()
            except _Cancelled:
                continue
            except Exception as exc:  # noqa: BLE001
                error = str(exc) or exc.__class__.__name__
            with lock:
                if error is None:
                    done[0] += 1
                else:
                    failed.append({"path": str(entry["path"]), "error": error})
            report()
    return done[0], failed
