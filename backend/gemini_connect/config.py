"""Unified configuration, token management, and legacy state migration."""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import closing, contextmanager
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
from tempfile import NamedTemporaryFile, TemporaryDirectory
import time
from typing import Any

from .settings import (
    DEFAULT_PORT,
    legacy_state_dir,
    read_json,
    state_dir,
    validate_https_origin,
    write_json,
)

CONFIG_FILENAME = "config.json"
LEGACY_DESKTOP_PREFS_FILENAME = "desktop_prefs.json"
LOCAL_TOKEN_FILENAME = "local_token.json"
SECRET_URL_FILENAME = "secret_url.json"
MIGRATION_MARKER_FILENAME = ".migrated_from_gemini_bridge"
LEGACY_MIGRATABLE_FILES = (
    "projects.json",
    "control.sqlite3",
    "owner.sqlite3",
    "secret_url.json",
    "ui_prefs.json",
    "desktop_prefs.json",
)
INITIALIZED_MARKER_FILES = (
    CONFIG_FILENAME,
    "projects.json",
    "control.sqlite3",
    "owner.sqlite3",
    SECRET_URL_FILENAME,
    LOCAL_TOKEN_FILENAME,
    LEGACY_DESKTOP_PREFS_FILENAME,
    "ui_prefs.json",
)
SQLITE_MIGRATABLE_FILES = frozenset({"control.sqlite3", "owner.sqlite3"})
SENSITIVE_MIGRATABLE_FILES = frozenset(
    {SECRET_URL_FILENAME, "control.sqlite3", "owner.sqlite3", LEGACY_DESKTOP_PREFS_FILENAME}
)

REMOTE_AUTH_MODES = ("secret-url", "oauth")
PROXY_MODES = ("none", "cloudflare_quick", "cloudflare_named", "self_hosted")
ORIGIN_REQUIRED_PROXY_MODES = ("cloudflare_named", "self_hosted")
WEB_FILE_CARDS_MODES = ("auto", "on", "off")
LOCAL_CLI_APPROVAL_MODES = ("delegate_cli", "desktop_approval")
AUTO_CONTINUE_MAX_RANGE = (1, 20)

TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9_-]{32,512}$")

DEFAULT_CONFIG: dict[str, Any] = {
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
}


def _normalize_port(raw: object, *, strict: bool) -> int | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, bool):
        if strict:
            raise ValueError("local_port must be an integer between 1024 and 65535 or null.")
        return None
    if isinstance(raw, int):
        val = raw
    elif isinstance(raw, str):
        try:
            val = int(raw.strip())
        except ValueError as exc:
            if strict:
                raise ValueError("local_port must be an integer between 1024 and 65535 or null.") from exc
            return None
    else:
        if strict:
            raise ValueError("local_port must be an integer between 1024 and 65535 or null.")
        return None
    if not 1024 <= val <= 65535:
        if strict:
            raise ValueError("local_port must be between 1024 and 65535.")
        return None
    return val


def validate_config(raw: Mapping[str, Any] | None, *, strict: bool = True) -> dict[str, Any]:
    """Validate and normalize unified configuration fields."""
    if raw is None:
        return dict(DEFAULT_CONFIG)
    if not isinstance(raw, Mapping):
        if strict:
            raise ValueError("Configuration must be an object.")
        return dict(DEFAULT_CONFIG)

    if strict:
        unknown = set(raw) - set(DEFAULT_CONFIG)
        if unknown:
            raise ValueError(f"Unknown configuration keys: {', '.join(sorted(unknown))}")

    local_port = _normalize_port(raw.get("local_port"), strict=strict)

    raw_remote = raw.get("remote_enabled", DEFAULT_CONFIG["remote_enabled"])
    if isinstance(raw_remote, bool):
        remote_enabled = raw_remote
    elif strict:
        raise ValueError("remote_enabled must be a boolean.")
    else:
        remote_enabled = bool(raw_remote)

    raw_auth = raw.get("remote_auth", DEFAULT_CONFIG["remote_auth"])
    if raw_auth in REMOTE_AUTH_MODES:
        remote_auth = raw_auth
    elif strict:
        raise ValueError(f"remote_auth must be one of {REMOTE_AUTH_MODES}.")
    else:
        remote_auth = DEFAULT_CONFIG["remote_auth"]

    raw_proxy = raw.get("proxy_mode", DEFAULT_CONFIG["proxy_mode"])
    if raw_proxy in PROXY_MODES:
        proxy_mode = raw_proxy
    elif strict:
        raise ValueError(f"proxy_mode must be one of {PROXY_MODES}.")
    else:
        proxy_mode = DEFAULT_CONFIG["proxy_mode"]

    raw_origin = raw.get("origin", DEFAULT_CONFIG["origin"])
    if raw_origin is None and not strict:
        raw_origin = ""
    if not isinstance(raw_origin, str):
        if strict:
            raise ValueError("origin must be a string.")
        raw_origin = ""
    origin_text = raw_origin.strip()
    if proxy_mode in ORIGIN_REQUIRED_PROXY_MODES:
        try:
            origin = validate_https_origin(origin_text)
        except ValueError:
            if strict:
                raise
            origin = ""
    elif origin_text:
        try:
            origin = validate_https_origin(origin_text)
        except ValueError:
            if strict:
                raise
            origin = ""
    else:
        origin = ""

    raw_tunnel_token = raw.get("tunnel_token", DEFAULT_CONFIG["tunnel_token"])
    if raw_tunnel_token is None and not strict:
        raw_tunnel_token = ""
    if not isinstance(raw_tunnel_token, str):
        if strict:
            raise ValueError("tunnel_token must be a string.")
        raw_tunnel_token = ""
    if any(ord(ch) < 32 for ch in raw_tunnel_token):
        if strict:
            raise ValueError("tunnel_token must not contain control characters.")
        raw_tunnel_token = ""
    tunnel_token = raw_tunnel_token.strip()

    raw_cards = raw.get("web_file_cards", DEFAULT_CONFIG["web_file_cards"])
    if raw_cards in WEB_FILE_CARDS_MODES:
        web_file_cards = raw_cards
    elif strict:
        raise ValueError(f"web_file_cards must be one of {WEB_FILE_CARDS_MODES}.")
    else:
        web_file_cards = DEFAULT_CONFIG["web_file_cards"]

    raw_approval = raw.get("local_cli_approval", DEFAULT_CONFIG["local_cli_approval"])
    if raw_approval in LOCAL_CLI_APPROVAL_MODES:
        local_cli_approval = raw_approval
    elif strict:
        raise ValueError(f"local_cli_approval must be one of {LOCAL_CLI_APPROVAL_MODES}.")
    else:
        local_cli_approval = DEFAULT_CONFIG["local_cli_approval"]

    raw_auto = raw.get("auto_continue", DEFAULT_CONFIG["auto_continue"])
    if isinstance(raw_auto, bool):
        auto_continue = raw_auto
    elif strict:
        raise ValueError("auto_continue must be a boolean.")
    else:
        auto_continue = DEFAULT_CONFIG["auto_continue"]

    min_auto_max, max_auto_max = AUTO_CONTINUE_MAX_RANGE
    raw_auto_max = raw.get("auto_continue_max", DEFAULT_CONFIG["auto_continue_max"])
    if (
        isinstance(raw_auto_max, int)
        and not isinstance(raw_auto_max, bool)
        and min_auto_max <= raw_auto_max <= max_auto_max
    ):
        auto_continue_max = raw_auto_max
    elif strict:
        raise ValueError(
            f"auto_continue_max must be an integer between {min_auto_max} and {max_auto_max}."
        )
    else:
        auto_continue_max = DEFAULT_CONFIG["auto_continue_max"]

    return {
        "local_port": local_port,
        "remote_enabled": remote_enabled,
        "remote_auth": remote_auth,
        "proxy_mode": proxy_mode,
        "origin": origin,
        "tunnel_token": tunnel_token,
        "web_file_cards": web_file_cards,
        "local_cli_approval": local_cli_approval,
        "auto_continue": auto_continue,
        "auto_continue_max": auto_continue_max,
    }


def config_from_legacy_desktop_prefs(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    """Map legacy desktop_prefs.json fields into the unified config schema."""
    if not isinstance(raw, Mapping):
        return dict(DEFAULT_CONFIG)

    mode = raw.get("mode")
    auth_mode = raw.get("authMode") if raw.get("authMode") in REMOTE_AUTH_MODES else DEFAULT_CONFIG["remote_auth"]
    raw_origin = str(raw.get("origin") or "").strip()
    try:
        origin = validate_https_origin(raw_origin) if raw_origin else ""
    except ValueError:
        origin = ""
    tunnel_token = str(raw.get("tunnelToken") or "").strip()
    if any(ord(ch) < 32 for ch in tunnel_token):
        tunnel_token = ""
    local_port = _normalize_port(raw.get("port"), strict=False)

    if mode == "tunnel":
        proxy_mode = "cloudflare_named" if (tunnel_token and origin) else "cloudflare_quick"
        remote_enabled = True
    elif mode == "serve":
        proxy_mode = "self_hosted" if origin else "none"
        remote_enabled = bool(origin)
    else:
        proxy_mode = "none"
        remote_enabled = False

    return validate_config(
        {
            "local_port": local_port,
            "remote_enabled": remote_enabled,
            "remote_auth": auth_mode,
            "proxy_mode": proxy_mode,
            "origin": origin,
            "tunnel_token": tunnel_token,
            "web_file_cards": DEFAULT_CONFIG["web_file_cards"],
            "local_cli_approval": DEFAULT_CONFIG["local_cli_approval"],
        },
        strict=False,
    )


def _safe_read_json_dict(path: Path) -> dict[str, Any] | None:
    try:
        data = read_json(path, None)
    except (ValueError, OSError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def load_config(directory: Path | str) -> dict[str, Any]:
    """Load unified config from config.json, falling back to legacy desktop_prefs.json."""
    state = Path(directory)
    config_path = state / CONFIG_FILENAME
    if config_path.is_file():
        data = _safe_read_json_dict(config_path)
        return validate_config(data, strict=False)
    legacy_path = state / LEGACY_DESKTOP_PREFS_FILENAME
    if legacy_path.is_file():
        return config_from_legacy_desktop_prefs(_safe_read_json_dict(legacy_path))
    return dict(DEFAULT_CONFIG)


def safe_config_view(cfg: Mapping[str, Any]) -> dict[str, Any]:
    """Return a sanitized unified config view omitting raw tunnel_token."""
    has_token = (
        bool(cfg.get("tunnel_token"))
        if "tunnel_token" in cfg
        else bool(cfg.get("has_tunnel_token", False))
    )
    return {
        "local_port": cfg.get("local_port"),
        "remote_enabled": bool(cfg.get("remote_enabled", False)),
        "remote_auth": cfg.get("remote_auth", DEFAULT_CONFIG["remote_auth"]),
        "proxy_mode": cfg.get("proxy_mode", DEFAULT_CONFIG["proxy_mode"]),
        "origin": cfg.get("origin", ""),
        "has_tunnel_token": has_token,
        "web_file_cards": cfg.get("web_file_cards", DEFAULT_CONFIG["web_file_cards"]),
        "local_cli_approval": cfg.get("local_cli_approval", DEFAULT_CONFIG["local_cli_approval"]),
        "auto_continue": cfg.get("auto_continue", DEFAULT_CONFIG["auto_continue"]),
        "auto_continue_max": cfg.get("auto_continue_max", DEFAULT_CONFIG["auto_continue_max"]),
    }


def save_config(
    directory: Path | str,
    patch_or_config: Mapping[str, Any],
    *,
    replace: bool = False,
) -> dict[str, Any]:
    """Validate and atomically persist unified config into <directory>/config.json."""
    if not isinstance(patch_or_config, Mapping):
        raise ValueError("Configuration must be an object.")
    unknown = set(patch_or_config) - set(DEFAULT_CONFIG)
    if unknown:
        raise ValueError(f"Unknown configuration keys: {', '.join(sorted(unknown))}")

    state = Path(directory)
    base = dict(DEFAULT_CONFIG) if replace else load_config(state)
    base.update(patch_or_config)
    validated = validate_config(base, strict=True)
    write_json(state / CONFIG_FILENAME, validated, mode=0o600)
    return validated


def validate_token(token: object, *, name: str = "token") -> str:
    """Validate that a secret token is >= 32 URL-safe characters."""
    if not isinstance(token, str) or not TOKEN_PATTERN.fullmatch(token):
        raise ValueError(f"{name} must be at least 32 URL-safe characters (A-Z, a-z, 0-9, -, _).")
    return token


def _read_token_file(path: Path) -> str | None:
    data = _safe_read_json_dict(path)
    if not data:
        return None
    token = data.get("token")
    if isinstance(token, str) and TOKEN_PATTERN.fullmatch(token):
        return token
    return None


def _write_token_file(path: Path, token: str) -> str:
    # 保留 project/projects 等附加字段：轮换顶层 token 时不能丢掉项目级连接绑定。
    existing = _safe_read_json_dict(path) or {}
    existing["token"] = token
    existing["createdAt"] = int(time.time())
    write_json(path, existing, mode=0o600)
    return token


def read_local_token(directory: Path | str) -> str | None:
    """Read the persisted local channel Bearer token without creating one."""
    return _read_token_file(Path(directory) / LOCAL_TOKEN_FILENAME)


def ensure_local_token(directory: Path | str, *, rotate: bool = False) -> str:
    """Read or generate (optionally rotate) the 256-bit local channel Bearer token."""
    state = Path(directory)
    if not rotate:
        existing = read_local_token(state)
        if existing is not None:
            return existing
    token = secrets.token_urlsafe(32)
    return _write_token_file(state / LOCAL_TOKEN_FILENAME, token)


def read_secret_url_token(directory: Path | str) -> str | None:
    """Read the persisted remote secret-url token without creating one."""
    return _read_token_file(Path(directory) / SECRET_URL_FILENAME)


def ensure_secret_url_token(
    directory: Path | str,
    *,
    rotate: bool = False,
    custom_token: str | None = None,
) -> str:
    """Read, generate, rotate, or set a custom 256-bit remote secret-url token."""
    state = Path(directory)
    if custom_token is not None:
        validated = validate_token(custom_token, name="Secret URL token")
        return _write_token_file(state / SECRET_URL_FILENAME, validated)
    if not rotate:
        existing = read_secret_url_token(state)
        if existing is not None:
            return existing
    token = secrets.token_urlsafe(32)
    return _write_token_file(state / SECRET_URL_FILENAME, token)


def _copy_file_atomic(src: Path, dst: Path, *, mode: int | None = None) -> None:
    dst.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="wb", dir=dst.parent, delete=False) as out:
        temporary = Path(out.name)
        try:
            if mode is not None and os.name != "nt":
                os.fchmod(out.fileno(), mode)
            with src.open("rb") as inp:
                shutil.copyfileobj(inp, out)
            out.close()
            temporary.replace(dst)
        finally:
            temporary.unlink(missing_ok=True)


def _copy_sqlite_non_destructive(src: Path, dst: Path, *, mode: int | None = None) -> None:
    with src.open("rb") as inp:
        header = inp.read(16)
    if header != b"SQLite format 3\x00":
        _copy_file_atomic(src, dst, mode=mode)
        return

    dst.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dst.parent, prefix=".migrate-sqlite-") as stage_name:
        stage = Path(stage_name)
        staged_src = stage / src.name
        shutil.copyfile(src, staged_src)
        for suffix in ("-wal", "-shm"):
            sidecar = src.parent / (src.name + suffix)
            if sidecar.is_file():
                shutil.copyfile(sidecar, stage / sidecar.name)
        staged_out = stage / (src.name + ".out")
        with closing(sqlite3.connect(staged_src)) as src_conn, closing(sqlite3.connect(staged_out)) as dst_conn:
            src_conn.backup(dst_conn)
        if mode is not None and os.name != "nt":
            os.chmod(staged_out, mode)
        staged_out.replace(dst)


@contextmanager
def _migration_lock(directory: Path):
    """Acquire an exclusive cross-platform file lock dedicated to one-time state migration."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock_path = directory / ".migrate.lock"
    with lock_path.open("a+") as lock:
        if os.name == "nt":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                lock.seek(0)
                try:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
        else:
            import fcntl

            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                try:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass


def migrate_legacy_state(
    directory: Path | str,
    *,
    legacy_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Non-destructively copy core state files once from legacy Gemini Bridge dir.

    Never modifies or deletes any file in the legacy directory. Skips cleanly
    when the target already has a migration marker or any core state file.
    Stages all copies in a temporary directory inside `target` under a dedicated
    migration lock before committing atomically so partial failures never lock
    out future retries.
    """
    target = Path(directory).expanduser()
    source = Path(legacy_dir).expanduser() if legacy_dir is not None else legacy_state_dir()

    try:
        same_dir = source.resolve() == target.resolve()
    except OSError:
        same_dir = False
    if same_dir:
        return {"migrated": False, "reason": "same_directory", "source": str(source), "copied": []}

    marker_path = target / MIGRATION_MARKER_FILENAME
    if marker_path.exists():
        return {"migrated": False, "reason": "already_migrated", "source": str(source), "copied": []}

    if target.is_dir() and any((target / name).exists() for name in INITIALIZED_MARKER_FILES):
        return {"migrated": False, "reason": "target_initialized", "source": str(source), "copied": []}

    if not source.is_dir():
        return {"migrated": False, "reason": "legacy_not_found", "source": str(source), "copied": []}

    if not any((source / name).is_file() for name in LEGACY_MIGRATABLE_FILES):
        return {"migrated": False, "reason": "legacy_empty", "source": str(source), "copied": []}

    with _migration_lock(target):
        if marker_path.exists():
            return {"migrated": False, "reason": "already_migrated", "source": str(source), "copied": []}

        if any((target / name).exists() for name in INITIALIZED_MARKER_FILES):
            return {"migrated": False, "reason": "target_initialized", "source": str(source), "copied": []}

        if not source.is_dir():
            return {"migrated": False, "reason": "legacy_not_found", "source": str(source), "copied": []}

        candidates = [name for name in LEGACY_MIGRATABLE_FILES if (source / name).is_file()]
        if not candidates:
            return {"migrated": False, "reason": "legacy_empty", "source": str(source), "copied": []}

        copied: list[str] = []
        moved: list[Path] = []
        with TemporaryDirectory(dir=target, prefix=".migrate-stage-") as stage_name:
            stage = Path(stage_name)
            for name in candidates:
                src_file = source / name
                staged_file = stage / name
                file_mode = 0o600 if name in SENSITIVE_MIGRATABLE_FILES else None
                if name in SQLITE_MIGRATABLE_FILES:
                    _copy_sqlite_non_destructive(src_file, staged_file, mode=file_mode)
                else:
                    _copy_file_atomic(src_file, staged_file, mode=file_mode)
                copied.append(name)

            try:
                for name in copied:
                    dst_file = target / name
                    (stage / name).replace(dst_file)
                    moved.append(dst_file)

                resolved_source = str(source.resolve())
                write_json(
                    marker_path,
                    {"source": resolved_source, "migratedAt": int(time.time()), "copied": copied},
                    mode=0o600,
                )
            except BaseException:
                for dst_file in moved:
                    try:
                        dst_file.unlink(missing_ok=True)
                    except OSError:
                        pass
                try:
                    marker_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise

        return {
            "migrated": True,
            "reason": "migrated",
            "source": resolved_source,
            "copied": copied,
            "marker": str(marker_path),
        }


def maybe_migrate_legacy_state(directory: Path | str) -> dict[str, Any]:
    """Run one-time legacy migration only for the default user state dir (or explicit legacy override).

    Isolated tests using GEMINI_CONNECT_STATE_DIR or custom temporary directories are never polluted
    with the host machine's real Gemini Bridge directory.
    """
    target = Path(directory).expanduser()
    if os.environ.get("GEMINI_BRIDGE_STATE_DIR"):
        return migrate_legacy_state(target)
    if os.environ.get("GEMINI_CONNECT_STATE_DIR"):
        return {"migrated": False, "reason": "custom_state_dir", "source": "", "copied": []}
    try:
        is_default = target.resolve() == state_dir().resolve()
    except OSError:
        is_default = False
    if not is_default:
        return {"migrated": False, "reason": "non_default_state_dir", "source": "", "copied": []}
    return migrate_legacy_state(target)


__all__ = [
    "CONFIG_FILENAME",
    "DEFAULT_CONFIG",
    "DEFAULT_PORT",
    "INITIALIZED_MARKER_FILES",
    "LEGACY_DESKTOP_PREFS_FILENAME",
    "LEGACY_MIGRATABLE_FILES",
    "LOCAL_CLI_APPROVAL_MODES",
    "LOCAL_TOKEN_FILENAME",
    "MIGRATION_MARKER_FILENAME",
    "ORIGIN_REQUIRED_PROXY_MODES",
    "PROXY_MODES",
    "REMOTE_AUTH_MODES",
    "SECRET_URL_FILENAME",
    "TOKEN_PATTERN",
    "WEB_FILE_CARDS_MODES",
    "config_from_legacy_desktop_prefs",
    "ensure_local_token",
    "ensure_secret_url_token",
    "legacy_state_dir",
    "load_config",
    "maybe_migrate_legacy_state",
    "migrate_legacy_state",
    "read_local_token",
    "read_secret_url_token",
    "safe_config_view",
    "save_config",
    "validate_config",
    "validate_https_origin",
    "validate_token",
]
