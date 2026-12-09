# -*- coding: utf-8 -*-
"""界面接线：设置页老板键录入 + 库页「整理文件树」入口（静态检查）。"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HTML = (ROOT / "hud" / "web" / "index.html").read_text(encoding="utf-8")
APP = (ROOT / "hud" / "web" / "app.js").read_text(encoding="utf-8")


def section(text, section_id):
    marker = re.search(r'<section[^>]*id="%s"' % re.escape(section_id), text)
    assert marker, "找不到 #%s" % section_id
    end = text.index("</section>", marker.start())
    return text[marker.start():end]


library = section(HTML, "tab-library")
settings = section(HTML, "tab-settings")

# 库页入口：在库页的修复条里，不在下载页
assert 'id="btnTreeOrganize"' in library, "整理文件树入口应在本地库页"
assert 'id="btnTreeOrganize"' not in section(HTML, "tab-download"), "下载页不该有整理入口"

# 设置页：老板键输入框 + 恢复默认
assert 'id="setBossKey"' in settings, "设置页应有老板键输入框"
assert 'id="btnBossKeyDefault"' in settings, "设置页应有恢复默认按钮"
assert 'id="setBossKey"' not in library, "老板键属于设置页"

# 前端逻辑
for needle in (
    "function bossKeySpec(",
    "function bindBossKeyInput(",
    "function openTreeOrganizeModal(",
    "function runTreeOrganize(",
    "function organizePlanHtml(",
    "boss_key: ($('#setBossKey')",
    "api('/api/library/tree-organize-scan')",
    "api('/api/library/tree-organize', {})",
):
    assert needle in APP, "app.js 缺少：%s" % needle

# 老板键录入不能允许纯单键（后端也会拒绝）
assert "if (!parts.length) return '';" in APP, "bossKeySpec 应要求修饰键"

# 绑定与保存
assert "$('#btnTreeOrganize').addEventListener('click', openTreeOrganizeModal);" in APP, \
    "btnTreeOrganize 的点击绑定丢了"
assert "bindBossKeyInput();" in APP, "设置页老板键录入没有绑定"
print("TREE ORGANIZE UI OK")
