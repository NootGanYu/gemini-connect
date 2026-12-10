"""Red→green regression tests for the Round 1 review findings (backend scope).

Every test is deterministic, uses temporary directories and loopback-only
sockets, and never touches the real user state directory, launchd or network.
"""
from __future__ import annotations

import asyncio
import contextlib
import errno
import http.server
import io
import json
import os
import socket
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from gemini_connect import cli, cli_integration, config as gc_config, native_host
from gemini_connect import proxy_wizard, service
from gemini_connect.control_store import Store
from gemini_connect.desktop_ui import DesktopBridgeApi, DesktopServiceController
from gemini_connect.owner_auth import LOCAL_MCP_PATH, REMOTE_SECRET_CONNECTION_ID
from gemini_connect.proxy_adapters import CloudflaredStatus
from gemini_connect.settings import validate_origin, write_json


# ---------------------------------------------------------------------------
# Shared deterministic helpers
# ---------------------------------------------------------------------------

class _NoopTunnelAdapter:
    def detect_cloudflared(self, *, platform=None, directory=None):
        return CloudflaredStatus(
            installed=False,
            executable=None,
            version=None,
            platform=platform or "darwin",
            install_hint="",
        )


class _RecordingTunnelHandle:
    def __init__(self, origin: str, mode: str):
        self._origin = origin
        self._mode = mode
        self._running = True
        self.stop_calls = 0
        self.returncode: int | None = None

    @property
    def origin(self) -> str:
        return self._origin

    @property
    def mode(self) -> str:
        return self._mode

    def is_running(self) -> bool:
        return self._running

    def stop(self) -> None:
        self.stop_calls += 1
        self._running = False
        if self.returncode is None:
            self.returncode = 0


class _RecordingTunnelAdapter:
    def __init__(self, origin: str = "https://quick.example.test"):
        self.origin = origin
        self.calls: list[tuple] = []
        self.handles: list[_RecordingTunnelHandle] = []

    def detect_cloudflared(self, *, platform=None, directory=None):
        return CloudflaredStatus(
            installed=True,
            executable="/opt/stub/cloudflared",
            version="cloudflared 2026.1.0",
            platform=platform or "darwin",
            install_hint="",
        )

    def start_quick_tunnel(self, local_port, *, stop_event=None, timeout=45.0, platform=None, directory=None):
        self.calls.append(("quick", local_port))
        handle = _RecordingTunnelHandle(self.origin, "cloudflare_quick")
        self.handles.append(handle)
        return handle

    def start_named_tunnel(
        self, tunnel_token, origin, local_port, *, stop_event=None,
        startup_wait=1.5, platform=None, directory=None,
    ):
        self.calls.append(("named", tunnel_token, origin, local_port))
        handle = _RecordingTunnelHandle(origin, "cloudflare_named")
        self.handles.append(handle)
        return handle


class _BlockingFakeRunner:
    """Run stand-in that honours stop_event and reports readiness like cli.run."""

    def __init__(self, records: list | None = None):
        self.records = records if records is not None else []

    def __call__(self, directory, args, *, mode=None, on_ready=None, stop_event=None, external_tunnel=None):
        origin = external_tunnel[0] if external_tunnel is not None else f"http://127.0.0.1:{args.port}"
        self.records.append({
            "port": args.port,
            "external": external_tunnel is not None,
            "origin": origin,
        })

        class _Service:
            should_exit = False

        svc = _Service()
        if on_ready is not None:
            on_ready(origin, svc, "/mcp", "secret-url")
        while stop_event is not None and not stop_event.is_set() and not svc.should_exit:
            stop_event.wait(0.01)


def _wait_for_lifecycle(ctrl: DesktopServiceController, expected: str, *, timeout: float = 3.0) -> dict:
    deadline = threading.Event()
    for _ in range(int(timeout / 0.02)):
        status = ctrl.status()
        if status["lifecycle"] == expected:
            return status
        deadline.wait(0.02)
    return ctrl.status()


def _serve_args(*, port=47645, command="serve"):
    return SimpleNamespace(
        command=command,
        mode=command,
        proxy_mode=None,
        remote_enabled=None,
        local_only=False,
        auth="secret-url",
        origin=None,
        tunnel_token=None,
        port=port,
        no_plugins=True,
        plugin=None,
        enable_power=False,
        approval_wait=None,
    )


def _fake_listener_socket(port=47645):
    sock = MagicMock()
    sock.__enter__.return_value = sock
    sock.getsockname.return_value = ("127.0.0.1", port)
    return sock


class _FakeService:
    def __init__(self):
        self.should_exit = False
        self.run_calls = 0

    def run(self, sockets=None):
        self.run_calls += 1


# ---------------------------------------------------------------------------
# F-02 / X-01 — constant-time comparison must accept non-ASCII secrets
# ---------------------------------------------------------------------------

class ConstantTimeComparisonTests(unittest.TestCase):
    def test_cli_integration_compares_non_ascii_token_without_typeerror(self):
        token = "tökén✓"
        entry = {
            "httpUrl": "http://127.0.0.1:47645/mcp/local",
            "headers": {"Authorization": f"Bearer {token}"},
        }
        result = cli_integration._evaluate_entry(
            entry,
            expected_endpoint="http://127.0.0.1:47645/mcp/local",
            local_token=token,
        )
        self.assertTrue(result["token_in_sync"])
        self.assertTrue(result["in_sync"])

        mismatched = {
            "httpUrl": "http://127.0.0.1:47645/mcp/local",
            "headers": {"Authorization": "Bearer wröng✓"},
        }
        other = cli_integration._evaluate_entry(
            mismatched,
            expected_endpoint="http://127.0.0.1:47645/mcp/local",
            local_token=token,
        )
        self.assertFalse(other["token_in_sync"])
        self.assertIn("token_mismatch", other["reasons"])

    def _run_middleware(self, middleware, scope):
        called: list[int] = []
        sent: list[dict] = []

        async def app(scope, receive, send):
            called.append(1)
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

        middleware.app = app

        async def receive():
            return {"type": "http.request", "body": b""}

        async def send(message):
            sent.append(message)

        asyncio.run(middleware(scope, receive, send))
        return called, sent

    def test_local_channel_non_ascii_token_does_not_crash(self):
        token = "tökén"
        # ASGI headers arrive latin-1 decoded by _extract_bearer_token.
        raw_header = ("Bearer " + token).encode("latin-1")
        scope = {
            "type": "http",
            "path": LOCAL_MCP_PATH,
            "headers": [(b"authorization", raw_header), (b"host", b"127.0.0.1")],
            "client": ("127.0.0.1", 50505),
        }
        middleware = service._DualChannelAuthMiddleware(
            None, local_token=token, remote_enabled=False, auth_mode="secret-url"
        )
        called, sent = self._run_middleware(middleware, scope)
        self.assertEqual(called, [1])
        self.assertEqual(sent[0]["status"], 200)

        mismatched_scope = dict(scope)
        mismatched_scope["headers"] = [
            (b"authorization", "Bearer wröng".encode("latin-1")),
            (b"host", b"127.0.0.1"),
        ]
        mismatch_middleware = service._DualChannelAuthMiddleware(
            None, local_token=token, remote_enabled=False, auth_mode="secret-url"
        )
        called2, sent2 = self._run_middleware(mismatch_middleware, mismatched_scope)
        self.assertEqual(called2, [])
        self.assertEqual(sent2[0]["status"], 401)

    def test_remote_secret_path_non_ascii_does_not_crash(self):
        secret = "sécret✓"
        middleware = service._DualChannelAuthMiddleware(
            None,
            local_token="local-token",
            remote_enabled=True,
            auth_mode="secret-url",
            secret=secret,
            remote_connection_id=REMOTE_SECRET_CONNECTION_ID,
        )
        scope = {
            "type": "http",
            "path": f"/mcp/{secret}",
            "headers": [],
            "client": ("203.0.113.9", 50505),
        }
        called, sent = self._run_middleware(middleware, scope)
        self.assertEqual(called, [1])
        self.assertEqual(sent[0]["status"], 200)


# ---------------------------------------------------------------------------
# F-03 / X-04 — origin validation hardening
# ---------------------------------------------------------------------------

class OriginValidationTests(unittest.TestCase):
    def test_https_origin_normalizes_scheme_and_host_case(self):
        self.assertEqual(gc_config.validate_https_origin("HTTPS://Example.COM/"), "https://example.com")
        self.assertEqual(gc_config.validate_https_origin("https://Example.COM"), "https://example.com")
        self.assertEqual(gc_config.validate_https_origin("https://x.example.com:8443"), "https://x.example.com:8443")
        self.assertEqual(gc_config.validate_https_origin("https://[::1]:8443"), "https://[::1]:8443")

    def test_https_origin_rejects_control_chars_invalid_hosts_and_zero_port(self):
        invalid = [
            "https://exa\nmple.com",
            "https://exa\tmple.com",
            "https://exa mple.com",
            "https://example_.com",
            "https://example.com;evil",
            "https://example.com:0",
            "https://example.com:",
            "https://example.com:443:443",
            "https://user@example.com",
            "https://example.com/path",
            "https://example.com?x=1",
            "https://example.com#frag",
        ]
        for value in invalid:
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    gc_config.validate_https_origin(value)

    def test_validate_origin_only_accepts_matching_loopback_or_https(self):
        self.assertEqual(validate_origin(None, 47645), "http://127.0.0.1:47645")
        self.assertEqual(validate_origin("http://127.0.0.1:47645/", 47645), "http://127.0.0.1:47645")
        with self.assertRaises(ValueError):
            validate_origin("http://127.0.0.1:47700", 47645)
        self.assertEqual(validate_origin("HTTPS://Good.Example.com", 47645), "https://good.example.com")

    def test_proxy_wizard_call_sites_reject_unsafe_origin(self):
        from gemini_connect.proxy_wizard import apply_wizard_config, render_reverse_proxy_template

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            for origin in ("https://evil\n.example.com", "https://example.com:0"):
                with self.subTest(origin=origin):
                    with self.assertRaises(ValueError):
                        apply_wizard_config(
                            state,
                            proxy_mode="self_hosted",
                            origin=origin,
                            remote_auth="oauth",
                        )
            self.assertFalse((state / "config.json").exists())

            with self.assertRaises(ValueError):
                render_reverse_proxy_template("nginx", "https://mcp.example.com\n", 47645)
            with self.assertRaises(ValueError):
                render_reverse_proxy_template("caddy", "https://mcp.example.com:0", 47645)


# ---------------------------------------------------------------------------
# F-04 — platform-correct EADDRINUSE detection
# ---------------------------------------------------------------------------

class AddressInUseTests(unittest.TestCase):
    def test_desktop_probe_uses_errno_on_any_platform(self):
        from gemini_connect.desktop_ui import _probe_available_port

        holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            holder.bind(("127.0.0.1", 0))
            holder.listen(1)
            busy_port = holder.getsockname()[1]
            fallback = _probe_available_port(busy_port)
        finally:
            holder.close()
        self.assertNotEqual(fallback, busy_port)
        self.assertGreaterEqual(fallback, 1024)
        self.assertLessEqual(fallback, 65535)

    def test_cli_fallback_matches_errno_eadrwinuse_not_hardcoded_linux_value(self):
        fake_sock = MagicMock()
        fake_sock.__enter__.return_value = fake_sock
        fake_sock.getsockname.return_value = ("127.0.0.1", 54322)
        bound_ports: list[int] = []

        def fake_bind(addr):
            bound_ports.append(addr[1])
            if addr[1] != 0:
                raise OSError(errno.EADDRINUSE, "Address already in use")

        fake_sock.bind.side_effect = fake_bind
        fake_service = _FakeService()
        clock = iter([1000.0, 2000.0])  # first call sets deadline, second already expired

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {k: v for k, v in os.environ.items() if k != "GEMINI_CONNECT_PORT"}, clear=True),
            patch("gemini_connect.cli.socket.socket", return_value=fake_sock),
            patch("gemini_connect.cli.time.monotonic", side_effect=lambda: next(clock)),
            patch("gemini_connect.service.server", return_value=fake_service) as mock_server,
        ):
            cli.run(Path(tmp), _serve_args(port=None))

        self.assertEqual(bound_ports, [47645, 0])
        self.assertEqual(mock_server.call_args.args[1], 54322)


# ---------------------------------------------------------------------------
# F-06 — active tool calls carry connectionId and migrate old databases
# ---------------------------------------------------------------------------

class ActiveCallConnectionIdTests(unittest.TestCase):
    def test_start_tool_call_persists_and_reports_connection_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "control.sqlite3")
            with store.tx() as db:
                store.start_tool_call(db, "inst", "proj", "read_file", summary="read", cid="conn-abc")
                store.start_tool_call(db, "inst", "proj", "write_file", summary="write")
            active = store.dashboard("inst")["activeCalls"]
            by_action = {row["action"]: row for row in active}
            self.assertEqual(by_action["read_file"]["connectionId"], "conn-abc")
            self.assertEqual(by_action["write_file"]["connectionId"], "")

    def test_legacy_schema_is_migrated_with_empty_connection_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "control.sqlite3"
            with closing(sqlite3.connect(db_path)) as conn:
                conn.execute(
                    "CREATE TABLE active_tool_calls("
                    "instance TEXT NOT NULL, id TEXT NOT NULL, project TEXT NOT NULL, "
                    "action TEXT NOT NULL, started REAL NOT NULL, summary TEXT, "
                    "PRIMARY KEY(instance,id))"
                )
                conn.execute(
                    "INSERT INTO active_tool_calls(instance,id,project,action,started,summary) "
                    "VALUES (?,?,?,?,?,?)",
                    ("inst", "old-id", "proj", "read_file", 123.0, "legacy"),
                )
                conn.commit()

            store = Store(db_path)
            with closing(sqlite3.connect(db_path)) as conn:
                columns = {row[1] for row in conn.execute("PRAGMA table_info(active_tool_calls)")}
            self.assertIn("cid", columns)
            active = store.dashboard("inst")["activeCalls"]
            self.assertEqual(active[0]["id"], "old-id")
            self.assertEqual(active[0]["connectionId"], "")


# ---------------------------------------------------------------------------
# F-08 / F-09 / F-11 — desktop bridge alignment with live port and stopped state
# ---------------------------------------------------------------------------

class _RunningFakeController:
    def __init__(self, port: int):
        self.port = port
        self.tunnel_adapter = None
        self.probe_adapter = None
        self.platform = None

    def status(self):
        return {"lifecycle": "running", "localPort": self.port}


class DesktopAlignmentTests(unittest.TestCase):
    def test_cli_integration_uses_running_fallback_port(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            settings = root / "settings.json"
            api = DesktopBridgeApi(
                state,
                controller=_RunningFakeController(52123),
                cli_settings_path=settings,
                autostart_platform="darwin",
            )
            installed = api.install_cli_integration()
            self.assertTrue(installed["ok"], installed)
            written = json.loads(settings.read_text(encoding="utf-8"))
            endpoint = written["mcpServers"]["gemini-connect"]["httpUrl"]
            self.assertEqual(endpoint, "http://127.0.0.1:52123/mcp/local")

            status = api.get_cli_integration_status()
            self.assertTrue(status["ok"], status)
            self.assertEqual(status["status"], "synced")
            self.assertEqual(status["endpoint"], endpoint)

            # Explicit override still wins over the live port.
            override = api.install_cli_integration(port=48000)
            self.assertTrue(override["ok"], override)
            self.assertEqual(override["endpoint"], "http://127.0.0.1:48000/mcp/local")

    def test_autostart_status_stays_in_sync_with_port_none_semantics(self):
        class _FakeLaunchctl:
            def __init__(self):
                self.loaded = False
                self.commands: list[list[str]] = []

            def __call__(self, argv):
                self.commands.append(list(argv))
                action = argv[1] if len(argv) > 1 else ""
                if action == "bootstrap":
                    self.loaded = True
                    code = 0
                elif action == "bootout":
                    self.loaded = False
                    code = 0
                elif action == "print":
                    code = 0 if self.loaded else 1
                else:
                    code = 0
                return subprocess.CompletedProcess(argv, code, "", "")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            gc_config.save_config(state, {"local_port": 48111, "proxy_mode": "none", "remote_enabled": False})
            launchctl = _FakeLaunchctl()
            api = DesktopBridgeApi(
                state,
                cli_settings_path=root / "settings.json",
                autostart_platform="darwin",
                autostart_launch_agents_dir=root / "LaunchAgents",
                autostart_runner=launchctl,
                autostart_executable="/opt/stub/gemini-connect",
                tunnel_adapter=_NoopTunnelAdapter(),
            )

            installed = api.install_autostart()
            self.assertTrue(installed["ok"], installed)
            info = api.get_desktop_info()
            self.assertTrue(info["autostart"]["installed"])
            self.assertTrue(info["autostart"]["in_sync"])
            self.assertEqual(info["autostart"]["status"], "active")

    def test_controller_less_stopped_secret_url_does_not_advertise_mcp(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            gc_config.save_config(
                state,
                {
                    "remote_enabled": True,
                    "proxy_mode": "self_hosted",
                    "origin": "https://stopped.example.com",
                    "remote_auth": "secret-url",
                },
            )
            gc_config.ensure_secret_url_token(state)
            api = DesktopBridgeApi(
                state,
                cli_settings_path=root / "settings.json",
                tunnel_adapter=_NoopTunnelAdapter(),
            )
            info = api.get_desktop_info()
            self.assertEqual(info["lifecycle"], "stopped")
            self.assertTrue(info["remoteChannel"]["enabled"])
            self.assertFalse(info["remoteChannel"]["running"])
            self.assertNotEqual(info["remoteChannel"]["mcpPath"], "/mcp")
            self.assertEqual(info["remoteChannel"]["mcpPath"], "")
            self.assertEqual(info["remoteChannel"]["mcpEndpoint"], "")

            # OAuth keeps the canonical /mcp path even while stopped.
            gc_config.save_config(
                state,
                {"origin": "https://oauth-stopped.example.com", "remote_auth": "oauth"},
            )
            oauth_info = api.get_desktop_info()
            self.assertEqual(oauth_info["remoteChannel"]["mcpPath"], "/mcp")


# ---------------------------------------------------------------------------
# F-10 — reverse proxy templates preserve the client host:port
# ---------------------------------------------------------------------------

class ReverseProxyHostPortTests(unittest.TestCase):
    def test_nginx_and_caddy_forward_host_with_port(self):
        nginx = proxy_wizard.render_reverse_proxy_template(
            "nginx", "https://mcp.example.com:8443", 47645
        )
        self.assertIn("listen 8443 ssl;", nginx)
        self.assertIn("proxy_set_header Host $http_host;", nginx)
        self.assertNotIn("proxy_set_header Host $host;", nginx)

        caddy = proxy_wizard.render_reverse_proxy_template(
            "caddy", "https://mcp.example.com:8443", 47645
        )
        self.assertIn("mcp.example.com:8443 {", caddy)
        self.assertIn("header_up Host {http.request.hostport}", caddy)


# ---------------------------------------------------------------------------
# F-12 / F-13 / F-20a — CLI run/watch and setup --json stdout purity
# ---------------------------------------------------------------------------

class CliRunAndSetupTests(unittest.TestCase):
    def test_reused_external_tunnel_does_not_spawn_duplicate_watch_thread(self):
        class _WatchableTunnel:
            def __init__(self):
                self.wait_calls = 0
                self.event = threading.Event()

            def wait(self):
                self.wait_calls += 1
                self.event.set()
                return 0

        external = _WatchableTunnel()
        fake_service = _FakeService()
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {k: v for k, v in os.environ.items() if k != "GEMINI_CONNECT_PORT"}, clear=True),
            patch("gemini_connect.cli.socket.socket", return_value=_fake_listener_socket()),
            patch("gemini_connect.service.server", return_value=fake_service),
        ):
            cli.run(
                Path(tmp),
                _serve_args(command="serve"),
                external_tunnel=("https://external.example.test", external),
            )
            # Give any (buggy) watcher thread time to run before asserting.
            external.event.wait(0.2)
        self.assertEqual(external.wait_calls, 0)

    def test_owned_tunnel_still_gets_a_lifecycle_watch_thread(self):
        class _WatchableTunnel:
            def __init__(self):
                self.wait_calls = 0
                self.event = threading.Event()

            def wait(self):
                self.wait_calls += 1
                self.event.set()
                return 0

        owned = _WatchableTunnel()
        fake_service = _FakeService()
        context = contextlib.nullcontext(("https://owned.example.test", owned))
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {k: v for k, v in os.environ.items() if k != "GEMINI_CONNECT_PORT"}, clear=True),
            patch("gemini_connect.cli.socket.socket", return_value=_fake_listener_socket()),
            patch("gemini_connect.cli._resolve_tunnel_context", return_value=context),
            patch("gemini_connect.service.server", return_value=fake_service),
        ):
            cli.run(Path(tmp), _serve_args(command="tunnel"))
            self.assertTrue(owned.event.wait(1.0))
        self.assertGreaterEqual(owned.wait_calls, 1)

    def test_interactive_setup_json_writes_prompts_to_stderr_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            gc_config.save_config(state, {"local_port": 48123})
            stdout, stderr = io.StringIO(), io.StringIO()
            with (
                patch("gemini_connect.cli.state_dir", return_value=state),
                patch("gemini_connect.cli.maybe_migrate_legacy_state", return_value={}),
                patch("builtins.input", side_effect=["1"]),
                redirect_stdout(stdout),
                redirect_stderr(stderr),
            ):
                cli.main(["setup", "--json"])

            payload = json.loads(stdout.getvalue())
            self.assertEqual(payload["proxyMode"], "none")
            self.assertIn("Select mode", stderr.getvalue())
            self.assertNotIn("Select mode", stdout.getvalue())
            # No --port supplied: the saved port must be preserved.
            self.assertEqual(gc_config.load_config(state)["local_port"], 48123)

    def test_noninteractive_setup_without_port_preserves_saved_local_port(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            gc_config.save_config(state, {"local_port": 48222})
            stdout = io.StringIO()
            with (
                patch("gemini_connect.cli.state_dir", return_value=state),
                patch("gemini_connect.cli.maybe_migrate_legacy_state", return_value={}),
                redirect_stdout(stdout),
            ):
                cli.main(["setup", "--mode", "none", "--json"])

            payload = json.loads(stdout.getvalue())
            self.assertTrue(payload["saved"])
            self.assertEqual(gc_config.load_config(state)["local_port"], 48222)

    def test_cli_run_detects_remote_enabled_from_desktop_prefs(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            write_json(
                state / "desktop_prefs.json",
                {
                    "mode": "serve",
                    "authMode": "secret-url",
                    "origin": "https://prefs-run.example.test",
                    "port": 48130,
                },
            )
            args = _serve_args(command="serve")
            args.auth = None
            fake_service = _FakeService()
            with (
                patch.dict(os.environ, {k: v for k, v in os.environ.items() if k != "GEMINI_CONNECT_PORT"}, clear=True),
                patch("gemini_connect.cli.socket.socket", return_value=_fake_listener_socket()),
                patch("gemini_connect.service.server", return_value=fake_service) as mock_server,
            ):
                cli.run(state, args)
            self.assertTrue(mock_server.call_args.kwargs["remote_enabled"])


# ---------------------------------------------------------------------------
# F-14 / X-03 — tunnel teardown outside the lock and fallback-port reuse
# ---------------------------------------------------------------------------

class TunnelLifecycleTests(unittest.TestCase):
    def test_stop_tunnel_handle_is_not_called_while_holding_lock(self):
        adapter = _RecordingTunnelAdapter()
        runner = _BlockingFakeRunner()
        with tempfile.TemporaryDirectory() as tmp:
            ctrl = DesktopServiceController(
                Path(tmp), runner=runner, tunnel_adapter=adapter, platform="darwin"
            )
            self.assertTrue(ctrl.start({"proxy_mode": "cloudflare_quick", "local_port": 48400})["ok"])
            _wait_for_lifecycle(ctrl, "running")
            handle = adapter.handles[-1]

            observations: list[bool] = []
            original = ctrl._stop_tunnel_handle

            def wrapped(h):
                observations.append(ctrl._lock._is_owned())
                original(h)

            ctrl._stop_tunnel_handle = wrapped  # type: ignore[method-assign]
            self.assertTrue(ctrl.stop()["ok"])
            self.assertEqual(handle.stop_calls, 1)
            self.assertEqual(observations, [False])

    def test_start_teardown_of_previous_tunnel_also_happens_outside_lock(self):
        adapter = _RecordingTunnelAdapter()
        runner = _BlockingFakeRunner()
        with tempfile.TemporaryDirectory() as tmp:
            ctrl = DesktopServiceController(
                Path(tmp), runner=runner, tunnel_adapter=adapter, platform="darwin"
            )
            self.assertTrue(ctrl.start({"proxy_mode": "cloudflare_quick", "local_port": 48401})["ok"])
            _wait_for_lifecycle(ctrl, "running")
            # Drop the service but keep the tunnel, then start in non-tunnel mode.
            ctrl._stop_worker(keep_tunnel=True)
            handle = adapter.handles[-1]

            observations: list[bool] = []
            original = ctrl._stop_tunnel_handle

            def wrapped(h):
                observations.append(ctrl._lock._is_owned())
                original(h)

            ctrl._stop_tunnel_handle = wrapped  # type: ignore[method-assign]
            try:
                self.assertTrue(ctrl.start({"proxy_mode": "none", "local_port": 48401})["ok"])
                self.assertEqual(handle.stop_calls, 1)
                self.assertEqual(observations, [False])
            finally:
                ctrl.stop()

    def test_restart_under_port_fallback_reuses_quick_tunnel_and_port(self):
        adapter = _RecordingTunnelAdapter()
        runner = _BlockingFakeRunner()
        probe = MagicMock(side_effect=[50555, 50556])
        with tempfile.TemporaryDirectory() as tmp:
            ctrl = DesktopServiceController(
                Path(tmp), runner=None, tunnel_adapter=adapter, platform="darwin"
            )
            with (
                patch("gemini_connect.cli.run", new=runner),
                patch("gemini_connect.desktop_ui._probe_available_port", probe),
            ):
                self.assertTrue(ctrl.start({"proxy_mode": "cloudflare_quick", "local_port": None})["ok"])
                first = _wait_for_lifecycle(ctrl, "running")
                self.assertEqual(first["localPort"], 50555)
                handle = adapter.handles[-1]

                self.assertTrue(ctrl.restart()["ok"])
                second = _wait_for_lifecycle(ctrl, "running")
                try:
                    self.assertEqual(second["localPort"], 50555)
                    self.assertEqual(probe.call_count, 1)
                    self.assertEqual(adapter.calls, [("quick", 50555)])
                    self.assertEqual(handle.stop_calls, 0)
                    self.assertEqual([rec["port"] for rec in runner.records], [50555, 50555])
                finally:
                    ctrl.stop()


# ---------------------------------------------------------------------------
# F-15 — one-time migration is locked and atomic
# ---------------------------------------------------------------------------

class MigrationLockTests(unittest.TestCase):
    def test_partial_migration_failure_leaves_no_files_and_can_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            legacy = root / "legacy"
            target = root / "target"
            legacy.mkdir()
            (legacy / "projects.json").write_text("{}", encoding="utf-8")
            (legacy / "ui_prefs.json").write_text("{}", encoding="utf-8")

            original = gc_config._copy_file_atomic
            calls: list[str] = []

            def flaky(src, dst, *, mode=None):
                calls.append(Path(dst).name)
                if len(calls) == 2:
                    raise RuntimeError("simulated staging failure")
                return original(src, dst, mode=mode)

            with patch("gemini_connect.config._copy_file_atomic", side_effect=flaky):
                with self.assertRaises(RuntimeError):
                    gc_config.migrate_legacy_state(target, legacy_dir=legacy)

            self.assertFalse((target / "projects.json").exists())
            self.assertFalse((target / "ui_prefs.json").exists())
            marker = target / gc_config.MIGRATION_MARKER_FILENAME
            self.assertFalse(marker.exists())
            self.assertFalse(
                [p for p in target.iterdir() if p.name.startswith(".migrate-stage-")]
            )
            self.assertTrue((target / ".migrate.lock").is_file())

            retried = gc_config.migrate_legacy_state(target, legacy_dir=legacy)
            self.assertTrue(retried["migrated"], retried)
            self.assertTrue((target / "projects.json").is_file())
            self.assertTrue(marker.is_file())

            second = gc_config.migrate_legacy_state(target, legacy_dir=legacy)
            self.assertFalse(second["migrated"])
            self.assertEqual(second["reason"], "already_migrated")


# ---------------------------------------------------------------------------
# X-02 — sentinel differentiates "omitted" from "explicitly cleared" local_port
# ---------------------------------------------------------------------------

class WizardLocalPortSentinelTests(unittest.TestCase):
    def test_safe_config_view_never_exposes_raw_tunnel_token(self):
        view = gc_config.safe_config_view(
            {
                "local_port": 48100,
                "remote_enabled": True,
                "proxy_mode": "cloudflare_named",
                "origin": "https://view.example.test",
                "tunnel_token": "cf-raw-secret-token",
                "remote_auth": "secret-url",
            }
        )
        self.assertNotIn("tunnel_token", view)
        self.assertTrue(view["has_tunnel_token"])
        self.assertNotIn("cf-raw-secret-token", json.dumps(view))

    def test_apply_wizard_config_result_config_is_sanitized(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = proxy_wizard.apply_wizard_config(
                Path(tmp),
                proxy_mode="cloudflare_named",
                origin="https://sanitized.example.test",
                tunnel_token="cf-raw-secret-token",
                remote_auth="secret-url",
            )
            self.assertNotIn("tunnel_token", result["config"])
            self.assertTrue(result["hasTunnelToken"])
            self.assertNotIn("cf-raw-secret-token", json.dumps(result))

    def test_apply_wizard_config_preserves_omitted_and_clears_explicit_null(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            proxy_wizard.apply_wizard_config(
                state, proxy_mode="self_hosted", origin="https://one.example.com", local_port=48300
            )
            proxy_wizard.apply_wizard_config(
                state, proxy_mode="self_hosted", origin="https://one.example.com"
            )
            self.assertEqual(gc_config.load_config(state)["local_port"], 48300)

            proxy_wizard.apply_wizard_config(
                state, proxy_mode="self_hosted", origin="https://one.example.com", local_port=None
            )
            self.assertIsNone(gc_config.load_config(state)["local_port"])

    def test_save_proxy_wizard_bridge_uses_sentinel_semantics(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            proxy_wizard.apply_wizard_config(
                state, proxy_mode="self_hosted", origin="https://one.example.com", local_port=48310
            )
            api = DesktopBridgeApi(
                state,
                cli_settings_path=root / "settings.json",
                tunnel_adapter=_NoopTunnelAdapter(),
            )

            omitted = api.save_proxy_wizard({
                "proxyMode": "self_hosted",
                "origin": "https://two.example.com",
                "remoteAuth": "secret-url",
            })
            self.assertTrue(omitted["ok"], omitted)
            self.assertEqual(gc_config.load_config(state)["local_port"], 48310)

            cleared = api.save_proxy_wizard({
                "proxyMode": "self_hosted",
                "origin": "https://two.example.com",
                "remoteAuth": "secret-url",
                "localPort": None,
            })
            self.assertTrue(cleared["ok"], cleared)
            self.assertIsNone(gc_config.load_config(state)["local_port"])


# ---------------------------------------------------------------------------
# F-17 — native host health honours runtime approval mode without config.json
# ---------------------------------------------------------------------------

class NativeHostHealthTests(unittest.TestCase):
    def test_runtime_approval_mode_used_when_config_missing_then_config_wins(self):
        nonce = "health-nonce"
        origin = "https://health.example.test"
        approval_runtime = "desktop_approval"

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                if self.path != "/healthz" or self.headers.get("X-Gemini-Connect-Check") != nonce:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("X-Gemini-Connect-Enforcement", "v1")
                self.send_header("X-Gemini-Connect-Catalog", origin)
                self.end_headers()
                self.wfile.write(b"ready\n")

            def log_message(self, format, *args):  # noqa: A002
                return

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                state = Path(tmp)
                write_json(
                    state / "runtime.json",
                    {
                        "port": server.server_address[1],
                        "origin": origin,
                        "nonce": nonce,
                        "remoteEnabled": False,
                        "mcpPath": "",
                        "localChannel": {
                            "enabled": True,
                            "path": LOCAL_MCP_PATH,
                            "url": f"http://127.0.0.1:{server.server_address[1]}{LOCAL_MCP_PATH}",
                            "connectionId": "local-cli",
                            "approvalMode": approval_runtime,
                        },
                    },
                )
                resolved_origin, data = native_host.health(state)
                self.assertEqual(resolved_origin, origin)
                self.assertEqual(data["localChannel"]["approvalMode"], approval_runtime)

                gc_config.save_config(state, {"local_cli_approval": "delegate_cli"})
                _, config_data = native_host.health(state)
                self.assertEqual(config_data["localChannel"]["approvalMode"], "delegate_cli")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2.0)


# ---------------------------------------------------------------------------
# F-18 — remote-enabled detection includes desktop_prefs.json / explicit origin
# ---------------------------------------------------------------------------

class ServiceRemoteEnabledTests(unittest.TestCase):
    def test_desktop_prefs_and_explicit_origin_enable_remote_channel(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            write_json(
                state / "desktop_prefs.json",
                {
                    "mode": "tunnel",
                    "authMode": "secret-url",
                    "tunnelToken": "tok",
                    "origin": "https://prefs.example.test",
                    "port": 48123,
                },
            )
            self.assertTrue(service._resolve_remote_enabled(state, None, None, None, None))
            self.assertFalse(service._resolve_remote_enabled(state, None, None, None, False))

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            self.assertFalse(service._resolve_remote_enabled(state, None, None, None, None))
            self.assertTrue(
                service._resolve_remote_enabled(state, "https://explicit.example.test", None, None, None)
            )


# ---------------------------------------------------------------------------
# R2 — detached tunnel must be torn down even if start() finishing raises
# ---------------------------------------------------------------------------

class DeferredTunnelTeardownTests(unittest.TestCase):
    def test_detached_tunnel_stopped_outside_lock_when_status_raises(self):
        adapter = _RecordingTunnelAdapter()
        runner = _BlockingFakeRunner()
        with tempfile.TemporaryDirectory() as tmp:
            ctrl = DesktopServiceController(
                Path(tmp), runner=runner, tunnel_adapter=adapter, platform="darwin"
            )
            # Pre-existing tunnel that start() will detach into deferred_stop.
            stale = _RecordingTunnelHandle("https://stale.example.test", "cloudflare_quick")
            ctrl._tunnel_handle = stale
            ctrl._tunnel_origin = stale.origin
            ctrl._tunnel_key = ("cloudflare_quick", 47645, "", "")

            observations: list[bool] = []
            original_stop = ctrl._stop_tunnel_handle

            def wrapped(handle):
                observations.append(ctrl._lock._is_owned())
                original_stop(handle)

            ctrl._stop_tunnel_handle = wrapped  # type: ignore[method-assign]

            original_status = ctrl.status

            def failing_status():
                raise RuntimeError("simulated corrupted runtime.json")

            ctrl.status = failing_status  # type: ignore[method-assign]
            try:
                with self.assertRaises(RuntimeError):
                    ctrl.start({"proxy_mode": "none", "local_port": 48410})
            finally:
                ctrl.status = original_status  # type: ignore[method-assign]
                try:
                    ctrl.stop()
                finally:
                    ctrl._stop_tunnel_handle = original_stop  # type: ignore[method-assign]

            self.assertEqual(stale.stop_calls, 1, "detached tunnel must be stopped exactly once")
            self.assertIsNone(ctrl._tunnel_handle)
            self.assertEqual(observations, [False], "teardown must happen outside the lock")


if __name__ == "__main__":
    unittest.main()
