"""connector_store / delegate_sessions 单元测试。"""
from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gemini_connect import connector_store as cs
from gemini_connect import delegate_sessions as ds
from gemini_connect.config import ensure_secret_url_token, read_secret_url_token


class ConnectorStoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.state = Path(self._tmp.name)
        self.legacy = ensure_secret_url_token(self.state)

    def test_legacy_token_is_unbound_by_default(self):
        bindings = cs.token_bindings(self.state)
        self.assertEqual(len(bindings), 1)
        self.assertEqual(bindings[0].cid, "remote-secret")
        self.assertIsNone(bindings[0].project)

    def test_bind_legacy_token_keeps_url_and_token(self):
        cs.bind_legacy_token(self.state, "demo")
        self.assertEqual(read_secret_url_token(self.state), self.legacy)
        bindings = cs.token_bindings(self.state)
        self.assertEqual(len(bindings), 1)
        self.assertEqual(bindings[0].cid, "remote-secret:demo")
        self.assertEqual(bindings[0].project, "demo")
        with self.assertRaises(ValueError):
            cs.bind_legacy_token(self.state, "other")

    def test_project_token_is_stable_and_separate(self):
        token = cs.ensure_project_token(self.state, "app")
        self.assertEqual(token, cs.ensure_project_token(self.state, "app"))
        self.assertNotEqual(token, self.legacy)
        bindings = {b.project: b for b in cs.token_bindings(self.state)}
        self.assertEqual(bindings["app"].cid, "remote-secret:app")
        self.assertEqual(bindings[None].token, self.legacy)

    def test_rotate_project_token_preserves_legacy_and_others(self):
        app = cs.ensure_project_token(self.state, "app")
        demo = cs.ensure_project_token(self.state, "demo")
        rotated = cs.ensure_project_token(self.state, "app", rotate=True)
        self.assertNotEqual(rotated, app)
        self.assertEqual(read_secret_url_token(self.state), self.legacy)
        self.assertEqual(cs.project_token(self.state, "demo"), demo)
        self.assertEqual(cs.project_token(self.state, "app"), rotated)

    def test_top_level_rotation_preserves_project_tokens(self):
        app = cs.ensure_project_token(self.state, "app")
        new_legacy = ensure_secret_url_token(self.state, rotate=True)
        self.assertNotEqual(new_legacy, self.legacy)
        self.assertEqual(cs.project_token(self.state, "app"), app)

    def test_duplicate_and_invalid_tokens_are_ignored(self):
        data = cs.read_secret_config(self.state)
        data["projects"] = {
            "dup": {"token": self.legacy},
            "bad": {"token": "short"},
            "ok": {"token": "A" * 40},
        }
        cs.write_secret_config(self.state, data)
        bindings = cs.token_bindings(self.state)
        projects = [b.project for b in bindings]
        self.assertIn("ok", projects)
        self.assertNotIn("dup", projects)
        self.assertNotIn("bad", projects)

    def test_remove_project_binding_cleans_both_maps(self):
        cs.ensure_project_token(self.state, "app")
        cs.bind_legacy_token(self.state, "demo")
        self.assertTrue(cs.remove_project_binding(self.state, "app")["removed"])
        self.assertTrue(cs.remove_project_binding(self.state, "demo")["removed"])
        self.assertIsNone(cs.legacy_token_binding(self.state))
        self.assertEqual(cs.project_token(self.state, "app"), None)

    def test_removing_legacy_bound_project_revokes_legacy_token(self):
        cs.bind_legacy_token(self.state, "demo")
        result = cs.remove_project_binding(self.state, "demo")
        self.assertTrue(result["legacyTokenRevoked"])
        self.assertIsNone(cs.legacy_token_binding(self.state))
        self.assertIsNone(read_secret_url_token(self.state))
        self.assertEqual(cs.token_bindings(self.state), [])

    def test_connector_metadata_roundtrip(self):
        self.assertEqual(cs.connector_name(self.state, "app"), cs.DEFAULT_CONNECTOR_NAME)
        cs.write_connector(self.state, "app", {"name": "Gemini Connect · app"})
        self.assertEqual(cs.connector_name(self.state, "app"), "Gemini Connect · app")
        self.assertTrue(cs.remove_connector(self.state, "app"))
        self.assertFalse(cs.remove_connector(self.state, "app"))

    @unittest.skipIf(os.name == "nt", "POSIX permissions only")
    def test_secret_files_are_owner_only(self):
        from gemini_connect.config import SECRET_URL_FILENAME

        cs.ensure_project_token(self.state, "app")
        cs.write_connector(self.state, "app", {"name": "x"})
        for name in (SECRET_URL_FILENAME, cs.CONNECTORS_FILENAME):
            mode = stat.S_IMODE((self.state / name).stat().st_mode)
            self.assertEqual(mode, 0o600, name)


class DelegateSessionsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.state = Path(self._tmp.name)
        self.store = ds.SessionStore(self.state)

    def _record(self, **overrides):
        values = dict(
            target_id="T1",
            ws_url="ws://127.0.0.1:9222/devtools/page/T1",
            cdp_port=9222,
            connector_name="Gemini Connect",
        )
        values.update(overrides)
        return ds.make_record(**values)

    def test_roundtrip_and_touch(self):
        record = self._record()
        self.store.put("demo", record)
        loaded = self.store.get("demo")
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.target_id, "T1")
        self.store.touch("demo", chat_url="https://gemini.google.com/app/abc", connector_name="X")
        updated = self.store.get("demo")
        self.assertEqual(updated.chat_url, "https://gemini.google.com/app/abc")
        self.assertEqual(updated.connector_name, "X")
        self.assertGreaterEqual(updated.last_used_at, loaded.last_used_at)

    def test_corrupt_file_is_quarantined(self):
        self.store.path.write_text("{not json", encoding="utf-8")
        self.assertIsNone(self.store.get("demo"))
        self.assertTrue(self.store.path.with_suffix(".json.corrupt").exists())

    def test_invalid_ws_url_is_dropped(self):
        self.store.put("demo", self._record())
        raw = json.loads(self.store.path.read_text(encoding="utf-8"))
        raw["projects"]["demo"]["wsUrl"] = "ws://evil.example/devtools/page/T1"
        self.store.path.write_text(json.dumps(raw), encoding="utf-8")
        self.assertIsNone(self.store.get("demo"))

    def test_corrupt_numeric_timestamps_do_not_break_session_read(self):
        self.store.put("demo", self._record())
        raw = json.loads(self.store.path.read_text(encoding="utf-8"))
        raw["projects"]["demo"]["createdAt"] = "not-a-number"
        raw["projects"]["demo"]["lastUsedAt"] = {"bad": 1}
        self.store.path.write_text(json.dumps(raw), encoding="utf-8")
        loaded = self.store.get("demo")
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.created_at, 0)
        self.assertEqual(loaded.last_used_at, 0)

    def test_remove(self):
        self.store.put("demo", self._record())
        self.assertTrue(self.store.remove("demo"))
        self.assertFalse(self.store.remove("demo"))

    def test_plan_session_branches(self):
        record = self._record()
        reuse = ds.plan_session(record, [{"id": "T1", "type": "page", "url": "https://gemini.google.com/app"}])
        self.assertEqual(reuse.action, "reuse")
        gone = ds.plan_session(record, [])
        self.assertEqual(gone.action, "create")
        self.assertEqual(gone.reason, "target_gone")
        other = ds.plan_session(record, [{"id": "T1", "type": "page", "url": "https://example.com"}])
        self.assertEqual(other.action, "navigate")
        fresh = ds.plan_session(record, [{"id": "T1", "type": "page", "url": "https://gemini.google.com/app"}], fresh_tab=True)
        self.assertEqual(fresh.action, "create")
        self.assertIsNone(ds.plan_session(None, []).target)

    def test_is_gemini_url(self):
        self.assertTrue(ds.is_gemini_url("https://gemini.google.com/app"))
        self.assertTrue(ds.is_gemini_url("https://foo.gemini.google.com/x"))
        self.assertFalse(ds.is_gemini_url("https://evilgemini.google.com/app"))
        self.assertFalse(ds.is_gemini_url(None))


if __name__ == "__main__":
    unittest.main()
