"""Non-destructive Gemini CLI Streamable HTTP MCP integration."""
from __future__ import annotations

from collections.abc import Mapping
import copy
import hmac
import json
import os
from pathlib import Path
import re
import stat
from typing import Any

from .config import ensure_local_token, load_config, read_local_token
from .owner_auth import LOCAL_MCP_PATH
from .settings import DEFAULT_PORT, port_number, state_dir, write_json

DEFAULT_SERVER_NAME = "gemini-connect"
GEMINI_CLI_SETTINGS_ENV = "GEMINI_CLI_SETTINGS_PATH"
SERVER_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def _validate_server_name(server_name: str) -> str:
    if not isinstance(server_name, str) or not SERVER_NAME_PATTERN.fullmatch(server_name):
        raise ValueError(
            "Server name must be 1-64 ASCII letters, digits, dots, hyphens, or underscores, "
            "starting with a letter or digit."
        )
    return server_name


def default_gemini_cli_settings_path(
    *,
    home: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Resolve the Gemini CLI settings.json path (~/.gemini/settings.json or env override)."""
    env_map = os.environ if env is None else env
    override = (env_map.get(GEMINI_CLI_SETTINGS_ENV) or "").strip()
    if override:
        return Path(override).expanduser()
    base_home = Path.home() if home is None else Path(home).expanduser()
    return base_home / ".gemini" / "settings.json"


def _resolve_settings_path(
    settings_path: Path | str | None = None,
    *,
    home: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    if settings_path is not None:
        return Path(settings_path).expanduser()
    return default_gemini_cli_settings_path(home=home, env=env)


def _resolve_state_dir(directory: Path | str | None) -> Path:
    return state_dir() if directory is None else Path(directory).expanduser()


def resolve_local_port(
    directory: Path | str | None = None,
    *,
    port: int | None = None,
    env: Mapping[str, str] | None = None,
) -> int:
    """Resolve the local daemon loopback port using the same precedence as `gemini-connect serve`."""
    if port is not None:
        return port_number(port)
    env_map = os.environ if env is None else env
    env_port = (env_map.get("GEMINI_CONNECT_PORT") or "").strip()
    if env_port:
        return port_number(env_port)
    cfg = load_config(_resolve_state_dir(directory))
    if cfg.get("local_port") is not None:
        return port_number(cfg["local_port"])
    return DEFAULT_PORT


def resolve_local_endpoint(
    directory: Path | str | None = None,
    *,
    port: int | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """Build the local channel Streamable HTTP endpoint URL."""
    resolved_port = resolve_local_port(directory, port=port, env=env)
    return f"http://127.0.0.1:{resolved_port}{LOCAL_MCP_PATH}"


def _read_settings_object(path: Path) -> tuple[dict[str, Any] | None, bool]:
    """Read and validate Gemini CLI settings.json. Returns (data_or_none, file_existed)."""
    if path.is_dir():
        raise ValueError(f"Gemini CLI settings path is a directory: {path}")
    if not path.exists():
        return None, False
    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"Cannot read Gemini CLI settings file ({path}): {exc}") from exc
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"Invalid JSON in Gemini CLI settings file ({path}): {exc.msg} "
            f"(line {exc.lineno}, column {exc.colno})."
        ) from exc
    if not isinstance(data, dict):
        raise ValueError(f"Gemini CLI settings file ({path}) must contain a JSON object at top level.")
    if "mcpServers" in data and not isinstance(data["mcpServers"], dict):
        raise ValueError(f"Invalid 'mcpServers' field in Gemini CLI settings file ({path}): expected a JSON object.")
    return data, True


def _extract_auth_header(headers: object) -> str | None:
    if not isinstance(headers, dict):
        return None
    for key, value in headers.items():
        if isinstance(key, str) and key.lower() == "authorization":
            return value if isinstance(value, str) else None
    return None


def _evaluate_entry(
    entry: object,
    *,
    expected_endpoint: str,
    local_token: str | None,
) -> dict[str, Any]:
    """Compare a stored mcpServers entry against the expected local channel endpoint and token."""
    if not isinstance(entry, dict):
        return {
            "configured": True,
            "configured_endpoint": None,
            "endpoint_in_sync": False,
            "token_in_sync": False,
            "has_auth_header": False,
            "in_sync": False,
            "status": "out_of_sync",
            "reasons": ["invalid_entry"],
        }

    configured_endpoint = entry.get("httpUrl") if isinstance(entry.get("httpUrl"), str) else None
    endpoint_in_sync = configured_endpoint == expected_endpoint

    auth_header = _extract_auth_header(entry.get("headers"))
    has_auth_header = bool(auth_header and auth_header.startswith("Bearer ") and len(auth_header) > 7)
    if local_token is not None and auth_header is not None:
        token_in_sync = hmac.compare_digest(
            auth_header.encode("utf-8"), f"Bearer {local_token}".encode("utf-8")
        )
    else:
        token_in_sync = False

    reasons: list[str] = []
    if not endpoint_in_sync:
        reasons.append("endpoint_mismatch")
    if local_token is None:
        reasons.append("missing_local_token")
    elif not has_auth_header:
        reasons.append("missing_auth_header")
    elif not token_in_sync:
        reasons.append("token_mismatch")

    in_sync = endpoint_in_sync and token_in_sync
    return {
        "configured": True,
        "configured_endpoint": configured_endpoint,
        "endpoint_in_sync": endpoint_in_sync,
        "token_in_sync": token_in_sync,
        "has_auth_header": has_auth_header,
        "in_sync": in_sync,
        "status": "synced" if in_sync else "out_of_sync",
        "reasons": reasons,
    }


def gemini_cli_status(
    directory: Path | str | None = None,
    *,
    settings_path: Path | str | None = None,
    port: int | None = None,
    server_name: str = DEFAULT_SERVER_NAME,
    home: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Inspect Gemini CLI configuration status without creating or modifying files.

    Never returns the plaintext local Bearer token.
    """
    name = _validate_server_name(server_name)
    state = _resolve_state_dir(directory)
    target = _resolve_settings_path(settings_path, home=home, env=env)
    expected_endpoint = resolve_local_endpoint(state, port=port, env=env)
    local_token = read_local_token(state)

    data, exists = _read_settings_object(target)
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    has_entry = isinstance(servers, dict) and name in servers

    if not has_entry:
        return {
            "server_name": name,
            "settings_path": str(target),
            "settings_exists": exists,
            "configured": False,
            "in_sync": False,
            "endpoint_in_sync": False,
            "token_in_sync": False,
            "has_auth_header": False,
            "local_token_configured": local_token is not None,
            "endpoint": expected_endpoint,
            "configured_endpoint": None,
            "status": "not_configured",
            "reasons": ["not_configured"],
        }

    evaluated = _evaluate_entry(
        servers[name],
        expected_endpoint=expected_endpoint,
        local_token=local_token,
    )
    return {
        "server_name": name,
        "settings_path": str(target),
        "settings_exists": exists,
        "local_token_configured": local_token is not None,
        "endpoint": expected_endpoint,
        **evaluated,
    }


def install_gemini_cli(
    directory: Path | str | None = None,
    *,
    settings_path: Path | str | None = None,
    port: int | None = None,
    server_name: str = DEFAULT_SERVER_NAME,
    rotate_token: bool = False,
    home: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Install or update the gemini-connect local channel in Gemini CLI settings.json.

    Performs a non-destructive atomic read-merge-write that preserves all other
    top-level settings, other mcpServers entries, and any custom keys/headers on
    the existing server entry. Writes with 0o600 permissions on POSIX to protect
    the local Bearer token. Never returns the plaintext token.

    When ``rotate`` actually replaces an existing persisted token,
    ``token_rotated`` and ``restart_required`` are true to signal that a running
    daemon still holds the old token and must be restarted for the new token to
    take effect. A first install (no previous token) never reports rotation.
    """
    name = _validate_server_name(server_name)
    state = _resolve_state_dir(directory)
    target = _resolve_settings_path(settings_path, home=home, env=env)
    expected_endpoint = resolve_local_endpoint(state, port=port, env=env)

    existing_data, existed = _read_settings_object(target)
    previous_token = read_local_token(state)
    token = ensure_local_token(state, rotate=rotate_token)
    token_rotated = bool(rotate_token and previous_token is not None and token != previous_token)

    data: dict[str, Any] = copy.deepcopy(existing_data) if existing_data is not None else {}
    servers = data.get("mcpServers")
    if servers is None:
        servers = {}
        data["mcpServers"] = servers

    prior_entry = servers.get(name)
    had_entry = name in servers
    new_entry: dict[str, Any] = copy.deepcopy(prior_entry) if isinstance(prior_entry, dict) else {}
    # Ensure Streamable HTTP transport (httpUrl); drop legacy SSE `url` if present.
    new_entry.pop("url", None)
    new_entry["httpUrl"] = expected_endpoint

    raw_headers = new_entry.get("headers")
    headers: dict[str, Any] = copy.deepcopy(raw_headers) if isinstance(raw_headers, dict) else {}
    for key in [k for k in headers if isinstance(k, str) and k.lower() == "authorization"]:
        del headers[key]
    headers["Authorization"] = f"Bearer {token}"
    new_entry["headers"] = headers
    servers[name] = new_entry

    changed = (not existed) or (data != existing_data)
    if changed:
        write_json(target, data, mode=0o600)
    elif os.name != "nt":
        try:
            current_mode = stat.S_IMODE(target.stat().st_mode)
            if current_mode & 0o077:
                os.chmod(target, 0o600)
        except OSError:
            pass

    if not changed:
        action = "unchanged"
    elif had_entry:
        action = "updated"
    else:
        action = "installed"

    return {
        "action": action,
        "changed": changed,
        "created_file": not existed,
        "token_rotated": token_rotated,
        "restart_required": token_rotated,
        "server_name": name,
        "settings_path": str(target),
        "settings_exists": True,
        "configured": True,
        "in_sync": True,
        "endpoint_in_sync": True,
        "token_in_sync": True,
        "has_auth_header": True,
        "local_token_configured": True,
        "endpoint": expected_endpoint,
        "configured_endpoint": expected_endpoint,
        "status": "synced",
        "reasons": [],
    }


def uninstall_gemini_cli(
    directory: Path | str | None = None,
    *,
    settings_path: Path | str | None = None,
    server_name: str = DEFAULT_SERVER_NAME,
    home: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Remove only the gemini-connect entry from Gemini CLI settings.json.

    Idempotent when the file or entry does not exist; never creates settings.json
    or local_token.json.
    """
    name = _validate_server_name(server_name)
    state = _resolve_state_dir(directory)
    target = _resolve_settings_path(settings_path, home=home, env=env)
    expected_endpoint = resolve_local_endpoint(state, env=env)
    local_token = read_local_token(state)

    existing_data, existed = _read_settings_object(target)
    if not existed or existing_data is None:
        return {
            "action": "not_configured",
            "removed": False,
            "server_name": name,
            "settings_path": str(target),
            "settings_exists": False,
            "configured": False,
            "in_sync": False,
            "local_token_configured": local_token is not None,
            "endpoint": expected_endpoint,
            "configured_endpoint": None,
            "status": "not_configured",
        }

    servers = existing_data.get("mcpServers")
    if not isinstance(servers, dict) or name not in servers:
        return {
            "action": "not_configured",
            "removed": False,
            "server_name": name,
            "settings_path": str(target),
            "settings_exists": True,
            "configured": False,
            "in_sync": False,
            "local_token_configured": local_token is not None,
            "endpoint": expected_endpoint,
            "configured_endpoint": None,
            "status": "not_configured",
        }

    data = copy.deepcopy(existing_data)
    del data["mcpServers"][name]
    existing_mode: int | None = None
    if os.name != "nt":
        try:
            existing_mode = stat.S_IMODE(target.stat().st_mode)
        except OSError:
            existing_mode = 0o600
    write_json(target, data, mode=existing_mode)

    return {
        "action": "removed",
        "removed": True,
        "server_name": name,
        "settings_path": str(target),
        "settings_exists": True,
        "configured": False,
        "in_sync": False,
        "local_token_configured": local_token is not None,
        "endpoint": expected_endpoint,
        "configured_endpoint": None,
        "status": "not_configured",
    }


__all__ = [
    "DEFAULT_SERVER_NAME",
    "GEMINI_CLI_SETTINGS_ENV",
    "SERVER_NAME_PATTERN",
    "default_gemini_cli_settings_path",
    "gemini_cli_status",
    "install_gemini_cli",
    "resolve_local_endpoint",
    "resolve_local_port",
    "uninstall_gemini_cli",
]
