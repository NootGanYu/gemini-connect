"""Offline isolated tests for Gemini CLI integration and cross-platform autostart."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import plistlib
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from gemini_connect import autostart
from gemini_connect import cli
from gemini_connect import cli_integration
from gemini_connect import config as gc_config
from gemini_connect.i18n import t
from gemini_connect.owner_auth import LOCAL_MCP_PATH
from gemini_connect.settings import DEFAULT_PORT, state_lock


class GeminiCliIntegrationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.state = self.root / "state"
        self.home = self.root / "home"
        self.settings_path = self.home / ".gemini" / "settings.json"

    def test_status_on_uninitialized_state_is_read_only_and_reports_not_configured(self):
        status = cli_integration.gemini_cli_status(self.state, settings_path=self.settings_path)
        self.assertFalse(status["configured"])
        self.assertFalse(status["in_sync"])
        self.assertFalse(status["settings_exists"])
        self.assertEqual(status["status"], "not_configured")
        self.assertEqual(status["settings_path"], str(self.settings_path))
        self.assertEqual(status["endpoint"], f"http://127.0.0.1:{DEFAULT_PORT}{LOCAL_MCP_PATH}")
        self.assertIsNone(status["configured_endpoint"])
        self.assertFalse(status["local_token_configured"])
        # Must not create state files or settings file on read-only status check.
        self.assertFalse(self.state.exists())
        self.assertFalse(self.settings_path.exists())

    def test_install_creates_settings_with_streamable_http_and_restricted_permissions(self):
        result = cli_integration.install_gemini_cli(
            self.state,
            settings_path=self.settings_path,
            env={},
        )
        self.assertTrue(result["configured"])
        self.assertTrue(result["in_sync"])
        self.assertTrue(result["changed"])
        self.assertEqual(result["action"], "installed")
        self.assertEqual(result["endpoint"], f"http://127.0.0.1:{DEFAULT_PORT}{LOCAL_MCP_PATH}")

        token = gc_config.read_local_token(self.state)
        self.assertIsNotNone(token)
        # Plaintext token must never appear in the structured return payload.
        self.assertNotIn(token, json.dumps(result))

        raw = json.loads(self.settings_path.read_text(encoding="utf-8"))
        entry = raw["mcpServers"]["gemini-connect"]
        self.assertEqual(entry["httpUrl"], f"http://127.0.0.1:{DEFAULT_PORT}{LOCAL_MCP_PATH}")
        self.assertNotIn("url", entry)
        self.assertEqual(entry["headers"]["Authorization"], f"Bearer {token}")

        if os.name != "nt":
            mode = stat.S_IMODE(self.settings_path.stat().st_mode)
            self.assertEqual(mode, 0o600)

        status = cli_integration.gemini_cli_status(self.state, settings_path=self.settings_path, env={})
        self.assertTrue(status["configured"])
        self.assertTrue(status["in_sync"])
        self.assertTrue(status["endpoint_in_sync"])
        self.assertTrue(status["token_in_sync"])
        self.assertEqual(status["status"], "synced")
        self.assertNotIn(token, json.dumps(status))

    def test_install_non_destructively_merges_and_preserves_other_settings_and_servers(self):
        self.settings_path.parent.mkdir(parents=True, exist_ok=True)
        existing = {
            "theme": "GitHub",
            "selectedAuthType": "oauth-personal",
            "mcpServers": {
                "other-server": {
                    "command": "npx",
                    "args": ["-y", "@example/mcp"],
                },
                "gemini-connect": {
                    "url": "http://127.0.0.1:9999/sse",
                    "timeout": 15000,
                    "headers": {
                        "X-Custom": "keep-me",
                        "Authorization": "Bearer stale-token",
                    },
                },
            },
        }
        self.settings_path.write_text(json.dumps(existing, indent=2), encoding="utf-8")
        gc_config.save_config(self.state, {"local_port": 48111})

        res = cli_integration.install_gemini_cli(self.state, settings_path=self.settings_path, env={})
        self.assertTrue(res["changed"])
        self.assertEqual(res["action"], "updated")
        self.assertEqual(res["endpoint"], f"http://127.0.0.1:48111{LOCAL_MCP_PATH}")

        updated = json.loads(self.settings_path.read_text(encoding="utf-8"))
        self.assertEqual(updated["theme"], "GitHub")
        self.assertEqual(updated["selectedAuthType"], "oauth-personal")
        self.assertEqual(updated["mcpServers"]["other-server"], existing["mcpServers"]["other-server"])

        entry = updated["mcpServers"]["gemini-connect"]
        token = gc_config.read_local_token(self.state)
        self.assertEqual(entry["httpUrl"], f"http://127.0.0.1:48111{LOCAL_MCP_PATH}")
        self.assertNotIn("url", entry)
        self.assertEqual(entry["timeout"], 15000)
        self.assertEqual(entry["headers"]["X-Custom"], "keep-me")
        self.assertEqual(entry["headers"]["Authorization"], f"Bearer {token}")

    def test_install_is_idempotent_and_refreshes_on_port_or_token_change(self):
        first = cli_integration.install_gemini_cli(self.state, settings_path=self.settings_path, env={})
        self.assertTrue(first["changed"])
        second = cli_integration.install_gemini_cli(self.state, settings_path=self.settings_path, env={})
        self.assertFalse(second["changed"])
        self.assertEqual(second["action"], "unchanged")

        # Change local_port in unified config -> status detects out_of_sync
        gc_config.save_config(self.state, {"local_port": 48222})
        drift = cli_integration.gemini_cli_status(self.state, settings_path=self.settings_path, env={})
        self.assertTrue(drift["configured"])
        self.assertFalse(drift["in_sync"])
        self.assertFalse(drift["endpoint_in_sync"])
        self.assertTrue(drift["token_in_sync"])
        self.assertEqual(drift["status"], "out_of_sync")

        # Re-running install refreshes endpoint in place
        refreshed = cli_integration.install_gemini_cli(self.state, settings_path=self.settings_path, env={})
        self.assertTrue(refreshed["changed"])
        self.assertTrue(refreshed["in_sync"])
        self.assertEqual(refreshed["endpoint"], f"http://127.0.0.1:48222{LOCAL_MCP_PATH}")

        # Rotating local token -> status detects token mismatch
        old_token = gc_config.read_local_token(self.state)
        new_token = gc_config.ensure_local_token(self.state, rotate=True)
        self.assertNotEqual(old_token, new_token)
        token_drift = cli_integration.gemini_cli_status(self.state, settings_path=self.settings_path, env={})
        self.assertFalse(token_drift["in_sync"])
        self.assertTrue(token_drift["endpoint_in_sync"])
        self.assertFalse(token_drift["token_in_sync"])

        # Re-running install updates token in place
        resynced = cli_integration.install_gemini_cli(self.state, settings_path=self.settings_path, env={})
        self.assertTrue(resynced["changed"])
        self.assertTrue(resynced["in_sync"])
        stored = json.loads(self.settings_path.read_text(encoding="utf-8"))
        self.assertEqual(stored["mcpServers"]["gemini-connect"]["headers"]["Authorization"], f"Bearer {new_token}")

    def test_uninstall_removes_only_gemini_connect_and_is_idempotent(self):
        # Missing file is idempotent
        absent = cli_integration.uninstall_gemini_cli(self.state, settings_path=self.settings_path, env={})
        self.assertFalse(absent["removed"])
        self.assertEqual(absent["action"], "not_configured")
        self.assertFalse(self.settings_path.exists())

        self.settings_path.parent.mkdir(parents=True, exist_ok=True)
        self.settings_path.write_text(
            json.dumps({"theme": "Default", "mcpServers": {"keep-me": {"httpUrl": "https://example.test/mcp"}}}),
            encoding="utf-8",
        )
        cli_integration.install_gemini_cli(self.state, settings_path=self.settings_path, env={})
        removed = cli_integration.uninstall_gemini_cli(self.state, settings_path=self.settings_path, env={})
        self.assertTrue(removed["removed"])
        self.assertFalse(removed["configured"])
        self.assertEqual(removed["action"], "removed")

        remaining = json.loads(self.settings_path.read_text(encoding="utf-8"))
        self.assertEqual(remaining["theme"], "Default")
        self.assertIn("keep-me", remaining["mcpServers"])
        self.assertNotIn("gemini-connect", remaining["mcpServers"])

        # Second uninstall is idempotent
        again = cli_integration.uninstall_gemini_cli(self.state, settings_path=self.settings_path, env={})
        self.assertFalse(again["removed"])
        self.assertEqual(again["action"], "not_configured")

    def test_corrupted_json_and_invalid_mcp_servers_raise_clear_errors(self):
        self.settings_path.parent.mkdir(parents=True, exist_ok=True)

        # Malformed JSON
        self.settings_path.write_text("{not valid json", encoding="utf-8")
        for fn in (
            cli_integration.install_gemini_cli,
            cli_integration.gemini_cli_status,
            cli_integration.uninstall_gemini_cli,
        ):
            with self.assertRaises(ValueError) as ctx:
                fn(self.state, settings_path=self.settings_path, env={})
            self.assertIn("JSON", str(ctx.exception))
        self.assertEqual(self.settings_path.read_text(encoding="utf-8"), "{not valid json")

        # Root is not an object
        self.settings_path.write_text("[]", encoding="utf-8")
        with self.assertRaises(ValueError):
            cli_integration.install_gemini_cli(self.state, settings_path=self.settings_path, env={})

        # mcpServers is not an object
        self.settings_path.write_text(json.dumps({"mcpServers": ["bad"]}), encoding="utf-8")
        for fn in (
            cli_integration.install_gemini_cli,
            cli_integration.gemini_cli_status,
            cli_integration.uninstall_gemini_cli,
        ):
            with self.assertRaises(ValueError) as ctx:
                fn(self.state, settings_path=self.settings_path, env={})
            self.assertIn("mcpServers", str(ctx.exception))

    def test_default_settings_path_respects_home_and_env_override(self):
        default_path = cli_integration.default_gemini_cli_settings_path(home=self.home, env={})
        self.assertEqual(default_path, self.home / ".gemini" / "settings.json")

        override = self.root / "custom-gemini-settings.json"
        env_path = cli_integration.default_gemini_cli_settings_path(
            home=self.home,
            env={"GEMINI_CLI_SETTINGS_PATH": str(override)},
        )
        self.assertEqual(env_path, override)

    def test_install_tightens_loose_permissions_even_when_unchanged_and_validates_name(self):
        cli_integration.install_gemini_cli(self.state, settings_path=self.settings_path, env={})
        if os.name != "nt":
            os.chmod(self.settings_path, 0o644)
            res = cli_integration.install_gemini_cli(self.state, settings_path=self.settings_path, env={})
            self.assertFalse(res["changed"])
            self.assertEqual(stat.S_IMODE(self.settings_path.stat().st_mode), 0o600)

        with self.assertRaises(ValueError):
            cli_integration.install_gemini_cli(
                self.state,
                settings_path=self.settings_path,
                server_name="../evil",
                env={},
            )

    def test_install_reports_token_rotation_without_leaking_token(self):
        first = cli_integration.install_gemini_cli(self.state, settings_path=self.settings_path, env={})
        self.assertFalse(first["token_rotated"])
        self.assertFalse(first["restart_required"])
        original_token = gc_config.read_local_token(self.state)
        self.assertIsNotNone(original_token)
        self.assertNotIn(original_token, json.dumps(first))

        rotated = cli_integration.install_gemini_cli(
            self.state,
            settings_path=self.settings_path,
            rotate_token=True,
            env={},
        )
        self.assertTrue(rotated["token_rotated"])
        self.assertTrue(rotated["restart_required"])
        new_token = gc_config.read_local_token(self.state)
        self.assertNotEqual(original_token, new_token)
        self.assertNotIn(original_token, json.dumps(rotated))
        self.assertNotIn(new_token, json.dumps(rotated))

        # A subsequent plain install keeps the token and does not ask for a restart.
        unchanged = cli_integration.install_gemini_cli(self.state, settings_path=self.settings_path, env={})
        self.assertFalse(unchanged["token_rotated"])
        self.assertFalse(unchanged["restart_required"])
        self.assertEqual(gc_config.read_local_token(self.state), new_token)

    def test_first_install_with_rotate_token_is_not_reported_as_rotation(self):
        # No previous token exists: generating the initial token is not a rotation
        # and must not ask the user to restart a daemon that never held one.
        first = cli_integration.install_gemini_cli(
            self.state,
            settings_path=self.settings_path,
            rotate_token=True,
            env={},
        )
        self.assertFalse(first["token_rotated"])
        self.assertFalse(first["restart_required"])
        token = gc_config.read_local_token(self.state)
        self.assertIsNotNone(token)
        self.assertNotIn(token, json.dumps(first))


class FakeLaunchctlRunner:
    def __init__(self, *, loaded: bool = False, fail_bootstrap: bool = False):
        self.loaded = loaded
        self.fail_bootstrap = fail_bootstrap
        self.calls: list[list[str]] = []

    def __call__(self, argv):
        cmd = list(argv)
        self.calls.append(cmd)
        if len(cmd) >= 2 and cmd[0] == "launchctl":
            sub = cmd[1]
            if sub == "bootout":
                was_loaded = self.loaded
                self.loaded = False
                return subprocess.CompletedProcess(cmd, 0 if was_loaded else 3, "", "" if was_loaded else "No such process")
            if sub == "bootstrap":
                if self.fail_bootstrap:
                    return subprocess.CompletedProcess(cmd, 5, "", "Bootstrap failed: 5: Input/output error")
                self.loaded = True
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if sub == "print":
                if self.loaded:
                    return subprocess.CompletedProcess(cmd, 0, "state = running\n", "")
                return subprocess.CompletedProcess(cmd, 113, "", "Could not find service")
        return subprocess.CompletedProcess(cmd, 1, "", f"unexpected command: {cmd}")


class AutostartTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.state = self.root / "state"
        self.launch_agents = self.root / "Library" / "LaunchAgents"
        self.fake_bin = self.root / "venv" / "bin" / "gemini-connect"
        self.fake_bin.parent.mkdir(parents=True, exist_ok=True)
        self.fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")

    def test_macos_install_status_and_uninstall_lifecycle(self):
        runner = FakeLaunchctlRunner(loaded=False)
        initial = autostart.autostart_status(
            self.state,
            platform="darwin",
            launch_agents_dir=self.launch_agents,
            executable=self.fake_bin,
            runner=runner,
            uid=501,
        )
        self.assertTrue(initial["supported"])
        self.assertEqual(initial["backend"], "launchd")
        self.assertFalse(initial["installed"])
        self.assertFalse(initial["loaded"])
        self.assertFalse(initial["in_sync"])
        self.assertEqual(initial["status"], "not_installed")
        self.assertFalse(self.launch_agents.exists())

        installed = autostart.install_autostart(
            self.state,
            platform="darwin",
            launch_agents_dir=self.launch_agents,
            executable=self.fake_bin,
            port=48321,
            runner=runner,
            uid=501,
        )
        self.assertTrue(installed["supported"])
        self.assertTrue(installed["installed"])
        self.assertTrue(installed["loaded"])
        self.assertTrue(installed["in_sync"])
        self.assertEqual(installed["status"], "active")
        self.assertEqual(installed["label"], autostart.DEFAULT_LAUNCHD_LABEL)

        plist_path = self.launch_agents / f"{autostart.DEFAULT_LAUNCHD_LABEL}.plist"
        self.assertTrue(plist_path.is_file())
        self.assertEqual(installed["plist_path"], str(plist_path))
        self.assertTrue((self.state / "logs").is_dir())

        plist = plistlib.loads(plist_path.read_bytes())
        self.assertEqual(plist["Label"], autostart.DEFAULT_LAUNCHD_LABEL)
        self.assertEqual(plist["ProgramArguments"], [str(self.fake_bin), "serve", "--port", "48321"])
        self.assertEqual(plist["EnvironmentVariables"]["GEMINI_CONNECT_STATE_DIR"], str(self.state))
        self.assertTrue(plist["RunAtLoad"])
        self.assertEqual(plist["KeepAlive"], {"SuccessfulExit": False})
        self.assertEqual(plist["StandardOutPath"], str(self.state / "logs" / "daemon.stdout.log"))
        self.assertEqual(plist["StandardErrorPath"], str(self.state / "logs" / "daemon.stderr.log"))

        self.assertIn(["launchctl", "bootstrap", "gui/501", str(plist_path)], runner.calls)

        active = autostart.autostart_status(
            self.state,
            platform="darwin",
            launch_agents_dir=self.launch_agents,
            executable=self.fake_bin,
            port=48321,
            runner=runner,
            uid=501,
        )
        self.assertEqual(active["status"], "active")
        self.assertTrue(active["installed"])
        self.assertTrue(active["loaded"])
        self.assertTrue(active["in_sync"])

        # Simulate service unloaded while plist remains
        runner.loaded = False
        unloaded = autostart.autostart_status(
            self.state,
            platform="darwin",
            launch_agents_dir=self.launch_agents,
            executable=self.fake_bin,
            port=48321,
            runner=runner,
            uid=501,
        )
        self.assertEqual(unloaded["status"], "installed_not_loaded")
        self.assertTrue(unloaded["installed"])
        self.assertFalse(unloaded["loaded"])
        self.assertTrue(unloaded["in_sync"])

        # Simulate executable change -> out_of_sync
        other_bin = self.root / "other" / "gemini-connect"
        drift = autostart.autostart_status(
            self.state,
            platform="darwin",
            launch_agents_dir=self.launch_agents,
            executable=other_bin,
            port=48321,
            runner=runner,
            uid=501,
        )
        self.assertEqual(drift["status"], "out_of_sync")
        self.assertTrue(drift["installed"])
        self.assertFalse(drift["in_sync"])

        # Uninstall removes plist and calls bootout
        runner.loaded = True
        removed = autostart.uninstall_autostart(
            self.state,
            platform="darwin",
            launch_agents_dir=self.launch_agents,
            runner=runner,
            uid=501,
        )
        self.assertTrue(removed["removed"])
        self.assertFalse(removed["installed"])
        self.assertFalse(removed["loaded"])
        self.assertFalse(plist_path.exists())
        self.assertIn(["launchctl", "bootout", f"gui/501/{autostart.DEFAULT_LAUNCHD_LABEL}"], runner.calls)

        # Idempotent second uninstall
        again = autostart.uninstall_autostart(
            self.state,
            platform="darwin",
            launch_agents_dir=self.launch_agents,
            runner=runner,
            uid=501,
        )
        self.assertFalse(again["removed"])
        self.assertFalse(again["installed"])

    def test_macos_corrupted_plist_and_bootstrap_error(self):
        runner = FakeLaunchctlRunner(loaded=False)
        self.launch_agents.mkdir(parents=True, exist_ok=True)
        plist_path = self.launch_agents / f"{autostart.DEFAULT_LAUNCHD_LABEL}.plist"
        plist_path.write_text("not a valid plist", encoding="utf-8")

        corrupt = autostart.autostart_status(
            self.state,
            platform="darwin",
            launch_agents_dir=self.launch_agents,
            executable=self.fake_bin,
            runner=runner,
            uid=501,
        )
        self.assertTrue(corrupt["installed"])
        self.assertFalse(corrupt["in_sync"])
        self.assertEqual(corrupt["status"], "corrupted")

        failing_runner = FakeLaunchctlRunner(fail_bootstrap=True)
        with self.assertRaises(ValueError) as ctx:
            autostart.install_autostart(
                self.state,
                platform="darwin",
                launch_agents_dir=self.launch_agents,
                executable=self.fake_bin,
                runner=failing_runner,
                uid=501,
            )
        self.assertIn("launchctl bootstrap", str(ctx.exception))

    def test_windows_run_key_lifecycle_with_fake_registry(self):
        class FakeRegistry:
            HKEY_CURRENT_USER = "HKCU"
            KEY_READ = 1
            KEY_SET_VALUE = 2
            REG_SZ = 1

            def __init__(self):
                self.values: dict[tuple[str, str], str] = {}
                self.calls: list[tuple] = []

            class _Handle:
                def __init__(self, reg, key):
                    self.reg, self.key = reg, key

                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    return False

            def OpenKey(self, root, key, reserved, access):
                self.calls.append(("open", key, access))
                if root != "HKCU":
                    raise FileNotFoundError(key)
                return self._Handle(self, key)

            def CreateKeyEx(self, root, key, reserved, access):
                self.calls.append(("create", key, access))
                return self._Handle(self, key)

            def QueryValueEx(self, handle, name):
                if (handle.key, name) not in self.values:
                    raise FileNotFoundError(name)
                return self.values[(handle.key, name)], 1

            def SetValueEx(self, handle, name, reserved, kind, value):
                self.values[(handle.key, name)] = value

            def DeleteValue(self, handle, name):
                if (handle.key, name) not in self.values:
                    raise FileNotFoundError(name)
                del self.values[(handle.key, name)]

        registry = FakeRegistry()
        run_key = autostart.WindowsRunKeyBackend.RUN_KEY
        name = autostart.WindowsRunKeyBackend.VALUE_NAME
        status = autostart.autostart_status(
            self.state, platform="win32", executable=self.fake_bin, port=48123, registry=registry
        )
        self.assertTrue(status["supported"])
        self.assertEqual(status["backend"], "windows_run_key")
        self.assertEqual(status["status"], "not_installed")
        self.assertFalse(status["installed"])

        installed = autostart.install_autostart(
            self.state, platform="win32", executable=self.fake_bin, port=48123, registry=registry
        )
        self.assertTrue(installed["supported"])
        self.assertTrue(installed["installed"])
        self.assertTrue(installed["in_sync"])
        self.assertEqual(installed["status"], "active")
        stored = registry.values[(run_key, name)]
        self.assertIn(str(self.fake_bin), stored)
        self.assertIn('"app"', stored)
        self.assertIn('"--start-hidden"', stored)
        self.assertIn('"--port" "48123"', stored)

        active = autostart.autostart_status(
            self.state, platform="win32", executable=self.fake_bin, port=48123, registry=registry
        )
        self.assertEqual(active["status"], "active")
        self.assertTrue(active["in_sync"])

        # 端口或入口变化后应报告 out_of_sync。
        drift = autostart.autostart_status(
            self.state, platform="win32", executable=self.fake_bin, port=49999, registry=registry
        )
        self.assertEqual(drift["status"], "out_of_sync")
        self.assertFalse(drift["in_sync"])

        removed = autostart.uninstall_autostart(self.state, platform="win32", registry=registry)
        self.assertTrue(removed["removed"])
        self.assertFalse(removed["installed"])
        self.assertNotIn((run_key, name), registry.values)
        again = autostart.uninstall_autostart(self.state, platform="win32", registry=registry)
        self.assertFalse(again["removed"])

    def test_windows_backend_degrades_gracefully_without_winreg(self):
        # macOS/Linux 上的桌面伴侣可能以 platform=win32 展示 Windows 配置；
        # 没有 winreg 时应返回 error 状态，而不是让 ModuleNotFoundError 冒泡。
        import sys

        backend = autostart.WindowsRunKeyBackend(self.state, executable=self.fake_bin)
        with patch.dict(sys.modules, {"winreg": None}):
            result = backend.status()
        self.assertTrue(result["supported"])
        self.assertEqual(result["status"], "error")
        self.assertIn("winreg", result["message"])

    def test_unsupported_platforms_return_clear_response_without_side_effects(self):
        runner = FakeLaunchctlRunner()
        for plat in ("linux", "freebsd"):
            for fn in (
                autostart.autostart_status,
                autostart.install_autostart,
                autostart.uninstall_autostart,
            ):
                with self.subTest(platform=plat, fn=fn.__name__):
                    res = fn(
                        self.state,
                        platform=plat,
                        launch_agents_dir=self.launch_agents,
                        executable=self.fake_bin,
                        runner=runner,
                    )
                    self.assertFalse(res["supported"])
                    self.assertFalse(res["installed"])
                    self.assertFalse(res["loaded"])
                    self.assertEqual(res["platform"], plat)
                    self.assertEqual(res["status"], "unsupported")
                    self.assertTrue(res["message"])
                    self.assertTrue(res["docs_hint"])
        self.assertEqual(runner.calls, [])
        self.assertFalse(self.launch_agents.exists())

    def test_resolve_daemon_command_and_label_validation(self):
        # Fallback to installed venv bin when sys.executable sibling is absent
        venv_bin = self.state / "install" / "venv" / "bin" / "gemini-connect"
        venv_bin.parent.mkdir(parents=True, exist_ok=True)
        venv_bin.write_text("#!/bin/sh\n", encoding="utf-8")
        if os.name != "nt":
            venv_bin.chmod(0o700)
        with (
            patch("gemini_connect.autostart.sys.executable", str(self.root / "other-py" / "python3")),
            patch("gemini_connect.autostart.shutil.which", return_value=None),
        ):
            argv = autostart.resolve_daemon_command(self.state)
            self.assertEqual(argv, [str(venv_bin), "serve"])

        # Fallback to `python -m gemini_connect.cli serve` when no console script exists
        empty_state = self.root / "empty-state"
        fake_py = str(self.root / "other-py" / "python3")
        with (
            patch("gemini_connect.autostart.sys.executable", fake_py),
            patch("gemini_connect.autostart.shutil.which", return_value=None),
        ):
            argv = autostart.resolve_daemon_command(empty_state, port=49123)
            self.assertEqual(argv, [fake_py, "-m", "gemini_connect.cli", "serve", "--port", "49123"])

        # Windows autostart launches the desktop companion hidden in the tray via pythonw.exe.
        py_dir = self.root / "winpy"
        py_dir.mkdir()
        (py_dir / "python.exe").write_text("", encoding="utf-8")
        (py_dir / "pythonw.exe").write_text("", encoding="utf-8")
        with patch("gemini_connect.autostart.sys.executable", str(py_dir / "python.exe")):
            argv = autostart.resolve_windows_autostart_command(self.root / "win-empty", port=49124)
            self.assertEqual(
                argv,
                [str(py_dir / "pythonw.exe"), "-m", "gemini_connect.cli", "app", "--start-hidden", "--port", "49124"],
            )

        with self.assertRaises(ValueError):
            autostart.build_launchd_plist(self.state, label="../bad")


class CliSubcommandTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.state = self.root / "state"
        self.settings_path = self.root / "home" / ".gemini" / "settings.json"
        self.launch_agents = self.root / "home" / "Library" / "LaunchAgents"
        self.fake_bin = self.root / "venv" / "bin" / "gemini-connect"
        self.fake_bin.parent.mkdir(parents=True, exist_ok=True)
        self.fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")

    def _run_cli(self, argv: list[str], *, extra_env: dict[str, str] | None = None) -> tuple[int, str, str]:
        env = {"GEMINI_CONNECT_STATE_DIR": str(self.state)}
        if extra_env:
            env.update(extra_env)
        stdout = io.StringIO()
        stderr = io.StringIO()
        code = 0
        with patch.dict(os.environ, env, clear=False), redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                cli.main(argv)
            except SystemExit as exc:
                code = exc.code if isinstance(exc.code, int) else 1
        return code, stdout.getvalue(), stderr.getvalue()

    def test_cli_subcommand_help_and_install_status_uninstall_json_flow(self):
        code, out, _ = self._run_cli(["cli", "--help"])
        self.assertEqual(code, 0)
        self.assertIn("install", out)
        self.assertIn("status", out)
        self.assertIn("uninstall", out)

        # Install with explicit --port and --settings-path
        code, out, err = self._run_cli([
            "cli", "install",
            "--settings-path", str(self.settings_path),
            "--port", "48901",
            "--json",
        ])
        self.assertEqual(code, 0, msg=err)
        payload = json.loads(out)
        self.assertTrue(payload["configured"])
        self.assertTrue(payload["in_sync"])
        self.assertEqual(payload["endpoint"], f"http://127.0.0.1:48901{LOCAL_MCP_PATH}")
        token = gc_config.read_local_token(self.state)
        self.assertIsNotNone(token)
        self.assertNotIn(token, out)
        self.assertNotIn(token, err)

        # Status in human-readable text mode also never leaks plaintext token
        code, text_out, err = self._run_cli([
            "cli", "status",
            "--settings-path", str(self.settings_path),
            "--port", "48901",
        ])
        self.assertEqual(code, 0, msg=err)
        self.assertIn("48901", text_out)
        self.assertNotIn(token, text_out)

        # Status in JSON mode
        code, out, err = self._run_cli([
            "cli", "status",
            "--settings-path", str(self.settings_path),
            "--port", "48901",
            "--json",
        ])
        self.assertEqual(code, 0, msg=err)
        status_payload = json.loads(out)
        self.assertEqual(status_payload["status"], "synced")
        self.assertNotIn(token, out)

        # Uninstall in JSON mode
        code, out, err = self._run_cli([
            "cli", "uninstall",
            "--settings-path", str(self.settings_path),
            "--json",
        ])
        self.assertEqual(code, 0, msg=err)
        removed_payload = json.loads(out)
        self.assertTrue(removed_payload["removed"])
        self.assertFalse(removed_payload["configured"])

        # Corrupted settings exits non-zero with clear error
        self.settings_path.write_text("{corrupt", encoding="utf-8")
        code, _, err = self._run_cli(["cli", "status", "--settings-path", str(self.settings_path)])
        self.assertEqual(code, 1)
        self.assertIn("JSON", err)

    def test_autostart_subcommand_help_macos_and_windows(self):
        code, out, _ = self._run_cli(["autostart", "--help"])
        self.assertEqual(code, 0)
        self.assertIn("install", out)
        self.assertIn("status", out)
        self.assertIn("uninstall", out)

        runner = FakeLaunchctlRunner(loaded=False)

        def fake_backend(directory=None, *, platform=None, label=autostart.DEFAULT_LAUNCHD_LABEL, port=None, **_):
            return autostart.MacOSLaunchdBackend(
                directory,
                label=label,
                launch_agents_dir=self.launch_agents,
                executable=self.fake_bin,
                port=port,
                runner=runner,
                uid=501,
            )

        with patch("gemini_connect.autostart.get_autostart_backend", side_effect=fake_backend):
            code, out, err = self._run_cli(["autostart", "install", "--port", "48777", "--json"])
            self.assertEqual(code, 0, msg=err)
            installed = json.loads(out)
            self.assertTrue(installed["supported"])
            self.assertTrue(installed["installed"])
            self.assertTrue(installed["loaded"])

            code, out, err = self._run_cli(["autostart", "status", "--port", "48777", "--json"])
            self.assertEqual(code, 0, msg=err)
            status = json.loads(out)
            self.assertEqual(status["status"], "active")

            code, out, err = self._run_cli(["autostart", "uninstall", "--json"])
            self.assertEqual(code, 0, msg=err)
            removed = json.loads(out)
            self.assertTrue(removed["removed"])
            self.assertFalse(removed["installed"])

        # Windows Run-key backend is supported and works through the CLI.
        class FakeRegistry:
            HKEY_CURRENT_USER = "HKCU"
            KEY_READ = 1
            KEY_SET_VALUE = 2
            REG_SZ = 1

            def __init__(self):
                self.values: dict[tuple[str, str], str] = {}

            class _Handle:
                def __init__(self, key):
                    self.key = key

                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    return False

            def OpenKey(self, root, key, reserved, access):
                return self._Handle(key)

            def CreateKeyEx(self, root, key, reserved, access):
                return self._Handle(key)

            def QueryValueEx(self, handle, name):
                if (handle.key, name) not in self.values:
                    raise FileNotFoundError(name)
                return self.values[(handle.key, name)], 1

            def SetValueEx(self, handle, name, reserved, kind, value):
                self.values[(handle.key, name)] = value

            def DeleteValue(self, handle, name):
                if (handle.key, name) not in self.values:
                    raise FileNotFoundError(name)
                del self.values[(handle.key, name)]

        registry = FakeRegistry()

        def fake_win_backend(directory=None, *, platform=None, executable=None, port=None, **_):
            return autostart.WindowsRunKeyBackend(
                directory, executable=self.fake_bin, port=port, registry=registry
            )

        with patch("gemini_connect.autostart.get_autostart_backend", side_effect=fake_win_backend):
            code, out, err = self._run_cli(["autostart", "status", "--json"])
            self.assertEqual(code, 0, msg=err)
            win_status = json.loads(out)
            self.assertTrue(win_status["supported"])
            self.assertEqual(win_status["backend"], "windows_run_key")
            self.assertEqual(win_status["status"], "not_installed")

            code, out, err = self._run_cli(["autostart", "install", "--port", "48777", "--json"])
            self.assertEqual(code, 0, msg=err)
            win_install = json.loads(out)
            self.assertTrue(win_install["supported"])
            self.assertTrue(win_install["installed"])

            code, out, err = self._run_cli(["autostart", "uninstall", "--json"])
            self.assertEqual(code, 0, msg=err)
            self.assertTrue(json.loads(out)["removed"])

    def test_cli_install_rotate_warns_on_stderr_and_reports_restart_required_in_json(self):
        # Non-rotation JSON output always carries restart_required=false.
        code, out, err = self._run_cli([
            "cli", "install",
            "--settings-path", str(self.settings_path),
            "--json",
        ])
        self.assertEqual(code, 0, msg=err)
        payload = json.loads(out)
        self.assertFalse(payload["token_rotated"])
        self.assertFalse(payload["restart_required"])

        # Human-readable rotation: the restart warning goes to stderr, never stdout.
        code, out, err = self._run_cli([
            "cli", "install",
            "--settings-path", str(self.settings_path),
            "--rotate-token",
        ])
        self.assertEqual(code, 0, msg=err)
        expected_warning = t(
            "cli_integration.restart_required",
            directory=self.state,
        )
        self.assertIn("<label>", expected_warning)
        self.assertNotIn(autostart.DEFAULT_LAUNCHD_LABEL, expected_warning)
        self.assertIn(expected_warning, err)
        self.assertNotIn(expected_warning, out)
        self.assertNotIn("401", out)
        self.assertIn(str(self.settings_path), out)

        # Rotation JSON output exposes restart_required=true without leaking the token.
        code, out, err = self._run_cli([
            "cli", "install",
            "--settings-path", str(self.settings_path),
            "--rotate-token",
            "--json",
        ])
        self.assertEqual(code, 0, msg=err)
        rotated_payload = json.loads(out)
        self.assertTrue(rotated_payload["token_rotated"])
        self.assertTrue(rotated_payload["restart_required"])
        rotated_token = gc_config.read_local_token(self.state)
        self.assertIsNotNone(rotated_token)
        self.assertNotIn(rotated_token, out)
        self.assertNotIn(rotated_token, err)
        self.assertEqual(err, "")

    def test_cli_integration_works_while_daemon_holds_state_lock_and_supports_rotate(self):
        with state_lock(self.state):
            code, out, err = self._run_cli([
                "cli", "install",
                "--settings-path", str(self.settings_path),
                "--json",
            ])
            self.assertEqual(code, 0, msg=err)
            first_token = gc_config.read_local_token(self.state)

            code, out, err = self._run_cli([
                "cli", "install",
                "--settings-path", str(self.settings_path),
                "--rotate-token",
                "--json",
            ])
            self.assertEqual(code, 0, msg=err)
            rotated_payload = json.loads(out)
            self.assertTrue(rotated_payload["changed"])
            second_token = gc_config.read_local_token(self.state)
            self.assertNotEqual(first_token, second_token)
            self.assertNotIn(second_token, out)


if __name__ == "__main__":
    unittest.main()
