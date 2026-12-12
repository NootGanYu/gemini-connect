"""Persistent per-project Gemini tab pointers for ``gemini-connect delegate``.

Only tab coordinates live here (never tokens or cookies). The file is written
atomically under a file lock so concurrent delegates cannot corrupt it.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import json
import re
from pathlib import Path
import time
from urllib.parse import urlsplit

from .settings import write_json

SESSIONS_FILENAME = "delegate_sessions.json"
GEMINI_HOST = "gemini.google.com"
GEMINI_HOME = "https://gemini.google.com/app"


def _int_or_zero(value: object) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


@dataclass(frozen=True)
class SessionRecord:
    target_id: str
    ws_url: str
    chat_url: str
    cdp_port: int
    connector_name: str
    created_at: int
    last_used_at: int

    @classmethod
    def from_dict(cls, raw: object) -> "SessionRecord | None":
        if not isinstance(raw, dict):
            return None
        target_id = raw.get("targetId")
        ws_url = raw.get("wsUrl")
        if not isinstance(target_id, str) or not target_id:
            return None
        if not _valid_ws_url(ws_url):
            return None
        try:
            port = int(raw.get("cdpPort") or 9222)
        except (TypeError, ValueError):
            port = 9222
        return cls(
            target_id=target_id,
            ws_url=ws_url,
            chat_url=str(raw.get("chatUrl") or ""),
            cdp_port=port,
            connector_name=str(raw.get("connectorName") or ""),
            created_at=_int_or_zero(raw.get("createdAt")),
            last_used_at=_int_or_zero(raw.get("lastUsedAt")),
        )

    def to_dict(self) -> dict:
        return {
            "targetId": self.target_id,
            "wsUrl": self.ws_url,
            "chatUrl": self.chat_url,
            "cdpPort": self.cdp_port,
            "connectorName": self.connector_name,
            "createdAt": self.created_at,
            "lastUsedAt": self.last_used_at,
        }


def _valid_ws_url(value: object) -> bool:
    if not isinstance(value, str):
        return False
    parsed = urlsplit(value)
    return parsed.scheme == "ws" and parsed.hostname in {"127.0.0.1", "localhost"} and "@" not in parsed.netloc


def is_chat_url(url: object) -> bool:
    return isinstance(url, str) and bool(re.fullmatch(
        r"https://gemini\.google\.com/(?:u/\d+/)?app/[\w-]+/?(?:[?#].*)?", url
    ))


def is_gemini_url(url: object) -> bool:
    if not isinstance(url, str) or not url:
        return False
    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        return False
    return host == GEMINI_HOST or host.endswith("." + GEMINI_HOST)


@dataclass(frozen=True)
class SessionPlan:
    action: str  # "reuse" | "create" | "navigate"
    target: dict | None = None
    reason: str = ""


def plan_session(
    record: SessionRecord | None,
    targets: list[dict],
    *,
    fresh_tab: bool = False,
) -> SessionPlan:
    """Decide whether to reuse, recreate, or re-navigate an existing Gemini tab.

    Pure function so the decision logic is unit-testable without a browser.
    """
    if fresh_tab or record is None:
        return SessionPlan("create", reason="fresh" if fresh_tab else "no_record")
    for target in targets:
        if target.get("id") != record.target_id and target.get("targetId") != record.target_id:
            continue
        if target.get("type") not in (None, "page"):
            continue
        url = target.get("url") or ""
        if is_gemini_url(url):
            return SessionPlan("reuse", target=target, reason="attached")
        return SessionPlan("navigate", target=target, reason="not_gemini")
    return SessionPlan("create", reason="target_gone")


@contextmanager
def _file_lock(path: Path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.open("a+") as handle:
        try:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        except (ImportError, OSError):
            try:
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            except (ImportError, OSError):
                pass
        try:
            yield
        finally:
            try:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except (ImportError, OSError):
                try:
                    import msvcrt

                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                except (ImportError, OSError):
                    pass


class SessionStore:
    def __init__(self, directory: Path | str):
        self.directory = Path(directory)
        self.path = self.directory / SESSIONS_FILENAME
        self.lock_path = self.directory / (SESSIONS_FILENAME + ".lock")

    def _read(self) -> dict:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (ValueError, OSError):
            self._quarantine()
            return {}
        projects = raw.get("projects") if isinstance(raw, dict) else None
        return projects if isinstance(projects, dict) else {}

    def _quarantine(self) -> None:
        try:
            self.path.replace(self.path.with_suffix(self.path.suffix + ".corrupt"))
        except OSError:
            pass

    def _write(self, projects: dict) -> None:
        write_json(self.path, {"version": 1, "projects": projects}, mode=0o600)

    def get(self, project: str) -> SessionRecord | None:
        with _file_lock(self.lock_path):
            return SessionRecord.from_dict(self._read().get(project))

    def list(self) -> dict[str, SessionRecord]:
        with _file_lock(self.lock_path):
            result = {}
            for project, raw in self._read().items():
                record = SessionRecord.from_dict(raw)
                if record is not None:
                    result[project] = record
            return result

    def put(self, project: str, record: SessionRecord) -> SessionRecord:
        with _file_lock(self.lock_path):
            projects = self._read()
            projects[project] = record.to_dict()
            self._write(projects)
        return record

    def touch(self, project: str, *, chat_url: str = "", connector_name: str = "") -> None:
        with _file_lock(self.lock_path):
            projects = self._read()
            raw = projects.get(project)
            if not isinstance(raw, dict):
                return
            raw["lastUsedAt"] = int(time.time())
            if chat_url:
                raw["chatUrl"] = chat_url
            if connector_name:
                raw["connectorName"] = connector_name
            projects[project] = raw
            self._write(projects)

    def remove(self, project: str) -> bool:
        with _file_lock(self.lock_path):
            projects = self._read()
            if project not in projects:
                return False
            projects.pop(project, None)
            self._write(projects)
            return True


def make_record(
    *,
    target_id: str,
    ws_url: str,
    cdp_port: int,
    connector_name: str,
    chat_url: str = "",
    created_at: int | None = None,
) -> SessionRecord:
    now = int(time.time())
    return SessionRecord(
        target_id=target_id,
        ws_url=ws_url,
        chat_url=chat_url,
        cdp_port=int(cdp_port),
        connector_name=connector_name,
        created_at=created_at or now,
        last_used_at=now,
    )


__all__ = [
    "GEMINI_HOME",
    "SESSIONS_FILENAME",
    "SessionPlan",
    "SessionRecord",
    "SessionStore",
    "is_gemini_url",
    "make_record",
    "plan_session",
]
