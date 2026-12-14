"""Native messaging host installation tests."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from gemini_connect.install_host import HOST, WINDOWS_BROWSERS, install


class InstallHostTests(unittest.TestCase):
    def test_macos_registers_ego_lite_manifest(self):
        with tempfile.TemporaryDirectory() as base:
            home = Path(base)
            state = home / "state"
            extension_id = "a" * 32
            registry = MagicMock()
            # A mocked winreg proves this case never reaches the Windows branch,
            # even when the suite runs on Windows.
            with patch.object(Path, "home", return_value=home), patch(
                "gemini_connect.install_host.sys.platform", "darwin"
            ), patch.dict(sys.modules, winreg=registry):
                install(state, [extension_id])
            registry.CreateKeyEx.assert_not_called()
            registry.SetValueEx.assert_not_called()
            path = (
                home
                / "Library/Application Support/com.citrolabs.ego.lite/NativeMessagingHosts"
                / f"{HOST}.json"
            )
            self.assertTrue(path.is_file())
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertIn(f"chrome-extension://{extension_id}/", data["allowed_origins"])

    def test_windows_platform_dispatches_to_the_windows_installer(self):
        with tempfile.TemporaryDirectory() as base:
            state = Path(base) / "state"
            registry = MagicMock()
            with patch.object(Path, "home", return_value=Path(base)), patch(
                "gemini_connect.install_host.sys.platform", "win32"
            ), patch.dict(sys.modules, winreg=registry):
                install(state, ["a" * 32])
            self.assertEqual(
                sorted(call.args[1] for call in registry.CreateKeyEx.call_args_list),
                sorted(rf"Software\{vendor}\NativeMessagingHosts\{HOST}" for vendor in WINDOWS_BROWSERS),
            )
            values = [call.args[4] for call in registry.SetValueEx.call_args_list]
            self.assertEqual(len(values), len(WINDOWS_BROWSERS))
            self.assertEqual(
                {Path(value).name for value in values},
                {f"{family}-host.json" for family in WINDOWS_BROWSERS.values()},
            )
            self.assertTrue(all(Path(value).parent == state for value in values))
            self.assertTrue((state / "chromium-host.json").is_file())
            self.assertTrue((state / "native-host.cmd").is_file())


if __name__ == "__main__":
    unittest.main()