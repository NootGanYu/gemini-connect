"""macOS .app 包装（Dock 显示 Gemini Connect）单元测试。"""
from __future__ import annotations

import os
import plistlib
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from gemini_connect import macos_app


class MacosAppTests(unittest.TestCase):
    def test_installed_icon_prefers_retina_source_and_supports_older_assets(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(macos_app, "state_dir", return_value=Path(tmp)):
            icons = Path(tmp) / "install" / "ui_assets" / "icons"
            icons.mkdir(parents=True)
            (icons / "icon-256.png").touch()
            self.assertEqual(macos_app._default_icon_source(), icons / "icon-256.png")
            (icons / "icon-1024.png").touch()
            self.assertEqual(macos_app._default_icon_source(), icons / "icon-1024.png")

    def test_wheel_uses_its_own_icon_even_after_an_older_desktop_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = root / "site-packages" / "gemini_connect"
            bundled = package / "ui_assets" / "icons" / "icon-1024.png"
            old = root / "install" / "ui_assets" / "icons" / "icon-256.png"
            for icon in (bundled, old):
                icon.parent.mkdir(parents=True)
                icon.touch()
            with patch.object(macos_app, "__file__", str(package / "macos_app.py")), patch.object(
                macos_app, "state_dir", return_value=root
            ):
                self.assertEqual(macos_app._default_icon_source(), bundled.resolve())

    @unittest.skipIf(os.name == "nt", "launcher paths use POSIX semantics")
    def test_ensure_app_builds_launcher_and_info_plist(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
            app = macos_app.ensure_app(
                Path(tmp) / "Gemini Connect.app",
                python="/opt/venv/bin/python",
                icon_source=None,
            )
            launcher = app / "Contents" / "MacOS" / macos_app.LAUNCHER_NAME
            info = app / "Contents" / "Info.plist"
            self.assertTrue(launcher.is_file())
            self.assertTrue(os.access(launcher, os.X_OK))
            text = launcher.read_text(encoding="utf-8")
            self.assertIn(f"export {macos_app.BUNDLE_ENV}=1", text)
            self.assertIn("exec /opt/venv/bin/python -m gemini_connect.cli \"$@\"", text)
            payload = plistlib.loads(info.read_bytes())
            self.assertEqual(payload["CFBundleName"], "Gemini Connect")
            self.assertEqual(payload["CFBundleDisplayName"], "Gemini Connect")
            self.assertEqual(payload["CFBundleIdentifier"], "com.geminiconnect.desktop")
            self.assertEqual(payload["CFBundleExecutable"], macos_app.LAUNCHER_NAME)
            self.assertTrue(payload["NSHighResolutionCapable"])

    @unittest.skipUnless(Path("/bin/bash").is_file(), "需要 macOS 启动脚本解释器")
    def test_launcher_defaults_to_desktop_and_forwards_explicit_args(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
            probe = Path(tmp) / "mock python"
            probe.write_text('#!/bin/bash\nprintf "%s\\n" "$@"\n', encoding="utf-8")
            probe.chmod(0o755)
            app = macos_app.ensure_app(Path(tmp) / "Gemini Connect.app", python=probe, icon_source=None)
            launcher = app / "Contents" / "MacOS" / macos_app.LAUNCHER_NAME
            for args in ([], ["desktop", "--no-tray"], ["app", "--no-autostart"]):
                with self.subTest(args=args):
                    output = subprocess.check_output([launcher, *args], text=True, timeout=5)
                    self.assertEqual(output.splitlines(), ["-m", "gemini_connect.cli", *(args or ["desktop"])])

    def test_ensure_app_keeps_unchanged_files(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
            app_path = Path(tmp) / "Gemini Connect.app"
            macos_app.ensure_app(app_path, python="/opt/venv/bin/python", icon_source=None)
            launcher = app_path / "Contents" / "MacOS" / macos_app.LAUNCHER_NAME
            previous = launcher.stat().st_mtime_ns
            macos_app.ensure_app(app_path, python="/opt/venv/bin/python", icon_source=None)
            self.assertEqual(launcher.stat().st_mtime_ns, previous)

    def test_ensure_app_rewrites_after_version_change(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
            app_path = Path(tmp) / "Gemini Connect.app"
            macos_app.ensure_app(app_path, python="/opt/venv/bin/python", icon_source=None)
            with patch.object(macos_app, "__version__", "9.9.9"):
                macos_app.ensure_app(app_path, python="/opt/venv/bin/python", icon_source=None)
            payload = plistlib.loads((app_path / "Contents" / "Info.plist").read_bytes())
            self.assertEqual(payload["CFBundleShortVersionString"], "9.9.9")

    def test_launcher_preserves_runtime_environment(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ,
            {
                "PATH": "/custom/bin:/usr/bin",
                "GEMINI_CONNECT_STATE_DIR": "/tmp/state dir",
                macos_app.DISABLE_ENV: "1",
            },
            clear=True,
        ):
            app = macos_app.ensure_app(
                Path(tmp) / "Gemini Connect.app",
                python="/opt/venv/bin/python",
                icon_source=None,
            )
            text = (app / "Contents" / "MacOS" / macos_app.LAUNCHER_NAME).read_text(encoding="utf-8")
            self.assertIn("export PATH=/custom/bin:/usr/bin", text)
            self.assertIn("export GEMINI_CONNECT_STATE_DIR='/tmp/state dir'", text)
            self.assertNotIn(macos_app.DISABLE_ENV, text)

    def test_should_relaunch_respects_platform_and_escape_hatches(self):
        with patch.object(macos_app.sys, "platform", "darwin"), patch.object(
            macos_app.shutil, "which", return_value="/usr/bin/open"
        ), patch.dict(os.environ, {}, clear=True):
            self.assertTrue(macos_app.should_relaunch())
            os.environ[macos_app.BUNDLE_ENV] = "1"
            self.assertFalse(macos_app.should_relaunch())
            os.environ.pop(macos_app.BUNDLE_ENV)
            os.environ[macos_app.DISABLE_ENV] = "1"
            self.assertFalse(macos_app.should_relaunch())
        with patch.object(macos_app.sys, "platform", "linux"), patch.dict(os.environ, {}, clear=True):
            self.assertFalse(macos_app.should_relaunch())

    def test_relaunch_opens_generated_app(self):
        app = Path("/tmp/Gemini Connect.app")
        with patch.object(macos_app, "should_relaunch", return_value=True), patch.object(
            macos_app, "ensure_app", return_value=app
        ), patch.object(macos_app.subprocess, "Popen") as popen:
            self.assertTrue(macos_app.relaunch(["app", "--no-autostart"]))
        popen.assert_called_once()
        argv = popen.call_args.args[0]
        self.assertEqual(argv[:3], ["open", "-a", str(app)])
        self.assertEqual(argv[3:], ["--args", "app", "--no-autostart"])

    def test_relaunch_returns_false_without_app(self):
        with patch.object(macos_app, "should_relaunch", return_value=False):
            self.assertFalse(macos_app.relaunch(["desktop"]))


if __name__ == "__main__":
    unittest.main()
