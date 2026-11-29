# -*- coding: utf-8 -*-
"""JM 主流 TAG 词表与归一化工具。

站点没有“列出全部 TAG”的接口（jmcomic 只能按 tag 搜索），所以这里内置一份
按分类整理的常用词表：给前端做 TAG 分类面板、搜索建议，也把「純愛 / 纯爱 /
纯 爱」这类写法归一到同一个 TAG。

词表以站点返回的简体写法为准（2024-2026 年站内常见 TAG），`normalize()` 会先
做全半角/分隔符归一，再用 zhconv 转简体，所以繁体输入和站点偶发的繁体标签也能
对上。分类顺序即面板展示顺序。
"""
import re
import unicodedata

# 有序分类：面板按这个顺序展示；同一个 TAG 只保留第一次出现的分类。
CATEGORIES = (
    ("类型", (
        "纯爱", "NTR", "后宫", "百合", "耽美", "扶他", "乱伦", "师生", "校园",
        "职场", "异世界", "奇幻", "科幻", "悬疑", "恐怖", "搞笑", "日常",
        "治愈", "复仇", "宗教", "战争", "历史", "网游", "剧情向", "恋爱",
        "青春", "短篇", "长篇", "单行本", "同人", "原创", "男性向", "女性向",
        "透视", "鬼畜",
    )),
    ("属性", (
        "巨乳", "爆乳", "超乳", "贫乳", "童颜巨乳", "大乳晕", "黑乳头",
        "乳头凹陷", "巨尻", "大屁股", "丰满", "多毛", "黑肉", "白毛",
        "长髮", "双马尾", "马尾", "短发", "眼镜", "眼罩", "遮眼", "雀斑",
        "无口", "病娇", "痴女", "辣妹", "御姐", "萝莉", "正太", "熟女",
        "人妻", "寡妇", "孕妇", "西瓜肚", "妊娠", "出产", "乳汁", "阿黑颜",
        "兽耳", "猫耳", "猫娘", "狐娘", "狐女", "犬娘", "兽娘", "妖精",
        "精灵", "魅魔", "女恶魔", "恶魔女孩", "天使", "吸血鬼", "怪物女孩",
        "奶牛娘", "机娘", "尾巴", "毛绒绒", "长身", "小柄", "美少女",
        "美人", "金发", "银发", "黑长直", "三白眼", "眼镜娘", "出汗",
        "天然", "同学", "同班同学", "猫女", "修女", "处女", "巨茎", "胃部突起",
    )),
    ("服装", (
        "制服", "水手服", "校服", "泳装", "校园泳装", "死库水", "体操服",
        "和服", "浴衣", "女仆装", "紧身衣", "连体衣", "连身袜", "丝袜",
        "黑丝", "白丝", "过膝袜", "连裤袜", "裤袜", "长筒袜", "吊带袜",
        "高跟鞋", "手套", "项圈", "婚纱", "内衣", "乳贴", "运动服",
        "西装", "旗袍", "兔女郎", "护士服", "啦啦队", "比基尼",
        "灯笼裤", "布鲁玛", "金属盔甲", "修女服", "巫女服", "角色扮演",
        "睡衣", "帽子", "围裙", "女仆", "乳牛装",
    )),
    ("行为", (
        "中出", "口交", "乳交", "足交", "股交", "肛交", "调教", "凌辱",
        "监禁", "催眠", "洗脑", "精神控制", "时间停止", "露出", "野外露出",
        "偷拍", "3P", "多P", "群交", "乱交", "触手", "兽交", "自慰",
        "手淫", "自摸", "潮吹", "颜射", "捆绑", "束缚", "鞭打", "SM",
        "榨精", "榨乳", "轮奸", "放尿", "放屁", "射精", "手交", "深喉",
        "双重插入", "双穴", "异物插入", "身体改造", "药物", "接吻",
        "亲吻", "破处", "初体验", "出轨", "偷情", "情侣", "母女丼",
        "近亲相奸", "着衣乳交", "素股", "夹腿", "痴汉", "淫语", "见本",
        "按摩", "女性支配", "性玩具", "性转换", "双性恋", "怀孕",
        "多重口交", "舔阴", "舔脚", "假阳具", "高潮", "受孕", "堕胎", "纯乳交",
    )),
    ("场景", (
        "温泉", "电车", "厕所", "教室", "办公室", "医院", "病院", "野外",
        "车震", "车内", "床上", "卧室", "浴室", "厨房", "天台", "图书馆",
        "泳池", "海边", "海滩", "网咖", "更衣室", "健身房", "居酒屋",
        "神社", "城堡", "监狱", "地下室", "学校", "公园", "电梯", "楼梯",
        "露营", "旅行",
    )),
    ("作品", (
        "东方Project", "Fate", "偶像大师", "舰队Collection", "赛马娘",
        "原神", "蔚蓝档案", "碧蓝航线", "明日方舟", "崩坏", "崩坏星穹铁道",
        "绝区零", "鸣潮", "少女前线", "无限暖暖", "尼尔", "最终幻想",
        "恶灵古堡", "魔物猎人", "刀剑神域", "鬼灭之刃", "咒术回战",
        "孤独摇滚", "Lycoris Recoil", "我的英雄学院", "排球少年", "龙珠",
        "火影忍者", "海贼王", "宝可梦", "Misty", "Isle", "hololive", "VTuber", "PIXIV",
    )),
    ("版本/状态", (
        "中文", "汉化", "繁体中文", "日文", "日本語", "英文", "English",
        "한국어", "无修正", "有修正", "全彩", "黑白", "完结", "连载中",
        "CG集", "CG", "游戏CG", "AI绘图", "DL版", "画集", "动画",
        "有声", "高清", "合集", "禁漫汉化组", "禁漫书库", "全彩中文",
    )),
    ("活动", (
        "C101", "C102", "C103", "C104", "C105", "C106", "C107", "C108",
        "C109", "C110", "例大祭", "ComicMarket", "冬Comi", "夏Comi",
        "情人节", "万圣节", "圣诞节",
    )),
)

# 常见异写/别称 → 词表里的规范写法（归一化后仍对不上时才会用到）。
ALIASES = {
    "无码": "无修正",
    "無碼": "无修正",
    "有码": "有修正",
    "内射": "中出",
    "內射": "中出",
    "中出し": "中出",
    "ntr": "NTR",
    "ntl": "NTR",
    "3p": "3P",
    "sm": "SM",
    "ol": "OL",
    "口活": "口交",
    "足交足": "足交",
    "人妻・熟女": "人妻",
    "制服少女": "制服",
    "水手服少女": "水手服",
    "魔法少女": "魔法少女",
    "魔法少女もの": "魔法少女",
    "中文漢化": "汉化",
    "AI生成": "AI绘图",
    "AI绘画": "AI绘图",
    "Decensored": "无修正",
    "Uncensored": "无修正",
    "イラスト": "画集",
    "同人志": "同人",
    "honkai star rail": "崩坏星穹铁道",
    "full color": "全彩",
    "big breasts": "巨乳",
    "hairy": "多毛",
    "mosaic": "有修正",
    "censorship": "有修正",
    "nakadashi": "中出",
    "x-ray": "透视",
    "女僕": "女仆",
    "同人誌": "同人",
}


def _to_hans(text):
    """繁体转简体；zhconv 不可用时原样返回，不影响其它功能。"""
    try:
        from zhconv import convert  # 本地装得好就用，装不上也能跑
    except Exception:  # noqa: BLE001
        return text
    try:
        return convert(text, "zh-hans")
    except Exception:  # noqa: BLE001
        return text


_NORM_CACHE = {}


def normalize(tag):
    """把 TAG 归一化成匹配用的 key：全半角统一、去空白/分隔符、转小写、转简体。"""
    raw = str(tag or "").strip()
    if not raw:
        return ""
    cached = _NORM_CACHE.get(raw)
    if cached is not None:
        return cached
    text = unicodedata.normalize("NFKC", raw)
    text = re.sub(r"[\s\u3000·・/／、,，;；:：|]+", "", text)
    text = text.lower()
    text = _to_hans(text)
    _NORM_CACHE[raw] = text
    return text


def _build_index():
    index = {}
    for category, names in CATEGORIES:
        for name in names:
            key = normalize(name)
            if key and key not in index:
                index[key] = name
    for alias, target in ALIASES.items():
        key = normalize(alias)
        if key and key not in index:
            index[key] = target
    return index


INDEX = _build_index()
_CATEGORY_OF = {}
for _category, _names in CATEGORIES:
    for _name in _names:
        _CATEGORY_OF.setdefault(normalize(_name), _category)


def display(tag):
    """返回词表里的规范写法；不在词表里就原样返回。"""
    return INDEX.get(normalize(tag), str(tag or "").strip())


def known(tag):
    return normalize(tag) in INDEX


def category_of(tag):
    return _CATEGORY_OF.get(normalize(tag), "")


def canonical_key(tag):
    """别名也映射到规范 TAG 的 key，用于合并计数。"""
    return normalize(display(tag))


def catalog():
    """给前端的分类词表：[{name, tags: [规范写法…]}]。"""
    return [{"name": category, "tags": list(names)} for category, names in CATEGORIES]


def all_tags():
    return [name for _, names in CATEGORIES for name in names]


# 快捷 chips 用的高频 TAG：JM 站内最常见、也最能代表分类方向的一批。
POPULAR = (
    "纯爱", "NTR", "调教", "触手", "巨乳", "贫乳", "熟女", "人妻",
    "制服", "女仆装", "黑丝", "眼镜", "中出", "无修正", "汉化",
    "全彩", "同人", "单行本",
)


def suggest(query, extra=None, limit=12):
    """TAG 输入建议：前缀命中优先，其次子串命中，最后是库里已有的 TAG。"""
    try:
        limit = max(1, min(int(limit or 12), 200))
    except (TypeError, ValueError):
        limit = 12
    query = str(query or "").strip()
    key = normalize(query)
    pool = []
    seen = set()

    def push(name):
        item = display(name)
        norm = normalize(item)
        if not norm or norm in seen:
            return
        seen.add(norm)
        pool.append(item)

    if key:
        for name in all_tags():
            if normalize(name).startswith(key):
                push(name)
        for name in all_tags():
            if key in normalize(name):
                push(name)
        for name in (extra or ()):
            if normalize(name).startswith(key) or key in normalize(name):
                push(name)
    else:
        for name in all_tags():
            push(name)
        for name in (extra or ()):
            push(name)
    return pool[:limit]
