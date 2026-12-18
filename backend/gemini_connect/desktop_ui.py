"""独立桌面审批伴侣与系统托盘，用于配合官方 Gemini 桌面客户端。

安全模型：
- 仅使用 127.0.0.1 随机端口提供只读前端静态资源（HTML/JS/CSS/SVG/PNG）；
- 所有权限变更、审批决议、目录添加与配对确认均通过同进程 pywebview js_api
  直接调用本地 native_host.dispatch / SQLite，绝不暴露任何 HTTP 控制接口。
"""

from __future__ import annotations

import errno
import functools
import http.server
import inspect
import json
import logging
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

from . import autostart as autostart_mod
from . import cli_integration, native_host, proxy_wizard
from .config import (
    AUTO_CONTINUE_MAX_RANGE,
    DEFAULT_CONFIG,
    LOCAL_CLI_APPROVAL_MODES,
    PROXY_MODES,
    REMOTE_AUTH_MODES,
    WEB_FILE_CARDS_MODES,
    load_config,
    read_secret_url_token,
    safe_config_view,
    save_config,
    validate_config,
)
from .control_store import Store
from .i18n import load_ui_lang_pref, resolve_lang, t
from .owner_auth import (
    LOCAL_CONNECTION_ID,
    LOCAL_CONNECTION_LABEL,
    LOCAL_MCP_PATH,
    REMOTE_SECRET_CONNECTION_ID,
    REMOTE_SECRET_CONNECTION_LABEL,
    OwnerAuth,
    TICKET,
    ensure_secret_url_token,
)
from .permission_scope import (
    PERMISSION_PRESETS,
    expand_permission_preset,
    infer_permission_preset,
    permission_presets_metadata,
)
from .proxy_adapters import (
    CloudflaredTunnelAdapter,
    HealthProbeAdapter,
    ProcessTunnelHandle,
    TunnelAdapter,
    TunnelHandle,
    UrllibHealthProbeAdapter,
)
from .settings import DEFAULT_PORT, port_number, read_json, state_dir, state_lock, write_json

logger = logging.getLogger(__name__)

ALLOWED_STATIC_EXTS = {".html", ".js", ".css", ".svg", ".png", ".ico"}
OWNER_URL_TICKET_RE = re.compile(r"/owner/([A-Za-z0-9_-]{32}|[0-9a-f]{48})(?:[/?#]|$)")
APPROVE_CMD_TICKET_RE = re.compile(r"\bapprove\s+(?:--\s+)?([A-Za-z0-9_-]{32}|[0-9a-f]{48})\b")


def extract_approval_code(raw: str) -> str | None:
    """从纯配对码、approve 命令或浏览器 /owner/<ticket> 链接中提取合法配对码。"""
    text = (raw or "").strip()
    if not text:
        return None
    if TICKET.fullmatch(text):
        return text
    match = OWNER_URL_TICKET_RE.search(text)
    if match and TICKET.fullmatch(match.group(1)):
        return match.group(1)
    match = APPROVE_CMD_TICKET_RE.search(text)
    if match and TICKET.fullmatch(match.group(1)):
        return match.group(1)
    for token in re.split(r"[\s\"']+", text):
        if TICKET.fullmatch(token):
            return token
    return None


def resolve_ui_dir(*, directory: Path | None = None) -> Path:
    """定位前端控制台静态资源目录（支持源码目录与打包目录）。"""
    env_dir = os.environ.get("GEMINI_CONNECT_UI_DIR")
    candidates: list[Path] = []
    if env_dir:
        candidates.append(Path(env_dir).expanduser())
    pkg_dir = Path(__file__).resolve().parent
    # 仓库结构：<repo>/backend/gemini_connect/desktop_ui.py -> <repo>/extension/src
    if len(pkg_dir.parents) >= 2:
        candidates.append(pkg_dir.parents[1] / "extension" / "src")
    # 旧版安装布局：<site-packages>/gemini_connect/ui_assets（仅作兼容，普通重装会抹掉）
    candidates.append(pkg_dir / "ui_assets")
    if directory is not None:
        # 安装目录形态：<state>/install/ui_assets（install.sh --desktop / install.ps1 -Desktop，
        # 写入持久化状态目录，可跨普通重装存活）
        candidates.append(Path(directory) / "install" / "ui_assets")
        # 状态目录形态：<state>/ui_assets
        candidates.append(Path(directory) / "ui_assets")
    for candidate in candidates:
        if (candidate / "index.html").is_file() and (candidate / "panel.js").is_file():
            return candidate.resolve()
    raise FileNotFoundError(t("desktop.missing_ui_assets", directory=directory))


def resolve_skill_dir() -> Path | None:
    """定位仓库内置的 gemini-connect-local-code Skill 目录。"""
    pkg_dir = Path(__file__).resolve().parent
    candidates: list[Path] = [pkg_dir / "skills" / "gemini-connect-local-code"]
    if len(pkg_dir.parents) >= 2:
        candidates.append(pkg_dir.parents[1] / "skills" / "gemini-connect-local-code")
    for candidate in candidates:
        if (candidate / "SKILL.md").is_file():
            return candidate.resolve()
    return None


def count_pending_links(directory: Path) -> int:
    """统计当前尚未过期的待确认 OAuth 配对请求数量（只读，不读取明文码）。"""
    db_path = directory / "owner.sqlite3"
    if not db_path.is_file():
        return 0
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=1.0)
        try:
            rows = conn.execute(
                "SELECT data FROM records WHERE kind='pending' AND expiry>?",
                (int(time.time()),),
            ).fetchall()
        finally:
            conn.close()
        count = 0
        for (raw,) in rows:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list) and len(parsed) >= 3 and parsed[2] is False:
                    count += 1
            except (ValueError, TypeError):
                continue
        return count
    except sqlite3.Error:
        return 0


def copy_to_clipboard(text: str) -> bool:
    """将文本写入本机剪贴板（Windows 优先使用 win32clipboard / clip.exe）。"""
    if not text:
        return False
    if sys.platform == "win32":
        try:
            import win32clipboard  # type: ignore
            import win32con  # type: ignore

            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
            finally:
                win32clipboard.CloseClipboard()
            return True
        except Exception:
            try:
                subprocess.run(
                    ["clip.exe"],
                    input=text.encode("utf-16-le"),
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                return True
            except Exception:
                return False
    for cmd in (["wl-copy"], ["xclip", "-selection", "clipboard"], ["pbcopy"]):
        try:
            subprocess.run(
                cmd,
                input=text.encode("utf-8"),
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        except Exception:
            continue
    return False


class _ReadOnlyStaticHandler(http.server.SimpleHTTPRequestHandler):
    """仅提供 UI 目录白名单静态文件的最小回环 HTTP 处理器，校验 Host、禁用缓存与目录浏览。"""

    def log_message(self, format, *args):  # noqa: A002
        return

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def list_directory(self, path):
        self.send_error(403, "Directory listing is disabled")
        return None

    def send_head(self):
        expected_host = f"127.0.0.1:{self.server.server_address[1]}"
        if (self.headers.get("Host") or "").strip() != expected_host:
            self.send_error(403, "Invalid Host header")
            return None
        parsed = urlsplit(self.path)
        rel = parsed.path.lstrip("/") or "index.html"
        target = Path(self.translate_path(rel)).resolve()
        root = Path(self.directory).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            self.send_error(404, "Not found")
            return None
        if target.suffix.lower() not in ALLOWED_STATIC_EXTS:
            self.send_error(403, "Forbidden file type")
            return None
        return super().send_head()


class LocalStaticAssetServer:
    """仅绑定 127.0.0.1 随机空闲端口的只读静态资源服务（用于 WebView2 加载 ES Module）。"""

    def __init__(self, ui_dir: Path):
        self.ui_dir = ui_dir.resolve()
        handler = functools.partial(_ReadOnlyStaticHandler, directory=str(self.ui_dir))
        self._httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    @property
    def index_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/index.html?desktop=1"

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


DEFAULT_DESKTOP_PREFS = {
    "mode": "serve",
    "authMode": "secret-url",
    "origin": "",
    "tunnelToken": "",
    "port": None,
}
_RUNTIME_ONLY_KEYS = frozenset({"noPlugins", "plugins", "enablePower"})


def config_to_legacy_prefs(cfg: Mapping[str, Any], *, mask_tunnel_token: bool = False) -> dict[str, Any]:
    """Project unified config into the backwards-compatible desktop prefs shape."""
    proxy_mode = cfg.get("proxy_mode", DEFAULT_CONFIG["proxy_mode"])
    remote_enabled = bool(cfg.get("remote_enabled", False))
    mode = "tunnel" if (remote_enabled and proxy_mode in ("cloudflare_quick", "cloudflare_named")) else "serve"
    raw_token = str(cfg.get("tunnel_token") or "")
    return {
        "mode": mode,
        "authMode": cfg.get("remote_auth", DEFAULT_CONFIG["remote_auth"]),
        "origin": cfg.get("origin", ""),
        "tunnelToken": "" if mask_tunnel_token else raw_token,
        "hasTunnelToken": bool(raw_token),
        "port": cfg.get("local_port"),
    }


def normalize_service_config_patch(
    current_cfg: Mapping[str, Any],
    patch: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Merge a unified or legacy desktop config patch onto current unified config."""
    merged = dict(DEFAULT_CONFIG)
    merged.update({k: current_cfg[k] for k in DEFAULT_CONFIG if k in current_cfg})
    if not isinstance(patch, Mapping):
        return merged

    src = {k: v for k, v in patch.items() if k not in _RUNTIME_ONLY_KEYS}
    if not src:
        return merged

    if "local_port" in src:
        merged["local_port"] = src["local_port"]
    elif "port" in src:
        merged["local_port"] = src["port"]

    if "remote_auth" in src:
        merged["remote_auth"] = src["remote_auth"]
    elif "authMode" in src:
        merged["remote_auth"] = src["authMode"]

    if "origin" in src:
        merged["origin"] = "" if src["origin"] is None else str(src["origin"]).strip()

    if "tunnel_token" in src:
        merged["tunnel_token"] = "" if src["tunnel_token"] is None else str(src["tunnel_token"]).strip()
    elif "tunnelToken" in src:
        merged["tunnel_token"] = "" if src["tunnelToken"] is None else str(src["tunnelToken"]).strip()

    if "web_file_cards" in src:
        merged["web_file_cards"] = src["web_file_cards"]
    elif "webFileCards" in src:
        merged["web_file_cards"] = src["webFileCards"]

    if "local_cli_approval" in src:
        merged["local_cli_approval"] = src["local_cli_approval"]
    elif "localCliApproval" in src:
        merged["local_cli_approval"] = src["localCliApproval"]

    if "auto_continue" in src:
        merged["auto_continue"] = src["auto_continue"]
    elif "autoContinue" in src:
        merged["auto_continue"] = src["autoContinue"]

    if "auto_continue_max" in src:
        merged["auto_continue_max"] = src["auto_continue_max"]
    elif "autoContinueMax" in src:
        merged["auto_continue_max"] = src["autoContinueMax"]

    has_explicit_proxy = "proxy_mode" in src or "proxyMode" in src
    has_explicit_remote = "remote_enabled" in src or "remoteEnabled" in src

    if has_explicit_proxy:
        proxy_mode = src["proxy_mode"] if "proxy_mode" in src else src["proxyMode"]
        merged["proxy_mode"] = proxy_mode
        if not has_explicit_remote:
            merged["remote_enabled"] = proxy_mode != "none"
        if proxy_mode == "none":
            if "origin" not in src:
                merged["origin"] = ""
            if "tunnel_token" not in src and "tunnelToken" not in src:
                merged["tunnel_token"] = ""
        elif proxy_mode == "cloudflare_quick":
            if "origin" not in src:
                merged["origin"] = ""
            if "tunnel_token" not in src and "tunnelToken" not in src:
                merged["tunnel_token"] = ""
        elif proxy_mode == "self_hosted":
            if "tunnel_token" not in src and "tunnelToken" not in src:
                merged["tunnel_token"] = ""

    if has_explicit_remote:
        remote_val = src["remote_enabled"] if "remote_enabled" in src else src["remoteEnabled"]
        merged["remote_enabled"] = remote_val
        if remote_val is False and not has_explicit_proxy:
            merged["proxy_mode"] = "none"

    if not has_explicit_proxy and "mode" in src:
        legacy_mode = src["mode"]
        if legacy_mode == "tunnel":
            merged["remote_enabled"] = True
            if merged["tunnel_token"] and merged["origin"]:
                merged["proxy_mode"] = "cloudflare_named"
            else:
                merged["proxy_mode"] = "cloudflare_quick"
                if "origin" not in src:
                    merged["origin"] = ""
                if "tunnel_token" not in src and "tunnelToken" not in src:
                    merged["tunnel_token"] = ""
        elif legacy_mode == "serve":
            if merged["origin"]:
                merged["proxy_mode"] = "self_hosted"
                merged["remote_enabled"] = True
            else:
                merged["proxy_mode"] = "none"
                merged["remote_enabled"] = False
            if "tunnel_token" not in src and "tunnelToken" not in src:
                merged["tunnel_token"] = ""

    return merged


def sanitize_desktop_prefs(raw: dict | None) -> dict:
    """校验并规范化桌面伴侣旧版偏好结构（兼容辅助）。"""
    src = raw if isinstance(raw, dict) else {}
    mode = src.get("mode") if src.get("mode") in ("tunnel", "serve") else "tunnel"
    auth_mode = src.get("authMode") if src.get("authMode") in ("oauth", "secret-url") else "secret-url"
    origin = str(src.get("origin") or "").strip()
    tunnel_token = str(src.get("tunnelToken") or "").strip()
    port_raw = src.get("port")
    port = None
    if port_raw not in (None, ""):
        try:
            val = int(port_raw)
            if 1024 <= val <= 65535:
                port = val
        except (TypeError, ValueError):
            port = None
    return {
        "mode": mode,
        "authMode": auth_mode,
        "origin": origin,
        "tunnelToken": tunnel_token,
        "port": port,
    }


def load_desktop_prefs(directory: Path) -> dict:
    """Read unified config (with legacy desktop_prefs.json fallback) as a legacy prefs view."""
    return config_to_legacy_prefs(load_config(directory))


def save_desktop_prefs(directory: Path, prefs: dict) -> dict:
    """Persist legacy prefs updates into unified config.json."""
    state = Path(directory)
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    cleaned = sanitize_desktop_prefs(prefs)
    merged = normalize_service_config_patch(load_config(state), cleaned)
    saved = save_config(state, merged)
    return config_to_legacy_prefs(saved)


LOG_LIMIT = 256 * 1024


def log_startup_failure(directory: Path, exc: BaseException) -> None:
    """Append why a service start failed to desktop.log.

    The companion runs windowless (pythonw) and its worker failures would
    otherwise be invisible: the panel shows a one-line error and nothing at all
    survives for later diagnosis. Keeping the traceback on disk is what makes a
    Quick Tunnel 429, a busy port, or a missing cloudflared explainable after
    the fact.
    """
    try:
        import traceback

        path = directory / "desktop.log"
        if path.is_file() and path.stat().st_size > LOG_LIMIT:
            path.replace(directory / "desktop.log.1")
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"[{stamp}] service start failed: {exc!r}\n")
            fh.write("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))
            fh.write("\n")
    except Exception:
        pass


def _runner_accepts_external_tunnel(run_fn) -> bool:
    try:
        sig = inspect.signature(run_fn)
    except (TypeError, ValueError):
        return False
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD or param.name == "external_tunnel":
            return True
    return False


def _probe_available_port(preferred_port: int) -> int:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        opt = socket.SO_EXCLUSIVEADDRUSE if os.name == "nt" else socket.SO_REUSEADDR
        probe.setsockopt(socket.SOL_SOCKET, opt, 1)
        try:
            probe.bind(("127.0.0.1", preferred_port))
            return preferred_port
        except OSError as exc:
            if getattr(exc, "winerror", None) in (10013, 10048) or getattr(exc, "errno", None) == errno.EADDRINUSE:
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as eph:
                    eph.setsockopt(socket.SOL_SOCKET, opt, 1)
                    eph.bind(("127.0.0.1", 0))
                    return eph.getsockname()[1]
            raise


class DesktopServiceController:
    """托管本地守护服务与可选远程隧道双通道生命周期的统一控制器（读写 config.json）。"""

    def __init__(
        self,
        directory: Path | str,
        initial_config: dict | None = None,
        *,
        runner=None,
        tunnel_adapter: TunnelAdapter | None = None,
        probe_adapter: HealthProbeAdapter | None = None,
        platform: str | None = None,
    ):
        self.directory = Path(directory)
        self._runner = runner
        self._tunnel_adapter = tunnel_adapter
        self._probe_adapter = probe_adapter
        self._platform = platform
        self._lock = threading.RLock()
        if isinstance(initial_config, Mapping):
            self._no_plugins = bool(initial_config.get("noPlugins", False))
            self._plugins = list(initial_config.get("plugins") or [])
            self._enable_power = bool(initial_config.get("enablePower", False))
            overrides = {k: v for k, v in initial_config.items() if k not in _RUNTIME_ONLY_KEYS}
            self._initial_overrides: dict[str, Any] | None = overrides or None
        else:
            self._no_plugins = False
            self._plugins = []
            self._enable_power = False
            self._initial_overrides = None

        cfg = load_config(self.directory)
        self._lifecycle = "stopped"
        self._origin = ""
        self._mcp_path = ""
        self._active_port: int | None = cfg.get("local_port")
        self._active_remote_enabled = bool(cfg["remote_enabled"]) and cfg["proxy_mode"] != "none"
        self._active_proxy_mode = cfg["proxy_mode"] if self._active_remote_enabled else "none"
        self._active_mode = (
            "tunnel"
            if (self._active_remote_enabled and self._active_proxy_mode in ("cloudflare_quick", "cloudflare_named"))
            else "serve"
        )
        self._active_auth = cfg["remote_auth"]
        self._error = ""
        self._stop_event: threading.Event | None = None
        self._run_stop_event: threading.Event | None = None
        self._service = None
        self._worker: threading.Thread | None = None
        self._run_seq = 0
        self._tunnel_handle: TunnelHandle | None = None
        self._tunnel_origin = ""
        self._tunnel_key = None

    @property
    def tunnel_adapter(self) -> TunnelAdapter | None:
        return self._tunnel_adapter

    @property
    def probe_adapter(self) -> HealthProbeAdapter | None:
        return self._probe_adapter

    @property
    def platform(self) -> str | None:
        return self._platform

    def _effective_tunnel_adapter(self) -> TunnelAdapter:
        return self._tunnel_adapter if self._tunnel_adapter is not None else CloudflaredTunnelAdapter()

    def _stop_tunnel_handle(self, handle: TunnelHandle | None) -> None:
        if handle is None:
            return
        try:
            handle.stop()
        except Exception:
            logger.warning("Failed to stop tunnel handle cleanly", exc_info=True)

    def status(self) -> dict[str, Any]:
        with self._lock:
            cfg = load_config(self.directory)
            runtime = read_json(self.directory / "runtime.json", {})
            lifecycle = self._lifecycle
            running = lifecycle == "running"
            active_in_flight = lifecycle in ("starting", "running", "stopping")

            if active_in_flight:
                remote_enabled = self._active_remote_enabled
                proxy_mode = self._active_proxy_mode
                mode = self._active_mode
                auth_mode = self._active_auth
            else:
                remote_enabled = bool(cfg["remote_enabled"]) and cfg["proxy_mode"] != "none"
                proxy_mode = cfg["proxy_mode"] if remote_enabled else "none"
                mode = (
                    "tunnel"
                    if (remote_enabled and proxy_mode in ("cloudflare_quick", "cloudflare_named"))
                    else "serve"
                )
                auth_mode = cfg["remote_auth"]

            origin = self._origin
            mcp_path = self._mcp_path
            if running and remote_enabled and not origin:
                rt_origin = runtime.get("origin") or ""
                if rt_origin.startswith("https://"):
                    origin = rt_origin
                mcp_path = runtime.get("mcpPath") or ("/mcp" if (origin and auth_mode == "oauth") else "")
            if not remote_enabled:
                origin = ""
                mcp_path = ""

            active_port = self._active_port if active_in_flight else (cfg.get("local_port") or DEFAULT_PORT)
            if running and runtime.get("port"):
                active_port = runtime["port"]
            local_url = f"http://127.0.0.1:{active_port}{LOCAL_MCP_PATH}" if active_port else ""

            tunnel_running = bool(self._tunnel_handle is not None and self._tunnel_handle.is_running())
            return {
                "lifecycle": lifecycle,
                "mode": mode,
                "proxyMode": proxy_mode,
                "remoteEnabled": bool(remote_enabled),
                "authMode": auth_mode,
                "origin": origin,
                "mcpPath": mcp_path,
                "mcpEndpoint": f"{origin}{mcp_path}" if (remote_enabled and origin and mcp_path) else "",
                "localPort": active_port,
                "localChannel": {
                    "enabled": running,
                    "running": running,
                    "port": active_port,
                    "path": LOCAL_MCP_PATH,
                    "url": local_url,
                    "connectionId": LOCAL_CONNECTION_ID,
                    "approvalMode": cfg["local_cli_approval"],
                },
                "tunnelRunning": tunnel_running,
                "error": self._error,
                "config": safe_config_view(cfg),
                "prefs": config_to_legacy_prefs(cfg, mask_tunnel_token=True),
            }

    def start(self, config: dict | None = None) -> dict[str, Any]:
        with self._lock:
            if self._worker is not None and self._worker.is_alive():
                return {
                    **self.status(),
                    "ok": False,
                    "error": t("desktop.service_already_running", directory=self.directory),
                }

            current_cfg = load_config(self.directory)
            patch = config
            if patch is None and self._initial_overrides is not None:
                patch = self._initial_overrides
                self._initial_overrides = None
            elif patch is not None:
                self._initial_overrides = None

            try:
                if patch is not None:
                    merged = normalize_service_config_patch(current_cfg, patch)
                    cfg = save_config(self.directory, merged)
                elif not (self.directory / "config.json").is_file() and (self.directory / "desktop_prefs.json").is_file():
                    cfg = save_config(self.directory, current_cfg)
                else:
                    cfg = current_cfg
            except ValueError as exc:
                return {**self.status(), "ok": False, "error": str(exc)}

            remote_enabled = bool(cfg["remote_enabled"]) and cfg["proxy_mode"] != "none"
            proxy_mode = cfg["proxy_mode"] if remote_enabled else "none"
            auth_mode = cfg["remote_auth"]
            legacy_mode = (
                "tunnel"
                if (remote_enabled and proxy_mode in ("cloudflare_quick", "cloudflare_named"))
                else "serve"
            )
            needs_tunnel = remote_enabled and proxy_mode in ("cloudflare_quick", "cloudflare_named")
            deferred_stop: TunnelHandle | None = None
            if not needs_tunnel and self._tunnel_handle is not None:
                deferred_stop = self._tunnel_handle
                self._tunnel_handle = None
                self._tunnel_origin = ""
                self._tunnel_key = None

            self._run_seq += 1
            seq = self._run_seq
            stop_event = threading.Event()
            run_stop_event = threading.Event()
            self._stop_event = stop_event
            self._run_stop_event = run_stop_event
            self._service = None
            self._lifecycle = "starting"
            self._active_mode = legacy_mode
            self._active_proxy_mode = proxy_mode
            self._active_remote_enabled = remote_enabled
            self._active_auth = auth_mode
            prior_active_port = self._active_port
            self._active_port = cfg["local_port"] or DEFAULT_PORT
            self._origin = ""
            self._mcp_path = ""
            self._error = ""

            args = SimpleNamespace(
                command=legacy_mode,
                mode=legacy_mode,
                proxy_mode=proxy_mode,
                remote_enabled=remote_enabled,
                local_only=not remote_enabled,
                auth=auth_mode,
                origin=(cfg["origin"] or None) if remote_enabled else None,
                tunnel_token=(cfg["tunnel_token"] or None) if proxy_mode == "cloudflare_named" else None,
                port=cfg["local_port"],
                no_plugins=self._no_plugins,
                plugin=list(self._plugins) if self._plugins else None,
                enable_power=self._enable_power,
            )

            def on_ready(origin, service, mcp_path="/mcp", auth_mode=auth_mode):
                with self._lock:
                    if self._run_seq != seq or stop_event.is_set():
                        return
                    self._service = service
                    self._active_auth = auth_mode
                    if remote_enabled:
                        self._origin = origin or ""
                        self._mcp_path = mcp_path or ""
                    else:
                        self._origin = ""
                        self._mcp_path = ""
                    rt = read_json(self.directory / "runtime.json", {})
                    if rt.get("port"):
                        self._active_port = int(rt["port"])
                    elif isinstance(origin, str) and origin.startswith("http://127.0.0.1:"):
                        try:
                            parsed = urlsplit(origin)
                            if parsed.port:
                                self._active_port = parsed.port
                        except ValueError:
                            pass
                    elif args.port is not None:
                        self._active_port = int(args.port)
                    self._lifecycle = "running"
                    self._error = ""

            def worker():
                run_fn = self._runner
                use_managed_tunnel = needs_tunnel and (self._tunnel_adapter is not None or run_fn is None)
                if run_fn is None:
                    from .cli import run as run_fn
                created_tunnel_handle: TunnelHandle | None = None
                active_handle: TunnelHandle | None = None
                run_finished = threading.Event()
                tunnel_exit_code: list[int | None] = [None]
                try:
                    external_tunnel = None
                    if use_managed_tunnel:
                        resolved_port = port_number(cfg["local_port"])
                        if (
                            self._runner is None
                            and cfg["local_port"] is None
                            and not os.environ.get("GEMINI_CONNECT_PORT")
                        ):
                            prior_port: int | None = None
                            with self._lock:
                                if (
                                    self._tunnel_handle is not None
                                    and self._tunnel_handle.is_running()
                                    and self._tunnel_key is not None
                                    and self._tunnel_key[0] == proxy_mode
                                    and prior_active_port
                                ):
                                    prior_port = int(prior_active_port)
                            # A kept tunnel still points at the originally negotiated
                            # fallback port; reuse it instead of probing a new one.
                            resolved_port = (
                                prior_port if prior_port is not None else _probe_available_port(resolved_port)
                            )
                        args.port = resolved_port
                        with self._lock:
                            if self._run_seq == seq:
                                self._active_port = resolved_port
                        token_val = (
                            (cfg["tunnel_token"] or os.environ.get("GEMINI_CONNECT_TUNNEL_TOKEN") or "")
                            if proxy_mode == "cloudflare_named"
                            else ""
                        )
                        origin_val = (
                            (cfg["origin"] or os.environ.get("GEMINI_CONNECT_ORIGIN") or "")
                            if proxy_mode == "cloudflare_named"
                            else ""
                        )
                        tkey = (proxy_mode, resolved_port, token_val, origin_val)
                        prior_handle: TunnelHandle | None = None
                        with self._lock:
                            reusable = (
                                self._tunnel_handle is not None
                                and self._tunnel_handle.is_running()
                                and self._tunnel_key == tkey
                                and bool(self._tunnel_origin)
                            )
                            if reusable:
                                active_handle = self._tunnel_handle
                            else:
                                prior_handle = self._tunnel_handle
                                self._tunnel_handle = None
                                self._tunnel_origin = ""
                                self._tunnel_key = None
                        if prior_handle is not None:
                            self._stop_tunnel_handle(prior_handle)
                        if active_handle is None:
                            adapter = self._effective_tunnel_adapter()
                            if proxy_mode == "cloudflare_named":
                                handle = adapter.start_named_tunnel(
                                    token_val,
                                    origin_val,
                                    resolved_port,
                                    stop_event=stop_event,
                                    platform=self._platform,
                                    directory=self.directory,
                                )
                            else:
                                handle = adapter.start_quick_tunnel(
                                    resolved_port,
                                    stop_event=stop_event,
                                    platform=self._platform,
                                    directory=self.directory,
                                )
                            created_tunnel_handle = handle
                            with self._lock:
                                if not stop_event.is_set():
                                    self._tunnel_handle = handle
                                    self._tunnel_origin = handle.origin
                                    self._tunnel_key = tkey
                                    active_handle = handle
                            if active_handle is None:
                                self._stop_tunnel_handle(handle)
                                created_tunnel_handle = None
                                raise InterruptedError(t("desktop.tunnel_cancelled", directory=self.directory))
                        args.origin = active_handle.origin
                        tunnel_obj = (
                            active_handle.process
                            if isinstance(active_handle, ProcessTunnelHandle)
                            else active_handle
                        )
                        external_tunnel = (active_handle.origin, tunnel_obj)

                        def watch_tunnel(monitored: TunnelHandle) -> None:
                            while not stop_event.is_set() and not run_finished.is_set():
                                if not monitored.is_running():
                                    if stop_event.is_set() or run_finished.is_set():
                                        return
                                    code = monitored.returncode
                                    tunnel_exit_code[0] = code if code is not None else -1
                                    with self._lock:
                                        if self._tunnel_handle is monitored:
                                            self._tunnel_handle = None
                                            self._tunnel_origin = ""
                                            self._tunnel_key = None
                                        svc = self._service
                                    if svc is not None:
                                        svc.should_exit = True
                                    run_stop_event.set()
                                    return
                                run_finished.wait(0.05)

                        threading.Thread(target=watch_tunnel, args=(active_handle,), daemon=True).start()

                    call_kwargs: dict[str, Any] = {
                        "mode": legacy_mode,
                        "on_ready": on_ready,
                        "stop_event": run_stop_event,
                    }
                    if external_tunnel is not None and _runner_accepts_external_tunnel(run_fn):
                        call_kwargs["external_tunnel"] = external_tunnel
                    run_fn(self.directory, args, **call_kwargs)
                except BaseException as exc:
                    if created_tunnel_handle is not None:
                        with self._lock:
                            if self._tunnel_handle is created_tunnel_handle:
                                self._tunnel_handle = None
                                self._tunnel_origin = ""
                                self._tunnel_key = None
                        self._stop_tunnel_handle(created_tunnel_handle)
                    if not isinstance(exc, KeyboardInterrupt):
                        log_startup_failure(self.directory, exc)
                    with self._lock:
                        if self._run_seq == seq and not stop_event.is_set() and not isinstance(exc, KeyboardInterrupt):
                            self._error = str(exc)
                            self._lifecycle = "error"
                            self._origin = ""
                            self._mcp_path = ""
                            self._service = None
                            return
                finally:
                    run_finished.set()
                with self._lock:
                    if self._run_seq == seq:
                        if tunnel_exit_code[0] is not None and not stop_event.is_set():
                            self._error = t(
                                "desktop.tunnel_exited",
                                directory=self.directory,
                                code=tunnel_exit_code[0],
                            )
                            self._lifecycle = "error"
                        elif self._lifecycle != "error":
                            self._lifecycle = "stopped"
                        self._origin = ""
                        self._mcp_path = ""
                        self._service = None

            self._worker = threading.Thread(target=worker, daemon=True)
            start_error: BaseException | None = None
            try:
                self._worker.start()
                response = {"ok": True, **self.status()}
            except BaseException as exc:  # noqa: BLE001 - cleanup must survive any failure
                # Defer re-raising until the detached tunnel is stopped outside the lock,
                # otherwise a status()/Thread.start() failure leaks the old tunnel process.
                start_error = exc
        # Tunnel teardown can block for seconds (process kill/reap); never do it
        # while holding the controller lock, or status/stop calls stall behind it.
        if deferred_stop is not None:
            self._stop_tunnel_handle(deferred_stop)
        if start_error is not None:
            raise start_error
        return response

    def _stop_worker(self, *, keep_tunnel: bool = False) -> dict[str, Any]:
        with self._lock:
            worker = self._worker
            stop_event = self._stop_event
            run_stop_event = self._run_stop_event
            svc = self._service
            if worker is not None and worker.is_alive():
                self._lifecycle = "stopping"
                if stop_event is not None:
                    stop_event.set()
                if run_stop_event is not None:
                    run_stop_event.set()
                if svc is not None:
                    svc.should_exit = True
        if worker is not None and worker.is_alive():
            worker.join(timeout=8)
        still_alive = worker is not None and worker.is_alive()
        handoff_handle: TunnelHandle | None = None
        with self._lock:
            if not keep_tunnel and self._tunnel_handle is not None:
                handoff_handle = self._tunnel_handle
                self._tunnel_handle = None
                self._tunnel_origin = ""
                self._tunnel_key = None
            if not still_alive:
                self._lifecycle = "stopped"
                self._origin = ""
                self._mcp_path = ""
                self._service = None
                if not keep_tunnel:
                    self._error = ""
        if handoff_handle is not None:
            self._stop_tunnel_handle(handoff_handle)
        if still_alive:
            return {
                **self.status(),
                "ok": False,
                "error": t("desktop.service_still_stopping", directory=self.directory),
            }
        return {"ok": True, **self.status()}

    def stop(self) -> dict[str, Any]:
        return self._stop_worker(keep_tunnel=False)

    def restart(self, config: dict | None = None) -> dict[str, Any]:
        with self._lock:
            current_cfg = load_config(self.directory)
            try:
                next_cfg = (
                    validate_config(normalize_service_config_patch(current_cfg, config), strict=True)
                    if config is not None
                    else current_cfg
                )
            except ValueError as exc:
                return {**self.status(), "ok": False, "error": str(exc)}
            next_remote = bool(next_cfg["remote_enabled"]) and next_cfg["proxy_mode"] != "none"
            next_proxy = next_cfg["proxy_mode"] if next_remote else "none"
            next_port = port_number(next_cfg["local_port"])
            if (
                next_proxy in ("cloudflare_quick", "cloudflare_named")
                and next_cfg["local_port"] is None
                and self._tunnel_handle is not None
                and self._tunnel_handle.is_running()
                and self._active_port
            ):
                # Under port fallback the live tunnel is bound to _active_port, not
                # the configured/default port; match that key so it can be kept.
                next_port = int(self._active_port)
            next_token = next_cfg["tunnel_token"] if next_proxy == "cloudflare_named" else ""
            next_origin = next_cfg["origin"] if next_proxy == "cloudflare_named" else ""
            next_tkey = (next_proxy, next_port, next_token, next_origin)
            keep = (
                next_proxy in ("cloudflare_quick", "cloudflare_named")
                and self._tunnel_handle is not None
                and self._tunnel_handle.is_running()
                and self._tunnel_key == next_tkey
            )
        stopped = self._stop_worker(keep_tunnel=keep)
        if not stopped.get("ok"):
            return stopped
        return self.start(config)

    def rotate_secret(self, *, custom_token: str | None = None) -> dict[str, Any]:
        try:
            token = ensure_secret_url_token(
                self.directory,
                rotate=(custom_token is None),
                custom_token=custom_token,
            )
        except ValueError as exc:
            return {**self.status(), "ok": False, "error": str(exc)}
        with self._lock:
            should_restart = (
                self._worker is not None
                and self._worker.is_alive()
                and self._active_remote_enabled
                and self._active_auth == "secret-url"
            )
        if should_restart:
            res = self.restart()
            return {
                **res,
                "connectionId": REMOTE_SECRET_CONNECTION_ID,
                "mcpPath": f"/mcp/{token}",
                "restarted": bool(res.get("ok")),
            }
        return {
            "ok": True,
            **self.status(),
            "connectionId": REMOTE_SECRET_CONNECTION_ID,
            "mcpPath": f"/mcp/{token}",
            "restarted": False,
        }


ServiceController = DesktopServiceController


class DesktopBridgeApi:
    """暴露给 pywebview 前端的同进程安全桥接对象。"""

    def __init__(
        self,
        directory: Path | None = None,
        *,
        managed_state: dict | None = None,
        controller: DesktopServiceController | None = None,
        skill_dir: Path | None = None,
        cli_settings_path: Path | str | None = None,
        autostart_platform: str | None = None,
        autostart_launch_agents_dir: Path | str | None = None,
        autostart_runner=None,
        autostart_executable=None,
        autostart_registry=None,
        tunnel_adapter: TunnelAdapter | None = None,
        probe_adapter: HealthProbeAdapter | None = None,
        platform: str | None = None,
    ):
        self._directory = directory
        self._managed_state = managed_state if managed_state is not None else {}
        self._controller = controller
        self._skill_dir = skill_dir if skill_dir is not None else resolve_skill_dir()
        self._cli_settings_path = cli_settings_path
        self._autostart_platform = autostart_platform
        self._autostart_launch_agents_dir = autostart_launch_agents_dir
        self._autostart_runner = autostart_runner
        self._autostart_executable = autostart_executable
        self._autostart_registry = autostart_registry
        self._tunnel_adapter = tunnel_adapter
        self._probe_adapter = probe_adapter
        self._platform = platform
        self._window = None
        self._user_pinned = False

    def attach_window(self, window) -> None:
        self._window = window

    @property
    def directory(self) -> Path:
        return self._directory if self._directory is not None else state_dir()

    @property
    def user_pinned(self) -> bool:
        return self._user_pinned

    def _effective_tunnel_adapter(self) -> TunnelAdapter | None:
        if self._tunnel_adapter is not None:
            return self._tunnel_adapter
        if self._controller is not None:
            return self._controller.tunnel_adapter
        return None

    def _effective_probe_adapter(self) -> HealthProbeAdapter | None:
        if self._probe_adapter is not None:
            return self._probe_adapter
        if self._controller is not None:
            return self._controller.probe_adapter
        return None

    def _effective_platform(self) -> str | None:
        if self._platform is not None:
            return self._platform
        if self._controller is not None:
            return self._controller.platform
        return None

    def _running_active_port(self) -> int | None:
        """Return the live port (including ephemeral fallback) while the service runs."""
        if self._controller is None:
            return None
        try:
            status = self._controller.status()
        except Exception:
            return None
        if status.get("lifecycle") not in ("running", "starting"):
            return None
        port = status.get("localPort")
        if port is None:
            return None
        try:
            return int(port)
        except (TypeError, ValueError):
            return None

    def _safe_cli_status(self, *, port: int | None = None, server_name: str = cli_integration.DEFAULT_SERVER_NAME) -> dict[str, Any]:
        try:
            return cli_integration.gemini_cli_status(
                self.directory,
                settings_path=self._cli_settings_path,
                port=port,
                server_name=server_name,
            )
        except (ValueError, OSError) as exc:
            return {
                "server_name": server_name,
                "configured": False,
                "in_sync": False,
                "status": "error",
                "error": str(exc),
                "reasons": ["invalid_settings"],
            }

    def _safe_autostart_status(self, *, port: int | None = None) -> dict[str, Any]:
        try:
            return autostart_mod.autostart_status(
                self.directory,
                platform=self._autostart_platform,
                launch_agents_dir=self._autostart_launch_agents_dir,
                executable=self._autostart_executable,
                port=port,
                runner=self._autostart_runner,
                registry=self._autostart_registry,
            )
        except (ValueError, OSError) as exc:
            return {
                "supported": False,
                "installed": False,
                "loaded": False,
                "in_sync": False,
                "status": "error",
                "error": str(exc),
            }

    def _safe_cloudflared_status(self) -> dict[str, Any]:
        try:
            return proxy_wizard.check_cloudflared(
                tunnel_adapter=self._effective_tunnel_adapter(),
                platform=self._effective_platform(),
                directory=self.directory,
            )
        except Exception as exc:
            return {
                "installed": False,
                "executable": None,
                "version": None,
                "platform": self._effective_platform() or sys.platform,
                "installHint": "",
                "error": str(exc),
            }

    def _resolve_oauth_pairing_state(self) -> tuple[bool, str]:
        """Return (oauth_pairing_allowed, active_origin) from controller, runtime, or config."""
        directory = self.directory
        runtime = read_json(directory / "runtime.json", {})
        cfg = load_config(directory)

        if self._controller is not None:
            st = self._controller.status()
            if st["lifecycle"] == "running":
                allowed = bool(st["remoteEnabled"]) and st["authMode"] == "oauth"
                origin = st["origin"] or runtime.get("origin") or ""
                return allowed, origin

        if runtime and runtime.get("origin"):
            rt_origin = str(runtime["origin"])
            remote_enabled = runtime.get("remoteEnabled")
            if remote_enabled is None:
                remote_enabled = bool(runtime.get("mcpPath", "/mcp")) and rt_origin.startswith("https://")
            if "authMode" in runtime:
                auth_mode = runtime["authMode"]
            elif remote_enabled and runtime.get("mcpPath", "/mcp") == "/mcp":
                auth_mode = "oauth"
            else:
                auth_mode = cfg["remote_auth"]
            return bool(remote_enabled) and auth_mode == "oauth", rt_origin

        remote_enabled = bool(cfg["remote_enabled"]) and cfg["proxy_mode"] != "none"
        return remote_enabled and cfg["remote_auth"] == "oauth", ""

    def dispatch(self, request: dict) -> dict:
        """与浏览器 Native Messaging 完全一致的控制面分发（显式传递状态目录，无全局 env 竞态）。"""
        return native_host.dispatch(request, directory=self._directory)

    def get_desktop_info(self) -> dict:
        directory = self.directory
        runtime = read_json(directory / "runtime.json", {})
        cfg = load_config(directory)
        web_file_cards = (
            cfg["web_file_cards"]
            if (directory / "config.json").is_file()
            else (runtime.get("webFileCards") or cfg["web_file_cards"])
        )
        has_secret_token = bool(read_secret_url_token(directory))
        has_tunnel_token = bool(cfg.get("tunnel_token"))

        if self._controller is not None:
            st = self._controller.status()
            lifecycle = st["lifecycle"]
            running = lifecycle == "running"
            remote_enabled = bool(st["remoteEnabled"])
            proxy_mode = st["proxyMode"]
            auth_mode = st["authMode"]
            origin = st["origin"] if remote_enabled else ""
            mcp_path = st["mcpPath"] if remote_enabled else ""
            mcp_endpoint = st["mcpEndpoint"] if remote_enabled else ""
            local_channel = dict(st["localChannel"])
            active_port = st["localPort"]
            tunnel_running = bool(st["tunnelRunning"])
            mode = st["mode"]
            prefs = st["prefs"]
            startup_error = st["error"]
            can_control = True
            managed_service = True
        else:
            rt_origin = runtime.get("origin") or self._managed_state.get("origin") or ""
            has_runtime = bool(runtime.get("port") or rt_origin)
            lifecycle = "running" if has_runtime else "stopped"
            running = has_runtime
            remote_enabled = runtime.get("remoteEnabled")
            if remote_enabled is None:
                if rt_origin:
                    remote_enabled = bool(runtime.get("mcpPath", "/mcp")) and rt_origin.startswith("https://")
                else:
                    remote_enabled = bool(cfg["remote_enabled"]) and cfg["proxy_mode"] != "none"
            remote_enabled = bool(remote_enabled)
            if "authMode" in runtime:
                auth_mode = runtime["authMode"]
            elif rt_origin and remote_enabled and runtime.get("mcpPath", "/mcp") == "/mcp":
                auth_mode = "oauth"
            else:
                auth_mode = cfg["remote_auth"]
            if not remote_enabled:
                origin = ""
                mcp_path = ""
            else:
                origin = rt_origin if rt_origin.startswith("https://") else (cfg["origin"] or rt_origin)
                if "mcpPath" in runtime:
                    mcp_path = runtime["mcpPath"]
                else:
                    # `/mcp` is only valid for OAuth; a stopped controller-less
                    # secret-url deployment must not advertise an invalid path.
                    mcp_path = "/mcp" if (origin and auth_mode == "oauth") else ""
            mcp_endpoint = f"{origin}{mcp_path}" if (remote_enabled and origin and mcp_path) else ""
            proxy_mode = cfg["proxy_mode"]
            active_port = runtime.get("port") or cfg.get("local_port") or DEFAULT_PORT
            raw_local = runtime.get("localChannel")
            if isinstance(raw_local, dict):
                local_channel = {
                    "enabled": bool(raw_local.get("enabled", True)),
                    "running": running,
                    "port": runtime.get("port") or active_port,
                    "path": raw_local.get("path") or LOCAL_MCP_PATH,
                    "url": raw_local.get("url")
                    or (f"http://127.0.0.1:{runtime['port']}{LOCAL_MCP_PATH}" if runtime.get("port") else ""),
                    "connectionId": raw_local.get("connectionId") or LOCAL_CONNECTION_ID,
                    "approvalMode": cfg["local_cli_approval"],
                }
            else:
                local_channel = {
                    "enabled": bool(runtime.get("port")),
                    "running": running,
                    "port": runtime.get("port") or active_port,
                    "path": LOCAL_MCP_PATH,
                    "url": f"http://127.0.0.1:{runtime['port']}{LOCAL_MCP_PATH}" if runtime.get("port") else "",
                    "connectionId": LOCAL_CONNECTION_ID,
                    "approvalMode": cfg["local_cli_approval"],
                }
            tunnel_running = False
            prefs = config_to_legacy_prefs(cfg, mask_tunnel_token=True)
            mode = prefs["mode"]
            startup_error = self._managed_state.get("error") or ""
            can_control = False
            managed_service = bool(self._managed_state.get("managed", False))

        oauth_allowed = bool(remote_enabled and auth_mode == "oauth")
        remote_running = bool(running and remote_enabled)
        remote_channel = {
            "enabled": remote_enabled,
            "running": remote_running,
            "proxyMode": proxy_mode,
            "origin": origin,
            "authMode": auth_mode,
            "connectionId": REMOTE_SECRET_CONNECTION_ID if (remote_enabled and auth_mode == "secret-url") else "",
            "mcpPath": mcp_path,
            "mcpEndpoint": mcp_endpoint,
            "hasTunnelToken": has_tunnel_token,
            "hasSecretToken": has_secret_token,
            "tunnelRunning": tunnel_running,
            "oauthPairingAllowed": oauth_allowed,
        }
        return {
            "origin": origin,
            "mcpPath": mcp_path,
            "mcpEndpoint": mcp_endpoint,
            "remoteEnabled": remote_enabled,
            "proxyMode": proxy_mode,
            "authMode": auth_mode,
            "localChannel": local_channel,
            "remoteChannel": remote_channel,
            "webFileCards": web_file_cards,
            "autoContinue": bool(cfg["auto_continue"]),
            "autoContinueMax": int(cfg["auto_continue_max"]),
            "config": safe_config_view(cfg),
            "mode": mode,
            "lifecycle": lifecycle,
            "prefs": prefs,
            "canControlService": can_control,
            "pendingLinks": count_pending_links(directory) if oauth_allowed else 0,
            "alwaysOnTop": self._user_pinned,
            "skillDir": str(self._skill_dir) if self._skill_dir else "",
            "startupError": startup_error,
            "managedService": managed_service,
            "cliIntegration": self._safe_cli_status(port=active_port if running else None),
            "autostart": self._safe_autostart_status(port=None),
            "cloudflared": self._safe_cloudflared_status(),
            "permissionPresets": permission_presets_metadata(directory=directory),
        }

    def start_service(self, config: dict | None = None) -> dict:
        if self._controller is None:
            return {"ok": False, "error": t("desktop.standalone_mode", directory=self.directory)}
        return self._controller.start(config)

    def stop_service(self) -> dict:
        if self._controller is None:
            return {"ok": False, "error": t("desktop.standalone_mode", directory=self.directory)}
        return self._controller.stop()

    def restart_service(self, config: dict | None = None) -> dict:
        if self._controller is None:
            return {"ok": False, "error": t("desktop.standalone_mode", directory=self.directory)}
        return self._controller.restart(config)

    def set_local_cli_approval(self, mode: str) -> dict:
        if mode not in LOCAL_CLI_APPROVAL_MODES:
            return {"ok": False, "error": f"local_cli_approval must be one of {LOCAL_CLI_APPROVAL_MODES}."}
        try:
            saved = save_config(self.directory, {"local_cli_approval": mode})
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        return {
            "ok": True,
            "localCliApproval": saved["local_cli_approval"],
            "config": safe_config_view(saved),
        }

    def set_web_file_cards(self, mode: str) -> dict:
        if mode not in WEB_FILE_CARDS_MODES:
            return {"ok": False, "error": f"web_file_cards must be one of {WEB_FILE_CARDS_MODES}."}
        try:
            saved = save_config(self.directory, {"web_file_cards": mode})
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        return {
            "ok": True,
            "webFileCards": saved["web_file_cards"],
            "config": safe_config_view(saved),
        }

    def set_auto_continue(self, enabled: bool) -> dict:
        if not isinstance(enabled, bool):
            return {"ok": False, "error": "auto_continue must be a boolean."}
        try:
            saved = save_config(self.directory, {"auto_continue": enabled})
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        return {
            "ok": True,
            "autoContinue": saved["auto_continue"],
            "autoContinueMax": saved["auto_continue_max"],
            "config": safe_config_view(saved),
        }

    def set_auto_continue_max(self, value: int) -> dict:
        low, high = AUTO_CONTINUE_MAX_RANGE
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            return {"ok": False, "error": f"auto_continue_max must be an integer between {low} and {high}."}
        try:
            saved = save_config(self.directory, {"auto_continue_max": value})
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        return {
            "ok": True,
            "autoContinue": saved["auto_continue"],
            "autoContinueMax": saved["auto_continue_max"],
            "config": safe_config_view(saved),
        }

    def rotate_remote_secret(self, custom_token: str | None = None) -> dict:
        directory = self.directory
        if self._controller is not None:
            res = self._controller.rotate_secret(custom_token=custom_token)
            if not res.get("ok"):
                return res
            msg_key = "desktop.secret_rotated" if res.get("restarted") else "desktop.secret_rotated_after_restart"
            return {"message": t(msg_key, directory=directory), **res}
        try:
            token = ensure_secret_url_token(
                directory,
                rotate=(custom_token is None),
                custom_token=custom_token,
            )
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        cfg = load_config(directory)
        origin = cfg.get("origin") or ""
        return {
            "ok": True,
            "connectionId": REMOTE_SECRET_CONNECTION_ID,
            "mcpPath": f"/mcp/{token}",
            "mcpEndpoint": f"{origin}/mcp/{token}" if origin else "",
            "restarted": False,
            "message": t("desktop.secret_rotated_after_restart", directory=directory),
        }

    def rotate_secret_url(self, custom_token: str | None = None) -> dict:
        """Backwards-compatible alias for rotate_remote_secret."""
        return self.rotate_remote_secret(custom_token=custom_token)

    def get_cli_integration_status(
        self,
        *,
        port: int | None = None,
        server_name: str = cli_integration.DEFAULT_SERVER_NAME,
    ) -> dict:
        try:
            effective_port = port if port is not None else self._running_active_port()
            result = cli_integration.gemini_cli_status(
                self.directory,
                settings_path=self._cli_settings_path,
                port=effective_port,
                server_name=server_name,
            )
            return {"ok": True, **result}
        except (ValueError, OSError) as exc:
            return {"ok": False, "error": str(exc)}

    def install_cli_integration(
        self,
        *,
        port: int | None = None,
        server_name: str = cli_integration.DEFAULT_SERVER_NAME,
        rotate_token: bool = False,
    ) -> dict:
        try:
            effective_port = port if port is not None else self._running_active_port()
            result = cli_integration.install_gemini_cli(
                self.directory,
                settings_path=self._cli_settings_path,
                port=effective_port,
                server_name=server_name,
                rotate_token=rotate_token,
            )
        except (ValueError, OSError) as exc:
            return {"ok": False, "error": str(exc)}
        restarted = False
        if rotate_token and self._controller is not None:
            st = self._controller.status()
            if st["lifecycle"] in ("running", "starting"):
                restart_res = self._controller.restart()
                restarted = bool(restart_res.get("ok"))
        return {"ok": True, "restarted": restarted, **result}

    def uninstall_cli_integration(self, *, server_name: str = cli_integration.DEFAULT_SERVER_NAME) -> dict:
        try:
            result = cli_integration.uninstall_gemini_cli(
                self.directory,
                settings_path=self._cli_settings_path,
                server_name=server_name,
            )
            return {"ok": True, **result}
        except (ValueError, OSError) as exc:
            return {"ok": False, "error": str(exc)}

    def get_autostart_status(self, *, port: int | None = None) -> dict:
        try:
            result = autostart_mod.autostart_status(
                self.directory,
                platform=self._autostart_platform,
                launch_agents_dir=self._autostart_launch_agents_dir,
                executable=self._autostart_executable,
                port=port,
                runner=self._autostart_runner,
                registry=self._autostart_registry,
            )
            return {"ok": True, **result}
        except (ValueError, OSError) as exc:
            return {"ok": False, "error": str(exc)}

    def install_autostart(self, *, port: int | None = None) -> dict:
        try:
            result = autostart_mod.install_autostart(
                self.directory,
                platform=self._autostart_platform,
                launch_agents_dir=self._autostart_launch_agents_dir,
                executable=self._autostart_executable,
                port=port,
                runner=self._autostart_runner,
                registry=self._autostart_registry,
            )
        except (ValueError, OSError) as exc:
            return {"ok": False, "error": str(exc)}
        if not result.get("supported", False):
            return {"ok": False, "error": result.get("message", ""), **result}
        return {"ok": True, **result}

    def uninstall_autostart(self) -> dict:
        try:
            result = autostart_mod.uninstall_autostart(
                self.directory,
                platform=self._autostart_platform,
                launch_agents_dir=self._autostart_launch_agents_dir,
                executable=self._autostart_executable,
                runner=self._autostart_runner,
                registry=self._autostart_registry,
            )
        except (ValueError, OSError) as exc:
            return {"ok": False, "error": str(exc)}
        if not result.get("supported", False):
            return {"ok": False, "error": result.get("message", ""), **result}
        return {"ok": True, **result}

    def get_proxy_wizard_state(self) -> dict:
        state = proxy_wizard.get_wizard_state(
            self.directory,
            tunnel_adapter=self._effective_tunnel_adapter(),
            platform=self._effective_platform(),
        )
        # get_wizard_state already returns a sanitized config view plus a
        # top-level hasTunnelToken flag; re-deriving from the masked config would
        # always report False.
        return {"ok": True, **state}

    def render_proxy_template(self, kind: str, origin: str, local_port: int | None = None) -> dict:
        try:
            cfg = load_config(self.directory)
            resolved_port = port_number(
                local_port if local_port is not None else (cfg.get("local_port") or DEFAULT_PORT)
            )
            rendered = proxy_wizard.render_reverse_proxy_template(kind, origin, local_port=resolved_port)
            normalized_kind = (kind or "").strip().lower()
            return {
                "ok": True,
                "kind": normalized_kind,
                "origin": origin.strip().rstrip("/"),
                "localPort": resolved_port,
                "template": rendered,
            }
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}

    def check_cloudflared(self) -> dict:
        status = self._safe_cloudflared_status()
        if "error" in status:
            return {"ok": False, **status}
        return {"ok": True, **status}

    def probe_proxy_origin(self, origin: str, timeout: float = 8.0) -> dict:
        try:
            return proxy_wizard.probe_public_origin(
                origin,
                probe_adapter=self._effective_probe_adapter(),
                timeout=timeout,
                directory=self.directory,
            )
        except ValueError as exc:
            return {
                "ok": False,
                "status": "invalid_origin",
                "url": "",
                "httpStatus": None,
                "detail": str(exc),
                "hint": str(exc),
                "error": str(exc),
            }

    def save_proxy_wizard(self, payload: dict) -> dict:
        if not isinstance(payload, Mapping):
            return {"ok": False, "error": "Wizard payload must be an object."}
        existing_cfg = load_config(self.directory)
        proxy_mode = payload.get("proxyMode", payload.get("proxy_mode", existing_cfg["proxy_mode"]))
        origin = payload.get("origin")
        if origin is None:
            origin = existing_cfg["origin"] if proxy_mode in ("cloudflare_named", "self_hosted") else ""
        tunnel_token = payload.get("tunnelToken", payload.get("tunnel_token"))
        if tunnel_token is None or (isinstance(tunnel_token, str) and not tunnel_token.strip()):
            tunnel_token = existing_cfg["tunnel_token"] if proxy_mode == "cloudflare_named" else ""
        remote_auth = payload.get("remoteAuth", payload.get("remote_auth", "secret-url"))
        secret_token = payload.get("secretToken", payload.get("secret_token"))
        if isinstance(secret_token, str) and not secret_token.strip():
            secret_token = None
        rotate_secret = bool(payload.get("rotateSecret", payload.get("rotate_secret", False)))
        has_local_port = "localPort" in payload or "local_port" in payload
        local_port = payload.get("localPort", payload.get("local_port")) if has_local_port else None
        template_kind = payload.get("templateKind", payload.get("template_kind"))
        probe = bool(payload.get("probe", False))
        start_tunnel = bool(payload.get("startTunnel", payload.get("start_tunnel", False)))
        restart_if_running = bool(payload.get("restartIfRunning", payload.get("restart_if_running", True)))

        apply_kwargs = {
            "proxy_mode": proxy_mode,
            "origin": str(origin or ""),
            "tunnel_token": str(tunnel_token or ""),
            "remote_auth": str(remote_auth or "secret-url"),
            "secret_token": secret_token,
            "rotate_secret": rotate_secret,
            "template_kind": template_kind,
            "probe": probe,
            "start_tunnel": start_tunnel,
            "probe_adapter": self._effective_probe_adapter(),
            "tunnel_adapter": self._effective_tunnel_adapter(),
            "platform": self._effective_platform(),
        }
        # Sentinel distinction: absent means "leave saved value untouched";
        # explicit null/empty means "clear local_port".
        if has_local_port:
            apply_kwargs["local_port"] = local_port

        try:
            result = proxy_wizard.apply_wizard_config(self.directory, **apply_kwargs)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}

        restarted = False
        if restart_if_running and self._controller is not None:
            st = self._controller.status()
            if st["lifecycle"] in ("running", "starting"):
                restart_res = self._controller.restart()
                restarted = bool(restart_res.get("ok"))

        # apply_wizard_config already returns a sanitized config plus hasTunnelToken.
        return {"ok": True, **result, "restarted": restarted}

    def get_permission_presets(self) -> dict:
        return {
            "ok": True,
            "presets": permission_presets_metadata(directory=self.directory),
        }

    def apply_permission_preset(
        self,
        project_id: str,
        preset: str,
        *,
        connection_id: str | None = None,
        revision: int | None = None,
    ) -> dict:
        directory = self.directory
        pid = (project_id or "").strip()
        if not pid:
            return {"ok": False, "code": "invalid_policy", "error": t("approval.invalid_policy", directory=directory)}
        if not isinstance(preset, str) or preset not in PERMISSION_PRESETS:
            return {"ok": False, "code": "invalid_preset", "error": t("approval.invalid_preset", directory=directory)}

        dash_reply = self.dispatch({"v": 1, "op": "dashboard.get"})
        dash = dash_reply.get("data") if dash_reply.get("ok") else None
        online = isinstance(dash, dict) and (dash.get("service") or {}).get("state") == "ready"

        if online:
            target_cid = (connection_id or "").strip()
            if not target_cid:
                conns = dash.get("connections") or []
                if any(c.get("id") == REMOTE_SECRET_CONNECTION_ID for c in conns):
                    target_cid = REMOTE_SECRET_CONNECTION_ID
                elif conns:
                    target_cid = conns[0].get("id") or ""
            if not target_cid:
                return {"ok": False, "code": "unknown_connection", "error": t("approval.unknown_connection", directory=directory)}
            current_rev = revision
            if current_rev is None:
                existing = next(
                    (
                        row
                        for row in (dash.get("policies") or [])
                        if row.get("projectId") == pid and (row.get("policy") or {}).get("connectionId") == target_cid
                    ),
                    None,
                )
                current_rev = int(existing["revision"]) if existing is not None else 0
            reply = self.dispatch(
                {
                    "v": 1,
                    "op": "policy.applyPreset",
                    "projectId": pid,
                    "connectionId": target_cid,
                    "preset": preset,
                    "revision": current_rev,
                }
            )
            if reply.get("ok"):
                return {"ok": True, **(reply.get("data") or {})}
            err = reply.get("error") or {}
            return {
                "ok": False,
                "code": err.get("code") or "invalid_policy",
                "error": err.get("message") or t("approval.invalid_policy", directory=directory),
            }

        # Offline fallback: write expanded preset directly to control.sqlite3.
        target_cid = (connection_id or REMOTE_SECRET_CONNECTION_ID).strip()
        registry = read_json(directory / "projects.json", {"projects": {}, "default": None})
        projects_map = registry.get("projects") if isinstance(registry, dict) else {}
        if not isinstance(projects_map, dict) or pid not in projects_map:
            return {"ok": False, "code": "invalid_policy", "error": t("approval.invalid_policy", directory=directory)}
        proj_tasks = projects_map[pid].get("tasks") if isinstance(projects_map[pid], dict) else {}
        expanded = expand_permission_preset(
            preset,
            connection_id=target_cid,
            tasks=proj_tasks or (),
            plugins=(),
            commands=True,
        )
        store = Store(directory / "control.sqlite3")
        with store.tx() as db:
            saved_rev, _ = store.policy(db, target_cid, pid)
            expected_rev = saved_rev if revision is None else int(revision)
            if saved_rev != expected_rev:
                return {
                    "ok": False,
                    "code": "revision_conflict",
                    "error": t("approval.policy_revision_conflict", directory=directory),
                }
            label = (
                LOCAL_CONNECTION_LABEL
                if target_cid == LOCAL_CONNECTION_ID
                else REMOTE_SECRET_CONNECTION_LABEL
                if target_cid == REMOTE_SECRET_CONNECTION_ID
                else target_cid
            )
            db.execute("INSERT OR IGNORE INTO connections VALUES (?,?)", (target_cid, label))
            next_rev = expected_rev + 1
            db.execute(
                "INSERT OR REPLACE INTO policies VALUES (?,?,?,?)",
                (target_cid, pid, next_rev, json.dumps(expanded)),
            )
            store.event(
                db,
                None,
                target_cid,
                pid,
                "policy.save",
                "succeeded",
                t("activity.policy_saved", directory=directory, revision=next_rev),
            )
            store.stale_approvals(db, target_cid, pid)
        return {
            "ok": True,
            "projectId": pid,
            "policy": expanded,
            "revision": next_rev,
            "preset": preset,
        }

    def approve_link(self, raw_code: str) -> dict:
        directory = self.directory
        oauth_allowed, active_origin = self._resolve_oauth_pairing_state()
        if not oauth_allowed:
            return {
                "ok": False,
                "code": "oauth_disabled",
                "error": t("desktop.oauth_pairing_disabled", directory=directory),
            }
        code = extract_approval_code(raw_code)
        if not code:
            return {"ok": False, "error": t("desktop.pairing_code_missing", directory=directory)}
        if not active_origin:
            return {"ok": False, "error": t("desktop.pairing_service_unavailable", directory=directory)}
        auth = OwnerAuth(directory / "owner.sqlite3", active_origin, "registered project permissions")
        if not auth.approve(code):
            return {"ok": False, "error": t("desktop.pairing_code_invalid", directory=directory)}
        return {"ok": True, "message": t("desktop.pairing_approved", directory=directory)}

    def add_folder_path(self, folder_path: str) -> dict:
        """将指定目录加入工作区白名单（服务在线时热添加，离线时直接写入配置）。"""
        directory = self.directory
        cleaned = (folder_path or "").strip()
        if not cleaned:
            return {"ok": False, "error": t("desktop.no_folder_selected", directory=directory)}
        # 优先尝试通过运行中的控制面热添加（无需重启服务）
        reply = self.dispatch({"v": 1, "op": "projects.add", "path": cleaned})
        if reply.get("ok"):
            data = reply.get("data") or {}
            return {
                "ok": True,
                "projectId": data.get("projectId") or data.get("id") or Path(cleaned).name,
                "path": cleaned,
            }
        # 服务离线时回退到直接修改 projects.json
        error = reply.get("error", {})
        if error.get("code") == "unavailable":
            from .cli import edit_projects

            args = SimpleNamespace(
                command="add",
                path=Path(cleaned),
                name=None,
                default=False,
                replace=False,
                tasks_file=None,
            )
            try:
                with state_lock(directory):
                    project_id = edit_projects(directory, args)
                return {"ok": True, "projectId": project_id, "path": cleaned}
            except (ValueError, OSError) as exc:
                return {"ok": False, "error": t("desktop.add_folder_error", directory=directory, detail=exc)}
        return {"ok": False, "error": error.get("message") or t("desktop.add_folder_failed", directory=directory)}

    def remove_project(self, project_id: str) -> dict:
        """从工作区白名单移除指定项目（不删除磁盘文件；离线时直接更新 projects.json）。"""
        directory = self.directory
        cleaned = (project_id or "").strip()
        if not cleaned:
            return {"ok": False, "error": t("desktop.no_workspace_selected", directory=directory)}
        reply = self.dispatch({"v": 1, "op": "projects.remove", "projectId": cleaned})
        if reply.get("ok"):
            return {"ok": True, **(reply.get("data") or {})}
        error = reply.get("error", {})
        if error.get("code") == "unavailable":
            from .cli import config as read_projects_config, edit_projects

            args = SimpleNamespace(command="remove", name=cleaned)
            try:
                with state_lock(directory):
                    edit_projects(directory, args)
                    latest = read_projects_config(directory)
                return {
                    "ok": True,
                    "removedId": cleaned,
                    "defaultProjectId": latest.get("default"),
                    "projectsCount": len(latest.get("projects") or {}),
                }
            except (ValueError, OSError) as exc:
                return {"ok": False, "error": t("desktop.remove_workspace_error", directory=directory, detail=exc)}
        return {"ok": False, "error": error.get("message") or t("desktop.remove_workspace_failed", directory=directory)}

    def set_default_project(self, project_id: str) -> dict:
        """将已登记工作区设为默认工作区（服务在线时热切换，离线时直接更新配置与目录快照）。"""
        directory = self.directory
        cleaned = (project_id or "").strip()
        if not cleaned:
            return {"ok": False, "code": "invalid_name", "error": t("desktop.no_workspace_selected", directory=directory)}
        reply = self.dispatch({"v": 1, "op": "projects.setDefault", "projectId": cleaned})
        if reply.get("ok"):
            return {"ok": True, **(reply.get("data") or {})}
        error = reply.get("error", {})
        if error.get("code") == "unavailable":
            from .cli import NAME, config as read_projects_config
            from .control_store import Store

            if not NAME.fullmatch(cleaned):
                return {"ok": False, "code": "invalid_name", "error": t("workspace.invalid_id", directory=directory)}
            try:
                with state_lock(directory):
                    registry = read_projects_config(directory)
                    entries = dict(registry.get("projects") or {})
                    if cleaned not in entries:
                        return {
                            "ok": False,
                            "code": "not_found",
                            "error": t("workspace.not_found", directory=directory, project_id=cleaned),
                        }
                    registry["default"] = cleaned
                    write_json(directory / "projects.json", registry)
                    control_path = directory / "control.sqlite3"
                    if control_path.is_file():
                        store = Store(control_path)
                        with store.tx() as db:
                            rows = db.execute("SELECT instance, data FROM catalogs").fetchall()
                            for row in rows:
                                cat = json.loads(row["data"])
                                cat["default"] = cleaned
                                db.execute(
                                    "UPDATE catalogs SET data=? WHERE instance=?",
                                    (json.dumps(cat), row["instance"]),
                                )
                    spec = entries[cleaned]
                return {
                    "ok": True,
                    "id": cleaned,
                    "projectId": cleaned,
                    "path": spec.get("root", ""),
                    "tasks": list((spec.get("tasks") or {})),
                    "isDefault": True,
                    "defaultProjectId": cleaned,
                }
            except (ValueError, OSError, sqlite3.Error) as exc:
                return {"ok": False, "error": str(exc)}
        return {
            "ok": False,
            "code": error.get("code") or "set_default_failed",
            "error": error.get("message") or str(error),
        }

    def pick_folder_and_add(self) -> dict:
        if self._window is None:
            return {"ok": False, "error": t("desktop.window_not_ready", directory=self.directory)}
        import webview  # type: ignore

        dialog_type = getattr(webview, "FileDialog", None)
        mode = dialog_type.FOLDER if dialog_type is not None else webview.FOLDER_DIALOG
        selected = self._window.create_file_dialog(mode)
        if not selected:
            return {"ok": False, "cancelled": True}
        folder = selected[0] if isinstance(selected, (list, tuple)) else str(selected)
        return self.add_folder_path(folder)

    def copy_text(self, text: str) -> dict:
        ok = copy_to_clipboard(text)
        return {"ok": ok}

    def set_always_on_top(self, enabled: bool) -> dict:
        target = bool(enabled)
        if self._window is not None:
            if not set_window_on_top(self._window, target):
                return {
                    "ok": False,
                    "alwaysOnTop": self._user_pinned,
                    "error": t("desktop.toggle_pin_failed", directory=self.directory),
                }
        self._user_pinned = target
        return {"ok": True, "alwaysOnTop": self._user_pinned}

    def open_skill_folder(self) -> dict:
        if not self._skill_dir or not self._skill_dir.is_dir():
            return {"ok": False, "error": t("desktop.missing_skill_folder", directory=self.directory)}
        try:
            if sys.platform == "win32":
                os.startfile(str(self._skill_dir))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(self._skill_dir)])
            else:
                subprocess.Popen(["xdg-open", str(self._skill_dir)])
            return {"ok": True, "path": str(self._skill_dir)}
        except OSError as exc:
            return {"ok": False, "error": t("desktop.open_skill_folder_error", directory=self.directory, detail=exc)}


class SingleInstanceGuard:
    """防止桌面伴侣重复启动多份互相抢锁（Windows 用命名互斥锁，POSIX 用 fcntl.flock），重复启动时自动唤起已有窗口。"""

    def __init__(self, directory: Path):
        self.directory = directory
        self.wakeup_file = directory / "desktop_wakeup"
        self.lock_file = directory / "desktop.lock"
        self._handle = None
        self._lock_fh = None
        self.acquired = False

    def acquire(self) -> bool:
        if sys.platform != "win32":
            import fcntl

            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            fh = self.lock_file.open("a", encoding="utf-8")
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                fh.close()
                self.acquired = False
                return False
            except OSError:
                fh.close()
                raise
            self._lock_fh = fh
            self.acquired = True
            return True
        import ctypes
        import hashlib

        tag = hashlib.sha256(str(self.directory.resolve()).lower().encode("utf-8")).hexdigest()[:16]
        mutex_name = f"Local\\GeminiConnectDesktopApp_{tag}"
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.CreateMutexW(None, False, mutex_name)
        last_err = kernel32.GetLastError()
        ERROR_ALREADY_EXISTS = 183
        if handle and last_err == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            self.acquired = False
            return False
        self._handle = handle
        self.acquired = True
        return True

    def signal_existing(self) -> None:
        try:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.wakeup_file.write_text(str(time.time()), encoding="utf-8")
        except OSError:
            pass

    def release(self) -> None:
        if self._lock_fh is not None:
            try:
                import fcntl

                fcntl.flock(self._lock_fh, fcntl.LOCK_UN)
            except Exception:
                pass
            try:
                self._lock_fh.close()
            except Exception:
                pass
            self._lock_fh = None
        if self._handle and sys.platform == "win32":
            import ctypes

            try:
                ctypes.windll.kernel32.CloseHandle(self._handle)
            except Exception:
                pass
            self._handle = None
        self.acquired = False


class ApprovalWatcher:
    """后台监测本地待审批队列与单实例唤醒信号，有新审批时自动唤起并临时置顶桌面伴侣窗口。"""

    def __init__(self, directory: Path, on_new_pending, on_all_cleared, *,
                 on_wakeup=None, on_tick=None, interval: float = 0.8):
        self.directory = directory
        self.on_new_pending = on_new_pending
        self.on_all_cleared = on_all_cleared
        self.on_wakeup = on_wakeup
        self.on_tick = on_tick
        self.interval = interval
        self._stop = threading.Event()
        self._seen_pending: set[str] = set()
        self._had_pending = False
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def poll_once(self) -> set[str]:
        db_path = self.directory / "control.sqlite3"
        if not db_path.is_file():
            current: set[str] = set()
        else:
            try:
                conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=1.0)
                try:
                    rows = conn.execute(
                        "SELECT id FROM approvals WHERE status='pending' AND expires>?",
                        (time.time(),),
                    ).fetchall()
                finally:
                    conn.close()
                current = {row[0] for row in rows if row and row[0]}
            except (OSError, sqlite3.Error, KeyError, TypeError):
                return set(self._seen_pending)
        new_ids = current - self._seen_pending
        if new_ids:
            self._seen_pending |= new_ids
            self._had_pending = True
            self.on_new_pending(sorted(new_ids))
        elif self._had_pending and not current:
            self._had_pending = False
            self._seen_pending.clear()
            self.on_all_cleared()
        else:
            self._seen_pending &= current
        return current

    def _check_wakeup(self) -> None:
        if self.on_wakeup is None:
            return
        wake = self.directory / "desktop_wakeup"
        if wake.is_file():
            try:
                wake.unlink(missing_ok=True)
            except OSError:
                pass
            self.on_wakeup()

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                self._check_wakeup()
                self.poll_once()
                if self.on_tick is not None:
                    self.on_tick()
            except Exception:
                continue


def set_window_on_top(window, enabled: bool) -> bool:
    """线程安全地切换窗口置顶状态，避免 pywebview WinForms 跨线程写 Form.TopMost 导致界面卡死。"""
    target = bool(enabled)
    if window is None:
        return False
    if sys.platform == "win32":
        uid = getattr(window, "uid", None)
        if uid is not None:
            # Windows 下对真实 pywebview 窗口仅走 WinForms UI 线程派发 + Win32 SetWindowPos；
            # 异常或未找到窗体时记录日志并直接返回 False，绝不回退写 window.on_top 避免跨线程死锁。
            try:
                import ctypes
                from webview.platforms import winforms  # type: ignore

                form = winforms.BrowserView.instances.get(uid)
                if form is None or getattr(form, "IsDisposed", False):
                    logger.warning(
                        "Cannot toggle always-on-top: WinForms window instance unavailable (uid=%s)",
                        uid,
                    )
                    return False

                HWND_TOPMOST = -1
                HWND_NOTOPMOST = -2
                SWP_NOSIZE = 0x0001
                SWP_NOMOVE = 0x0002
                SWP_NOACTIVATE = 0x0010
                user32 = ctypes.windll.user32

                def _apply() -> None:
                    if getattr(form, "IsDisposed", False):
                        return
                    hwnd = int(form.Handle.ToInt64())
                    insert_after = HWND_TOPMOST if target else HWND_NOTOPMOST
                    user32.SetWindowPos(
                        ctypes.c_void_p(hwnd),
                        ctypes.c_void_p(insert_after),
                        0,
                        0,
                        0,
                        0,
                        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
                    )

                if form.InvokeRequired:
                    from System import Action  # type: ignore

                    form.BeginInvoke(Action(_apply))
                else:
                    _apply()
                # 仅同步 pywebview 内部标志，避免再次触发非线程安全的 winforms.set_on_top
                try:
                    setattr(window, "_Window__on_top", target)
                except Exception:
                    pass
                return True
            except Exception:
                logger.warning(
                    "Failed to toggle always-on-top on Windows via Win32 SetWindowPos (uid=%s)",
                    uid,
                    exc_info=True,
                )
                return False
    try:
        window.on_top = target
        return True
    except Exception:
        logger.warning("Failed to toggle window.on_top", exc_info=True)
        return False


def _set_windows_app_user_model_id(app_id: str = "GeminiConnect.DesktopCompanion") -> None:
    """为 Windows 进程设置独立 AppUserModelID，确保任务栏显示专属应用图标而非 Python 默认图标。"""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
    except Exception:
        pass


def _resolve_window_icon(ui_dir: Path, directory: Path) -> str | None:
    """定位桌面窗口与任务栏使用的 .ico 应用图标（必要时自动从高清 PNG 生成缓存）。"""
    icons_dir = ui_dir / "icons"
    ico_path = icons_dir / "icon.ico"
    if ico_path.is_file():
        return str(ico_path.resolve())
    for png_name in ("icon-256.png", "icon-128.png", "icon-48.png", "icon-32.png"):
        png_path = icons_dir / png_name
        if png_path.is_file():
            try:
                from PIL import Image  # type: ignore

                directory.mkdir(mode=0o700, parents=True, exist_ok=True)
                cached_ico = directory / "app_icon.ico"
                with Image.open(png_path) as img:
                    rgba = img.convert("RGBA")
                    rgba.save(
                        cached_ico,
                        format="ICO",
                        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
                    )
                return str(cached_ico.resolve())
            except Exception:
                return None
    return None


def _load_tray_image(ui_dir: Path):
    from PIL import Image, ImageDraw  # type: ignore

    for name in ("icon-128.png", "icon-48.png", "icon-256.png", "icon-32.png", "icon.ico"):
        icon_path = ui_dir / "icons" / name
        if icon_path.is_file():
            return Image.open(icon_path)
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse((6, 6, 58, 58), fill=(51, 103, 232, 255))
    draw.ellipse((20, 20, 44, 44), fill=(255, 255, 255, 255))
    return img


def run_desktop_companion(
    directory: Path,
    *,
    managed_state: dict | None = None,
    controller: ServiceController | None = None,
    use_tray: bool = True,
    start_hidden: bool = False,
    on_shutdown=None,
) -> None:
    """启动独立桌面审批伴侣窗口（以及可选的系统托盘图标）。"""
    try:
        import webview  # type: ignore
    except ImportError as exc:
        raise ValueError(t("desktop.missing_dependencies", directory=directory)) from exc

    macos = sys.platform == "darwin"
    _set_windows_app_user_model_id()

    ui_dir = resolve_ui_dir(directory=directory)
    # Cocoa 会用 webview.start 的图标覆盖 .app 的 Dock 图标。
    retina_icon = ui_dir / "icons" / "icon-1024.png"
    window_icon = str(retina_icon) if macos and retina_icon.is_file() else _resolve_window_icon(ui_dir, directory)
    assets = LocalStaticAssetServer(ui_dir)
    assets.start()

    api = DesktopBridgeApi(directory, managed_state=managed_state, controller=controller)
    exiting = threading.Event()
    tray_holder: dict = {"icon": None}
    lang = resolve_lang(load_ui_lang_pref(directory))
    tray_lang = lang

    window = webview.create_window(
        title=t("desktop.window_title", lang=lang),
        url=assets.index_url,
        js_api=api,
        width=440,
        height=760,
        min_size=(360, 520),
        resizable=True,
        hidden=start_hidden and use_tray,
    )
    api.attach_window(window)

    def notify_info(message: str):
        """Tray 菜单反馈：气泡优先，失败时直接弹窗提示。"""
        icon = tray_holder["icon"]
        if icon is not None and icon.visible and not macos:
            try:
                icon.notify(message, "Gemini Connect")
                return
            except Exception:
                pass
        try:
            window.evaluate_js(
                "window.__geminiBridgeDesktopToast && window.__geminiBridgeDesktopToast("
                + json.dumps(message, ensure_ascii=False) + ")"
            )
        except Exception:
            pass

    def show_window(*, focus_approvals: bool = False, force_top: bool = False):
        try:
            window.show()
            window.restore()
            if force_top or api.user_pinned:
                set_window_on_top(window, True)
            if focus_approvals:
                window.evaluate_js(
                    "window.__geminiBridgeDesktopFocusApprovals && window.__geminiBridgeDesktopFocusApprovals()"
                )
        except Exception:
            pass

    def clear_temp_top():
        if not api.user_pinned:
            try:
                set_window_on_top(window, False)
            except Exception:
                pass

    def shutdown_all():
        if exiting.is_set():
            return
        exiting.set()
        watcher.stop()
        if tray_holder["icon"] is not None and not macos:
            try:
                tray_holder["icon"].stop()
            except Exception:
                pass
        if on_shutdown is not None:
            try:
                on_shutdown()
            except Exception:
                pass
        try:
            window.destroy()
        except Exception:
            pass

    def on_closing():
        # Cocoa 的退出请求也会进入此事件。沿用 Mac 关闭即退出的行为。
        if not macos and use_tray and not exiting.is_set() and tray_holder["icon"] is not None:
            try:
                window.hide()
            except Exception:
                pass
            return False
        exiting.set()
        return True

    window.events.closing += on_closing

    def refresh_language():
        nonlocal lang, tray_lang
        if exiting.is_set():
            return
        # Native Messaging and the companion run in separate processes, so
        # read their shared preference even when the companion is hidden.
        lang = resolve_lang(load_ui_lang_pref(directory))
        icon = tray_holder["icon"]
        if icon is not None and icon.visible and tray_lang != lang:
            if macos:
                from PyObjCTools import AppHelper

                AppHelper.callAfter(icon.update_menu)
            else:
                icon.update_menu()
            tray_lang = lang
        title = t("desktop.window_title", lang=lang)
        if window.events.loaded.is_set() and window.title != title:
            window.title = title

    watcher = ApprovalWatcher(
        directory,
        on_new_pending=lambda _ids: show_window(focus_approvals=True, force_top=True),
        on_all_cleared=clear_temp_top,
        on_wakeup=lambda: show_window(focus_approvals=False, force_top=False),
        on_tick=refresh_language,
    )

    def start_tray():
        if not use_tray:
            return
        try:
            import pystray  # type: ignore
        except ImportError:
            return

        def copy_endpoint_action(_icon, _item):
            info = api.get_desktop_info()
            # 仅复制远程 HTTPS 地址；本机回环通道不能被 Gemini 网页端使用。
            target = info.get("mcpEndpoint") or ""
            remote_enabled = bool(info.get("remoteEnabled"))
            if remote_enabled and target:
                copy_to_clipboard(target)
                notify_info(t("desktop.tray_copied", lang=lang, url=target))
            elif remote_enabled:
                notify_info(t("desktop.tray_no_endpoint", lang=lang))
            else:
                notify_info(t("desktop.tray_local_only", lang=lang))

        def toggle_pin_action(_icon, _item):
            res = api.set_always_on_top(not api.user_pinned)
            try:
                pinned_js = "true" if res.get("alwaysOnTop") else "false"
                window.evaluate_js(
                    f"window.__geminiBridgeDesktopSyncPin && window.__geminiBridgeDesktopSyncPin({pinned_js})"
                )
            except Exception:
                pass

        def toggle_service_action(_icon, _item):
            if controller is None:
                return
            st = controller.status()
            if st["lifecycle"] in ("running", "starting"):
                controller.stop()
            else:
                controller.start()

        def label(key):
            return lambda _item: t(key, lang=lang)

        def service_label(_item):
            running = controller.status()["lifecycle"] in ("running", "starting")
            key = "desktop.tray_stop_service" if running else "desktop.tray_start_service"
            return t(key, lang=lang)

        def tray_action(callback):
            if not macos:
                return callback

            # Cocoa 在主线程派发菜单点击。等待 WebView 回调或服务启停会阻塞这个线程。
            from PyObjCTools import AppHelper

            def perform(icon, item):
                try:
                    callback(icon, item)
                finally:
                    if not exiting.is_set():
                        AppHelper.callAfter(icon.update_menu)

            def dispatch(icon, item):
                threading.Thread(target=perform, args=(icon, item), daemon=True).start()

            return dispatch

        items = [
            pystray.MenuItem(label("desktop.tray_open_console"), tray_action(lambda _i, _m: show_window()), default=True),
            pystray.MenuItem(label("desktop.tray_copy_mcp_url"), tray_action(copy_endpoint_action)),
        ]
        if controller is not None:
            items.append(pystray.MenuItem(service_label, tray_action(toggle_service_action)))
        items.extend([
            pystray.MenuItem(
                label("desktop.tray_pin_window"),
                tray_action(toggle_pin_action),
                checked=lambda _item: api.user_pinned,
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(label("desktop.tray_quit"), tray_action(lambda _i, _m: shutdown_all())),
        ])
        menu = pystray.Menu(*items)
        args = ("gemini-connect", _load_tray_image(ui_dir), "Gemini Connect", menu)
        if macos:
            from AppKit import NSApplication

            # pywebview 驱动 Cocoa 事件循环。NSStatusItem 的创建和显示都要在主线程。
            icon = pystray.Icon(*args, darwin_nsapplication=NSApplication.sharedApplication())
            icon.run_detached(setup=lambda _icon: None)
            icon.visible = True
        else:
            icon = pystray.Icon(*args)
            threading.Thread(target=icon.run, daemon=True).start()
        tray_holder["icon"] = icon

    def on_loaded():
        watcher.start()
        if not macos:
            start_tray()
        if start_hidden and use_tray and tray_holder["icon"] is None:
            show_window()

    try:
        if macos and use_tray:
            try:
                start_tray()
            except Exception:
                logger.warning("macOS status item unavailable", exc_info=True)
        webview.start(
            on_loaded,
            gui="edgechromium" if sys.platform == "win32" else None,
            icon=window_icon,
        )
    finally:
        exiting.set()
        watcher.stop()
        if tray_holder["icon"] is not None:
            try:
                if macos:
                    # stop() 会停止共享的 NSApplication 事件循环。
                    tray_holder["icon"].visible = False
                else:
                    tray_holder["icon"].stop()
            except Exception:
                pass
        assets.stop()
        if on_shutdown is not None:
            try:
                on_shutdown()
            except Exception:
                pass
