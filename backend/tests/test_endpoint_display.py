"""Endpoint display redaction tests."""
from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from gemini_connect.cli import _display_endpoint


class EndpointDisplayTests(unittest.TestCase):
    token = "a" * 43
    path = f"/mcp/{token}"

    def test_default_redacts_secret(self):
        shown = _display_endpoint(self.path, self.token)
        self.assertIn("****", shown)
        self.assertNotIn(self.token, shown)

    def test_show_full_requires_explicit_opt_in(self):
        with patch.dict(os.environ, {"GEMINI_CONNECT_SHOW_SECRET_ENDPOINT": "1"}, clear=False):
            self.assertEqual(_display_endpoint(self.path, self.token), self.path)

    def test_force_redact_wins_over_show(self):
        with patch.dict(
            os.environ,
            {"GEMINI_CONNECT_SHOW_SECRET_ENDPOINT": "1", "GEMINI_CONNECT_REDACT_ENDPOINT": "1"},
            clear=False,
        ):
            shown = _display_endpoint(self.path, self.token)
        self.assertIn("****", shown)
        self.assertNotIn(self.token, shown)

    def test_oauth_path_is_unchanged(self):
        self.assertEqual(_display_endpoint("/mcp", None), "/mcp")


if __name__ == "__main__":
    unittest.main()
