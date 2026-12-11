"""Capability catalog tests."""
from __future__ import annotations

import contextlib
import io
import re
import unittest

from gemini_connect import cli
from gemini_connect.capabilities import RISK_LEVELS, build_capabilities


class CapabilitiesTests(unittest.TestCase):
    def _choices(self, argv: list[str]) -> set[str]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            with self.assertRaises(SystemExit) as caught:
                cli.main(argv)
        self.assertEqual(caught.exception.code, 0)
        match = re.search(r"\{([^{}]+)\}", output.getvalue())
        self.assertIsNotNone(match, output.getvalue()[:500])
        return {item.strip() for item in match.group(1).split(",") if item.strip()}

    def test_catalog_matches_cli_parser(self):
        catalog = build_capabilities()
        top_level = {command["name"] for command in catalog["commands"]}
        self.assertEqual(top_level, self._choices(["--help"]))
        for command in catalog["commands"]:
            if "subcommands" not in command:
                continue
            expected = {sub["name"] for sub in command["subcommands"]}
            self.assertEqual(expected, self._choices([command["name"], "--help"]), command["name"])

    def test_required_commands_and_risk_levels(self):
        catalog = build_capabilities()
        names = {command["name"] for command in catalog["commands"]}
        self.assertTrue({"doctor", "status", "capabilities", "onboard"} <= names)
        self.assertEqual(catalog["riskLevels"], list(RISK_LEVELS))
        for command in catalog["commands"]:
            self.assertIn(command["risk"], RISK_LEVELS)
            self.assertTrue(command["usage"].startswith("gemini-connect "))
            for sub in command.get("subcommands", []):
                self.assertIn(sub["risk"], RISK_LEVELS)
                self.assertTrue(sub["usage"].startswith("gemini-connect "))


if __name__ == "__main__":
    unittest.main()
