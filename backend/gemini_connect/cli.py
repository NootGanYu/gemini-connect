"""Owner command line for local project registration and service startup."""
import argparse
import contextlib
import errno
import json
import os
import re
import secrets
import queue
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import __version__
from .config import ensure_local_token, load_config, maybe_migrate_legacy_state
from .i18n import t
from .owner_auth import LOCAL_CONNECTION_ID, LOCAL_MCP_PATH
from .settings import port_number, read_json, state_dir, state_lock, validate_origin, write_json

EMPTY = {"default": None, "projects": {}}
NAME = re.compile(r"[a-zA-Z0-9_-]{1,64}")
TUNNEL_URL = re.compile(rb"https://[a-z0-9-]+\.trycloudflare\.com")


def config(directory):
    return read_json(directory / "projects.json", EMPTY)


def init(directory, *, announce=True):
    path = directory / "projects.json"
    if not path.exists():
        write_json(path, EMPTY)
    if announce:
        print(directory)


def registered_tasks(path):
    entries = json.loads(path.read_text(encoding="utf-8")) if path else {}
    if not isinstance(entries, dict):
        raise ValueError("The task file must contain an object keyed by task name.")
    for name, task in entries.items():
        if not NAME.fullmatch(name) or not isinstance(task, dict) or set(task) - {"argv", "timeout", "artifacts"}:
            raise ValueError(f"Invalid task configuration for {name!r}.")
        argv = task.get("argv")
        if not isinstance(argv, list) or not argv or any(not isinstance(arg, str) or "\0" in arg for arg in argv):
            raise ValueError(f"{name!r} requires a non-empty argv string array.")
        timeout = task.setdefault("timeout", 120)
        artifact_name = task.setdefault("artifacts", "outputs/{tag}")
        if not isinstance(artifact_name, str):
            raise ValueError(f"{name!r} requires a project-relative artifact path.")
        artifacts = Path(artifact_name)
        if type(timeout) is not int or not 1 <= timeout <= 3600 or artifacts.is_absolute() or ".." in artifacts.parts:
            raise ValueError(f"{name!r} requires a 1–3600 second timeout and a project-relative artifact path.")
    return entries


def edit_projects(directory, args):
    from .files import build_path_guard
    from .workspace_admin import revoke_workspace_access, workspace_root

    registry = config(directory)
    projects = registry["projects"]
    if args.command == "add":
        guard, protected = build_path_guard(None if os.name == "nt" else Path("/"), directory)
        if os.name == "nt":
            from .platform_files import validate_windows_path
            validate_windows_path(args.path)
        root = workspace_root(str(args.path.expanduser().absolute()), guard, protected, directory=directory)
        name = args.name or re.sub(r"[^a-zA-Z0-9_-]+", "-", root.name).strip("-") or "project"
        if not NAME.fullmatch(name):
            raise ValueError(t("workspace.id_format", directory=directory))
        if name in projects and not args.replace:
            raise ValueError(t("desktop.workspace_already_registered", directory=directory, name=name))
        reset_access = name not in projects
        for other, spec in projects.items():
            other_root = Path(spec["root"])
            if other != name and (root.is_relative_to(other_root) or other_root.is_relative_to(root)):
                raise ValueError(t("desktop.workspace_overlap", directory=directory, name=other))
        projects[name] = {
            "root": str(root), "instructions": [], "tasks": registered_tasks(args.tasks_file),
        }
        if args.default or registry["default"] is None:
            registry["default"] = name
    else:
        name = args.name
        if name not in projects:
            raise ValueError(t("workspace.not_found", directory=directory, project_id=name))
        reset_access = True
        del projects[name]
        if registry["default"] == name:
            registry["default"] = next(iter(projects), None)
    # Removed IDs, including ones left behind by older versions, must start fresh.
    control_path = directory / "control.sqlite3"
    if reset_access and control_path.is_file():
        from .control_store import Store
        try:
            store = Store(control_path)
            with store.tx() as db:
                revoke_workspace_access(store, db, name)
        except sqlite3.Error as exc:
            raise ValueError(t("desktop.workspace_revoke_failed", directory=directory, name=name, detail=exc)) from exc
    write_json(directory / "projects.json", registry)
    if args.command != "add":
        # 删除项目时同步清理项目级连接凭据与常驻标签指针，避免悬挂。
        from .connector_store import remove_connector, remove_project_binding
        from .delegate_sessions import SessionStore

        remove_project_binding(directory, name)
        remove_connector(directory, name)
        SessionStore(directory).remove(name)
    return name


def _find_cloudflared():
    found = shutil.which("cloudflared")
    if found:
        return found
    if os.name == "nt":
        candidates = [
            Path(sys.executable).resolve().parents[1] / "bin" / "cloudflared.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "GeminiConnect" / "install" / "bin" / "cloudflared.exe",
        ]
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
    return None


_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def quick_tunnel_protocol_args():
    """Transport flags for the Quick Tunnel, defaulting to TCP instead of QUIC.

    Quick Tunnels default to QUIC. Behind a TUN-mode proxy or a firewall that
    drops UDP to the Cloudflare edge, the tunnel keeps logging
    "failed to dial to edge with quic: timeout: no recent network activity" and
    never comes up, or dies minutes after connecting. TCP/443 (http2) survives
    those networks, so it is the default here. Set
    GEMINI_CONNECT_TUNNEL_PROTOCOL=quic to opt back into QUIC, or =auto to let
    cloudflared decide.
    """
    protocol = (os.environ.get("GEMINI_CONNECT_TUNNEL_PROTOCOL") or "http2").strip().casefold()
    if protocol in ("http2", "quic"):
        return ["--protocol", protocol]
    return []


def stop_tunnel_process(proc):
    """优雅终止 cloudflared 子进程。"""
    if proc is None:
        return
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def start_quick_tunnel_process(port, *, stop_event=None, directory=None):
    """静默启动 Cloudflare Quick Tunnel，返回 (origin_url, proc)。"""
    executable = _find_cloudflared()
    if executable is None:
        raise ValueError(t("desktop.missing_cloudflared", directory=directory))
    proc = subprocess.Popen(
        [executable, "tunnel", "--no-autoupdate", "--config", os.devnull,
         "--url", f"http://127.0.0.1:{port}", *quick_tunnel_protocol_args()],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        creationflags=_NO_WINDOW,
    )
    try:
        result = queue.Queue(maxsize=1)

        def drain():
            tail = b""
            reported = False
            while chunk := proc.stdout.read1(4096):
                if not reported:
                    tail = (tail + chunk)[-16384:]
                    match = TUNNEL_URL.search(tail)
                    if match:
                        result.put((match.group().decode(), None))
                        reported = True
            if not reported:
                result.put((None, tail[-500:].decode(errors="replace")))

        threading.Thread(target=drain, daemon=True).start()
        deadline = time.monotonic() + 45
        while True:
            if stop_event is not None and stop_event.is_set():
                raise InterruptedError(t("desktop.quick_tunnel_cancelled", directory=directory))
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ValueError(t("desktop.quick_tunnel_timeout", directory=directory))
            try:
                url, error = result.get(timeout=min(remaining, 0.1) if stop_event is not None else remaining)
                break
            except queue.Empty:
                continue
        if error is not None:
            if "429" in error or "Too Many Requests" in error:
                raise ValueError(t("desktop.quick_tunnel_rate_limit", directory=directory))
            raise ValueError(t("desktop.quick_tunnel_no_url", directory=directory, detail=error.strip()))
        return url, proc
    except BaseException:
        stop_tunnel_process(proc)
        raise


def start_named_tunnel_process(token, origin, port, *, directory=None):
    """静默启动 Cloudflare Named Tunnel，返回 (validated_origin, proc)。"""
    cleaned_token = (token or "").strip()
    if not cleaned_token:
        raise ValueError(t("desktop.named_tunnel_missing_token", directory=directory))
    validated = validate_origin(origin, port)
    if not validated.startswith("https://"):
        raise ValueError(t("desktop.named_tunnel_missing_origin", directory=directory))
    executable = _find_cloudflared()
    if executable is None:
        raise ValueError(t("desktop.named_tunnel_missing_cloudflared", directory=directory))
    env = os.environ.copy()
    env["TUNNEL_TOKEN"] = cleaned_token
    proc = subprocess.Popen(
        [executable, "tunnel", "--no-autoupdate", "run"],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        creationflags=_NO_WINDOW,
    )
    try:
        tail = bytearray()

        def drain():
            while chunk := proc.stdout.read1(4096):
                tail.extend(chunk)
                if len(tail) > 8192:
                    del tail[:-8192]

        threading.Thread(target=drain, daemon=True).start()
        deadline = threading.Event()
        for _ in range(15):
            if proc.poll() is not None:
                detail = tail[-500:].decode(errors="replace").strip()
                if not detail:
                    detail = t("desktop.named_tunnel_exit_code", directory=directory, code=proc.returncode)
                raise ValueError(t("desktop.named_tunnel_failed", directory=directory, detail=detail))
            deadline.wait(0.1)
        return validated, proc
    except BaseException:
        stop_tunnel_process(proc)
        raise


@contextlib.contextmanager
def quick_tunnel(port):
    url, proc = start_quick_tunnel_process(port)
    try:
        yield url, proc
    finally:
        stop_tunnel_process(proc)


@contextlib.contextmanager
def named_tunnel(token, origin, port):
    """启动 Cloudflare Named Tunnel，配合固定 HTTPS 域名使用，避免重启换址。"""
    validated, proc = start_named_tunnel_process(token, origin, port)
    try:
        yield validated, proc
    finally:
        stop_tunnel_process(proc)


def _resolve_tunnel_context(mode, args, port, cfg=None):
    cfg = cfg or {}
    cfg_origin = cfg.get("origin") if cfg.get("remote_enabled") else None
    cfg_token = cfg.get("tunnel_token") if cfg.get("proxy_mode") == "cloudflare_named" else None
    origin_arg = getattr(args, "origin", None) or os.environ.get("GEMINI_CONNECT_ORIGIN") or cfg_origin
    token_arg = getattr(args, "tunnel_token", None) or os.environ.get("GEMINI_CONNECT_TUNNEL_TOKEN") or cfg_token
    if mode == "tunnel":
        if token_arg:
            return named_tunnel(token_arg, origin_arg, port)
        return quick_tunnel(port)
    return contextlib.nullcontext((validate_origin(origin_arg, port), None))


def run(directory, args, *, mode=None, on_ready=None, stop_event=None, external_tunnel=None):
    from .owner_auth import ensure_secret_url_token
    from .service import server

    directory = Path(directory)
    cfg = load_config(directory)
    run_mode = mode or args.command
    explicit_auth = getattr(args, "auth", None)
    auth_mode = explicit_auth or cfg["remote_auth"]
    if auth_mode not in ("oauth", "secret-url"):
        raise ValueError(f"Unsupported auth mode: {auth_mode!r}")
    origin_arg = getattr(args, "origin", None) or os.environ.get("GEMINI_CONNECT_ORIGIN")
    if getattr(args, "local_only", False):
        remote_enabled = False
    elif run_mode == "tunnel" or external_tunnel is not None:
        remote_enabled = True
    elif explicit_auth is not None or origin_arg:
        remote_enabled = True
    elif (directory / "config.json").is_file() or (directory / "desktop_prefs.json").is_file():
        remote_enabled = bool(cfg["remote_enabled"])
    else:
        remote_enabled = False

    preferred_port = args.port if args.port is not None else (
        None if os.environ.get("GEMINI_CONNECT_PORT") else cfg["local_port"]
    )
    port = port_number(preferred_port)
    with state_lock(directory), socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if not (directory / "projects.json").exists():
            init(directory)
        option = socket.SO_EXCLUSIVEADDRUSE if os.name == "nt" else socket.SO_REUSEADDR
        listener.setsockopt(socket.SOL_SOCKET, option, 1)
        bind_deadline = time.monotonic() + 3.0
        explicit_port = args.port is not None or bool(os.environ.get("GEMINI_CONNECT_PORT"))
        can_fallback = not explicit_port and external_tunnel is None
        while True:
            try:
                listener.bind(("127.0.0.1", port))
                break
            except OSError as exc:
                winerr = getattr(exc, "winerror", None)
                errno_val = getattr(exc, "errno", None)
                is_acces = winerr == 10013
                is_inuse = winerr == 10048 or errno_val == errno.EADDRINUSE
                if not (is_acces or is_inuse):
                    raise
                if stop_event is not None and stop_event.is_set():
                    raise
                if is_acces or time.monotonic() >= bind_deadline:
                    if not can_fallback:
                        raise
                    listener.bind(("127.0.0.1", 0))
                    fallback_port = listener.getsockname()[1]
                    print(
                        f"Default port {port} unavailable ({exc}); falling back to 127.0.0.1:{fallback_port}",
                        file=sys.stderr,
                        flush=True,
                    )
                    port = fallback_port
                    break
                time.sleep(0.2)
        listener.listen(128)
        tunnel = (
            contextlib.nullcontext(external_tunnel)
            if external_tunnel is not None
            else (
                contextlib.nullcontext((f"http://127.0.0.1:{port}", None))
                if not remote_enabled
                else _resolve_tunnel_context(run_mode, args, port, cfg=cfg)
            )
        )
        with tunnel as (origin, cloudflared):
            nonce = secrets.token_urlsafe(24)
            local_token = ensure_local_token(directory)
            secret_token = (
                ensure_secret_url_token(directory)
                if (remote_enabled and auth_mode == "secret-url")
                else None
            )
            mcp_path = (
                f"/mcp/{secret_token}"
                if (remote_enabled and secret_token)
                else ("/mcp" if remote_enabled else "")
            )
            service = server(
                directory,
                port,
                origin,
                power=args.enable_power,
                plugins=[] if args.no_plugins else args.plugin,
                nonce=nonce,
                auth_mode=auth_mode,
                secret_token=secret_token,
                approval_wait=getattr(args, "approval_wait", None),
                remote_enabled=remote_enabled,
                local_token=local_token,
            )
            local_channel = {
                "enabled": True,
                "path": LOCAL_MCP_PATH,
                "url": f"http://127.0.0.1:{port}{LOCAL_MCP_PATH}",
                "connectionId": LOCAL_CONNECTION_ID,
                "approvalMode": cfg["local_cli_approval"],
            }
            runtime = directory / "runtime.json"
            write_json(runtime, {
                "parallelDelegation": 1,
                "port": port,
                "origin": origin,
                "nonce": nonce,
                "remoteEnabled": remote_enabled,
                "authMode": auth_mode,
                "mcpPath": mcp_path,
                "localChannel": local_channel,
                "webFileCards": cfg["web_file_cards"],
            })
            if on_ready is not None:
                on_ready(origin, service, mcp_path, auth_mode)
            # Only spawn a lifecycle watcher for tunnels this process owns. When an
            # external tunnel is reused (desktop controller restart / secret
            # rotation) its watcher already lives in the controller; spawning one
            # here would leak a daemon thread per restart.
            if cloudflared and external_tunnel is None:
                def watch():
                    if hasattr(cloudflared, "wait"):
                        cloudflared.wait()
                    elif hasattr(cloudflared, "is_running"):
                        while cloudflared.is_running():
                            time.sleep(0.05)
                    service.should_exit = True

                threading.Thread(target=watch, daemon=True).start()
            if stop_event is not None:
                stopped_run = threading.Event()

                def watch_stop():
                    stop_event.wait()
                    service.should_exit = True
                    if not stopped_run.wait(timeout=2.0):
                        service.force_exit = True

                threading.Thread(target=watch_stop, daemon=True).start()
            try:
                print(f"Local MCP endpoint: {local_channel['url']}", flush=True)
                if remote_enabled:
                    print(f"MCP endpoint: {origin}{_display_endpoint(mcp_path, secret_token)}", flush=True)
                service.run(sockets=[listener])
            finally:
                if stop_event is not None:
                    stopped_run.set()
                runtime.unlink(missing_ok=True)


def run_app(directory, args):
    """一体化托管模式：由桌面伴侣界面统一控制本机与远程服务启动、停止与认证模式。"""
    from .desktop_ui import DesktopServiceController, SingleInstanceGuard, run_desktop_companion

    guard = SingleInstanceGuard(directory)
    if not guard.acquire():
        guard.signal_existing()
        return

    patch = {}
    if args.mode is not None:
        patch["mode"] = args.mode
    if args.auth is not None:
        patch["remote_auth"] = args.auth
    if args.origin is not None:
        patch["origin"] = args.origin
    if args.tunnel_token is not None:
        patch["tunnel_token"] = args.tunnel_token
    if args.port is not None:
        patch["local_port"] = args.port

    runtime_opts = {
        "noPlugins": bool(args.no_plugins),
        "plugins": list(args.plugin or []),
        "enablePower": bool(args.enable_power),
    }
    controller = DesktopServiceController(directory, {**patch, **runtime_opts})
    if not args.no_autostart:
        controller.start(patch if patch else None)
    try:
        run_desktop_companion(
            directory,
            controller=controller,
            use_tray=not args.no_tray,
            start_hidden=args.start_hidden,
            on_shutdown=controller.stop,
        )
    finally:
        controller.stop()
        guard.release()


def approve(directory, ticket):
    from .owner_auth import OwnerAuth

    runtime = read_json(directory / "runtime.json", {})
    if not runtime:
        raise ValueError("Start the service and open the connector approval page first.")
    auth = OwnerAuth(directory / "owner.sqlite3", runtime["origin"], "registered project permissions")
    if not auth.approve(ticket):
        raise ValueError("Invalid or expired owner approval code.")
    print("Approved. Return to the browser and select Continue.")


def _run_cli_integration(directory: Path, args) -> None:
    from .cli_integration import gemini_cli_status, install_gemini_cli, uninstall_gemini_cli

    action = args.cli_action
    if action == "install":
        result = install_gemini_cli(
            directory,
            settings_path=args.settings_path,
            port=args.port,
            server_name=args.server_name,
            rotate_token=args.rotate_token,
        )
    elif action == "status":
        result = gemini_cli_status(
            directory,
            settings_path=args.settings_path,
            port=args.port,
            server_name=args.server_name,
        )
    else:
        result = uninstall_gemini_cli(
            directory,
            settings_path=args.settings_path,
            server_name=args.server_name,
        )

    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return

    if action == "install":
        key = {
            "installed": "cli_integration.installed",
            "updated": "cli_integration.updated",
            "unchanged": "cli_integration.unchanged",
        }.get(result["action"], "cli_integration.installed")
        print(
            t(
                key,
                directory=directory,
                server_name=result["server_name"],
                endpoint=result["endpoint"],
                settings_path=result["settings_path"],
            )
        )
        if result.get("restart_required"):
            print(
                t(
                    "cli_integration.restart_required",
                    directory=directory,
                ),
                file=sys.stderr,
                flush=True,
            )
    elif action == "uninstall":
        key = "cli_integration.removed" if result["removed"] else "cli_integration.not_configured"
        print(
            t(
                key,
                directory=directory,
                server_name=result["server_name"],
                settings_path=result["settings_path"],
            )
        )
    else:
        if result["status"] == "synced":
            print(
                t(
                    "cli_integration.status_synced",
                    directory=directory,
                    server_name=result["server_name"],
                    endpoint=result["endpoint"],
                    settings_path=result["settings_path"],
                )
            )
        elif result["status"] == "out_of_sync":
            print(
                t(
                    "cli_integration.status_out_of_sync",
                    directory=directory,
                    server_name=result["server_name"],
                    endpoint=result["endpoint"],
                    settings_path=result["settings_path"],
                    reasons=", ".join(result.get("reasons") or []),
                )
            )
        else:
            print(
                t(
                    "cli_integration.not_configured",
                    directory=directory,
                    server_name=result["server_name"],
                    settings_path=result["settings_path"],
                )
            )


def _run_autostart(directory: Path, args, parser) -> None:
    from .autostart import autostart_status, install_autostart, uninstall_autostart

    action = args.autostart_action
    if action == "install":
        result = install_autostart(directory, label=args.label, port=args.port)
    elif action == "status":
        result = autostart_status(directory, label=args.label, port=args.port)
    else:
        result = uninstall_autostart(directory, label=args.label)

    # Windows 使用 Run 键，没有 plist 路径；用注册表键名代替展示。
    location = result.get("plist_path") or result.get("registry_key") or result["label"]

    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    elif not result["supported"]:
        print(result["message"])
        if result.get("docs_hint"):
            print(result["docs_hint"])
    elif action == "install":
        print(
            t(
                "autostart.installed",
                directory=directory,
                label=result["label"],
                plist_path=location,
            )
        )
    elif action == "uninstall":
        key = "autostart.removed" if result["removed"] else "autostart.not_installed"
        print(
            t(
                key,
                directory=directory,
                label=result["label"],
                plist_path=location,
            )
        )
    else:
        key = {
            "active": "autostart.status_active",
            "installed_not_loaded": "autostart.status_installed_not_loaded",
            "out_of_sync": "autostart.status_out_of_sync",
            "corrupted": "autostart.status_corrupted",
            "not_installed": "autostart.not_installed",
        }.get(result["status"], "autostart.not_installed")
        print(
            t(
                key,
                directory=directory,
                label=result["label"],
                plist_path=location,
            )
        )

    if action == "install" and not result["supported"]:
        parser.exit(1)


def _run_connector(directory: Path, args) -> None:
    from .connector_setup import (
        ConnectorError,
        copy_to_clipboard,
        full_url,
        list_connectors,
        remove_connector,
        retire_legacy,
        setup_project_connector,
        verify_connector,
    )

    action = args.connector_action
    try:
        if action == "list":
            rows = list_connectors(directory)
            if args.json:
                print(json.dumps(rows, indent=2, ensure_ascii=False))
            elif not rows:
                print("No project connectors configured. Run `gemini-connect connector setup <project>`.")
            else:
                for row in rows:
                    status = row["lastVerify"] or "unverified"
                    print(f"{row['project']}\t{row['name']}\t{row['urlRedacted']}\t{status}")
            return
        if action == "setup":
            result = setup_project_connector(
                directory,
                args.project,
                name=args.name,
                new_token=bool(args.new_token),
                rotate=bool(args.rotate),
                open_page=not args.no_open,
                auto_submit=not args.no_submit,
                cdp_port=args.cdp_port,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                print(f"Connector: {result['name']}")
                print(f"URL: {result['redactedUrl']}")
                print(f"Copy the full URL with: gemini-connect connector url {args.project} --copy")
                automation = result.get("automation") or {}
                if automation.get("attempted"):
                    print(f"Automation: {automation.get('message')}")
                print(result["message"])
            return
        if action == "url":
            url = full_url(directory, args.project)
            if args.copy:
                copied = copy_to_clipboard(url)
                payload = {"ok": True, "project": args.project, "copied": copied}
                print(json.dumps(payload, indent=2, ensure_ascii=False) if args.json else (
                    "Full URL copied to the clipboard." if copied else "Clipboard unavailable; use `connector url` without --copy."
                ))
            else:
                from .connector_store import redact_token
                from urllib.parse import urlsplit as _split

                parts = _split(url)
                redacted = f"{parts.scheme}://{parts.netloc}/mcp/{redact_token(parts.path.rsplit('/', 1)[-1])}"
                print(json.dumps({"ok": True, "project": args.project, "url": redacted}, indent=2, ensure_ascii=False) if args.json else redacted)
            return
        if action == "verify":
            result = verify_connector(directory, args.project, cdp_port=args.cdp_port)
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                print(f"Verified connector {result['name']} for project {result['project']}.")
            return
        if action == "retire-legacy":
            result = retire_legacy(directory, confirm=bool(args.yes))
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                print(result["message"])
            return
        if action == "remove":
            result = remove_connector(directory, args.project)
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                print(f"Removed connector for {args.project}.")
                print(result["message"])
            return
    except ConnectorError as exc:
        payload = {"ok": False, "reason": exc.reason, "error": exc.detail or exc.reason}
        if getattr(args, "json", False):
            print(json.dumps(payload, indent=2, ensure_ascii=False))
        else:
            print(f"gemini-connect connector: {exc.detail or exc.reason}", file=sys.stderr)
        raise SystemExit(1) from exc


def _run_setup(directory: Path, args) -> None:
    from .proxy_wizard import apply_wizard_config, format_setup_summary, run_interactive_setup

    if args.mode is None:
        if args.json:
            # Keep stdout machine-readable: interactive prompts and summaries go
            # to stderr so `gemini-connect setup --json` emits exactly one JSON doc.
            def _stderr_input(prompt: str) -> str:
                print(prompt, end="", file=sys.stderr, flush=True)
                return input()

            result = run_interactive_setup(
                directory,
                input_fn=_stderr_input,
                output_fn=lambda line: print(line, file=sys.stderr),
                enable_probe=args.probe,
                local_port=args.port,
            )
            print(json.dumps(result, indent=2, ensure_ascii=False))
        else:
            result = run_interactive_setup(
                directory,
                enable_probe=args.probe,
                local_port=args.port,
            )
        return

    auth_mode = args.auth or "secret-url"
    if args.probe is not None:
        should_probe = args.probe
    else:
        should_probe = args.mode in ("self_hosted", "cloudflare_named")
    should_start_tunnel = bool(
        args.start_tunnel or (args.mode == "cloudflare_quick" and args.probe is True)
    )
    apply_kwargs = {
        "proxy_mode": args.mode,
        "origin": args.origin or "",
        "tunnel_token": args.tunnel_token or "",
        "remote_auth": auth_mode,
        "secret_token": args.secret,
        "rotate_secret": bool(args.rotate_secret),
        "template_kind": args.template,
        "probe": should_probe,
        "start_tunnel": should_start_tunnel,
    }
    # Only forward local_port when explicitly supplied, so omitting --port keeps
    # the saved value instead of clearing it (X-02 sentinel semantics).
    if args.port is not None:
        apply_kwargs["local_port"] = args.port
    result = apply_wizard_config(directory, **apply_kwargs)
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        for line in format_setup_summary(result):
            print(line)


def _print_doctor(result: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return
    print(f"Gemini Connect diagnostics: {'OK' if result.get('ok') else 'FAIL'}")
    for check in result.get("checks", []):
        print(f"[{check.get('status')}] {check.get('id')}: {check.get('detail')}")
    actions = result.get("nextActions", [])
    if actions:
        print("Next actions:")
        for action in actions:
            suffix = " (human)" if action.get("requiresHuman") else ""
            print(f"  - {action.get('command')}{suffix}")


def _print_status(result: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return
    daemon = result.get("daemon", {})
    projects = result.get("projects", {})
    remote = result.get("remote", {})
    print(f"Initialized: {result.get('initialized')}")
    print(f"Projects: {projects.get('count', 0)} (default: {projects.get('default')})")
    print(f"Daemon: {daemon.get('state')} on port {daemon.get('port')}")
    print(f"Remote: {'enabled' if remote.get('enabled') else 'disabled'} ({remote.get('auth')})")
    print(f"Connectors: {len(result.get('connectors', []))}")
    for action in result.get("nextActions", []):
        print(f"Next: {action.get('command')}")


def _print_plan(result: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return
    print(f"Onboarding project: {result.get('project')}")
    for step in result.get("steps", []):
        print(f"[{step.get('status')}] {step.get('id')}: {step.get('title')}")
    action = result.get("nextAction")
    if action:
        print(f"Next: {action.get('command')}")
        if action.get("howTo"):
            print(f"  {action.get('howTo')}")
    else:
        print("All onboarding steps are complete.")


def _print_apply(result: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return
    print(f"Onboarding step {result.get('step')}: {result.get('status')}")
    for path in result.get("changed", []):
        print(f"  changed: {path}")
    if result.get("howTo"):
        print(f"  {result.get('howTo')}")
    error = result.get("error")
    if error:
        print(f"  error: {error.get('code')}: {error.get('message')}")
    action = result.get("nextAction")
    if action:
        print(f"Next: {action.get('command')}")
    else:
        print("Onboarding is complete.")


def _display_endpoint(mcp_path: str, secret_token: str | None) -> str:
    """Redact the remote secret by default; opt in to the full URL explicitly."""
    if not secret_token:
        return mcp_path
    force_redact = os.environ.get("GEMINI_CONNECT_REDACT_ENDPOINT") == "1"
    show_full = os.environ.get("GEMINI_CONNECT_SHOW_SECRET_ENDPOINT") == "1" and not force_redact
    if show_full:
        return mcp_path
    from .connector_store import redact_token

    return f"/mcp/{redact_token(secret_token)}"


def terminate(_signal, _frame):
    # Uvicorn re-delivers handled signals after ASGI shutdown. Unwind the
    # outer lock, runtime metadata and tunnel cleanup on SIGTERM too.
    raise KeyboardInterrupt


class _DelegateJSONParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, json.dumps(dict(ok=False, exit_code=2, reason='invalid_arguments', detail=message)) + '\n')


def main(argv=None):
    params = sys.argv[1:] if argv is None else argv
    json_delegate = params and params[0] == 'delegate' and '--json' in params
    parser_type = _DelegateJSONParser if json_delegate else argparse.ArgumentParser
    parser = parser_type(prog="gemini-connect")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    from . import codex_host
    codex_host.arguments(commands.add_parser("codex", help="Codex 桌面后台派发与同会话通知"))
    commands.add_parser("init", help="Initialize local state")
    add = commands.add_parser("add", help="Register a trusted project directory")
    add.add_argument("path", type=Path)
    add.add_argument("--name")
    add.add_argument("--default", action="store_true")
    add.add_argument("--replace", action="store_true")
    add.add_argument("--tasks-file", type=Path)
    commands.add_parser("remove", help="Unregister a project").add_argument("name")
    commands.add_parser("projects", help="List registered projects")
    commands.add_parser("approve", help="Approve the OAuth link code shown in your browser").add_argument("code")
    install = commands.add_parser("install-host", help="Register the user-level browser native host")
    install.add_argument("--chrome-id", action="append", default=[], help="Chromium extension ID; repeat for multiple IDs")

    cli_cmd = commands.add_parser("cli", help="Manage one-click Gemini CLI local MCP integration")
    cli_sub = cli_cmd.add_subparsers(dest="cli_action", required=True)
    for sub_name, sub_help in (
        ("install", "Write or update the local channel entry in Gemini CLI settings.json"),
        ("status", "Check whether Gemini CLI is configured and synced with the local channel"),
        ("uninstall", "Remove the gemini-connect entry from Gemini CLI settings.json"),
    ):
        sub_parser = cli_sub.add_parser(sub_name, help=sub_help)
        sub_parser.add_argument("--settings-path", type=Path, default=None, help="Path to Gemini CLI settings.json")
        sub_parser.add_argument("--server-name", default="gemini-connect", help="MCP server name in settings.json")
        if sub_name in ("install", "status"):
            sub_parser.add_argument("--port", type=int, default=None, help="Override local daemon port")
        if sub_name == "install":
            sub_parser.add_argument("--rotate-token", action="store_true", help="Rotate the local Bearer token")
        sub_parser.add_argument("--json", action="store_true", help="Output result as JSON")

    autostart_cmd = commands.add_parser(
        "autostart", help="Manage background daemon autostart (macOS launchd, Windows Run key)"
    )
    autostart_sub = autostart_cmd.add_subparsers(dest="autostart_action", required=True)
    for sub_name, sub_help in (
        ("install", "Install and load background autostart for the local daemon"),
        ("status", "Check background autostart installation and runtime status"),
        ("uninstall", "Unload and remove background autostart"),
    ):
        sub_parser = autostart_sub.add_parser(sub_name, help=sub_help)
        sub_parser.add_argument("--label", default="com.geminiconnect.daemon", help="macOS LaunchAgent label (ignored on Windows)")
        if sub_name in ("install", "status"):
            sub_parser.add_argument("--port", type=int, default=None, help="Override local daemon port")
        sub_parser.add_argument("--json", action="store_true", help="Output result as JSON")

    connector_cmd = commands.add_parser(
        "connector", help="Manage per-project Gemini Custom MCP App connectors"
    )
    connector_sub = connector_cmd.add_subparsers(dest="connector_action", required=True)
    setup_connector = connector_sub.add_parser(
        "setup", help="Create or reuse a project-scoped connector and try to register it in Gemini"
    )
    setup_connector.add_argument("project", help="Registered project name")
    setup_connector.add_argument("--name", default=None, help="Connector display name in Gemini")
    setup_connector.add_argument("--new-token", action="store_true", help="Always mint a dedicated project token")
    setup_connector.add_argument("--rotate", action="store_true", help="Rotate the project token")
    setup_connector.add_argument("--no-open", action="store_true", help="Do not open the Gemini settings page")
    setup_connector.add_argument("--no-submit", action="store_true", help="Pre-fill only; never click Create/Save automatically")
    setup_connector.add_argument("--cdp-port", type=int, default=9222, help="Chrome DevTools remote debugging port")
    setup_connector.add_argument("--json", action="store_true", help="Output result as JSON")
    connector_sub.add_parser("list", help="List project connectors").add_argument("--json", action="store_true")
    connector_url = connector_sub.add_parser("url", help="Show or copy a project's MCP URL")
    connector_url.add_argument("project")
    connector_url.add_argument("--copy", action="store_true", help="Copy the full URL to the clipboard")
    connector_url.add_argument("--json", action="store_true")
    verify_connector = connector_sub.add_parser("verify", help="Check the connector appears in the Gemini @ menu")
    verify_connector.add_argument("project")
    verify_connector.add_argument("--cdp-port", type=int, default=9222)
    verify_connector.add_argument("--json", action="store_true")
    remove_connector = connector_sub.add_parser("remove", help="Forget a project connector and its token")
    remove_connector.add_argument("project")
    remove_connector.add_argument("--json", action="store_true")
    retire_legacy = connector_sub.add_parser(
        "retire-legacy", help="Revoke the legacy top-level secret URL (requires --yes)"
    )
    retire_legacy.add_argument("--yes", action="store_true", help="Confirm revocation of the legacy URL")
    retire_legacy.add_argument("--json", action="store_true")

    setup_cmd = commands.add_parser(
        "setup",
        help="Interactive or non-interactive proxy setup wizard (Cloudflare Tunnel or self-hosted Nginx/Caddy)",
    )
    setup_cmd.add_argument(
        "--mode",
        choices=("none", "cloudflare_quick", "cloudflare_named", "self_hosted"),
        default=None,
        help="Configure non-interactively with the chosen proxy mode (omit for interactive wizard)",
    )
    setup_cmd.add_argument("--origin", default=None, help="Public HTTPS origin (required for cloudflare_named and self_hosted)")
    setup_cmd.add_argument("--tunnel-token", default=None, help="Cloudflare Named Tunnel token")
    secret_group = setup_cmd.add_mutually_exclusive_group()
    secret_group.add_argument("--secret", default=None, help="Paste a custom 256-bit (>=32 char) secret URL token")
    secret_group.add_argument("--rotate-secret", action="store_true", help="Rotate the 256-bit secret URL token")
    setup_cmd.add_argument(
        "--auth",
        choices=("secret-url", "oauth"),
        default=None,
        help="Remote authentication mode (default: secret-url; optional advanced: oauth)",
    )
    setup_cmd.add_argument("--port", type=int, default=None, help="Preferred local daemon port to save in unified config")
    setup_cmd.add_argument(
        "--template",
        choices=("nginx", "caddy"),
        default=None,
        help="Render a minimal Nginx or Caddy reverse-proxy config template (self_hosted mode)",
    )
    probe_group = setup_cmd.add_mutually_exclusive_group()
    probe_group.add_argument("--probe", dest="probe", action="store_true", default=None, help="Run public /healthz connectivity probe")
    probe_group.add_argument("--no-probe", dest="probe", action="store_false", help="Skip public /healthz connectivity probe")
    setup_cmd.add_argument(
        "--start-tunnel",
        action="store_true",
        help="Launch a temporary tunnel during setup verification (cloudflare_quick / cloudflare_named)",
    )
    setup_cmd.add_argument("--json", action="store_true", help="Output structured JSON result")

    desktop = commands.add_parser("desktop", help="Launch the standalone desktop approval companion")
    desktop.add_argument("--no-tray", action="store_true", help="Close directly instead of minimizing to system tray")
    desktop.add_argument("--start-hidden", action="store_true", help="Start minimized in system tray")

    check = commands.add_parser("readiness", help="只读核对工作区与宿主的接入证据")
    workspace = commands.add_parser("workspace-init", help="初始化并验收指定工作区的 Gemini Web 接入")
    workspace.add_argument("action", choices=("prepare", "verify", "recover", "consume", "abandon", "cleanup"))
    workspace.add_argument("--task-id")
    workspace.add_argument("--background-id")
    workspace.add_argument("--output", type=Path, help="宿主通知指定的回执文件")
    for cmd in (check, workspace):
        cmd.add_argument("--workspace", type=Path, required=True)
        cmd.add_argument("--project")
        cmd.add_argument("--host", required=True, help="当前宿主环境标识（不是后台任务 ID）")
        cmd.add_argument("--require", choices=("read", "write"), default="read")
        cmd.add_argument("--browser", choices=("ego", "cdp"), default="ego")
        cmd.add_argument("--cdp-port", type=int, default=9222)
        cmd.add_argument("--json", action="store_true", help="默认输出 JSON")

    delegate = commands.add_parser(
        "delegate",
        help="Delegate a task to a new Gemini web chat through the Gemini Connect MCP task bus",
    )
    prompt_group = delegate.add_mutually_exclusive_group(required=True)
    prompt_group.add_argument("--prompt", help="Delegated task prompt")
    prompt_group.add_argument("--prompt-file", type=Path, help="Read the delegated task prompt from a UTF-8 file")
    prompt_group.add_argument("--finish", metavar="TASK_ID", help="结束已验收的 Ego 委派空间")
    prompt_group.add_argument("--receipt", choices=("prepare", "bind", "status", "notify", "recover", "review", "ack", "finish"),
                              help="操作本机工作区 Ego 回执，不派发任务")
    delegate.add_argument("--session-id", help="宿主会话标签（非凭证）")
    delegate.add_argument("--request-id", help="已准备的本机请求 ID")
    delegate.add_argument("--return-after-report", action="store_true",
                          help="仅在用户明确授权后使用。原任务成功上报后接回本次移交的 Ego 空间，不代替用户审批。")
    delegate.add_argument("--parallel", type=int, choices=range(2, 9), help="同一宿主计划的并行上限，仅用于 prepare")
    delegate.add_argument("--plan-ref", help="prepare 使用的非敏感计划标识")
    delegate.add_argument("--parent-request-id", help="prepare 返工时引用的父请求")
    delegate.add_argument("--background-id", help="bind 或 notify 使用的宿主后台任务 ID")
    delegate.add_argument("--output", type=Path, help="notify 读取的 <后台任务 ID>.output")
    delegate.add_argument("--exit-code", type=int, help="notify 核对的后台退出码")
    delegate.add_argument("--decision", choices=("accept", "rework", "takeover"), help="review 的审核结论")
    delegate.add_argument("--browser", choices=("cdp", "ego"), default="cdp", help="浏览器驱动；Ego 默认新建独立对话")
    delegate.add_argument("--continue", dest="continue_task", metavar="TASK_ID", help="仅在指定 Ego 任务的原对话中返工")
    delegate.add_argument("--project", default=None, help="Registered project name (defaults to the default project)")
    delegate.add_argument("--workspace", type=Path, help="按第一阶段契约复核工作区并绑定专属领取身份")
    delegate.add_argument("--host", help="与 readiness 一致的宿主环境")
    delegate.add_argument("--require", choices=("read", "write"), default="read")
    delegate.add_argument("--title", default="", help="Short task title for the task bus")
    delegate.add_argument("--wait", action="store_true", help="Wait for completion (default)")
    delegate.add_argument("--no-wait", action="store_true", help="Only enqueue the task and return")
    delegate.add_argument("--no-browser", action="store_true", help="Only enqueue; do not open or drive Gemini web")
    delegate.add_argument("--timeout", type=float, default=900.0, help="Overall wait timeout in seconds (default 900)")
    delegate.add_argument("--cdp-port", type=int, default=9222, help="Chrome DevTools remote debugging port")
    delegate.add_argument("--app-name", default=None, help="Gemini Custom MCP App mention name (defaults to the project connector)")
    delegate.add_argument("--ui-mode", choices=("task", "chat", "none"), default="task", help="Required Gemini UI mode")
    delegate.add_argument("--acceptance", action="append", default=[], metavar="CMD",
                          help="Server-side acceptance command; repeat for multiple checks")
    delegate.add_argument("--acceptance-timeout", type=int, default=180, help="Per acceptance command timeout")
    delegate.add_argument("--max-acceptance-attempts", type=int, default=3, help="Acceptance retry limit")
    delegate.add_argument("--max-continues", type=int, default=None, help="Auto-continue limit when Gemini pauses at turn tool-call budget (default: config auto_continue_max; 0 disables)")
    delegate.add_argument("--force", action="store_true", help="Cancel an active task for the same project")
    delegate.add_argument("--fresh-tab", action="store_true", help="Always open a new Gemini tab instead of reusing the project tab")
    delegate.add_argument("--new-chat", action="store_true", help="Keep the project tab but start a fresh Gemini chat")
    delegate.add_argument("--json", action="store_true", help="Output the task report as JSON")

    for name in ("serve", "tunnel", "app"):
        help_text = {
            "serve": "Serve MCP locally",
            "tunnel": "Serve MCP with Cloudflare HTTPS tunnel (temporary or named)",
            "app": "Start MCP service, HTTPS tunnel, and standalone desktop companion together",
        }[name]
        serve = commands.add_parser(name, help=help_text)
        serve.add_argument("--port", type=int)
        selected = serve.add_mutually_exclusive_group()
        selected.add_argument("--no-plugins", action="store_true")
        selected.add_argument("--plugin", action="append", help="Enable only the named installed plugins")
        serve.add_argument("--enable-power", action="store_true", help="Enable the optional Linux logind tools")
        serve.add_argument("--origin", help="Public HTTPS origin for reverse proxy or Cloudflare Named Tunnel")
        serve.add_argument(
            "--auth",
            choices=("oauth", "secret-url"),
            default=None,
            help="Remote authentication mode: 256-bit secret-url (default) or optional OAuth 2.1",
        )
        if name == "serve":
            serve.add_argument(
                "--local-only",
                action="store_true",
                help="Run only the local MCP channel (/mcp/local) with remote access disabled",
            )
        serve.add_argument(
            "--approval-wait",
            type=float,
            default=None,
            help="Seconds to wait for quick local approval before returning pending (0-45; env GEMINI_CONNECT_APPROVAL_WAIT_SECONDS)",
        )
        if name in ("tunnel", "app"):
            serve.add_argument("--tunnel-token", help="Cloudflare Named Tunnel token for a fixed HTTPS domain")
        if name == "app":
            serve.add_argument("--mode", choices=("tunnel", "serve"), default=None,
                               help="Run with Cloudflare tunnel or local/reverse-proxy serve mode (defaults to saved preference)")
            serve.add_argument("--no-autostart", action="store_true",
                               help="Open the desktop companion without auto-starting the MCP service")
            serve.add_argument("--no-tray", action="store_true", help="Close directly instead of minimizing to system tray")
            serve.add_argument("--start-hidden", action="store_true", help="Start minimized in system tray")

    doctor_cmd = commands.add_parser("doctor", help="Run read-only diagnostics and print the next configuration actions")
    doctor_cmd.add_argument("--json", action="store_true", help="Output the diagnostic report as JSON")
    doctor_cmd.add_argument("--strict", action="store_true", help="Exit 2 when the report contains failures")
    doctor_cmd.add_argument("--no-cdp", action="store_true", help="Skip the browser CDP reachability probe")
    doctor_cmd.add_argument("--cdp-port", type=int, default=9222, help="CDP port to probe (default 9222)")

    status_cmd = commands.add_parser("status", help="Show a lightweight daemon/config/project status")
    status_cmd.add_argument("--json", action="store_true", help="Output status as JSON")

    capabilities_cmd = commands.add_parser("capabilities", help="Describe the CLI capability surface for agents")
    capabilities_cmd.add_argument("--json", action="store_true", help="Output as JSON (the default)")

    onboard_cmd = commands.add_parser("onboard", help="Resumable agent-driven onboarding state machine")
    onboard_sub = onboard_cmd.add_subparsers(dest="onboard_action", required=True)
    onboard_plan = onboard_sub.add_parser("plan", help="Compute onboarding steps without writing state")
    onboard_plan.add_argument("--json", action="store_true", help="Output the plan as JSON")
    onboard_plan.add_argument("--project-path", type=Path, default=None, help="Project directory to register")
    onboard_plan.add_argument("--project-name", default=None, help="Project name to target")
    onboard_plan.add_argument("--cdp-port", type=int, default=9222, help="CDP port used by connector verification")

    onboard_apply = onboard_sub.add_parser("apply", help="Execute one onboarding step and return the next action")
    onboard_apply.add_argument("--json", action="store_true", help="Output the result as JSON")
    onboard_apply.add_argument("--step", default=None, help="Step id to execute (defaults to the first pending step)")
    onboard_apply.add_argument("--dry-run", action="store_true", help="Report the step without writing or spawning")
    onboard_apply.add_argument("--no-input", action="store_true", help="Never read stdin; return needs_input instead")
    onboard_apply.add_argument("--project-path", type=Path, default=None, help="Project directory to register")
    onboard_apply.add_argument("--project-name", default=None, help="Project name to target")
    onboard_apply.add_argument(
        "--mode",
        choices=("none", "cloudflare_quick", "cloudflare_named", "self_hosted"),
        default=None,
        help="Remote proxy mode for the remote_config step",
    )
    onboard_apply.add_argument("--origin", default=None, help="Public HTTPS origin (cloudflare_named / self_hosted)")
    onboard_apply.add_argument("--tunnel-token", default=None, help="Cloudflare Named Tunnel token")
    onboard_apply.add_argument("--auth", choices=("secret-url", "oauth"), default=None, help="Remote auth mode")
    onboard_apply.add_argument("--secret", default=None, help="Custom secret-url token")
    onboard_apply.add_argument("--rotate-secret", action="store_true", help="Rotate the secret-url token")
    onboard_apply.add_argument("--template", choices=("nginx", "caddy"), default=None, help="Reverse-proxy template")
    onboard_apply.add_argument("--port", type=int, default=None, help="Local daemon port")
    onboard_apply.add_argument("--cdp-port", type=int, default=9222, help="CDP port used by connector steps")
    onboard_apply.add_argument("--no-open", action="store_true", help="Do not open the Gemini settings page")
    onboard_apply.add_argument("--no-submit", action="store_true", help="Pre-fill only; never click Create/Save")
    onboard_apply.add_argument("--timeout", type=float, default=15.0, help="Seconds to wait for the daemon to become ready")
    argv = list(sys.argv[1:] if argv is None else argv)
    # Older installations issued 32-character base64url codes, including leading hyphens.
    if len(argv) == 2 and argv[0] == "approve" and re.fullmatch(r"-[A-Za-z0-9_-]{31}", argv[1]):
        argv.insert(1, "--")
    args = parser.parse_args(argv)
    directory = state_dir()
    os.umask(0o077)
    if args.command == "codex":
        result = codex_host.execute(directory, args)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if not result.get("ok"):
            parser.exit(2)
        return
    if args.command in ("readiness", "workspace-init"):
        from .workspace_init import execute

        result = execute(directory, args)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.command == "workspace-init" and not result["ok"]:
            parser.exit(2)
        return
    read_only = args.command in ("doctor", "status", "capabilities") or (
        args.command == "onboard"
        and (getattr(args, "onboard_action", None) == "plan" or bool(getattr(args, "dry_run", False)))
    )
    if not read_only:
        maybe_migrate_legacy_state(directory)
    try:
        if args.command == "projects":
            print(json.dumps(config(directory), indent=2, ensure_ascii=False))
        elif args.command == "approve":
            approve(directory, args.code)
        elif args.command == "install-host":
            from .install_host import install as register

            register(directory, args.chrome_id)
        elif args.command == "cli":
            _run_cli_integration(directory, args)
        elif args.command == "autostart":
            _run_autostart(directory, args, parser)
        elif args.command == "setup":
            _run_setup(directory, args)
        elif args.command == "connector":
            _run_connector(directory, args)
        elif args.command == "doctor":
            from .diagnostics import check_doctor

            result = check_doctor(directory, cdp_port=args.cdp_port, probe_cdp=not args.no_cdp)
            _print_doctor(result, args.json)
            if args.strict and not result.get("ok"):
                parser.exit(2)
        elif args.command == "status":
            from .diagnostics import check_status

            _print_status(check_status(directory), args.json)
        elif args.command == "capabilities":
            from .capabilities import build_capabilities

            print(json.dumps(build_capabilities(), indent=2, ensure_ascii=False))
        elif args.command == "onboard":
            from .onboard import OnboardOptions, apply as onboard_apply, plan as onboard_plan

            opts = OnboardOptions(
                project_path=args.project_path,
                project_name=args.project_name,
                mode=getattr(args, "mode", None),
                origin=getattr(args, "origin", None),
                tunnel_token=getattr(args, "tunnel_token", None),
                auth=getattr(args, "auth", None),
                secret=getattr(args, "secret", None),
                rotate_secret=bool(getattr(args, "rotate_secret", False)),
                template=getattr(args, "template", None),
                port=getattr(args, "port", None),
                cdp_port=int(args.cdp_port),
                no_open=bool(getattr(args, "no_open", False)),
                no_submit=bool(getattr(args, "no_submit", False)),
                timeout=float(getattr(args, "timeout", 15.0)),
                no_input=bool(getattr(args, "no_input", False)),
            )
            if args.onboard_action == "plan":
                _print_plan(onboard_plan(directory, opts=opts), args.json)
            else:
                payload, code = onboard_apply(
                    directory, step=args.step, opts=opts, dry_run=bool(args.dry_run)
                )
                _print_apply(payload, args.json)
                if code:
                    parser.exit(code)
        elif args.command == "delegate":
            from .delegate_cli import run_delegate

            code = run_delegate(directory, args)
            if code:
                parser.exit(code)
        elif args.command == "desktop":
            from .macos_app import relaunch as relaunch_macos_app

            if relaunch_macos_app(argv):
                print("Opened Gemini Connect.app (set GEMINI_CONNECT_NO_MACOS_APP=1 to stay in the terminal).")
                return
            from .desktop_ui import run_desktop_companion

            run_desktop_companion(
                directory,
                use_tray=not args.no_tray,
                start_hidden=args.start_hidden,
            )
        elif args.command == "app":
            from .macos_app import relaunch as relaunch_macos_app

            if relaunch_macos_app(argv):
                print("Opened Gemini Connect.app (set GEMINI_CONNECT_NO_MACOS_APP=1 to stay in the terminal).")
                return
            prior = signal.signal(signal.SIGTERM, terminate)
            try:
                run_app(directory, args)
            finally:
                signal.signal(signal.SIGTERM, prior)
        elif args.command in ("serve", "tunnel"):
            prior = signal.signal(signal.SIGTERM, terminate)
            try:
                run(directory, args)
            finally:
                signal.signal(signal.SIGTERM, prior)
        else:
            with state_lock(directory):
                if args.command == "init":
                    init(directory)
                else:
                    print(edit_projects(directory, args))
    except (ValueError, OSError) as exc:
        parser.exit(1, f"gemini-connect: {exc}\n")
    except KeyboardInterrupt:
        parser.exit(130)


if __name__ == "__main__":
    main()
