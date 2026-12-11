"""Start the local daemon without blocking the caller.

The daemon is a long-running ``gemini-connect serve`` process. Onboarding must
return to its caller, so this module spawns it detached, redirects logs, and
polls the authenticated /healthz endpoint.
"""
from __future__ import annotations

import os
import socket
import subprocess
import time
from pathlib import Path

from .autostart import resolve_daemon_command
from .config import load_config
from .native_host import health
from .settings import read_json


def _health(directory: Path) -> dict:
    try:
        _origin, info = health(directory)
    except (KeyError, OSError, ValueError, TypeError):
        return {}
    return info if isinstance(info, dict) else {}


def _port_open(port: int) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.3)
            return sock.connect_ex(("127.0.0.1", int(port))) == 0
    except OSError:
        return False


def spawn_detached(directory: Path | str, *, port: int | None = None) -> subprocess.Popen:
    """Spawn ``gemini-connect serve`` detached and return the Popen handle."""
    directory = Path(directory)
    command = resolve_daemon_command(directory, port=port)
    logs = directory / "logs"
    logs.mkdir(mode=0o700, parents=True, exist_ok=True)
    out_path = logs / "daemon.out.log"
    err_path = logs / "daemon.err.log"
    kwargs = {
        "stdin": subprocess.DEVNULL,
        "close_fds": True,
        "env": {**os.environ, "GEMINI_CONNECT_REDACT_ENDPOINT": "1"},
    }
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW
    else:
        kwargs["start_new_session"] = True
    with out_path.open("ab") as out, err_path.open("ab") as err:
        return subprocess.Popen(command, stdout=out, stderr=err, **kwargs)


def ensure_daemon(directory: Path | str, *, timeout: float = 15.0) -> dict:
    """Return a ready daemon or a structured failure; never joins the child."""
    directory = Path(directory)
    info = _health(directory)
    if info:
        return {
            "ok": True,
            "state": "ready",
            "port": info.get("port"),
            "origin": info.get("origin", ""),
            "auth": info.get("authMode", ""),
            "spawned": False,
        }

    runtime = read_json(directory / "runtime.json", {})
    if not isinstance(runtime, dict):
        runtime = {}
    cfg = load_config(directory)
    port = runtime.get("port") or cfg.get("local_port")
    if isinstance(port, int) and _port_open(port):
        return {
            "ok": False,
            "state": "unhealthy",
            "port": port,
            "detail": "A process is listening on the configured port but /healthz is not ready; restart it manually.",
        }

    try:
        process = spawn_detached(directory, port=port if isinstance(port, int) else None)
    except (OSError, ValueError) as exc:
        return {
            "ok": False,
            "state": "spawn_failed",
            "port": port,
            "detail": str(exc),
        }

    deadline = time.monotonic() + max(1.0, float(timeout))
    while time.monotonic() < deadline:
        info = _health(directory)
        if info:
            return {
                "ok": True,
                "state": "ready",
                "port": info.get("port"),
                "origin": info.get("origin", ""),
                "auth": info.get("authMode", ""),
                "spawned": True,
                "pid": getattr(process, "pid", None),
            }
        if process.poll() is not None:
            return {
                "ok": False,
                "state": "exited",
                "port": port,
                "detail": f"Daemon exited with code {process.returncode}; see {directory / 'logs' / 'daemon.err.log'}.",
            }
        time.sleep(0.5)

    return {
        "ok": False,
        "state": "timeout",
        "port": port,
        "detail": f"Daemon did not become ready within {timeout:g}s; see {directory / 'logs' / 'daemon.err.log'}.",
    }


__all__ = ["ensure_daemon", "spawn_detached"]
