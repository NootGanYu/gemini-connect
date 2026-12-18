"""Tests for unified configuration, token management, and non-destructive legacy migration."""
from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
import unittest
from unittest.mock import patch

from gemini_connect import config as gc_config
from gemini_connect import owner_auth
from gemini_connect.settings import DEFAULT_PORT, legacy_state_dir, port_number, write_json


class UnifiedConfigTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.state = self.root / "state"

    def test_defaults_when_uninitialized(self):
        cfg = gc_config.load_config(self.state)
        self.assertEqual(
            cfg,
            {
                "local_port": None,
                "remote_enabled": False,
                "remote_auth": "secret-url",
                "proxy_mode": "none",
                "origin": "",
                "tunnel_token": "",
                "web_file_cards": "auto",
                "local_cli_approval": "delegate_cli",
                "auto_continue": True,
                "auto_continue_max": 3,
            },
        )
        self.assertEqual(port_number(cfg["local_port"]), DEFAULT_PORT)
        self.assertFalse(self.state.exists())

    def test_save_and_reload_atomic_patch_and_full_replace(self):
        saved = gc_config.save_config(
            self.state,
            {
                "local_port": 48123,
                "remote_enabled": True,
                "remote_auth": "oauth",
                "proxy_mode": "self_hosted",
                "origin": "https://mcp.example.com/",
                "web_file_cards": "off",
                "local_cli_approval": "desktop_approval",
                "auto_continue": False,
                "auto_continue_max": 5,
            },
        )
        self.assertEqual(saved["local_port"], 48123)
        self.assertTrue(saved["remote_enabled"])
        self.assertEqual(saved["remote_auth"], "oauth")
        self.assertEqual(saved["proxy_mode"], "self_hosted")
        # Trailing slash normalized away
        self.assertEqual(saved["origin"], "https://mcp.example.com")
        self.assertEqual(saved["web_file_cards"], "off")
        self.assertEqual(saved["local_cli_approval"], "desktop_approval")
        self.assertFalse(saved["auto_continue"])
        self.assertEqual(saved["auto_continue_max"], 5)

        # Partial patch preserves existing fields
        patched = gc_config.save_config(self.state, {"web_file_cards": "on"})
        self.assertEqual(patched["web_file_cards"], "on")
        self.assertEqual(patched["origin"], "https://mcp.example.com")
        self.assertEqual(patched["local_port"], 48123)
        self.assertEqual(gc_config.load_config(self.state), patched)

        if os.name != "nt":
            mode = stat.S_IMODE((self.state / "config.json").stat().st_mode)
            self.assertEqual(mode, 0o600)

        # Full replace resets omitted fields to defaults
        replaced = gc_config.save_config(self.state, {"remote_enabled": False}, replace=True)
        self.assertEqual(replaced["proxy_mode"], "none")
        self.assertEqual(replaced["remote_auth"], "secret-url")
        self.assertIsNone(replaced["local_port"])

    def test_validation_rejects_invalid_fields_without_overwriting(self):
        gc_config.save_config(self.state, {"local_port": 47645, "web_file_cards": "on"})
        before = (self.state / "config.json").read_text(encoding="utf-8")

        bad_cases = [
            {"local_port": 80},
            {"local_port": 70000},
            {"local_port": True},
            {"local_port": "abc"},
            {"remote_enabled": "yes"},
            {"remote_auth": "basic"},
            {"proxy_mode": "ngrok"},
            {"web_file_cards": "always"},
            {"local_cli_approval": "auto"},
            {"auto_continue": "yes"},
            {"auto_continue_max": 0},
            {"auto_continue_max": 21},
            {"auto_continue_max": True},
            {"auto_continue_max": "3"},
            {"unknown_field": 123},
            # Origin required for cloudflare_named and self_hosted
            {"proxy_mode": "cloudflare_named", "origin": ""},
            {"proxy_mode": "self_hosted", "origin": ""},
            # Origin must be valid HTTPS without path/query/fragment/credentials
            {"proxy_mode": "self_hosted", "origin": "http://mcp.example.com"},
            {"proxy_mode": "self_hosted", "origin": "https://mcp.example.com/mcp"},
            {"proxy_mode": "self_hosted", "origin": "https://mcp.example.com//"},
            {"proxy_mode": "self_hosted", "origin": "https://mcp.example.com?a=1"},
            {"proxy_mode": "self_hosted", "origin": "https://mcp.example.com#frag"},
            {"proxy_mode": "self_hosted", "origin": "https://user:pass@mcp.example.com"},
            {"proxy_mode": "cloudflare_named", "origin": "https://"},
            {"proxy_mode": "none", "origin": "http://bad.example.com"},
            {"tunnel_token": "tok\nwith\nnewline"},
        ]
        for bad in bad_cases:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    gc_config.save_config(self.state, bad)

        # Config file unchanged after all failed saves
        self.assertEqual((self.state / "config.json").read_text(encoding="utf-8"), before)

    def test_legacy_desktop_prefs_fallback_reading(self):
        self.state.mkdir(parents=True)
        write_json(
            self.state / "desktop_prefs.json",
            {
                "mode": "tunnel",
                "authMode": "oauth",
                "origin": "https://fixed.example.com/",
                "tunnelToken": "cf-token-123",
                "port": 49000,
            },
        )
        cfg = gc_config.load_config(self.state)
        self.assertEqual(cfg["local_port"], 49000)
        self.assertTrue(cfg["remote_enabled"])
        self.assertEqual(cfg["remote_auth"], "oauth")
        self.assertEqual(cfg["proxy_mode"], "cloudflare_named")
        self.assertEqual(cfg["origin"], "https://fixed.example.com")
        self.assertEqual(cfg["tunnel_token"], "cf-token-123")
        self.assertEqual(cfg["web_file_cards"], "auto")
        self.assertEqual(cfg["local_cli_approval"], "delegate_cli")

        # Quick tunnel without tunnelToken
        write_json(
            self.state / "desktop_prefs.json",
            {"mode": "tunnel", "authMode": "secret-url", "origin": "", "tunnelToken": "", "port": None},
        )
        quick = gc_config.load_config(self.state)
        self.assertEqual(quick["proxy_mode"], "cloudflare_quick")
        self.assertTrue(quick["remote_enabled"])
        self.assertEqual(quick["remote_auth"], "secret-url")

        # Serve mode with self-hosted origin vs local-only
        write_json(
            self.state / "desktop_prefs.json",
            {"mode": "serve", "authMode": "secret-url", "origin": "https://self.example.com", "port": 47645},
        )
        self_hosted = gc_config.load_config(self.state)
        self.assertEqual(self_hosted["proxy_mode"], "self_hosted")
        self.assertTrue(self_hosted["remote_enabled"])

        write_json(
            self.state / "desktop_prefs.json",
            {"mode": "serve", "authMode": "secret-url", "origin": "", "port": 47645},
        )
        local_only = gc_config.load_config(self.state)
        self.assertEqual(local_only["proxy_mode"], "none")
        self.assertFalse(local_only["remote_enabled"])

    def test_corrupted_config_json_falls_back_to_defaults(self):
        self.state.mkdir(parents=True)
        (self.state / "config.json").write_text("{not valid json", encoding="utf-8")
        self.assertEqual(gc_config.load_config(self.state), gc_config.DEFAULT_CONFIG)


class TokenManagementTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.state = Path(self._tmp.name).resolve() / "state"

    def test_local_token_read_ensure_rotate_and_permissions(self):
        self.assertIsNone(gc_config.read_local_token(self.state))
        self.assertFalse(self.state.exists())

        first = gc_config.ensure_local_token(self.state)
        self.assertGreaterEqual(len(first), 32)
        self.assertRegex(first, r"^[A-Za-z0-9_-]{32,}$")
        self.assertEqual(gc_config.read_local_token(self.state), first)
        self.assertEqual(gc_config.ensure_local_token(self.state), first)

        token_file = self.state / gc_config.LOCAL_TOKEN_FILENAME
        self.assertTrue(token_file.is_file())
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(token_file.stat().st_mode), 0o600)

        rotated = gc_config.ensure_local_token(self.state, rotate=True)
        self.assertNotEqual(rotated, first)
        self.assertGreaterEqual(len(rotated), 32)
        self.assertEqual(gc_config.read_local_token(self.state), rotated)

    def test_secret_url_token_ensure_rotate_custom_and_owner_auth_compat(self):
        self.assertIsNone(gc_config.read_secret_url_token(self.state))

        generated = gc_config.ensure_secret_url_token(self.state)
        self.assertGreaterEqual(len(generated), 32)
        self.assertEqual(owner_auth.ensure_secret_url_token(self.state), generated)

        if os.name != "nt":
            mode = stat.S_IMODE((self.state / "secret_url.json").stat().st_mode)
            self.assertEqual(mode, 0o600)

        rotated = owner_auth.ensure_secret_url_token(self.state, rotate=True)
        self.assertNotEqual(rotated, generated)
        self.assertEqual(gc_config.read_secret_url_token(self.state), rotated)

        custom = "Custom_Secret-Token_0123456789ABCDEF"
        saved = gc_config.ensure_secret_url_token(self.state, custom_token=custom)
        self.assertEqual(saved, custom)
        self.assertEqual(gc_config.ensure_secret_url_token(self.state), custom)

        # Invalid custom tokens must be rejected without clobbering existing token
        for bad in ("too-short", "x" * 31, "a" * 32 + " space", "a" * 32 + "/slash", "a" * 32 + "?q=1", ""):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    gc_config.ensure_secret_url_token(self.state, custom_token=bad)
        self.assertEqual(gc_config.read_secret_url_token(self.state), custom)


class LegacyStateMigrationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.legacy = self.root / "legacy_bridge"
        self.target = self.root / "new_connect"

    def _create_sqlite(self, path: Path, table: str, row: tuple[str, str], *, wal: bool = False) -> None:
        conn = sqlite3.connect(path)
        try:
            if wal:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA wal_autocheckpoint=0")
            conn.execute(f"CREATE TABLE {table} (k TEXT PRIMARY KEY, v TEXT)")
            conn.execute(f"INSERT INTO {table} VALUES (?, ?)", row)
            conn.commit()
        finally:
            conn.close()

    def _populate_legacy(self) -> None:
        self.legacy.mkdir(parents=True, exist_ok=True)
        write_json(
            self.legacy / "projects.json",
            {"default": "demo", "projects": {"demo": {"root": str(self.root), "tasks": {}, "instructions": []}}},
        )
        self._create_sqlite(self.legacy / "control.sqlite3", "meta", ("migrated_key", "wal_value"), wal=True)
        self._create_sqlite(self.legacy / "owner.sqlite3", "records", ("tok_key", "tok_val"))
        write_json(self.legacy / "secret_url.json", {"token": "LegacySecretToken_0123456789abcdef", "createdAt": 123})
        write_json(self.legacy / "ui_prefs.json", {"uiLang": "zh-CN"})
        write_json(
            self.legacy / "desktop_prefs.json",
            {
                "mode": "serve",
                "authMode": "secret-url",
                "origin": "https://legacy.example.com",
                "tunnelToken": "",
                "port": 47890,
            },
        )
        # Transient runtime file must not be migrated
        write_json(self.legacy / "runtime.json", {"port": 47890, "nonce": "ephemeral"})

    def test_legacy_state_dir_resolution_per_platform(self):
        fake_home = self.root / "home"
        self.assertEqual(
            legacy_state_dir(platform="darwin", env={}, home=fake_home),
            fake_home / "Library/Application Support/Gemini Bridge",
        )
        self.assertEqual(
            legacy_state_dir(platform="win32", env={"LOCALAPPDATA": str(self.root / "AppLocal")}, home=fake_home),
            self.root / "AppLocal" / "GeminiBridge",
        )
        self.assertEqual(
            legacy_state_dir(platform="linux", env={"XDG_STATE_HOME": str(self.root / "xdg")}, home=fake_home),
            self.root / "xdg" / "gemini-bridge",
        )
        self.assertEqual(
            legacy_state_dir(platform="linux", env={}, home=fake_home),
            fake_home / ".local/state/gemini-bridge",
        )
        override = self.root / "custom-legacy"
        self.assertEqual(
            legacy_state_dir(platform="darwin", env={"GEMINI_BRIDGE_STATE_DIR": str(override)}, home=fake_home),
            override.resolve(),
        )

    def test_non_destructive_one_time_migration_copies_core_files_and_preserves_legacy(self):
        self._populate_legacy()
        before_snapshot = {
            p.name: p.read_bytes() for p in sorted(self.legacy.iterdir()) if p.is_file()
        }

        result = gc_config.migrate_legacy_state(self.target, legacy_dir=self.legacy)
        self.assertTrue(result["migrated"], result)
        self.assertEqual(result["reason"], "migrated")
        self.assertEqual(
            set(result["copied"]),
            {"projects.json", "control.sqlite3", "owner.sqlite3", "secret_url.json", "ui_prefs.json", "desktop_prefs.json"},
        )
        self.assertFalse((self.target / "runtime.json").exists())

        # Marker file written with source & timestamp
        marker = self.target / gc_config.MIGRATION_MARKER_FILENAME
        self.assertTrue(marker.is_file())
        marker_data = json.loads(marker.read_text(encoding="utf-8"))
        self.assertEqual(Path(marker_data["source"]).resolve(), self.legacy.resolve())
        self.assertIsInstance(marker_data["migratedAt"], int)

        # Verify SQLite databases including WAL rows arrived intact
        with closing(sqlite3.connect(self.target / "control.sqlite3")) as conn:
            self.assertEqual(conn.execute("SELECT k, v FROM meta").fetchall(), [("migrated_key", "wal_value")])
        with closing(sqlite3.connect(self.target / "owner.sqlite3")) as conn:
            self.assertEqual(conn.execute("SELECT k, v FROM records").fetchall(), [("tok_key", "tok_val")])

        # Verify JSON files and unified config view
        self.assertEqual(gc_config.read_secret_url_token(self.target), "LegacySecretToken_0123456789abcdef")
        migrated_cfg = gc_config.load_config(self.target)
        self.assertEqual(migrated_cfg["local_port"], 47890)
        self.assertEqual(migrated_cfg["proxy_mode"], "self_hosted")
        self.assertEqual(migrated_cfg["origin"], "https://legacy.example.com")

        if os.name != "nt":
            for sensitive in ("secret_url.json", "control.sqlite3", "owner.sqlite3"):
                mode = stat.S_IMODE((self.target / sensitive).stat().st_mode)
                self.assertEqual(mode, 0o600, sensitive)

        # Legacy directory must remain 100% untouched (no deletions, no edits, no new -shm files)
        after_snapshot = {
            p.name: p.read_bytes() for p in sorted(self.legacy.iterdir()) if p.is_file()
        }
        self.assertEqual(after_snapshot, before_snapshot)

        # Second call is a no-op because marker exists
        second = gc_config.migrate_legacy_state(self.target, legacy_dir=self.legacy)
        self.assertFalse(second["migrated"])
        self.assertEqual(second["reason"], "already_migrated")

    def test_migration_skips_when_target_already_has_key_data(self):
        self._populate_legacy()
        for existing_file in ("projects.json", "control.sqlite3", "owner.sqlite3", "config.json", "secret_url.json"):
            with self.subTest(existing_file=existing_file):
                target = self.root / f"initialized_{existing_file.replace('.', '_')}"
                target.mkdir(parents=True)
                sentinel = b"existing-owner-data"
                (target / existing_file).write_bytes(sentinel)

                result = gc_config.migrate_legacy_state(target, legacy_dir=self.legacy)
                self.assertFalse(result["migrated"])
                self.assertEqual(result["reason"], "target_initialized")
                self.assertEqual((target / existing_file).read_bytes(), sentinel)
                self.assertFalse((target / gc_config.MIGRATION_MARKER_FILENAME).exists())

    def test_migration_skips_when_legacy_missing_empty_or_same_dir(self):
        missing = gc_config.migrate_legacy_state(self.target, legacy_dir=self.root / "does_not_exist")
        self.assertFalse(missing["migrated"])
        self.assertEqual(missing["reason"], "legacy_not_found")
        self.assertFalse(self.target.exists())

        empty_legacy = self.root / "empty_legacy"
        empty_legacy.mkdir()
        (empty_legacy / "unrelated.txt").write_text("hi")
        empty = gc_config.migrate_legacy_state(self.target, legacy_dir=empty_legacy)
        self.assertFalse(empty["migrated"])
        self.assertEqual(empty["reason"], "legacy_empty")
        self.assertFalse(self.target.exists())

        self._populate_legacy()
        same = gc_config.migrate_legacy_state(self.legacy, legacy_dir=self.legacy)
        self.assertFalse(same["migrated"])
        self.assertEqual(same["reason"], "same_directory")

    def test_migration_supports_env_var_legacy_dir_injection(self):
        self._populate_legacy()
        with patch.dict(os.environ, {"GEMINI_BRIDGE_STATE_DIR": str(self.legacy)}):
            result = gc_config.migrate_legacy_state(self.target)
        self.assertTrue(result["migrated"], result)
        self.assertTrue((self.target / "projects.json").is_file())

    def test_path_guard_still_blocks_protected_system_paths_with_resolved_root(self):
        from gemini_connect.files import build_path_guard

        if os.name == "nt":
            self.skipTest("POSIX protected path test")
        guard, _ = build_path_guard(Path("/"), self.target)
        for blocked_path in ("/etc/hosts", "/private/etc/hosts", str(Path.home() / "Library")):
            with self.subTest(blocked_path=blocked_path):
                with self.assertRaises(PermissionError):
                    guard(blocked_path)


if __name__ == "__main__":
    unittest.main()
