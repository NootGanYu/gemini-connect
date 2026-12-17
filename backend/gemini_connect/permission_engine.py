"""MCP authorization and single-use execution. Owner decisions are local Native Messaging only."""

import asyncio
import contextlib
import contextvars
import json
import logging
import os
import time
from pathlib import Path

from mcp import types
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.fastmcp import FastMCP

from . import parallel
from .config import load_config
from .control_store import Problem, Store
from .files import before_publish, path_bindings
from .i18n import t
from .connector_store import project_for_connection_id
from .owner_auth import LOCAL_CONNECTION_ID, LOCAL_MCP_PATH
from .permission_scope import Resolver, Scope, bound_project, file_stamp, preview
from .skill_library import SkillLibrary

active_call = contextvars.ContextVar("bridge_authorized_call")
logger = logging.getLogger(__name__)
executing_job = contextvars.ContextVar("bridge_executing_job", default=None)
secret_url_subject = contextvars.ContextVar("bridge_secret_url_subject", default=None)
request_channel = contextvars.ContextVar("bridge_request_channel", default="remote")
_ACTIVE_APPROVAL_STATES = ("pending", "approved", "running")
_MAX_APPROVAL_WAIT_SECONDS = 45.0
_TURN_BUDGET_IDLE_SECONDS = 90.0
_TURN_BUDGET_WARN_THRESHOLDS = frozenset({30, 36})


def resolve_approval_wait_seconds(explicit: float | None = None) -> float:
    """Return bounded seconds to wait for local owner approval before returning pending."""
    if explicit is not None:
        return max(0.0, min(float(explicit), _MAX_APPROVAL_WAIT_SECONDS))
    raw = os.environ.get("GEMINI_CONNECT_APPROVAL_WAIT_SECONDS", "0").strip()
    try:
        value = float(raw)
    except ValueError:
        return 0.0
    return max(0.0, min(value, _MAX_APPROVAL_WAIT_SECONDS))


class ProtectedMCP(FastMCP):
    async def list_tools(self):
        tools = await super().list_tools()
        receipt = {
            "type": "object",
            "required": ["id", "status", "next"],
            "properties": {
                "id": {"type": "string"},
                "status": {"const": "pending"},
                "next": {"type": "string"},
                "_turn_budget_notice": {"type": "string"},
            },
        }
        messages = {"type": "array", "items": {"type": "object", "properties": {
            "from": {"type": "string", "description": "留言来源署名，如 owner。"},
        }}}
        interrupted = {
            "type": "object", "required": ["interrupted_by_owner", "_owner_messages"],
            "properties": {
                "interrupted_by_owner": {"const": True},
                "_owner_messages": messages,
                "_turn_budget_notice": {"type": "string"},
            },
        }
        for tool in tools:
            if tool.name in parallel.READ | parallel.APPROVAL | parallel.WRITE:
                props = tool.inputSchema["properties"]
                for field in ("task_id", "lease_token"):
                    props[field] = {"type": "string", "description": "Required for parallel delegated tasks."}
            if tool.outputSchema:
                original = dict(tool.outputSchema)
                definitions = original.pop("$defs", None)
                original["properties"] = {
                    **original.get("properties", {}),
                    "_owner_messages": messages,
                    "_turn_budget_notice": {"type": "string"},
                }
                variants = [original, interrupted]
                if tool.name not in ("approval_status", "cancel_approval"):
                    variants.append(receipt)
                tool.outputSchema = {"type": "object", "anyOf": variants}
                if definitions is not None:
                    tool.outputSchema["$defs"] = definitions
        return tools

    async def call_tool(self, name, arguments):
        if request_channel.get() == "local":
            subject = LOCAL_CONNECTION_ID
        else:
            token = get_access_token()
            subject = token.subject if token else secret_url_subject.get()
        if not subject:
            permissions = getattr(self, "permissions", None)
            directory = permissions.store.directory if permissions is not None else None
            raise PermissionError(t("permission.authentication_required", directory=directory))
        if name == "run_command" and (cancellation := getattr(self, "command_cancellation", None)):
            request_id = self._mcp_server.request_context.request_id
            return await cancellation.track(
                subject, request_id, lambda: self.permissions.call(subject, name, arguments)
            )
        return await self.permissions.call(subject, name, arguments)


class Permissions:
    def __init__(
        self,
        mcp,
        projects,
        auth,
        path,
        plugins,
        *,
        approval_wait: float | None = None,
        local_cli_approval: str | None = None,
        catalog_meta: dict | None = None,
        clock=time.time,
    ):
        self.mcp, self.projects, self.auth = mcp, projects, auth
        self.approval_wait = approval_wait
        self._local_cli_approval = local_cli_approval
        self._clock = clock
        self._turn_budgets: dict[str | tuple[str, str], tuple[int, float]] = {}
        self.instance = auth.issuer
        self.store = Store(path, note_instance=self.instance)
        self.plugins = plugins
        self.resolver = Resolver(projects, self.store, plugins.tools)
        auth.ticket_binding = self.ticket_binding
        mcp.permissions = self
        self.local_jobs = {}
        self.background_jobs = set()
        self.links = None
        self.sync_links()
        catalog_payload = dict(
            projects.config,
            plugins=plugins.metadata,
            capabilities=plugins.capabilities,
            **(catalog_meta or {}),
        )
        self.store.register_catalog(self.instance, catalog_payload, self.links)

        @mcp.tool(annotations=types.ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
        def approval_status(id: str) -> dict:
            """Query your one-time request by ID. A succeeded request includes its result."""
            raise RuntimeError(self._text("permission.authentication_required"))

        @mcp.tool(annotations=types.ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False))
        def cancel_approval(id: str) -> dict:
            """Cancel your pending request before the owner decides it."""
            raise RuntimeError(self._text("permission.authentication_required"))

    @staticmethod
    def current_call():
        return active_call.get()

    def _text(self, key):
        return t(key, directory=self.store.directory)

    def local_cli_approval_mode(self) -> str:
        if self._local_cli_approval is not None:
            return self._local_cli_approval
        return load_config(self.store.directory)["local_cli_approval"]

    def _is_delegated_local_cli(self, cid: str) -> bool:
        return cid == LOCAL_CONNECTION_ID and self.local_cli_approval_mode() == "delegate_cli"

    def sync_links(self):
        links = self.auth.connections()
        if links != self.links:
            self.store.sync_links(self.instance, links)
            self.links = links

    def identity(self, cid):
        self.sync_links()
        if cid not in self.links:
            raise PermissionError(self._text("permission.connection_expired"))

    def power_grant(self):
        cid, scope, revision = active_call.get()

        def still_allowed():
            if cid not in self.auth.connections():
                return False
            with self.store.tx() as db:
                current, policy = self.store.policy(db, cid, scope.project)
            return revision == current and (self._is_delegated_local_cli(cid) or scope.mode(policy) != "deny")

        return (cid, scope.project), still_allowed

    def target_allowed(self, path, scope):
        return str(path) in scope.targets or self.plugins.allows_download(Path(path), scope.permissions)

    def ticket_binding(self, path):
        cid, scope, revision = active_call.get()
        if not self.target_allowed(path, scope):
            raise PermissionError(self._text("permission.transfer_target_changed"))
        return {
            "cid": cid,
            "project": scope.project,
            "rights": scope.permissions,
            "revision": revision,
            "stamp": file_stamp(Path(path)),
        }

    def verify_ticket(self, info):
        b = info.get("binding")
        if not b or b["cid"] not in self.auth.connections():
            raise PermissionError(self._text("permission.transfer_expired"))
        with self.store.tx() as db:
            revision, policy = self.store.policy(db, b["cid"], b["project"])
        path = Path(info["path"])
        generated = self.plugins.allows_download(path, b["rights"])
        if not generated and self.resolver.owner(path) != b["project"]:
            raise PermissionError(self._text("permission.transfer_project_changed"))
        if (
            path.resolve() != path
            or file_stamp(path) != b["stamp"]
            or revision != b["revision"]
            or (
                not self._is_delegated_local_cli(b["cid"])
                and Scope(b["project"], b["rights"], [], "").mode(policy) == "deny"
            )
        ):
            raise PermissionError(self._text("permission.transfer_target_or_grant_changed"))

    def _record_turn_call(self, cid: str | tuple[str, str]) -> str | None:
        now = float(self._clock())
        if len(self._turn_budgets) >= 256:
            self._turn_budgets = {key: item for key, item in self._turn_budgets.items()
                                  if now - item[1] <= _TURN_BUDGET_IDLE_SECONDS}
        count, last_at = self._turn_budgets.get(cid, (0, 0.0))
        if count == 0 or (now - last_at) > _TURN_BUDGET_IDLE_SECONDS:
            count = 1
        else:
            count += 1
        self._turn_budgets[cid] = (count, now)
        if count in _TURN_BUDGET_WARN_THRESHOLDS:
            return (
                f"本轮连续工具调用已达 {count} 次，接近 Gemini 单轮约 40 次平台上限。"
                "请尽快完成最小验证（如定向测试、构建或类型检查），"
                "不要在项目仓库内生成临时检查点文件，改为在回复中输出结构化进度摘要"
                "（已完成项、验证结果、剩余清单）并提示用户回复「继续」。"
            )
        return None

    async def call(self, cid, name, arguments):
        self.identity(cid)
        arguments = dict(arguments or {})
        route = parallel.route(getattr(self.mcp, "delegation_bus", None), cid, name, arguments)
        token = parallel.current.set(route)
        try:
            return await self._routed_call(cid, name, arguments, route)
        finally:
            parallel.current.reset(token)

    def _notes(self, cid, name, db=None, now=None):
        # Owner notes addressed only to a connection have no safe parallel recipient.
        if parallel.current.get():
            return []
        if db is None:
            return self.store.claim_pending_notes(cid, name)
        return self.store.claim_notes(db, cid, name, now)

    async def _routed_call(self, cid, name, arguments, route):
        notice = self._record_turn_call((cid, route.task) if route else cid)
        with self.projects.snapshot():
            try:
                result = await self._snapshot_call(cid, name, arguments)
                return self.attach_turn_budget_notice(result, notice)
            except Exception as exc:
                notes = self._notes(cid, name)
                if not notes:
                    raise
                result = types.CallToolResult(isError=True, content=[types.TextContent(type="text", text=str(exc))])
                result = self.attach_notes(result, notes)
                return self.attach_turn_budget_notice(result, notice)

    @staticmethod
    def attach_turn_budget_notice(result, notice: str | None):
        if not notice:
            return result
        extra = {"_turn_budget_notice": notice}
        if isinstance(result, dict):
            return {**result, **extra}
        if result.structuredContent is not None:
            data = {**result.structuredContent, **extra}
            result.structuredContent = data
            if (
                len(result.content) == 1
                and isinstance(result.content[0], types.TextContent)
                and result.content[0].text.lstrip().startswith("{")
            ):
                result.content = [types.TextContent(type="text", text=json.dumps(data, ensure_ascii=False))]
            else:
                result.content.append(types.TextContent(type="text", text=json.dumps(extra, ensure_ascii=False)))
        else:
            result.content.append(types.TextContent(type="text", text=json.dumps(extra, ensure_ascii=False)))
        return result

    @staticmethod
    def attach_notes(result, notes, raw=None):
        if not notes:
            return result
        extra = {"_owner_messages": notes}
        if isinstance(result, dict):
            return {**result, **extra}
        # FastMCP serializes an untyped dict as a text block and omits structuredContent.
        if isinstance(raw, dict):
            data = dict(raw if result.structuredContent is None else result.structuredContent)
            data.update(extra)
            result.structuredContent = data
            result.content = [types.TextContent(type="text", text=json.dumps(data, ensure_ascii=False))]
        else:
            if result.structuredContent is not None:
                result.structuredContent.update(extra)
            result.content.append(types.TextContent(type="text", text=json.dumps(extra, ensure_ascii=False)))
        return result

    def owner_interruption(self, db, cid, tool, scope, *, deferred=False):
        if scope.permissions == ("read",):
            return None
        if "write" not in scope.permissions and tool.annotations and tool.annotations.readOnlyHint:
            return None
        now = time.time()
        if not self.store.pending_steer(db, cid, now):
            return None
        data = {"interrupted_by_owner": True}
        # The approval worker has no MCP response. Leave notes queued for the next caller.
        if not deferred:
            data["_owner_messages"] = self._notes(cid, tool.name, db, now)
        return types.CallToolResult(structuredContent=data, content=[
            types.TextContent(type="text", text=json.dumps(data, ensure_ascii=False))
        ])

    async def _snapshot_call(self, cid, name, arguments):
        lang = self.store.language()
        tool = self.mcp._tool_manager.get_tool(name)
        if not tool:
            raise ValueError(t("permission.unknown_tool", lang=lang))
        metadata = tool.fn_metadata
        a = metadata.arg_model.model_validate(metadata.pre_parse_json(arguments)).model_dump(
            mode="json", by_alias=True
        )
        if name == "approval_status":
            wait_seconds = resolve_approval_wait_seconds(self.approval_wait)
            await self._wait_for_approval(cid, a["id"], wait_seconds)
            result = self.status(cid, a["id"])
            return self.attach_notes(result, self._notes(cid, name))
        if name == "cancel_approval":
            row = self.store.decide(a["id"], "cancel", cid)
            result = {"id": row["id"], "status": row["status"]}
            return self.attach_notes(result, self._notes(cid, name))
        bus = getattr(self.mcp, "delegation_bus", None)
        try:
            scope = self.resolver.resolve_call(cid, name, a, bus)
            if route := parallel.current.get():
                route.authorize(scope, name)
        except (OSError, ValueError) as exc:
            with self.store.tx() as db:
                self.store.event(
                    db,
                    None,
                    cid,
                    a.get("project"),
                    name,
                    "denied",
                    t("permission.invalid_operation_scope", lang=lang),
                    str(exc)[:800],
                )
            raise
        with self.store.tx() as db:
            revision, policy = self.store.policy(db, cid, scope.project)
            mode = "allow" if self._is_delegated_local_cli(cid) else scope.mode(policy)
            if route and name in parallel.CONTROL and mode == "ask":
                # A queued approval would persist the raw claim credential.
                mode = "deny"
            if mode == "deny":
                summary = self._activity_summary(name, a, scope, lang=lang)
                self.store.event(db, None, cid, scope.project, name, "denied", summary)
                if bus:
                    bus.record_denial(db, cid, scope.project, name, a)
            elif bus:
                scope.probe_context = bus.probe_context(db, cid, scope, name)
        if mode == "deny":
            raise PermissionError(t("permission.project_action_denied", lang=lang))
        if mode == "ask":
            if len(json.dumps(a)) > 4 * 1024 * 1024:
                raise ValueError(t("permission.approval_too_large", lang=lang))
            allow_hints = policy.get("read") == "allow"
            signature, diff = await asyncio.to_thread(
                preview, name, a, scope, lang=lang, allow_hints=allow_hints
            )
            with self.store.tx() as db:
                if self.store.policy(db, cid, scope.project)[0] != revision:
                    raise PermissionError(t("permission.policy_changed_retry", lang=lang))
                if interrupted := self.owner_interruption(db, cid, tool, scope):
                    return interrupted
                snap_payload = {"signature": signature, "permissions": scope.permissions}
                if route:
                    snap_payload["route"] = vars(route)
                if scope.probe_context:
                    snap_payload["probe"] = scope.probe_context
                if scope.worktree_claim:
                    snap_payload["worktreeClaim"] = scope.worktree_claim
                aid = self.store.enqueue(
                    db,
                    self.instance,
                    cid,
                    scope.project,
                    name,
                    scope.targets,
                    scope.impact,
                    diff,
                    a,
                    snap_payload,
                    revision,
                    display_impact=scope.localized_impact(lang=lang),
                    lang=lang,
                )
                notes = self._notes(cid, name, db, time.time())
            wait_seconds = resolve_approval_wait_seconds(self.approval_wait)
            final_row = await self._wait_for_approval(cid, aid, wait_seconds)
            if final_row and final_row["status"] not in _ACTIVE_APPROVAL_STATES:
                lang = self.store.language()
                extra_notes = self._notes(cid, name)
                combined_notes = [*(notes or []), *(extra_notes or [])]
                error_type = PermissionError
                if final_row["result"]:
                    with self.store.tx() as db:
                        policy_match = self.store.policy(db, cid, final_row["project"])[0] == final_row["revision"]
                    if policy_match:
                        original = types.CallToolResult.model_validate_json(final_row["result"])
                        return self.attach_notes(original, combined_notes)
                    err_msg = t("permission.project_permissions_changed", lang=lang)
                elif final_row["status"] == "denied":
                    err_msg = t("permission.owner_denied", lang=lang)
                elif final_row["status"] == "failed":
                    err_msg = t("permission.execution_failed", lang=lang)
                    error_type = RuntimeError
                else:
                    status = t(f"activity.status.{final_row['status']}", lang=lang)
                    err_msg = t("permission.approval_closed", lang=lang, status=status)
                if combined_notes:
                    err_result = types.CallToolResult(
                        isError=True, content=[types.TextContent(type="text", text=err_msg)]
                    )
                    return self.attach_notes(err_result, combined_notes)
                raise error_type(err_msg)
            receipt = {"id": aid, "status": "pending", "next": self._text("permission.approval_next")}
            if notes:
                receipt["_owner_messages"] = notes
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=json.dumps(receipt, ensure_ascii=False))],
                structuredContent=receipt,
            )
        try:
            result = await self.execute(cid, name, a, scope, revision)
        except Exception as exc:
            with self.store.tx() as db:
                self.store.event(db, None, cid, scope.project, name, "failed", self._failure_summary(name, exc))
            raise
        with self.store.tx() as db:
            state, log = self.describe(result)
            summary = self._activity_summary(name, a, scope, lang=self.store.language())
            self.store.event(db, None, cid, scope.project, name, state, summary, log)
        return result

    def _failure_summary(self, name, exc):
        # Patch and acceptance errors may include private content. Keep it out of activity.
        if name in {"apply_patch", "patch_project_files", "report_task_done"}:
            return self._text("permission.execution_failed")
        return str(exc)[:800]

    @staticmethod
    def describe(result):
        data = result.structuredContent or {}
        if data.get("interrupted_by_owner"):
            return "interrupted", None
        # Log task output on explicit status reads. Never persist bearer download URLs in the activity feed.
        state = data.get("state")
        if result.isError:
            status = "failed"
        elif state in ("running", "pending", "failed", "cancelled", "timed_out", "interrupted"):
            status = state
        else:
            status = (
                "failed"
                if data.get("exit_code") not in (None, 0) or data.get("timed_out")
                else "succeeded"
            )
        log = data.get("log_tail") or data.get("stderr") or data.get("stdout")
        if not log:
            log = data.get("result") if isinstance(data.get("result"), str) else None
        return status, log[-1600:] if isinstance(log, str) else None

    def bind_job(self, stop, state):
        call_id, approval_id, cid = executing_job.get()
        self.store.bind_local_job(self.instance, call_id, approval_id, cid)
        self.local_jobs[call_id] = (stop, state)

    async def monitor_jobs(self):
        while True:
            if self.local_jobs:
                try:
                    requested = self.store.requested_stops(self.instance)
                    for call_id, (stop, state) in list(self.local_jobs.items()):
                        if call_id in requested and state() == "running":
                            await stop()
                        status = state()
                        if status != "running" and call_id in self.background_jobs:
                            self.background_jobs.remove(call_id)
                            self.store.finish_tool_call(self.instance, call_id, status, background=True)
                            self.local_jobs.pop(call_id)
                except Exception:
                    logger.exception("Could not update local job state")
            await asyncio.sleep(.12)

    @staticmethod
    def _activity_summary(name, args, scope, *, lang=None):
        if name == "run_command":
            raw_cmd = str((args or {}).get("command") or "").strip()
            if raw_cmd:
                compact_cmd = " ".join(raw_cmd.split())
                if len(compact_cmd) > 600:
                    compact_cmd = compact_cmd[:597] + "…"
                cwd = str(scope.targets[0]).strip() if scope and getattr(scope, "targets", None) else ""
                if cwd:
                    return f"{compact_cmd} · {cwd}"[:2000]
                return compact_cmd[:2000]
        return scope.summary(lang=lang)

    @staticmethod
    def _call_summary(name, args, scope):
        if name == "run_command":
            cmd = str((args or {}).get("command") or "").strip().splitlines()
            if cmd:
                first = " ".join(cmd[0].split())
                if first:
                    return first[:96]
        if name in ("git_read", "git_exec"):
            sub = str((args or {}).get("action") or (args or {}).get("subcommand") or "").strip()
            extra = [str(x) for x in ((args or {}).get("args") or [])[:2] if isinstance(x, str) and x.strip()]
            text = " ".join([sub, *extra]).strip()
            if text:
                return text[:96]
        if name in ("search_files", "list_windows"):
            q = str((args or {}).get("query") or "").strip()
            if q:
                return q[:96]
        if name == "run_task":
            task = str((args or {}).get("task") or "").strip()
            if task:
                return task[:96]
        if scope and getattr(scope, "targets", None):
            target = str(scope.targets[0] or "").strip()
            if target:
                parts = [p for p in target.replace("\\", "/").split("/") if p]
                short = "/".join(parts[-2:]) if len(parts) > 2 else target
                return short[:96]
        return None

    async def execute(self, cid, name, args, scope, revision, signature=(), approval_id=None):
        token = path_bindings.set({})
        try:
            return await self._execute_bound(cid, name, args, scope, revision, signature, approval_id)
        finally:
            path_bindings.reset(token)

    async def _execute_bound(self, cid, name, args, scope, revision, signature, approval_id):
        tool = self.mcp._tool_manager.get_tool(name)
        current = self.resolver.resolve_call(cid, name, args, getattr(self.mcp, "delegation_bus", None))
        if current != scope:
            raise PermissionError(self._text("permission.operation_target_changed"))
        with self.store.tx() as db:
            rev, policy = self.store.policy(db, cid, scope.project)
            if rev != revision or (not self._is_delegated_local_cli(cid) and scope.mode(policy) == "deny"):
                raise PermissionError(self._text("permission.project_permissions_changed"))
            if interrupted := self.owner_interruption(db, cid, tool, scope, deferred=approval_id is not None):
                return interrupted
            route = parallel.current.get()
            if route and name not in parallel.CONTROL:
                route.check(db, cid)
            call_summary = self._call_summary(name, args, scope)
            call_id = self.store.start_tool_call(
                db, self.instance, scope.project, name, summary=call_summary, cid=cid,
            )

            if route and name not in parallel.CONTROL:
                db.execute("INSERT INTO parallel_calls VALUES (?,?,?,?)",
                           (call_id, route.task, route.claim, time.time()))
        token = executing_job.set((call_id, approval_id, cid))
        status = "failed"
        try:
            if route and name in parallel.WRITE:
                self.mcp.delegation_bus.verify_parallel_write(route, cid, scope.targets)
            result = await self._invoke_tool(tool, cid, name, args, scope, revision, signature)
            status, _ = self.describe(result)
            if call_id in self.local_jobs:
                status = self.local_jobs[call_id][1]()
            return result
        except asyncio.CancelledError:
            status = "interrupted"
            raise
        finally:
            executing_job.reset(token)
            # A background job outlives the MCP response. Keep the same ID until exit.
            if status == "running" and call_id in self.local_jobs:
                self.background_jobs.add(call_id)
            else:
                self.local_jobs.pop(call_id, None)
                self.store.finish_tool_call(self.instance, call_id, status)

    async def _invoke_tool(self, tool, cid, name, args, scope, revision, signature):
        stamps = {path: stamp for path, stamp, *_ in signature} if scope.window_identity is None else {}

        def validate_publish(path):
            route = parallel.current.get()
            bus = getattr(self.mcp, "delegation_bus", None)
            if bus and route and name in parallel.WRITE:
                # The task lease, its bound worktree and allow_write are checked
                # again immediately before the atomic publish.
                bus.verify_parallel_write(route, cid, [path])
            if (
                not self.target_allowed(path, scope)
                or path.resolve() != path
                or (str(path) in stamps and file_stamp(path) != stamps[str(path)])
            ):
                raise PermissionError(self._text("permission.file_changed"))
            if cid not in self.auth.connections():
                raise PermissionError(self._text("permission.connection_revoked"))
            with self.store.tx() as db:
                if self.store.policy(db, cid, scope.project)[0] != revision:
                    raise PermissionError(self._text("permission.grant_changed"))

        context = active_call.set((cid, scope, revision))
        plugin_tool = self.plugins.tools.get(name)
        publishes = name in {"apply_patch", "write_file", "patch_project_files", "write_project_files"} or (
            plugin_tool and plugin_tool.protects_publish
        )
        publish_token = before_publish.set(validate_publish if publishes else None)
        try:
            raw = await tool.run(args)
        finally:
            before_publish.reset(publish_token)
            active_call.reset(context)
        if name == "file_access_scope":
            if scope.worktree_claim:
                raw["file_tools_relative_to"] = raw["checkout"]
                raw["path_rule"] = (
                    "This connection has a delegated task. Use the returned checkout as worktree or repo_path. "
                    "Use absolute file paths inside it. Writes and commands require an explicit target "
                    "for a linked checkout and remain subject to project permissions."
                )
            root = self.projects.config["projects"][scope.project]["root"]
            library = SkillLibrary(self.store, cid, scope.project, root)
            if library.settings["autoMatch"]:
                summaries = await asyncio.to_thread(library.list_enabled, automatic=True)
                raw["skills"] = summaries["skills"]
                if raw["skills"]:
                    raw["tools"] += " Call read_skill by name to load a matching local Skill before using it."
            if self._is_delegated_local_cli(cid):
                raw["registered_projects"] = list(self.projects.config["projects"])
            elif bound := bound_project.get():
                raw["registered_projects"] = [bound]
            else:
                with self.store.tx() as db:
                    raw["registered_projects"] = [
                        p
                        for p in self.projects.config["projects"]
                        if self.store.policy(db, cid, p)[1].get("read", "deny") != "deny"
                    ]
        if name == "run_task":
            self.remember_handle(raw["job_id"], "task", cid, scope)
        if plugin_tool and plugin_tool.on_result:
            plugin_tool.on_result(self, cid, name, scope, raw)
        if file_cards := getattr(self, "file_cards", None):
            channel = "local" if (cid == LOCAL_CONNECTION_ID or request_channel.get() == "local") else "remote"
            file_cards.publish(name, raw, channel=channel, project=scope.project)
        converted = tool.fn_metadata.convert_result(raw)
        if isinstance(converted, types.CallToolResult):
            result = converted
        else:
            blocks, data = converted if isinstance(converted, tuple) else (converted, None)
            result = types.CallToolResult(content=blocks, structuredContent=data)
        if scope.probe_context and self.describe(result)[0] == "succeeded":
            # Inspect the actual tool return, not the rendered MCP text or an activity summary.
            same_path = isinstance(raw, dict) and raw.get("path") == scope.targets[0]
            if (
                (name == "read_file" and same_path and raw.get("content"))
                or (name == "read_lines" and same_path and raw.get("text"))
                or (name == "apply_patch" and same_path and raw.get("written") is True)
                or (name == "write_file" and isinstance(raw, str))
            ):
                self.mcp.delegation_bus.record_probe_io(cid, scope, name)
        if executing_job.get()[1] is None:
            return self.attach_notes(result, self._notes(cid, name), raw)
        return result

    def remember_handle(self, key, kind, cid, scope):
        with self.store.tx() as db:
            db.execute(
                "INSERT INTO handles VALUES (?,?,?,?,?,?)",
                (key, kind, cid, scope.project, scope.permissions[0], scope.targets[0]),
            )

    async def _wait_for_approval(self, cid, aid, wait_seconds):
        """Poll SQLite briefly so quick local approvals finish within the same MCP round-trip."""
        if wait_seconds <= 0:
            return None
        deadline = time.monotonic() + wait_seconds
        while True:
            if cid not in self.auth.connections():
                raise PermissionError(self._text("permission.connection_expired"))
            with self.store.tx() as db:
                self.store.expire(db)
                row = db.execute("SELECT * FROM approvals WHERE id=? AND cid=?", (aid, cid)).fetchone()
                if not row or row["status"] not in _ACTIVE_APPROVAL_STATES:
                    return row
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return row
            await asyncio.sleep(min(0.2, remaining))

    def status(self, cid, aid):
        with self.store.tx() as db:
            self.store.expire(db)
            row = db.execute("SELECT * FROM approvals WHERE id=? AND cid=?", (aid, cid)).fetchone()
            if not row:
                raise Problem("not_found", self._text("approval.unknown_request"))
            reply = {"id": aid, "status": "running" if row["status"] == "approved" else row["status"]}
            if row["result"] and self.store.policy(db, cid, row["project"])[0] == row["revision"]:
                original = types.CallToolResult.model_validate_json(row["result"])
                reply["result"] = original.structuredContent
                if original.structuredContent and original.structuredContent.get("interrupted_by_owner"):
                    reply["interrupted_by_owner"] = True
                receipt = types.TextContent(type="text", text=json.dumps(reply, ensure_ascii=False))
                return types.CallToolResult(
                    content=[receipt, *original.content], structuredContent=reply
                )
            return reply

    async def run_approved(self, row):
        with self.projects.snapshot():
            return await self._snapshot_run_approved(row)

    async def _snapshot_run_approved(self, row):
        aid, cid, name = row["id"], row["cid"], row["action"]
        # 后台审批 worker 没有请求级 ContextVar：按 cid 还原项目绑定，避免越界执行。
        bound = project_for_connection_id(cid)
        token = bound_project.set(bound) if bound else None
        try:
            return await self._run_approved_locked(row, aid, cid, name)
        finally:
            if token is not None:
                bound_project.reset(token)

    async def _run_approved_locked(self, row, aid, cid, name):
        snapshot = json.loads(row["snapshot"])
        data = snapshot.get("route") if isinstance(snapshot, dict) else None
        token = parallel.current.set(parallel.Route(**data) if data else None)
        try:
            return await self._replay(row, aid, cid, name)
        finally:
            parallel.current.reset(token)

    async def _replay(self, row, aid, cid, name):
        try:
            self.identity(cid)
            args = json.loads(row["args"])
            route = parallel.current.get()
            bus = getattr(self.mcp, "delegation_bus", None)
            if not route:
                parallel.route(bus, cid, name, dict(args))
            scope = self.resolver.resolve_call(cid, name, args, bus)
            if route:
                route.authorize(scope, name)
            lang = self.store.language()
            signature, _ = await asyncio.to_thread(preview, name, args, scope, lang=lang)
            with self.store.tx() as db:
                self.store.expire(db)
                latest = db.execute("SELECT * FROM approvals WHERE id=?", (aid,)).fetchone()
                if latest["status"] != "approved":
                    return
                rev, policy = self.store.policy(db, cid, scope.project)
                snapshot = json.loads(latest["snapshot"])
                # Legacy rows stored only the file fingerprint and support single approval.
                expected_mode = "ask"
                if isinstance(snapshot, dict):
                    # A delayed approval must never count toward a newer claim.
                    scope.probe_context = snapshot.get("probe")
                    decision = snapshot.get("decision")
                    if decision in ("allow_all", "allow_similar"):
                        expected_mode = "allow"
                    expected_permissions = tuple(snapshot["permissions"])
                    expected_signature = snapshot["signature"]
                else:
                    expected_permissions = scope.permissions
                    expected_signature = snapshot
                proj_mode = scope.mode(policy)
                if (
                    scope.project != row["project"]
                    or scope.permissions != expected_permissions
                    or proj_mode != expected_mode
                    or rev != latest["revision"]
                    or scope.targets != json.loads(row["targets"])
                    or signature != expected_signature
                    or scope.impact != row["impact"]
                    or scope.worktree_claim != (snapshot.get("worktreeClaim") if isinstance(snapshot, dict) else None)
                ):
                    self.store.finish(db, row, "stale", t("permission.approval_stale", lang=lang))
                    return
                db.execute("UPDATE approvals SET status='running' WHERE id=?", (aid,))
            self.identity(cid)
            result = await self.execute(cid, name, args, scope, rev, signature, aid)
        except Exception as exc:
            with self.store.tx() as db:
                state = db.execute("SELECT status FROM approvals WHERE id=?", (aid,)).fetchone()[0]
                if state in ("running", "approved"):
                    self.store.finish(
                        db, row, "failed" if state == "running" else "stale", self._failure_summary(name, exc)
                    )
            return
        state, log = self.describe(result)
        lang = self.store.language()
        summary = self._activity_summary(name, args, scope, lang=lang)
        state_label = t(f"activity.status.{state}", lang=lang)
        with self.store.tx() as db:
            # The owner can revoke a Skill while an approved read is running.
            if not db.execute("SELECT 1 FROM approvals WHERE id=? AND status='running'", (aid,)).fetchone():
                return
            status = state if state in ("failed", "interrupted") else "succeeded"
            self.store.finish(
                db, row, status, f"{summary} · {state_label}", result.model_dump_json(), log
            )

    async def worker(self):
        with self.store.tx() as db:
            for r in db.execute(
                "SELECT * FROM approvals WHERE instance=? AND status='running'", (self.instance,)
            ).fetchall():
                self.store.finish(db, r, "failed", self._text("permission.service_interrupted"))
        next_cleanup = next_sync = 0
        while True:
            try:
                if time.time() >= next_sync:
                    self.sync_links()
                    next_sync = time.time() + 5
                with self.store.tx() as db:
                    self.store.expire(db)
                    if time.time() >= next_cleanup:
                        cutoff = time.time() - 86400 * 7
                        db.execute(
                            "DELETE FROM approvals WHERE created<? AND status NOT IN ('approved','pending','running')",
                            (cutoff,),
                        )
                        db.execute("DELETE FROM activity WHERE created<?", (cutoff,))
                        next_cleanup = time.time() + 3600
                    row = db.execute(
                        "SELECT * FROM approvals WHERE instance=? AND status='approved' ORDER BY created LIMIT 1",
                        (self.instance,),
                    ).fetchone()
                if row:
                    await self.run_approved(row)
                    continue
            except Exception:
                logger.exception("Local approval worker failed")
            await asyncio.sleep(0.3)

    def attach(self, app):
        if cancellation := getattr(self.mcp, "command_cancellation", None):
            cancellation.install(app, self.mcp.settings.streamable_http_path)
            cancellation.install(app, LOCAL_MCP_PATH)
        original = app.router.lifespan_context

        @contextlib.asynccontextmanager
        async def lifespan(app):
            async with original(app) as state:
                monitor = asyncio.create_task(self.monitor_jobs())
                worker = asyncio.create_task(self.worker())
                try:
                    yield state
                finally:
                    monitor.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await monitor
                    worker.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await worker

        app.router.lifespan_context = lifespan
