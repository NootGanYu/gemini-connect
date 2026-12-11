"""Read-only diagnostics for the Gemini Connect CLI and onboarding flows.

Nothing in this module may write state. It deliberately avoids helpers such as
``SessionStore.list()`` that quarantine corrupt files.
"""
from __future__ import annotations

import json
import os
import platform
import shlex
import socket
import stat
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from . import __version__
from .config import load_config
from .connector_store import read_connectors
from .delegate_sessions import SessionRecord
from .native_host import health
from .settings import read_json

SCHEMA_VERSION = 1
_SECRET_FILES = ("secret_url.json", "local_token.json", "connectors.json", "delegate_sessions.json")


def _check(check_id: str, status: str, detail: str, *, data=None, fix=None) -> dict:
    item = {"id": check_id, "status": status, "detail": detail}
    if data is not None:
        item["data"] = data
    if fix:
        item["fix"] = fix
    return item


def _fix(command: str, reason: str, *, requires_human: bool = False, risk: str = "mutating") -> dict:
    return {
        "command": command,
        "reason": reason,
        "requiresHuman": requires_human,
        "risk": risk,
    }


def _projects_state(directory: Path) -> dict:
    path = directory / "projects.json"
    if not path.is_file():
        return {"initialized": False, "projects": {}, "default": None, "error": "not_initialized"}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError, RecursionError):
        return {"initialized": False, "projects": {}, "default": None, "error": "invalid_json"}
    projects = data.get("projects") if isinstance(data, dict) else None
    if not isinstance(projects, dict):
        return {"initialized": False, "projects": {}, "default": None, "error": "invalid_projects"}
    result = {}
    for name, spec in projects.items():
        root = spec.get("root") if isinstance(spec, dict) else None
        exists = False
        if isinstance(root, str) and root:
            try:
                exists = Path(root).is_dir()
            except OSError:
                exists = False
        result[name] = {"root": root if isinstance(root, str) else "", "exists": exists}
    default = data.get("default") if isinstance(data, dict) else None
    return {
        "initialized": True,
        "projects": result,
        "default": default if isinstance(default, str) else None,
        "error": None,
    }


def _runtime_state(directory: Path) -> dict:
    path = directory / "runtime.json"
    if not path.is_file():
        return {}
    try:
        runtime = read_json(path, {})
    except (ValueError, OSError, RecursionError):
        return {"__corrupt__": True}
    return runtime if isinstance(runtime, dict) else {"__corrupt__": True}


def _port_open(port: int) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.3)
            return sock.connect_ex(("127.0.0.1", int(port))) == 0
    except (OSError, ValueError):
        return False


def _daemon_state(directory: Path, runtime: dict) -> dict:
    if not runtime:
        return {"state": "stopped", "port": None}
    if runtime.get("__corrupt__"):
        return {"state": "stale_runtime", "port": None, "detail": "runtime.json is corrupt"}
    if "port" not in runtime:
        return {"state": "stale_runtime", "port": None, "detail": "runtime.json has no port"}
    try:
        _origin, info = health(directory)
    except (KeyError, OSError, ValueError, TypeError):
        info = {}
    if info:
        return {
            "state": "ready",
            "port": info.get("port"),
            "origin": info.get("origin", ""),
            "auth": info.get("authMode", ""),
            "remoteEnabled": bool(info.get("remoteEnabled")),
        }
    port = runtime.get("port")
    if isinstance(port, int) and _port_open(port):
        return {"state": "unhealthy", "port": port}
    return {"state": "stale_runtime", "port": port, "detail": "No process is listening on the recorded port"}


def _connector_summaries(directory: Path) -> list[dict]:
    rows = []
    for project, record in sorted(read_connectors(directory).items()):
        if not isinstance(record, dict):
            continue
        rows.append({
            "project": project,
            "name": record.get("name", ""),
            "lastVerify": record.get("lastVerify", ""),
            "verifiedAt": record.get("verifiedAt", 0),
            "originHint": record.get("originHint", ""),
            "tokenSource": record.get("tokenSource", ""),
        })
    return rows


def _session_state(directory: Path) -> dict:
    path = directory / "delegate_sessions.json"
    if not path.is_file():
        return {"present": False, "count": 0, "corrupt": False}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError, RecursionError):
        return {"present": True, "count": 0, "corrupt": True}
    projects = raw.get("projects") if isinstance(raw, dict) else None
    if not isinstance(projects, dict):
        return {"present": True, "count": 0, "corrupt": True}
    count = sum(1 for value in projects.values() if SessionRecord.from_dict(value) is not None)
    return {"present": True, "count": count, "corrupt": False}


def _mode_check(path: Path) -> str:
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except OSError as exc:
        return f"error: {exc}"
    return oct(mode)


def _permission_status(path: Path) -> str:
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return "missing"
    return "pass" if mode & 0o077 == 0 else "warn"


def _cdp_probe(port: int) -> dict:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{int(port)}/json/version", timeout=1.0) as response:
            raw = response.read().decode("utf-8", "replace")
        value = json.loads(raw)
        return {"ok": True, "browser": value.get("Browser", "") if isinstance(value, dict) else ""}
    except (OSError, ValueError, urllib.error.URLError) as exc:
        return {"ok": False, "error": str(exc)}


def _state_check(projects: dict) -> dict:
    if projects["initialized"]:
        return _check("state.initialized", "pass", "projects.json is present and readable")
    detail = "projects.json is missing" if projects["error"] == "not_initialized" else f"projects.json is invalid: {projects['error']}"
    return _check(
        "state.initialized",
        "fail",
        detail,
        fix=_fix("gemini-connect onboard apply --step init --json", "Initialize the local state directory", risk="mutating"),
    )


def _projects_check(projects: dict) -> dict:
    if not projects["initialized"]:
        return _check("projects.registered", "skip", "state is not initialized")
    rows = projects["projects"]
    if not rows:
        return _check(
            "projects.registered",
            "fail",
            "No projects are registered",
            fix=_fix(
                "gemini-connect onboard apply --step add_project --project-path <path> --json",
                "Register the project directory you want Gemini to work in",
                requires_human=True,
            ),
        )
    default = projects["default"]
    if default is None or default not in rows:
        return _check(
            "projects.registered",
            "fail",
            f"Default project {default!r} is missing or not registered",
            fix=_fix(
                "gemini-connect onboard apply --step add_project --project-path <path> --json",
                "Register a project and set it as default",
                requires_human=True,
            ),
            data={"projects": rows, "default": default},
        )
    missing = [name for name, spec in rows.items() if not spec["exists"]]
    if missing:
        return _check(
            "projects.registered",
            "warn",
            f"Registered project roots are missing: {', '.join(missing)}",
            data={"projects": rows, "default": default, "missing": missing},
        )
    return _check("projects.registered", "pass", f"{len(rows)} project(s) registered; default is {default!r}", data={"count": len(rows), "default": default})


def _effective_remote(cfg: dict, daemon: dict) -> dict:
    """Prefer the live daemon runtime over config.json when they disagree."""
    if daemon.get("state") == "ready":
        return {
            "enabled": bool(daemon.get("remoteEnabled")),
            "auth": daemon.get("auth") or cfg.get("remote_auth", ""),
            "origin": (daemon.get("origin") or cfg.get("origin") or "").rstrip("/"),
            "source": "runtime",
        }
    return {
        "enabled": bool(cfg.get("remote_enabled")),
        "auth": cfg.get("remote_auth", ""),
        "origin": (cfg.get("origin") or "").rstrip("/"),
        "source": "config",
    }


def _config_check(cfg: dict, daemon: dict) -> dict:
    remote = _effective_remote(cfg, daemon)
    if not remote["enabled"]:
        return _check("config.remote", "skip", "remote channel is disabled (local-only)")
    origin = remote["origin"]
    if not origin:
        return _check(
            "config.remote",
            "fail",
            "Remote channel is enabled but no origin is configured",
            fix=_fix(
                "gemini-connect onboard apply --step remote_config --mode cloudflare_named --origin <https://...> --tunnel-token <token> --json",
                "Configure a stable HTTPS origin for the Gemini web connector",
                requires_human=True,
            ),
        )
    try:
        host = urlsplit(origin).hostname or ""
    except ValueError:
        host = ""
    if not origin.startswith("https://") or not host:
        return _check(
            "config.remote",
            "fail",
            f"Remote origin is not a valid HTTPS URL: {origin}",
            fix=_fix(
                "gemini-connect onboard apply --step remote_config --mode self_hosted --origin <https://...> --json",
                "Configure a valid HTTPS origin",
                requires_human=True,
            ),
        )
    if host.endswith("trycloudflare.com"):
        return _check(
            "config.remote",
            "warn",
            "Quick Tunnel origin is not stable across restarts; connectors will be rejected",
            fix=_fix(
                "gemini-connect onboard apply --step remote_config --mode cloudflare_named --origin <https://...> --tunnel-token <token> --json",
                "Use a Named Tunnel or self-hosted origin for the Gemini connector",
                requires_human=True,
            ),
        )
    return _check("config.remote", "pass", f"Stable HTTPS origin: {origin}", data={"origin": origin})


def _daemon_check(daemon: dict) -> dict:
    state = daemon.get("state")
    if state == "ready":
        return _check(
            "daemon.health",
            "pass",
            f"Daemon is ready on 127.0.0.1:{daemon.get('port')}",
            data={"port": daemon.get("port"), "origin": daemon.get("origin", ""), "auth": daemon.get("auth", "")},
        )
    if state == "stale_runtime":
        return _check(
            "daemon.health",
            "fail",
            daemon.get("detail") or "runtime.json is stale but no daemon is listening",
            data={"port": daemon.get("port")},
            fix=_fix(
                "gemini-connect onboard apply --step service --json",
                "Start the local daemon; the old runtime metadata is stale",
                risk="mutating",
            ),
        )
    if state == "unhealthy":
        return _check(
            "daemon.health",
            "fail",
            f"127.0.0.1:{daemon.get('port')} is listening but /healthz is not ready",
            data={"port": daemon.get("port")},
            fix=_fix(
                "gemini-connect onboard apply --step service --json",
                "Restart the daemon if it is stale, or free the port if another process owns it",
                risk="mutating",
            ),
        )
    return _check(
        "daemon.health",
        "fail",
        "The local daemon is not running",
        fix=_fix(
            "gemini-connect onboard apply --step service --json",
            "Start the local daemon",
            risk="mutating",
        ),
    )


def _daemon_sync_check(daemon: dict, cfg: dict) -> dict:
    if daemon.get("state") != "ready":
        return _check("daemon.config_sync", "skip", "daemon is not running")
    expected_remote = bool(cfg.get("remote_enabled"))
    actual_remote = bool(daemon.get("remoteEnabled"))
    if expected_remote != actual_remote:
        return _check(
            "daemon.config_sync",
            "warn",
            "Daemon remote setting differs from config.json; restart required",
            fix=_fix(
                "gemini-connect onboard apply --step service --json",
                "Restart the daemon to apply config.json",
                requires_human=True,
            ),
        )
    expected_auth = cfg.get("remote_auth", "")
    actual_auth = daemon.get("auth", "")
    if expected_remote and expected_auth and actual_auth and expected_auth != actual_auth:
        return _check(
            "daemon.config_sync",
            "warn",
            f"Daemon auth mode {actual_auth!r} differs from config {expected_auth!r}; restart required",
            fix=_fix(
                "gemini-connect onboard apply --step service --json",
                "Restart the daemon to apply the auth mode",
                requires_human=True,
            ),
        )
    expected_origin = (cfg.get("origin") or "").rstrip("/")
    actual_origin = (daemon.get("origin") or "").rstrip("/")
    if expected_remote and expected_origin and actual_origin and expected_origin != actual_origin:
        return _check(
            "daemon.config_sync",
            "warn",
            f"Daemon origin {actual_origin!r} differs from config {expected_origin!r}; restart required",
            fix=_fix(
                "gemini-connect onboard apply --step service --json",
                "Restart the daemon to apply the origin",
                requires_human=True,
            ),
        )
    return _check("daemon.config_sync", "pass", "Daemon runtime matches config.json")


def _permissions_state_check(directory: Path) -> dict:
    if os.name == "nt":
        return _check("permissions.state_dir", "skip", "POSIX permissions are not checked on Windows")
    if not directory.exists():
        return _check("permissions.state_dir", "skip", "state directory does not exist yet")
    status = _permission_status(directory)
    if status == "pass":
        return _check("permissions.state_dir", "pass", f"state directory mode {_mode_check(directory)}")
    return _check(
        "permissions.state_dir",
        "warn",
        f"state directory mode {_mode_check(directory)} allows group/other access",
        fix=_fix(f"chmod 700 {shlex.quote(str(directory))}", "Restrict the state directory to the owner", requires_human=True, risk="mutating"),
    )


def _permissions_secrets_check(directory: Path) -> dict:
    if os.name == "nt":
        return _check("permissions.secrets", "skip", "POSIX permissions are not checked on Windows")
    findings = {}
    for name in _SECRET_FILES:
        path = directory / name
        if path.is_file():
            findings[name] = {"mode": _mode_check(path), "status": _permission_status(path)}
    if not findings:
        return _check("permissions.secrets", "skip", "no secret state files are present yet")
    bad = [name for name, item in findings.items() if item["status"] == "warn"]
    if bad:
        return _check(
            "permissions.secrets",
            "warn",
            f"Secret files allow group/other access: {', '.join(bad)}",
            data=findings,
            fix=_fix(
                "chmod 600 <state>/{secret_url,local_token,connectors,delegate_sessions}.json",
                "Restrict token and connector files to the owner",
                requires_human=True,
                risk="mutating",
            ),
        )
    return _check("permissions.secrets", "pass", "Secret files are owner-only", data=findings)


def _connectors_check(cfg: dict, projects: dict, connectors: list[dict], daemon: dict) -> dict:
    if not _effective_remote(cfg, daemon)["enabled"]:
        return _check("connectors.configured", "skip", "remote channel is disabled")
    if not projects["initialized"] or not projects["projects"]:
        return _check("connectors.configured", "skip", "no registered projects")
    by_project = {row["project"]: row for row in connectors}
    default = projects["default"]
    if default and default not in by_project:
        return _check(
            "connectors.configured",
            "fail",
            f"Default project {default!r} has no Gemini connector yet",
            data={"connectors": connectors},
            fix=_fix(
                f"gemini-connect onboard apply --step connector_setup --json",
                "Create the project-scoped Gemini Custom MCP App connector",
                risk="mutating",
            ),
        )
    unverified = [row["project"] for row in connectors if row.get("lastVerify") != "ok"]
    if unverified:
        return _check(
            "connectors.configured",
            "warn",
            f"Connectors need verification: {', '.join(unverified)}",
            data={"connectors": connectors},
            fix=_fix(
                "gemini-connect onboard apply --step verify --json",
                "Verify the connector appears in the Gemini @ menu",
                requires_human=True,
            ),
        )
    return _check("connectors.configured", "pass", "Connectors are configured and verified", data={"connectors": connectors})


def _cdp_check(port: int, enabled: bool) -> dict:
    if not enabled:
        return _check("browser.cdp", "skip", "CDP probing disabled with --no-cdp")
    probe = _cdp_probe(port)
    if probe["ok"]:
        return _check(
            "browser.cdp",
            "pass",
            f"CDP endpoint is reachable on 127.0.0.1:{port}",
            data={"browser": probe.get("browser", "")},
        )
    return _check(
        "browser.cdp",
        "warn",
        f"CDP endpoint is not reachable on 127.0.0.1:{port}: {probe.get('error', '')}",
        fix=_fix(
            f"Start Chrome or ego lite with --remote-debugging-port={port} and log in to Gemini",
            "The delegate/connector flow needs a CDP-capable Chromium",
            requires_human=True,
            risk="mutating",
        ),
    )


def _sessions_check(sessions: dict) -> dict:
    if not sessions["present"]:
        return _check("delegation.sessions", "skip", "no delegate_sessions.json yet")
    if sessions["corrupt"]:
        return _check("delegation.sessions", "warn", "delegate_sessions.json is corrupt or has an invalid shape")
    return _check("delegation.sessions", "pass", f"{sessions['count']} project tab pointer(s) recorded")


def _environment_check() -> dict:
    return _check(
        "environment.version",
        "pass",
        f"gemini-connect {__version__} on {platform.system()} {platform.release()}",
        data={"version": __version__, "os": sys.platform, "machine": platform.machine()},
    )


def _next_actions(checks: list[dict]) -> list[dict]:
    actions = []
    seen = set()
    for check in checks:
        fix = check.get("fix")
        if not fix or check.get("status") not in ("fail", "warn"):
            continue
        key = (check["id"], fix["command"])
        if key in seen:
            continue
        seen.add(key)
        actions.append({
            "id": check["id"],
            "priority": len(actions) + 1,
            "command": fix["command"],
            "reason": fix["reason"],
            "requiresHuman": bool(fix.get("requiresHuman")),
            "risk": fix.get("risk", "mutating"),
        })
    return actions


def _summary(checks: list[dict]) -> dict:
    counts = {"pass": 0, "warn": 0, "fail": 0, "skip": 0}
    for check in checks:
        counts[check["status"]] = counts.get(check["status"], 0) + 1
    return counts


def check_status(directory: Path | str) -> dict:
    """Return a cheap status view without probing CDP or scanning permissions."""
    directory = Path(directory)
    projects = _projects_state(directory)
    cfg = load_config(directory)
    daemon = _daemon_state(directory, _runtime_state(directory))
    connectors = _connector_summaries(directory)
    sessions = _session_state(directory)
    actions = _next_actions([
        _state_check(projects),
        _projects_check(projects),
        _config_check(cfg, daemon),
        _daemon_check(daemon),
        _daemon_sync_check(daemon, cfg),
        _connectors_check(cfg, projects, connectors, daemon),
    ])
    ok = bool(projects["initialized"] and projects["projects"] and daemon.get("state") == "ready")
    remote = _effective_remote(cfg, daemon)
    return {
        "schemaVersion": SCHEMA_VERSION,
        "ok": ok,
        "initialized": bool(projects["initialized"]),
        "projects": {
            "count": len(projects["projects"]),
            "default": projects["default"],
        },
        "daemon": {
            "state": daemon.get("state"),
            "port": daemon.get("port"),
            "origin": daemon.get("origin", ""),
            "auth": daemon.get("auth", ""),
        },
        "remote": {
            "enabled": remote["enabled"],
            "auth": remote["auth"],
            "origin": remote["origin"],
            "source": remote["source"],
            "configEnabled": bool(cfg.get("remote_enabled")),
            "proxyMode": cfg.get("proxy_mode", ""),
            "hasSecret": (directory / "secret_url.json").is_file(),
        },
        "connectors": connectors,
        "sessions": sessions["count"],
        "nextActions": actions,
    }


def check_doctor(
    directory: Path | str,
    *,
    cdp_port: int = 9222,
    probe_cdp: bool = True,
    platform_name: str | None = None,
) -> dict:
    """Return the full diagnostic report. Strictly read-only."""
    directory = Path(directory)
    projects = _projects_state(directory)
    cfg = load_config(directory)
    runtime = _runtime_state(directory)
    daemon = _daemon_state(directory, runtime)
    connectors = _connector_summaries(directory)
    sessions = _session_state(directory)
    checks = [
        _state_check(projects),
        _projects_check(projects),
        _config_check(cfg, daemon),
        _daemon_check(daemon),
        _daemon_sync_check(daemon, cfg),
        _permissions_state_check(directory),
        _permissions_secrets_check(directory),
        _connectors_check(cfg, projects, connectors, daemon),
        _cdp_check(int(cdp_port), bool(probe_cdp)),
        _sessions_check(sessions),
        _environment_check(),
    ]
    summary = _summary(checks)
    return {
        "schemaVersion": SCHEMA_VERSION,
        "ok": summary["fail"] == 0,
        "version": __version__,
        "platform": {
            "os": sys.platform,
            "arch": platform.machine(),
            "platform": platform_name or platform.system(),
        },
        "stateDir": str(directory),
        "summary": summary,
        "checks": checks,
        "nextActions": _next_actions(checks),
    }


__all__ = ["SCHEMA_VERSION", "check_doctor", "check_status"]
