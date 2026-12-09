"""补回缺失页面：只下载本地没有的图片，已存在的（任意后缀）一律跳过。

设计要点：
- 目录以「库里实际存在的那个目录」为准，不用 option.yml 的规则重新推算，避免
  历史命名（`[JM123]`、中文标题）与新规则（`标题 [JM123]`）不一致时下到别处去。
- 判断「已下载」按文件名主干比较，忽略后缀：早期下载是 .webp，现在是 .jpg，
  同一页不应重复下载。
"""

from __future__ import annotations

import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from jmcomic.common import fix_windir_name

IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp", ".gif")
# 大文件缺尾巴（例如被别的工具截断）仍当可用，避免每次都重下；小文件必须结构完整。
TRUSTED_BYTES = 64 * 1024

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
        parts = [part for part in rel.replace("\\", "/").split("/")
                 if part not in ("", ".")]
        if rel.startswith("..") or any(part == ".." for part in parts):
            raise RepairError("目录名不合法：%s" % rel)
        seen.add(rel)
        cleaned.append(rel)
    if not cleaned:
        raise RepairError("请先在库里选择要修复的本子")
    if len(cleaned) > MAX_SUBMIT:
        raise RepairError("一次最多修复 %d 本；超出的部分请分批处理" % MAX_SUBMIT)
    return cleaned


def is_usable_image(path):
    """这个文件看起来是一张完整的图片吗？

    只看「存在且大于 0 字节」会把中断写入的半截文件当成已下载，之后永远不再补，
    用户库里就留下一页打不开的图。这里顺带校验图片头与结尾标记。
    体积很大（≥ TRUSTED_BYTES）但缺结尾标记的仍算可用，避免误伤被工具改写的文件。
    """
    path = Path(path)
    try:
        size = path.stat().st_size
        if size <= 0 or not path.is_file():
            return False
        with path.open("rb") as handle:
            head = handle.read(16)
            if size > len(head):
                handle.seek(max(0, size - 16))
                tail = handle.read(16)
            else:
                tail = head
    except OSError:
        return False

    if head.startswith(b"\xff\xd8\xff"):
        if tail.endswith(b"\xff\xd9"):
            return True
    elif head.startswith(b"\x89PNG\r\n\x1a\n"):
        if b"IEND" in tail:
            return True
    elif head[:6] in (b"GIF87a", b"GIF89a"):
        if tail.endswith(b"\x3b"):
            return True
    elif len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        if int.from_bytes(head[4:8], "little") + 8 <= size:
            return True
    elif head.startswith(b"BM") and size >= 54:
        return True
    else:
        return False
    return size >= TRUSTED_BYTES


def existing_variant(path):
    """同一页是否已有完整文件（后缀可能不同）。返回已存在的路径或 None。"""
    path = Path(path)
    if is_usable_image(path):
        return path
    parent = path.parent
    if not parent.is_dir():
        return None
    stem = path.stem
    try:
        for child in parent.iterdir():
            if not child.is_file() or child.stem != stem:
                continue
            if child.suffix.lower() in IMAGE_SUFFIXES and is_usable_image(child):
                return child
    except OSError:
        return None
    return None


def _dir_has_images(path):
    """目录里是否直接放着图片（不看子目录）。"""
    try:
        for child in Path(path).iterdir():
            if child.is_file() and child.suffix.lower() in IMAGE_SUFFIXES:
                return True
    except OSError:
        return False
    return False


def album_layout(base):
    """磁盘上这个本子当前的目录形态。

    - flat：图片直接铺在本子根目录（HUD 里绝大多数本子都是这样）
    - chaptered：图片都在章节目录里
    - mixed：根目录和章节目录里都有图片
    - empty：还没有图片
    """
    base = Path(base)
    root_images = 0
    chapter_dirs = 0
    try:
        entries = list(base.iterdir())
    except OSError:
        return "empty"
    for entry in entries:
        if entry.is_dir():
            if _dir_has_images(entry):
                chapter_dirs += 1
        elif entry.is_file() and entry.suffix.lower() in IMAGE_SUFFIXES:
            root_images += 1
    if root_images and chapter_dirs:
        return "mixed"
    if root_images:
        return "flat"
    if chapter_dirs:
        return "chaptered"
    return "empty"


def _prune_empty_dirs(start, stop):
    """下载失败后，把为它新建出来的空目录收掉，别在树里留下空壳。"""
    cur = Path(start)
    stop = Path(stop)
    while cur != stop and stop in cur.parents:
        try:
            cur.rmdir()
        except OSError:
            return
        cur = cur.parent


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


def _relative_parts(option, full, album):
    """图片路径相对「规则算出的本子根目录」的层级（章节名等）；失败返回 None。"""
    try:
        computed_root = Path(option.dir_rule.decide_album_root_dir(album))
        return full.parent.relative_to(computed_root).parts
    except (ValueError, OSError, AttributeError):
        return None


def _target_path(option, image, album, album_dir, chapter_name=None):
    """重定基到库里真实目录；chapter_name 用于把章节目录名换成磁盘上已存在的那个。"""
    full = _image_filepath(option, image)
    parts = _relative_parts(option, full, album)
    if parts is None:
        return full
    if chapter_name is not None and parts:
        parts = tuple(parts[:-1]) + (chapter_name,)
    base = Path(album_dir)
    if parts:
        base = base.joinpath(*parts)
    return base / full.name


def image_target(option, image, album, album_dir):
    """把 jmcomic 算出的路径「重定基」到库里真实的目录上。

    例：option 规则算出 `downloads/标题 [JM1]/第01话/00003.jpg`，
    实际目录是 `downloads/[JM1]`，则返回 `downloads/[JM1]/第01话/00003.jpg`。
    路径计算本身不会创建标准目录；只有真正下载缺页时才创建目标父目录。
    """
    return _target_path(option, image, album, album_dir)


def _fold(name):
    """归一化后的目录名，用来和磁盘上已有的章节目录比对。"""
    return fix_windir_name(str(name)).strip().casefold()


def _leading_number(name):
    """目录名里的第一个数字（`第01話` → 1），站点改标题时靠它认章节。"""
    found = re.search(r"(\d+)", str(name))
    return int(found.group(1)) if found else None


def _align_chapter_dir(parent, live_name):
    """章节目录向磁盘现状对齐。

    章节目录名是按「当前接口数据」重算的，磁盘上却是「下载当时」算出来的。
    站点改过标题（`第01話`→`第1話`）或增删过章节时，直接按新名字重定基会把
    整章下到新目录里 —— 旧文件还在，库里图片数虚高。这里先找磁盘上已有的同章目录：
    同名、归一化同名（只差 Windows 非法字符）或序号相同的那一个。
    """
    if not live_name:
        return live_name
    parent = Path(parent)
    try:
        if not parent.is_dir():
            return live_name
        names = sorted(entry.name for entry in parent.iterdir() if entry.is_dir())
    except OSError:
        return live_name
    if not names:
        return live_name
    if live_name in names:
        return live_name
    folded = _fold(live_name)
    for name in names:
        if _fold(name) == folded:
            return name
    number = _leading_number(live_name)
    if number is not None:
        matched = [name for name in names if _leading_number(name) == number]
        if len(matched) == 1:
            return matched[0]
    return live_name


def prioritize(needs, failure_ids):
    """一键修复的排序：上次下载失败过的本子优先，其次按缺页数从多到少。

    needs 是 [{"rel", "id", "local", "remote", "missing"}]；
    只返回新列表，不修改原对象。
    """
    failed = {str(value) for value in (failure_ids or ())}
    return sorted(
        needs,
        key=lambda row: (0 if str(row.get("id") or "") in failed else 1,
                         -int(row.get("missing") or 0),
                         str(row.get("id") or "")),
    )


def plan(album, option, album_dir, client=None):
    """列出这个本子里「本地没有」的页面。

    album 详情接口只回章节列表，不包含每章的图片列表（`page_arr` 为 None），
    所以需要时按章节再取一次 photo 详情；传了 client 才会补取。

    返回 `{"total", "missing", "conflicts"}`：`conflicts` 是「两个不同的页算出了
    同一个目标路径」的位置 —— 以前这种页会被静默丢掉，任务还报成功，用户永远
    修不好；现在会明确报出来（章节重名的已尽量加车号/序号避免冲突）。
    """
    base = Path(album_dir)
    layout = album_layout(base)
    photos = []
    for photo in album:
        if getattr(photo, "page_arr", None) is None and client is not None:
            photo = client.get_photo_detail(photo.photo_id)
        if getattr(photo, "page_arr", None) is None:
            continue
        photos.append(photo)

    chapters = []
    claimed = {}
    for index, photo in enumerate(photos):
        images = list(photo)
        if not images:
            continue
        full = _image_filepath(option, images[0])
        parts = _relative_parts(option, full, album)
        live_name = parts[-1] if parts else None
        parent = base.joinpath(*parts[:-1]) if parts else base
        name = _align_chapter_dir(parent, live_name) if live_name else None
        # 库里是「平铺」形态（图片直接在本子根目录）时，缺页也平铺回去。
        # 以前这里一律按 dir_rule 建章节目录，修一次缺页就在本子目录里多出
        # 一层和根目录图片重复的章节目录，图片数虚高、阅读器还只读到其中一份。
        # 只有章节目录已经存在（mixed/chaptered）时才继续往章节目录里补。
        flat = layout in ("flat", "mixed") and not _dir_has_images(
            base.joinpath(*parts) if parts else base)
        if flat:
            name = None
            targets = [base / _image_filepath(option, image).name for image in images]
        else:
            targets = [_target_path(option, image, album, base, name) for image in images]
        if name and any(str(target) in claimed for target in targets):
            # 两话目录名归一化后相同：给后来者加上车号（或序号），否则会静默丢页
            token = str(getattr(photo, "photo_id", "") or (index + 1))
            name = "%s-%s" % (name, token)
            targets = [_target_path(option, image, album, base, name) for image in images]
        for target in targets:
            claimed.setdefault(str(target), []).append(photo)
        chapters.append((images, targets))

    missing = []
    conflicts = {}
    total = 0
    for images, targets in chapters:
        for image, target in zip(images, targets):
            total += 1
            key = str(target)
            owners = claimed.get(key) or []
            if len(owners) > 1:
                entry = conflicts.get(key)
                if entry is None:
                    entry = {"path": key, "pages": 0,
                             "photos": sorted({str(getattr(owner, "photo_id", "") or "?")
                                               for owner in owners})}
                    conflicts[key] = entry
                entry["pages"] += 1
                continue
            if existing_variant(target) is not None:
                continue
            missing.append({"image": image, "path": target, "album_dir": str(base)})
    if conflicts:
        blocked = set(conflicts)
        missing = [item for item in missing if str(item["path"]) not in blocked]
    return {"total": total, "missing": missing, "conflicts": list(conflicts.values())}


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
        album_dir = Path(entry.get("album_dir") or target.parent)
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            client.download_by_image_detail(
                entry["image"], str(target),
                decode_image=bool(option.download.image.decode))
        except Exception:
            # 失败时把为这一页新建的空目录收掉，别在本子目录里留空壳。
            _prune_empty_dirs(target.parent, album_dir)
            raise
        if is_usable_image(target):
            return None
        _prune_empty_dirs(target.parent, album_dir)
        return "%s（下载后不是有效图片，可能写入中断）" % target.name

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
