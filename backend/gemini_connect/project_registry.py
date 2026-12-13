import contextvars
from contextlib import contextmanager
import json
import os
import subprocess
import shutil
from pathlib import Path

from .files import build_path_guard
from .platform_files import validate_windows_path

# Project-scoped connectors set this while handling a request. Kept here (not in
# permission_scope) so path resolution and tool execution honour the binding
# without a circular import.
bound_project: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "bridge_bound_project", default=None
)


def find_git() -> str | None:
    configured = os.environ.get("GEMINI_GIT_BIN")
    if configured:
        return shutil.which(configured)
    if os.name != "nt":
        for candidate in (Path.home() / "bin/git", Path("/usr/bin/git")):
            if candidate.is_file():
                return str(candidate)
    return shutil.which("git")


def require_git():
    binary = find_git()
    if binary is None:
        raise FileNotFoundError("Git is unavailable. Install Git or set GEMINI_GIT_BIN to its executable.")
    return binary


def git(checkout, *args):
    env = {"PATH": os.environ.get("PATH", os.defpath), "LC_ALL": "C", "GIT_OPTIONAL_LOCKS": "0",
           "GIT_TERMINAL_PROMPT": "0"}
    if os.name == "nt":
        from .windows_jobs import environment
        env = environment() | env
    kwargs = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}
    return subprocess.run(
        [require_git(), "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(checkout), *args],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, timeout=12, **kwargs,
    ).stdout


def git_has_head(path):
    try:
        git(path, "rev-parse", "--verify", "HEAD")
    except subprocess.CalledProcessError:
        return False
    return True


class Projects:
    """The owner registers trusted checkouts and task commands outside the shared root."""
    def __init__(self, config, root, bridge):
        self._snapshot = contextvars.ContextVar("project_registry_snapshot", default=None)
        self._config = json.loads(Path(config).read_text(encoding="utf-8"))
        self.guard, self.protected = build_path_guard(root, bridge)

    @property
    def config(self):
        return self._snapshot.get() or self._config

    @config.setter
    def config(self, value):
        self._config = value

    @contextmanager
    def snapshot(self):
        token = self._snapshot.set(self.config)
        try:
            yield
        finally:
            self._snapshot.reset(token)

    def worktree_records(self, main):
        """Keep stale Git records out of the access set and out of new registrations."""
        result, stale = {}, set()
        main = self.guard(str(main))
        if not find_git():
            return result, {main} if (main / ".git").is_file() else stale
        try:
            listing = git(main, "worktree", "list", "--porcelain", "-z")
        except (OSError, ValueError, subprocess.SubprocessError):
            # A broken registration remains reserved. It must not take down
            # listing or permission resolution for every other project.
            return {}, {main}
        registered = None
        for index, record in enumerate(listing.split(b"\x00\x00")):
            parts = record.split(b"\0")
            if not parts[0].startswith(b"worktree ") or b"bare" in parts:
                continue
            try:
                raw = Path(os.fsdecode(parts[0][9:]))
                path = self.guard(str(raw))
            except PermissionError:
                continue
            marker = path / ".git"
            if (any(p.startswith(b"prunable") for p in parts) or not path.is_dir() or raw.is_symlink()
                    or marker.is_symlink() or not (marker.is_dir() or marker.is_file())):
                stale.add(path)
                continue
            # Git may still list a moved checkout when a different repository
            # occupies its old path. Validate before granting any tool access.
            if path != main or marker.is_file() or index:
                try:
                    if registered is None:
                        registered = self._git_identity(main)
                    common, linked = registered if path == main else self._git_identity(path)
                    # The first porcelain record is the primary checkout (or bare
                    # repository). Every subsequent record needs its own backlink.
                    if common != registered[0] or linked != (index > 0):
                        raise ValueError("Mismatched Git worktree identity")
                except (OSError, ValueError, subprocess.SubprocessError):
                    stale.add(path)
                    continue
            ref = next((os.fsdecode(p[7:]).removeprefix("refs/heads/") for p in parts if p.startswith(b"branch ")), "(detached)")
            result[path] = ref
        if main not in result:
            return {}, {main}
        return result, stale

    def checkouts(self, main):
        return self.worktree_records(main)[0]

    @staticmethod
    def _git_identity(directory):
        if (directory / ".git").is_symlink():
            raise ValueError("Invalid worktree metadata")
        top, common, admin = git(directory, "rev-parse", "--path-format=absolute",
                                 "--show-toplevel", "--git-common-dir", "--absolute-git-dir").splitlines()
        if Path(os.fsdecode(top)).resolve(strict=True) != directory:
            raise ValueError("Expected a Git worktree root")
        admin = Path(os.fsdecode(admin)).resolve(strict=True)
        common = Path(os.fsdecode(common)).resolve(strict=True)
        if common != admin:
            link = admin / "gitdir"
            if link.is_symlink() or not link.is_file():
                raise ValueError("Invalid Git worktree backlink")
            with link.open("rb") as stream:
                backlink = stream.read(8193).rstrip(b"\r\n")
            if len(backlink) > 8192 or (admin / os.fsdecode(backlink)).resolve(strict=True) != directory / ".git":
                raise ValueError("Worktree metadata points elsewhere")
        return common, common != admin

    def select(self, project=None, worktree=None, *, checkouts=None):
        name = project or bound_project.get() or self.config["default"]
        spec = self.config["projects"].get(name)
        if not spec:
            raise ValueError(f"Unknown registered project {name!r}. Choose from {list(self.config['projects'])}.")
        main = self.guard(spec["root"])
        target = main if worktree is None else self.guard(worktree)
        if target != main:
            lookup = self.checkouts if checkouts is None else checkouts
            if target not in lookup(main):
                raise ValueError("Use the absolute path of an existing linked worktree of this project.")
        if not target.is_dir():
            raise FileNotFoundError(f"Checkout is not available: {target}")
        return name, spec, target

    def checkout_identity(self, project, worktree):
        """A task must not follow a moved link or a checkout recreated in place."""
        _, spec, target = self.select(project, str(worktree))
        main = self.guard(spec["root"])
        if target != Path(worktree):
            raise ValueError("Worktree path changed")
        marker = None
        if target != main:
            gitfile = (target / ".git").stat()
            if (target / ".git").is_file():
                marker = [gitfile.st_dev, gitfile.st_ino, gitfile.st_mtime_ns]
        root_info, info = main.stat(), target.stat()
        return dict(registeredRoot=str(main), registeredDirectory=[root_info.st_dev, root_info.st_ino],
                    worktree=str(target), directory=[info.st_dev, info.st_ino], marker=marker)

    def file_path(self, value):
        path = Path(value).expanduser()
        if not path.is_absolute():
            _, _, checkout = self.select()
            return self.path(checkout, path)
        return self.guard(str(path))

    def path(self, checkout, value):
        if os.name == "nt":
            validate_windows_path(value)
        rel = Path(value)
        if any(part.casefold() == ".git" for part in rel.parts):
            raise PermissionError("Git metadata is not a project document.")
        checkout_root = Path(checkout).resolve()
        p = self.guard(str(checkout_root / rel))
        if not p.is_relative_to(checkout_root) or any(part.casefold() == ".git" for part in p.relative_to(checkout_root).parts):
            raise PermissionError("Path must stay in the selected checkout, outside .git.")
        return p

    def describe(self, project=None, worktree=None):
        name, spec, path = self.select(project, worktree)
        if (path / ".git").exists() and find_git():
            head = git(path, "rev-parse", "--short", "HEAD").decode().strip() if git_has_head(path) else None
            branch = git(path, "branch", "--show-current").decode().strip() or "(detached)"
            entries = git(path, "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=normal")
            changes = [os.fsdecode(entry) for entry in entries.split(b"\0") if entry]
            trees = self.checkouts(self.guard(spec["root"]))
        else:
            head, branch, changes, trees = None, None, [], {}
        return {"project": name, "registered_projects": list(self.config["projects"]),
                "checkout": str(path), "default_checkout": spec["root"], "branch": branch, "head": head,
                "changes": changes[:80], "change_count": len(changes),
                "worktrees": [{"path": str(p), "branch": b} for p, b in list(trees.items())[:64]],
                "worktree_count": len(trees),
                "instructions": [str(self.path(path, p)) for p in spec["instructions"]],
                "tasks": {k: {"timeout_seconds": v["timeout"]} for k, v in spec["tasks"].items()},
                "path_rule": "read_lines/apply_patch use this checkout for relative paths. "
                             "Pass the same explicit worktree to each project tool; selection is not shared."}
