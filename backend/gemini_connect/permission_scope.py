"""Resolve validated MCP arguments against the owner's registry before touching tool data."""

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

from . import parallel, parallel_write
from .i18n import t
from .project_edit import Edit, PatchFile, batch_paths, batch_write_data, make_edit, plan_patches, read_text, unified
from .project_registry import bound_project, git
from .skill_library import SKILL_TOOLS

BATCH_EDIT_TOOLS = {"patch_project_files", "write_project_files"}
PROJECT_TOOLS = {
    "file_access_scope",
    "read_lines",
    "read_project_files",
    "apply_patch",
    "search_files",
    "inspect_audio",
    "delete_file",
    "run_task",
} | BATCH_EDIT_TOOLS | SKILL_TOOLS
FILES = {
    "list_directory": "read",
    "read_file": "read",
    "read_image": "read",
    "write_file": "write",
    "create_directory": "write",
    "create_upload_url": "write",
    "create_download_url": "read",
    "create_download_urls": "read",
}
POWER = {"shutdown_pc", "suspend_pc", "power_status", "cancel_power_request"}
DELEGATION_TOOLS = {"get_pending_task", "report_task_done"}

PERMISSION_PRESET_IDS = ("readonly", "standard", "full_trust")
_BASE_POLICY_KEYS = ("read", "write", "delete", "push", "power")
PERMISSION_PRESETS = {
    "readonly": {
        "read": "allow",
        "write": "deny",
        "delete": "deny",
        "push": "deny",
        "power": "deny",
        "command": "deny",
        "tasks": "deny",
        "plugins": "deny",
    },
    "standard": {
        "read": "allow",
        "write": "ask",
        "delete": "ask",
        "push": "ask",
        "power": "deny",
        "command": "ask",
        "tasks": "ask",
        "plugins": "ask",
    },
    "full_trust": {
        "read": "allow",
        "write": "allow",
        "delete": "allow",
        "push": "allow",
        "power": "allow",
        "command": "allow",
        "tasks": "allow",
        "plugins": "allow",
    },
}


def expand_permission_preset(
    preset_id: str,
    *,
    connection_id: str,
    tasks=(),
    plugins=(),
    commands: bool = True,
) -> dict:
    """Expand a beginner permission preset into a fine-grained policy dictionary."""
    if not isinstance(preset_id, str) or preset_id not in PERMISSION_PRESETS:
        raise ValueError(f"Unknown permission preset: {preset_id!r}. Choose from {PERMISSION_PRESET_IDS}.")
    if not isinstance(connection_id, str) or not connection_id.strip():
        raise ValueError("connection_id must be a non-empty string.")
    spec = PERMISSION_PRESETS[preset_id]
    policy = {
        "connectionId": connection_id,
        "read": spec["read"],
        "write": spec["write"],
        "delete": spec["delete"],
        "push": spec["push"],
        "power": spec["power"],
        "tasks": {name: spec["tasks"] for name in tasks},
        "plugins": {key: spec["plugins"] for key in plugins},
    }
    if commands:
        policy["command"] = spec["command"]
        policy["commandAllowPrefixes"] = []
    return policy


def infer_permission_preset(
    policy: dict | None,
    *,
    tasks=(),
    plugins=(),
    commands: bool = True,
) -> str:
    """Infer which beginner preset matches a fine-grained policy, or 'custom'."""
    if not isinstance(policy, dict) or not policy:
        return "custom"
    raw_tasks = policy.get("tasks") if isinstance(policy.get("tasks"), dict) else {}
    raw_plugins = policy.get("plugins") if isinstance(policy.get("plugins"), dict) else {}
    all_tasks = set(tasks) | set(raw_tasks.keys())
    all_plugins = set(plugins) | set(raw_plugins.keys())
    check_command = commands or ("command" in policy)
    prefixes = policy.get("commandAllowPrefixes")
    has_prefixes = isinstance(prefixes, list) and len(prefixes) > 0

    for preset_id in PERMISSION_PRESET_IDS:
        spec = PERMISSION_PRESETS[preset_id]
        if not all(policy.get(key) == spec[key] for key in _BASE_POLICY_KEYS):
            continue
        if check_command:
            cmd_mode = policy.get("command", "ask")
            if cmd_mode != spec["command"]:
                continue
            if spec["command"] != "allow" and has_prefixes:
                continue
        if any(raw_tasks.get(name, "deny") != spec["tasks"] for name in all_tasks):
            continue
        if any(raw_plugins.get(key, "deny") != spec["plugins"] for key in all_plugins):
            continue
        return preset_id
    return "custom"


def permission_presets_metadata(*, lang=None, directory=None) -> list[dict]:
    """Return localized preset metadata for Desktop Companion and Extension Side Panel."""
    return [
        {
            "id": preset_id,
            "label": t(f"preset.{preset_id}.label", lang=lang, directory=directory),
            "description": t(f"preset.{preset_id}.description", lang=lang, directory=directory),
            "rules": dict(PERMISSION_PRESETS[preset_id]),
        }
        for preset_id in PERMISSION_PRESET_IDS
    ]
# This text predates i18n and is part of the persisted approval recheck.
# Keep it fixed; editable display text lives in the locale catalog.
_LEGACY_IMPACT_DETAILS = {
    "patch_project_files": "批量修改 {count} 个文件",
    "write_project_files": "批量写入 {count} 个文件",
    "create_upload_url": "签发一次上传链接；允许覆盖={overwrite}，内容由上传方提供。",
    "create_download_url": "签发一次下载链接。",
    "create_download_urls": "为每个目标签发一次下载链接。",
    "write_file": "写入 {count} 个{encoding}字符，允许覆盖={overwrite}。",
    "shutdown_pc": "将在 60 秒倒计时结束时关闭整台电脑。",
    "suspend_pc": "将在 60 秒倒计时结束时挂起整台电脑。",
    "cancel_power_request": "取消本连接的电源倒计时。",
    "power_status": "查看本连接的电源请求和整机可用状态。",
}


@dataclass
class Scope:
    project: str
    permissions: tuple
    targets: list
    impact: str
    command_prefix: str | None = None
    window_identity: tuple[int, int, int, str] | None = None
    impact_key: str | None = field(default=None, compare=False)
    impact_args: dict = field(default_factory=dict, compare=False)
    # Audit correlation only; never part of policy resolution or approval equivalence.
    probe_context: list[str] | None = field(default=None, compare=False, repr=False)
    worktree_claim: list[str] | None = field(default=None, repr=False)

    def localized_impact(self, *, lang=None, directory=None):
        if self.impact_key is None:
            return self.impact
        args = self.impact_args
        if "overwrite" in args:
            key = "approval.impact.yes" if args["overwrite"] else "approval.impact.no"
            args = dict(args, overwrite=t(key, lang=lang, directory=directory))
        return t(self.impact_key, lang=lang, directory=directory, **args)[:1800]

    def summary(self, *, lang=None, directory=None):
        paths = ", ".join(self.targets)
        impact = self.localized_impact(lang=lang, directory=directory)
        return (f"{impact} · {paths}" if paths else impact)[:2000]

    def mode(self, policy):
        modes = [
            policy.get("tasks", {}).get(p[5:], "deny")
            if p.startswith("task:")
            else policy.get("plugins", {}).get(p[7:], "deny")
            if p.startswith("plugin:")
            else policy.get(p, "deny")
            for p in self.permissions
        ]
        if "command" in self.permissions:
            command_mode = policy.get("command", "ask")
            if (command_mode == "ask" and self.command_prefix is not None
                and self.command_prefix in policy.get("commandAllowPrefixes", [])):
                command_mode = "allow"
            modes[self.permissions.index("command")] = command_mode
        return "deny" if "deny" in modes else "ask" if "ask" in modes else "allow"


def file_stamp(path):
    try:
        s = path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    return [s.st_dev, s.st_ino, s.st_mode, s.st_size, s.st_mtime_ns, s.st_ctime_ns]


def tree_stamp(folder):
    h = hashlib.sha256()

    def fail(exc):
        raise exc

    for base, dirs, names in os.walk(folder, onerror=fail):
        if os.name == "nt":
            dirs[:] = [d for d in dirs if not (Path(base) / d).lstat().st_file_attributes & 0x400]
        dirs.sort()
        for name in sorted(dirs + names):
            p = Path(base) / name
            s = p.lstat()
            h.update(os.fsencode(p))
            h.update(str((s.st_ino, s.st_mode, s.st_size, s.st_mtime_ns, s.st_ctime_ns)).encode())
    return h.hexdigest()


def batch_edit_diff(action, args, paths, signature, *, lang=None, allow_hints=False):
    names = [item["path"] for item in args["files"]]
    parts = [t("approval.diff.file_list", lang=lang, names=", ".join(names)) + "\n"]
    if action == "patch_project_files":
        files = [PatchFile(**item) for item in args["files"]]
        for plan, name in zip(plan_patches(paths, files, args["dry_run"], include_hints=allow_hints), names):
            parts.append(unified(plan.before, plan.after, name))
    else:
        for path, item, (_, stamp) in zip(paths, args["files"], signature):
            try:
                batch_write_data(item["content"])
                if stamp is not None and not item["overwrite"]:
                    raise ValueError(t("approval.diff.overwrite_required", lang=lang))
                before = read_text(path)[1] if stamp is not None else ""
                parts.append(unified(before, item["content"], item["path"]))
            except (OSError, ValueError) as exc:
                parts.append(f"{item['path']}: {exc}\n")
    diff = "".join(parts)
    marker = "\n" + t("approval.diff.truncated", lang=lang)
    return diff if len(diff) <= 4800 else diff[:4800 - len(marker)] + marker


def preview(action, args, scope, *, lang=None, allow_hints=False):
    if scope.window_identity is not None:
        return list(scope.window_identity), None
    paths = [Path(p) for p in scope.targets]
    signature = [[str(p), file_stamp(p)] for p in paths]
    if action in SKILL_TOOLS:
        return signature, None
    if action in BATCH_EDIT_TOOLS:
        return signature, batch_edit_diff(action, args, paths, signature, lang=lang, allow_hints=allow_hints)
    for p, entry in zip(paths, signature):
        if p.is_dir() and action not in POWER and action != "run_command":
            entry.append(tree_stamp(p))
            if action.startswith("git_") and (p / ".git").is_file():
                for key in ("HEAD", "index", "config", "packed-refs", "refs"):
                    meta = Path(
                        os.fsdecode(
                            git(p, "rev-parse", "--path-format=absolute", "--git-path", key)
                        ).strip()
                    )
                    entry.append(tree_stamp(meta) if meta.is_dir() else file_stamp(meta))
    diff = None
    if action == "apply_patch":
        sha, before = read_text(paths[0])
        if sha != args["expected_sha256"]:
            if allow_hints:
                raise ValueError(t("approval.diff.stale_sha_current", lang=lang, sha256=sha))
            raise ValueError(t("approval.diff.stale_sha", lang=lang))
        diff = unified(
            before,
            make_edit(before, [Edit(**e) for e in args["edits"]], include_hints=allow_hints),
            str(paths[0]),
        )
    elif action == "write_file" and args["encoding"] == "utf8":
        if len(args["content"]) <= 96000 and (
            not paths[0].exists() or (paths[0].is_file() and paths[0].stat().st_size <= 96000)
        ):
            try:
                before = read_text(paths[0])[1] if paths[0].exists() else ""
                diff = unified(before, args["content"], str(paths[0]))
            except (UnicodeError, ValueError):
                pass
    if diff and len(diff) > 1800:
        marker = "\n" + t("approval.diff.truncated", lang=lang)
        diff = diff[:1800 - len(marker)] + marker
    return signature, diff


def scoped_git(a, checkout, projects, *, directory=None):
    args = a["args"]
    paths = [checkout]
    flags, names = args, []
    if "--" in args:
        split = args.index("--")
        flags, names = args[:split], args[split + 1 :]
        for name in names:
            if not name or name[0] == ":" or any(c in name for c in "*?[") or ".." in Path(name).parts:
                raise ValueError(t("approval.scope.explicit_git_paths", directory=directory))
            paths.append(projects.path(checkout, name))

    def ref(value):
        return (
            bool(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_./-]*(?:[~^][0-9]*)?", value))
            and ".." not in value
        )

    if "action" in a:
        action = a["action"]
        allowed = {
            "--short",
            "--branch",
            "--porcelain",
            "--porcelain=v1",
            "--stat",
            "--name-only",
            "--name-status",
            "--cached",
            "--staged",
            "--oneline",
            "--decorate",
            "--all",
            "--graph",
            "--abbrev-ref",
            "--show-toplevel",
            "--verify",
            "-n",
            "--no-patch",
        }
        if flags and (
            action in {"branches", "remotes", "tags", "stash_list"}
            or not all(x in allowed or re.fullmatch(r"-[1-9][0-9]{0,2}", x) or ref(x) for x in flags)
        ):
            raise PermissionError(t("approval.scope.git_inspection_args", directory=directory))
        return ("read",), paths

    sub = a["subcommand"]
    if sub in ("push", "fetch", "pull") and args == flags:
        # A remote name is owner configuration. Never interpret a caller-supplied URL or path as a remote.
        remotes = os.fsdecode(git(checkout, "remote")).splitlines()
        delete = sub == "push" and "--delete" in args
        parts = [x for x in args if x != "--delete"] if delete else args
        if parts and (parts[0] not in remotes or not re.fullmatch(r"[A-Za-z0-9_][\w.-]*", parts[0])):
            raise PermissionError(t("approval.scope.git_remote", directory=directory))
        if len(parts) > 2 or (len(parts) == 2 and not ref(parts[1])) or (delete and len(parts) != 2):
            raise PermissionError(t("approval.scope.git_remote_branch", directory=directory))
        if sub == "push":
            return (("push", "delete") if delete else ("push",)), paths
        return (("write", "delete") if sub == "pull" else ("write",)), paths
    if sub == "commit" and len(args) == 2 and args[0] == "-m":
        return ("write",), paths
    if sub in ("add", "rm", "restore") and not flags and names:
        return (("delete",) if sub == "rm" else ("write",)), paths
    if sub == "init" and not args:
        return ("write",), paths
    if sub in ("tag", "branch") and len(args) in (1, 2) and all(ref(x) for x in args):
        return ("write",), paths
    if sub in ("tag", "branch") and len(args) == 2 and args[0] in ("-d", "-D") and ref(args[1]):
        return ("delete",), paths
    if (
        sub in ("checkout", "switch", "merge", "rebase", "cherry-pick", "reset")
        and len(args) == 1
        and ref(args[0])
    ):
        return ("write", "delete"), paths
    raise PermissionError(t("approval.scope.git_unsupported", directory=directory))


class Resolver:
    def __init__(self, projects, store, plugin_tools):
        self.projects, self.store, self.plugin_tools = projects, store, plugin_tools

    def resolve_call(self, cid, action, args, bus):
        """Normalize before authorization so preview, execution and audit agree on the same paths."""
        claim = None
        implicit = False
        if bus and (action in FILES or action in ("git_read", "git_exec", "move_file")
                    or "worktree" in args):
            binding = bus.active_checkout(cid)
            if binding:
                checkout, claim = binding
                route = parallel.current.get()
                if route and action in parallel.WRITE:
                    # Check the caller supplied path before resolution can hide
                    # a link or normalise an alias into the declared scope.
                    raw = ([args["path"]] if action in ("write_file", "apply_patch")
                           else [item["path"] for item in args["files"]])
                    parallel_write.validate_raw_targets(checkout, route.write_scope(), raw)

                def anchored(value):
                    return str(self.projects.path(checkout, value))

                if "worktree" in args:
                    implicit = args["worktree"] is None
                    if not implicit and self.projects.guard(args["worktree"]) != checkout:
                        raise PermissionError("Use the delegated worktree returned by get_pending_task.")
                    args["worktree"] = str(checkout)
                elif action in ("git_read", "git_exec"):
                    implicit = not Path(args["repo_path"]).is_absolute()
                    if Path(anchored(args["repo_path"])) != checkout:
                        raise PermissionError("Use the delegated worktree as repo_path.")
                    args["repo_path"] = str(checkout)
                elif action == "create_download_urls":
                    args["paths"] = [anchored(path) for path in args["paths"]]
                elif action == "move_file":
                    for key in ("source", "destination"):
                        implicit |= not Path(args[key]).is_absolute()
                        args[key] = anchored(args[key])
                else:
                    implicit = not Path(args["path"]).is_absolute()
                    args["path"] = anchored(args["path"])
        scope = self.resolve(cid, action, args)
        # Other tabs can share this connection. Never silently redirect a write
        # or a command from the registered root into a linked checkout.
        if (implicit and scope.permissions != ("read",)
                and checkout != self.projects.guard(self.projects.config["projects"][scope.project]["root"])
                and not (parallel.current.get() and action in parallel.WRITE)):
            raise PermissionError("Specify the delegated worktree or an absolute path inside it for this operation.")
        scope.worktree_claim = claim
        return scope

    def project_roots(self, records):
        result = {}
        for project, spec in self.projects.config["projects"].items():
            root = self.projects.guard(spec["root"])
            trees, stale = {}, set()
            if root.is_dir() and (root / ".git").exists():
                trees, stale = records(root)
            result[project] = ({root, *trees}, stale)
        return result

    def owner(self, path, project_roots=None):
        if project_roots is None:
            project_roots = self.project_roots(self.projects.worktree_records)
        matches = set()
        for project, (roots, stale) in project_roots.items():
            # A stale worktree can itself be nested under an authorized root.
            if any(path.is_relative_to(p) for p in stale):
                raise PermissionError(t("workspace.worktree_stale", directory=self.store.directory))
            for checkout in roots:
                if path.is_relative_to(checkout):
                    self.projects.path(checkout, str(path))
                    matches.add(project)
                elif checkout.is_relative_to(path) and not any(path.is_relative_to(r) for r in roots):
                    raise PermissionError(t("approval.scope.contains_checkout", directory=self.store.directory))
        if len(matches) != 1:
            raise PermissionError(t("approval.scope.must_be_registered", directory=self.store.directory))
        return matches.pop()

    def handle(self, cid, kind, key):
        with self.store.tx() as db:
            row = db.execute(
                "SELECT * FROM handles WHERE id=? AND kind=? AND cid=?", (key, kind, cid)
            ).fetchone()
        if not row:
            raise PermissionError(t("approval.scope.unknown_handle", directory=self.store.directory))
        return row

    def _file_path_for(self, value, bound, records):
        """Resolve a file path, honouring a project-bound connector.

        Relative paths resolve inside the bound project instead of the global
        default; absolute paths must belong to the bound project.
        """
        path = Path(value).expanduser()
        if bound and path.is_absolute():
            resolved = self.projects.guard(str(path))
            if self.owner(resolved, self.project_roots(records)) != bound:
                raise PermissionError(t("approval.scope.project_bound", directory=self.store.directory))
            return resolved
        return self.projects.file_path(value)

    def resolve(self, cid, action, a):
        bound = bound_project.get()
        if action in self.plugin_tools:
            scope = self.plugin_tools[action].resolve(self, cid, action, a)
            if bound and scope.project != bound:
                raise PermissionError(t("approval.scope.project_bound", directory=self.store.directory))
            return scope
        # This cache belongs to one resolution. The execution recheck calls resolve again.
        records = cache(self.projects.worktree_records)

        def checkouts(root):
            return records(root)[0]

        project_roots = None
        project = None
        rights = ("read",)
        detail = ""
        impact_args = {}
        if bound and action in PROJECT_TOOLS | DELEGATION_TOOLS | POWER:
            explicit = a.get("project")
            if explicit and explicit != bound:
                raise PermissionError(t("approval.scope.project_bound", directory=self.store.directory))
            # Fill the binding so we never fall back to the global default project.
            a = {**a, "project": bound}
        if action in PROJECT_TOOLS:
            if a.get("project") and a["project"] not in self.projects.config["projects"]:
                raise PermissionError(t("approval.scope.unknown_project", directory=self.store.directory))
            project, spec, checkout = self.projects.select(
                a.get("project"), a.get("worktree"), checkouts=checkouts
            )
            if action in SKILL_TOOLS:
                # Skill paths are resolved by the scoped library only, never as workspace paths.
                paths = [checkout]
                if action != "list_skills":
                    detail = " ".join(a["name"][:64].split())
                    if action == "read_skill_resource":
                        detail += "/" + " ".join(a["path"][:1024].split())
                    impact_args = {"skill": detail}
            elif action in BATCH_EDIT_TOOLS:
                paths = batch_paths(self.projects, checkout, (item["path"] for item in a["files"]))
            elif action == "read_project_files":
                paths = [self.projects.path(checkout, item["path"]) for item in a["files"]]
            else:
                paths = [self.projects.path(checkout, a.get("path", a.get("under", ".")))]
            if action == "run_task":
                if a["task"] not in spec["tasks"]:
                    raise PermissionError(t("approval.scope.unknown_task", directory=self.store.directory))
                rights = ("task:" + a["task"],)
                detail = " ".join(spec["tasks"][a["task"]]["argv"])
                impact_args = {"command": detail}
            elif action in ("apply_patch", "patch_project_files"):
                rights = ("read",) if a["dry_run"] else ("read", "write")
                if action == "patch_project_files":
                    impact_args = {"count": len(paths)}
            elif action == "write_project_files":
                rights = ("write",)
                impact_args = {"count": len(paths)}
            elif action == "delete_file":
                rights = ("read",) if a["mode"] == "preview" else ("delete",)
                detail = a["mode"]
        elif action in FILES or action == "move_file":
            values = (
                a["paths"]
                if action == "create_download_urls"
                else ([a["source"], a["destination"]] if action == "move_file" else [a["path"]])
            )
            paths = [self._file_path_for(v, bound, records) for v in values]
            if bound:
                project = bound
            rights = ("write", "delete") if action == "move_file" else (FILES[action],)
            if action == "create_upload_url":
                impact_args = {"overwrite": a.get("overwrite", False)}
            elif action == "write_file":
                impact_args = {"count": len(a["content"]), "encoding": a["encoding"], "overwrite": a["overwrite"]}
        elif action in ("git_read", "git_exec"):
            checkout = self._file_path_for(a["repo_path"], bound, records)
            project_roots = self.project_roots(records)
            project = self.owner(checkout, project_roots)
            # Git may target a subdirectory or a nested repository inside the
            # project. `owner` already proved the path stays inside exactly one
            # registered project and rejected stale/replaced checkouts, so only
            # require the project itself to be available here.
            self.projects.select(project, checkouts=checkouts)
            rights, paths = scoped_git(a, checkout, self.projects, directory=self.store.directory)
            detail = json.dumps([a.get("action", a.get("subcommand")), *a["args"]], ensure_ascii=False)
            impact_args = {"args": detail}
        elif action in ("task_status", "cancel_task"):
            row = self.handle(cid, "task", a["job_id"])
            project, rights, paths = row["project"], (row["permission"],), [Path(row["target"])]
            detail = a["job_id"]
            impact_args = {"job_id": detail}
        elif action in POWER:
            project, _, checkout = self.projects.select(a.get("project"))
            paths, rights = [checkout], ("power",)
        elif action in DELEGATION_TOOLS:
            # These tools only read/write the delegation task bus, not project files.
            # Requiring the project's read grant keeps them usable without an extra
            # approval card while still enforcing the project boundary.
            if a.get("project") and a["project"] not in self.projects.config["projects"]:
                raise PermissionError(t("approval.scope.unknown_project", directory=self.store.directory))
            project, spec, checkout = self.projects.select(a.get("project"), checkouts=checkouts)
            paths = [checkout]
            rights = ("read",)
            detail = str(a.get("task_id", ""))
            impact_args = {"task": detail}
        else:
            raise PermissionError(t("approval.scope.no_grant", directory=self.store.directory))
        if bound and project != bound:
            raise PermissionError(t("approval.scope.project_bound", directory=self.store.directory))
        if project_roots is None:
            project_roots = self.project_roots(records)
        if action in _LEGACY_IMPACT_DETAILS:
            detail = _LEGACY_IMPACT_DETAILS[action].format(**impact_args)
        display_action = f"delete_file.{detail}" if action == "delete_file" else action
        return self.target_scope(
            project, rights, paths, action, detail, project_roots=project_roots,
            impact_key=f"approval.impact.{display_action}", impact_args=impact_args,
        )

    def target_scope(self, project, rights, paths, action, detail="", *, project_roots=None,
                     impact_key=None, impact_args=None):
        if project_roots is None:
            project_roots = self.project_roots(self.projects.worktree_records)
        owners = {self.owner(p, project_roots) for p in paths}
        if len(owners) != 1 or (project and project not in owners):
            raise PermissionError(t("approval.scope.same_project", directory=self.store.directory))
        return Scope(
            owners.pop(), rights, [str(p) for p in paths], (action + " " + detail).strip()[:1800],
            impact_key=impact_key, impact_args=impact_args or {},
        )
