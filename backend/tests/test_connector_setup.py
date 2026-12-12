"""connector setup / url / verify / list 的离线测试。"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from gemini_connect import connector_setup as setup
from gemini_connect import connector_store as cs
from gemini_connect.config import ensure_secret_url_token
from gemini_connect.delegate_sessions import SessionStore, make_record
from gemini_connect.settings import write_json


class ConnectorSetupTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.state = self.root / "state"
        self.state.mkdir()
        for name in ("demo", "app"):
            (self.root / name).mkdir()
        write_json(
            self.state / "projects.json",
            {
                "default": "demo",
                "projects": {
                    "demo": {"root": str(self.root / "demo"), "instructions": [], "tasks": {}},
                    "app": {"root": str(self.root / "app"), "instructions": [], "tasks": {}},
                },
            },
        )
        ensure_secret_url_token(self.state)
        write_json(self.state / "runtime.json", {"origin": "https://gc.example.com", "port": 47645})

    def test_setup_default_project_reuses_legacy_token(self):
        result = setup.setup_project_connector(self.state, "demo", open_page=False)
        self.assertEqual(result["name"], "Gemini Connect")
        self.assertEqual(result["tokenSource"], "legacy")
        self.assertEqual(cs.legacy_token_binding(self.state), "demo")
        self.assertNotIn("url", result, "完整 URL 不应出现在 setup 输出")
        full = setup.full_url(self.state, "demo")
        self.assertIn("/mcp/", full)
        self.assertIn("****", result["redactedUrl"])
        self.assertNotIn(full, result["redactedUrl"])

    def test_setup_non_default_project_gets_dedicated_token(self):
        demo = setup.setup_project_connector(self.state, "demo", open_page=False)
        app = setup.setup_project_connector(self.state, "app", open_page=False)
        self.assertEqual(app["name"], "Gemini Connect · app")
        self.assertEqual(app["tokenSource"], "project")
        self.assertNotEqual(setup.full_url(self.state, "demo"), setup.full_url(self.state, "app"))
        self.assertEqual(cs.project_token(self.state, "app"), setup.full_url(self.state, "app").rsplit("/", 1)[-1])

    def test_setup_rejects_duplicate_names(self):
        cs.write_connector(self.state, "demo", {"name": "Gemini Connect · app"})
        with self.assertRaises(setup.ConnectorError) as ctx:            setup.setup_project_connector(self.state, "app", open_page=False)
        self.assertEqual(ctx.exception.reason, "duplicate_name")

    def test_setup_rejects_quick_tunnel_origin(self):
        write_json(self.state / "runtime.json", {"origin": "https://abc.trycloudflare.com", "port": 1})
        with self.assertRaises(setup.ConnectorError) as ctx:
            setup.setup_project_connector(self.state, "demo", open_page=False)
        self.assertEqual(ctx.exception.reason, "unstable_origin")

    def test_setup_rejects_unknown_project(self):
        with self.assertRaises(setup.ConnectorError) as ctx:
            setup.setup_project_connector(self.state, "missing", open_page=False)
        self.assertEqual(ctx.exception.reason, "unknown_project")

    def test_rotate_changes_url_but_keeps_connector(self):
        setup.setup_project_connector(self.state, "app", open_page=False)
        first = setup.full_url(self.state, "app")
        setup.setup_project_connector(self.state, "app", rotate=True, open_page=False)
        self.assertNotEqual(first, setup.full_url(self.state, "app"))
        self.assertEqual(cs.connector_name(self.state, "app"), "Gemini Connect · app")

    def test_rotate_default_project_revokes_legacy_url(self):
        from gemini_connect.config import read_secret_url_token

        setup.setup_project_connector(self.state, "demo", open_page=False)
        self.assertEqual(cs.legacy_token_binding(self.state), "demo")
        self.assertIsNotNone(read_secret_url_token(self.state))
        result = setup.setup_project_connector(self.state, "demo", rotate=True, open_page=False)
        self.assertTrue(result["legacyTokenRevoked"])
        self.assertIsNone(cs.legacy_token_binding(self.state))
        self.assertIsNone(read_secret_url_token(self.state))
        self.assertEqual(cs.token_bindings(self.state)[0].project, "demo")
        self.assertEqual(cs.token_bindings(self.state)[0].cid, "remote-secret:demo")

    def test_setup_preserves_verified_at_when_nothing_relevant_changed(self):
        setup.setup_project_connector(self.state, "app", open_page=False)
        record = cs.read_connector(self.state, "app")
        record.update({"verifiedAt": 1234, "lastVerify": "ok"})
        cs.write_connector(self.state, "app", record)
        setup.setup_project_connector(self.state, "app", open_page=False)
        again = cs.read_connector(self.state, "app")
        self.assertEqual(again["verifiedAt"], 1234)
        self.assertEqual(again["lastVerify"], "ok")

    def test_setup_verifies_after_successful_automation_submit(self):
        fake_automation = {"attempted": True, "ok": True, "submitted": True}
        with patch.object(setup, "try_autofill", return_value=fake_automation), patch.object(
            setup, "verify_connector", return_value={"verified": True}
        ) as verify:
            result = setup.setup_project_connector(self.state, "app", open_page=True)
        verify.assert_called_once()
        self.assertTrue(result["automation"]["verified"])
        self.assertFalse(result["needsHuman"])

    def test_retire_legacy_requires_confirmation_and_revokes(self):
        from gemini_connect.config import read_secret_url_token

        setup.setup_project_connector(self.state, "demo", open_page=False)
        with self.assertRaises(setup.ConnectorError) as ctx:
            setup.retire_legacy(self.state)
        self.assertEqual(ctx.exception.reason, "confirmation_required")
        result = setup.retire_legacy(self.state, confirm=True)
        self.assertTrue(result["revoked"])
        self.assertIsNone(read_secret_url_token(self.state))
        self.assertIsNone(cs.legacy_token_binding(self.state))
        self.assertIsNone(cs.read_connector(self.state, "demo"))

    def test_list_and_full_url(self):
        setup.setup_project_connector(self.state, "app", open_page=False)
        rows = setup.list_connectors(self.state)
        self.assertEqual(len(rows), 1)
        self.assertNotIn(cs.project_token(self.state, "app"), rows[0]["urlRedacted"])
        url = setup.full_url(self.state, "app")
        self.assertTrue(url.startswith("https://gc.example.com/mcp/"))

    def test_setup_writes_local_connector_doc_without_tokens(self):
        setup.setup_project_connector(self.state, "app", open_page=False)
        doc = self.state / "connectors.md"
        self.assertTrue(doc.is_file())
        text = doc.read_text(encoding="utf-8")
        self.assertIn("Gemini Connect · app", text)
        self.assertIn("****", text)
        self.assertNotIn(cs.project_token(self.state, "app"), text)

    def test_remove_cleans_token_and_session(self):
        setup.setup_project_connector(self.state, "app", open_page=False)
        SessionStore(self.state).put(
            "app",
            make_record(target_id="T", ws_url="ws://127.0.0.1:9222/devtools/page/T", cdp_port=9222, connector_name="x"),
        )
        setup.remove_connector(self.state, "app")
        self.assertIsNone(cs.project_token(self.state, "app"))
        self.assertIsNone(cs.read_connector(self.state, "app"))
        self.assertIsNone(SessionStore(self.state).get("app"))

    def test_autofill_degrades_when_cdp_unavailable(self):
        with patch("gemini_connect.delegate_browser.CdpClient", side_effect=OSError("no cdp")):
            result = setup.try_autofill(self.state, "app", "Gemini Connect · app", "https://x/mcp/t")
        self.assertTrue(result["attempted"])
        self.assertFalse(result["ok"])
        self.assertIn("settingsUrl", result)

    def test_verify_reports_not_configured(self):
        with self.assertRaises(setup.ConnectorError) as ctx:
            setup.verify_connector(self.state, "app")
        self.assertEqual(ctx.exception.reason, "not_configured")

    def test_native_dashboard_redacts_connector_url_and_url_op_returns_full(self):
        from gemini_connect import native_host
        from gemini_connect.control_store import Store

        Store(self.state / "control.sqlite3")
        setup.setup_project_connector(self.state, "app", open_page=False)
        token = cs.project_token(self.state, "app")
        with patch("gemini_connect.native_host.health", return_value=("https://gc.example.com", {"port": 47645})):
            dash = native_host.dispatch({"v": 1, "op": "dashboard.get"}, directory=self.state)
            self.assertTrue(dash["ok"], dash)
            rows = dash["data"]["connectors"]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["project"], "app")
            self.assertNotIn(token, json.dumps(rows))
            self.assertIn("****", rows[0]["urlRedacted"])
            self.assertTrue(dash["data"]["sharedSecretAvailable"])
            self.assertCountEqual(dash["data"]["secretConnectionIds"], ["remote-secret", "remote-secret:app"])
            setup.setup_project_connector(self.state, "demo", open_page=False)
            bound = native_host.dispatch({"v": 1, "op": "dashboard.get"}, directory=self.state)
            self.assertFalse(bound["data"]["sharedSecretAvailable"])

            full = native_host.dispatch(
                {"v": 1, "op": "connector.url", "projectId": "app"}, directory=self.state
            )
            self.assertTrue(full["ok"], full)
            setup.remove_connector(self.state, "app")
            removed = native_host.dispatch({"v": 1, "op": "dashboard.get"}, directory=self.state)
            self.assertEqual(removed["data"]["secretConnectionIds"], ["remote-secret:demo"])
            for payload in (
                {"op": "policy.applyPreset", "connectionId": "remote-secret:app", "preset": "readonly"},
                {"op": "policy.save", "policy": {"connectionId": "remote-secret:app"}},
            ):
                stale = native_host.dispatch({"v": 1, "projectId": "app", "revision": 0, **payload}, directory=self.state)
                self.assertEqual(stale["error"]["code"], "unknown_connection")
        self.assertIn(token, full["data"]["url"])


class ConnectorVerifyTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.state = self.root / "state"
        self.state.mkdir()
        (self.root / "app").mkdir()
        write_json(
            self.state / "projects.json",
            {"default": "app", "projects": {"app": {"root": str(self.root / "app"), "instructions": [], "tasks": {}}}},
        )
        ensure_secret_url_token(self.state)
        write_json(self.state / "runtime.json", {"origin": "https://gc.example.com", "port": 47645})
        cs.write_connector(self.state, "app", {"name": "Gemini Connect · app", "originHint": "https://gc.example.com"})
        cs.ensure_project_token(self.state, "app")

    def _fake_client(self, mentions):
        client = MagicMock()
        client.list_targets.return_value = []
        client.new_tab.return_value = {
            "id": "T1",
            "type": "page",
            "url": "https://gemini.google.com/app",
            "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/T1",
        }
        client.evaluate.side_effect = None
        page = MagicMock()
        page.list_mentions.return_value = mentions
        page.target_id = "T1"
        page.ws_url = "ws://127.0.0.1:9222/devtools/page/T1"
        page.chat_url.return_value = "https://gemini.google.com/app/x"
        page.wait_ready.return_value = {"input_ready": True}
        page._attach = MagicMock()
        return client, page

    def test_verify_marks_ok(self):
        client, page = self._fake_client(["Gemini Connect · app", "Other"])
        with patch("gemini_connect.delegate_browser.CdpClient", return_value=client), \
             patch("gemini_connect.delegate_browser.GeminiPage", return_value=page):
            result = setup.verify_connector(self.state, "app")
        self.assertTrue(result["verified"])
        self.assertEqual(cs.read_connector(self.state, "app")["lastVerify"], "ok")
        self.assertEqual(SessionStore(self.state).get("app").target_id, "T1")

    def test_verify_detects_missing_connector(self):
        client, page = self._fake_client(["Other App"])
        with patch("gemini_connect.delegate_browser.CdpClient", return_value=client), \
             patch("gemini_connect.delegate_browser.GeminiPage", return_value=page):
            with self.assertRaises(setup.ConnectorError) as ctx:
                setup.verify_connector(self.state, "app")
        self.assertEqual(ctx.exception.reason, "not_found")
        self.assertEqual(cs.read_connector(self.state, "app")["lastVerify"], "not_found")

    def test_verify_detects_origin_change(self):
        write_json(self.state / "runtime.json", {"origin": "https://other.example.com", "port": 47645})
        with self.assertRaises(setup.ConnectorError) as ctx:
            setup.verify_connector(self.state, "app")
        self.assertEqual(ctx.exception.reason, "origin_changed")

    def test_verify_invalid_cdp_port_returns_structured_error(self):
        setup.setup_project_connector(self.state, "app", open_page=False)
        with self.assertRaises(setup.ConnectorError) as ctx:
            setup.verify_connector(self.state, "app", cdp_port=0)
        self.assertEqual(ctx.exception.reason, "invalid_cdp_port")
        self.assertEqual(cs.read_connector(self.state, "app")["lastVerify"], "invalid_cdp_port")


if __name__ == "__main__":
    unittest.main()
