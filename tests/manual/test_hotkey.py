# -*- coding: utf-8 -*-
"""老板键：组合键规范化 / 解析 / 注册占用 / 注销。只在 Windows 上真正注册。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from hud import hotkey  # noqa: E402

IS_WINDOWS = sys.platform == "win32"
# 测试用冷门组合，避免和常用软件冲突
TEST_SPEC = "ctrl+alt+shift+f10"


class NormalizeTest(unittest.TestCase):
    def test_canonical_order(self):
        self.assertEqual(hotkey.normalize("Ctrl+Shift+B"), "ctrl+shift+b")
        self.assertEqual(hotkey.normalize("shift+ctrl+b"), "ctrl+shift+b")
        self.assertEqual(hotkey.normalize("win+alt+f1"), "alt+win+f1")
        self.assertEqual(hotkey.normalize("cmd+shift+k"), "shift+win+k")
        self.assertEqual(hotkey.normalize("Ctrl + Alt + Space"), "ctrl+alt+space")

    def test_empty_means_disabled(self):
        self.assertEqual(hotkey.normalize(""), "")
        self.assertEqual(hotkey.normalize("   "), "")
        self.assertEqual(hotkey.normalize(None), "")

    def test_rejects_bad_specs(self):
        for bad in ("b", "ctrl", "ctrl+shift", "ctrl+shift+ab",
                    "ctrl+shift+unknownkey"):
            with self.assertRaises(ValueError):
                hotkey.normalize(bad)

    def test_parse(self):
        mods, vk = hotkey.parse("ctrl+alt+shift+f10")
        self.assertEqual(vk, 0x79)
        self.assertEqual(mods, hotkey.MOD_CONTROL | hotkey.MOD_ALT | hotkey.MOD_SHIFT)
        with self.assertRaises(ValueError):
            hotkey.parse("")


@unittest.skipUnless(IS_WINDOWS, "老板键只在 Windows 上注册")
class ManagerTest(unittest.TestCase):
    def setUp(self):
        self.managers = []

    def tearDown(self):
        for manager in self.managers:
            manager.stop()

    def manager(self):
        manager = hotkey.BossKeyManager(lambda: None)
        self.managers.append(manager)
        return manager

    def test_register_and_release(self):
        first = self.manager()
        self.assertEqual(first.apply(TEST_SPEC), TEST_SPEC)
        # 同一个组合键不能注册两遍
        second = self.manager()
        with self.assertRaises(hotkey.HotkeyError):
            second.apply(TEST_SPEC)
        first.stop()
        # 释放后可以重新注册
        self.assertEqual(first.apply(TEST_SPEC), TEST_SPEC)

    def test_recall_via_global_hotkey(self):
        """真按一次键：把 WM_HOTKEY 直接投递给消息循环线程，回调必须触发。"""
        hits = []
        manager = hotkey.BossKeyManager(lambda: hits.append(1))
        self.managers.append(manager)
        manager.apply(TEST_SPEC)
        import ctypes
        user32 = ctypes.windll.user32
        user32.PostThreadMessageW(manager._thread_id, hotkey.WM_HOTKEY, 1, 0)
        import time
        deadline = time.time() + 3
        while not hits and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual(hits, [1])

    def test_disable(self):
        manager = self.manager()
        manager.apply(TEST_SPEC)
        self.assertEqual(manager.apply(""), "")
        self.assertEqual(manager.spec, "")


if __name__ == "__main__":
    unittest.main()
