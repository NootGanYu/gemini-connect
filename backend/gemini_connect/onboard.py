"""Resumable onboarding state machine for agent-driven configuration.

Each ``apply`` call executes at most one step, never blocks on the daemon, and
returns a structured next action. Human-only work is surfaced as
``needs_human`` instead of being guessed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shlex
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from . import __version__
from .config import load_config, read_local_token
from .connector_setup import ConnectorError, setup_project_connector, verify_connector
from .connector_store import read_connector, resolved_project_token
from .daemon_control import ensure_daemon
from .delegate_browser import CdpError
from .exit_codes import (
    EXIT_CDP_UNAVAILABLE,
    EXIT_LOCAL_ERROR,
    EXIT_NEEDS_HUMAN,
    EXIT_NEEDS_INPUT,
    EXIT_OK,
    EXIT_RATE_LIMITED,
    EXIT_SERVICE_UNAVAILABLE,
)
from .native_host import health
from .proxy_wizard import apply_wizard_config
from .settings import read_json, state_lock, write_json

SCHEMA_VERSION = 1
ONBOARD_STATE_FILENAME = "onboard_state.json"
_EMPTY_REGISTRY = {"default": None, "projects": {}}
_CDP_ERROR_REASONS = {
    "invalid_cdp_port",
    "cdp_unavailable",
    "cdp_invalid_response",
    "cdp_new_tab_failed",
    "invalid_target",
    "invalid_navigation",
    "invalid_ws_url",
    "cdp_connect_failed",
    "cdp_not_connected",
    "cdp_send_failed",
    "cdp_timeout",
    "probe_failed",
    "gemini_not_ready",
    "task_mode_unavailable",
    "prompt_not_inserted",
    "send_failed",
    "input_not_found",
}
_HUMAN_ERROR_REASONS = {
    "login",
    "captcha",
    "approval",
    "input_not_empty",
    "busy",
    "origin_changed",
    "not_found",
    "not_configured",
    "app_mention_ambiguous",
}
STEPS = (
    "init",
    "add_project",
    "remote_config",
    "service",
    "connector_setup",
    "human_login",
    "verify",
    "smoke",
)
_STEP_TITLES = {
    "init": "Initialize local state",
    "add_project": "Register a project directory",
    "remote_config": "Configure a stable HTTPS origin and auth mode",
    "service": "Start the local daemon",
    "connector_setup": "Create the Gemini Custom MCP App connector",
    "human_login": "Complete OAuth pairing (only for oauth mode)",
    "verify": "Verify the connector in the Gemini @ menu",
    "smoke": "Run a local MCP initialize smoke test",
}
_STEP_RISK = {
    "init": "mutating",
    "add_project": "mutating",
    "remote_config": "mutating",
    "service": "mutating",
    "connector_setup": "mutating",
    "human_login": "mutating",
    "verify": "mutating",
    "smoke": "read-only",
}


@dataclass
class OnboardOptions:
    project_path: Path | None = None
    project_name: str | None = None
    mode: str | None = None
    origin: str | None = None
    tunnel_token: str | None = None
    auth: str | None = None
    secret: str | None = None
    rotate_secret: bool = False
    template: str | None = None
    port: int | None = None
    cdp_port: int = 9222
    no_open: bool = False
    no_submit: bool = False
    timeout: float = 15.0
    no_input: bool = False


def _registry(directory: Path) -> dict:
    try:
        data = read_json(directory / "projects.json", None)
    except (ValueError, OSError, RecursionError):
        return {"valid": False, "default": None, "projects": {}}
    if not isinstance(data, dict):
        return {"valid": False, "default": None, "projects": {}}
    projects = data.get("projects")
    if not isinstance(projects, dict):
        return {"valid": False, "default": None, "projects": {}}
    default = data.get("default")
    return {
        "valid": True,
        "default": default if isinstance(default, str) else None,
        "projects": projects,
    }


def _default_valid(registry: dict) -> bool:
    projects = registry.get("projects") or {}
    default = registry.get("default")
    spec = projects.get(default) if default else None
    root = spec.get("root") if isinstance(spec, dict) else None
    try:
        return bool(isinstance(root, str) and root and Path(root).is_dir())
    except OSError:
        return False


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _read_smoke_state(directory: Path) -> dict:
    try:
        state = read_json(directory / ONBOARD_STATE_FILENAME, {})
    except (ValueError, OSError, RecursionError):
        return {}
    return state if isinstance(state, dict) else {}


def _smoke_done(directory: Path, info: dict) -> bool:
    state = _read_smoke_state(directory)
    smoke = state.get("smoke")
    if not isinstance(smoke, dict) or not smoke.get("ok"):
        return False
    if smoke.get("port") != info.get("port"):
        return False
    token = read_local_token(directory)
    return bool(token and smoke.get("tokenSha256") == _token_hash(token))


def _write_smoke_state(directory: Path, info: dict) -> None:
    token = read_local_token(directory)
    if not token:
        return
    write_json(
        directory / ONBOARD_STATE_FILENAME,
        {
            "version": 1,
            "smoke": {
                "ok": True,
                "port": info.get("port"),
                "tokenSha256": _token_hash(token),
                "at": int(time.time()),
            },
        },
        mode=0o600,
    )


def _clear_smoke_state(directory: Path) -> None:
    try:
        (directory / ONBOARD_STATE_FILENAME).unlink(missing_ok=True)
    except OSError:
        pass


def _file_signature(path: Path):
    try:
        stat = path.stat()
        return (stat.st_ino, stat.st_size, stat.st_mtime_ns)
    except OSError:
        return None


def _unique_corrupt_path(path: Path) -> Path:
    backup = path.with_suffix(path.suffix + ".corrupt")
    counter = 1
    while backup.exists():
        backup = path.with_suffix(path.suffix + f".corrupt.{counter}")
        counter += 1
    return backup


def _target_project(registry: dict, opts: OnboardOptions) -> str | None:
    projects = registry.get("projects") or {}
    name = opts.project_name
    if name:
        return name if name in projects else None
    default = registry.get("default")
    if isinstance(default, str) and default in projects:
        return default
    return next(iter(projects), None)


def _daemon_info(directory: Path) -> dict:
    try:
        _origin, info = health(directory)
    except (KeyError, OSError, ValueError, TypeError):
        return {}
    return info if isinstance(info, dict) else {}


def _stable_origin(cfg: dict) -> str | None:
    origin = (cfg.get("origin") or "").rstrip("/")
    if not cfg.get("remote_enabled") or not origin.startswith("https://"):
        return None
    try:
        host = urlsplit(origin).hostname or ""
    except ValueError:
        return None
    if not host or host.endswith("trycloudflare.com"):
        return None
    return origin


def _remote_block_reason(cfg: dict) -> str:
    if not cfg.get("remote_enabled"):
        return "Remote channel is disabled; the Gemini web connector needs a public HTTPS endpoint."
    if cfg.get("proxy_mode") == "cloudflare_quick":
        return "Quick Tunnel URLs change on restart; use cloudflare_named or self_hosted for a stable connector."
    if not _stable_origin(cfg):
        return "No stable HTTPS origin is configured."
    return ""


def _daemon_sync_detail(directory: Path, info: dict) -> str:
    cfg = load_config(directory)
    if bool(cfg.get("remote_enabled")) != bool(info.get("remoteEnabled")):
        return "Daemon remote setting differs from config.json."
    if cfg.get("remote_enabled"):
        if (cfg.get("remote_auth") or "") != (info.get("authMode") or ""):
            return "Daemon auth mode differs from config.json."
        expected = (cfg.get("origin") or "").rstrip("/")
        actual = (info.get("origin") or "").rstrip("/")
        if expected and actual and expected != actual:
            return "Daemon origin differs from config.json."
    return ""


def _step(
    step_id: str,
    status: str,
    *,
    command: str = "",
    how_to: str = "",
    requires_human: bool = False,
    depends_on: tuple[str, ...] = (),
    evidence: dict | None = None,
) -> dict:
    return {
        "id": step_id,
        "title": _STEP_TITLES[step_id],
        "status": status,
        "risk": _STEP_RISK[step_id],
        "requiresHuman": bool(requires_human or status in ("needs_human", "needs_input")),
        "command": command,
        "howTo": how_to,
        "dependsOn": list(depends_on),
        "evidence": evidence or {},
    }


def _command_for(step: str, opts: OnboardOptions) -> str:
    base = f"gemini-connect onboard apply --step {step} --json"
    if step == "add_project":
        path = shlex.quote(str(opts.project_path)) if opts.project_path else "<path>"
        return f"{base} --project-path {path}"
    if step == "remote_config":
        mode = opts.mode or "<none|cloudflare_quick|cloudflare_named|self_hosted>"
        return f"{base} --mode {mode} --origin <https://...>"
    if step in ("connector_setup", "verify"):
        return f"{base} --cdp-port {opts.cdp_port}"
    return base


def _next_action(steps: list[dict]) -> dict | None:
    for step in steps:
        if step["status"] in ("done", "skipped"):
            continue
        if step["status"] == "needs_input":
            kind = "input"
        elif step["status"] == "needs_human":
            kind = "manual"
        elif step["status"] == "blocked":
            kind = "blocked"
        elif step["status"] == "failed":
            kind = "blocked"
        else:
            kind = "run"
        return {
            "type": kind,
            "step": step["id"],
            "command": step["command"],
            "requiresHuman": step["requiresHuman"],
            "howTo": step["howTo"],
        }
    return None


def _compute_steps(directory: Path, opts: OnboardOptions) -> dict:
    registry = _registry(directory)
    cfg = load_config(directory)
    info = _daemon_info(directory)
    project = _target_project(registry, opts)
    record = read_connector(directory, project) if project else {}
    origin = _stable_origin(cfg)
    block_reason = _remote_block_reason(cfg)

    steps: list[dict] = []

    # init
    if registry["valid"]:
        steps.append(_step("init", "done", command=_command_for("init", opts)))
    else:
        steps.append(_step("init", "pending", command=_command_for("init", opts)))

    # add_project
    projects = registry.get("projects") or {}
    default_valid = _default_valid(registry)
    wanted_path = None
    if opts.project_path:
        try:
            wanted_path = Path(opts.project_path).expanduser().resolve()
        except OSError:
            wanted_path = None
    registered_name = None
    if wanted_path is not None:
        for name, spec in projects.items():
            root = spec.get("root") if isinstance(spec, dict) else None
            if isinstance(root, str):
                try:
                    if Path(root).expanduser().resolve() == wanted_path:
                        registered_name = name
                        break
                except OSError:
                    continue
    if not registry["valid"]:
        steps.append(_step("add_project", "blocked", how_to="Initialize state first.", depends_on=("init",)))
    elif wanted_path is not None and registered_name is None:
        steps.append(_step("add_project", "pending", command=_command_for("add_project", opts)))
    elif opts.project_name and opts.project_name not in projects:
        if opts.project_path:
            steps.append(_step("add_project", "pending", command=_command_for("add_project", opts)))
        else:
            steps.append(_step(
                "add_project",
                "needs_input",
                command=_command_for("add_project", opts),
                how_to=f"Project {opts.project_name!r} is not registered; pass --project-path.",
            ))
    elif opts.project_name:
        if default_valid:
            steps.append(_step("add_project", "done", command=_command_for("add_project", opts)))
        else:
            steps.append(_step("add_project", "pending", command=_command_for("add_project", opts)))
    elif registered_name:
        if default_valid and registry.get("default") == registered_name:
            steps.append(_step("add_project", "done", command=_command_for("add_project", opts)))
        else:
            steps.append(_step("add_project", "pending", command=_command_for("add_project", opts)))
    elif default_valid:
        steps.append(_step("add_project", "done", command=_command_for("add_project", opts)))
    else:
        steps.append(_step(
            "add_project",
            "needs_input",
            command=_command_for("add_project", opts),
            how_to="Pass --project-path to register the directory Gemini should work in.",
        ))

    # remote_config
    init_done = steps[0]["status"] == "done"
    if not init_done:
        steps.append(_step("remote_config", "blocked", how_to="Initialize state first.", depends_on=("init",)))
    elif cfg.get("remote_enabled") and origin:
        steps.append(_step("remote_config", "done", command=_command_for("remote_config", opts), evidence={"origin": origin, "mode": cfg.get("proxy_mode")}))
    elif cfg.get("proxy_mode") == "none" and not cfg.get("remote_enabled"):
        steps.append(_step("remote_config", "done", command=_command_for("remote_config", opts), evidence={"mode": "none"}))
    elif cfg.get("remote_enabled") and cfg.get("proxy_mode") == "cloudflare_quick":
        steps.append(_step(
            "remote_config",
            "done",
            command=_command_for("remote_config", opts),
            how_to="Quick Tunnel is not stable; connector_setup will be blocked.",
            evidence={"mode": "cloudflare_quick"},
        ))
    elif opts.mode:
        steps.append(_step("remote_config", "pending", command=_command_for("remote_config", opts)))
    else:
        steps.append(_step(
            "remote_config",
            "needs_input",
            command=_command_for("remote_config", opts),
            how_to="Choose --mode none (local only), cloudflare_named, or self_hosted (stable HTTPS for the connector).",
        ))

    # service
    remote_done = steps[2]["status"] == "done"
    if not remote_done:
        steps.append(_step("service", "blocked", how_to="Finish remote_config first.", depends_on=("remote_config",)))
    elif info:
        mismatch = _daemon_sync_detail(directory, info)
        if mismatch:
            steps.append(_step(
                "service",
                "needs_human",
                command=_command_for("service", opts),
                how_to=f"{mismatch} Restart the daemon to apply config.json, then retry.",
                evidence={"port": info.get("port")},
            ))
        else:
            steps.append(_step("service", "done", command=_command_for("service", opts), evidence={"port": info.get("port")}))
    else:
        steps.append(_step("service", "pending", command=_command_for("service", opts)))

    # connector_setup
    service_done = steps[3]["status"] == "done"
    if not service_done:
        steps.append(_step("connector_setup", "blocked", how_to="Start the daemon first.", requires_human=True, depends_on=("service",)))
    elif block_reason:
        steps.append(_step(
            "connector_setup",
            "blocked",
            command=_command_for("remote_config", opts),
            how_to=f"{block_reason} Run the remote_config step with a stable mode.",
            requires_human=True,
        ))
    elif not project:
        steps.append(_step(
            "connector_setup",
            "needs_input",
            command=_command_for("connector_setup", opts),
            how_to="Register a project first with --project-path.",
            requires_human=True,
        ))
    elif record and record.get("originHint") == origin and resolved_project_token(directory, project):
        steps.append(_step("connector_setup", "done", command=_command_for("connector_setup", opts), requires_human=True, evidence={"project": project, "name": record.get("name", "")}))
    else:
        steps.append(_step(
            "connector_setup",
            "pending",
            command=_command_for("connector_setup", opts),
            how_to="Creates the connector record and tries to pre-fill the Gemini settings page.",
            requires_human=True,
            evidence={"project": project, "origin": origin},
        ))

    # human_login
    connector_done = steps[4]["status"] == "done"
    if (cfg.get("remote_auth") or "secret-url") != "oauth":
        steps.append(_step("human_login", "skipped", command=_command_for("human_login", opts)))
    elif not connector_done:
        steps.append(_step("human_login", "blocked", how_to="Create the connector first.", depends_on=("connector_setup",)))
    elif record.get("lastVerify") == "ok":
        steps.append(_step("human_login", "done", command=_command_for("human_login", opts)))
    else:
        steps.append(_step(
            "human_login",
            "needs_human",
            command="gemini-connect approve <code>",
            how_to=(
                "Complete OAuth in Gemini. If a pairing code appears, run `gemini-connect approve <code>`. "
                "Then run `gemini-connect onboard apply --step verify --json`."
            ),
        ))

    # verify
    if not connector_done:
        steps.append(_step("verify", "blocked", how_to="Create the connector first.", requires_human=True, depends_on=("connector_setup",)))
    elif record.get("lastVerify") == "ok" and record.get("originHint") == origin:
        steps.append(_step("verify", "done", command=_command_for("verify", opts), requires_human=True, evidence={"project": project}))
    else:
        verify_how_to = "Opens the project Gemini tab and checks the @ menu. Login/CAPTCHA/Allow cards need a human."
        if (cfg.get("remote_auth") or "secret-url") == "oauth":
            verify_how_to = "Runs the connector check and can trigger OAuth; approve the Gemini prompt, then retry."
        steps.append(_step(
            "verify",
            "pending",
            command=_command_for("verify", opts),
            how_to=verify_how_to,
            requires_human=True,
            evidence={"project": project},
        ))

    # smoke
    if not info:
        steps.append(_step("smoke", "blocked", how_to="Start the daemon first.", depends_on=("service",)))
    elif _smoke_done(directory, info):
        steps.append(_step("smoke", "done", command=_command_for("smoke", opts)))
    else:
        steps.append(_step("smoke", "pending", command=_command_for("smoke", opts), how_to="Runs a local MCP initialize against /mcp/local."))

    current = next((step["id"] for step in steps if step["status"] not in ("done", "skipped")), None)
    return {
        "registry": registry,
        "cfg": cfg,
        "info": info,
        "project": project,
        "steps": steps,
        "currentStep": current,
        "nextAction": _next_action(steps),
    }


def plan(directory: Path | str, *, opts: OnboardOptions | None = None, project_path=None, cdp_port: int = 9222) -> dict:
    directory = Path(directory)
    opts = opts or OnboardOptions(project_path=Path(project_path) if project_path else None, cdp_port=cdp_port)
    computed = _compute_steps(directory, opts)
    cfg = computed["cfg"]
    return {
        "schemaVersion": SCHEMA_VERSION,
        "ok": True,
        "project": computed["project"],
        "remote": {
            "enabled": bool(cfg.get("remote_enabled")),
            "mode": cfg.get("proxy_mode", ""),
            "auth": cfg.get("remote_auth", ""),
            "origin": cfg.get("origin", ""),
            "stable": bool(_stable_origin(cfg)),
        },
        "currentStep": computed["currentStep"],
        "steps": computed["steps"],
        "nextAction": computed["nextAction"],
    }


def _result(status: str, code: int, *, changed: list[str] | None = None, data: dict | None = None, reason: str = "", message: str = "", how_to: str = "") -> dict:
    return {
        "status": status,
        "code": code,
        "changed": changed or [],
        "data": data or {},
        "reason": reason,
        "message": message,
        "howTo": how_to,
    }


def _done(*, changed: list[str] | None = None, data: dict | None = None) -> dict:
    return _result("done", EXIT_OK, changed=changed, data=data)


def _skipped(*, data: dict | None = None) -> dict:
    return _result("skipped", EXIT_OK, data=data)


def _needs_input(reason: str, message: str, *, how_to: str = "") -> dict:
    return _result("needs_input", EXIT_NEEDS_INPUT, reason=reason, message=message, how_to=how_to or message)


def _needs_human(reason: str, message: str, *, how_to: str = "", changed: list[str] | None = None, data: dict | None = None) -> dict:
    return _result("needs_human", EXIT_NEEDS_HUMAN, changed=changed, data=data, reason=reason, message=message, how_to=how_to or message)


def _failed(reason: str, message: str, *, code: int = EXIT_LOCAL_ERROR) -> dict:
    return _result("failed", code, reason=reason, message=message)


def _apply_init(directory: Path) -> dict:
    projects_path = directory / "projects.json"
    if projects_path.is_file() and _registry(directory)["valid"]:
        return _done()
    backup = None
    try:
        with state_lock(directory):
            if projects_path.is_file():
                backup = _unique_corrupt_path(projects_path)
                projects_path.replace(backup)
            write_json(projects_path, _EMPTY_REGISTRY)
    except ValueError as exc:
        return _needs_human(
            "state_lock",
            str(exc),
            how_to="Stop the running Gemini Connect service or use the desktop companion to add the project, then retry.",
        )
    data = {"backup": str(backup)} if backup is not None else {}
    return _done(changed=["projects.json"], data=data)


def _set_default(directory: Path, name: str) -> dict:
    projects_path = directory / "projects.json"
    try:
        with state_lock(directory):
            data = read_json(projects_path, None)
            if not isinstance(data, dict) or not isinstance(data.get("projects"), dict):
                return _failed("add_project_failed", "projects.json is not initialized.")
            if name not in data["projects"]:
                return _failed("add_project_failed", f"Unknown project {name!r}.")
            if data.get("default") == name:
                return _done(data={"project": name})
            data["default"] = name
            write_json(projects_path, data)
    except ValueError as exc:
        if "instance lock" in str(exc).lower():
            return _needs_human(
                "state_lock",
                str(exc),
                how_to="Stop the running Gemini Connect service or use the desktop companion to set the default project, then retry.",
            )
        return _failed("add_project_failed", str(exc))
    return _done(changed=["projects.json"], data={"project": name, "default": name})


def _apply_add_project(directory: Path, opts: OnboardOptions) -> dict:
    registry = _registry(directory)
    if not registry["valid"]:
        return _needs_input("state_not_initialized", "Run `gemini-connect onboard apply --step init --json` first.")
    if opts.project_name and opts.project_name in registry["projects"]:
        if _default_valid(registry):
            return _done(data={"project": opts.project_name})
        return _set_default(directory, opts.project_name)
    if not opts.project_path:
        if opts.project_name:
            return _needs_input(
                "project_path_required",
                f"Project {opts.project_name!r} is not registered; pass --project-path.",
                how_to=_command_for("add_project", opts),
            )
        if _default_valid(registry):
            return _done(data={"projects": list(registry["projects"])})
        return _needs_input(
            "project_path_required",
            "Pass --project-path to register the directory Gemini should work in.",
            how_to=_command_for("add_project", opts),
        )
    path = Path(opts.project_path).expanduser()
    if not path.is_dir():
        return _failed("invalid_project_path", f"Not a directory: {path}")
    resolved = path.resolve()
    for name, spec in registry["projects"].items():
        root = spec.get("root") if isinstance(spec, dict) else None
        if isinstance(root, str):
            try:
                if Path(root).expanduser().resolve() == resolved:
                    if _default_valid(registry) and registry.get("default") == name:
                        return _done(data={"project": name})
                    return _set_default(directory, name)
            except OSError:
                continue
    args = argparse.Namespace(
        command="add",
        path=path,
        name=opts.project_name,
        default=True,
        replace=False,
        tasks_file=None,
    )
    try:
        with state_lock(directory):
            from .cli import edit_projects

            name = edit_projects(directory, args)
    except ValueError as exc:
        if "instance lock" in str(exc).lower():
            return _needs_human(
                "state_lock",
                str(exc),
                how_to="Stop the running Gemini Connect service or use the desktop companion to add the project, then retry.",
            )
        return _failed("add_project_failed", str(exc))
    return _done(changed=["projects.json"], data={"project": name})


def _apply_remote_config(directory: Path, opts: OnboardOptions) -> dict:
    cfg = load_config(directory)
    mode = opts.mode
    if mode is None:
        if cfg.get("proxy_mode") in ("cloudflare_named", "self_hosted") and _stable_origin(cfg):
            return _done(data={"mode": cfg.get("proxy_mode"), "origin": cfg.get("origin", "")})
        if cfg.get("proxy_mode") == "none" and not cfg.get("remote_enabled"):
            return _done(data={"mode": "none"})
        return _needs_input(
            "remote_mode_required",
            "Pass --mode none|cloudflare_quick|cloudflare_named|self_hosted.",
            how_to=_command_for("remote_config", opts),
        )
    if mode in ("cloudflare_named", "self_hosted") and not (opts.origin or cfg.get("origin")):
        return _needs_input("origin_required", "Pass --origin https://... for this mode.", how_to=_command_for("remote_config", opts))
    if mode == "cloudflare_named" and not (opts.tunnel_token or cfg.get("tunnel_token")):
        return _needs_input("tunnel_token_required", "Pass --tunnel-token for a named tunnel.", how_to=_command_for("remote_config", opts))
    auth = opts.auth or cfg.get("remote_auth") or "secret-url"
    origin_value = opts.origin if opts.origin is not None else (cfg.get("origin") or "")
    tunnel_token_value = (
        opts.tunnel_token if opts.tunnel_token is not None else (cfg.get("tunnel_token") or "")
    )
    kwargs = {
        "proxy_mode": mode,
        "origin": origin_value,
        "tunnel_token": tunnel_token_value,
        "remote_auth": auth,
        "secret_token": opts.secret,
        "rotate_secret": bool(opts.rotate_secret),
        "template_kind": opts.template,
        "probe": False,
        "start_tunnel": False,
    }
    if opts.port is not None:
        kwargs["local_port"] = opts.port
    before = {
        name: _file_signature(directory / name)
        for name in ("config.json", "secret_url.json")
    }
    try:
        result = apply_wizard_config(directory, **kwargs)
    except ValueError as exc:
        return _failed("remote_config_invalid", str(exc))
    changed = [
        name
        for name in ("config.json", "secret_url.json")
        if _file_signature(directory / name) != before[name]
    ]
    return _done(
        changed=changed,
        data={
            "mode": result.get("proxyMode"),
            "remoteEnabled": bool(result.get("remoteEnabled")),
            "auth": result.get("remoteAuth"),
            "origin": result.get("activeOrigin") or result.get("config", {}).get("origin", ""),
            "stable": bool((result.get("activeOrigin") or "").startswith("https://")),
        },
    )


def _apply_service(directory: Path, opts: OnboardOptions) -> dict:
    info = _daemon_info(directory)
    if info:
        mismatch = _daemon_sync_detail(directory, info)
        if mismatch:
            return _needs_human(
                "restart_required",
                mismatch,
                how_to="Restart the daemon to apply config.json, then retry `onboard apply --step service`.",
                data={"port": info.get("port")},
            )
        return _done(data={"port": info.get("port"), "origin": info.get("origin", "")})
    result = ensure_daemon(directory, timeout=opts.timeout)
    if result.get("ok"):
        return _done(changed=["runtime.json"], data={"port": result.get("port"), "origin": result.get("origin", "")})
    detail = result.get("detail") or f"Daemon state: {result.get('state')}"
    if result.get("state") == "unhealthy":
        return _needs_human(
            "restart_required",
            detail,
            how_to="Restart the daemon manually (it holds the configured port), then retry.",
            data={"port": result.get("port")},
        )
    return _failed("service_unavailable", detail, code=EXIT_SERVICE_UNAVAILABLE)


def _connector_public(result: dict) -> dict:
    return {
        "project": result.get("project"),
        "name": result.get("name"),
        "redactedUrl": result.get("redactedUrl"),
        "tokenSource": result.get("tokenSource"),
        "needsHuman": bool(result.get("needsHuman")),
        "automation": result.get("automation"),
    }


def _apply_connector_setup(directory: Path, opts: OnboardOptions) -> dict:
    registry = _registry(directory)
    project = _target_project(registry, opts)
    if not project:
        return _needs_input("project_required", "Register a project first.", how_to=_command_for("add_project", opts))
    cfg = load_config(directory)
    block_reason = _remote_block_reason(cfg)
    if block_reason:
        return _needs_input("unstable_origin", block_reason, how_to=_command_for("remote_config", opts))
    try:
        result = setup_project_connector(
            directory,
            project,
            open_page=not opts.no_open,
            auto_submit=not opts.no_submit,
            cdp_port=opts.cdp_port,
        )
    except ConnectorError as exc:
        if exc.reason == "unstable_origin":
            return _failed("unstable_origin", exc.detail or exc.reason)
        if exc.reason in ("state_not_initialized", "unknown_project", "duplicate_name", "invalid_settings_url"):
            return _failed(exc.reason, exc.detail or exc.reason)
        return _needs_human(exc.reason, exc.detail or exc.reason, how_to="Inspect the Gemini settings page and retry.")
    public = _connector_public(result)
    automation = result.get("automation") or {}
    changed = ["connectors.json", "connectors.md"]
    if result.get("tokenSource") == "project":
        changed.append("secret_url.json")
    if result.get("needsHuman") is False or automation.get("verified"):
        return _done(changed=changed, data=public)
    if automation.get("submitted"):
        return _done(changed=changed, data=public)
    how_to = (
        f"Copy the connector URL with `gemini-connect connector url {project} --copy`, "
        "add it as a Gemini Custom MCP App if it is not there, then run "
        "`gemini-connect onboard apply --step verify --json`."
    )
    reason = (automation.get("reason") or "connector_manual") if automation else "connector_manual"
    return _needs_human(reason, "Connector record created; browser automation needs a human to finish.", how_to=how_to, changed=changed, data=public)


def _apply_human_login(directory: Path, opts: OnboardOptions) -> dict:
    cfg = load_config(directory)
    if (cfg.get("remote_auth") or "secret-url") != "oauth":
        return _skipped(data={"auth": cfg.get("remote_auth")})
    registry = _registry(directory)
    project = _target_project(registry, opts)
    record = read_connector(directory, project) if project else {}
    if record.get("lastVerify") == "ok":
        return _done()
    return _needs_human(
        "oauth_pairing",
        "OAuth pairing is required for this auth mode.",
        how_to="Complete OAuth in Gemini. If a pairing code appears, run `gemini-connect approve <code>`. Then run `gemini-connect onboard apply --step verify --json`.",
    )


def _apply_verify(directory: Path, opts: OnboardOptions) -> dict:
    registry = _registry(directory)
    project = _target_project(registry, opts)
    if not project:
        return _needs_input("project_required", "Register a project first.", how_to=_command_for("add_project", opts))
    try:
        result = verify_connector(directory, project, cdp_port=opts.cdp_port)
    except CdpError as exc:
        return _failed(exc.reason, exc.detail or exc.reason, code=EXIT_CDP_UNAVAILABLE)
    except ConnectorError as exc:
        reason = exc.reason
        if reason == "rate_limited":
            code = EXIT_RATE_LIMITED
        elif reason in _HUMAN_ERROR_REASONS:
            code = EXIT_NEEDS_HUMAN
        elif reason in _CDP_ERROR_REASONS or reason.startswith("cdp_"):
            code = EXIT_CDP_UNAVAILABLE
        else:
            code = EXIT_NEEDS_HUMAN
        how_to = (
            f"Start Chrome or ego lite with --remote-debugging-port={opts.cdp_port}, log in to Gemini, "
            "finish any Allow/CAPTCHA card, then retry "
            f"`gemini-connect onboard apply --step verify --cdp-port {opts.cdp_port} --json`."
        )
        return _needs_human(reason, exc.detail or reason, how_to=how_to) if code == EXIT_NEEDS_HUMAN else _failed(reason, exc.detail or reason, code=code)
    return _done(data={"project": project, "name": result.get("name"), "verified": bool(result.get("verified"))})


def _smoke_local(directory: Path) -> dict:
    info = _daemon_info(directory)
    if not info:
        return {"ok": False, "reason": "service_unavailable", "message": "The local daemon is not ready."}
    token = read_local_token(directory)
    if not token:
        return {"ok": False, "reason": "local_token_missing", "message": "local_token.json is missing."}
    port = info.get("port")
    if not isinstance(port, int):
        return {"ok": False, "reason": "service_unavailable", "message": "runtime.json has no port."}
    body = json.dumps({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "gemini-connect-onboard", "version": __version__},
        },
    }).encode("utf-8")
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/mcp/local",
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=3.0) as response:
            status = response.status
            payload = response.read(4096)
    except urllib.error.HTTPError as exc:
        return {"ok": False, "reason": "mcp_http_error", "message": f"MCP initialize returned HTTP {exc.code}."}
    except (OSError, urllib.error.URLError) as exc:
        return {"ok": False, "reason": "mcp_unreachable", "message": str(exc)}
    if status not in (200, 202, 204):
        return {"ok": False, "reason": "mcp_http_error", "message": f"MCP initialize returned HTTP {status}."}
    if b'"error"' in payload:
        return {"ok": False, "reason": "mcp_initialize_error", "message": "MCP initialize returned a JSON-RPC error."}
    return {"ok": True, "reason": "", "message": f"MCP initialize succeeded on 127.0.0.1:{port}/mcp/local."}


def _apply_smoke(directory: Path, opts: OnboardOptions) -> dict:
    result = _smoke_local(directory)
    if result.get("ok"):
        _write_smoke_state(directory, _daemon_info(directory))
        return _done(data={"message": result.get("message")})
    _clear_smoke_state(directory)
    return _failed(result.get("reason") or "smoke_failed", result.get("message") or "", code=EXIT_SERVICE_UNAVAILABLE)


def apply(
    directory: Path | str,
    *,
    step: str | None = None,
    opts: OnboardOptions | None = None,
    dry_run: bool = False,
) -> tuple[dict, int]:
    directory = Path(directory)
    opts = opts or OnboardOptions()
    computed = _compute_steps(directory, opts)
    steps = computed["steps"]
    chosen = step or computed["currentStep"]
    if chosen is None:
        return {
            "schemaVersion": SCHEMA_VERSION,
            "ok": True,
            "step": None,
            "status": "done",
            "changed": [],
            "dryRun": bool(dry_run),
            "project": computed["project"],
            "nextAction": None,
        }, EXIT_OK
    if chosen not in STEPS:
        return {
            "schemaVersion": SCHEMA_VERSION,
            "ok": False,
            "step": chosen,
            "status": "failed",
            "changed": [],
            "dryRun": bool(dry_run),
            "error": {"code": "unknown_step", "message": f"Unknown onboarding step {chosen!r}."},
        }, EXIT_LOCAL_ERROR
    step_info = next((item for item in steps if item["id"] == chosen), None)
    if dry_run:
        return {
            "schemaVersion": SCHEMA_VERSION,
            "ok": True,
            "step": chosen,
            "status": step_info["status"] if step_info else "pending",
            "changed": [],
            "dryRun": True,
            "project": computed["project"],
            "nextAction": computed["nextAction"],
            "stepDetail": step_info,
        }, EXIT_OK
    if step_info and step_info["status"] == "blocked":
        next_action = computed.get("nextAction") or {}
        return {
            "schemaVersion": SCHEMA_VERSION,
            "ok": False,
            "step": chosen,
            "status": "blocked",
            "changed": [],
            "dryRun": False,
            "project": computed["project"],
            "nextAction": computed["nextAction"],
            "error": {
                "code": "step_blocked",
                "message": next_action.get("howTo")
                or (f"Complete the {next_action.get('step')} step first." if next_action.get("step") else "A dependency is not complete."),
            },
        }, EXIT_NEEDS_INPUT

    handlers = {
        "init": lambda: _apply_init(directory),
        "add_project": lambda: _apply_add_project(directory, opts),
        "remote_config": lambda: _apply_remote_config(directory, opts),
        "service": lambda: _apply_service(directory, opts),
        "connector_setup": lambda: _apply_connector_setup(directory, opts),
        "human_login": lambda: _apply_human_login(directory, opts),
        "verify": lambda: _apply_verify(directory, opts),
        "smoke": lambda: _apply_smoke(directory, opts),
    }
    try:
        result = handlers[chosen]()
    except (OSError, ValueError) as exc:
        result = _failed("local_error", str(exc))

    followup = _compute_steps(directory, opts)
    error = (
        {"code": result["reason"] or result["status"], "message": result["message"]}
        if result["code"] != EXIT_OK
        else None
    )
    payload = {
        "schemaVersion": SCHEMA_VERSION,
        "ok": result["code"] == EXIT_OK,
        "step": chosen,
        "status": result["status"],
        "changed": result["changed"],
        "dryRun": False,
        "project": followup["project"],
        "result": result["data"],
        "howTo": result["howTo"],
        "nextAction": followup["nextAction"],
        "error": error,
    }
    return payload, int(result["code"])


__all__ = [
    "OnboardOptions",
    "SCHEMA_VERSION",
    "STEPS",
    "apply",
    "plan",
]
