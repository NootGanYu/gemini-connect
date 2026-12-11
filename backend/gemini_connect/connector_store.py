"""Per-project remote connector tokens and connector metadata.

Kept separate from ``config.py`` so the legacy single-token helpers stay untouched:
``secret_url.json`` keeps its top-level ``token`` for backwards compatibility and
gains an optional ``project`` binding plus a ``projects`` map for extra tokens.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import secrets
import time

from .config import (
    SECRET_URL_FILENAME,
    TOKEN_PATTERN,
    _safe_read_json_dict,
    validate_token,
)
from .settings import write_json

CONNECTORS_FILENAME = "connectors.json"
SECRET_PREFIX = "remote-secret:"
DEFAULT_CONNECTOR_NAME = "Gemini Connect"


def project_connection_id(project: str) -> str:
    """Stable connection id for a project-scoped connector."""
    return f"{SECRET_PREFIX}{project}"


def project_for_connection_id(cid: str) -> str | None:
    if isinstance(cid, str) and cid.startswith(SECRET_PREFIX):
        return cid[len(SECRET_PREFIX):] or None
    return None


@dataclass(frozen=True)
class RemoteToken:
    token: str
    cid: str
    project: str | None
    label: str


def _secret_path(directory: Path | str) -> Path:
    return Path(directory) / SECRET_URL_FILENAME


def read_secret_config(directory: Path | str) -> dict:
    return _safe_read_json_dict(_secret_path(directory)) or {}


def write_secret_config(directory: Path | str, data: dict) -> dict:
    write_json(_secret_path(directory), data, mode=0o600)
    return data


def _valid_token(value: object) -> str | None:
    return value if isinstance(value, str) and TOKEN_PATTERN.fullmatch(value) else None


def token_bindings(directory: Path | str) -> list[RemoteToken]:
    """Return every accepted remote token with its bound project (if any).

    Invalid or duplicate tokens are skipped so a hand-edited file cannot take the
    daemon down or shadow an earlier binding.
    """
    data = read_secret_config(directory)
    seen: set[str] = set()
    bindings: list[RemoteToken] = []

    legacy = _valid_token(data.get("token"))
    legacy_project = data.get("project")
    if legacy and legacy not in seen:
        seen.add(legacy)
        if isinstance(legacy_project, str) and legacy_project:
            bindings.append(
                RemoteToken(legacy, project_connection_id(legacy_project), legacy_project, legacy_project)
            )
        else:
            bindings.append(RemoteToken(legacy, "remote-secret", None, "remote-secret"))

    projects = data.get("projects")
    if isinstance(projects, dict):
        for project, record in projects.items():
            if not isinstance(project, str) or not project or not isinstance(record, dict):
                continue
            token = _valid_token(record.get("token"))
            if not token or token in seen:
                continue
            seen.add(token)
            bindings.append(RemoteToken(token, project_connection_id(project), project, project))
    return bindings


def project_token(directory: Path | str, project: str) -> str | None:
    data = read_secret_config(directory)
    projects = data.get("projects")
    if not isinstance(projects, dict):
        return None
    record = projects.get(project)
    return _valid_token(record.get("token")) if isinstance(record, dict) else None


def resolved_project_token(directory: Path | str, project: str) -> str | None:
    """Project token, or the legacy top-level token when it is bound to this project."""
    token = project_token(directory, project)
    if token is not None:
        return token
    if legacy_token_binding(directory) == project:
        data = read_secret_config(directory)
        return _valid_token(data.get("token"))
    return None


def _update_secret(directory: Path | str, mutate) -> dict:
    data = read_secret_config(directory)
    mutate(data)
    return write_secret_config(directory, data)


def ensure_project_token(
    directory: Path | str,
    project: str,
    *,
    rotate: bool = False,
    custom_token: str | None = None,
) -> str:
    """Return (creating/rotating as needed) the project's dedicated token."""
    if custom_token is not None:
        token = validate_token(custom_token, name="Project secret URL token")
        data = read_secret_config(directory)
        if data.get("token") == token:
            raise ValueError("Project token must differ from the legacy secret URL token.")
        projects = data.get("projects")
        if isinstance(projects, dict):
            for other, record in projects.items():
                if other != project and isinstance(record, dict) and record.get("token") == token:
                    raise ValueError(f"Project token is already used by {other!r}.")
    else:
        existing = project_token(directory, project)
        if existing is not None and not rotate:
            return existing
        token = secrets.token_urlsafe(32)

    def mutate(data: dict) -> None:
        projects = data.get("projects")
        if not isinstance(projects, dict):
            projects = {}
            data["projects"] = projects
        now = int(time.time())
        record = projects.get(project)
        created = record.get("createdAt") if isinstance(record, dict) else None
        projects[project] = {
            "token": token,
            "createdAt": created or now,
            "updatedAt": now,
        }

    _update_secret(directory, mutate)
    return token


def bind_legacy_token(directory: Path | str, project: str) -> str:
    """Bind the top-level legacy token to ``project`` without changing the URL."""
    data = read_secret_config(directory)
    legacy = _valid_token(data.get("token"))
    if legacy is None:
        raise ValueError("No legacy secret URL token exists; run the proxy setup wizard first.")
    if data.get("project") and data["project"] != project:
        raise ValueError(f"Legacy token is already bound to project {data['project']!r}.")
    data["project"] = project
    write_secret_config(directory, data)
    return legacy


def legacy_token_binding(directory: Path | str) -> str | None:
    data = read_secret_config(directory)
    project = data.get("project")
    return project if isinstance(project, str) and project else None


def revoke_legacy_token(directory: Path | str) -> bool:
    """Invalidate the top-level legacy token (old URL stops working after restart).

    Used when a legacy-bound project is removed or moved to a dedicated token so
    the old URL can never fall back to an unbound, cross-project identity.
    """
    data = read_secret_config(directory)
    had_token = bool(data.get("token")) or bool(data.get("project"))
    if not had_token:
        return False
    data.pop("token", None)
    data.pop("createdAt", None)
    data.pop("project", None)
    write_secret_config(directory, data)
    return True


def remove_project_binding(directory: Path | str, project: str) -> dict:
    removed = False
    legacy_revoked = False

    def mutate(data: dict) -> None:
        nonlocal removed, legacy_revoked
        projects = data.get("projects")
        if isinstance(projects, dict) and project in projects:
            projects.pop(project, None)
            removed = True
            if not projects:
                data.pop("projects", None)
        if data.get("project") == project:
            # Never leave the legacy token unbound: that would widen the old
            # URL to every project. Revoke it instead.
            data.pop("token", None)
            data.pop("createdAt", None)
            data.pop("project", None)
            removed = True
            legacy_revoked = True

    _update_secret(directory, mutate)
    return {"removed": removed, "legacyTokenRevoked": legacy_revoked}


# ---------------------------------------------------------------- connectors


def _connectors_path(directory: Path | str) -> Path:
    return Path(directory) / CONNECTORS_FILENAME


def read_connectors(directory: Path | str) -> dict:
    data = _safe_read_json_dict(_connectors_path(directory)) or {}
    projects = data.get("projects")
    return projects if isinstance(projects, dict) else {}


def read_connector(directory: Path | str, project: str) -> dict | None:
    record = read_connectors(directory).get(project)
    return record if isinstance(record, dict) else None


def write_connector(directory: Path | str, project: str, record: dict) -> dict:
    path = _connectors_path(directory)
    data = _safe_read_json_dict(path) or {}
    if not isinstance(data.get("projects"), dict):
        data["projects"] = {}
    data["version"] = data.get("version", 1)
    data["projects"][project] = record
    write_json(path, data, mode=0o600)
    return record


def remove_connector(directory: Path | str, project: str) -> bool:
    path = _connectors_path(directory)
    data = _safe_read_json_dict(path) or {}
    projects = data.get("projects")
    if not isinstance(projects, dict) or project not in projects:
        return False
    projects.pop(project, None)
    write_json(path, data, mode=0o600)
    return True


def connector_name(directory: Path | str, project: str) -> str:
    record = read_connector(directory, project)
    if record and isinstance(record.get("name"), str) and record["name"].strip():
        return record["name"].strip()
    return DEFAULT_CONNECTOR_NAME


def default_connector_name(project: str, default_project: str | None) -> str:
    if default_project and project == default_project:
        return DEFAULT_CONNECTOR_NAME
    return f"{DEFAULT_CONNECTOR_NAME} · {project}"


def redact_token(token: str) -> str:
    return f"****{token[-4:]}" if len(token) > 4 else "****"


__all__ = [
    "CONNECTORS_FILENAME",
    "DEFAULT_CONNECTOR_NAME",
    "RemoteToken",
    "bind_legacy_token",
    "connector_name",
    "default_connector_name",
    "ensure_project_token",
    "legacy_token_binding",
    "project_connection_id",
    "project_for_connection_id",
    "project_token",
    "read_connector",
    "read_connectors",
    "read_secret_config",
    "redact_token",
    "remove_connector",
    "remove_project_binding",
    "resolved_project_token",
    "revoke_legacy_token",
    "token_bindings",
    "write_connector",
    "write_secret_config",
]
