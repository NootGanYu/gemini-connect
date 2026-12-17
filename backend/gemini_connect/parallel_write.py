"""Isolated parallel writing: immutable baselines, per-task worktrees and temporary integration.

The module deliberately only uses local Git repositories.  It never contacts a
browser or a network service.  A parallel write group records one committed
baseline and gives every task its own detached worktree outside the source
checkout.  The source checkout's branch, index, working tree and untracked
files are only observed, never reused as a baseline.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import tempfile
import time
from pathlib import Path

from .project_registry import require_git

WRITE_TOOLS = frozenset(
    {"write_file", "apply_patch", "patch_project_files", "write_project_files"}
)
MAX_SCOPE_ENTRIES = 128
MAX_SCAN_ENTRIES = 20000
WORKTREE_DIR = ".gemini-connect-worktrees"
_EVIDENCE_LIMIT = 16000


class WriteBoundaryError(PermissionError):
    """A write target or a worktree escaped the task's declared boundary."""


def _git(root, *args, env=None, input=None, check=True, timeout=60):
    binary = require_git()
    base = {
        "PATH": os.environ.get("PATH", os.defpath),
        "LC_ALL": "C",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_TERMINAL_PROMPT": "0",
    }
    for key in ("HOME", "USER", "LOGNAME", "TMPDIR", "SYSTEMROOT", "TEMP", "TMP"):
        if os.environ.get(key):
            base[key] = os.environ[key]
    if env:
        base.update(env)
    options = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}
    result = subprocess.run(
        [binary, "--no-optional-locks", "-c", "core.fsmonitor=false",
         "-c", "core.hooksPath=" + ("NUL" if os.name == "nt" else "/dev/null"),
         "-c", "user.name=Gemini Bridge", "-c", "user.email=gemini-bridge@invalid",
         "-c", "commit.gpgsign=false", "-C", str(root), *args],
        env=base, input=input, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        timeout=timeout, **options,
    )
    if check and result.returncode:
        detail = os.fsdecode(result.stderr[-1200:]).strip()
        raise WriteBoundaryError(
            f"Git command failed ({' '.join(args[:2])}): {detail or result.returncode}"
        )
    return result


def _text(value):
    return os.fsdecode(value or b"").strip()


def _zlines(value):
    return [os.fsdecode(item) for item in (value or b"").split(b"\0") if item]


def _parts(value):
    if value in ("", "."):
        return ()
    return tuple(value.split("/"))


def _fold(parts):
    return tuple(part.casefold() for part in parts)


def _overlap(left, right):
    a, b = _fold(_parts(left)), _fold(_parts(right))
    return a == b or a[: len(b)] == b or b[: len(a)] == a


def _within(path, entry):
    target, parent = _parts(path), _parts(entry)
    return not parent or (len(target) >= len(parent) and target[: len(parent)] == parent)


def _lexical_relative(root, value):
    """Return a relative POSIX path without following links or resolving '..'."""
    raw = str(value)
    path = Path(raw)
    # The resolver passes a native absolute path back for the execution check.
    if "\x00" in raw or ("\\" in raw and not (os.name == "nt" and path.is_absolute())):
        raise WriteBoundaryError("Write paths must use portable relative names.")
    if path.is_absolute():
        try:
            relative = path.relative_to(root)
        except ValueError:
            raise WriteBoundaryError("Write path is outside the task worktree.") from None
    else:
        relative = path
    parts = relative.parts
    if any(part in ("", ".", "..") for part in parts):
        raise WriteBoundaryError("Write paths may not contain '.', '..' or empty components.")
    if any(part.casefold() == ".git" for part in parts):
        raise WriteBoundaryError("Git metadata is outside a write scope.")
    return "/".join(parts)


def normalize_scope(values):
    """Validate the shape of an explicit relative file/directory list."""
    if isinstance(values, (str, bytes)) or not isinstance(values, (list, tuple)) or not values:
        raise WriteBoundaryError("allow_write must be a non-empty list of explicit relative paths.")
    if len(values) > MAX_SCOPE_ENTRIES:
        raise WriteBoundaryError("allow_write contains too many entries.")
    result = []
    for raw in values:
        if not isinstance(raw, str):
            raise WriteBoundaryError("allow_write entries must be strings.")
        if not raw or raw != raw.strip() or any(ord(char) < 32 for char in raw):
            raise WriteBoundaryError("allow_write entries must not be empty, padded or contain control characters.")
        if "\x00" in raw:
            raise WriteBoundaryError("allow_write entries must not contain NUL characters.")
        if "\\" in raw:
            raise WriteBoundaryError("allow_write entries must use '/' separators.")
        if raw.startswith(("/", "~")) or raw.startswith("//"):
            raise WriteBoundaryError("allow_write entries must be relative to the task worktree.")
        if any(char in raw for char in "*?["):
            raise WriteBoundaryError("allow_write entries must be explicit paths, not glob patterns.")
        if raw.endswith("/"):
            raw = raw.rstrip("/")
            if not raw:
                raise WriteBoundaryError("allow_write entries must not be the filesystem root.")
        if raw == ".":
            normalized = "."
        else:
            parts = raw.split("/")
            if any(part in ("", ".", "..") for part in parts):
                raise WriteBoundaryError("allow_write entries may not contain '.', '..' or empty components.")
            if any(part.casefold() == ".git" for part in parts):
                raise WriteBoundaryError("Git metadata is outside a write scope.")
            if any(":" in part for part in parts):
                raise WriteBoundaryError("allow_write entries must not contain drive or alias separators.")
            normalized = "/".join(parts)
        result.append(normalized)
    for index, left in enumerate(result):
        for right in result[index + 1:]:
            if _overlap(left, right):
                raise WriteBoundaryError("allow_write entries overlap or nest.")
    return tuple(result)


def scope_from_json(value):
    if not value:
        return ()
    if isinstance(value, str):
        try:
            data = json.loads(value)
        except (TypeError, ValueError):
            raise WriteBoundaryError("Stored write scope is invalid.") from None
    else:
        data = value
    if not isinstance(data, list):
        raise WriteBoundaryError("Stored write scope is invalid.")
    return tuple(str(item) for item in data)


def scope_to_json(scope):
    return json.dumps(list(scope), ensure_ascii=False, separators=(",", ":"))


def _check_alias(directory, name):
    try:
        entries = list(os.scandir(directory))
    except FileNotFoundError:
        return
    except OSError as exc:
        raise WriteBoundaryError(f"Cannot inspect write scope: {exc}") from None
    for entry in entries:
        if entry.name.casefold() == name.casefold() and entry.name != name:
            raise WriteBoundaryError(
                f"Case-insensitive alias in write scope: {entry.name!r} vs {name!r}."
            )


def _scan_directory(directory, counter):
    try:
        entries = list(os.scandir(directory))
    except OSError as exc:
        raise WriteBoundaryError(f"Cannot inspect write scope: {exc}") from None
    seen = {}
    for entry in entries:
        key = entry.name.casefold()
        if key in seen and seen[key] != entry.name:
            raise WriteBoundaryError(
                f"Case-insensitive alias in write scope: {seen[key]!r} vs {entry.name!r}."
            )
        seen[key] = entry.name
    for entry in entries:
        if entry.name.casefold() == ".git":
            # Git metadata is never a project document.  Skip it while auditing
            # a directory scope such as ".".  Any direct scope entry naming
            # .git was already rejected during normalization.
            continue
        counter[0] += 1
        if counter[0] > MAX_SCAN_ENTRIES:
            raise WriteBoundaryError("Write scope is too large to audit safely.")
        try:
            info = entry.stat(follow_symlinks=False)
        except OSError as exc:
            raise WriteBoundaryError(f"Cannot inspect write scope: {exc}") from None
        if stat.S_ISLNK(info.st_mode):
            raise WriteBoundaryError("Symbolic links are not allowed in a write scope.")
        if stat.S_ISDIR(info.st_mode):
            _scan_directory(entry.path, counter)
        elif stat.S_ISREG(info.st_mode):
            if info.st_nlink > 1:
                raise WriteBoundaryError("Hard-linked files are not allowed in a write scope.")
        else:
            raise WriteBoundaryError("Special files are not allowed in a write scope.")


def audit_path(root, relative, *, scan_directory=True):
    """Reject aliases, links, hard links and .git components for one path."""
    root = Path(root)
    if relative in ("", "."):
        if scan_directory:
            _scan_directory(root, [0])
        return "."
    parts = relative.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise WriteBoundaryError("Write paths may not contain '.', '..' or empty components.")
    if any(part.casefold() == ".git" for part in parts):
        raise WriteBoundaryError("Git metadata is outside a write scope.")
    current = root
    for index, part in enumerate(parts):
        _check_alias(current, part)
        candidate = current / part
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            return relative
        except OSError as exc:
            raise WriteBoundaryError(f"Cannot inspect write path: {exc}") from None
        if stat.S_ISLNK(info.st_mode):
            raise WriteBoundaryError("Symbolic links are not allowed in a write scope.")
        last = index == len(parts) - 1
        if not last:
            if not stat.S_ISDIR(info.st_mode):
                raise WriteBoundaryError("A write path component is not a directory.")
        elif stat.S_ISDIR(info.st_mode):
            if scan_directory:
                _scan_directory(candidate, [0])
        elif stat.S_ISREG(info.st_mode):
            if info.st_nlink > 1:
                raise WriteBoundaryError("Hard-linked files are not allowed in a write scope.")
        else:
            raise WriteBoundaryError("Special files are not allowed in a write scope.")
        current = candidate
    return relative


def validate_scope(root, values):
    """Validate a scope against an actual checkout and return normalized entries."""
    normalized = normalize_scope(values)
    root = Path(root).resolve(strict=True)
    for entry in normalized:
        audit_path(root, entry)
    return normalized


def scope_contains(scope, relative):
    """Exact component-wise containment; case-only aliases were already rejected."""
    if any(part in ("", ".", "..") for part in _parts(relative)):
        return False
    return any(_within(relative, entry) for entry in scope)


def targets_in_scope(root, scope, targets):
    """Canonical targets must be inside root and inside the declared scope."""
    root = Path(root).resolve(strict=True)
    checked = []
    for value in targets:
        target = Path(value)
        if not target.is_absolute():
            raise WriteBoundaryError("Resolved write targets must be absolute.")
        try:
            relative = target.relative_to(root)
        except ValueError:
            raise WriteBoundaryError("Write target is outside the task worktree.") from None
        name = "/".join(relative.parts)
        if not name or not scope_contains(scope, name):
            raise WriteBoundaryError("Write target is outside the task's allow_write scope.")
        audit_path(root, name)
        checked.append(name)
    return checked


def validate_raw_targets(root, scope, values):
    """Validate caller supplied paths before path resolution can hide a link."""
    root = Path(root).resolve(strict=True)
    checked = []
    for value in values:
        name = _lexical_relative(root, value)
        if not scope_contains(scope, name):
            raise WriteBoundaryError("Write target is outside the task's allow_write scope.")
        audit_path(root, name)
        checked.append(name)
    return checked


def scope_overlaps(left, right):
    return any(_overlap(a, b) for a in left for b in right)


def _source_state(root):
    head = _text(_git(root, "rev-parse", "--verify", "HEAD").stdout)
    branch = _text(_git(root, "branch", "--show-current").stdout)
    status = _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all",
                  "--ignore-submodules=none").stdout
    return {"head": head, "branch": branch, "status": status}


def capture_base_head(root, explicit=None):
    """Resolve a committed immutable baseline, ignoring dirty/untracked content."""
    root = Path(root).expanduser().resolve(strict=True)
    top = _text(_git(root, "rev-parse", "--show-toplevel").stdout)
    if Path(top).resolve(strict=True) != root:
        raise WriteBoundaryError("A parallel write baseline must be a Git checkout root.")
    value = "HEAD" if explicit is None else explicit
    if not isinstance(value, str) or not value or value.startswith("-") or any(char.isspace() for char in value):
        raise WriteBoundaryError("base_head must name a committed revision.")
    if value != "HEAD" and not re.fullmatch(r"[0-9a-fA-F]{7,64}", value):
        raise WriteBoundaryError("base_head must be a commit hash or HEAD.")
    resolved = _text(_git(root, "rev-parse", "--verify", f"{value}^{{commit}}").stdout).lower()
    if not re.fullmatch(r"[0-9a-f]{40,64}", resolved):
        raise WriteBoundaryError("base_head did not resolve to a commit.")
    return resolved


def capture_source_head(root):
    """Record the source checkout's branch position when a group is created."""
    resolved = _text(_git(root, "rev-parse", "--verify", "HEAD^{commit}").stdout).lower()
    if not re.fullmatch(r"[0-9a-f]{40,64}", resolved):
        raise WriteBoundaryError("The source checkout has no committed HEAD.")
    return resolved


def _worktree_base(projects, state_dir, source_root):
    source_root = Path(source_root).resolve(strict=True)
    candidates = [
        Path(state_dir).expanduser().resolve().parent / WORKTREE_DIR,
        source_root.parent / WORKTREE_DIR,
    ]
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved.is_relative_to(source_root):
            continue
        try:
            projects.guard(str(resolved / "probe"))
        except (PermissionError, ValueError):
            continue
        return resolved
    raise WriteBoundaryError("Cannot place a task worktree outside the source repository.")


def create_detached_worktree(projects, state_dir, project, source_root, base_head, label):
    """Create one detached worktree outside the source checkout.

    The source checkout's dirty index and untracked files are captured before
    and after `git worktree add`; any change is treated as an unsafe mutation.
    """
    source_root = Path(source_root).expanduser().resolve(strict=True)
    if not source_root.is_dir():
        raise WriteBoundaryError("Source checkout is not available.")
    base = _worktree_base(projects, state_dir, source_root)
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", str(project))[:32]
    digest = hashlib.sha256(f"{label}\0{source_root}\0{base_head}\0{time.time_ns()}".encode()).hexdigest()[:24]
    path = base / f"{name}-{digest}"
    if path.exists():
        raise WriteBoundaryError("A task worktree path already exists.")
    before = _source_state(source_root)
    try:
        _git(source_root, "worktree", "add", "--detach", "--quiet", str(path), base_head)
        after = _source_state(source_root)
        if after != before:
            raise WriteBoundaryError("Creating a worktree changed the source checkout.")
        binding = projects.checkout_identity(project, str(path))
        return path, binding
    except BaseException:
        remove_worktree(source_root, path)
        raise


def remove_worktree(source_root, path):
    """Remove only a worktree this module created after a failed setup."""
    path = Path(path)
    try:
        _git(source_root, "worktree", "remove", "--force", str(path), check=False)
    except (OSError, subprocess.SubprocessError):
        pass
    shutil.rmtree(path, ignore_errors=True)


def _parse_name_status(data):
    tokens = [token for token in (data or b"").split(b"\0")]
    entries, index = [], 0
    while index < len(tokens):
        status = os.fsdecode(tokens[index])
        index += 1
        if not status:
            continue
        if status[:1] in ("R", "C"):
            if index + 1 >= len(tokens):
                break
            old, new = os.fsdecode(tokens[index]), os.fsdecode(tokens[index + 1])
            index += 2
            entries.append((status, old, new))
        else:
            if index >= len(tokens):
                break
            path = os.fsdecode(tokens[index])
            index += 1
            entries.append((status, None, path))
    return entries


def _kind(status):
    return {
        "A": "added",
        "M": "modified",
        "D": "deleted",
        "R": "renamed",
        "C": "copied",
        "T": "typechanged",
        "U": "unmerged",
    }.get(status[:1], "modified")


def _change_sets(worktree, base_head):
    final = _parse_name_status(
        _git(worktree, "diff", "--name-status", "-z", "-M", "--find-renames=50%",
             base_head, "--").stdout
    )
    staged = _parse_name_status(
        _git(worktree, "diff", "--cached", "--name-status", "-z", "-M",
             "--find-renames=50%", base_head, "--").stdout
    )
    unstaged = _parse_name_status(
        _git(worktree, "diff", "--name-status", "-z", "-M", "--find-renames=50%", "--").stdout
    )
    untracked = _zlines(_git(worktree, "ls-files", "--others", "--exclude-standard", "-z").stdout)
    ignored = _zlines(
        _git(worktree, "ls-files", "--others", "--ignored", "--exclude-standard", "-z").stdout
    )
    return final, staged, unstaged, untracked, ignored


def _paths(entries):
    result = set()
    for status, old, new in entries:
        if status[:1] in ("R", "C") and old:
            result.add(old)
        result.add(new)
    return result


def collect_changes(worktree, base_head):
    """Return the working tree's actual changes relative to base_head."""
    worktree = Path(worktree).resolve(strict=True)
    final, staged, unstaged, untracked, ignored = _change_sets(worktree, base_head)
    staged_paths, unstaged_paths = _paths(staged), _paths(unstaged)
    untracked_set, ignored_set = set(untracked), set(ignored)
    entries, seen = [], set()
    for status, old, new in final:
        key = (new, old or "")
        if key in seen:
            continue
        seen.add(key)
        item = {
            "path": new,
            "status": _kind(status),
            "code": status,
            "staged": new in staged_paths or (old in staged_paths if old else False),
            "unstaged": new in unstaged_paths or (old in unstaged_paths if old else False),
            "untracked": False,
            "ignored": False,
        }
        if old:
            item["old_path"] = old
        entries.append(item)
    for path in sorted(untracked_set | ignored_set):
        if path in seen:
            continue
        seen.add(path)
        entries.append({
            "path": path,
            "status": "untracked",
            "code": "?",
            "staged": False,
            "unstaged": False,
            "untracked": True,
            "ignored": path in ignored_set and path not in untracked_set,
        })
    entries.sort(key=lambda item: item["path"])
    return {
        "files": entries,
        "changed": bool(entries),
        "untracked": sorted(untracked_set),
        "ignored": sorted(ignored_set),
        "staged": sorted(staged_paths),
        "unstaged": sorted(unstaged_paths),
    }


def _record(bus, task_id):
    with bus.store.tx() as db:
        row = db.execute(
            "SELECT t.*, p.group_id, p.width FROM delegation_tasks t "
            "LEFT JOIN parallel_tasks p USING(task_id) "
            "WHERE t.instance=? AND t.task_id=?",
            (bus.instance, task_id),
        ).fetchone()
        if not row:
            raise WriteBoundaryError(f"Unknown delegated task {task_id!r}.")
        group = None
        if row["group_id"]:
            group = db.execute(
                "SELECT * FROM parallel_groups WHERE instance=? AND project=? AND group_id=?",
                (bus.instance, row["project"], row["group_id"]),
            ).fetchone()
        return dict(row), (dict(group) if group else None)


def group_record(bus, group_id, project=None):
    with bus.store.tx() as db:
        if project is None:
            rows = db.execute(
                "SELECT * FROM parallel_groups WHERE instance=? AND group_id=?",
                (bus.instance, group_id),
            ).fetchall()
        else:
            rows = db.execute(
                "SELECT * FROM parallel_groups WHERE instance=? AND project=? AND group_id=?",
                (bus.instance, project, group_id),
            ).fetchall()
    if len(rows) != 1:
        raise WriteBoundaryError("Unknown or ambiguous parallel write group.")
    return dict(rows[0])


def group_tasks(bus, group_id, project):
    with bus.store.tx() as db:
        rows = db.execute(
            "SELECT t.* FROM delegation_tasks t JOIN parallel_tasks p USING(task_id) "
            "WHERE t.instance=? AND t.project=? AND p.group_id=? "
            "ORDER BY t.created_at, t.task_id",
            (bus.instance, project, group_id),
        ).fetchall()
    return [dict(row) for row in rows]


def task_diff(bus, task_id):
    """Read and verify one write task's actual Git changes."""
    row, group = _record(bus, task_id)
    if not group or not row.get("allow_write"):
        raise WriteBoundaryError("Task is not part of a parallel write group.")
    scope = scope_from_json(row["allow_write"])
    binding = json.loads(row["checkout_binding"] or "{}")
    worktree = binding.get("worktree")
    result = {
        "task_id": task_id,
        "project": row["project"],
        "group_id": group["group_id"],
        "base_head": group["base_head"],
        "source_root": group["source_root"],
        "allow_write": list(scope),
        "worktree": worktree,
        "binding_ok": False,
        "head": None,
        "baseline_ok": False,
        "files": [],
        "violations": [],
        "ok": False,
        "reason": "",
    }
    try:
        current = bus.projects.checkout_identity(row["project"], worktree)
        result["binding_ok"] = current == binding
    except (OSError, ValueError, subprocess.SubprocessError):
        result["reason"] = "worktree_changed"
        return result
    if not result["binding_ok"]:
        result["reason"] = "worktree_changed"
        return result
    try:
        head = _text(_git(worktree, "rev-parse", "--verify", "HEAD").stdout).lower()
    except (OSError, subprocess.SubprocessError, WriteBoundaryError):
        result["reason"] = "worktree_unavailable"
        return result
    result["head"] = head
    result["baseline_ok"] = head == group["base_head"]
    try:
        changes = collect_changes(worktree, group["base_head"])
    except (OSError, ValueError, subprocess.SubprocessError, WriteBoundaryError) as exc:
        result["reason"] = "diff_unavailable"
        result["detail"] = str(exc)
        return result
    violations = []
    for item in changes["files"]:
        paths = [item["path"]]
        if item.get("old_path"):
            paths.append(item["old_path"])
        for path in paths:
            if not scope_contains(scope, path):
                violations.append({"path": path, "status": item["status"]})
                continue
            if item["status"] == "deleted":
                continue
            try:
                audit_path(worktree, path)
            except WriteBoundaryError as exc:
                violations.append({"path": path, "status": item["status"],
                                   "reason": str(exc)})
    result.update(changes)
    result["violations"] = violations
    if violations:
        result["reason"] = "scope_violation"
    elif not result["baseline_ok"]:
        result["reason"] = "baseline_drift"
    else:
        result["ok"] = True
    return result


def _normalize_report_path(worktree, value):
    """Normalize a reported path to a lexical worktree-relative POSIX path."""
    if not isinstance(value, str) or not value or "\x00" in value:
        return None
    text = value.replace("\\", "/")
    root = Path(worktree)
    path = Path(text)
    if path.is_absolute():
        try:
            path = path.relative_to(root)
        except ValueError:
            try:
                path = path.resolve().relative_to(root.resolve())
            except (OSError, ValueError):
                return None
    parts = []
    for part in path.parts:
        if part in ("", "."):
            continue
        if part == "..":
            return None
        parts.append(part)
    return "/".join(parts) if parts else None


def _reported_changed_paths(worktree, row):
    """Return (normalized paths, invalid entries) from a task report."""
    raw = row.get("result")
    if not raw:
        return set(), []
    try:
        payload = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
    except (TypeError, ValueError):
        return None, []
    if not isinstance(payload, dict):
        return None, []
    changed = payload.get("changed_files", [])
    if changed is None:
        changed = []
    if isinstance(changed, (str, bytes)) or not isinstance(changed, (list, tuple)):
        return None, []
    paths, invalid = set(), []
    for item in changed:
        normalized = _normalize_report_path(worktree, item)
        if normalized is None:
            invalid.append(item if isinstance(item, str) else repr(item))
        else:
            paths.add(normalized)
    return paths, invalid


def _actual_changed_paths(worktree, diff):
    """Collect every path touched by the task, including rename old paths."""
    paths = set()
    for item in diff.get("files", []):
        for key in ("path", "old_path"):
            value = item.get(key)
            if isinstance(value, str) and value:
                normalized = _normalize_report_path(worktree, value)
                paths.add(normalized if normalized is not None else value)
    return paths


def _snapshot(worktree, base_head):
    """Create a commit/tree snapshot in the task's object database without touching its index."""
    worktree = Path(worktree).resolve(strict=True)
    fd, index_path = tempfile.mkstemp(prefix="gemini-connect-index-", suffix=".idx")
    os.close(fd)
    try:
        env = {"GIT_INDEX_FILE": index_path}
        _git(worktree, "read-tree", base_head, env=env)
        _git(worktree, "add", "-A", "-f", "--", env=env)
        tree = _text(_git(worktree, "write-tree", env=env).stdout)
        commit = _text(_git(
            worktree, "commit-tree", tree, "-p", base_head,
            "-m", "parallel write snapshot", env=env,
        ).stdout)
        patch = _git(
            worktree, "diff", "--binary", "--full-index", "--no-color", base_head, commit, "--"
        ).stdout
        return {"commit": commit, "tree": tree, "patch": patch}
    finally:
        Path(index_path).unlink(missing_ok=True)


def run_tests(worktree, commands, *, timeout=300):
    if isinstance(commands, str):
        commands = [commands]
    results = []
    for command in commands or []:
        started = time.monotonic()
        shell = isinstance(command, str)
        try:
            if shell:
                completed = subprocess.run(
                    command, shell=True, cwd=str(worktree), stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout,
                    text=True, errors="replace",
                )
            else:
                completed = subprocess.run(
                    [str(item) for item in command], cwd=str(worktree), stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout,
                    text=True, errors="replace",
                )
            output = completed.stdout or ""
            results.append({
                "command": command,
                "passed": completed.returncode == 0,
                "exit_code": completed.returncode,
                "timed_out": False,
                "duration_ms": int((time.monotonic() - started) * 1000),
                "output_tail": output[-_EVIDENCE_LIMIT:],
            })
        except subprocess.TimeoutExpired as exc:
            output = exc.output or ""
            if isinstance(output, bytes):
                output = os.fsdecode(output)
            results.append({
                "command": command,
                "passed": False,
                "exit_code": None,
                "timed_out": True,
                "duration_ms": int((time.monotonic() - started) * 1000),
                "output_tail": output[-_EVIDENCE_LIMIT:],
            })
    return results


def _resolve_task_ids(bus, group, *, task_ids=None, request_ids=None):
    if task_ids is not None:
        ids = list(task_ids)
        for task_id in ids:
            row, _ = _record(bus, task_id)
            if row["project"] != group["project"] or row.get("group_id") != group["group_id"]:
                raise WriteBoundaryError("Task does not belong to the write group.")
        return ids
    if request_ids is not None:
        ids = []
        with bus.store.tx() as db:
            for request_id in request_ids:
                try:
                    row = db.execute(
                        "SELECT task_id, project FROM delegation_receipts WHERE request_id=?",
                        (request_id,),
                    ).fetchone()
                except sqlite3.Error:
                    raise WriteBoundaryError("Receipt storage is unavailable.") from None
                if not row or not row["task_id"] or row["project"] != group["project"]:
                    raise WriteBoundaryError("Receipt is not linked to a task in this group.")
                ids.append(row["task_id"])
        for task_id in ids:
            row, _ = _record(bus, task_id)
            if row.get("group_id") != group["group_id"]:
                raise WriteBoundaryError("Receipt is not linked to this write group.")
        return ids
    return [row["task_id"] for row in group_tasks(bus, group["group_id"], group["project"])]


def integrate(bus, group_id, *, project=None, task_ids=None, request_ids=None, tests=None,
              test_timeout=300):
    """Verify every task diff and trial-merge the group in a temporary worktree.

    The source branch, index and working tree are never changed.  On success the
    detached integration worktree is committed and its commit/tree are returned.
    On a conflict, failing combined test or baseline drift no commit is made and
    the task/integration worktrees are left in place as evidence.
    """
    group = group_record(bus, group_id, project)
    ids = _resolve_task_ids(bus, group, task_ids=task_ids, request_ids=request_ids)
    result = {
        "ok": False,
        "group_id": group["group_id"],
        "project": group["project"],
        "source_root": group["source_root"],
        "base_head": group["base_head"],
        "source_head": group.get("source_head") or group["base_head"],
        "tasks": [],
        "integration": None,
        "integration_worktree": None,
        "commit": None,
        "tree": None,
        "tests": [],
        "reason": "",
    }
    if not ids:
        result["reason"] = "empty_group"
        return result
    rows = []
    for task_id in ids:
        row, _ = _record(bus, task_id)
        rows.append(row)
    failed = [row["task_id"] for row in rows if row["status"] != "completed"
              or (json.loads(row["result"] or "{}").get("acceptance_passed") is False)]
    if failed:
        result["reason"] = "task_not_passed"
        result["failed_tasks"] = failed
        return result
    diffs = [task_diff(bus, task_id) for task_id in ids]
    result["tasks"] = diffs
    if any(not item["ok"] for item in diffs):
        failed_diff = next(item for item in diffs if not item["ok"])
        result["reason"] = "scope_violation" if any(
            item["violations"] for item in diffs
        ) else (failed_diff["reason"] or "task_diff_failed")
        return result
    mismatches = []
    for row, diff in zip(rows, diffs):
        worktree = diff.get("worktree") or ""
        actual = _actual_changed_paths(worktree, diff)
        reported, invalid = _reported_changed_paths(worktree, row)
        if reported is None or invalid or reported != actual:
            mismatches.append({
                "task_id": row["task_id"],
                "reported": sorted(reported) if reported is not None else None,
                "invalid": invalid,
                "actual": sorted(actual),
                "missing": sorted(actual - (reported or set())),
                "unexpected": sorted((reported or set()) - actual),
            })
    if mismatches:
        result["reason"] = "report_mismatch"
        result["report_mismatch"] = mismatches
        return result
    try:
        if _text(_git(group["source_root"], "rev-parse", "--verify",
                      f"{group['base_head']}^{{commit}}").stdout).lower() != group["base_head"]:
            result["reason"] = "baseline_drift"
            return result
        source_head = _text(_git(group["source_root"], "rev-parse", "--verify", "HEAD").stdout).lower()
        expected_source = group.get("source_head") or group["base_head"]
        if source_head != expected_source:
            result["baseline_head"] = source_head
            result["reason"] = "baseline_drift"
            return result
    except (OSError, subprocess.SubprocessError, WriteBoundaryError):
        result["reason"] = "baseline_drift"
        return result
    snapshots = []
    try:
        for task_id in ids:
            row, _ = _record(bus, task_id)
            binding = json.loads(row["checkout_binding"] or "{}")
            snapshot = _snapshot(binding["worktree"], group["base_head"])
            snapshot["task_id"] = task_id
            snapshots.append(snapshot)
    except (OSError, subprocess.SubprocessError, WriteBoundaryError) as exc:
        result["reason"] = "snapshot_failed"
        result["detail"] = str(exc)
        return result
    try:
        integration_path, _binding = create_detached_worktree(
            bus.projects, bus.state, group["project"], group["source_root"],
            group["base_head"], f"integration-{group['group_id']}",
        )
    except (OSError, subprocess.SubprocessError, ValueError, WriteBoundaryError) as exc:
        result["reason"] = "integration_worktree_failed"
        result["detail"] = str(exc)
        return result
    integration = {
        "worktree": str(integration_path),
        "base_head": group["base_head"],
        "commit": None,
        "tree": None,
        "status": "merging",
        "steps": [],
        "tests": [],
    }
    result["integration"] = integration
    result["integration_worktree"] = str(integration_path)
    for snapshot in snapshots:
        check = _git(integration_path, "apply", "--3way", "--index", "--whitespace=nowarn",
                     input=snapshot["patch"], check=False)
        step = {
            "task_id": snapshot["task_id"],
            "snapshot_commit": snapshot["commit"],
            "snapshot_tree": snapshot["tree"],
            "snapshot_patch_sha256": hashlib.sha256(snapshot["patch"]).hexdigest(),
            "status": "applied" if check.returncode == 0 else "conflict",
            "exit_code": check.returncode,
            "stderr": os.fsdecode(check.stderr[-_EVIDENCE_LIMIT:]),
        }
        integration["steps"].append(step)
        if check.returncode:
            integration["status"] = "conflict"
            result["reason"] = "merge_conflict"
            result["evidence"] = {
                "status": os.fsdecode(
                    _git(integration_path, "status", "--porcelain=v1", "-z",
                         check=False).stdout[: _EVIDENCE_LIMIT]
                ),
                "conflicts": os.fsdecode(
                    _git(integration_path, "diff", "--name-status", "--diff-filter=U",
                         check=False).stdout[: _EVIDENCE_LIMIT]
                ),
            }
            return result
    if tests:
        outcomes = run_tests(integration_path, tests, timeout=test_timeout)
        integration["tests"] = outcomes
        result["tests"] = outcomes
        if any(not item["passed"] for item in outcomes):
            integration["status"] = "tests_failed"
            result["reason"] = "tests_failed"
            return result
    integration["status"] = "integrated"
    # Every task patch was applied with --index.  Commit only those staged
    # changes; combined-test byproducts stay untracked and out of evidence.
    commit = _git(
        integration_path, "commit", "--no-verify", "-m",
        f"Parallel write integration {group['group_id']}",
        check=False,
    )
    if commit.returncode:
        integration["status"] = "commit_failed"
        result["reason"] = "integration_commit_failed"
        integration["stderr"] = os.fsdecode(commit.stderr[-_EVIDENCE_LIMIT:])
        return result
    integration["commit"] = _text(_git(integration_path, "rev-parse", "HEAD").stdout)
    integration["tree"] = _text(_git(integration_path, "rev-parse", "HEAD^{tree}").stdout)
    result["commit"] = integration["commit"]
    result["tree"] = integration["tree"]
    result["ok"] = True
    return result
