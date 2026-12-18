"""Owner-only Native Messaging v1 control plane."""

import http.client
import json
import sqlite3
import struct
import sys

from . import __version__
from .config import SECRET_URL_FILENAME, load_config, save_config
from .connector_store import SECRET_PREFIX, token_bindings
from .control_store import Problem, Store
from .i18n import save_ui_lang_pref, t, ui_language_payload
from .owner_auth import LOCAL_CONNECTION_ID, LOCAL_MCP_PATH
from .permission_scope import (
    PERMISSION_PRESETS,
    expand_permission_preset,
    infer_permission_preset,
    permission_presets_metadata,
)
from .settings import read_json, state_dir
from .skill_library import skill_control

from .workspace_admin import (
    WorkspaceError,
    native_add,
    native_remove,
    native_set_default,
    native_workspace_request,
)
from .path_reveal import RevealError, desktop_available, show_target

MAX_REQUEST = 8192
MAX_REPLY = 1024 * 1024 - 1


def health(directory):
    runtime = read_json(directory / "runtime.json", {})
    if not runtime:
        return None, {}
    connection = http.client.HTTPConnection("127.0.0.1", runtime["port"], timeout=1.25)
    try:
        connection.request("GET", "/healthz", headers={"X-Gemini-Connect-Check": runtime["nonce"]})
        reply = connection.getresponse()
        if (reply.status == 200 and reply.read(16) == b"ready\n"
            and reply.getheader("X-Gemini-Connect-Enforcement") == "v1"
            and reply.getheader("X-Gemini-Connect-Catalog") == runtime["origin"]):
            cfg = load_config(directory)
            mcp_path = runtime.get("mcpPath")
            remote_enabled = runtime.get("remoteEnabled")
            if remote_enabled is None:
                remote_enabled = bool(mcp_path) or bool(runtime.get("authMode")) or runtime["origin"].startswith("https://")
            auth_mode = runtime.get("authMode")
            if auth_mode is None:
                auth_mode = "oauth" if mcp_path in (None, "/mcp") else "secret-url"
            if mcp_path is None:
                mcp_path = "/mcp" if remote_enabled else ""
            has_config_file = (directory / "config.json").is_file()
            raw_local = runtime.get("localChannel")
            if isinstance(raw_local, dict):
                local_channel = {
                    "enabled": bool(raw_local.get("enabled", True)),
                    "path": raw_local.get("path") or LOCAL_MCP_PATH,
                    "url": raw_local.get("url") or f"http://127.0.0.1:{runtime['port']}{LOCAL_MCP_PATH}",
                    "connectionId": raw_local.get("connectionId") or LOCAL_CONNECTION_ID,
                    "approvalMode": (
                        cfg["local_cli_approval"]
                        if has_config_file
                        else (raw_local.get("approvalMode") or cfg["local_cli_approval"])
                    ),
                }
            else:
                local_channel = {
                    "enabled": True,
                    "path": LOCAL_MCP_PATH,
                    "url": f"http://127.0.0.1:{runtime['port']}{LOCAL_MCP_PATH}",
                    "connectionId": LOCAL_CONNECTION_ID,
                    "approvalMode": cfg["local_cli_approval"],
                }
            web_file_cards = cfg["web_file_cards"] if has_config_file else (
                runtime.get("webFileCards") or cfg["web_file_cards"]
            )
            endpoint = f"{runtime['origin']}{mcp_path}" if (remote_enabled and runtime["origin"] and mcp_path) else ""
            return runtime["origin"], {
                "port": runtime["port"],
                "version": __version__,
                "origin": runtime["origin"],
                "remoteEnabled": bool(remote_enabled),
                "authMode": auth_mode,
                "mcpPath": mcp_path,
                "mcpEndpoint": endpoint,
                "localChannel": local_channel,
                "webFileCards": web_file_cards,
                "autoContinue": cfg["auto_continue"],
                "autoContinueMax": cfg["auto_continue_max"],
            }
    except (OSError, http.client.HTTPException):
        pass
    finally:
        connection.close()
    return None, {}


def dashboard(directory, store, instance, service):
    projects, registry, plugins = [], "ready", []
    capabilities = {}
    catalog_data = {}
    try:
        data = (
            store.catalog(instance)
            if (store and instance)
            else read_json(directory / "projects.json", {"projects": {}, "default": None})
        )
        if isinstance(data, dict):
            catalog_data = data
        capabilities = dict(data.get("capabilities", {}), workspaceAdd=bool(data.get("workspaceEndpoint")),
                            workspaceRemove=bool(data.get("workspaceEndpoint")),
                            pathReveal=bool(data.get("revealSupported")) and desktop_available(),
                            fileCards=bool(data.get("fileCardsSupported")) and desktop_available()) if (store and instance) else {}
        plugins = data.get("plugins", []) if (store and instance) else []
        for name, p in list(data["projects"].items())[:64]:
            projects.append(
                {
                    "id": name,
                    "path": p["root"],
                    "tasks": list(p["tasks"])[:32],
                    "isDefault": name == data.get("default"),
                }
            )
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        projects, registry = [], "unavailable"
    capabilities["uiLanguage"] = True
    summary = store.dashboard(instance) if store else {
        "connections": [], "policies": [], "pendingCount": 0, "activeCalls": [], "lastToolCall": None,
    }
    if capabilities.get("command"):
        for row in summary["policies"]:
            row["policy"].setdefault("command", "ask")
            row["policy"].setdefault("commandAllowPrefixes", [])
    plugin_keys = [
        item["permissionKey"]
        for item in plugins
        if isinstance(item, dict) and item.get("permissionKey")
    ]
    if not (store and instance):
        plugin_keys = sorted({
            k
            for row in summary["policies"]
            for k in (row["policy"].get("plugins") or {})
            if isinstance(row["policy"], dict)
        })
    projects_by_id = catalog_data.get("projects", {}) if isinstance(catalog_data, dict) else {}
    commands_enabled = bool(capabilities.get("command")) or (
        not (store and instance) and any(
            isinstance(row["policy"], dict) and "command" in row["policy"]
            for row in summary["policies"]
        )
    )
    for row in summary["policies"]:
        proj_spec = projects_by_id.get(row["projectId"], {}) if isinstance(projects_by_id, dict) else {}
        proj_tasks = proj_spec.get("tasks", {}) if isinstance(proj_spec, dict) else {}
        row["preset"] = infer_permission_preset(
            row["policy"],
            tasks=proj_tasks,
            plugins=plugin_keys,
            commands=commands_enabled,
        )
    cfg = load_config(directory)
    has_config_file = (directory / "config.json").is_file()
    remote_enabled = (
        service["remoteEnabled"]
        if "remoteEnabled" in service
        else catalog_data["remoteEnabled"]
        if "remoteEnabled" in catalog_data
        else bool(cfg["remote_enabled"])
    )
    auth_mode = (
        service.get("authMode")
        or catalog_data.get("authMode")
        or cfg["remote_auth"]
    )
    if "mcpPath" in service:
        mcp_path = service["mcpPath"]
    elif "mcpPath" in catalog_data:
        mcp_path = catalog_data["mcpPath"]
    else:
        mcp_path = ""
    origin = service.get("origin") or (instance if instance else "")
    mcp_endpoint = (
        service.get("mcpEndpoint")
        if "mcpEndpoint" in service
        else (f"{origin}{mcp_path}" if (instance and remote_enabled and origin and mcp_path) else "")
    )
    web_file_cards = (
        cfg["web_file_cards"]
        if has_config_file
        else (service.get("webFileCards") or catalog_data.get("webFileCards") or cfg["web_file_cards"])
    )
    auto_continue = bool(cfg["auto_continue"])
    auto_continue_max = int(cfg["auto_continue_max"])
    raw_local = service.get("localChannel") or catalog_data.get("localChannel")
    if instance and isinstance(raw_local, dict):
        local_channel = {
            "enabled": bool(raw_local.get("enabled", True)),
            "path": raw_local.get("path") or LOCAL_MCP_PATH,
            "url": raw_local.get("url") or "",
            "connectionId": raw_local.get("connectionId") or LOCAL_CONNECTION_ID,
            "approvalMode": cfg["local_cli_approval"] if has_config_file else (
                raw_local.get("approvalMode") or cfg["local_cli_approval"]
            ),
        }
    else:
        local_channel = {
            "enabled": bool(instance),
            "path": LOCAL_MCP_PATH,
            "url": f"http://127.0.0.1:{service['port']}{LOCAL_MCP_PATH}" if (instance and service.get("port")) else "",
            "connectionId": LOCAL_CONNECTION_ID,
            "approvalMode": cfg["local_cli_approval"],
        }
    service_payload = {"state": "ready" if instance else "offline", **service}
    if instance:
        service_payload.setdefault("remoteEnabled", bool(remote_enabled))
        service_payload.setdefault("authMode", auth_mode)
        service_payload.setdefault("mcpPath", mcp_path)
        service_payload.setdefault("mcpEndpoint", mcp_endpoint)
        service_payload.setdefault("localChannel", local_channel)
        service_payload.setdefault("webFileCards", web_file_cards)
        service_payload.setdefault("autoContinue", auto_continue)
        service_payload.setdefault("autoContinueMax", auto_continue_max)
    connectors = _connector_summary(directory, origin)
    secret_ids = []
    if auth_mode == "secret-url":
        secret_ids = [b.cid for b in token_bindings(directory)]
        # 显式传入令牌的服务可没有本地令牌文件，通用连接以运行时登记为准。
        if not (directory / SECRET_URL_FILENAME).is_file() and any(
            c["id"] == "remote-secret" for c in summary["connections"]
        ):
            secret_ids.append("remote-secret")
    return {
        "service": service_payload,
        "secretConnectionIds": secret_ids,
        "sharedSecretAvailable": "remote-secret" in secret_ids,
        "remoteEnabled": bool(remote_enabled),
        "proxyMode": cfg["proxy_mode"],
        "authMode": auth_mode,
        "mcpPath": mcp_path,
        "mcpEndpoint": mcp_endpoint,
        "localChannel": local_channel,
        "webFileCards": web_file_cards,
        "autoContinue": auto_continue,
        "autoContinueMax": auto_continue_max,
        "connectors": connectors,
        "permissionPresets": permission_presets_metadata(directory=directory),
        "projects": projects,
        "registry": registry,
        "enforcement": "active" if store else "not_installed",
        "mode": "local",
        "plugins": plugins,
        "capabilities": capabilities,
        "uiLanguage": ui_language_payload(directory),
        "ownerNotes": store.list_notes(10) if store else [],
        **summary,
    }


def _connector_summary(directory, origin):
    """Project connectors for the console. Never includes tokens or full URLs."""
    from .connector_store import read_connector, read_connectors, redact_token

    result = []
    try:
        projects = read_connectors(directory)
    except (OSError, ValueError):
        return result
    from .connector_store import resolved_project_token

    for project in sorted(projects):
        record = read_connector(directory, project) or {}
        token = resolved_project_token(directory, project) or ""
        result.append(
            {
                "project": project,
                "name": record.get("name") or "",
                "connectionId": f"remote-secret:{project}",
                "urlRedacted": f"{origin}/mcp/{redact_token(token)}" if (origin and token) else "",
                "verifiedAt": record.get("verifiedAt") or 0,
                "lastVerify": record.get("lastVerify") or "",
                "originHint": record.get("originHint") or "",
            }
        )
    return result


def dispatch(request, directory=None):
    try:
        directory = directory if directory is not None else state_dir()
        if not isinstance(request, dict) or type(request.get("v")) is not int or request["v"] != 1:
            return error("version", t("native.version", directory=directory))
        fields = {
            "dashboard.get": set(),
            "skills.get": {"projectId", "connectionId"},
            "skills.enabled": {"projectId", "connectionId"},
            "skills.update": {"projectId", "connectionId", "revision", "change"},
            "projects.add": {"path"},
            "projects.remove": {"projectId"},
            "projects.setDefault": {"projectId"},
            "path.reveal": {"path"},
            "fileCards.resolve": {"fileRef"},
            "fileCards.reveal": {"fileRef"},
            "extension.heartbeat": set(),
            "policy.save": {"projectId", "policy", "revision"},
            "policy.applyPreset": {"projectId", "connectionId", "preset", "revision"},
            "connector.url": {"projectId"},
            "approvals.list": set(),
            "approvals.decide": {"id", "decision"},
            "activity.list": {"cursor"},
            "calls.stop": {"id"},
            "notes.enqueue": {"text"},
            "notes.cancel": {"id"},
            "prefs.setLanguage": {"lang"},
            "config.update": set(),
        }
        op = request.get("op")
        if not isinstance(op, str) or op not in fields:
            return error("unsupported", t("native.unsupported", directory=directory))
        if op == "path.reveal" and "projectId" in request:
            fields[op].add("projectId")
        if op in ("fileCards.resolve", "fileCards.reveal") and "chatPath" in request:
            fields[op].add("chatPath")
        if op == "projects.add":
            fields[op] |= set(request) & {"name", "makeDefault"}
        if op == "notes.enqueue":
            fields[op] |= set(request) & {"mode", "cid"}
        if op == "approvals.list" and "cursor" in request:
            fields[op] = {"cursor"}
        if op == "config.update":
            allowed_updates = set(request) & {
                "local_cli_approval", "web_file_cards", "auto_continue", "auto_continue_max",
            }
            if not allowed_updates:
                return error("invalid_request", t("native.invalid_fields", directory=directory))
            fields[op] = allowed_updates
        if request.keys() != fields[op] | {"v", "op"}:
            return error("invalid_request", t("native.invalid_fields", directory=directory))
        instance, service = health(directory)
        path = directory / "control.sqlite3"
        store = Store(path, note_instance=instance or "") if path.is_file() else None
        if store and (op in ("policy.save", "policy.applyPreset") or op.startswith("skills.")):
            target = request["policy"] if op == "policy.save" else request
            cid = target.get("connectionId") if isinstance(target, dict) else None
            managed_shared = cid == "remote-secret" and (directory / SECRET_URL_FILENAME).is_file()
            if managed_shared or (isinstance(cid, str) and cid.startswith(SECRET_PREFIX)):
                if not any(binding.cid == cid for binding in token_bindings(directory)):
                    return error("unknown_connection", t("approval.unknown_connection", directory=directory))
        if op == "dashboard.get":
            data = dashboard(directory, store, instance, service)
        elif op == "prefs.setLanguage":
            try:
                save_ui_lang_pref(directory, request["lang"])
            except ValueError as exc:
                return error("invalid_request", str(exc))
            data = {"uiLanguage": ui_language_payload(directory)}
        elif op == "config.update":
            patch = {
                k: request[k]
                for k in ("local_cli_approval", "web_file_cards", "auto_continue", "auto_continue_max")
                if k in request
            }
            try:
                saved_cfg = save_config(directory, patch)
            except ValueError as exc:
                return error("invalid_request", str(exc))
            data = {
                "localCliApproval": saved_cfg["local_cli_approval"],
                "webFileCards": saved_cfg["web_file_cards"],
                "autoContinue": saved_cfg["auto_continue"],
                "autoContinueMax": saved_cfg["auto_continue_max"],
            }
        elif not store:
            return error("unavailable", t("native.service_unavailable", directory=directory))
        elif op == "connector.url":
            from .connector_setup import ConnectorError, full_url

            try:
                url = full_url(directory, request["projectId"])
            except ConnectorError as exc:
                return error(exc.reason, exc.detail or exc.reason)
            data = {"projectId": request["projectId"], "url": url}
        elif op == "approvals.list":
            data = store.approvals(request.get("cursor"))
        elif op == "activity.list":
            data = store.activity(request["cursor"])
        elif not instance:
            return error("unavailable", t("native.service_unavailable", directory=directory))
        elif op.startswith("skills."):
            data = skill_control(store, instance, request)
        elif op == "notes.enqueue":
            data = {"note": store.enqueue_note(request["text"], cid=request.get("cid", "*"),
                                               mode=request.get("mode", "note"))}
        elif op == "notes.cancel":
            if not isinstance(request["id"], str):
                return error("invalid_request", t("native.note_id", directory=directory))
            data = {"note": store.cancel_note(request["id"])}
        elif op == "extension.heartbeat":
            catalog = store.catalog(instance)
            data = native_workspace_request(catalog, {"op": "extension.heartbeat"}, directory=directory)
        elif op in ("fileCards.resolve", "fileCards.reveal"):
            catalog = store.catalog(instance)
            if not catalog.get("fileCardsSupported"):
                return error("unavailable", t("workspace.update_helper", directory=directory))
            message = {"op": "fileCards.resolve", "fileRef": request["fileRef"]}
            target = native_workspace_request(catalog, message, directory=directory)
            data = show_target(target, directory=directory) if op == "fileCards.reveal" else target
        elif op == "path.reveal":
            catalog = store.catalog(instance)
            if not catalog.get("revealSupported"):
                return error("unavailable", t("workspace.update_helper", directory=directory))
            message = {"op": op, "path": request["path"], "projectId": request.get("projectId")}
            target = native_workspace_request(catalog, message, directory=directory)
            data = show_target(target, directory=directory)
        elif op == "projects.add":
            data = native_add(store.catalog(instance), request, directory=directory)
        elif op == "projects.remove":
            data = native_remove(store.catalog(instance), request, directory=directory)
        elif op == "projects.setDefault":
            data = native_set_default(store.catalog(instance), request, directory=directory)
        elif op == "policy.save":
            catalog = store.catalog(instance)
            plugin_keys = {item["permissionKey"] for item in catalog.get("plugins", [])}
            commands_enabled = bool(catalog.get("capabilities", {}).get("command"))
            data = store.save(
                request["projectId"], request["policy"], request["revision"], catalog["projects"],
                plugin_keys,
                commands=commands_enabled,
            )
            proj_tasks = catalog["projects"][request["projectId"]].get("tasks", {})
            data["preset"] = infer_permission_preset(
                data["policy"],
                tasks=proj_tasks,
                plugins=plugin_keys,
                commands=commands_enabled,
            )
        elif op == "policy.applyPreset":
            preset = request["preset"]
            if not isinstance(preset, str) or preset not in PERMISSION_PRESETS:
                return error("invalid_preset", t("approval.invalid_preset", directory=directory))
            catalog = store.catalog(instance)
            project_id = request["projectId"]
            if not isinstance(project_id, str) or project_id not in catalog["projects"]:
                return error("invalid_policy", t("approval.invalid_policy", directory=directory))
            plugin_keys = {item["permissionKey"] for item in catalog.get("plugins", [])}
            commands_enabled = bool(catalog.get("capabilities", {}).get("command"))
            proj_tasks = catalog["projects"][project_id].get("tasks", {})
            expanded = expand_permission_preset(
                preset,
                connection_id=request["connectionId"],
                tasks=proj_tasks,
                plugins=plugin_keys,
                commands=commands_enabled,
            )
            data = store.save(
                project_id,
                expanded,
                request["revision"],
                catalog["projects"],
                plugin_keys,
                commands=commands_enabled,
            )
            data["preset"] = preset
        elif op == "calls.stop":
            data = store.stop_call(instance, request["id"])
        else:
            data = store.decide(request["id"], request["decision"], instance=instance)
        return {"v": 1, "ok": True, "data": data}
    except (Problem, WorkspaceError, RevealError) as exc:
        return error(exc.code, str(exc))
    except (TypeError, ValueError, KeyError, RecursionError):
        return error("invalid_request", t("native.invalid_data", directory=directory))
    except (OSError, sqlite3.Error):
        return error("unavailable", t("native.control_unavailable", directory=directory))


def error(code, message):
    return {"v": 1, "ok": False, "error": {"code": code, "message": message}}


def send(out, reply):
    payload = json.dumps(reply, ensure_ascii=False).encode("utf-8")
    if len(payload) > MAX_REPLY:
        payload = json.dumps(error("too_large", t("native.too_large", directory=state_dir()))).encode()
    out.write(struct.pack("=I", len(payload)) + payload)
    out.flush()


def serve_frames(source, out):
    while header := source.read(4):
        if len(header) != 4:
            return
        length = struct.unpack("=I", header)[0]
        if not 0 < length <= MAX_REQUEST:
            send(out, error("bad_length", t("native.bad_length", directory=state_dir())))
            return
        message = source.read(length)
        if len(message) != length:
            return
        try:
            request = json.loads(message)
        except (ValueError, RecursionError):
            send(out, error("invalid_json", t("native.invalid_json", directory=state_dir())))
            continue
        send(out, dispatch(request))


def main():
    if sys.platform == "win32":
        import msvcrt
        import os
        for stream in (sys.stdin, sys.stdout):
            msvcrt.setmode(stream.fileno(), os.O_BINARY)
    serve_frames(sys.stdin.buffer, sys.stdout.buffer)


if __name__ == "__main__":
    main()
