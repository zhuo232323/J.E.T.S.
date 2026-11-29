# -*- coding: utf-8 -*-
"""内置内核库（jmcomic）检查/更新的离线用例。"""
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hud import core_update  # noqa: E402


def _package_dir(base: Path, version: str, extra: str = "") -> Path:
    src = base / "src" / "jmcomic"
    src.mkdir(parents=True, exist_ok=True)
    (src / "__init__.py").write_text("__version__ = '%s'\n" % version, encoding="utf-8")
    (src / "old.py").write_text("# old\n", encoding="utf-8")
    if extra:
        (src / extra).write_text("# keep?\n", encoding="utf-8")
    return src


def _wheel(version: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("jmcomic/__init__.py", "__version__ = '%s'\n" % version)
        archive.writestr("jmcomic/api.py", "# new api\n")
        archive.writestr("jmcomic-{}.dist-info/METADATA".format(version), "Name: jmcomic\n")
    return buffer.getvalue()


def _pypi_json(version: str, url: str) -> bytes:
    return json.dumps({
        "info": {"version": version},
        "releases": {version: [{"filename": "jmcomic-%s-py3-none-any.whl" % version, "url": url}]},
    }).encode("utf-8")


class VersionTests(unittest.TestCase):
    def test_version_key_ordering(self):
        self.assertGreater(core_update.version_key("2.7.12"), core_update.version_key("2.7.9"))
        self.assertGreater(core_update.version_key("3.0.0"), core_update.version_key("2.99.99"))
        self.assertEqual(core_update.version_key("2.7.12"), core_update.version_key("2.7.12"))

    def test_version_key_garbage(self):
        self.assertEqual(core_update.version_key(""), (0,))
        self.assertEqual(core_update.version_key("abc"), (0,))

    def test_local_version_reads_init(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = _package_dir(Path(tmp), "1.2.3")
            self.assertEqual(core_update.local_version(src), "1.2.3")

    def test_local_version_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(core_update.local_version(Path(tmp) / "nope"), "?")


class CheckTests(unittest.TestCase):
    def test_newer_is_detected(self):
        with mock.patch.object(core_update, "resolve_proxy", return_value=""), \
             mock.patch.object(core_update, "local_version", return_value="1.0.0"), \
             mock.patch.object(core_update, "latest", return_value={"version": "1.1.0", "url": "u", "error": ""}):
            info = core_update.check()
        self.assertTrue(info["newer"])
        self.assertEqual(info["latest"], "1.1.0")
        self.assertTrue(info["checked_at"])

    def test_same_version_is_not_newer(self):
        with mock.patch.object(core_update, "resolve_proxy", return_value=""), \
             mock.patch.object(core_update, "local_version", return_value="1.1.0"), \
             mock.patch.object(core_update, "latest", return_value={"version": "1.1.0", "url": "u", "error": ""}):
            self.assertFalse(core_update.check()["newer"])

    def test_lookup_error_is_reported(self):
        with mock.patch.object(core_update, "resolve_proxy", return_value=""), \
             mock.patch.object(core_update, "local_version", return_value="1.0.0"), \
             mock.patch.object(core_update, "latest", return_value={"version": "", "url": "", "error": "boom"}):
            info = core_update.check()
        self.assertFalse(info["newer"])
        self.assertEqual(info["error"], "boom")


class ProxyTests(unittest.TestCase):
    def test_explicit_proxy_wins(self):
        with mock.patch.dict(os.environ, {"JM_UPDATE_PROXY": ""}, clear=False):
            self.assertEqual(core_update.resolve_proxy("http://127.0.0.1:1080"), "http://127.0.0.1:1080")

    def test_env_proxy_used(self):
        with mock.patch.dict(os.environ, {"JM_UPDATE_PROXY": "http://127.0.0.1:1081"}, clear=False), \
             mock.patch.object(core_update, "_proxy_alive", return_value=False):
            self.assertEqual(core_update.resolve_proxy(), "http://127.0.0.1:1081")

    def test_autodetect_local_mihomo(self):
        with mock.patch.dict(os.environ, {"JM_UPDATE_PROXY": ""}, clear=False), \
             mock.patch.object(core_update, "_proxy_alive", return_value=True):
            self.assertEqual(core_update.resolve_proxy(), "http://127.0.0.1:7890")


class ApplyTests(unittest.TestCase):
    def _run(self, tmp: Path, target: str = "1.1.0", current: str = "1.0.0", raw: bytes = None):
        src = _package_dir(tmp, current, extra="extra.py")
        backup = tmp / "backup"
        wheel = raw if raw is not None else _wheel(target)
        json_bytes = _pypi_json(target, "https://example.invalid/jmcomic.whl")

        def fake_get(url, proxy, timeout=40.0):
            return json_bytes if url == core_update.PYPI_JSON else wheel

        with mock.patch.object(core_update, "resolve_proxy", return_value=""), \
             mock.patch.object(core_update, "_get_with_fallback", side_effect=fake_get):
            result = core_update.apply(target, src=src, backup_dir=backup)
        return src, backup, result

    def test_apply_replaces_package_and_backs_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, backup, result = self._run(Path(tmp))
            self.assertTrue(result["ok"], result.get("error"))
            self.assertTrue(result["changed"])
            self.assertEqual(result["before"], "1.0.0")
            self.assertEqual(result["after"], "1.1.0")
            self.assertEqual(core_update.local_version(src), "1.1.0")
            self.assertTrue((src / "api.py").is_file())
            self.assertFalse((src / "old.py").exists(), "旧文件应该被清掉")
            self.assertTrue(Path(result["backup"]).is_dir())
            self.assertEqual(core_update.local_version(Path(result["backup"])), "1.0.0")

    def test_apply_same_version_is_noop_without_force(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, _backup, result = self._run(Path(tmp), target="1.0.0", current="1.0.0")
            self.assertTrue(result["ok"])
            self.assertFalse(result["changed"])
            self.assertEqual(core_update.local_version(src), "1.0.0")

    def test_apply_force_reinstalls_same_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, _backup, result = self._run_with_force(Path(tmp))
            self.assertTrue(result["ok"], result.get("error"))
            self.assertTrue(result["changed"])

    def _run_with_force(self, tmp: Path):
        src = _package_dir(tmp, "1.0.0")
        wheel = _wheel("1.0.0")
        json_bytes = _pypi_json("1.0.0", "https://example.invalid/jmcomic.whl")

        def fake_get(url, proxy, timeout=40.0):
            return json_bytes if url == core_update.PYPI_JSON else wheel

        with mock.patch.object(core_update, "resolve_proxy", return_value=""), \
             mock.patch.object(core_update, "_get_with_fallback", side_effect=fake_get):
            return src, tmp / "backup", core_update.apply("1.0.0", src=src, backup_dir=tmp / "backup", force=True)

    def test_apply_reports_download_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = _package_dir(Path(tmp), "1.0.0")

            def boom(url, proxy, timeout=40.0):
                raise OSError("network down")

            with mock.patch.object(core_update, "resolve_proxy", return_value=""), \
                 mock.patch.object(core_update, "_get_with_fallback", side_effect=boom):
                result = core_update.apply("1.1.0", src=src, backup_dir=Path(tmp) / "backup")
            self.assertFalse(result["ok"])
            self.assertIn("network down", result["error"])
            self.assertEqual(core_update.local_version(src), "1.0.0")

    def test_progress_callback_is_used(self):
        seen = []
        with tempfile.TemporaryDirectory() as tmp:
            src = _package_dir(Path(tmp), "1.0.0")
            wheel = _wheel("1.1.0")
            json_bytes = _pypi_json("1.1.0", "https://example.invalid/jmcomic.whl")

            def fake_get(url, proxy, timeout=40.0):
                return json_bytes if url == core_update.PYPI_JSON else wheel

            with mock.patch.object(core_update, "resolve_proxy", return_value=""), \
                 mock.patch.object(core_update, "_get_with_fallback", side_effect=fake_get):
                core_update.apply("1.1.0", src=src, backup_dir=Path(tmp) / "backup",
                                  progress=lambda stage, percent, message: seen.append((stage, percent, message)))
        self.assertTrue(seen)
        self.assertEqual(seen[-1][1], 100)
        self.assertTrue(all(stage == "core" for stage, _percent, _message in seen))


if __name__ == "__main__":
    unittest.main()
