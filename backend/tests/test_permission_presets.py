"""Tests for 3-tier beginner permission presets and control plane preset APIs."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gemini_connect import config as gc_config
from gemini_connect import native_host
from gemini_connect.control_store import Store
from gemini_connect.i18n import save_ui_lang_pref
from gemini_connect.owner_auth import LOCAL_CONNECTION_ID, REMOTE_SECRET_CONNECTION_ID
from gemini_connect.permission_scope import (
    PERMISSION_PRESET_IDS,
    PERMISSION_PRESETS,
    expand_permission_preset,
    infer_permission_preset,
    permission_presets_metadata,
)
from gemini_connect.settings import write_json


class PermissionPresetCoreTests(unittest.TestCase):
    def test_three_presets_are_strictly_distinct_and_round_trip(self):
        self.assertEqual(PERMISSION_PRESET_IDS, ("readonly", "standard", "full_trust"))
        tasks = ("build", "test")
        plugins = ("web", "godot")

        expanded = {}
        for preset_id in PERMISSION_PRESET_IDS:
            policy = expand_permission_preset(
                preset_id,
                connection_id=REMOTE_SECRET_CONNECTION_ID,
                tasks=tasks,
                plugins=plugins,
                commands=True,
            )
            expanded[preset_id] = policy
            self.assertEqual(
                infer_permission_preset(policy, tasks=tasks, plugins=plugins, commands=True),
                preset_id,
            )

        # Ensure all 3 expanded policies are strictly distinct.
        self.assertNotEqual(expanded["readonly"], expanded["standard"])
        self.assertNotEqual(expanded["standard"], expanded["full_trust"])
        self.assertNotEqual(expanded["readonly"], expanded["full_trust"])

        # Verify concrete semantics for each tier.
        self.assertEqual(expanded["readonly"]["read"], "allow")
        for key in ("write", "delete", "push", "power", "command"):
            self.assertEqual(expanded["readonly"][key], "deny")
        self.assertEqual(expanded["readonly"]["tasks"], {"build": "deny", "test": "deny"})
        self.assertEqual(expanded["readonly"]["plugins"], {"web": "deny", "godot": "deny"})

        self.assertEqual(expanded["standard"]["read"], "allow")
        self.assertEqual(expanded["standard"]["write"], "ask")
        self.assertEqual(expanded["standard"]["delete"], "ask")
        self.assertEqual(expanded["standard"]["push"], "ask")
        self.assertEqual(expanded["standard"]["command"], "ask")
        self.assertEqual(expanded["standard"]["power"], "deny")
        self.assertEqual(expanded["standard"]["tasks"], {"build": "ask", "test": "ask"})
        self.assertEqual(expanded["standard"]["plugins"], {"web": "ask", "godot": "ask"})

        for key in ("read", "write", "delete", "push", "power", "command"):
            self.assertEqual(expanded["full_trust"][key], "allow")
        self.assertEqual(expanded["full_trust"]["tasks"], {"build": "allow", "test": "allow"})
        self.assertEqual(expanded["full_trust"]["plugins"], {"web": "allow", "godot": "allow"})

    def test_infer_returns_custom_on_partial_override_or_empty_policy(self):
        self.assertEqual(infer_permission_preset({}, tasks=(), plugins=(), commands=True), "custom")
        self.assertEqual(infer_permission_preset(None), "custom")

        std = expand_permission_preset(
            "standard",
            connection_id=REMOTE_SECRET_CONNECTION_ID,
            tasks=("build",),
            plugins=("web",),
            commands=True,
        )
        # Adding a command prefix elevates beyond standard -> custom.
        with_prefix = dict(std, commandAllowPrefixes=["npm"])
        self.assertEqual(
            infer_permission_preset(with_prefix, tasks=("build",), plugins=("web",), commands=True),
            "custom",
        )
        # Changing write to allow -> custom.
        write_allow = dict(std, write="allow")
        self.assertEqual(
            infer_permission_preset(write_allow, tasks=("build",), plugins=("web",), commands=True),
            "custom",
        )
        # Changing a task rule -> custom.
        task_allow = dict(std, tasks={"build": "allow"})
        self.assertEqual(
            infer_permission_preset(task_allow, tasks=("build",), plugins=("web",), commands=True),
            "custom",
        )
        # Missing a newly registered plugin defaults to deny, so standard no longer matches.
        self.assertEqual(
            infer_permission_preset(std, tasks=("build",), plugins=("web", "godot"), commands=True),
            "custom",
        )

    def test_expand_rejects_unknown_preset_or_empty_connection_id(self):
        with self.assertRaises(ValueError):
            expand_permission_preset("unknown", connection_id=REMOTE_SECRET_CONNECTION_ID)
        with self.assertRaises(ValueError):
            expand_permission_preset("readonly", connection_id="")

    def test_preset_metadata_is_localized(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            save_ui_lang_pref(state, "zh-CN")
            zh = permission_presets_metadata(directory=state)
            self.assertEqual([item["id"] for item in zh], list(PERMISSION_PRESET_IDS))
            self.assertEqual(zh[0]["label"], "只读")
            self.assertEqual(zh[1]["label"], "标准开发")
            self.assertEqual(zh[2]["label"], "完全信任")
            self.assertEqual(zh[0]["rules"], PERMISSION_PRESETS["readonly"])

            save_ui_lang_pref(state, "en")
            en = permission_presets_metadata(directory=state)
            self.assertEqual(en[0]["label"], "Read-only")
            self.assertEqual(en[1]["label"], "Standard Dev")
            self.assertEqual(en[2]["label"], "Full Trust")


class NativeHostPresetAndConfigTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.state = Path(self._tmp.name) / "state"
        self.state.mkdir()
        self.proj = Path(self._tmp.name) / "demo"
        self.proj.mkdir()
        self.origin = "https://preset.example.com"
        self.projects_map = {
            "demo": {"root": str(self.proj), "instructions": [], "tasks": {"test": {"argv": ["pytest"]}}},
        }
        write_json(self.state / "projects.json", {"default": "demo", "projects": self.projects_map})
        self.store = Store(self.state / "control.sqlite3", note_instance=self.origin)
        self.store.register_catalog(
            self.origin,
            {
                "default": "demo",
                "projects": self.projects_map,
                "plugins": [{"permissionKey": "web", "name": "Web Preview"}],
                "capabilities": {"command": True},
            },
            {REMOTE_SECRET_CONNECTION_ID: "Remote", LOCAL_CONNECTION_ID: "Local CLI"},
        )
        self.store.sync_links(
            self.origin,
            {REMOTE_SECRET_CONNECTION_ID: "Remote", LOCAL_CONNECTION_ID: "Local CLI"},
        )

    def tearDown(self):
        self._tmp.cleanup()

    def test_apply_preset_and_dashboard_inferred_preset_via_native_host(self):
        with patch("gemini_connect.native_host.health", return_value=(self.origin, {})):
            # Apply 'readonly' preset at revision 0.
            reply = native_host.dispatch(
                {
                    "v": 1,
                    "op": "policy.applyPreset",
                    "projectId": "demo",
                    "connectionId": REMOTE_SECRET_CONNECTION_ID,
                    "preset": "readonly",
                    "revision": 0,
                },
                directory=self.state,
            )
            self.assertTrue(reply["ok"], reply)
            self.assertEqual(reply["data"]["revision"], 1)
            self.assertEqual(reply["data"]["preset"], "readonly")
            self.assertEqual(reply["data"]["policy"]["read"], "allow")
            self.assertEqual(reply["data"]["policy"]["write"], "deny")
            self.assertEqual(reply["data"]["policy"]["tasks"], {"test": "deny"})
            self.assertEqual(reply["data"]["policy"]["plugins"], {"web": "deny"})

            # Stale revision must fail with revision_conflict.
            stale = native_host.dispatch(
                {
                    "v": 1,
                    "op": "policy.applyPreset",
                    "projectId": "demo",
                    "connectionId": REMOTE_SECRET_CONNECTION_ID,
                    "preset": "standard",
                    "revision": 0,
                },
                directory=self.state,
            )
            self.assertFalse(stale["ok"])
            self.assertEqual(stale["error"]["code"], "revision_conflict")

            # Invalid preset must fail cleanly.
            bad = native_host.dispatch(
                {
                    "v": 1,
                    "op": "policy.applyPreset",
                    "projectId": "demo",
                    "connectionId": REMOTE_SECRET_CONNECTION_ID,
                    "preset": "godmode",
                    "revision": 1,
                },
                directory=self.state,
            )
            self.assertFalse(bad["ok"])
            self.assertEqual(bad["error"]["code"], "invalid_preset")

            # Dashboard returns permissionPresets catalog + inferred preset on each policy row.
            dash = native_host.dispatch({"v": 1, "op": "dashboard.get"}, directory=self.state)["data"]
            self.assertEqual([p["id"] for p in dash["permissionPresets"]], ["readonly", "standard", "full_trust"])
            self.assertEqual(dash["policies"][0]["preset"], "readonly")
            self.assertEqual(dash["proxyMode"], "none")

            # Upgrade to full_trust at revision 1.
            upgraded = native_host.dispatch(
                {
                    "v": 1,
                    "op": "policy.applyPreset",
                    "projectId": "demo",
                    "connectionId": REMOTE_SECRET_CONNECTION_ID,
                    "preset": "full_trust",
                    "revision": 1,
                },
                directory=self.state,
            )
            self.assertTrue(upgraded["ok"], upgraded)
            self.assertEqual(upgraded["data"]["preset"], "full_trust")

            # Custom policy.save flips inferred preset to "custom".
            custom_policy = dict(upgraded["data"]["policy"], delete="deny")
            saved = native_host.dispatch(
                {
                    "v": 1,
                    "op": "policy.save",
                    "projectId": "demo",
                    "policy": custom_policy,
                    "revision": 2,
                },
                directory=self.state,
            )
            self.assertTrue(saved["ok"], saved)
            self.assertEqual(saved["data"]["preset"], "custom")

            dash2 = native_host.dispatch({"v": 1, "op": "dashboard.get"}, directory=self.state)["data"]
            self.assertEqual(dash2["policies"][0]["preset"], "custom")

    def test_config_update_op_works_offline_and_validates_inputs(self):
        with patch("gemini_connect.native_host.health", return_value=(None, {})):
            upd = native_host.dispatch(
                {
                    "v": 1,
                    "op": "config.update",
                    "local_cli_approval": "desktop_approval",
                    "web_file_cards": "off",
                    "auto_continue": False,
                    "auto_continue_max": 5,
                },
                directory=self.state,
            )
            self.assertTrue(upd["ok"], upd)
            self.assertEqual(upd["data"]["autoContinue"], False)
            self.assertEqual(upd["data"]["autoContinueMax"], 5)
            cfg = gc_config.load_config(self.state)
            self.assertEqual(cfg["local_cli_approval"], "desktop_approval")
            self.assertEqual(cfg["web_file_cards"], "off")
            self.assertFalse(cfg["auto_continue"])
            self.assertEqual(cfg["auto_continue_max"], 5)

            bad_val = native_host.dispatch(
                {"v": 1, "op": "config.update", "web_file_cards": "bogus"},
                directory=self.state,
            )
            self.assertFalse(bad_val["ok"])
            self.assertEqual(bad_val["error"]["code"], "invalid_request")

            for invalid_max in (0, 21, True, "5"):
                bad_max = native_host.dispatch(
                    {"v": 1, "op": "config.update", "auto_continue_max": invalid_max},
                    directory=self.state,
                )
                self.assertFalse(bad_max["ok"], invalid_max)
                self.assertEqual(bad_max["error"]["code"], "invalid_request")
            bad_enabled = native_host.dispatch(
                {"v": 1, "op": "config.update", "auto_continue": "yes"},
                directory=self.state,
            )
            self.assertFalse(bad_enabled["ok"])
            self.assertEqual(bad_enabled["error"]["code"], "invalid_request")

            empty = native_host.dispatch({"v": 1, "op": "config.update"}, directory=self.state)
            self.assertFalse(empty["ok"])
            self.assertEqual(empty["error"]["code"], "invalid_request")


if __name__ == "__main__":
    unittest.main()
