"""Read-only diagnostics tests (doctor/status)."""
from __future__ import annotations

import http.server
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path

from gemini_connect import diagnostics
from gemini_connect.config import ensure_secret_url_token, save_config
from gemini_connect.owner_auth import LOCAL_MCP_PATH
from gemini_connect.settings import write_json


class _HealthHandler(http.server.BaseHTTPRequestHandler):
    nonce = "test-nonce"
    origin = "https://gc.example.test"

    def do_GET(self):  # noqa: N802
        if self.path != "/healthz" or self.headers.get("X-Gemini-Connect-Check") != self.nonce:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("X-Gemini-Connect-Enforcement", "v1")
        self.send_header("X-Gemini-Connect-Catalog", self.origin)
        self.end_headers()
        self.wfile.write(b"ready\n")

    def log_message(self, format, *args):  # noqa: A002
        return


class _CdpHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        if self.path != "/json/version":
            self.send_response(404)
            self.end_headers()
            return
        body = json.dumps({"Browser": "Fake/1.0"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):  # noqa: A002
        return


class DiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.state = self.root / "state"
        self.state.mkdir()
        self.project = self.root / "project"
        self.project.mkdir()

    def _projects(self, default="demo"):
        write_json(
            self.state / "projects.json",
            {
                "default": default,
                "projects": {"demo": {"root": str(self.project), "instructions": [], "tasks": {}}},
            },
        )

    def _snapshot(self):
        return sorted(path.name for path in self.state.iterdir())

    def test_empty_state_reports_init_and_daemon_failures_without_writing(self):
        before = self._snapshot()
        report = diagnostics.check_doctor(self.state, probe_cdp=False)
        self.assertFalse(report["ok"])
        statuses = {check["id"]: check["status"] for check in report["checks"]}
        self.assertEqual(statuses["state.initialized"], "fail")
        self.assertEqual(statuses["daemon.health"], "fail")
        self.assertEqual(before, self._snapshot(), "doctor must not write state")
        self.assertTrue(any("onboard apply --step init" in action["command"] for action in report["nextActions"]))

    def test_status_is_lightweight_and_read_only(self):
        self._projects()
        before = self._snapshot()
        result = diagnostics.check_status(self.state)
        self.assertTrue(result["initialized"])
        self.assertEqual(result["projects"]["count"], 1)
        self.assertEqual(result["daemon"]["state"], "stopped")
        self.assertEqual(before, self._snapshot())

    def test_fake_daemon_health_and_sync(self):
        handler = type("Handler", (_HealthHandler,), {"nonce": "nonce-1", "origin": "https://gc.example.test"})
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self._projects()
        save_config(self.state, {"remote_enabled": True, "origin": "https://gc.example.test", "proxy_mode": "self_hosted"})
        write_json(
            self.state / "runtime.json",
            {
                "port": server.server_address[1],
                "origin": "https://gc.example.test",
                "nonce": "nonce-1",
                "remoteEnabled": True,
                "authMode": "secret-url",
                "mcpPath": "/mcp",
                "localChannel": {
                    "enabled": True,
                    "path": LOCAL_MCP_PATH,
                    "url": f"http://127.0.0.1:{server.server_address[1]}{LOCAL_MCP_PATH}",
                    "connectionId": "local-cli",
                    "approvalMode": "delegate_cli",
                },
            },
        )
        report = diagnostics.check_doctor(self.state, probe_cdp=False)
        statuses = {check["id"]: check["status"] for check in report["checks"]}
        self.assertEqual(statuses["daemon.health"], "pass")
        self.assertEqual(statuses["daemon.config_sync"], "pass")
        self.assertEqual(statuses["connectors.configured"], "fail")

    def test_secret_token_is_redacted(self):
        self._projects()
        token = ensure_secret_url_token(self.state)
        report = diagnostics.check_doctor(self.state, probe_cdp=False)
        self.assertNotIn(token, json.dumps(report, ensure_ascii=False))

    @unittest.skipIf(os.name == "nt", "Windows has no POSIX group/other permission bits")
    def test_secret_permissions_warn(self):
        self._projects()
        ensure_secret_url_token(self.state)
        os.chmod(self.state / "secret_url.json", 0o644)
        report = diagnostics.check_doctor(self.state, probe_cdp=False)
        statuses = {check["id"]: check["status"] for check in report["checks"]}
        self.assertEqual(statuses["permissions.secrets"], "warn")

    def test_cdp_probe(self):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _CdpHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        report = diagnostics.check_doctor(self.state, cdp_port=server.server_address[1], probe_cdp=True)
        statuses = {check["id"]: check["status"] for check in report["checks"]}
        self.assertEqual(statuses["browser.cdp"], "pass")

    def test_corrupt_sessions_are_not_renamed(self):
        path = self.state / "delegate_sessions.json"
        path.write_text("{not json", encoding="utf-8")
        report = diagnostics.check_doctor(self.state, probe_cdp=False)
        statuses = {check["id"]: check["status"] for check in report["checks"]}
        self.assertEqual(statuses["delegation.sessions"], "warn")
        self.assertTrue(path.is_file())
        self.assertFalse((self.state / "delegate_sessions.json.corrupt").exists())

    def test_corrupt_runtime_is_stale_and_doctor_still_returns_json(self):
        self._projects()
        (self.state / "runtime.json").write_text("{bad", encoding="utf-8")
        report = diagnostics.check_doctor(self.state, probe_cdp=False)
        statuses = {check["id"]: check["status"] for check in report["checks"]}
        self.assertEqual(statuses["daemon.health"], "fail")
        status = diagnostics.check_status(self.state)
        self.assertEqual(status["daemon"]["state"], "stale_runtime")
        json.dumps(report, ensure_ascii=False)

    def test_platform_arch_and_sequential_action_priorities(self):
        report = diagnostics.check_doctor(self.state, probe_cdp=False)
        self.assertIn("arch", report["platform"])
        priorities = [action["priority"] for action in report["nextActions"]]
        self.assertEqual(priorities, list(range(1, len(priorities) + 1)))


if __name__ == "__main__":
    unittest.main()
