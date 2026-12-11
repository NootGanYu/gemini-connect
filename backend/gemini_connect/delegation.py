"""MCP-native delegation: the owner enqueues a task, a Gemini web chat claims it and reports back.

This is a behavioral port of the GemLatch delegation protocol (GPL-3.0) into
Gemini Connect's own MCP server; no GemLatch code is copied. The task bus is
stored in the existing control.sqlite3 store so the CLI and daemon see the same
state without adding an HTTP control plane.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from mcp.types import ToolAnnotations

TASK_PROMPT_LIMIT = 64 * 1024
TASK_TITLE_LIMIT = 200
RESULT_LIMIT = 256 * 1024
SUMMARY_LIMIT = 8 * 1024
ACCEPTANCE_OUTPUT_LIMIT = 4096
TERMINAL = {
    "completed",
    "failed",
    "needs_input",
    "cancelled",
    "timed_out",
    "needs_human",
    "rate_limited",
}
ACTIVE = {"queued", "claimed", "running"}
REPORT_STATUSES = {"completed", "failed", "needs_input"}
DELEGATION_TOOLS = {"get_pending_task", "report_task_done"}


def _now() -> float:
    return time.time()


def _iso(timestamp: float) -> str:
    return (
        datetime.fromtimestamp(timestamp, timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def stable_instance(state) -> str:
    """A stable bus identity derived from the state directory, not the public origin."""
    digest = hashlib.sha256(str(Path(state).resolve()).encode("utf-8")).hexdigest()[:16]
    return "gc-" + digest


def new_task_id() -> str:
    return "gc_" + time.strftime("%Y%m%d_%H%M%S", time.gmtime()) + "_" + secrets.token_hex(3)


def _trim(value: str, limit: int) -> str:
    return value if len(value) <= limit else value[:limit]


class DelegationError(ValueError):
    """A user-facing delegation error with a stable reason code."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


class DelegationBus:
    def __init__(self, store, state, projects=None):
        self.store = store
        self.state = Path(state)
        self.projects = projects
        self.instance = stable_instance(self.state)
        with store.tx() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS delegation_tasks(
                    task_id TEXT PRIMARY KEY,
                    instance TEXT NOT NULL,
                    project TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    prompt TEXT NOT NULL,
                    acceptance TEXT NOT NULL DEFAULT '[]',
                    acceptance_timeout_sec INTEGER NOT NULL DEFAULT 180,
                    max_acceptance_attempts INTEGER NOT NULL DEFAULT 3,
                    acceptance_attempts INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL,
                    lease_token TEXT,
                    lease_expires_at REAL,
                    claimed_by TEXT,
                    result TEXT,
                    error TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    revision INTEGER NOT NULL DEFAULT 1
                );
                CREATE INDEX IF NOT EXISTS delegation_tasks_state
                    ON delegation_tasks(instance, status, created_at);
                CREATE TABLE IF NOT EXISTS delegation_events(
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    detail TEXT,
                    created_at REAL NOT NULL
                );
                """
            )

    # ------------------------------------------------------------------ reads
    @staticmethod
    def _row(db, task_id: str):
        return db.execute(
            "SELECT * FROM delegation_tasks WHERE task_id=?", (task_id,)
        ).fetchone()

    @staticmethod
    def _task(row, *, lease_token: str | None = None) -> dict:
        if row is None:
            return {}
        result = None
        if row["result"]:
            try:
                result = json.loads(row["result"])
            except json.JSONDecodeError:
                result = {"raw": row["result"]}
        acceptance = []
        if row["acceptance"]:
            try:
                acceptance = json.loads(row["acceptance"])
            except json.JSONDecodeError:
                acceptance = []
        task = {
            "task_id": row["task_id"],
            "project": row["project"],
            "title": row["title"],
            "prompt": row["prompt"],
            "acceptance": acceptance,
            "acceptance_timeout_sec": row["acceptance_timeout_sec"],
            "max_acceptance_attempts": row["max_acceptance_attempts"],
            "acceptance_attempts": row["acceptance_attempts"],
            "status": row["status"],
            "claimed_by": row["claimed_by"],
            "result": result,
            "error": row["error"],
            "created_at": _iso(row["created_at"]),
            "updated_at": _iso(row["updated_at"]),
            "expires_at": _iso(row["expires_at"]),
            "revision": row["revision"],
            "lease_expires_at": _iso(row["lease_expires_at"]) if row["lease_expires_at"] else None,
        }
        if lease_token is not None:
            task["lease_token"] = lease_token
        return task

    def get(self, task_id: str) -> dict:
        with self.store.tx() as db:
            return self._task(self._row(db, task_id))

    def list_recent(self, limit: int = 20) -> list[dict]:
        with self.store.tx() as db:
            rows = db.execute(
                "SELECT * FROM delegation_tasks WHERE instance=? ORDER BY created_at DESC LIMIT ?",
                (self.instance, max(1, min(limit, 100))),
            ).fetchall()
        return [self._task(row) for row in rows]

    # ----------------------------------------------------------------- writes
    def enqueue(
        self,
        project: str,
        prompt: str,
        *,
        title: str = "",
        force: bool = False,
        ttl: float = 3600,
        acceptance: list[str] | None = None,
        acceptance_timeout_sec: int = 180,
        max_acceptance_attempts: int = 3,
    ) -> dict:
        prompt = prompt.strip()
        if not prompt:
            raise DelegationError("empty_prompt", "The delegated task prompt is empty.")
        if len(prompt) > TASK_PROMPT_LIMIT:
            raise DelegationError("prompt_too_large", f"The delegated task prompt exceeds {TASK_PROMPT_LIMIT} bytes.")
        acceptance = [str(item) for item in (acceptance or []) if str(item).strip()]
        timestamp = _now()
        task_id = new_task_id()
        with self.store.tx() as db:
            active = db.execute(
                "SELECT task_id,status FROM delegation_tasks WHERE instance=? AND project=? "
                "AND status IN ('queued','claimed','running') ORDER BY created_at LIMIT 1",
                (self.instance, project),
            ).fetchone()
            if active:
                if not force:
                    raise DelegationError(
                        "project_busy",
                        f"Project {project!r} already has an active delegated task {active['task_id']}.",
                    )
                db.execute(
                    "UPDATE delegation_tasks SET status='cancelled', updated_at=?, revision=revision+1 "
                    "WHERE task_id=?",
                    (timestamp, active["task_id"]),
                )
                self._event(db, active["task_id"], "cancelled", "replaced by a newer task")
            db.execute(
                """INSERT INTO delegation_tasks(
                    task_id,instance,project,title,prompt,acceptance,acceptance_timeout_sec,
                    max_acceptance_attempts,status,created_at,updated_at,expires_at,revision
                ) VALUES (?,?,?,?,?,?,?,?,'queued',?,?,?,1)""",
                (
                    task_id,
                    self.instance,
                    project,
                    _trim(title.strip(), TASK_TITLE_LIMIT),
                    prompt,
                    json.dumps(acceptance, ensure_ascii=False),
                    max(1, min(int(acceptance_timeout_sec), 600)),
                    max(1, min(int(max_acceptance_attempts), 10)),
                    timestamp,
                    timestamp,
                    timestamp + max(60.0, float(ttl)),
                ),
            )
            self._event(db, task_id, "queued", project)
            return self._task(self._row(db, task_id))

    def claim(
        self,
        task_id: str | None = None,
        project: str | None = None,
        *,
        claimed_by: str = "gemini-web",
        lease_seconds: float = 900,
        bound_cid: str | None = None,
    ) -> dict:
        timestamp = _now()
        with self.store.tx() as db:
            row = None
            if task_id:
                row = db.execute(
                    "SELECT * FROM delegation_tasks WHERE task_id=? AND instance=?",
                    (task_id, self.instance),
                ).fetchone()
                if row is None:
                    raise DelegationError("unknown_task", f"Unknown delegated task {task_id!r}.")
                if project and row["project"] != project:
                    raise DelegationError("project_mismatch", "The task belongs to a different project.")
            else:
                query = (
                    "SELECT * FROM delegation_tasks WHERE instance=? AND status='queued'"
                )
                params: list[Any] = [self.instance]
                if project:
                    query += " AND project=?"
                    params.append(project)
                query += " ORDER BY created_at LIMIT 1"
                row = db.execute(query, params).fetchone()
            if row is None:
                return {"has_task": False, "message": "No pending delegated task."}
            if row["status"] in TERMINAL:
                return {
                    "has_task": False,
                    "task_id": row["task_id"],
                    "status": row["status"],
                    "message": "The delegated task is already terminal.",
                }
            token = row["lease_token"]
            if row["status"] in {"claimed", "running"} and token and (row["lease_expires_at"] or 0) > timestamp:
                # 同一 lease 只能交还给首次认领者，防止另一个标签重复执行同一任务。
                if bound_cid and row["claimed_by"] and row["claimed_by"] != bound_cid:
                    raise DelegationError(
                        "task_claimed",
                        "The delegated task is already claimed by another Gemini session.",
                    )
                task = self._task(row, lease_token=token)
                task["has_task"] = True
                return task
            token = secrets.token_urlsafe(24)
            db.execute(
                "UPDATE delegation_tasks SET status='claimed', lease_token=?, lease_expires_at=?, "
                "claimed_by=?, updated_at=?, revision=revision+1 WHERE task_id=?",
                (token, timestamp + max(30.0, float(lease_seconds)), claimed_by, timestamp, row["task_id"]),
            )
            self._event(db, row["task_id"], "claimed", claimed_by)
            task = self._task(self._row(db, row["task_id"]), lease_token=token)
            task["has_task"] = True
            return task

    def report(
        self,
        task_id: str,
        lease_token: str,
        status: str,
        summary: str,
        *,
        changed_files: list[str] | None = None,
        commands: list[dict[str, Any]] | None = None,
        tests: dict[str, Any] | None = None,
        evidence: list[str] | None = None,
        blockers: list[str] | None = None,
        questions: list[str] | None = None,
        risk_points: list[str] | None = None,
    ) -> dict:
        if status not in REPORT_STATUSES:
            raise DelegationError("invalid_status", f"Unsupported report status {status!r}.")
        timestamp = _now()
        with self.store.tx() as db:
            row = db.execute(
                "SELECT * FROM delegation_tasks WHERE task_id=? AND instance=?",
                (task_id, self.instance),
            ).fetchone()
            if row is None:
                raise DelegationError("unknown_task", f"Unknown delegated task {task_id!r}.")
            if row["status"] in TERMINAL:
                if row["status"] == status:
                    return {"recorded": True, "task_id": task_id, "status": status, "idempotent": True}
                raise DelegationError(
                    "terminal_conflict",
                    f"The task is already {row['status']!r}, not {status!r}.",
                )
            if row["lease_token"] != lease_token:
                raise DelegationError("invalid_lease", "The lease token does not match the claimed task.")
            if (row["lease_expires_at"] or 0) <= timestamp:
                raise DelegationError("lease_expired", "The task lease expired; claim the task again.")
            task = self._task(row)
            acceptance = task["acceptance"]
            if status == "completed" and acceptance:
                db.execute(
                    "UPDATE delegation_tasks SET lease_expires_at=?, updated_at=? WHERE task_id=?",
                    (
                        timestamp + task["acceptance_timeout_sec"] * len(acceptance) + 60,
                        timestamp,
                        task_id,
                    ),
                )
            else:
                return self._finalize(
                    db,
                    row,
                    status,
                    summary,
                    changed_files=changed_files,
                    commands=commands,
                    tests=tests,
                    evidence=evidence,
                    blockers=blockers,
                    questions=questions,
                    risk_points=risk_points,
                    acceptance_passed=None,
                    acceptance_history=None,
                )
        # Acceptance commands can take minutes; run them outside the SQLite write lock.
        acceptance_result = self._run_acceptance(task)
        with self.store.tx() as db:
            row = db.execute(
                "SELECT * FROM delegation_tasks WHERE task_id=? AND instance=?",
                (task_id, self.instance),
            ).fetchone()
            if row is None or row["status"] in TERMINAL:
                raise DelegationError("task_changed", "The delegated task changed while acceptance was running.")
            if row["lease_token"] != lease_token:
                raise DelegationError("invalid_lease", "The lease token changed while acceptance was running.")
            attempts = row["acceptance_attempts"] + 1
            if acceptance_result["passed"]:
                return self._finalize(
                    db,
                    row,
                    "completed",
                    summary,
                    changed_files=changed_files,
                    commands=commands,
                    tests=tests,
                    evidence=evidence,
                    blockers=blockers,
                    questions=questions,
                    risk_points=risk_points,
                    acceptance_passed=True,
                    acceptance_history=acceptance_result["history"],
                    acceptance_attempts=attempts,
                )
            maximum = row["max_acceptance_attempts"]
            db.execute(
                "UPDATE delegation_tasks SET status='running', acceptance_attempts=?, updated_at=?, "
                "lease_expires_at=?, revision=revision+1 WHERE task_id=?",
                (attempts, _now(), _now() + 900, task_id),
            )
            self._event(db, task_id, "acceptance_failed", f"attempt {attempts}/{maximum}")
            if attempts >= maximum:
                return self._finalize(
                    db,
                    row,
                    "failed",
                    summary,
                    changed_files=changed_files,
                    commands=commands,
                    tests=tests,
                    evidence=evidence,
                    blockers=(blockers or []) + [acceptance_result["error"]],
                    questions=questions,
                    risk_points=risk_points,
                    acceptance_passed=False,
                    acceptance_history=acceptance_result["history"],
                    acceptance_attempts=attempts,
                )
            return {
                "recorded": False,
                "task_id": task_id,
                "status": "running",
                "acceptance_passed": False,
                "acceptance_attempts": attempts,
                "error": acceptance_result["error"],
            }

    def cancel(self, task_id: str, *, status: str = "cancelled", reason: str = "") -> dict:
        if status not in TERMINAL:
            raise DelegationError("invalid_status", f"{status!r} is not a terminal status.")
        with self.store.tx() as db:
            row = self._row(db, task_id)
            if row is None:
                raise DelegationError("unknown_task", f"Unknown delegated task {task_id!r}.")
            if row["status"] in TERMINAL:
                return self._task(row)
            db.execute(
                "UPDATE delegation_tasks SET status=?, lease_token=NULL, lease_expires_at=NULL, "
                "error=?, updated_at=?, revision=revision+1 WHERE task_id=?",
                (status, reason[:2048], _now(), task_id),
            )
            self._event(db, task_id, status, reason)
            return self._task(self._row(db, task_id))

    def expire_stale(self) -> int:
        timestamp = _now()
        expired = 0
        with self.store.tx() as db:
            rows = db.execute(
                "SELECT task_id,status FROM delegation_tasks WHERE instance=? "
                "AND ((status IN ('claimed','running') AND lease_expires_at IS NOT NULL AND lease_expires_at < ?) "
                "OR (status='queued' AND expires_at < ?))",
                (self.instance, timestamp, timestamp),
            ).fetchall()
            for row in rows:
                db.execute(
                    "UPDATE delegation_tasks SET status='timed_out', lease_token=NULL, lease_expires_at=NULL, "
                    "error=?, updated_at=?, revision=revision+1 WHERE task_id=?",
                    ("Lease expired before the Gemini web session reported back.", timestamp, row["task_id"]),
                )
                self._event(db, row["task_id"], "timed_out", "lease expired")
                expired += 1
        return expired

    def wait(self, task_id: str, timeout: float, *, poll: float = 0.5) -> dict:
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            task = self.get(task_id)
            if not task:
                raise DelegationError("unknown_task", f"Unknown delegated task {task_id!r}.")
            if task["status"] in TERMINAL or time.monotonic() >= deadline:
                return task
            time.sleep(max(0.1, float(poll)))

    # ------------------------------------------------------------------ internals
    def _finalize(
        self,
        db,
        row,
        status: str,
        summary: str,
        *,
        changed_files,
        commands,
        tests,
        evidence,
        blockers,
        questions,
        risk_points,
        acceptance_passed,
        acceptance_history,
        acceptance_attempts: int | None = None,
    ) -> dict:
        payload = {
            "status": status,
            "summary": _trim(str(summary or ""), SUMMARY_LIMIT),
            "changed_files": [str(item) for item in (changed_files or [])][:200],
            "commands": list(commands or [])[:100],
            "tests": dict(tests or {}),
            "evidence": [str(item) for item in (evidence or [])][:100],
            "blockers": [str(item) for item in (blockers or [])][:100],
            "questions": [str(item) for item in (questions or [])][:100],
            "risk_points": [str(item) for item in (risk_points or [])][:100],
            "reported_at": _iso(_now()),
        }
        if acceptance_passed is not None:
            payload["acceptance_passed"] = acceptance_passed
        if acceptance_history is not None:
            payload["acceptance_history"] = acceptance_history
        encoded = json.dumps(payload, ensure_ascii=False)
        if len(encoded.encode("utf-8")) > RESULT_LIMIT:
            encoded = json.dumps(
                {"status": status, "summary": payload["summary"][:1024], "truncated": True},
                ensure_ascii=False,
            )
        attempts_sql = ", acceptance_attempts=?" if acceptance_attempts is not None else ""
        sql = (
            "UPDATE delegation_tasks SET status=?, result=?, lease_token=NULL, lease_expires_at=NULL, "
            "updated_at=?, revision=revision+1" + attempts_sql + " WHERE task_id=?"
        )
        if acceptance_attempts is not None:
            params: list[Any] = [status, encoded, _now(), acceptance_attempts, row["task_id"]]
        else:
            params = [status, encoded, _now(), row["task_id"]]
        db.execute(sql, params)
        self._event(db, row["task_id"], status, payload["summary"][:500])
        return {
            "recorded": True,
            "task_id": row["task_id"],
            "status": status,
            "acceptance_passed": acceptance_passed,
            "acceptance_attempts": acceptance_attempts,
        }

    def _run_acceptance(self, task: dict) -> dict:
        history = []
        checkout = None
        if self.projects is not None:
            _, _, checkout = self.projects.select(task["project"])
        cwd = str(checkout) if checkout is not None else None
        for command in task["acceptance"]:
            started = time.monotonic()
            try:
                completed = subprocess.run(
                    command,
                    shell=True,
                    cwd=cwd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    timeout=task["acceptance_timeout_sec"],
                    text=True,
                    errors="replace",
                )
                output = (completed.stdout or "")[-ACCEPTANCE_OUTPUT_LIMIT:]
                history.append(
                    {
                        "command": command,
                        "passed": completed.returncode == 0,
                        "exit_code": completed.returncode,
                        "timed_out": False,
                        "duration_ms": int((time.monotonic() - started) * 1000),
                        "output_tail": output,
                    }
                )
            except subprocess.TimeoutExpired as exc:
                output = (exc.output or "")[-ACCEPTANCE_OUTPUT_LIMIT:] if isinstance(exc.output, str) else ""
                history.append(
                    {
                        "command": command,
                        "passed": False,
                        "exit_code": None,
                        "timed_out": True,
                        "duration_ms": int((time.monotonic() - started) * 1000),
                        "output_tail": output,
                    }
                )
        failed = [item for item in history if not item["passed"]]
        if not failed:
            return {"passed": True, "history": history, "error": ""}
        lines = []
        for item in failed:
            suffix = "timeout" if item["timed_out"] else f"exit={item['exit_code']}"
            lines.append(f"- {item['command']}: FAIL ({suffix})\n{item['output_tail'][-1024:]}")
        return {
            "passed": False,
            "history": history,
            "error": "ACCEPTANCE GATE FAILED:\n" + "\n".join(lines),
        }

    def _event(self, db, task_id: str, status: str, detail: str = "") -> None:
        db.execute(
            "INSERT INTO delegation_events(task_id,status,detail,created_at) VALUES (?,?,?,?)",
            (task_id, status, _trim(str(detail or ""), 2000), _now()),
        )


def add_delegation_tools(mcp, bus: DelegationBus, projects) -> None:
    """Register the two MCP tools a Gemini web chat uses to pull and report a task."""
    from .permission_scope import bound_project

    @mcp.tool(
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
    )
    def get_pending_task(task_id: str | None = None, project: str | None = None) -> dict:
        """Claim a delegated Gemini Connect task. Pass the task_id from the delegation prompt."""
        bound = bound_project.get()
        if bound and project and project != bound:
            raise DelegationError("project_mismatch", "This connector is bound to a different project.")
        # A bound connector never falls back to the global default or cross-project queue.
        effective_project = bound or project
        if effective_project and effective_project not in projects.config["projects"]:
            raise DelegationError("unknown_project", f"Unknown registered project {effective_project!r}.")
        claimed = bus.claim(
            task_id=task_id,
            project=effective_project,
            claimed_by=bound or "gemini-web",
            bound_cid=bound,
        )
        if not claimed.get("has_task"):
            return claimed
        return {
            "has_task": True,
            "task_id": claimed["task_id"],
            "project": claimed["project"],
            "title": claimed["title"],
            "prompt": claimed["prompt"],
            "lease_token": claimed["lease_token"],
            "acceptance": claimed["acceptance"],
            "protocol_reminder": (
                "Execute this task with Gemini Connect MCP tools. When finished, call "
                "report_task_done with the same task_id, project, lease_token, and a complete result."
            ),
        }

    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False
        )
    )
    def report_task_done(
        task_id: str,
        project: str,
        lease_token: str,
        status: str,
        summary: str,
        changed_files: list[str] | None = None,
        commands: list[dict[str, Any]] | None = None,
        tests: dict[str, Any] | None = None,
        evidence: list[str] | None = None,
        blockers: list[str] | None = None,
        questions: list[str] | None = None,
        risk_points: list[str] | None = None,
    ) -> dict:
        """Report a delegated task result. status is completed, failed, or needs_input."""
        bound = bound_project.get()
        if bound and project != bound:
            raise DelegationError("project_mismatch", "This connector is bound to a different project.")
        if project not in projects.config["projects"]:
            raise DelegationError("unknown_project", f"Unknown registered project {project!r}.")
        return bus.report(
            task_id,
            lease_token,
            status,
            summary,
            changed_files=changed_files,
            commands=commands,
            tests=tests,
            evidence=evidence,
            blockers=blockers,
            questions=questions,
            risk_points=risk_points,
        )
