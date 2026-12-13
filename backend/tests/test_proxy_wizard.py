"""Offline unit tests for Seam 4 proxy adapters, reverse-proxy templates, wizard core, and CLI setup."""
from __future__ import annotations

import http.client
import io
import json
import os
import socket
import ssl
import subprocess
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from gemini_connect import cli, config as gc_config, service
from gemini_connect.owner_auth import REMOTE_SECRET_CONNECTION_ID
from gemini_connect.settings import write_json
from gemini_connect.proxy_adapters import (
    HEALTHZ_SERVICE_HEADER,
    HEALTHZ_SERVICE_VALUE,
    CloudflaredStatus,
    CloudflaredTunnelAdapter,
    HealthProbeAdapter,
    HealthProbeResult,
    TunnelAdapter,
    TunnelHandle,
    TunnelStartError,
    UrllibHealthProbeAdapter,
    cloudflared_install_hint,
)
from gemini_connect.proxy_wizard import (
    PROXY_TEMPLATE_KINDS,
    apply_wizard_config,
    build_remote_mcp_url,
    check_cloudflared,
    get_wizard_state,
    probe_public_origin,
    render_reverse_proxy_template,
    rotate_remote_secret,
    run_interactive_setup,
    start_configured_tunnel,
)


class _FakeHTTPResponse:
    def __init__(self, status: int, body: bytes = b"ready\n", headers: dict[str, str] | None = None):
        self.status = status
        self._body = body
        self._headers = dict(headers or {})

    def read(self, amt: int | None = None) -> bytes:
        return self._body if amt is None else self._body[:amt]

    def getheader(self, name: str, default: str | None = None) -> str | None:
        target = name.lower()
        for key, value in self._headers.items():
            if key.lower() == target:
                return value
        return default

    def getheaders(self) -> list[tuple[str, str]]:
        return list(self._headers.items())


class _FakeConnection:
    def __init__(self, *, response: _FakeHTTPResponse | None = None, exc: BaseException | None = None):
        self._response = response
        self._exc = exc
        self.requests: list[tuple[str, str, dict[str, str]]] = []
        self.closed = False

    def request(self, method: str, path: str, headers: dict[str, str] | None = None) -> None:
        self.requests.append((method, path, dict(headers or {})))
        if self._exc is not None:
            raise self._exc

    def getresponse(self) -> _FakeHTTPResponse:
        assert self._response is not None
        return self._response

    def close(self) -> None:
        self.closed = True


class ServiceHealthzHeaderTests(unittest.IsolatedAsyncioTestCase):
    async def test_healthz_exposes_service_header_with_and_without_nonce(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            write_json(state / "projects.json", {"default": None, "projects": {}})
            app = service.build_app(
                state,
                47645,
                origin="https://probe.example.test",
                nonce="local-secret-nonce",
                remote_enabled=True,
                auth_mode="secret-url",
            )
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="https://probe.example.test") as client:
                public_resp = await client.get("/healthz")
                self.assertEqual(public_resp.status_code, 200)
                self.assertEqual(public_resp.text, "ready\n")
                self.assertEqual(public_resp.headers.get("x-gemini-connect-service"), HEALTHZ_SERVICE_VALUE)
                self.assertIsNone(public_resp.headers.get("x-gemini-connect-enforcement"))

                local_resp = await client.get("/healthz", headers={"X-Gemini-Connect-Check": "local-secret-nonce"})
                self.assertEqual(local_resp.status_code, 200)
                self.assertEqual(local_resp.text, "ready\n")
                self.assertEqual(local_resp.headers.get("x-gemini-connect-service"), HEALTHZ_SERVICE_VALUE)
                self.assertEqual(local_resp.headers.get("x-gemini-connect-enforcement"), "v1")
                self.assertEqual(local_resp.headers.get("x-gemini-connect-catalog"), "https://probe.example.test")


class HealthProbeAdapterTests(unittest.TestCase):
    def _probe_with(self, conn: _FakeConnection, origin: str = "https://mcp.example.test"):
        adapter = UrllibHealthProbeAdapter(connection_factory=lambda host, port, timeout, context: conn)
        return adapter.probe(origin, timeout=3.0)

    def test_probe_ok_verifies_status_body_and_service_header(self):
        conn = _FakeConnection(
            response=_FakeHTTPResponse(
                200,
                b"ready\n",
                {HEALTHZ_SERVICE_HEADER: HEALTHZ_SERVICE_VALUE, "Cache-Control": "no-store"},
            )
        )
        result = self._probe_with(conn)
        self.assertTrue(result.ok)
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.http_status, 200)
        self.assertEqual(result.url, "https://mcp.example.test/healthz")
        self.assertTrue(conn.closed)
        self.assertEqual(conn.requests[0][0], "GET")
        self.assertEqual(conn.requests[0][1], "/healthz")

    def test_probe_classifies_all_network_and_http_fault_branches(self):
        cases = [
            ("dns_error", None, socket.gaierror(8, "nodename nor servname provided")),
            ("tls_error", None, ssl.SSLCertVerificationError(1, "certificate verify failed")),
            ("tls_error", None, ssl.SSLError("WRONG_VERSION_NUMBER")),
            ("timeout", None, TimeoutError("timed out")),
            ("connection_error", None, ConnectionRefusedError("connection refused")),
            ("connection_error", None, http.client.RemoteDisconnected("closed")),
            ("not_found", _FakeHTTPResponse(404, b"Not Found"), None),
            ("bad_gateway", _FakeHTTPResponse(502, b"Bad Gateway"), None),
            ("bad_gateway", _FakeHTTPResponse(503, b"Service Unavailable"), None),
            ("bad_gateway", _FakeHTTPResponse(504, b"Gateway Timeout"), None),
            ("mismatch", _FakeHTTPResponse(200, b"welcome to nginx", {HEALTHZ_SERVICE_HEADER: HEALTHZ_SERVICE_VALUE}), None),
            ("mismatch", _FakeHTTPResponse(200, b"ready\n", {}), None),
            ("mismatch", _FakeHTTPResponse(200, b"ready\n", {HEALTHZ_SERVICE_HEADER: "other-app"}), None),
            ("mismatch", _FakeHTTPResponse(403, b"Forbidden"), None),
        ]
        for expected_status, response, exc in cases:
            with self.subTest(expected_status=expected_status, exc=type(exc).__name__ if exc else response.status):
                conn = _FakeConnection(response=response, exc=exc)
                result = self._probe_with(conn)
                self.assertFalse(result.ok)
                self.assertEqual(result.status, expected_status)
                self.assertTrue(result.hint, f"Expected actionable hint for {expected_status}")
                self.assertTrue(conn.closed)

    def test_probe_rejects_non_https_origin(self):
        adapter = UrllibHealthProbeAdapter(connection_factory=lambda *a: _FakeConnection())
        with self.assertRaises(ValueError):
            adapter.probe("http://mcp.example.test")


class _FakeStdout:
    def __init__(self, chunks: list[bytes], *, block_after: bool = False):
        self._chunks = list(chunks)
        self._block_after = block_after
        self._unblock = threading.Event()

    def read1(self, _size: int = 4096) -> bytes:
        if self._chunks:
            return self._chunks.pop(0)
        if self._block_after:
            self._unblock.wait(timeout=5.0)
        return b""

    def release(self) -> None:
        self._unblock.set()

    def close(self) -> None:
        self._unblock.set()


class _FakeProc:
    def __init__(self, chunks: list[bytes], *, returncode: int | None = None, block_stdout: bool = False):
        self.stdout = _FakeStdout(chunks, block_after=block_stdout)
        self.returncode = returncode
        self.terminated = False
        self.killed = False
        self.argv: list[str] = []
        self.env: dict[str, str] | None = None

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True
        if self.returncode is None:
            self.returncode = 0
        self.stdout.release()

    def kill(self) -> None:
        self.killed = True
        if self.returncode is None:
            self.returncode = -9
        self.stdout.release()

    def wait(self, timeout: float | None = None) -> int:
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


class TunnelAdapterTests(unittest.TestCase):
    def test_detect_cloudflared_installed_extracts_version(self):
        def fake_version(argv):
            return subprocess.CompletedProcess(argv, 0, stdout="cloudflared version 2025.4.0 (built 2025-04-01)\n", stderr="")

        adapter = CloudflaredTunnelAdapter(
            which_fn=lambda: "/opt/homebrew/bin/cloudflared",
            version_runner=fake_version,
        )
        status = adapter.detect_cloudflared(platform="darwin")
        self.assertIsInstance(status, CloudflaredStatus)
        self.assertTrue(status.installed)
        self.assertEqual(status.executable, "/opt/homebrew/bin/cloudflared")
        self.assertEqual(status.version, "cloudflared version 2025.4.0 (built 2025-04-01)")
        self.assertEqual(status.platform, "darwin")
        self.assertEqual(status.install_hint, "")

    def test_detect_cloudflared_missing_returns_os_specific_install_hints(self):
        adapter = CloudflaredTunnelAdapter(which_fn=lambda: None)
        mac = adapter.detect_cloudflared(platform="darwin")
        win = adapter.detect_cloudflared(platform="win32")
        linux = adapter.detect_cloudflared(platform="linux")

        self.assertFalse(mac.installed)
        self.assertIn("brew install cloudflared", mac.install_hint)
        self.assertFalse(win.installed)
        self.assertIn("winget install Cloudflare.cloudflared", win.install_hint)
        self.assertFalse(linux.installed)
        self.assertIn("developers.cloudflare.com", linux.install_hint)
        self.assertEqual(mac.install_hint, cloudflared_install_hint("darwin"))

    def test_start_quick_tunnel_parses_trycloudflare_url_and_stops_cleanly(self):
        proc = _FakeProc(
            [b"INF Starting tunnel\n", b"INF |  https://bright-fox-123.trycloudflare.com  |\n"],
            returncode=None,
            block_stdout=True,
        )
        captured: dict[str, object] = {}

        def fake_popen(argv, **kwargs):
            captured["argv"] = list(argv)
            captured["kwargs"] = kwargs
            return proc

        adapter = CloudflaredTunnelAdapter(
            which_fn=lambda: "/usr/local/bin/cloudflared",
            popen_fn=fake_popen,
        )
        handle = adapter.start_quick_tunnel(47645, timeout=2.0)
        self.assertIsInstance(handle, TunnelHandle)
        self.assertEqual(handle.origin, "https://bright-fox-123.trycloudflare.com")
        self.assertEqual(handle.mode, "cloudflare_quick")
        self.assertTrue(handle.is_running())
        self.assertIn("http://127.0.0.1:47645", captured["argv"])

        handle.stop()
        self.assertTrue(proc.terminated)
        self.assertFalse(handle.is_running())

    def test_start_quick_tunnel_error_branches(self):
        missing = CloudflaredTunnelAdapter(which_fn=lambda: None)
        with self.assertRaises(TunnelStartError) as ctx:
            missing.start_quick_tunnel(47645, platform="darwin")
        self.assertEqual(ctx.exception.code, "missing_cloudflared")
        self.assertIn("brew install cloudflared", ctx.exception.hint)

        # Rate limit 429
        rate_proc = _FakeProc([b"ERR failed to request quick Tunnel: 429 Too Many Requests\n"], returncode=1)
        rate_adapter = CloudflaredTunnelAdapter(
            which_fn=lambda: "/usr/bin/cloudflared",
            popen_fn=lambda argv, **kw: rate_proc,
        )
        with self.assertRaises(TunnelStartError) as ctx:
            rate_adapter.start_quick_tunnel(47645, timeout=2.0)
        self.assertEqual(ctx.exception.code, "rate_limit")

        # Early exit without URL
        exit_proc = _FakeProc([b"ERR network unreachable\n"], returncode=1)
        exit_adapter = CloudflaredTunnelAdapter(
            which_fn=lambda: "/usr/bin/cloudflared",
            popen_fn=lambda argv, **kw: exit_proc,
        )
        with self.assertRaises(TunnelStartError) as ctx:
            exit_adapter.start_quick_tunnel(47645, timeout=2.0)
        self.assertEqual(ctx.exception.code, "no_url")

        # Startup timeout
        slow_proc = _FakeProc([], returncode=None, block_stdout=True)
        timeout_adapter = CloudflaredTunnelAdapter(
            which_fn=lambda: "/usr/bin/cloudflared",
            popen_fn=lambda argv, **kw: slow_proc,
        )
        with self.assertRaises(TunnelStartError) as ctx:
            timeout_adapter.start_quick_tunnel(47645, timeout=0.05)
        self.assertEqual(ctx.exception.code, "timeout")
        self.assertTrue(slow_proc.terminated)

        # Cancelled via stop_event
        cancel_proc = _FakeProc([], returncode=None, block_stdout=True)
        stop_ev = threading.Event()
        stop_ev.set()
        cancel_adapter = CloudflaredTunnelAdapter(
            which_fn=lambda: "/usr/bin/cloudflared",
            popen_fn=lambda argv, **kw: cancel_proc,
        )
        with self.assertRaises(TunnelStartError) as ctx:
            cancel_adapter.start_quick_tunnel(47645, stop_event=stop_ev, timeout=2.0)
        self.assertEqual(ctx.exception.code, "cancelled")
        self.assertTrue(cancel_proc.terminated)

    def test_start_named_tunnel_validates_launches_and_handles_early_exit(self):
        running_proc = _FakeProc([b"INF Registered tunnel connection\n"], returncode=None, block_stdout=True)
        captured: dict[str, object] = {}

        def fake_popen(argv, **kwargs):
            captured["argv"] = list(argv)
            captured["env"] = dict(kwargs.get("env") or {})
            return running_proc

        adapter = CloudflaredTunnelAdapter(
            which_fn=lambda: "/usr/local/bin/cloudflared",
            popen_fn=fake_popen,
        )
        handle = adapter.start_named_tunnel(
            "eyJ-fake-token",
            "https://mcp.example.test/",
            47645,
            startup_wait=0.02,
        )
        self.assertEqual(handle.origin, "https://mcp.example.test")
        self.assertEqual(handle.mode, "cloudflare_named")
        self.assertEqual(captured["env"]["TUNNEL_TOKEN"], "eyJ-fake-token")
        self.assertTrue(handle.is_running())
        handle.stop()
        self.assertTrue(running_proc.terminated)

        # Missing token
        with self.assertRaises(TunnelStartError) as ctx:
            adapter.start_named_tunnel("   ", "https://mcp.example.test", 47645, startup_wait=0.01)
        self.assertEqual(ctx.exception.code, "missing_token")

        # Non-HTTPS origin
        with self.assertRaises(TunnelStartError) as ctx:
            adapter.start_named_tunnel("tok-123", "http://mcp.example.test", 47645, startup_wait=0.01)
        self.assertEqual(ctx.exception.code, "invalid_origin")

        # Early exit with error output
        crash_proc = _FakeProc([b"ERR invalid tunnel token\n"], returncode=1)
        crash_adapter = CloudflaredTunnelAdapter(
            which_fn=lambda: "/usr/local/bin/cloudflared",
            popen_fn=lambda argv, **kw: crash_proc,
        )
        with self.assertRaises(TunnelStartError) as ctx:
            crash_adapter.start_named_tunnel("bad-tok", "https://mcp.example.test", 47645, startup_wait=0.05)
        self.assertEqual(ctx.exception.code, "exited_early")
        self.assertIn("invalid tunnel token", str(ctx.exception))


class ReverseProxyTemplateTests(unittest.TestCase):
    def test_nginx_template_includes_streamable_http_headers_and_disables_mcp_access_log(self):
        self.assertEqual(PROXY_TEMPLATE_KINDS, ("nginx", "caddy"))
        rendered = render_reverse_proxy_template("nginx", "https://mcp.example.test/", 47645)

        self.assertIn("server_name mcp.example.test;", rendered)
        self.assertIn("proxy_pass http://127.0.0.1:47645;", rendered)
        self.assertIn("proxy_http_version 1.1;", rendered)
        self.assertIn("proxy_buffering off;", rendered)
        self.assertIn("proxy_cache off;", rendered)
        self.assertIn("proxy_read_timeout", rendered)
        self.assertIn("proxy_send_timeout", rendered)
        self.assertIn("proxy_set_header Host $http_host;", rendered)
        self.assertIn("proxy_set_header X-Forwarded-Proto $scheme;", rendered)
        self.assertIn("proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;", rendered)

        # Ensure access_log off is explicitly inside the /mcp/ location block
        mcp_idx = rendered.index("location /mcp/")
        mcp_end = rendered.index("}", mcp_idx)
        mcp_block = rendered[mcp_idx:mcp_end]
        self.assertIn("access_log off;", mcp_block)
        self.assertIn("proxy_buffering off;", mcp_block)

    def test_caddy_template_includes_streamable_http_flush_and_skips_mcp_access_log(self):
        rendered = render_reverse_proxy_template("caddy", "https://mcp.example.test", 48000)

        self.assertIn("mcp.example.test {", rendered)
        self.assertIn("reverse_proxy 127.0.0.1:48000", rendered)
        self.assertIn("flush_interval -1", rendered)
        self.assertIn("log_skip /mcp/*", rendered)
        self.assertIn("X-Forwarded-Proto", rendered)

    def test_template_validation_rejects_invalid_kind_origin_or_port(self):
        with self.assertRaises(ValueError):
            render_reverse_proxy_template("apache", "https://mcp.example.test", 47645)
        with self.assertRaises(ValueError):
            render_reverse_proxy_template("nginx", "http://mcp.example.test", 47645)
        with self.assertRaises(ValueError):
            render_reverse_proxy_template("caddy", "https://mcp.example.test/subpath", 47645)
        with self.assertRaises(ValueError):
            render_reverse_proxy_template("nginx", "https://mcp.example.test", 80)


class _StubProbeAdapter(HealthProbeAdapter):
    def __init__(self, result: HealthProbeResult | None = None):
        self.result = result or HealthProbeResult(
            ok=True,
            status="ok",
            url="https://stub.example.test/healthz",
            http_status=200,
            detail="ready",
            hint="ok",
            latency_ms=12,
        )
        self.calls: list[tuple[str, float]] = []

    def probe(self, origin: str, *, timeout: float = 8.0, directory=None) -> HealthProbeResult:
        self.calls.append((origin, timeout))
        return HealthProbeResult(
            ok=self.result.ok,
            status=self.result.status,
            url=f"{origin.rstrip('/')}/healthz",
            http_status=self.result.http_status,
            detail=self.result.detail,
            hint=self.result.hint,
            latency_ms=self.result.latency_ms,
            headers=self.result.headers,
        )


class _StubTunnelHandle(TunnelHandle):
    def __init__(self, origin: str, mode: str):
        self._origin = origin
        self._mode = mode
        self._running = True
        self.stopped = False

    @property
    def origin(self) -> str:
        return self._origin

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def returncode(self) -> int | None:
        return None if self._running else 0

    def is_running(self) -> bool:
        return self._running

    def stop(self) -> None:
        self._running = False
        self.stopped = True


class _StubTunnelAdapter(TunnelAdapter):
    def __init__(
        self,
        *,
        installed: bool = True,
        quick_origin: str = "https://quick-demo.trycloudflare.com",
        quick_error: TunnelStartError | None = None,
        named_error: TunnelStartError | None = None,
    ):
        self.installed = installed
        self.quick_origin = quick_origin
        self.quick_error = quick_error
        self.named_error = named_error
        self.detect_calls: list[str | None] = []
        self.quick_calls: list[int] = []
        self.named_calls: list[tuple[str, str, int]] = []
        self.handles: list[_StubTunnelHandle] = []

    def detect_cloudflared(self, *, platform: str | None = None, directory=None) -> CloudflaredStatus:
        self.detect_calls.append(platform)
        if not self.installed:
            return CloudflaredStatus(
                installed=False,
                platform=platform or "darwin",
                install_hint=cloudflared_install_hint(platform or "darwin", directory=directory),
            )
        return CloudflaredStatus(
            installed=True,
            executable="/usr/local/bin/cloudflared",
            version="cloudflared version 2025.4.0",
            platform=platform or "darwin",
            install_hint="",
        )

    def start_quick_tunnel(self, local_port: int, *, stop_event=None, timeout: float = 45.0, platform=None, directory=None) -> TunnelHandle:
        self.quick_calls.append(local_port)
        if self.quick_error is not None:
            raise self.quick_error
        handle = _StubTunnelHandle(self.quick_origin, "cloudflare_quick")
        self.handles.append(handle)
        return handle

    def start_named_tunnel(self, tunnel_token: str, origin: str, local_port: int, *, stop_event=None, startup_wait: float = 1.5, platform=None, directory=None) -> TunnelHandle:
        self.named_calls.append((tunnel_token, origin, local_port))
        if self.named_error is not None:
            raise self.named_error
        handle = _StubTunnelHandle(origin.rstrip("/"), "cloudflare_named")
        self.handles.append(handle)
        return handle


class ProxyWizardCoreTests(unittest.TestCase):
    def test_none_mode_disables_remote_and_preserves_other_config_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            gc_config.save_config(
                state,
                {
                    "remote_enabled": True,
                    "proxy_mode": "self_hosted",
                    "origin": "https://old.example.test",
                    "web_file_cards": "off",
                    "local_cli_approval": "desktop_approval",
                },
            )
            result = apply_wizard_config(state, proxy_mode="none")
            self.assertTrue(result["saved"])
            self.assertFalse(result["remoteEnabled"])
            self.assertEqual(result["proxyMode"], "none")
            self.assertEqual(result["remoteMcpUrl"], "")

            persisted = gc_config.load_config(state)
            self.assertFalse(persisted["remote_enabled"])
            self.assertEqual(persisted["proxy_mode"], "none")
            self.assertEqual(persisted["origin"], "")
            self.assertEqual(persisted["tunnel_token"], "")
            # Unrelated preferences preserved
            self.assertEqual(persisted["web_file_cards"], "off")
            self.assertEqual(persisted["local_cli_approval"], "desktop_approval")

    def test_cloudflare_quick_auto_generates_secret_probes_ephemeral_url_and_stops_temp_tunnel(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            tunnel = _StubTunnelAdapter(installed=True, quick_origin="https://vivid-wave.trycloudflare.com")
            probe = _StubProbeAdapter()

            result = apply_wizard_config(
                state,
                proxy_mode="cloudflare_quick",
                start_tunnel=True,
                probe=True,
                tunnel_adapter=tunnel,
                probe_adapter=probe,
            )
            self.assertTrue(result["saved"])
            self.assertTrue(result["remoteEnabled"])
            self.assertEqual(result["remoteAuth"], "secret-url")
            self.assertEqual(result["proxyMode"], "cloudflare_quick")
            self.assertGreaterEqual(len(result["secretToken"]), 32)
            self.assertEqual(result["activeOrigin"], "https://vivid-wave.trycloudflare.com")
            self.assertEqual(
                result["remoteMcpUrl"],
                f"https://vivid-wave.trycloudflare.com/mcp/{result['secretToken']}",
            )
            self.assertTrue(result["probe"]["ok"])
            self.assertEqual(probe.calls[0][0], "https://vivid-wave.trycloudflare.com")
            # Temporary verification tunnel was stopped cleanly
            self.assertEqual(len(tunnel.handles), 1)
            self.assertTrue(tunnel.handles[0].stopped)

            # Ephemeral trycloudflare URL is NOT hardcoded as static origin in config.json
            persisted = gc_config.load_config(state)
            self.assertTrue(persisted["remote_enabled"])
            self.assertEqual(persisted["proxy_mode"], "cloudflare_quick")
            self.assertEqual(persisted["origin"], "")
            self.assertEqual(persisted["tunnel_token"], "")

    def test_cloudflare_named_requires_token_and_https_origin_and_saves_even_when_probe_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            tunnel = _StubTunnelAdapter(installed=True)
            bad_probe = _StubProbeAdapter(
                HealthProbeResult(
                    ok=False,
                    status="bad_gateway",
                    url="https://fixed.example.test/healthz",
                    http_status=502,
                    detail="HTTP 502",
                    hint="Start local daemon first.",
                )
            )

            with self.assertRaises(ValueError):
                apply_wizard_config(state, proxy_mode="cloudflare_named", origin="https://fixed.example.test")
            with self.assertRaises(ValueError):
                apply_wizard_config(state, proxy_mode="cloudflare_named", tunnel_token="tok-123", origin="http://bad.test")

            result = apply_wizard_config(
                state,
                proxy_mode="cloudflare_named",
                origin="https://fixed.example.test/",
                tunnel_token="cf-named-token-xyz",
                probe=True,
                probe_adapter=bad_probe,
                tunnel_adapter=tunnel,
            )
            self.assertTrue(result["saved"])
            self.assertEqual(result["activeOrigin"], "https://fixed.example.test")
            self.assertFalse(result["probe"]["ok"])
            self.assertEqual(result["probe"]["status"], "bad_gateway")

            persisted = gc_config.load_config(state)
            self.assertEqual(persisted["proxy_mode"], "cloudflare_named")
            self.assertEqual(persisted["origin"], "https://fixed.example.test")
            self.assertEqual(persisted["tunnel_token"], "cf-named-token-xyz")

            # start_configured_tunnel uses saved named tunnel config
            live_handle = start_configured_tunnel(state, tunnel_adapter=tunnel)
            self.assertEqual(live_handle.origin, "https://fixed.example.test")
            self.assertEqual(tunnel.named_calls[-1][0], "cf-named-token-xyz")
            live_handle.stop()

    def test_self_hosted_custom_secret_rotate_secret_template_and_oauth_toggle(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            probe = _StubProbeAdapter()
            custom_secret = "CustomSecretToken_0123456789_abcdefghij"

            result = apply_wizard_config(
                state,
                proxy_mode="self_hosted",
                origin="https://home.example.test",
                secret_token=custom_secret,
                template_kind="nginx",
                local_port=48123,
                probe=True,
                probe_adapter=probe,
            )
            self.assertEqual(result["secretToken"], custom_secret)
            self.assertEqual(result["connectionId"], REMOTE_SECRET_CONNECTION_ID)
            self.assertEqual(result["remoteMcpUrl"], f"https://home.example.test/mcp/{custom_secret}")
            self.assertIn("access_log off;", result["template"])
            self.assertIn("127.0.0.1:48123", result["template"])
            self.assertTrue(result["probe"]["ok"])

            # Rotate secret keeps remote-secret connection ID unchanged
            rotated = rotate_remote_secret(state)
            self.assertNotEqual(rotated["secretToken"], custom_secret)
            self.assertEqual(rotated["connectionId"], REMOTE_SECRET_CONNECTION_ID)
            self.assertEqual(rotated["remoteMcpUrl"], f"https://home.example.test/mcp/{rotated['secretToken']}")

            # Switch advanced auth to OAuth 2.1
            oauth_res = apply_wizard_config(
                state,
                proxy_mode="self_hosted",
                origin="https://home.example.test",
                remote_auth="oauth",
                probe=False,
            )
            self.assertEqual(oauth_res["remoteAuth"], "oauth")
            self.assertEqual(oauth_res["mcpPath"], "/mcp")
            self.assertEqual(oauth_res["remoteMcpUrl"], "https://home.example.test/mcp")
            self.assertTrue(oauth_res["oauthPairingHint"])

            # get_wizard_state reflects saved unified config
            summary = get_wizard_state(state, tunnel_adapter=_StubTunnelAdapter(installed=False), platform="darwin")
            self.assertEqual(summary["config"]["remote_auth"], "oauth")
            self.assertEqual(summary["effectivePort"], 48123)
            self.assertEqual(summary["remoteMcpUrl"], "https://home.example.test/mcp")
            self.assertFalse(summary["cloudflared"]["installed"])
            self.assertIn("brew install cloudflared", summary["cloudflared"]["installHint"])

            # Direct helper wrappers
            self.assertEqual(
                build_remote_mcp_url("https://home.example.test/", auth_mode="oauth"),
                "https://home.example.test/mcp",
            )
            self.assertTrue(probe_public_origin("https://home.example.test", probe_adapter=probe)["ok"])
            self.assertFalse(check_cloudflared(tunnel_adapter=_StubTunnelAdapter(installed=False), platform="win32")["installed"])

    def test_cli_resolve_tunnel_context_falls_back_to_unified_config(self):
        cfg = {
            "remote_enabled": True,
            "proxy_mode": "self_hosted",
            "origin": "https://saved.example.test",
            "tunnel_token": "",
        }
        args = SimpleNamespace(origin=None, tunnel_token=None)
        with cli._resolve_tunnel_context("serve", args, 47645, cfg=cfg) as (origin, proc):
            self.assertEqual(origin, "https://saved.example.test")
            self.assertIsNone(proc)


class InteractiveAndCliSetupTests(unittest.TestCase):
    def test_interactive_setup_none_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            answers = iter(["1"])
            lines: list[str] = []
            result = run_interactive_setup(
                state,
                input_fn=lambda _prompt: next(answers),
                output_fn=lines.append,
                tunnel_adapter=_StubTunnelAdapter(installed=True),
                probe_adapter=_StubProbeAdapter(),
            )
            self.assertEqual(result["proxyMode"], "none")
            self.assertFalse(result["remoteEnabled"])
            self.assertEqual(gc_config.load_config(state)["proxy_mode"], "none")
            self.assertTrue(any("Local MCP only" in line for line in lines))
            self.assertIn(f"Local MCP endpoint: {result['localMcpUrl']}", lines)
            self.assertIn("/mcp/local", result["localMcpUrl"])

    def test_interactive_setup_self_hosted_reprompts_invalid_origin_renders_caddy_and_probes(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            probe = _StubProbeAdapter()
            custom_secret = "InteractiveSecret_0123456789_abcdefghijk"
            answers = iter([
                "4",  # self_hosted
                "http://insecure.example.test",  # invalid -> re-prompt
                "https://proxy.example.test",  # valid HTTPS origin
                "caddy",  # template choice
                "n",  # keep secret-url (do not enable OAuth)
                custom_secret,  # custom secret
                "y",  # run public /healthz probe
            ])
            lines: list[str] = []
            result = run_interactive_setup(
                state,
                input_fn=lambda _prompt: next(answers),
                output_fn=lines.append,
                probe_adapter=probe,
                tunnel_adapter=_StubTunnelAdapter(installed=True),
            )
            self.assertEqual(result["proxyMode"], "self_hosted")
            self.assertEqual(result["activeOrigin"], "https://proxy.example.test")
            self.assertEqual(result["secretToken"], custom_secret)
            self.assertEqual(result["templateKind"], "caddy")
            self.assertIn("log_skip /mcp/*", result["template"])
            self.assertTrue(result["probe"]["ok"])
            self.assertEqual(probe.calls[0][0], "https://proxy.example.test")
            joined = "\n".join(lines)
            self.assertIn("log_skip /mcp/*", joined)
            self.assertIn(f"https://proxy.example.test/mcp/{custom_secret}", joined)

    def test_interactive_setup_cloudflare_named_with_oauth_switch(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            probe = _StubProbeAdapter()
            tunnel = _StubTunnelAdapter(installed=True)
            answers = iter([
                "3",  # cloudflare_named
                "cf-token-interactive-999",
                "https://named.example.test",
                "y",  # enable OAuth 2.1 advanced mode
                "y",  # probe /healthz
                "n",  # do not launch a temporary Named Tunnel for the probe
            ])
            lines: list[str] = []
            result = run_interactive_setup(
                state,
                input_fn=lambda _prompt: next(answers),
                output_fn=lines.append,
                probe_adapter=probe,
                tunnel_adapter=tunnel,
            )
            self.assertEqual(result["proxyMode"], "cloudflare_named")
            self.assertEqual(result["remoteAuth"], "oauth")
            self.assertEqual(result["remoteMcpUrl"], "https://named.example.test/mcp")
            self.assertTrue(result["oauthPairingHint"])
            self.assertTrue(result["probe"]["ok"])
            persisted = gc_config.load_config(state)
            self.assertEqual(persisted["remote_auth"], "oauth")
            self.assertEqual(persisted["tunnel_token"], "cf-token-interactive-999")

    def test_interactive_setup_cloudflare_quick_missing_cloudflared_and_with_test_probe(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            missing_tunnel = _StubTunnelAdapter(installed=False)
            answers = iter([
                "2",  # cloudflare_quick
                "n",  # secret-url
                "",  # auto-generate 256-bit secret
            ])
            lines: list[str] = []
            result = run_interactive_setup(
                state,
                input_fn=lambda _prompt: next(answers),
                output_fn=lines.append,
                tunnel_adapter=missing_tunnel,
                probe_adapter=_StubProbeAdapter(),
                platform="darwin",
            )
            self.assertEqual(result["proxyMode"], "cloudflare_quick")
            self.assertFalse(result["cloudflared"]["installed"])
            self.assertTrue(any("brew install cloudflared" in line for line in lines))

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            ready_tunnel = _StubTunnelAdapter(installed=True, quick_origin="https://test-quick.trycloudflare.com")
            probe = _StubProbeAdapter()
            answers = iter([
                "2",  # cloudflare_quick
                "n",  # secret-url
                "",  # auto-generate
                "y",  # test quick tunnel & probe now
            ])
            lines = []
            result = run_interactive_setup(
                state,
                input_fn=lambda _prompt: next(answers),
                output_fn=lines.append,
                tunnel_adapter=ready_tunnel,
                probe_adapter=probe,
            )
            self.assertEqual(result["activeOrigin"], "https://test-quick.trycloudflare.com")
            self.assertTrue(result["probe"]["ok"])
            self.assertTrue(ready_tunnel.handles[0].stopped)

    def test_cli_setup_noninteractive_modes_and_json_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            with patch.dict(os.environ, {"GEMINI_CONNECT_STATE_DIR": str(state)}):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    cli.main([
                        "setup",
                        "--mode",
                        "self_hosted",
                        "--origin",
                        "https://example.test",
                        "--template",
                        "nginx",
                        "--no-probe",
                        "--json",
                    ])
                payload = json.loads(buf.getvalue())
                self.assertTrue(payload["saved"])
                self.assertEqual(payload["proxyMode"], "self_hosted")
                self.assertEqual(payload["remoteAuth"], "secret-url")
                self.assertIn("access_log off;", payload["template"])
                self.assertIsNone(payload["probe"])
                first_secret = payload["secretToken"]
                self.assertGreaterEqual(len(first_secret), 32)
                self.assertEqual(payload["remoteMcpUrl"], f"https://example.test/mcp/{first_secret}")

                # Rotate secret with probe via stub adapter
                stub_probe = _StubProbeAdapter()
                buf = io.StringIO()
                with patch("gemini_connect.proxy_wizard.UrllibHealthProbeAdapter", return_value=stub_probe):
                    with redirect_stdout(buf):
                        cli.main([
                            "setup",
                            "--mode",
                            "self_hosted",
                            "--origin",
                            "https://example.test",
                            "--rotate-secret",
                            "--probe",
                            "--json",
                        ])
                rotated = json.loads(buf.getvalue())
                self.assertNotEqual(rotated["secretToken"], first_secret)
                self.assertTrue(rotated["probe"]["ok"])
                self.assertEqual(stub_probe.calls[0][0], "https://example.test")

                # Named tunnel with OAuth
                buf = io.StringIO()
                with patch(
                    "gemini_connect.proxy_wizard.CloudflaredTunnelAdapter",
                    return_value=_StubTunnelAdapter(installed=True),
                ):
                    with redirect_stdout(buf):
                        cli.main([
                            "setup",
                            "--mode",
                            "cloudflare_named",
                            "--origin",
                            "https://named.example.test",
                            "--tunnel-token",
                            "tok-cli-123",
                            "--auth",
                            "oauth",
                            "--no-probe",
                            "--json",
                        ])
                named = json.loads(buf.getvalue())
                self.assertEqual(named["proxyMode"], "cloudflare_named")
                self.assertEqual(named["remoteAuth"], "oauth")
                self.assertEqual(named["remoteMcpUrl"], "https://named.example.test/mcp")
                self.assertTrue(named["oauthPairingHint"])

                # Switch back to local-only (none)
                buf = io.StringIO()
                with redirect_stdout(buf):
                    cli.main(["setup", "--mode", "none", "--json"])
                local_only = json.loads(buf.getvalue())
                self.assertFalse(local_only["remoteEnabled"])
                self.assertEqual(local_only["proxyMode"], "none")

    def test_cli_setup_rejects_missing_required_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"GEMINI_CONNECT_STATE_DIR": tmp}):
                with self.assertRaises(SystemExit) as ctx:
                    with redirect_stdout(io.StringIO()):
                        cli.main(["setup", "--mode", "self_hosted", "--no-probe"])
                self.assertNotEqual(ctx.exception.code, 0)


if __name__ == "__main__":
    unittest.main()
