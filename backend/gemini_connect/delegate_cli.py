"""`gemini-connect delegate` — enqueue a task and drive a new Gemini web chat."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from .control_store import Store
from .delegation import DelegationBus, DelegationError, TERMINAL
from .delegate_browser import CdpError, GeminiPage, HumanBlock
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


def _trigger_prompt(task_id: str, project: str) -> str:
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


def run_delegate(directory: Path, args) -> int:
    as_json = bool(getattr(args, "json", False))
    started = time.monotonic()
    directory = Path(directory)
    projects_path = directory / "projects.json"
    if not projects_path.is_file():
        return _error(EXIT_LOCAL_ERROR, "state_not_initialized", "Run `gemini-connect init` first.", as_json)
    try:
        prompt = _load_prompt(args)
        projects = Projects(projects_path, None if os.name == "nt" else Path("/"), directory)
        project, _spec, checkout = projects.select(args.project)
        store = Store(directory / "control.sqlite3", note_instance="delegate-cli")
        bus = DelegationBus(store, directory, projects)
        task = bus.enqueue(
            project,
            prompt,
            title=args.title or "",
            force=bool(args.force),
            ttl=max(600.0, float(args.timeout) + 300.0),
            acceptance=list(args.acceptance or []),
            acceptance_timeout_sec=int(args.acceptance_timeout or 180),
            max_acceptance_attempts=int(args.max_acceptance_attempts or 3),
        )
    except DelegationError as exc:
        return _error(EXIT_LOCAL_ERROR, exc.reason, str(exc), as_json)
    except (ValueError, OSError) as exc:
        return _error(EXIT_LOCAL_ERROR, "local_error", str(exc), as_json)

    if args.no_wait or args.no_browser:
        from .connector_store import connector_name

        queued_name = args.app_name or connector_name(directory, project)
        payload = {
            "ok": True,
            "task_id": task["task_id"],
            "status": task["status"],
            "project": task["project"],
            "checkout": str(checkout),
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
        from .connector_store import connector_name
        from .delegate_browser import CdpClient
        from .delegate_sessions import GEMINI_HOME, SessionStore, make_record, plan_session

        app_name = args.app_name or connector_name(directory, project)
        client = CdpClient(args.cdp_port, timeout=10.0)
        page = GeminiPage(client, app_name=app_name, ui_mode=args.ui_mode)
        sessions = SessionStore(directory)
        record = None if getattr(args, "fresh_tab", False) else sessions.get(project)
        targets = client.list_targets() if record is not None else []
        plan = plan_session(
            record,
            targets,
            fresh_tab=bool(getattr(args, "fresh_tab", False)),
        )
        page.open_or_resume(plan.target, navigate=plan.action == "navigate")
        if getattr(args, "new_chat", False) and plan.action != "create":
            # 保留标签但开新会话：回到 /app 首页，避免上下文继续累积。
            client.navigate(GEMINI_HOME)
            time.sleep(1.5)
            page.wait_ready()
        # 先落盘标签指针：即使后续发送失败/需要人工，下一次仍复用同一标签。
        if page.target_id and page.ws_url:
            sessions.put(
                project,
                make_record(
                    target_id=page.target_id,
                    ws_url=page.ws_url,
                    cdp_port=args.cdp_port,
                    connector_name=app_name,
                    chat_url=page.chat_url(),
                ),
            )
        page.send_prompt(_trigger_prompt(task["task_id"], task["project"]), mention_app=True)
        chat_url = page.chat_url()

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
        if page.target_id and page.ws_url:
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
        current = bus.cancel(task["task_id"], status="needs_human", reason=exc.block)
        payload = _result_payload(current, duration_ms=int((time.monotonic() - started) * 1000))
        _print(payload, as_json)
        return EXIT_NEEDS_HUMAN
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
        if page is not None:
            page.close()
        if client is not None:
            client.close()
