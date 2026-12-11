"""Native messaging host installation tests."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gemini_connect.install_host import HOST, install


class InstallHostTests(unittest.TestCase):
    def test_macos_registers_ego_lite_manifest(self):
        with tempfile.TemporaryDirectory() as base:
            home = Path(base)
            state = home / "state"
            extension_id = "a" * 32
            with patch.object(Path, "home", return_value=home), patch(
                "gemini_connect.install_host.sys.platform", "darwin"
            ):
                install(state, [extension_id])
            path = (
                home
                / "Library/Application Support/com.citrolabs.ego.lite/NativeMessagingHosts"
                / f"{HOST}.json"
            )
            self.assertTrue(path.is_file())
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertIn(f"chrome-extension://{extension_id}/", data["allowed_origins"])


if __name__ == "__main__":
    unittest.main()