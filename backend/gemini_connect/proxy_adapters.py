"""Seam 4 external adapters for public /healthz probing and cloudflared tunnels."""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
import http.client
import os
from pathlib import Path
import queue
import re
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
from typing import Any
from urllib.parse import urlsplit

from .i18n import t
from .settings import port_number, validate_https_origin

HEALTHZ_PATH = "/healthz"
HEALTHZ_EXPECTED_BODY = "ready"
HEALTHZ_SERVICE_HEADER = "X-Gemini-Connect-Service"
HEALTHZ_SERVICE_VALUE = "gemini-connect"

PROBE_STATUSES = (
    "ok",
    "dns_error",
    "tls_error",
    "timeout",
    "not_found",
    "bad_gateway",
    "mismatch",
    "connection_error",
)

TRYCLOUDFLARE_URL_RE = re.compile(rb"https://[a-z0-9-]+\.trycloudflare\.com")
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


@dataclass(frozen=True)
class HealthProbeResult:
    """Structured result of probing `<origin>/healthz`."""

    ok: bool
    status: str
    url: str
    http_status: int | None = None
    detail: str = ""
    hint: str = ""
    latency_ms: int | None = None
    headers: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "status": self.status,
            "url": self.url,
            "httpStatus": self.http_status,
            "detail": self.detail,
            "hint": self.hint,
            "latencyMs": self.latency_ms,
            "headers": dict(self.headers),
        }


def probe_hint(
    status: str,
    *,
    http_status: int | None = None,
    directory: Path | str | None = None,
) -> str:
    """Return a localized actionable troubleshooting hint for a probe status."""
    key = f"proxy.probe_hint.{status}"
    if status == "bad_gateway":
        return t(key, directory=directory, http_status=http_status or 502)
    return t(key, directory=directory)


class HealthProbeAdapter(ABC):
    """Seam 4 abstract interface for public `/healthz` connectivity checks."""

    @abstractmethod
    def probe(
        self,
        origin: str,
        *,
        timeout: float = 8.0,
        directory: Path | str | None = None,
    ) -> HealthProbeResult:
        """Probe `<origin>/healthz` and classify connectivity or proxy misconfigurations."""


ConnectionFactory = Callable[[str, int, float, ssl.SSLContext], Any]


def _default_https_connection_factory(
    host: str,
    port: int,
    timeout: float,
    context: ssl.SSLContext,
) -> http.client.HTTPSConnection:
    return http.client.HTTPSConnection(host, port, timeout=timeout, context=context)


class UrllibHealthProbeAdapter(HealthProbeAdapter):
    """Standard-library HTTPS `/healthz` prober with structured fault classification."""

    def __init__(
        self,
        *,
        connection_factory: ConnectionFactory | None = None,
        ssl_context: ssl.SSLContext | None = None,
    ):
        self._connection_factory = connection_factory or _default_https_connection_factory
        self._ssl_context = ssl_context

    def probe(
        self,
        origin: str,
        *,
        timeout: float = 8.0,
        directory: Path | str | None = None,
    ) -> HealthProbeResult:
        normalized = validate_https_origin(origin)
        parsed = urlsplit(normalized)
        host = parsed.hostname or ""
        port = parsed.port or 443
        url = f"{normalized}{HEALTHZ_PATH}"
        context = self._ssl_context or ssl.create_default_context()
        started = time.monotonic()

        conn = self._connection_factory(host, port, float(timeout), context)
        try:
            conn.request(
                "GET",
                HEALTHZ_PATH,
                headers={
                    "Accept": "text/plain, */*",
                    "User-Agent": "gemini-connect-setup-probe/1",
                },
            )
            response = conn.getresponse()
            raw_body = response.read(4096)
            http_status = int(response.status)
            raw_headers = {str(k): str(v) for k, v in response.getheaders()}
        except socket.gaierror as exc:
            return self._failure("dns_error", url, detail=str(exc), started=started, directory=directory)
        except ssl.SSLError as exc:
            return self._failure("tls_error", url, detail=str(exc), started=started, directory=directory)
        except (TimeoutError, socket.timeout) as exc:
            return self._failure("timeout", url, detail=str(exc), started=started, directory=directory)
        except (http.client.HTTPException, OSError) as exc:
            return self._failure("connection_error", url, detail=str(exc), started=started, directory=directory)
        finally:
            try:
                conn.close()
            except Exception:
                pass

        latency_ms = max(0, int((time.monotonic() - started) * 1000))
        if http_status == 404:
            return HealthProbeResult(
                ok=False,
                status="not_found",
                url=url,
                http_status=http_status,
                detail="HTTP 404 Not Found",
                hint=probe_hint("not_found", directory=directory),
                latency_ms=latency_ms,
                headers=raw_headers,
            )
        if http_status in (502, 503, 504):
            return HealthProbeResult(
                ok=False,
                status="bad_gateway",
                url=url,
                http_status=http_status,
                detail=f"HTTP {http_status}",
                hint=probe_hint("bad_gateway", http_status=http_status, directory=directory),
                latency_ms=latency_ms,
                headers=raw_headers,
            )
        if http_status != 200:
            return HealthProbeResult(
                ok=False,
                status="mismatch",
                url=url,
                http_status=http_status,
                detail=f"Unexpected HTTP status {http_status}",
                hint=probe_hint("mismatch", directory=directory),
                latency_ms=latency_ms,
                headers=raw_headers,
            )

        body_text = raw_body.decode("utf-8", errors="replace").strip()
        service_header = ""
        for key, value in raw_headers.items():
            if key.lower() == HEALTHZ_SERVICE_HEADER.lower():
                service_header = value.strip()
                break

        if body_text != HEALTHZ_EXPECTED_BODY:
            return HealthProbeResult(
                ok=False,
                status="mismatch",
                url=url,
                http_status=http_status,
                detail=f"Unexpected /healthz body: {body_text[:120]!r}",
                hint=probe_hint("mismatch", directory=directory),
                latency_ms=latency_ms,
                headers=raw_headers,
            )
        if service_header != HEALTHZ_SERVICE_VALUE:
            return HealthProbeResult(
                ok=False,
                status="mismatch",
                url=url,
                http_status=http_status,
                detail=(
                    f"Missing or mismatched {HEALTHZ_SERVICE_HEADER} header "
                    f"(got {service_header!r}, expected {HEALTHZ_SERVICE_VALUE!r})"
                ),
                hint=probe_hint("mismatch", directory=directory),
                latency_ms=latency_ms,
                headers=raw_headers,
            )

        return HealthProbeResult(
            ok=True,
            status="ok",
            url=url,
            http_status=http_status,
            detail="ready",
            hint=probe_hint("ok", directory=directory),
            latency_ms=latency_ms,
            headers=raw_headers,
        )

    @staticmethod
    def _failure(
        status: str,
        url: str,
        *,
        detail: str,
        started: float,
        directory: Path | str | None,
    ) -> HealthProbeResult:
        latency_ms = max(0, int((time.monotonic() - started) * 1000))
        return HealthProbeResult(
            ok=False,
            status=status,
            url=url,
            http_status=None,
            detail=detail,
            hint=probe_hint(status, directory=directory),
            latency_ms=latency_ms,
        )


def _normalize_platform(platform: str | None) -> str:
    raw = (sys.platform if platform is None else platform).lower()
    if raw.startswith("darwin"):
        return "darwin"
    if raw.startswith("win"):
        return "win32"
    return "linux"


def cloudflared_install_hint(
    platform: str | None = None,
    *,
    directory: Path | str | None = None,
) -> str:
    """Return an OS-specific cloudflared installation hint."""
    plat = _normalize_platform(platform)
    return t(f"proxy.cloudflared_install.{plat}", directory=directory)


@dataclass(frozen=True)
class CloudflaredStatus:
    """Structured result of checking whether `cloudflared` is installed locally."""

    installed: bool
    executable: str | None = None
    version: str | None = None
    platform: str = ""
    install_hint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "installed": self.installed,
            "executable": self.executable,
            "version": self.version,
            "platform": self.platform,
            "installHint": self.install_hint,
        }


class TunnelStartError(ValueError):
    """Structured error raised when starting a tunnel fails."""

    def __init__(self, code: str, message: str, *, hint: str = ""):
        super().__init__(message)
        self.code = code
        self.hint = hint


class TunnelHandle(ABC):
    """Stoppable handle for a running tunnel."""

    @property
    @abstractmethod
    def origin(self) -> str:
        """Public HTTPS origin served by this tunnel."""

    @property
    @abstractmethod
    def mode(self) -> str:
        """Tunnel mode (`cloudflare_quick` or `cloudflare_named`)."""

    @property
    @abstractmethod
    def returncode(self) -> int | None:
        """Exit code if the tunnel has exited, otherwise None."""

    @abstractmethod
    def is_running(self) -> bool:
        """Return True while the tunnel process is still running."""

    @abstractmethod
    def stop(self) -> None:
        """Gracefully stop the tunnel process (idempotent)."""

    def to_dict(self) -> dict[str, Any]:
        return {
            "origin": self.origin,
            "mode": self.mode,
            "running": self.is_running(),
            "returncode": self.returncode,
        }


def _terminate_process(proc: Any) -> None:
    if proc is None:
        return
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


class ProcessTunnelHandle(TunnelHandle):
    """Subprocess-backed tunnel handle."""

    def __init__(self, *, origin: str, mode: str, proc: Any):
        self._origin = origin
        self._mode = mode
        self._proc = proc

    @property
    def origin(self) -> str:
        return self._origin

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def process(self) -> Any:
        return self._proc

    @property
    def returncode(self) -> int | None:
        return self._proc.poll()

    def is_running(self) -> bool:
        return self._proc.poll() is None

    def stop(self) -> None:
        _terminate_process(self._proc)


class TunnelAdapter(ABC):
    """Seam 4 abstract interface for detecting and launching Cloudflare tunnels."""

    @abstractmethod
    def detect_cloudflared(
        self,
        *,
        platform: str | None = None,
        directory: Path | str | None = None,
    ) -> CloudflaredStatus:
        """Check whether `cloudflared` is installed and return OS-specific install hints if missing."""

    @abstractmethod
    def start_quick_tunnel(
        self,
        local_port: int,
        *,
        stop_event: threading.Event | None = None,
        timeout: float = 45.0,
        platform: str | None = None,
        directory: Path | str | None = None,
    ) -> TunnelHandle:
        """Launch a Cloudflare Quick Tunnel and return a stoppable handle with its `trycloudflare.com` origin."""

    @abstractmethod
    def start_named_tunnel(
        self,
        tunnel_token: str,
        origin: str,
        local_port: int,
        *,
        stop_event: threading.Event | None = None,
        startup_wait: float = 1.5,
        platform: str | None = None,
        directory: Path | str | None = None,
    ) -> TunnelHandle:
        """Launch a Cloudflare Named Tunnel with a fixed HTTPS origin and return a stoppable handle."""


def _default_find_cloudflared() -> str | None:
    found = shutil.which("cloudflared")
    if found:
        return found
    if os.name == "nt":
        candidates = [
            Path(sys.executable).resolve().parents[1] / "bin" / "cloudflared.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "GeminiConnect" / "install" / "bin" / "cloudflared.exe",
        ]
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
    return None


def _default_version_runner(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(argv),
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
        creationflags=_NO_WINDOW,
    )


def _quick_tunnel_protocol_args() -> list[str]:
    protocol = (os.environ.get("GEMINI_CONNECT_TUNNEL_PROTOCOL") or "http2").strip().casefold()
    if protocol in ("http2", "quic"):
        return ["--protocol", protocol]
    return []


def _read_chunk(stream: Any, size: int = 4096) -> bytes:
    if hasattr(stream, "read1"):
        return stream.read1(size)
    return stream.read(size)


class CloudflaredTunnelAdapter(TunnelAdapter):
    """Default local `cloudflared` implementation of `TunnelAdapter`."""

    def __init__(
        self,
        *,
        which_fn: Callable[[], str | None] | None = None,
        version_runner: Callable[[Sequence[str]], subprocess.CompletedProcess[str]] | None = None,
        popen_fn: Callable[..., Any] | None = None,
    ):
        self._which_fn = which_fn or _default_find_cloudflared
        self._version_runner = version_runner or _default_version_runner
        self._popen_fn = popen_fn or subprocess.Popen

    def detect_cloudflared(
        self,
        *,
        platform: str | None = None,
        directory: Path | str | None = None,
    ) -> CloudflaredStatus:
        plat = _normalize_platform(platform)
        executable = self._which_fn()
        if not executable:
            return CloudflaredStatus(
                installed=False,
                executable=None,
                version=None,
                platform=plat,
                install_hint=cloudflared_install_hint(plat, directory=directory),
            )
        version: str | None = None
        try:
            completed = self._version_runner([executable, "--version"])
            raw = (completed.stdout or completed.stderr or "").strip()
            if raw:
                version = raw.splitlines()[0].strip()
        except (OSError, subprocess.SubprocessError):
            version = None
        return CloudflaredStatus(
            installed=True,
            executable=executable,
            version=version,
            platform=plat,
            install_hint="",
        )

    def start_quick_tunnel(
        self,
        local_port: int,
        *,
        stop_event: threading.Event | None = None,
        timeout: float = 45.0,
        platform: str | None = None,
        directory: Path | str | None = None,
    ) -> TunnelHandle:
        valid_port = port_number(local_port)
        executable = self._which_fn()
        if not executable:
            hint = cloudflared_install_hint(platform, directory=directory)
            raise TunnelStartError(
                "missing_cloudflared",
                f"{t('desktop.missing_cloudflared', directory=directory)} {hint}",
                hint=hint,
            )

        proc = self._popen_fn(
            [
                executable,
                "tunnel",
                "--no-autoupdate",
                "--config",
                os.devnull,
                "--url",
                f"http://127.0.0.1:{valid_port}",
                *_quick_tunnel_protocol_args(),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=_NO_WINDOW,
        )
        try:
            result: queue.Queue[tuple[str | None, str | None]] = queue.Queue(maxsize=1)

            def drain() -> None:
                tail = b""
                reported = False
                stream = proc.stdout
                try:
                    if stream is not None:
                        while True:
                            chunk = _read_chunk(stream, 4096)
                            if not chunk:
                                break
                            if not reported:
                                tail = (tail + chunk)[-16384:]
                                match = TRYCLOUDFLARE_URL_RE.search(tail)
                                if match:
                                    result.put((match.group().decode("ascii"), None))
                                    reported = True
                except (OSError, ValueError):
                    pass
                finally:
                    if stream is not None:
                        try:
                            stream.close()
                        except OSError:
                            pass
                    if not reported:
                        result.put((None, tail[-500:].decode("utf-8", errors="replace")))

            threading.Thread(target=drain, daemon=True).start()
            deadline = time.monotonic() + max(0.01, float(timeout))
            while True:
                if stop_event is not None and stop_event.is_set():
                    raise TunnelStartError(
                        "cancelled",
                        t("desktop.quick_tunnel_cancelled", directory=directory),
                    )
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TunnelStartError(
                        "timeout",
                        t("desktop.quick_tunnel_timeout", directory=directory),
                    )
                wait_slice = min(remaining, 0.05) if stop_event is not None else min(remaining, 0.2)
                try:
                    url, error = result.get(timeout=wait_slice)
                    break
                except queue.Empty:
                    continue

            if error is not None or not url:
                detail = (error or "").strip()
                if "429" in detail or "Too Many Requests" in detail:
                    raise TunnelStartError(
                        "rate_limit",
                        t("desktop.quick_tunnel_rate_limit", directory=directory),
                    )
                raise TunnelStartError(
                    "no_url",
                    t("desktop.quick_tunnel_no_url", directory=directory, detail=detail),
                )
            return ProcessTunnelHandle(origin=url, mode="cloudflare_quick", proc=proc)
        except BaseException:
            _terminate_process(proc)
            raise

    def start_named_tunnel(
        self,
        tunnel_token: str,
        origin: str,
        local_port: int,
        *,
        stop_event: threading.Event | None = None,
        startup_wait: float = 1.5,
        platform: str | None = None,
        directory: Path | str | None = None,
    ) -> TunnelHandle:
        port_number(local_port)
        cleaned_token = (tunnel_token or "").strip()
        if not cleaned_token or any(ord(ch) < 32 for ch in cleaned_token):
            raise TunnelStartError(
                "missing_token",
                t("desktop.named_tunnel_missing_token", directory=directory),
            )
        try:
            validated_origin = validate_https_origin(origin)
        except ValueError as exc:
            raise TunnelStartError(
                "invalid_origin",
                t("desktop.named_tunnel_missing_origin", directory=directory),
            ) from exc

        executable = self._which_fn()
        if not executable:
            hint = cloudflared_install_hint(platform, directory=directory)
            raise TunnelStartError(
                "missing_cloudflared",
                f"{t('desktop.named_tunnel_missing_cloudflared', directory=directory)} {hint}",
                hint=hint,
            )

        env = os.environ.copy()
        env["TUNNEL_TOKEN"] = cleaned_token
        proc = self._popen_fn(
            [executable, "tunnel", "--no-autoupdate", "run"],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=_NO_WINDOW,
        )
        try:
            tail = bytearray()
            drain_done = threading.Event()

            def drain() -> None:
                stream = proc.stdout
                try:
                    if stream is not None:
                        while True:
                            chunk = _read_chunk(stream, 4096)
                            if not chunk:
                                break
                            tail.extend(chunk)
                            if len(tail) > 8192:
                                del tail[:-8192]
                except (OSError, ValueError):
                    pass
                finally:
                    if stream is not None:
                        try:
                            stream.close()
                        except OSError:
                            pass
                    drain_done.set()

            threading.Thread(target=drain, daemon=True).start()
            deadline = time.monotonic() + max(0.01, float(startup_wait))
            waiter = threading.Event()
            while True:
                if stop_event is not None and stop_event.is_set():
                    raise TunnelStartError(
                        "cancelled",
                        t("desktop.tunnel_cancelled", directory=directory),
                    )
                if proc.poll() is not None:
                    drain_done.wait(timeout=0.2)
                    detail = bytes(tail[-500:]).decode("utf-8", errors="replace").strip()
                    if cleaned_token and cleaned_token in detail:
                        detail = detail.replace(cleaned_token, "[REDACTED]")
                    if not detail:
                        detail = t("desktop.named_tunnel_exit_code", directory=directory, code=proc.returncode)
                    raise TunnelStartError(
                        "exited_early",
                        t("desktop.named_tunnel_failed", directory=directory, detail=detail),
                    )
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                waiter.wait(min(remaining, 0.05))
            return ProcessTunnelHandle(origin=validated_origin, mode="cloudflare_named", proc=proc)
        except BaseException:
            _terminate_process(proc)
            raise


__all__ = [
    "HEALTHZ_EXPECTED_BODY",
    "HEALTHZ_PATH",
    "HEALTHZ_SERVICE_HEADER",
    "HEALTHZ_SERVICE_VALUE",
    "PROBE_STATUSES",
    "TRYCLOUDFLARE_URL_RE",
    "CloudflaredStatus",
    "CloudflaredTunnelAdapter",
    "HealthProbeAdapter",
    "HealthProbeResult",
    "ProcessTunnelHandle",
    "TunnelAdapter",
    "TunnelHandle",
    "TunnelStartError",
    "UrllibHealthProbeAdapter",
    "cloudflared_install_hint",
    "probe_hint",
]
