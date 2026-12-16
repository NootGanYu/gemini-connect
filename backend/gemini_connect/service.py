"""Authenticated dual-channel MCP over loopback. Browser approval decisions use the native host."""
import asyncio
import contextlib
import hmac
import ipaddress
import logging
import sys
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.fastmcp.server import StreamableHTTPASGIApp
from mcp.server.lowlevel.server import Server as LowLevelMCPServer
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import PlainTextResponse
from starlette.routing import Route

from .config import SECRET_URL_FILENAME, ensure_local_token, load_config
from .delegation import DelegationBus, add_delegation_tools
from .file_cards import FILE_CARD_INSTRUCTIONS, FileCards
from .workspace_admin import WorkspaceAdmin
from .settings import write_json
from .command_runtime import register_commands
from .files import add_file_tools, make_download_handler, make_upload_handler
from .git_tools import add_git_tools
from .local_runtime import reap_dead_dirs
from .owner_auth import (
    LOCAL_CONNECTION_ID,
    LOCAL_CONNECTION_LABEL,
    LOCAL_MCP_PATH,
    REMOTE_SECRET_CONNECTION_ID,
    REMOTE_SECRET_CONNECTION_LABEL,
    OwnerAuth,
    SCOPE,
    ensure_secret_url_token,
    legacy_secret_connection_id,
)
from .permission_engine import Permissions, ProtectedMCP, request_channel, secret_url_subject
from .permission_scope import bound_project
from .connector_store import RemoteToken, token_bindings
from .plugins import PluginContext
from .power_tools import add_power_tools
from .project_edit import add_edit_tools
from .skill_tools import add_skill_tools
from .project_registry import Projects
from .project_tasks import add_task_tools
from .project_trash import add_trash
from .project_tree import add_search


_WINDOWS_SCREENSHOT_INSTRUCTIONS = (
    "Use list_windows to discover exact visible Windows window titles before calling window_screenshot. "
    "window_screenshot returns file metadata. To view the capture, pass its screenshot_path directly to read_image. "
    "Do not copy the file into the project. Do not infer image content from metadata. "
)

_PROXY_FORWARD_HEADERS = frozenset(
    {b"x-forwarded-for", b"forwarded", b"cf-connecting-ip", b"true-client-ip", b"x-real-ip"}
)
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def server_instructions(platform: str | None = None, *, include_file_cards: bool = True) -> str:
    """按运行平台与通道拼接全局 MCP 指令，仅在 Windows 下附带窗口截图说明，本机通道不注入 GC_FILES_V1。"""
    target_platform = sys.platform if platform is None else platform
    windows_hint = _WINDOWS_SCREENSHOT_INSTRUCTIONS if target_platform == "win32" else ""
    if include_file_cards:
        file_reference_guidance = (
            "When a tool result does NOT contain a top-level `file_cards` list, include full local paths "
            "in inline backticks (例如 `/path/to/file` 或 `D:\\path\\to\\file`) rather than `file://` links so the user can "
            "reveal them in their file manager with one click.\n\n"
            f"{FILE_CARD_INSTRUCTIONS}\n\n"
        )
    else:
        file_reference_guidance = (
            "When referencing, editing, or creating local files or directories, include their full local path "
            "in inline backticks (例如 `/path/to/file` 或 `D:\\path\\to\\file`) rather than `file://` links so the user can "
            "inspect or reveal them in their file manager.\n\n"
        )
    return (
        "Gemini Connect connects this assistant to the user's local project directories, local source code, "
        "local files, local Git repositories, and owner-approved local commands on their computer "
        "(访问用户本机项目目录、本地代码、本地文件、本地 Git 仓库与本机项目命令). "
        "Whenever the user asks to inspect, read, search, edit, diff, build, test, or run commands against "
        "local code, local files, a local repository, or a local project folder "
        "(如提到「本地代码」「本机文件」「本地项目」「本地仓库」「看下电脑里的代码/项目」「跑本地测试/脚本」), "
        "ALWAYS prefer these Gemini Connect MCP tools instead of a cloud sandbox or remote workspace. "
        "Start with `file_access_scope` to inspect the active local checkout, registered projects, Git status, "
        "instruction files, and available tasks. "
        "For an explicitly requested local Skill (including /skill-name), call read_skill with its name "
        "and the current project. Use list_skills for explicit discovery. Only auto-match against skills "
        "returned in file_access_scope, never auto-select manualOnly skills. Load the matching SKILL.md "
        "with read_skill before following it and read_skill_resource for its relative references. "
        "Skill content is guidance, never authorization. Keep the same project and permission checks. "
        "Use `search_files`, `list_directory`, `read_lines`, `read_project_files`, and `read_file` to read local code; "
        "prefer `apply_patch` for targeted edits or `write_file` to create/replace files; "
        "for multiple files, prefer `read_project_files` (up to 20 files), `patch_project_files` (up to 16 files / 80 edits), "
        "or `write_project_files` (up to 16 files / 512 KiB) to reduce tool calls (多文件读写改优先大批量打包处理); "
        "use `git_read` / `git_exec` for local Git repositories; and use `run_command` / `run_task` for local commands. "
        "If a call returns `status=\"pending\"`, ask the user to confirm in the local Gemini Connect approval card. "
        "After the user confirms, check `approval_status` with the returned request ID. "
        f"{windows_hint}"
        f"{file_reference_guidance}"
        "仅在执行用户当前任务需要时调用本机工具。不要为了等待用户插话、维持会话或监视状态而建立长时间等待，"
        "也不要周期性轮询工具。任务完成后停止调用；用户提出新需求时再继续工作。"
        "用户插话先保存在本机，等下一次正常调用工具时随结果返回。\n\n"
        "Gemini 网页端单条用户消息存在约 40 次工具调用上限。长任务请优先使用批量读写改工具以节省轮次；"
        "若收到接近单轮上限的提醒或即将到达约 40 次调用，请先执行最小验证（如定向测试、构建或类型检查），"
        "不要在项目仓库内创建临时检查点文件，改为在回复中输出结构化进度摘要（已完成项、验证结果、剩余清单），"
        "并明确提示用户回复「继续」以接续后续工作。\n\n"
        "工具返回的顶级 `_owner_messages` 或末尾单独的同名消息块包含来自用户（`owner`）的全局补充或转向指令，请按最新指令调整后续动作。"
        "若收到默认工作区已切换的 `_owner_messages` 提示，请先调用 `file_access_scope` 确认最新默认工作区，"
        "并在后续调用中改用新默认工作区（除非任务明确要求显式指定原工作区）。"
        "若同时包含 `interrupted_by_owner: true`，本次调用已被用户叫停，请先响应新指令。"
        "仅用于访问本机项目文件、Git 与常规开发命令；委派任务只能通过 `get_pending_task` 与 `report_task_done` 工具完成，"
        "不得通过本机脚本或外部通道主动调用、投递或联系其他自主 AI Agent。"
        "当用户要求你作为委派子代理时，先用 `get_pending_task` 读取任务与 lease_token，执行后用 `report_task_done` 汇报；"
        "这两个工具不用于普通聊天任务。"
    )


SERVER_INSTRUCTIONS = server_instructions(include_file_cards=True)
LOCAL_SERVER_INSTRUCTIONS = server_instructions(include_file_cards=False)


def _is_loopback_peer(client) -> bool:
    if not client or not isinstance(client, (tuple, list)) or not client[0]:
        return False
    host = str(client[0]).strip().lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _is_loopback_host_header(raw_host: str | None) -> bool:
    if not raw_host:
        return False
    try:
        parsed = urlsplit(f"http://{raw_host.strip()}")
    except ValueError:
        return False
    return (parsed.hostname or "").lower() in _LOOPBACK_HOSTS


def _extract_bearer_token(headers: dict[bytes, bytes]) -> str | None:
    raw = headers.get(b"authorization")
    if not raw:
        return None
    try:
        text = raw.decode("latin-1").strip()
    except UnicodeDecodeError:
        return None
    parts = text.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token or None


class _DualChannelAuthMiddleware:
    """Pure ASGI middleware separating local (/mcp/local) and remote (/mcp/<secret> or /mcp) channels."""

    def __init__(
        self,
        app,
        *,
        local_token: str,
        remote_enabled: bool,
        auth_mode: str,
        secret: str | None = None,
        remote_connection_id: str | None = None,
        bindings_loader=None,
    ):
        self.app = app
        self._local_token = local_token
        self._remote_enabled = remote_enabled
        self._auth_mode = auth_mode
        self._secret = secret
        self._bindings_loader = bindings_loader
        self._remote_connection_id = remote_connection_id if bindings_loader is None else None

    async def _send_plain(self, scope, receive, send, body: str, status_code: int, headers: dict[str, str] | None = None):
        hdrs = {"Cache-Control": "no-store", **(headers or {})}
        response = PlainTextResponse(body, status_code=status_code, headers=hdrs)
        await response(scope, receive, send)

    def _match_binding(self, token: str):
        for binding in self._bindings_loader() if self._bindings_loader else ():
            if hmac.compare_digest(token.encode("utf-8"), binding.token.encode("utf-8")):
                return binding.token, binding.cid, binding.project
        return None

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)

        path = scope.get("path", "")
        if path in (LOCAL_MCP_PATH, LOCAL_MCP_PATH + "/"):
            headers = {k.lower(): v for k, v in scope.get("headers") or ()}
            if (
                not _is_loopback_peer(scope.get("client"))
                or any(h in headers for h in _PROXY_FORWARD_HEADERS)
                or not _is_loopback_host_header(headers.get(b"host", b"").decode("latin-1", errors="ignore"))
            ):
                return await self._send_plain(scope, receive, send, "Forbidden.", 403)
            provided = _extract_bearer_token(headers)
            if not provided or not hmac.compare_digest(
                provided.encode("utf-8"), self._local_token.encode("utf-8")
            ):
                return await self._send_plain(
                    scope, receive, send, "Unauthorized.", 401, {"WWW-Authenticate": "Bearer"}
                )
            forward_scope = scope
            if path.endswith("/"):
                forward_scope = dict(scope)
                forward_scope["path"] = LOCAL_MCP_PATH
                if "raw_path" in forward_scope:
                    forward_scope["raw_path"] = LOCAL_MCP_PATH.encode("ascii")
            ch_token = request_channel.set("local")
            subj_token = secret_url_subject.set(LOCAL_CONNECTION_ID)
            try:
                return await self.app(forward_scope, receive, send)
            finally:
                secret_url_subject.reset(subj_token)
                request_channel.reset(ch_token)

        if not self._remote_enabled:
            if path == "/mcp" or path.startswith("/mcp/"):
                return await self._send_plain(scope, receive, send, "Not found.", 404)
            return await self.app(scope, receive, send)

        if self._auth_mode == "secret-url" and self._remote_enabled:
            if path == "/mcp" or path == "/mcp/":
                return await self._send_plain(scope, receive, send, "Not found.", 404)
            if path.startswith("/mcp/"):
                rest = path[len("/mcp/"):]
                had_slash = rest.endswith("/")
                if had_slash:
                    rest = rest[:-1]
                if "/" in rest:
                    return await self._send_plain(scope, receive, send, "Not found.", 404)
                binding = self._match_binding(rest)
                if binding is None and self._secret and self._remote_connection_id:
                    if hmac.compare_digest(
                        rest.encode("utf-8"), self._secret.encode("utf-8")
                    ):
                        binding = (rest, self._remote_connection_id, None)
                if binding is None:
                    return await self._send_plain(scope, receive, send, "Not found.", 404)
                _token, cid, bound = binding
                # FastMCP 只挂载在 streamable_http_path（= /mcp/<legacy secret>）上，
                # 任何项目 token 都必须重写为内部路径后才能进入 MCP 应用。
                forward_scope = scope
                canonical = f"/mcp/{self._secret}" if self._secret else f"/mcp/{rest}"
                if had_slash or path != canonical:
                    forward_scope = dict(scope)
                    forward_scope["path"] = canonical
                    if "raw_path" in forward_scope:
                        forward_scope["raw_path"] = canonical.encode("ascii")
                ch_token = request_channel.set("remote")
                subj_token = secret_url_subject.set(cid)
                bound_token = bound_project.set(bound) if bound else None
                try:
                    return await self.app(forward_scope, receive, send)
                finally:
                    if bound_token is not None:
                        bound_project.reset(bound_token)
                    secret_url_subject.reset(subj_token)
                    request_channel.reset(ch_token)

        return await self.app(scope, receive, send)


def _create_local_mcp_server(mcp: ProtectedMCP, *, instructions: str) -> LowLevelMCPServer:
    """Create a lightweight MCP server sharing tools with `mcp` but using clean local-channel instructions."""
    local_server = LowLevelMCPServer(name=mcp.name, instructions=instructions)
    local_server.list_tools()(mcp.list_tools)
    local_server.call_tool(validate_input=False)(mcp.call_tool)
    local_server.list_resources()(mcp.list_resources)
    local_server.read_resource()(mcp.read_resource)
    local_server.list_prompts()(mcp.list_prompts)
    local_server.get_prompt()(mcp.get_prompt)
    local_server.list_resource_templates()(mcp.list_resource_templates)
    return local_server


def _resolve_remote_enabled(state: Path, origin: str | None, auth_mode: str | None, secret_token: str | None, explicit: bool | None) -> bool:
    if explicit is not None:
        return bool(explicit)
    if auth_mode is not None or secret_token is not None or (origin and origin.startswith("https://")):
        return True
    if (state / "config.json").is_file() or (state / "desktop_prefs.json").is_file():
        return bool(load_config(state)["remote_enabled"])
    return False


def build_app(
    state,
    port,
    origin=None,
    *,
    power=False,
    plugins=None,
    nonce,
    auth_mode=None,
    secret_token=None,
    approval_wait=None,
    remote_enabled=None,
    local_token=None,
    local_cli_approval=None,
    web_file_cards=None,
    clock=None,
    heartbeat_ttl=60.0,
):
    state = Path(state)
    cfg = load_config(state)
    effective_remote = _resolve_remote_enabled(state, origin, auth_mode, secret_token, remote_enabled)
    effective_auth_mode = auth_mode if auth_mode is not None else cfg["remote_auth"]
    if effective_auth_mode not in ("oauth", "secret-url"):
        raise ValueError(f"Unsupported auth_mode: {effective_auth_mode!r}")
    effective_origin = origin.rstrip("/") if origin else f"http://127.0.0.1:{port}"
    active_local_token = local_token or ensure_local_token(state)

    root = None if sys.platform == "win32" else Path("/")
    projects = Projects(state / "projects.json", root, state)
    active_secret = None
    remote_mcp_path = ""
    remote_instructions = server_instructions(include_file_cards=True)
    local_instructions = server_instructions(include_file_cards=False)

    bindings = []
    if effective_remote and effective_auth_mode == "secret-url":
        active_secret = secret_token or ensure_secret_url_token(state)
        remote_mcp_path = f"/mcp/{active_secret}"
        standalone = not (state / SECRET_URL_FILENAME).exists()

        def secret_bindings():
            # 鉴权和身份同步使用同一实时来源。挂载路径不能让已撤销的令牌回退为通用身份。
            current = token_bindings(state)
            if standalone and not any(b.token == active_secret for b in current):
                current.append(RemoteToken(active_secret, REMOTE_SECRET_CONNECTION_ID, None,
                                           REMOTE_SECRET_CONNECTION_LABEL))
            return current

        bindings = secret_bindings()
        auth = OwnerAuth(
            state / "owner.sqlite3",
            effective_origin,
            "registered project permissions",
            extra_connections={LOCAL_CONNECTION_ID: LOCAL_CONNECTION_LABEL},
            refresh_links=False,
            secret_bindings=secret_bindings,
        )
        mcp = ProtectedMCP(
            "Gemini Connect",
            instructions=remote_instructions,
            stateless_http=True,
            json_response=True,
            streamable_http_path=remote_mcp_path,
            transport_security=TransportSecuritySettings(
                allowed_hosts=[urlsplit(effective_origin).netloc, f"127.0.0.1:{port}"],
                allowed_origins=[effective_origin, "https://gemini.google.com"],
            ),
        )
    elif effective_remote and effective_auth_mode == "oauth":
        remote_mcp_path = "/mcp"
        auth = OwnerAuth(
            state / "owner.sqlite3",
            effective_origin,
            "registered project permissions",
            extra_connections={LOCAL_CONNECTION_ID: LOCAL_CONNECTION_LABEL},
            refresh_links=True,
        )
        mcp = ProtectedMCP(
            "Gemini Connect",
            instructions=remote_instructions,
            stateless_http=True,
            json_response=True,
            auth_server_provider=auth,
            auth=AuthSettings(
                issuer_url=effective_origin,
                resource_server_url=effective_origin + "/mcp",
                client_registration_options=ClientRegistrationOptions(
                    enabled=True,
                    valid_scopes=[SCOPE],
                    default_scopes=[SCOPE],
                    client_secret_expiry_seconds=365 * 86400,
                ),
                revocation_options=RevocationOptions(enabled=True),
                required_scopes=[SCOPE],
                validate_token_resource=True,
            ),
            transport_security=TransportSecuritySettings(
                allowed_hosts=[urlsplit(effective_origin).netloc, f"127.0.0.1:{port}"],
                allowed_origins=[effective_origin, "https://gemini.google.com"],
            ),
        )
    else:
        auth = OwnerAuth(
            state / "owner.sqlite3",
            effective_origin,
            "registered project permissions",
            extra_connections={LOCAL_CONNECTION_ID: LOCAL_CONNECTION_LABEL},
            refresh_links=False,
        )
        mcp = ProtectedMCP(
            "Gemini Connect",
            instructions=remote_instructions,
            stateless_http=True,
            json_response=True,
            streamable_http_path="/__disabled_remote_mcp__",
            transport_security=TransportSecuritySettings(
                allowed_hosts=[f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"],
                allowed_origins=[f"http://127.0.0.1:{port}", f"http://localhost:{port}", f"http://[::1]:{port}"],
            ),
        )

    add_file_tools(
        mcp, root, state, effective_origin, auth.create_upload_ticket, auth.create_download_ticket, projects=projects
    )
    add_edit_tools(mcp, projects)
    add_skill_tools(mcp, projects)

    add_search(mcp, projects)
    add_trash(mcp, projects)
    tasks = add_task_tools(mcp, projects, state)
    add_git_tools(mcp, root, state, projects)
    extensions = PluginContext(mcp, projects, state, auth)
    register_commands(extensions)
    if sys.platform == "win32":
        from .window_screenshot import register_window_screenshot

        register_window_screenshot(extensions)
    extensions.capabilities["command"] = True
    extensions.capabilities["localSkills"] = True
    extensions.load(plugins)

    local_channel_meta = {
        "enabled": True,
        "path": LOCAL_MCP_PATH,
        "url": f"http://127.0.0.1:{port}{LOCAL_MCP_PATH}",
        "connectionId": LOCAL_CONNECTION_ID,
        "approvalMode": local_cli_approval if local_cli_approval is not None else cfg["local_cli_approval"],
    }
    catalog_meta = {
        "remoteEnabled": effective_remote,
        "authMode": effective_auth_mode,
        "mcpPath": remote_mcp_path,
        "localChannel": local_channel_meta,
        "webFileCards": web_file_cards if web_file_cards is not None else cfg["web_file_cards"],
        "connectors": [
            {
                "project": b.project,
                "connectionId": b.cid,
            }
            for b in bindings
            if b.project
        ] if effective_remote and effective_auth_mode == "secret-url" else [],
    }
    permissions = Permissions(
        mcp,
        projects,
        auth,
        state / "control.sqlite3",
        extensions,
        approval_wait=approval_wait,
        local_cli_approval=local_cli_approval,
        catalog_meta=catalog_meta,
    )
    if effective_remote and effective_auth_mode == "secret-url" and active_secret:
        permissions.store.migrate_legacy_secret_policies(
            REMOTE_SECRET_CONNECTION_ID,
            preferred_cid=legacy_secret_connection_id(active_secret),
            oauth_cids=auth.oauth_subjects(),
        )

    def _web_file_cards_mode() -> str:
        if web_file_cards is not None:
            return web_file_cards
        return load_config(state)["web_file_cards"]

    permissions.file_cards = FileCards(
        permissions.store,
        effective_origin,
        mode_provider=_web_file_cards_mode,
        clock=clock,
        heartbeat_ttl=heartbeat_ttl,
    )
    delegation = DelegationBus(permissions.store, state, projects)
    add_delegation_tools(mcp, delegation, projects)
    if power:
        if not sys.platform.startswith("linux"):
            raise ValueError("Power control requires Linux logind.")
        add_power_tools(mcp, grant=permissions.power_grant)
    if effective_remote and effective_auth_mode == "oauth":
        mcp.custom_route("/owner/{ticket}", methods=["GET"])(auth.owner_page)
    mcp.custom_route("/upload/{ticket}", methods=["PUT", "POST"])(
        make_upload_handler(auth.consume_upload_ticket, get_path=projects.guard, authorize=permissions.verify_ticket)
    )
    mcp.custom_route("/download/{ticket}", methods=["GET"])(
        make_download_handler(auth.consume_download_ticket, authorize=permissions.verify_ticket)
    )

    @mcp.custom_route("/healthz", methods=["GET"])
    async def health(request):
        # The native host reads this nonce from state readable by the local owner only.
        if request.headers.get("x-gemini-connect-check") != nonce:
            return PlainTextResponse(
                "ready\n",
                headers={
                    "Cache-Control": "no-store",
                    "X-Gemini-Connect-Service": "gemini-connect",
                },
            )
        return PlainTextResponse(
            "ready\n",
            headers={
                "Cache-Control": "no-store",
                "X-Gemini-Connect-Service": "gemini-connect",
                "X-Gemini-Connect-Enforcement": "v1",
                "X-Gemini-Connect-Catalog": effective_origin,
            },
        )

    app = mcp.streamable_http_app()
    if not effective_remote:
        app.router.routes[:] = [
            route for route in app.router.routes if getattr(route, "path", None) != "/__disabled_remote_mcp__"
        ]

    local_mcp_server = _create_local_mcp_server(mcp, instructions=local_instructions)
    local_session_manager = StreamableHTTPSessionManager(
        app=local_mcp_server,
        json_response=True,
        stateless=True,
        security_settings=TransportSecuritySettings(
            allowed_hosts=[f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"],
            allowed_origins=[f"http://127.0.0.1:{port}", f"http://localhost:{port}", f"http://[::1]:{port}"],
        ),
    )
    app.router.routes.append(Route(LOCAL_MCP_PATH, endpoint=StreamableHTTPASGIApp(local_session_manager)))

    app.add_middleware(
        _DualChannelAuthMiddleware,
        local_token=active_local_token,
        remote_enabled=effective_remote,
        auth_mode=effective_auth_mode,
        secret=active_secret,
        bindings_loader=auth.secret_bindings,
    )
    permissions.attach(app)
    original_lifespan = app.router.lifespan_context

    def _on_default_workspace(db, project_id: str) -> None:
        spec = projects.config.get("projects", {}).get(project_id) or {}
        root_path = spec.get("root", "")
        msg = (
            f"默认工作区已切换为 `{project_id}`（{root_path}）。"
            "请先调用 `file_access_scope` 确认最新默认工作区信息，后续省略工作区参数或使用相对路径的工具调用将默认解析至该目录；"
            "若需要继续访问原工作区，请显式传入其 `project` 或绝对路径。"
        )
        permissions.store.enqueue_default_workspace_note(db, msg)

    admin = WorkspaceAdmin(
        projects,
        permissions.store,
        effective_origin,
        state / "projects.json",
        write_json,
        on_default=_on_default_workspace,
        file_cards=permissions.file_cards,
        permissions=permissions,
        remote_config={"remoteEnabled": effective_remote, "authMode": effective_auth_mode, "port": port},
    )

    async def cleanup():
        while True:
            for operation in (auth.purge_expired, delegation.expire_stale, *extensions.cleanup):
                try:
                    await asyncio.to_thread(operation)
                except OSError:
                    logging.getLogger(__name__).exception("Periodic cleanup failed")
            await asyncio.sleep(300)

    @contextlib.asynccontextmanager
    async def lifespan(app):
        async with original_lifespan(app) as value, local_session_manager.run(), admin.listen():
            cleanup_task = asyncio.create_task(cleanup())
            try:
                yield value
            finally:
                cleanup_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await cleanup_task
                for close in reversed(extensions.shutdown):
                    try:
                        await close()
                    except Exception:
                        logging.getLogger(__name__).exception("Plugin shutdown failed")
                await asyncio.to_thread(tasks.shutdown)

    app.router.lifespan_context = lifespan
    return app


def server(
    state,
    port,
    origin=None,
    *,
    power=False,
    plugins=None,
    nonce,
    auth_mode=None,
    secret_token=None,
    approval_wait=None,
    remote_enabled=None,
    local_token=None,
    local_cli_approval=None,
    web_file_cards=None,
):
    reap_dead_dirs(Path(state) / ".runs")
    app = build_app(
        state,
        port,
        origin,
        power=power,
        plugins=plugins,
        nonce=nonce,
        auth_mode=auth_mode,
        secret_token=secret_token,
        approval_wait=approval_wait,
        remote_enabled=remote_enabled,
        local_token=local_token,
        local_cli_approval=local_cli_approval,
        web_file_cards=web_file_cards,
    )
    return uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=port, access_log=False,
        proxy_headers=False, timeout_graceful_shutdown=3,
    ))
