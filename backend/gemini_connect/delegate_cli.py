"""`gemini-connect delegate` — enqueue a task and drive a new Gemini web chat."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from .control_store import Store
from .delegation import DelegationBus, DelegationError, TERMINAL
from .delegate_browser import CdpError, GeminiPage, HumanBlock
from .delegate_lifecycle import Budget
from .exit_codes import (
    EXIT_CANCELLED,
    EXIT_CDP_UNAVAILABLE,
    EXIT_COMPLETED,
    EXIT_FAILED,
    EXIT_LOCAL_ERROR,
    EXIT_NEEDS_HUMAN,
    EXIT_NEEDS_INPUT,
    EXIT_RATE_LIMITED,
    EXIT_SERVICE_UNAVAILABLE,
    EXIT_TIMED_OUT,
)
from .project_registry import Projects
from .settings import read_json

_STATUS_EXIT = {
    "completed": EXIT_COMPLETED,
    "failed": EXIT_FAILED,
    "needs_input": EXIT_NEEDS_INPUT,
    "needs_human": EXIT_NEEDS_HUMAN,
    "timed_out": EXIT_TIMED_OUT,
    "cancelled": EXIT_CANCELLED,
    "rate_limited": EXIT_RATE_LIMITED,
}


def _print(value, as_json: bool) -> None:
    if as_json:
        print(json.dumps(value, ensure_ascii=False, indent=2))
    else:
        print(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2))


def _error(code: int, reason: str, detail: str, as_json: bool) -> int:
    payload = {"ok": False, "exit_code": code, "reason": reason, "detail": detail}
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2), file=sys.stderr)
    else:
        print(f"gemini-connect: {reason}: {detail}", file=sys.stderr)
    return code


def _trigger_prompt(task_id: str, project: str, *, claim_key=None) -> str:
    if claim_key:
        return (
            f'Call get_pending_task(task_id="{task_id}", project="{project}", claim_key="{claim_key}"). '
            'Use the returned task_id and lease_token on EVERY subsequent MCP tool call, including file reads. '
            'Only work on that task. Finish by calling report_task_done with the same task_id, project, '
            'lease_token and full result. Never put credentials in the result.'
        )
    return (
        "You are a delegated Gemini Connect subagent. "
        f'Call the Gemini Connect MCP tool `get_pending_task` with task_id="{task_id}" '
        f'and project="{project}" to read the full task and lease_token. '
        "Then complete the task using Gemini Connect tools. When finished, call "
        f'`report_task_done` with task_id="{task_id}", project="{project}", the lease_token '
        "returned by get_pending_task, and a complete result. "
        "Do not stop before calling report_task_done."
    )


def _load_prompt(args) -> str:
    if args.prompt and args.prompt_file:
        raise DelegationError("invalid_prompt", "Use either --prompt or --prompt-file, not both.")
    if args.prompt_file:
        path = Path(args.prompt_file).expanduser()
        try:
            return path.read_text(encoding="utf-8")
        except OSError as exc:
            raise DelegationError("prompt_file_unreadable", f"Cannot read {path}: {exc}") from exc
    return args.prompt or ""


def _result_payload(task: dict, *, chat_url: str = "", duration_ms: int | None = None) -> dict:
    result = task.get("result") or {}
    payload = {
        "ok": task.get("status") == "completed",
        "task_id": task.get("task_id"),
        "status": task.get("status"),
        "project": task.get("project"),
        **({"worktree": task["worktree"]} if task.get("worktree") else {}),
        "summary": result.get("summary", ""),
        "changed_files": result.get("changed_files", []),
        "commands": result.get("commands", []),
        "tests": result.get("tests", {}),
        "evidence": result.get("evidence", []),
        "blockers": result.get("blockers", []),
        "questions": result.get("questions", []),
        "risk_points": result.get("risk_points", []),
        "acceptance_passed": result.get("acceptance_passed"),
        "acceptance_attempts": task.get("acceptance_attempts"),
        "chat_url": chat_url,
        "error": task.get("error") or "",
    }
    if duration_ms is not None:
        payload["duration_ms"] = duration_ms
    return payload


def send_trigger(page, task_id, project, *, ego, claim_key=None):
    trigger = _trigger_prompt(task_id, project, claim_key=claim_key)
    if ego:
        page.send(task_id, trigger)
    else:
        page.send_prompt(trigger, mention_app=True)


def _continue_prompt(task_id: str, project: str) -> str:
    return (
        f'继续当前委派任务 task_id="{task_id}"（project="{project}"）。'
        f'如需找回租约可调用 `get_pending_task`（task_id="{task_id}", project="{project}"，幂等返回原 lease_token）；'
        "请从上次进度继续执行剩余工作与最小验证，完成后务必调用 `report_task_done`"
        f'（task_id="{task_id}", project="{project}" 及 lease_token）提交完整结果，不要在未汇报前停止。'
    )


def send_continue(page, task_id, project, *, ego):
    prompt = _continue_prompt(task_id, project)
    if ego:
        page.send(task_id, prompt, preserve_consents=True)
    else:
        page.send_prompt(prompt, mention_app=False)


def resolve_max_continues(directory, args) -> int:
    """Explicit --max-continues wins; otherwise follow the shared auto_continue config."""
    raw = getattr(args, "max_continues", None)
    if raw is not None:
        return max(0, int(raw))
    from .config import load_config

    cfg = load_config(directory)
    if not cfg["auto_continue"]:
        return 0
    return max(1, int(cfg["auto_continue_max"]))


def _enqueue_options(args):
    return dict(title=args.title or "", ttl=max(600.0, float(args.timeout) + 300.0),
                acceptance=list(args.acceptance or []), acceptance_timeout_sec=int(args.acceptance_timeout or 180),
                max_acceptance_attempts=int(args.max_acceptance_attempts or 3))


def _check_legacy_session(store, task_id):
    # 旧入口只续接/关闭旧任务，不能用 task_id 绕开回执的审核与返工上限。
    with store.tx() as db:
        if (db.execute("SELECT 1 FROM sqlite_master WHERE name='delegation_receipts'").fetchone()
                and db.execute('SELECT 1 FROM delegation_receipts WHERE task_id=?', (task_id,)).fetchone()):
            raise DelegationError('receipt_required', '此任务请使用原宿主会话的回执操作。')


def run_delegate(directory: Path, args) -> int:
    as_json = bool(getattr(args, "json", False))
    started = time.monotonic()
    directory = Path(directory)
    projects_path = directory / "projects.json"
    if not projects_path.is_file():
        return _error(EXIT_LOCAL_ERROR, "state_not_initialized", "Run `gemini-connect init` first.", as_json)
    ego = args.browser == "ego"
    raw_max_continues = getattr(args, "max_continues", None)
    if raw_max_continues is not None and raw_max_continues < 0:
        return _error(EXIT_LOCAL_ERROR, "invalid_options", "--max-continues must be >= 0.", as_json)
    from .delegate_receipt_cli import receipt_mode, run_receipt

    try:
        use_receipt = receipt_mode(args)
    except DelegationError as exc:
        return _error(EXIT_LOCAL_ERROR, exc.reason, str(exc), as_json)
    if args.continue_task is not None or args.finish is not None:
        if (not ego or args.fresh_tab or args.new_chat or args.no_wait or args.no_browser
                or args.force or (args.continue_task is not None and args.finish is not None)
                or not (args.continue_task or args.finish)):
            return _error(EXIT_LOCAL_ERROR, "invalid_session_options", "续接或结束任务需使用 --browser ego，不能强制替换、另开会话或仅入队。", as_json)
    expected_cid = None
    if not use_receipt and (getattr(args, 'workspace', None) or getattr(args, 'host', None)):
        from .workspace_init import readiness

        if not (args.workspace and args.host and args.project) or args.app_name or args.force:
            return _error(EXIT_LOCAL_ERROR, 'invalid_workspace_options', '需要工作区、宿主及项目，禁止替换绑定。', as_json)
        check = readiness(directory, args)
        if not check['ok']:
            return _error(EXIT_NEEDS_HUMAN, 'workspace_not_ready', ', '.join(check['blockers']), as_json)
        expected_cid = check['cid']
    ego_page = None
    try:
        prompt = _load_prompt(args)
        projects = Projects(projects_path, None if os.name == "nt" else Path("/"), directory)
        workspace = getattr(args, 'workspace', None)
        try:
            target = workspace.expanduser().resolve(strict=True) if workspace else None
            project, _spec, checkout = projects.select(args.project, str(target) if target else None)
            if target is not None:
                projects.checkout_identity(project, target)
        except (OSError, ValueError, subprocess.SubprocessError):
            if not workspace:
                raise
            raise DelegationError('worktree_unavailable',
                                  '请用 git worktree list --porcelain 核对项目和工作树路径，再运行 readiness。') from None
        store = Store(directory / "control.sqlite3", note_instance="delegate-cli")
        bus = DelegationBus(store, directory, projects)
        from .connector_store import connector_name
        app_name = args.app_name or connector_name(directory, project)
        if use_receipt:
            return run_receipt(directory, args, bus, checkout, app_name, prompt, started)
        if ego and not (args.no_wait or args.no_browser):
            from .delegate_ego import EgoPage
            if args.continue_task or args.finish:
                _check_legacy_session(store, args.continue_task or args.finish)
            ego_page = EgoPage(directory, project, app_name, args.ui_mode, args.continue_task or args.finish)
            if args.finish:
                ego_page.finish()
                _print({"ok": True, "finished": args.finish}, as_json)
                return EXIT_COMPLETED
        task = bus.enqueue(
            project,
            prompt,
            force=bool(args.force),
            expected_cid=expected_cid,
            worktree=checkout if workspace else None,
            **_enqueue_options(args),
        )
    except HumanBlock as exc:
        return _error(EXIT_NEEDS_HUMAN, exc.reason, str(exc), as_json)
    except DelegationError as exc:
        return _error(EXIT_LOCAL_ERROR, exc.reason, str(exc), as_json)
    except (ValueError, OSError, sqlite3.Error) as exc:
        return _error(EXIT_LOCAL_ERROR, "local_error", str(exc), as_json)

    if args.no_wait or args.no_browser:
        queued_name = app_name
        payload = {
            "ok": True,
            "task_id": task["task_id"],
            "status": task["status"],
            "project": task["project"],
            "checkout": str(checkout),
            **({"worktree": task["worktree"]} if task.get("worktree") else {}),
            "connector": queued_name,
            "next": (
                "Open a Gemini web Task chat, mention @"
                + queued_name
                + ", and send: "
                + _trigger_prompt(task["task_id"], task["project"])
            )
            if args.no_browser
            else "Task queued. Open a Gemini web Task chat and mention @"
            + queued_name
            + " to let it claim the task.",
        }
        _print(payload, as_json)
        return EXIT_COMPLETED

    runtime = read_json(directory / "runtime.json", {})
    if not runtime or not runtime.get("port"):
        bus.cancel(task["task_id"], status="cancelled", reason="service unavailable")
        return _error(
            EXIT_SERVICE_UNAVAILABLE,
            "service_unavailable",
            "The local Gemini Connect daemon is not running; start `gemini-connect serve` first.",
            as_json,
        )

    page = None
    client = None
    try:
        if ego_page:
            page = ego_page
        else:
            from .delegate_browser import CdpClient
            from .delegate_sessions import SessionStore, make_record, plan_session

            client = CdpClient(args.cdp_port, timeout=10.0)
            page = GeminiPage(client, app_name=app_name, ui_mode=args.ui_mode)
            sessions = SessionStore(directory)
            record = None if args.fresh_tab else sessions.get(project)
            targets = client.list_targets() if record is not None else []
            plan = plan_session(record, targets, fresh_tab=args.fresh_tab)
            page.open_or_resume(plan.target, navigate=plan.action == "navigate" or args.new_chat)
            if page.target_id and page.ws_url:
                sessions.put(project, make_record(
                    target_id=page.target_id, ws_url=page.ws_url, cdp_port=args.cdp_port,
                    connector_name=app_name, chat_url=page.chat_url(),
                ))
        turn_started_wall = time.time()
        send_trigger(page, task["task_id"], project, ego=bool(ego_page))
        chat_url = page.chat_url()

        max_continues = resolve_max_continues(directory, args)
        continues_used = 0
        grace_budget = Budget().grace
        grace_deadline = None
        deadline = time.monotonic() + max(30.0, float(args.timeout))
        block = None
        while time.monotonic() < deadline:
            current = bus.wait(task["task_id"], timeout=2.0, poll=0.5)
            if current.get("status") in TERMINAL:
                task = current
                break
            try:
                block = page.detect_block()
            except CdpError:
                block = None
            if block:
                break
            current = bus.get(task["task_id"])
            if current.get("status") in TERMINAL:
                task = current
                break
            if getattr(page, "page_ended", False):
                cid = current.get("claimed_by") or ""
                events = (
                    bus.observation_signals(task["task_id"], project, cid)
                    if cid
                    else {"denied": False, "accepting": False}
                )
                in_exempt_stage = (
                    current.get("status") not in ("claimed", "running")
                    or events["accepting"]
                    or current.get("acceptance_attempts", 0) > 0
                    or (bool(cid) and bus.has_active_tool_call(project, cid))
                    or (bool(cid) and bus.has_pending_approval(project, cid))
                )
                if in_exempt_stage:
                    grace_deadline = None
                    continue
                can_continue = (
                    continues_used < max_continues
                    and not events["denied"]
                    and bool(cid)
                    and bus.latest_tool_activity(project, cid, since=turn_started_wall) is not None
                )
                if can_continue:
                    continues_used += 1
                    turn_started_wall = time.time()
                    grace_deadline = None
                    send_continue(page, task["task_id"], project, ego=bool(ego_page))
                    continue
                if grace_deadline is None:
                    grace_deadline = time.monotonic() + grace_budget
                if time.monotonic() >= grace_deadline:
                    task = bus.cancel(
                        task["task_id"],
                        status="timed_out",
                        reason="grace_timeout",
                    )
                    break
            else:
                grace_deadline = None
        else:
            task = bus.cancel(
                task["task_id"],
                status="timed_out",
                reason=f"Delegate CLI timed out after {args.timeout}s.",
            )

        if block:
            if block == "rate_limited":
                task = bus.cancel(task["task_id"], status="rate_limited", reason=block)
            else:
                task = bus.cancel(task["task_id"], status="needs_human", reason=block)

        chat_url = page.chat_url() or chat_url
        if client and page.target_id and page.ws_url:
            sessions.touch(project, chat_url=chat_url, connector_name=app_name)
        code = _STATUS_EXIT.get(task.get("status"), EXIT_FAILED)
        payload = _result_payload(
            task,
            chat_url=chat_url,
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        _print(payload, as_json)
        return code
    except HumanBlock as exc:
        status = "rate_limited" if exc.block == "rate_limited" else "needs_human"
        current = bus.cancel(task["task_id"], status=status, reason=exc.block)
        payload = _result_payload(current, duration_ms=int((time.monotonic() - started) * 1000))
        _print(payload, as_json)
        return _STATUS_EXIT[status]
    except CdpError as exc:
        current = bus.cancel(task["task_id"], status="needs_human", reason=exc.reason)
        payload = _result_payload(current, duration_ms=int((time.monotonic() - started) * 1000))
        payload["reason"] = exc.reason
        payload["detail"] = exc.detail
        _print(payload, as_json)
        return EXIT_CDP_UNAVAILABLE
    except KeyboardInterrupt:
        bus.cancel(task["task_id"], status="cancelled", reason="owner interrupted")
        raise
    finally:
        if client is not None:
            client.close()
