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
import sqlite3
import subprocess
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from mcp.types import ToolAnnotations

from . import parallel, parallel_write
from .connector_store import project_for_connection_id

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
_PROBE_READS = {"read_file", "read_lines"}
_PROBE_WRITES = {"write_file", "apply_patch"}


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
                CREATE TABLE IF NOT EXISTS parallel_tasks(
                    task_id TEXT PRIMARY KEY, group_id TEXT NOT NULL, width INTEGER NOT NULL,
                    key_hash TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS parallel_calls(
                    call_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, claim_hash TEXT NOT NULL,
                    started REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS parallel_calls_task ON parallel_calls(task_id,claim_hash);
                CREATE TABLE IF NOT EXISTS parallel_groups(
                    instance TEXT NOT NULL,
                    project TEXT NOT NULL,
                    group_id TEXT NOT NULL,
                    source_root TEXT NOT NULL,
                    base_head TEXT NOT NULL,
                    source_head TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    PRIMARY KEY(instance, project, group_id)
                );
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
                CREATE INDEX IF NOT EXISTS delegation_event_lookup
                    ON delegation_events(task_id, status);
                """
            )
        # executescript ends the transaction. Serialize upgrades across CLI and daemon.
        with store.tx() as db:
            columns = {r["name"] for r in db.execute("PRAGMA table_info(delegation_tasks)")}
            if "expected_cid" not in columns:
                db.execute("ALTER TABLE delegation_tasks ADD COLUMN expected_cid TEXT")
            if "claim_hash" not in columns:
                db.execute("ALTER TABLE delegation_tasks ADD COLUMN claim_hash TEXT")
            if "checkout_binding" not in columns:
                db.execute("ALTER TABLE delegation_tasks ADD COLUMN checkout_binding TEXT")
            if "allow_write" not in columns:
                db.execute("ALTER TABLE delegation_tasks ADD COLUMN allow_write TEXT")
            group_columns = {r["name"] for r in db.execute("PRAGMA table_info(parallel_groups)")}
            if "source_head" not in group_columns:
                db.execute("ALTER TABLE parallel_groups ADD COLUMN source_head TEXT NOT NULL DEFAULT ''")

    def _checkout(self, project, worktree, expected=None):
        try:
            if self.projects is None:
                raise ValueError("Missing project registry")
            binding = self.projects.checkout_identity(project, worktree)
            if expected is not None and binding != expected:
                raise ValueError("Checkout replaced")
            return binding
        except (OSError, ValueError, subprocess.SubprocessError):
            raise DelegationError("worktree_unavailable",
                                  "Delegated worktree unavailable or changed. Check git worktree list --porcelain "
                                  "and run readiness again.") from None

    def _check_binding(self, row):
        if row["checkout_binding"]:
            expected = json.loads(row["checkout_binding"])
            return self._checkout(row["project"], expected["worktree"], expected)

    def active_checkout(self, cid):
        """Only the dedicated connection holding the project's current lease can use it."""
        project = project_for_connection_id(cid)
        if not project:
            return None
        route = parallel.current.get()
        task = route.task if route else None
        with self.store.readonly(self.store.path) as db:
            db.row_factory = sqlite3.Row
            if route:
                route.check(db, cid)
            row = db.execute(
                "SELECT task_id,project,claim_hash,checkout_binding,lease_expires_at FROM delegation_tasks "
                "WHERE instance=? AND project=? AND expected_cid=? AND claimed_by=? "
                "AND status IN ('claimed','running') AND checkout_binding IS NOT NULL "
                "AND (task_id=? OR (? IS NULL AND NOT EXISTS "
                "(SELECT 1 FROM parallel_tasks p WHERE p.task_id=delegation_tasks.task_id)))",
                (self.instance, project, cid, cid, task, task),
            ).fetchone()
        if row:
            if row["lease_expires_at"] <= _now():
                raise DelegationError("lease_expired", "Reclaim the task before accessing its worktree.")
            binding = self._check_binding(row)
            if route and route.worktree and binding["worktree"] != route.worktree:
                raise DelegationError("worktree_changed", "The delegated worktree changed after dispatch.")
            # The binding digest makes an approval stale when a checkout is
            # replaced in place even if its path is unchanged.
            stamp = hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()
            return Path(binding["worktree"]), [row["task_id"], row["claim_hash"], stamp]

    def verify_parallel_write(self, route, cid, targets):
        """Recheck lease, worktree binding and allow_write immediately before a write."""
        if not route or not route.write_scope() or not route.worktree:
            raise PermissionError("This task has no parallel write scope.")
        with self.store.readonly(self.store.path) as db:
            db.row_factory = sqlite3.Row
            route.check(db, cid)
            row = db.execute(
                "SELECT * FROM delegation_tasks WHERE instance=? AND task_id=?",
                (self.instance, route.task),
            ).fetchone()
        if not row:
            raise PermissionError("The delegated task is no longer available.")
        binding = self._check_binding(row)
        if binding["worktree"] != route.worktree:
            raise PermissionError("The delegated worktree changed.")
        parallel_write.targets_in_scope(binding["worktree"], route.write_scope(), targets)
        return binding

    def integrate_parallel_write(self, group_id, *, project=None, task_ids=None, request_ids=None,
                                 tests=None, test_timeout=300):
        """Trial-merge a completed write group without touching the source checkout."""
        return parallel_write.integrate(
            self, group_id, project=project, task_ids=task_ids, request_ids=request_ids,
            tests=tests, test_timeout=test_timeout,
        )

    def parallel_group(self, group_id, project=None):
        """Return the immutable baseline recorded for a parallel write group."""
        return parallel_write.group_record(self, group_id, project)

    def parallel_task_diff(self, task_id):
        """Return and verify one write task's actual Git differences."""
        return parallel_write.task_diff(self, task_id)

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
        if row["checkout_binding"]:
            task["worktree"] = json.loads(row["checkout_binding"])["worktree"]
        if "allow_write" in row.keys() and row["allow_write"]:
            try:
                task["allow_write"] = json.loads(row["allow_write"])
            except (TypeError, ValueError):
                task["allow_write"] = []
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

    def _observed_task(self, db, task_id, project, cid):
        if not task_id or not project or project_for_connection_id(cid) != project:
            return None
        now = _now()
        return db.execute(
            "SELECT status,lease_token FROM delegation_tasks "
            "WHERE task_id=? AND instance=? AND project=? AND expected_cid=? AND "
            "((status='queued' AND expires_at>?) OR (status IN ('claimed','running') "
            "AND claimed_by=? AND lease_token IS NOT NULL AND lease_expires_at>?))",
            (task_id, self.instance, project, cid, now, cid, now),
        ).fetchone()

    @staticmethod
    def _last_phase(db, task_id):
        # A fresh claim supersedes every signal from the previous lease. Ignore probe I/O.
        event = db.execute(
            "SELECT status FROM delegation_events WHERE task_id=? "
            "AND status IN ('claim_denied','claimed','report_denied','acceptance_started',"
            "'acceptance_failed','acceptance_interrupted') ORDER BY seq DESC LIMIT 1",
            (task_id,),
        ).fetchone()
        return event["status"] if event else None

    def record_denial(self, db, cid, project, name, args):
        if name not in DELEGATION_TOOLS:
            return
        task_id = args.get("task_id")
        row = self._observed_task(db, task_id, project, cid)
        if not row:
            return
        if name == "get_pending_task" and row["status"] == "queued":
            self._event(db, task_id, "claim_denied")
        elif (name == "report_task_done" and row["status"] != "queued" and args["project"] == project
              and secrets.compare_digest(row["lease_token"].encode(), args["lease_token"].encode())
              and self._last_phase(db, task_id) != "acceptance_started"):
            self._event(db, task_id, "report_denied")

    def observation_signals(self, task_id: str, project: str, cid: str) -> dict:
        with self.store.tx() as db:
            row = self._observed_task(db, task_id, project, cid)
            if not row:
                return dict(denied=False, accepting=False)
            phase = self._last_phase(db, task_id)
            if row["status"] == "queued":
                return dict(denied=phase == "claim_denied", accepting=False)
            return dict(denied=phase == "report_denied", accepting=phase == "acceptance_started")

    def parallel_activity(self, task, project, cid, since):
        with self.store.tx() as db:
            row = db.execute('''SELECT MAX(a.started), COUNT(c.id) FROM parallel_calls a
                JOIN delegation_tasks t ON t.task_id=a.task_id AND t.claim_hash=a.claim_hash
                LEFT JOIN active_tool_calls c ON a.call_id=c.id
                WHERE a.task_id=? AND t.instance=? AND t.project=? AND t.claimed_by=?''',
                             (task, self.instance, project, cid)).fetchone()
            waiting = db.execute('''SELECT 1 FROM approvals WHERE project=? AND cid=?
                AND status IN ('pending','approved','running') AND json_extract(snapshot,'$.route.task')=?
                AND json_extract(snapshot,'$.route.claim')=(SELECT claim_hash FROM delegation_tasks WHERE task_id=?)''',
                                 (project, cid, task, task)).fetchone()
            return bool(waiting or row[1]), row[0] is not None and row[0] > since

    def has_active_tool_call(self, project: str, cid: str) -> bool:
        """Return whether an MCP tool call is currently executing for (project, cid)."""
        if not project or not cid:
            return False
        with self.store.tx() as db:
            row = db.execute(
                "SELECT 1 FROM active_tool_calls "
                "WHERE project=? AND cid=? AND action!='get_pending_task' LIMIT 1",
                (project, cid),
            ).fetchone()
            return row is not None

    def has_pending_approval(self, project: str, cid: str) -> bool:
        """Return whether a local approval request is pending for (project, cid)."""
        if not project or not cid:
            return False
        with self.store.tx() as db:
            row = db.execute(
                "SELECT 1 FROM approvals WHERE project=? AND cid=? AND status='pending' LIMIT 1",
                (project, cid),
            ).fetchone()
            return row is not None

    def latest_tool_activity(self, project: str, cid: str, *, since: float = 0.0) -> float | None:
        """Return latest wall-clock timestamp of executed MCP tool activity for (project, cid) after `since`."""
        with self.store.tx() as db:
            row = db.execute(
                "SELECT MAX(created) AS ts FROM activity "
                "WHERE project=? AND cid=? AND created>? "
                "AND action NOT IN ('get_pending_task', 'policy.save') "
                "AND status IN ('succeeded', 'failed', 'running', 'timed_out', 'interrupted')",
                (project, cid, since),
            ).fetchone()
            if row is not None and row["ts"] is not None:
                return float(row["ts"])
            return None

    @staticmethod
    def _probe_key(row, relative: Path) -> str:
        # Reclaiming rotates the key. Neither the lease nor the path enters the audit log.
        fields = [row["task_id"], row["project"], row["expected_cid"], row["claim_hash"], relative.as_posix()]
        return hashlib.sha256(json.dumps(fields).encode()).hexdigest()

    def probe_context(self, db, cid, scope, name):
        """Pin an authorized single-file request to the project's one live claim."""
        if parallel.current.get() or self.projects is None or (name not in _PROBE_READS and name not in _PROBE_WRITES):
            return None
        row = db.execute(
            "SELECT task_id,project,expected_cid,claim_hash,checkout_binding FROM delegation_tasks "
            "WHERE instance=? AND project=? AND expected_cid=? AND claimed_by=? "
            "AND status IN ('claimed','running') AND lease_expires_at>? AND claim_hash IS NOT NULL",
            (self.instance, scope.project, cid, cid, _now()),
        ).fetchone()
        if not row:
            return None
        root = (Path(json.loads(row["checkout_binding"])["worktree"]) if row["checkout_binding"]
                else self.projects.guard(self.projects.config["projects"][scope.project]["root"]))
        target = Path(scope.targets[0])
        if not target.is_relative_to(root):
            return None
        key = self._probe_key(row, target.relative_to(root))
        if name in _PROBE_WRITES and not db.execute(
            "SELECT 1 FROM delegation_events WHERE task_id=? AND status='probe_read' AND detail=?",
            (row["task_id"], key),
        ).fetchone():
            return None
        return [row["task_id"], key]

    def record_probe_io(self, cid, scope, name):
        with self.store.tx() as db:
            if scope.probe_context and scope.probe_context == self.probe_context(db, cid, scope, name):
                task_id, key = scope.probe_context
                self._event(db, task_id, "probe_read" if name in _PROBE_READS else "probe_write", key)

    def probe_evidence(self, task_id: str, cid: str, relative_path: str) -> dict:
        """Return ordered checkpoints for the last claim, not a verdict on the answer."""
        evidence = dict(claimed=False, read=False, write=False, reported=False)
        relative = Path(relative_path)
        if relative.anchor or not relative.parts or ".." in relative.parts or not cid:
            return evidence
        with self.store.tx() as db:
            row = db.execute(
                "SELECT task_id,project,expected_cid,claim_hash,status FROM delegation_tasks "
                "WHERE task_id=? AND instance=? AND expected_cid=? AND claimed_by=? AND claim_hash IS NOT NULL",
                (task_id, self.instance, cid, cid),
            ).fetchone()
            if not row:
                return evidence
            evidence["claimed"] = True
            key = self._probe_key(row, relative)
            events = db.execute(
                "SELECT status FROM delegation_events WHERE task_id=? "
                "AND (status='reported' OR (status IN ('probe_read','probe_write') AND detail=?)) ORDER BY seq",
                (task_id, key),
            )
            for event in events:
                if event["status"] == "probe_read":
                    evidence["read"] = True
                elif event["status"] == "probe_write":
                    evidence["write"] = evidence["read"]
                else:
                    evidence["reported"] = evidence["read"] and row["status"] in REPORT_STATUSES
                    break
        return evidence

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
        task_id: str | None = None,
        expected_cid: str | None = None,
        worktree: Path | str | None = None,
        group: str | None = None,
        width: int = 1,
        claim_key: str | None = None,
        allow_write: list[str] | None = None,
        base_head: str | None = None,
    ) -> dict:
        prompt = prompt.strip()
        if not prompt:
            raise DelegationError("empty_prompt", "The delegated task prompt is empty.")
        if len(prompt) > TASK_PROMPT_LIMIT:
            raise DelegationError("prompt_too_large", f"The delegated task prompt exceeds {TASK_PROMPT_LIMIT} bytes.")
        acceptance = [str(item) for item in (acceptance or []) if str(item).strip()]
        timestamp = _now()
        if task_id is None:
            task_id = new_task_id()
        if not isinstance(task_id, str) or not task_id.strip():
            raise DelegationError("invalid_task_id", "A non-empty task ID is required.")
        if expected_cid is not None and (not isinstance(expected_cid, str) or not expected_cid.strip()):
            raise DelegationError("invalid_cid", "A non-empty connection ID is required.")
        if allow_write is not None:
            return self._enqueue_write(
                project, prompt, task_id=task_id, title=title, ttl=ttl, acceptance=acceptance,
                acceptance_timeout_sec=acceptance_timeout_sec,
                max_acceptance_attempts=max_acceptance_attempts,
                expected_cid=expected_cid, worktree=worktree, group=group, width=width,
                claim_key=claim_key, allow_write=allow_write, base_head=base_head,
                force=force, timestamp=timestamp,
            )
        if base_head is not None:
            raise DelegationError("invalid_parallel", "base_head requires an explicit allow_write scope.")
        binding = None
        if worktree is not None:
            if not expected_cid or project_for_connection_id(expected_cid) != project:
                raise DelegationError("identity_mismatch", "A delegated worktree needs a project connection.")
            binding = json.dumps(self._checkout(project, worktree))
        with self.store.tx() as db:
            if self._row(db, task_id) is not None:
                raise DelegationError("duplicate_task", "The delegated task ID is already in use.")
            active = db.execute(
                "SELECT task_id,status,group_id,width FROM delegation_tasks LEFT JOIN parallel_tasks USING(task_id) "
                "WHERE instance=? AND project=? AND status IN ('queued','claimed','running')",
                (self.instance, project),
            ).fetchall()
            if group:
                if db.execute("SELECT 1 FROM parallel_groups WHERE instance=? AND project=? AND group_id=?",
                              (self.instance, project, group)).fetchone():
                    raise DelegationError("invalid_parallel",
                                          "This group already uses isolated write worktrees.")
                if (not binding or project_for_connection_id(expected_cid) != project or not claim_key or force
                        or acceptance or not 2 <= width <= 8):
                    raise DelegationError("invalid_parallel", "Invalid project, capacity or parallel task options.")
                if len(active) >= width or any(r['group_id'] != group or r['width'] != width for r in active):
                    raise DelegationError("project_busy", "Project occupied or group full.")
                db.execute("INSERT INTO parallel_tasks VALUES(?,?,?,?)",
                           (task_id, group, width, parallel.digest(claim_key)))
            elif active:
                if any(r['group_id'] for r in active):
                    raise DelegationError("project_busy", "Cannot replace an active parallel group.")
                active = active[0]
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
                    max_acceptance_attempts,status,created_at,updated_at,expires_at,revision,expected_cid,checkout_binding
                ) VALUES (?,?,?,?,?,?,?,?,'queued',?,?,?,1,?,?)""",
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
                    expected_cid,
                    binding,
                ),
            )
            self._event(db, task_id, "queued", project)
            return self._task(self._row(db, task_id))

    def _enqueue_write(self, project, prompt, *, task_id, title, ttl, acceptance,
                       acceptance_timeout_sec, max_acceptance_attempts, expected_cid,
                       worktree, group, width, claim_key, allow_write, base_head, force,
                       timestamp):
        if (not isinstance(group, str) or not group.strip() or force or acceptance or not claim_key
                or not isinstance(width, int) or not 2 <= width <= 8
                or not expected_cid or project_for_connection_id(expected_cid) != project):
            raise DelegationError("invalid_parallel", "Invalid project, capacity or parallel write options.")
        if self.projects is None:
            raise DelegationError("worktree_unavailable", "A write group needs a registered project.")
        try:
            source_root = self.projects.select(
                project, str(worktree) if worktree is not None else None
            )[2]
            normalized = parallel_write.validate_scope(source_root, allow_write)
        except (OSError, ValueError, PermissionError, subprocess.SubprocessError) as exc:
            raise DelegationError("invalid_write_scope", str(exc)) from None

        def group_row(db):
            return db.execute(
                "SELECT * FROM parallel_groups WHERE instance=? AND project=? AND group_id=?",
                (self.instance, project, group),
            ).fetchone()

        def group_tasks(db):
            return db.execute(
                "SELECT t.allow_write FROM delegation_tasks t JOIN parallel_tasks p USING(task_id) "
                "WHERE t.instance=? AND t.project=? AND p.group_id=?",
                (self.instance, project, group),
            ).fetchall()

        def check_capacity(db, row):
            active = db.execute(
                "SELECT task_id,status,group_id,width FROM delegation_tasks "
                "LEFT JOIN parallel_tasks USING(task_id) "
                "WHERE instance=? AND project=? AND status IN ('queued','claimed','running')",
                (self.instance, project),
            ).fetchall()
            if len(active) >= width or any(
                    item['group_id'] != group or item['width'] != width for item in active):
                raise DelegationError("project_busy", "Project occupied or group full.")
            if row is None:
                read_group = db.execute(
                    "SELECT 1 FROM parallel_tasks p JOIN delegation_tasks t USING(task_id) "
                    "WHERE t.instance=? AND t.project=? AND p.group_id=? LIMIT 1",
                    (self.instance, project, group),
                ).fetchone()
                if read_group:
                    raise DelegationError("invalid_parallel",
                                          "A read-only parallel group cannot become a write group.")
            for item in group_tasks(db):
                if not item[0]:
                    raise DelegationError("invalid_parallel", "A write group cannot mix read-only tasks.")
                try:
                    other = parallel_write.scope_from_json(item[0])
                except PermissionError as exc:
                    raise DelegationError("invalid_write_scope", str(exc)) from None
                if parallel_write.scope_overlaps(normalized, other):
                    raise DelegationError("write_scope_overlap",
                                          "Write scopes in one group must not overlap or nest.")

        with self.store.tx() as db:
            existing = group_row(db)
            if existing:
                if str(Path(existing["source_root"])) != str(source_root):
                    raise DelegationError("write_group_mismatch",
                                          "A write group is fixed to one source checkout.")
                if base_head is not None:
                    try:
                        requested = parallel_write.capture_base_head(source_root, base_head)
                    except (OSError, ValueError, PermissionError, subprocess.SubprocessError) as exc:
                        raise DelegationError("invalid_write_scope", str(exc)) from None
                    if requested != existing["base_head"]:
                        raise DelegationError("write_group_mismatch",
                                              "A write group is fixed to one base_head.")
                group_base = existing["base_head"]
                source_head = existing["source_head"] or existing["base_head"]
            else:
                try:
                    group_base = parallel_write.capture_base_head(source_root, base_head)
                    source_head = parallel_write.capture_source_head(source_root)
                except (OSError, ValueError, PermissionError, subprocess.SubprocessError) as exc:
                    raise DelegationError("invalid_write_scope", str(exc)) from None
            check_capacity(db, existing)
        path = None
        try:
            path, binding = parallel_write.create_detached_worktree(
                self.projects, self.state, project, source_root, group_base,
                f"{group}:{task_id}",
            )
            parallel_write.validate_scope(path, normalized)
        except (OSError, ValueError, PermissionError, subprocess.SubprocessError) as exc:
            if path is not None:
                parallel_write.remove_worktree(source_root, path)
            raise DelegationError("invalid_write_scope", str(exc)) from None
        try:
            with self.store.tx() as db:
                if self._row(db, task_id) is not None:
                    raise DelegationError("duplicate_task", "The delegated task ID is already in use.")
                existing = group_row(db)
                if existing:
                    if (existing["base_head"] != group_base
                            or str(Path(existing["source_root"])) != str(source_root)):
                        raise DelegationError("write_group_mismatch",
                                              "The write group changed while creating its worktree.")
                else:
                    if group_tasks(db):
                        raise DelegationError("write_group_mismatch",
                                              "The write group changed while creating its worktree.")
                    db.execute(
                        "INSERT INTO parallel_groups("
                        "instance,project,group_id,source_root,base_head,source_head,created_at) "
                        "VALUES(?,?,?,?,?,?,?)",
                        (self.instance, project, group, str(source_root), group_base, source_head, timestamp),
                    )
                check_capacity(db, existing)
                db.execute("INSERT INTO parallel_tasks VALUES(?,?,?,?)",
                           (task_id, group, width, parallel.digest(claim_key)))
                db.execute(
                    """INSERT INTO delegation_tasks(
                        task_id,instance,project,title,prompt,acceptance,acceptance_timeout_sec,
                        max_acceptance_attempts,status,created_at,updated_at,expires_at,revision,
                        expected_cid,checkout_binding,allow_write
                    ) VALUES (?,?,?,?,?,?,?,?,'queued',?,?,?,1,?,?,?)""",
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
                        expected_cid,
                        json.dumps(binding),
                        parallel_write.scope_to_json(normalized),
                    ),
                )
                self._event(db, task_id, "queued", project)
                task = self._task(self._row(db, task_id))
                task["base_head"] = group_base
                return task
        except BaseException:
            parallel_write.remove_worktree(source_root, path)
            raise

    def _for_caller(self, db, task_id, project, bound_cid):
        row = self._row(db, task_id)
        if row is None or row["instance"] != self.instance:
            raise DelegationError("unknown_task", f"Unknown delegated task {task_id!r}.")
        if row["expected_cid"] is not None and row["expected_cid"] != bound_cid:
            raise DelegationError("identity_mismatch", "The task belongs to another connection.")
        if project is not None and row["project"] != project:
            raise DelegationError("project_mismatch", "The task belongs to a different project.")
        return row

    def claim(
        self,
        task_id: str | None = None,
        project: str | None = None,
        *,
        claim_key: str | None = None,
        claimed_by: str = "gemini-web",
        lease_seconds: float = 900,
        bound_cid: str | None = None,
    ) -> dict:
        with self.store.tx() as db:
            timestamp = _now()
            if task_id:
                row = self._for_caller(db, task_id, project, bound_cid)
                if row["expected_cid"] and row["status"] == "queued" and row["expires_at"] <= timestamp:
                    raise DelegationError("task_expired", "The delegated task expired before claim.")
            else:
                query = (
                    "SELECT * FROM delegation_tasks WHERE instance=? AND status='queued' "
                    "AND (expected_cid IS NULL OR (expected_cid=? AND expires_at>?))"
                )
                params: list[Any] = [self.instance, bound_cid, timestamp]
                if project:
                    query += " AND project=?"
                    params.append(project)
                query += " ORDER BY created_at LIMIT 1"
                row = db.execute(query, params).fetchone()
            if row is None:
                return {"has_task": False, "message": "No pending delegated task."}
            slot = db.execute("SELECT key_hash FROM parallel_tasks WHERE task_id=?", (row["task_id"],)).fetchone()
            if slot and (not task_id or not claim_key or not secrets.compare_digest(slot[0], parallel.digest(claim_key))):
                raise DelegationError("invalid_claim", "Use the task_id and claim_key from your original prompt.")
            if row["status"] in TERMINAL:
                return {
                    "has_task": False,
                    "task_id": row["task_id"],
                    "status": row["status"],
                    "message": "The delegated task is already terminal.",
                }
            self._check_binding(row)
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
            claimed_by = bound_cid or claimed_by
            claim_hash = hashlib.sha256(token.encode()).hexdigest() if row["expected_cid"] else None
            db.execute(
                "UPDATE delegation_tasks SET status='claimed', lease_token=?, lease_expires_at=?, "
                "claimed_by=?, claim_hash=?, updated_at=?, revision=revision+1 WHERE task_id=?",
                (token, timestamp + max(30.0, float(lease_seconds)), claimed_by, claim_hash, timestamp, row["task_id"]),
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
        bound_cid: str | None = None,
        project: str | None = None,
    ) -> dict:
        if status not in REPORT_STATUSES:
            raise DelegationError("invalid_status", "Unsupported report status.")
        with self.store.tx() as db:
            timestamp = _now()
            row = self._for_caller(db, task_id, project, bound_cid)
            if row["status"] in TERMINAL:
                if row["expected_cid"] and (
                    not row["result"] or not lease_token
                    or row["claim_hash"] != hashlib.sha256(lease_token.encode()).hexdigest()
                ):
                    raise DelegationError("invalid_lease", "The lease does not match a recorded report.")
                if row["status"] == status:
                    return {"recorded": True, "task_id": task_id, "status": status, "idempotent": True}
                raise DelegationError(
                    "terminal_conflict",
                    f"The task is already {row['status']!r}, not {status!r}.",
                )
            if not lease_token or row["lease_token"] != lease_token or row["status"] not in {"claimed", "running"}:
                raise DelegationError("invalid_lease", "The lease token does not match the claimed task.")
            if (row["lease_expires_at"] or 0) <= timestamp:
                raise DelegationError("lease_expired", "The task lease expired; claim the task again.")
            if self._last_phase(db, task_id) == "acceptance_started":
                raise DelegationError("acceptance_in_progress", "Acceptance is already running for this task.")
            if status == "completed":
                self._check_binding(row)
            task = self._task(row)
            acceptance = task["acceptance"]
            if status == "completed" and acceptance:
                self._event(db, task_id, "acceptance_started")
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
        with self._acceptance_transaction(task, lease_token) as (db, acceptance_result):
            row = db.execute(
                "SELECT * FROM delegation_tasks WHERE task_id=? AND instance=?",
                (task_id, self.instance),
            ).fetchone()
            if row is None or row["status"] in TERMINAL:
                raise DelegationError("task_changed", "The delegated task changed while acceptance was running.")
            if row["lease_token"] != lease_token:
                raise DelegationError("invalid_lease", "The lease token changed while acceptance was running.")
            if (row["lease_expires_at"] or 0) <= _now():
                raise DelegationError("lease_expired", "The task lease expired during acceptance.")
            self._check_binding(row)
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
            return self.cancel_in_transaction(db, task_id, status, reason)

    def cancel_in_transaction(self, db, task_id, status, reason):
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
        if row["expected_cid"]:
            # The answer belongs only in the owner result, never in the event feed.
            self._event(db, row["task_id"], "reported")
            self._event(db, row["task_id"], status)
        else:
            self._event(db, row["task_id"], status, payload["summary"][:500])
        return {
            "recorded": True,
            "task_id": row["task_id"],
            "status": status,
            "acceptance_passed": acceptance_passed,
            "acceptance_attempts": acceptance_attempts,
        }

    @contextmanager
    def _acceptance_transaction(self, task, lease_token):
        # Commands run outside the write lock. A failed run or rollback must release only its own lease's gate.
        try:
            result = self._run_acceptance(task)
            with self.store.tx() as db:
                yield db, result
        except BaseException:
            task_id = task["task_id"]
            with self.store.tx() as db:
                row = self._row(db, task_id)
                if (row and row["instance"] == self.instance and row["lease_token"] == lease_token
                        and row["status"] in {"claimed", "running"}):
                    self._event(db, task_id, "acceptance_interrupted")
            raise

    def _run_acceptance(self, task: dict) -> dict:
        history = []
        checkout = None
        if task.get("worktree"):
            with self.store.tx() as db:
                row = self._row(db, task["task_id"])
            if not row or not row["checkout_binding"]:
                raise DelegationError("worktree_unavailable", "The delegated worktree is no longer bound.")
        elif self.projects is not None:
            _, _, checkout = self.projects.select(task["project"])
        for command in task["acceptance"]:
            if task.get("worktree"):
                checkout = self._check_binding(row)["worktree"]
            started = time.monotonic()
            try:
                completed = subprocess.run(
                    command,
                    shell=True,
                    cwd=str(checkout) if checkout is not None else None,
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
    mcp.delegation_bus = bus
    if bus.projects is None:
        bus.projects = projects

    @mcp.tool(
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
    )
    def get_pending_task(task_id: str | None = None, project: str | None = None,
                         claim_key: str | None = None) -> dict:
        """Claim a delegated Gemini Connect task. Pass the task_id from the delegation prompt."""
        # Only the engine knows the authenticated identity and the authorized project.
        cid, scope, _ = mcp.permissions.current_call()
        claimed = bus.claim(task_id=task_id, project=scope.project, bound_cid=cid, claim_key=claim_key)
        if not claimed.get("has_task"):
            return claimed
        target = claimed.get("worktree")
        guidance = (
            "Use the returned worktree for every project tool, including file_access_scope and read_lines. "
            "Use it as repo_path for git_read and git diff. Use absolute paths inside it for read_file. "
            "If unavailable, stop and report failed. "
        ) if target else ""
        if claimed.get("allow_write"):
            guidance += (
                "This is an isolated write task. Every write or patch target must stay inside this exact "
                "allow_write list: " + json.dumps(claimed["allow_write"], ensure_ascii=False) + ". "
                "Commands and Git history changes are unavailable. Never write through links or .git. "
            )
        if parallel.current.get():
            guidance = "Include task_id and lease_token from this response in EVERY tool call. " + guidance
        return {
            "has_task": True,
            **({"worktree": target, "repo_path": target} if target else {}),
            "task_id": claimed["task_id"],
            "project": claimed["project"],
            "title": claimed["title"],
            "prompt": claimed["prompt"],
            "lease_token": claimed["lease_token"],
            "acceptance": claimed["acceptance"],
            **({"allow_write": claimed["allow_write"]} if claimed.get("allow_write") else {}),
            "protocol_reminder": (
                guidance + "Execute this task with Gemini Connect MCP tools. When finished, call "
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
        cid, scope, _ = mcp.permissions.current_call()
        if project != scope.project:
            raise DelegationError("project_mismatch", "The report project does not match the grant.")
        return bus.report(
            task_id,
            lease_token,
            status,
            summary,
            bound_cid=cid,
            project=scope.project,
            changed_files=changed_files,
            commands=commands,
            tests=tests,
            evidence=evidence,
            blockers=blockers,
            questions=questions,
            risk_points=risk_points,
        )
