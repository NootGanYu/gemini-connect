"""工作区初始化：只读客户端和仅在运行服务内执行的差异确认。"""
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from urllib.parse import urlsplit

from . import connector_store as connectors, native_host
from .config import SECRET_URL_FILENAME
from .control_store import MODES, Problem, Store
from .permission_scope import Scope, expand_permission_preset
from .settings import read_json
from .workspace_admin import NAME, WorkspaceError, native_workspace_request

_MODES = ("read", "write", "delete", "command", "push", "power")


def _result(root, project, *blockers):
    return dict(project=project or "", root=str(root), cid=connectors.project_connection_id(project) if project else "",
                effective=dict.fromkeys(_MODES, "deny"), revision=None, binding="", service="",
                blockers=list(blockers), changes=[])


def access(directory: Path, root: Path, project: str | None, required: str, *, authorize=False) -> dict:
    """检查运行服务的项目专属权限。authorize 只请求弹窗，不能代替本机确认。"""
    if required not in ("read", "write") or type(authorize) is not bool:
        return _result(root, project, "invalid_request")
    if project is not None and (not isinstance(project, str) or not NAME.fullmatch(project)):
        return _result(root, None, "invalid_name")
    try:
        instance, _ = native_host.health(directory)
        if not instance:
            return _result(root, project, "offline")
        with Store.readonly(directory / "control.sqlite3") as db:
            row = db.execute("SELECT data FROM catalogs WHERE instance=?", (instance,)).fetchone()
        if not row:
            return _result(root, project, "catalog_unavailable")
        message = dict(op="init.authorize" if authorize else "init.inspect", path=str(root.absolute()),
                       projectId=project, required=required)
        return native_workspace_request(json.loads(row[0]), message, directory=directory)
    except WorkspaceError as exc:
        result = _result(root, project, 'service_upgrade_required' if exc.code == 'invalid_request' else exc.code)
        if exc.reason:
            result.update(reason=exc.reason, hint=str(exc))
        return result
    except sqlite3.Error:
        return _result(root, project, "catalog_unavailable")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return _result(root, project, "service_unavailable")


def _digest(*parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


@dataclass
class _Plan:
    result: dict
    policy: dict | None = None
    roots: tuple = ()
    host: str = ""


def _binding(admin, project):
    # token_bindings 会跳过无效/重复记录；不能把这些记录当作可新建的空位。
    try:
        data = read_json(admin.directory / SECRET_URL_FILENAME, {})
    except (ValueError, OSError):
        raise WorkspaceError("binding_conflict", "Unreadable secret configuration") from None
    if not isinstance(data, dict) or not isinstance(data.get("projects", {}), dict):
        raise WorkspaceError("binding_conflict", "Invalid secret configuration")
    records = data.get("projects", {})
    legacy = data.get("project") == project
    matches = [b for b in admin.permissions.auth.secret_bindings() if b.project == project]
    if len(matches) != int(legacy) + int(project in records) or len(matches) > 1:
        raise WorkspaceError("binding_conflict", "Ambiguous project binding")
    if not matches:
        return ""
    token = matches[0].token
    occurrences = int(data.get("token") == token) + sum(
        isinstance(record, dict) and record.get("token") == token for record in records.values()
    )
    source = data if legacy else records[project]
    if occurrences != 1 or not isinstance(source, dict) or source.get("token") != token:
        raise WorkspaceError("binding_conflict", "Ambiguous project token")
    return _digest("project-binding", project, token)


def _modes(project, policy):
    return {key: Scope(project, (key,), [], "").mode(policy) for key in _MODES}


def inspect_workspace(admin, request):
    explicit = request.get("projectId")
    if explicit is not None and (not isinstance(explicit, str) or not NAME.fullmatch(explicit)):
        raise WorkspaceError("invalid_name", "Invalid project id")
    root, project, roots = admin.resolve_workspace(request["path"], explicit or "", strict=True)
    result = _result(root, project)
    permissions = admin.permissions
    if not permissions:
        return _Plan(dict(result, blockers=["service_unavailable"]))
    config = admin.projects.config
    result["registeredRoot"] = config["projects"].get(project, {}).get("root", str(root))
    result["worktree"] = str(root)
    if read_json(admin.registry, None) != config:
        return _Plan(dict(result, blockers=["project_conflict"]))
    auth = permissions.auth
    origin = urlsplit(admin.instance)
    result["service"] = _digest(admin.instance, admin.remote_config)
    if not admin.remote_config["remoteEnabled"]:
        return _Plan(dict(result, blockers=["remote_disabled"]))
    if admin.remote_config["authMode"] != "secret-url" or not auth.secret_bindings:
        return _Plan(dict(result, blockers=["unsupported_auth"]))
    if (origin.scheme != "https" or not origin.hostname or origin.hostname.endswith("trycloudflare.com")
            or origin.username is not None or origin.path or origin.query or origin.fragment):
        return _Plan(dict(result, blockers=["unstable_origin"]))

    cid = result["cid"]
    binding = result["binding"] = _binding(admin, project)
    with Store.readonly(admin.store.path) as db:
        db.execute("BEGIN")
        linked = db.execute("SELECT 1 FROM current_links WHERE instance=? AND cid=?", (admin.instance, cid)).fetchone()
        revision, policy = admin.store.policy_record(db, cid, project)
    result["revision"] = revision
    registered = project in config["projects"]
    if not registered and (binding or revision is not None):
        return _Plan(dict(result, blockers=["project_conflict"]))
    if binding and (not linked or cid not in permissions.links or cid not in auth.connections()):
        return _Plan(dict(result, blockers=["identity_not_loaded"]))
    if not binding and (revision is not None or connectors.read_connector(admin.directory, project)):
        return _Plan(dict(result, blockers=["binding_revoked"]))
    if revision is not None and (not isinstance(policy, dict) or policy.get("connectionId") != cid
                                 or any(policy.get(k, "deny") not in MODES for k in _MODES)):
        return _Plan(dict(result, blockers=["policy_conflict"]))
    if binding:
        result["effective"] = _modes(project, policy)
    modes = result["effective"]
    write = request["required"] == "write"
    if revision and modes["read"] == "allow" and (not write or modes["write"] != "deny"):
        return _Plan(result)

    changes = result["changes"]
    if not registered:
        changes.append("register_project")
        if config["default"] is None:
            changes.append("first_default")
    if not binding:
        changes.append("create_binding")
    if revision == 0:
        changes.append("replace_inherited_policy")
    if revision:
        proposed = dict(policy, read="allow")
        if write and modes["write"] == "deny":
            proposed["write"] = "ask"
    else:
        proposed = expand_permission_preset("readonly", connection_id=cid)
        if write:
            proposed["write"] = "ask"
    changes.append("save_policy")
    result["blockers"] = ["authorization_required"]
    # 同路径目录替换、工作树增减也使先前的确认失效。
    stamps = []
    for path in sorted(roots):
        stat = path.stat()
        stamps.append((str(path), stat.st_dev, stat.st_ino))
    return _Plan(result, proposed, tuple(stamps), origin.netloc)


_DIALOG = '''on run argv
    try
        set answer to display dialog (item 1 of argv) with title "Gemini Connect · 工作区授权" buttons {"取消", "确认授权"} default button "取消" cancel button "取消" giving up after 90
        if gave up of answer then return "cancelled"
        if button returned of answer is "确认授权" then return "approved"
    on error number -128
        return "cancelled"
    end try
    return "cancelled"
end run'''


def confirm(plan):
    if sys.platform != "darwin":
        return "needs_human"
    result = plan.result
    changes = result["changes"]
    labels = {"register_project": "登记工作区", "first_default": "设为首个默认项目",
              "create_binding": "创建专属令牌", "replace_inherited_policy": "丢弃未经确认的继承权限",
              "save_policy": "保存专属策略"}
    registered = result.get("registeredRoot", result["root"])
    paths = [registered, *(p for p, *_ in plan.roots if p != registered)]
    if not all(p.isprintable() for p in [*paths, plan.host]):
        return "needs_human"
    target = _modes(result["project"], plan.policy)
    lines = [f"登记根目录为 {paths[0]}",
             *(f"本次工作树为 {p}" if p == result["root"] else f"关联工作树为 {p}" for p in paths[1:]),
             f"远程入口：{plan.host}；专属身份：{result['cid']}",
             "、".join(labels[key] for key in changes) + "。在线生效，不重启、不切换已有默认项目。",
             "权限（当前 → 授权后；ask 需逐次审批）："]
    lines.extend(f"{key}: {result['effective'][key]} → {target[key]}" for key in _MODES)
    lines.append("其他已有显式权限不变；新策略不开放任务或插件。读取授权覆盖项目文件，不限探针。")
    lines.append("允许向 Gemini Web 登记或复用专属连接器，在项目内创建、验收并清理随机探针。验证中会发送项目标识、任务元数据、工作树路径、探针文件名、测试指令及随机内容，不含业务内容。")
    message = "\n".join(lines)
    if len(message) > 1200:
        return "needs_human"
    try:
        run = subprocess.run(["/usr/bin/osascript", "-e", _DIALOG, message], capture_output=True,
                             encoding="utf-8", timeout=95, check=True)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return "needs_human"
    return run.stdout.strip() if run.stdout.strip() in ("approved", "cancelled") else "needs_human"


def apply_confirmed(admin, request, confirmed):
    current = inspect_workspace(admin, request)
    result = current.result
    if current != confirmed:
        result["blockers"].append("confirmation_changed")
        return result
    project = result["project"]
    if "register_project" in result["changes"]:
        admin.add(result["root"], project)
    binding = result["binding"]
    if not binding:
        token = connectors.ensure_project_token(admin.directory, project)
        binding = _digest("project-binding", project, token)
        admin.permissions.sync_links()
    if _binding(admin, project) != binding:
        return dict(result, blockers=["binding_conflict"])
    plugin_keys = {p["permissionKey"] for p in admin.permissions.plugins.metadata}
    try:
        admin.store.save(project, current.policy, result["revision"] or 0, admin.projects.config["projects"],
                         plugin_keys, commands=True)
    except Problem as exc:
        return dict(inspect_workspace(admin, request).result, blockers=[exc.code])
    updated = inspect_workspace(admin, request).result
    if updated["binding"] != binding:
        updated["blockers"].append("binding_conflict")
    return updated
