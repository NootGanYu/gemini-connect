"""Onboarding state machine tests (plan/apply)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from gemini_connect import onboard
from gemini_connect.config import save_config
from gemini_connect.connector_setup import ConnectorError
from gemini_connect.connector_store import write_connector
from gemini_connect.settings import write_json


class OnboardTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.state = self.root / "state"
        self.state.mkdir()
        self.project = self.root / "project"
        self.project.mkdir()

    def _init_registry(self):
        write_json(
            self.state / "projects.json",
            {
                "default": "demo",
                "projects": {"demo": {"root": str(self.project), "instructions": [], "tasks": {}}},
            },
        )

    def _stable_config(self):
        save_config(
            self.state,
            {
                "remote_enabled": True,
                "origin": "https://gc.example.test",
                "proxy_mode": "self_hosted",
                "remote_auth": "secret-url",
            },
        )

    def _snapshot(self):
        return sorted(path.name for path in self.state.iterdir())

    def test_plan_empty_state_is_read_only(self):
        before = self._snapshot()
        result = onboard.plan(self.state, project_path=self.project)
        self.assertEqual(result["currentStep"], "init")
        self.assertEqual(result["steps"][0]["status"], "pending")
        self.assertEqual(before, self._snapshot())

    def test_apply_init_is_idempotent(self):
        result, code = onboard.apply(self.state, step="init")
        self.assertEqual(code, 0)
        self.assertEqual(result["status"], "done")
        self.assertTrue((self.state / "projects.json").is_file())
        second, code = onboard.apply(self.state, step="init")
        self.assertEqual(code, 0)
        self.assertEqual(second["changed"], [])
        self.assertEqual(second["status"], "done")

    def test_apply_add_project(self):
        onboard.apply(self.state, step="init")
        result, code = onboard.apply(self.state, step="add_project", opts=onboard.OnboardOptions(project_path=self.project))
        self.assertEqual(code, 0, msg=result)
        self.assertEqual(result["status"], "done")
        registry = json.loads((self.state / "projects.json").read_text())
        self.assertIn("project", registry["projects"])
        self.assertEqual(registry["default"], "project")

    def test_add_project_without_path_needs_input(self):
        onboard.apply(self.state, step="init")
        result, code = onboard.apply(self.state, step="add_project")
        self.assertEqual(code, 3)
        self.assertEqual(result["status"], "needs_input")
        self.assertEqual(result["error"]["code"], "project_path_required")

    def test_dry_run_does_not_write(self):
        before = self._snapshot()
        result, code = onboard.apply(self.state, step="init", dry_run=True)
        self.assertEqual(code, 0)
        self.assertTrue(result["dryRun"])
        self.assertEqual(before, self._snapshot())

    def test_no_input_never_calls_input(self):
        onboard.apply(self.state, step="init")
        with patch("builtins.input", side_effect=AssertionError("input must not be called")):
            result, code = onboard.apply(
                self.state,
                step="add_project",
                opts=onboard.OnboardOptions(no_input=True),
            )
        self.assertEqual(code, 3)
        self.assertEqual(result["error"]["code"], "project_path_required")

    def test_remote_config_none_and_requires_origin(self):
        self._init_registry()
        result, code = onboard.apply(self.state, step="remote_config", opts=onboard.OnboardOptions(mode="self_hosted"))
        self.assertEqual(code, 3)
        self.assertEqual(result["error"]["code"], "origin_required")
        result, code = onboard.apply(self.state, step="remote_config", opts=onboard.OnboardOptions(mode="none"))
        self.assertEqual(code, 0, msg=result)
        self.assertEqual(result["status"], "done")

    def test_service_uses_ensure_daemon(self):
        self._init_registry()
        self._stable_config()
        with patch.object(onboard, "ensure_daemon", return_value={"ok": True, "state": "ready", "port": 47999}) as ensure:
            result, code = onboard.apply(self.state, step="service")
        self.assertEqual(code, 0, msg=result)
        self.assertEqual(result["status"], "done")
        ensure.assert_called_once()

    def test_service_unhealthy_needs_human(self):
        self._init_registry()
        self._stable_config()
        with patch.object(onboard, "ensure_daemon", return_value={"ok": False, "state": "unhealthy", "port": 47999, "detail": "port busy"}):
            result, code = onboard.apply(self.state, step="service")
        self.assertEqual(code, 4)
        self.assertEqual(result["status"], "needs_human")

    def test_connector_setup_requires_stable_origin(self):
        self._init_registry()
        save_config(self.state, {"proxy_mode": "none", "remote_enabled": False})
        info = {"port": 47999, "origin": "http://127.0.0.1:47999", "remoteEnabled": False, "authMode": "secret-url"}
        with patch.object(onboard, "_daemon_info", return_value=info):
            result, code = onboard.apply(self.state, step="connector_setup")
        self.assertEqual(code, 3)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["error"]["code"], "step_blocked")
        self.assertIn("Remote channel is disabled", result["error"]["message"])

    def test_connector_setup_needs_human_without_leaking_token(self):
        self._init_registry()
        self._stable_config()
        info = {"port": 47999, "origin": "https://gc.example.test", "remoteEnabled": True, "authMode": "secret-url"}
        fake = {
            "ok": True,
            "project": "demo",
            "name": "Gemini Connect",
            "redactedUrl": "https://gc.example.test/mcp/****abcd",
            "tokenSource": "legacy",
            "needsHuman": True,
            "automation": {"attempted": True, "submitted": False, "reason": "form_not_found"},
        }
        with patch.object(onboard, "_daemon_info", return_value=info), patch.object(
            onboard, "setup_project_connector", return_value=fake
        ):
            result, code = onboard.apply(self.state, step="connector_setup")
        self.assertEqual(code, 4)
        self.assertEqual(result["status"], "needs_human")
        dumped = json.dumps(result, ensure_ascii=False)
        self.assertIn("****abcd", dumped)
        self.assertNotIn("secretToken", dumped)

    def test_verify_maps_errors(self):
        self._init_registry()
        self._stable_config()
        write_connector(
            self.state,
            "demo",
            {"name": "Gemini Connect", "originHint": "https://gc.example.test", "lastVerify": ""},
        )
        info = {"port": 47999, "origin": "https://gc.example.test", "remoteEnabled": True, "authMode": "secret-url"}
        with patch.object(onboard, "_daemon_info", return_value=info), patch.object(
            onboard, "resolved_project_token", return_value="token"
        ), patch.object(onboard, "verify_connector", side_effect=ConnectorError("login", "login required")):
            result, code = onboard.apply(self.state, step="verify")
        self.assertEqual(code, 4)
        self.assertEqual(result["status"], "needs_human")
        with patch.object(onboard, "_daemon_info", return_value=info), patch.object(
            onboard, "resolved_project_token", return_value="token"
        ), patch.object(onboard, "verify_connector", side_effect=ConnectorError("cdp_unavailable", "no cdp")):
            result, code = onboard.apply(self.state, step="verify")
        self.assertEqual(code, 12)
        self.assertEqual(result["status"], "failed")

    def test_smoke_failure_is_service_unavailable(self):
        self._init_registry()
        self._stable_config()
        info = {"port": 47999, "origin": "https://gc.example.test", "remoteEnabled": True, "authMode": "secret-url"}
        with patch.object(onboard, "_daemon_info", return_value=info), patch.object(
            onboard, "_smoke_local", return_value={"ok": False, "reason": "service_unavailable", "message": "down"}
        ):
            result, code = onboard.apply(self.state, step="smoke")
        self.assertEqual(code, 10)
        self.assertEqual(result["status"], "failed")

    def test_unknown_step(self):
        result, code = onboard.apply(self.state, step="nope")
        self.assertEqual(code, 1)
        self.assertEqual(result["error"]["code"], "unknown_step")

    def test_corrupt_projects_json_plans_and_repairs(self):
        (self.state / "projects.json").write_text("{bad", encoding="utf-8")
        plan = onboard.plan(self.state, project_path=self.project)
        self.assertEqual(plan["currentStep"], "init")
        result, code = onboard.apply(self.state, step="init")
        self.assertEqual(code, 0, msg=result)
        self.assertEqual(result["status"], "done")
        repaired = json.loads((self.state / "projects.json").read_text())
        self.assertEqual(repaired, {"default": None, "projects": {}})
        backups = list(self.state.glob("projects.json.corrupt*"))
        self.assertTrue(backups, "the corrupt file should be preserved")

    def test_oauth_verify_is_not_blocked_by_human_login(self):
        self._init_registry()
        save_config(
            self.state,
            {
                "remote_enabled": True,
                "origin": "https://gc.example.test",
                "proxy_mode": "self_hosted",
                "remote_auth": "oauth",
            },
        )
        write_connector(
            self.state,
            "demo",
            {"name": "Gemini Connect", "originHint": "https://gc.example.test", "lastVerify": ""},
        )
        info = {"port": 47999, "origin": "https://gc.example.test", "remoteEnabled": True, "authMode": "oauth"}
        with patch.object(onboard, "_daemon_info", return_value=info), patch.object(
            onboard, "resolved_project_token", return_value="token"
        ):
            plan = onboard.plan(self.state)
        steps = {step["id"]: step["status"] for step in plan["steps"]}
        self.assertEqual(steps["human_login"], "needs_human")
        self.assertEqual(steps["verify"], "pending")
        with patch.object(onboard, "_daemon_info", return_value=info), patch.object(
            onboard, "resolved_project_token", return_value="token"
        ), patch.object(
            onboard,
            "verify_connector",
            return_value={"ok": True, "project": "demo", "name": "Gemini Connect", "verified": True},
        ):
            result, code = onboard.apply(self.state, step="verify")
        self.assertEqual(code, 0, msg=result)
        self.assertEqual(result["status"], "done")

    def test_smoke_requires_a_real_initialize_marker(self):
        self._init_registry()
        self._stable_config()
        write_json(self.state / "local_token.json", {"token": "t" * 32, "createdAt": 0})
        info = {"port": 47999, "origin": "https://gc.example.test", "remoteEnabled": True, "authMode": "secret-url"}
        with patch.object(onboard, "_daemon_info", return_value=info):
            plan = onboard.plan(self.state)
        smoke = next(step for step in plan["steps"] if step["id"] == "smoke")
        self.assertEqual(smoke["status"], "pending")
        with patch.object(onboard, "_daemon_info", return_value=info), patch.object(
            onboard, "_smoke_local", return_value={"ok": True, "message": "ok"}
        ):
            result, code = onboard.apply(self.state, step="smoke")
        self.assertEqual(code, 0, msg=result)
        self.assertTrue((self.state / "onboard_state.json").is_file())
        with patch.object(onboard, "_daemon_info", return_value=info):
            plan = onboard.plan(self.state)
        smoke = next(step for step in plan["steps"] if step["id"] == "smoke")
        self.assertEqual(smoke["status"], "done")
        write_json(self.state / "local_token.json", {"token": "u" * 32, "createdAt": 0})
        with patch.object(onboard, "_daemon_info", return_value=info):
            plan = onboard.plan(self.state)
        smoke = next(step for step in plan["steps"] if step["id"] == "smoke")
        self.assertEqual(smoke["status"], "pending")

    def test_remote_config_rerun_reuses_existing_values_and_changed_is_accurate(self):
        self._init_registry()
        self._stable_config()
        write_json(self.state / "secret_url.json", {"token": "s" * 32, "createdAt": 0})
        before_secret = (self.state / "secret_url.json").stat().st_mtime_ns
        result, code = onboard.apply(
            self.state,
            step="remote_config",
            opts=onboard.OnboardOptions(mode="self_hosted"),
        )
        self.assertEqual(code, 0, msg=result)
        self.assertEqual(json.loads((self.state / "config.json").read_text())["origin"], "https://gc.example.test")
        self.assertNotIn("secret_url.json", result["changed"])
        self.assertEqual((self.state / "secret_url.json").stat().st_mtime_ns, before_secret)
        self.assertIsNone(result["error"])

    def test_add_project_explicit_path_with_existing_default(self):
        self._init_registry()
        other = self.root / "other"
        other.mkdir()
        plan = onboard.plan(self.state, opts=onboard.OnboardOptions(project_path=other))
        add = next(step for step in plan["steps"] if step["id"] == "add_project")
        self.assertEqual(add["status"], "pending")
        result, code = onboard.apply(
            self.state, step="add_project", opts=onboard.OnboardOptions(project_path=other)
        )
        self.assertEqual(code, 0, msg=result)
        registry = json.loads((self.state / "projects.json").read_text())
        self.assertIn("other", registry["projects"])
        self.assertEqual(registry["default"], "other")

    def test_add_project_invalid_default_matches_plan_and_apply(self):
        write_json(
            self.state / "projects.json",
            {
                "default": "missing",
                "projects": {"demo": {"root": str(self.project), "instructions": [], "tasks": {}}},
            },
        )
        plan = onboard.plan(self.state)
        add = next(step for step in plan["steps"] if step["id"] == "add_project")
        self.assertEqual(add["status"], "needs_input")
        result, code = onboard.apply(self.state, step="add_project")
        self.assertEqual(code, 3)
        self.assertEqual(result["status"], "needs_input")
        result, code = onboard.apply(
            self.state, step="add_project", opts=onboard.OnboardOptions(project_name="demo")
        )
        self.assertEqual(code, 0, msg=result)
        self.assertEqual(json.loads((self.state / "projects.json").read_text())["default"], "demo")

    def test_verify_maps_cdp_reasons_and_invalid_port(self):
        self._init_registry()
        self._stable_config()
        write_connector(
            self.state,
            "demo",
            {"name": "Gemini Connect", "originHint": "https://gc.example.test", "lastVerify": ""},
        )
        info = {"port": 47999, "origin": "https://gc.example.test", "remoteEnabled": True, "authMode": "secret-url"}
        cases = [
            ("invalid_cdp_port", 12),
            ("input_not_found", 12),
            ("app_mention_ambiguous", 4),
            ("rate_limited", 15),
        ]
        for reason, expected in cases:
            with patch.object(onboard, "_daemon_info", return_value=info), patch.object(
                onboard, "resolved_project_token", return_value="token"
            ), patch.object(onboard, "verify_connector", side_effect=ConnectorError(reason, reason)):
                result, code = onboard.apply(self.state, step="verify")
            self.assertEqual(code, expected, msg=(reason, result))
            self.assertEqual(result["error"]["code"], reason)

    def test_plan_schema_fields(self):
        self._init_registry()
        plan = onboard.plan(self.state)
        verify = next(step for step in plan["steps"] if step["id"] == "verify")
        self.assertIn("dependsOn", verify)
        self.assertNotIn("dependsOn", verify["evidence"])
        connector = next(step for step in plan["steps"] if step["id"] == "connector_setup")
        self.assertTrue(connector["requiresHuman"])
        self.assertTrue(verify["requiresHuman"])


if __name__ == "__main__":
    unittest.main()
