"""Proxy setup wizard core orchestration and reverse-proxy config templates."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import threading
from typing import Any
from urllib.parse import urlsplit

from .config import (
    PROXY_MODES,
    REMOTE_AUTH_MODES,
    ensure_secret_url_token,
    load_config,
    read_secret_url_token,
    safe_config_view,
    save_config,
    validate_token,
)
from .i18n import t
from .owner_auth import LOCAL_MCP_PATH, REMOTE_SECRET_CONNECTION_ID
from .proxy_adapters import (
    CloudflaredStatus,
    CloudflaredTunnelAdapter,
    HealthProbeAdapter,
    HealthProbeResult,
    TunnelAdapter,
    TunnelHandle,
    UrllibHealthProbeAdapter,
)
from .settings import DEFAULT_PORT, port_number, state_dir, validate_https_origin

PROXY_TEMPLATE_KINDS = ("nginx", "caddy")
_UNSET: Any = object()


def _resolve_dir(directory: Path | str | None) -> Path:
    return state_dir() if directory is None else Path(directory).expanduser()


def _effective_port(cfg: dict[str, Any], override: int | None = None) -> int:
    if override is not None:
        return port_number(override)
    if cfg.get("local_port") is not None:
        return port_number(cfg["local_port"])
    return DEFAULT_PORT


def render_reverse_proxy_template(
    kind: str,
    origin: str,
    local_port: int | None = None,
) -> str:
    """Render a minimal production-ready Nginx or Caddy reverse-proxy config for Gemini Connect.

    Includes Streamable HTTP streaming/non-buffering directives and explicitly disables/skips
    access logging on `/mcp/` so the 256-bit secret URL token is never written to proxy logs.
    """
    normalized_kind = (kind or "").strip().lower()
    if normalized_kind not in PROXY_TEMPLATE_KINDS:
        raise ValueError(f"Unsupported reverse-proxy template kind: {kind!r}. Choose from {PROXY_TEMPLATE_KINDS}.")
    validated_origin = validate_https_origin(origin)
    resolved_port = port_number(DEFAULT_PORT if local_port is None else local_port)
    parsed = urlsplit(validated_origin)
    hostname = parsed.hostname or ""
    site_addr = parsed.netloc if parsed.port not in (None, 443) else hostname

    if normalized_kind == "nginx":
        listen_port = parsed.port or 443
        return (
            f"# Minimal Nginx reverse proxy for Gemini Connect ({validated_origin})\n"
            f"server {{\n"
            f"    listen {listen_port} ssl;\n"
            f"    http2 on;\n"
            f"    server_name {hostname};\n"
            f"\n"
            f"    # Replace with your TLS certificate and private key paths:\n"
            f"    ssl_certificate     /etc/letsencrypt/live/{hostname}/fullchain.pem;\n"
            f"    ssl_certificate_key /etc/letsencrypt/live/{hostname}/privkey.pem;\n"
            f"\n"
            f"    # Disable access logging on /mcp/ so the 256-bit secret URL token is never logged.\n"
            f"    location /mcp/ {{\n"
            f"        access_log off;\n"
            f"        proxy_pass http://127.0.0.1:{resolved_port};\n"
            f"        proxy_http_version 1.1;\n"
            f"        proxy_set_header Host $http_host;\n"
            f"        proxy_set_header X-Forwarded-Proto $scheme;\n"
            f"        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;\n"
            f"        proxy_set_header Connection \"\";\n"
            f"        proxy_buffering off;\n"
            f"        proxy_request_buffering off;\n"
            f"        proxy_cache off;\n"
            f"        proxy_read_timeout 3600s;\n"
            f"        proxy_send_timeout 3600s;\n"
            f"    }}\n"
            f"\n"
            f"    # Public health check and optional OAuth / file transfer endpoints.\n"
            f"    location / {{\n"
            f"        proxy_pass http://127.0.0.1:{resolved_port};\n"
            f"        proxy_http_version 1.1;\n"
            f"        proxy_set_header Host $http_host;\n"
            f"        proxy_set_header X-Forwarded-Proto $scheme;\n"
            f"        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;\n"
            f"        proxy_set_header Connection \"\";\n"
            f"        proxy_buffering off;\n"
            f"        proxy_cache off;\n"
            f"        proxy_read_timeout 3600s;\n"
            f"        proxy_send_timeout 3600s;\n"
            f"    }}\n"
            f"}}\n"
        )

    return (
        f"# Minimal Caddyfile for Gemini Connect ({validated_origin})\n"
        f"{site_addr} {{\n"
        f"    # Skip access logs for /mcp/* so the 256-bit secret URL token is never logged.\n"
        f"    log {{\n"
        f"        output stdout\n"
        f"    }}\n"
        f"    log_skip /mcp/*\n"
        f"\n"
        f"    reverse_proxy 127.0.0.1:{resolved_port} {{\n"
        f"        # Streamable HTTP: flush responses immediately without buffering.\n"
        f"        flush_interval -1\n"
        f"        header_up Host {{http.request.hostport}}\n"
        f"        header_up X-Forwarded-Proto {{scheme}}\n"
        f"        header_up X-Forwarded-For {{remote_host}}\n"
        f"    }}\n"
        f"}}\n"
    )


def build_remote_mcp_url(
    origin: str,
    *,
    auth_mode: str = "secret-url",
    secret_token: str | None = None,
) -> str:
    """Build the remote MCP endpoint URL for the given HTTPS origin and auth mode."""
    text = (origin or "").strip()
    if not text:
        return ""
    normalized_origin = validate_https_origin(text)
    if auth_mode not in REMOTE_AUTH_MODES:
        raise ValueError(f"Unsupported remote_auth mode: {auth_mode!r}")
    if auth_mode == "oauth":
        return f"{normalized_origin}/mcp"
    if not secret_token:
        return ""
    return f"{normalized_origin}/mcp/{secret_token}"


def check_cloudflared(
    *,
    tunnel_adapter: TunnelAdapter | None = None,
    platform: str | None = None,
    directory: Path | str | None = None,
) -> dict[str, Any]:
    """Detect local `cloudflared` binary and return structured status + OS install hint."""
    adapter = tunnel_adapter or CloudflaredTunnelAdapter()
    state = _resolve_dir(directory) if directory is not None else None
    return adapter.detect_cloudflared(platform=platform, directory=state).to_dict()


def probe_public_origin(
    origin: str,
    *,
    probe_adapter: HealthProbeAdapter | None = None,
    timeout: float = 8.0,
    directory: Path | str | None = None,
) -> dict[str, Any]:
    """Probe `<origin>/healthz` via Seam 4 `HealthProbeAdapter` and return structured diagnosis."""
    adapter = probe_adapter or UrllibHealthProbeAdapter()
    state = _resolve_dir(directory) if directory is not None else None
    return adapter.probe(origin, timeout=timeout, directory=state).to_dict()


def get_wizard_state(
    directory: Path | str | None = None,
    *,
    tunnel_adapter: TunnelAdapter | None = None,
    platform: str | None = None,
) -> dict[str, Any]:
    """Read unified proxy wizard state for CLI or Desktop Companion consumption."""
    state = _resolve_dir(directory)
    cfg = load_config(state)
    effective_port = _effective_port(cfg)
    existing_secret = read_secret_url_token(state)
    remote_enabled = bool(cfg["remote_enabled"])
    auth_mode = cfg["remote_auth"]
    origin = cfg["origin"]
    mcp_path = ""
    if remote_enabled:
        if auth_mode == "oauth":
            mcp_path = "/mcp"
        elif existing_secret:
            mcp_path = f"/mcp/{existing_secret}"
    remote_url = (
        build_remote_mcp_url(origin, auth_mode=auth_mode, secret_token=existing_secret)
        if (remote_enabled and origin)
        else ""
    )
    cf_status = check_cloudflared(tunnel_adapter=tunnel_adapter, platform=platform, directory=state)
    oauth_hint = t("proxy.oauth_pairing_hint", directory=state) if (remote_enabled and auth_mode == "oauth") else ""
    return {
        "config": safe_config_view(cfg),
        "hasTunnelToken": bool(cfg.get("tunnel_token")),
        "effectivePort": effective_port,
        "localMcpUrl": f"http://127.0.0.1:{effective_port}{LOCAL_MCP_PATH}",
        "remoteEnabled": remote_enabled,
        "remoteAuth": auth_mode,
        "proxyMode": cfg["proxy_mode"],
        "origin": origin,
        "hasSecretToken": bool(existing_secret),
        "secretToken": existing_secret or "",
        "mcpPath": mcp_path,
        "remoteMcpUrl": remote_url,
        "connectionId": REMOTE_SECRET_CONNECTION_ID if (remote_enabled and auth_mode == "secret-url") else "",
        "oauthPairingHint": oauth_hint,
        "cloudflared": cf_status,
    }


def rotate_remote_secret(
    directory: Path | str | None = None,
    *,
    custom_token: str | None = None,
) -> dict[str, Any]:
    """Rotate (or replace with custom) the 256-bit remote secret URL token while keeping `remote-secret` cid."""
    state = _resolve_dir(directory)
    token = ensure_secret_url_token(state, rotate=(custom_token is None), custom_token=custom_token)
    cfg = load_config(state)
    origin = cfg.get("origin") or ""
    remote_url = build_remote_mcp_url(origin, auth_mode="secret-url", secret_token=token) if origin else ""
    return {
        "secretToken": token,
        "mcpPath": f"/mcp/{token}",
        "remoteMcpUrl": remote_url,
        "connectionId": REMOTE_SECRET_CONNECTION_ID,
        "config": safe_config_view(cfg),
    }


def start_configured_tunnel(
    directory: Path | str | None = None,
    *,
    tunnel_adapter: TunnelAdapter | None = None,
    local_port: int | None = None,
    stop_event: threading.Event | None = None,
    platform: str | None = None,
) -> TunnelHandle:
    """Start the Cloudflare tunnel configured in unified `config.json` and return a live stoppable handle."""
    state = _resolve_dir(directory)
    cfg = load_config(state)
    proxy_mode = cfg["proxy_mode"]
    port = _effective_port(cfg, override=local_port)
    adapter = tunnel_adapter or CloudflaredTunnelAdapter()
    if proxy_mode == "cloudflare_quick":
        return adapter.start_quick_tunnel(port, stop_event=stop_event, platform=platform, directory=state)
    if proxy_mode == "cloudflare_named":
        return adapter.start_named_tunnel(
            cfg["tunnel_token"],
            cfg["origin"],
            port,
            stop_event=stop_event,
            platform=platform,
            directory=state,
        )
    raise ValueError(f"Configured proxy_mode {proxy_mode!r} does not use a Cloudflare tunnel.")


def apply_wizard_config(
    directory: Path | str | None = None,
    *,
    proxy_mode: str,
    origin: str = "",
    tunnel_token: str = "",
    remote_auth: str = "secret-url",
    secret_token: str | None = None,
    rotate_secret: bool = False,
    local_port: Any = _UNSET,
    template_kind: str | None = None,
    probe: bool = False,
    start_tunnel: bool = False,
    probe_adapter: HealthProbeAdapter | None = None,
    tunnel_adapter: TunnelAdapter | None = None,
    probe_timeout: float = 8.0,
    platform: str | None = None,
) -> dict[str, Any]:
    """Validate, persist, and optionally verify a proxy wizard configuration."""
    state = _resolve_dir(directory)
    if proxy_mode not in PROXY_MODES:
        raise ValueError(f"proxy_mode must be one of {PROXY_MODES}.")
    if remote_auth not in REMOTE_AUTH_MODES:
        raise ValueError(f"remote_auth must be one of {REMOTE_AUTH_MODES}.")
    if secret_token is not None and rotate_secret:
        raise ValueError("Cannot specify both a custom secret_token and rotate_secret=True.")

    cleaned_origin = (origin or "").strip()
    cleaned_token = (tunnel_token or "").strip()
    if any(ord(ch) < 32 for ch in cleaned_token):
        raise ValueError("tunnel_token must not contain control characters.")

    patch: dict[str, Any] = {
        "proxy_mode": proxy_mode,
        "remote_auth": remote_auth,
    }
    if local_port is not _UNSET:
        if local_port is None or (isinstance(local_port, str) and not local_port.strip()):
            patch["local_port"] = None
        else:
            patch["local_port"] = port_number(local_port)

    if proxy_mode == "none":
        patch["remote_enabled"] = False
        patch["origin"] = ""
        patch["tunnel_token"] = ""
        persisted_origin = ""
    elif proxy_mode == "cloudflare_quick":
        patch["remote_enabled"] = True
        patch["origin"] = ""
        patch["tunnel_token"] = ""
        persisted_origin = ""
    elif proxy_mode == "cloudflare_named":
        if not cleaned_token:
            raise ValueError(t("desktop.named_tunnel_missing_token", directory=state))
        persisted_origin = validate_https_origin(cleaned_origin)
        patch["remote_enabled"] = True
        patch["origin"] = persisted_origin
        patch["tunnel_token"] = cleaned_token
    else:  # self_hosted
        persisted_origin = validate_https_origin(cleaned_origin)
        patch["remote_enabled"] = True
        patch["origin"] = persisted_origin
        patch["tunnel_token"] = ""

    # Validate template kind early before writing anything if requested
    effective_template_kind = (template_kind or "").strip().lower()
    if effective_template_kind and effective_template_kind not in PROXY_TEMPLATE_KINDS:
        raise ValueError(
            f"Unsupported reverse-proxy template kind: {template_kind!r}. Choose from {PROXY_TEMPLATE_KINDS}."
        )

    # Ensure / validate secret token before saving config so invalid custom secrets fail atomically
    active_secret: str | None = read_secret_url_token(state)
    if patch["remote_enabled"] and remote_auth == "secret-url":
        active_secret = ensure_secret_url_token(state, rotate=rotate_secret, custom_token=secret_token)
    elif secret_token is not None or rotate_secret:
        active_secret = ensure_secret_url_token(state, rotate=rotate_secret, custom_token=secret_token)

    saved_cfg = save_config(state, patch)
    effective_port = _effective_port(saved_cfg)

    rendered_template = ""
    if proxy_mode == "self_hosted" and effective_template_kind:
        rendered_template = render_reverse_proxy_template(effective_template_kind, persisted_origin, effective_port)

    cloudflared_info: CloudflaredStatus | None = None
    active_origin = persisted_origin
    probe_result: HealthProbeResult | None = None

    if proxy_mode in ("cloudflare_quick", "cloudflare_named"):
        t_adapter = tunnel_adapter or CloudflaredTunnelAdapter()
        cloudflared_info = t_adapter.detect_cloudflared(platform=platform, directory=state)
        if start_tunnel:
            handle: TunnelHandle | None = None
            try:
                if proxy_mode == "cloudflare_quick":
                    handle = t_adapter.start_quick_tunnel(effective_port, platform=platform, directory=state)
                else:
                    handle = t_adapter.start_named_tunnel(
                        saved_cfg["tunnel_token"],
                        persisted_origin,
                        effective_port,
                        platform=platform,
                        directory=state,
                    )
                active_origin = handle.origin
                if probe and active_origin:
                    p_adapter = probe_adapter or UrllibHealthProbeAdapter()
                    probe_result = p_adapter.probe(active_origin, timeout=probe_timeout, directory=state)
            finally:
                if handle is not None:
                    handle.stop()
        elif probe and active_origin:
            p_adapter = probe_adapter or UrllibHealthProbeAdapter()
            probe_result = p_adapter.probe(active_origin, timeout=probe_timeout, directory=state)
    elif probe and active_origin:
        p_adapter = probe_adapter or UrllibHealthProbeAdapter()
        probe_result = p_adapter.probe(active_origin, timeout=probe_timeout, directory=state)

    mcp_path = ""
    if saved_cfg["remote_enabled"]:
        if remote_auth == "oauth":
            mcp_path = "/mcp"
        elif active_secret:
            mcp_path = f"/mcp/{active_secret}"

    remote_mcp_url = (
        build_remote_mcp_url(active_origin, auth_mode=remote_auth, secret_token=active_secret)
        if (saved_cfg["remote_enabled"] and active_origin)
        else ""
    )
    oauth_hint = t("proxy.oauth_pairing_hint", directory=state) if (saved_cfg["remote_enabled"] and remote_auth == "oauth") else ""

    return {
        "saved": True,
        "config": safe_config_view(saved_cfg),
        "hasTunnelToken": bool(saved_cfg.get("tunnel_token")),
        "effectivePort": effective_port,
        "activeOrigin": active_origin,
        "remoteEnabled": bool(saved_cfg["remote_enabled"]),
        "remoteAuth": remote_auth,
        "proxyMode": proxy_mode,
        "secretToken": active_secret or "",
        "mcpPath": mcp_path,
        "remoteMcpUrl": remote_mcp_url,
        "localMcpUrl": f"http://127.0.0.1:{effective_port}{LOCAL_MCP_PATH}",
        "connectionId": REMOTE_SECRET_CONNECTION_ID if (saved_cfg["remote_enabled"] and remote_auth == "secret-url") else "",
        "templateKind": effective_template_kind,
        "template": rendered_template,
        "probe": probe_result.to_dict() if probe_result is not None else None,
        "cloudflared": cloudflared_info.to_dict() if cloudflared_info is not None else None,
        "oauthPairingHint": oauth_hint,
    }


def format_setup_summary(result: dict[str, Any], *, include_template: bool = True) -> list[str]:
    """Format a wizard result dictionary into concise human-readable terminal lines."""
    lines: list[str] = [
        f"Mode: {result['proxyMode']} (remote_enabled={result['remoteEnabled']}, auth={result['remoteAuth']})",
        f"Local CLI MCP endpoint: {result['localMcpUrl']}",
    ]
    cf = result.get("cloudflared")
    if isinstance(cf, dict):
        if cf.get("installed"):
            version_text = f" ({cf['version']})" if cf.get("version") else ""
            lines.append(f"cloudflared: found at {cf['executable']}{version_text}")
        else:
            lines.append(f"cloudflared: not found — {cf.get('installHint', '')}")
    if include_template and result.get("template"):
        lines.append(f"\n--- {result['templateKind'].upper()} Reverse Proxy Template ---")
        lines.append(result["template"].rstrip("\n"))
        lines.append("--- End Template ---\n")
    if result.get("remoteMcpUrl"):
        lines.append(f"Remote MCP endpoint: {result['remoteMcpUrl']}")
    elif result.get("remoteEnabled") and result.get("proxyMode") == "cloudflare_quick":
        lines.append("Next step: run `gemini-connect tunnel` to obtain a live trycloudflare.com URL.")
    if result.get("oauthPairingHint"):
        lines.append(f"OAuth pairing: {result['oauthPairingHint']}")
    probe = result.get("probe")
    if isinstance(probe, dict):
        status_label = "OK" if probe.get("ok") else f"FAILED ({probe.get('status')})"
        lines.append(f"Public /healthz probe [{status_label}]: {probe.get('url')}")
        if probe.get("hint"):
            lines.append(f"  Hint: {probe['hint']}")
    return lines


_MODE_MENU = (
    ("1", "none", "Local only (Gemini CLI on this machine)"),
    ("2", "cloudflare_quick", "Cloudflare Quick Tunnel (zero-domain temporary HTTPS URL)"),
    ("3", "cloudflare_named", "Cloudflare Named Tunnel (fixed HTTPS domain + Tunnel Token)"),
    ("4", "self_hosted", "Self-hosted reverse proxy (Nginx or Caddy)"),
)


def _prompt_yes_no(input_fn: Callable[[str], str], prompt: str, *, default: bool) -> bool:
    while True:
        raw = input_fn(prompt).strip().lower()
        if not raw:
            return default
        if raw in ("y", "yes"):
            return True
        if raw in ("n", "no"):
            return False


def run_interactive_setup(
    directory: Path | str | None = None,
    *,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
    probe_adapter: HealthProbeAdapter | None = None,
    tunnel_adapter: TunnelAdapter | None = None,
    platform: str | None = None,
    enable_probe: bool | None = None,
    local_port: int | None = None,
    start_tunnel: bool | None = None,
) -> dict[str, Any]:
    """Run the interactive step-by-step proxy setup wizard and persist unified configuration."""
    state = _resolve_dir(directory)
    existing_cfg = load_config(state)
    existing_secret = read_secret_url_token(state)
    effective_port = _effective_port(existing_cfg, override=local_port)

    output_fn("Gemini Connect Proxy Setup Wizard")
    output_fn(f"Current mode: {existing_cfg['proxy_mode']} | auth: {existing_cfg['remote_auth']} | port: {effective_port}")
    for idx, mode_key, label in _MODE_MENU:
        output_fn(f"  {idx}) {mode_key} — {label}")

    mode_lookup = {idx: mode_key for idx, mode_key, _ in _MODE_MENU}
    mode_lookup.update({mode_key: mode_key for _, mode_key, _ in _MODE_MENU})
    default_mode = existing_cfg["proxy_mode"] if existing_cfg["proxy_mode"] in PROXY_MODES else "none"
    selected_mode = ""
    while not selected_mode:
        choice = input_fn(f"Select mode [1-4, default={default_mode}]: ").strip().lower()
        if not choice:
            selected_mode = default_mode
        elif choice in mode_lookup:
            selected_mode = mode_lookup[choice]
        else:
            output_fn("Invalid choice. Enter 1, 2, 3, 4, or a mode name.")

    if selected_mode == "none":
        result = apply_wizard_config(
            state,
            proxy_mode="none",
            local_port=local_port if local_port is not None else _UNSET,
        )
        for line in format_setup_summary(result):
            output_fn(line)
        return result

    origin = ""
    tunnel_token = ""
    template_kind = ""
    template_printed = False
    cf_adapter = tunnel_adapter or CloudflaredTunnelAdapter()
    cf_status: CloudflaredStatus | None = None

    if selected_mode in ("cloudflare_quick", "cloudflare_named"):
        cf_status = cf_adapter.detect_cloudflared(platform=platform, directory=state)
        if cf_status.installed:
            version_suffix = f" ({cf_status.version})" if cf_status.version else ""
            output_fn(f"Detected cloudflared: {cf_status.executable}{version_suffix}")
        else:
            output_fn(f"cloudflared not found. {cf_status.install_hint}")

    if selected_mode == "cloudflare_named":
        existing_token = existing_cfg.get("tunnel_token") or ""
        while True:
            token_prompt = (
                "Cloudflare Tunnel Token [Enter to keep saved token]: "
                if existing_token
                else "Cloudflare Tunnel Token: "
            )
            raw_token = input_fn(token_prompt).strip()
            candidate = raw_token or existing_token
            if candidate and not any(ord(ch) < 32 for ch in candidate):
                tunnel_token = candidate
                break
            output_fn("Tunnel Token cannot be empty or contain control characters.")

    if selected_mode in ("cloudflare_named", "self_hosted"):
        existing_origin = existing_cfg.get("origin") or ""
        while True:
            origin_prompt = (
                f"Public HTTPS origin [default={existing_origin}]: "
                if existing_origin
                else "Public HTTPS origin (e.g. https://mcp.example.com): "
            )
            raw_origin = input_fn(origin_prompt).strip()
            candidate = raw_origin or existing_origin
            try:
                origin = validate_https_origin(candidate)
                break
            except ValueError as exc:
                output_fn(f"Invalid origin: {exc}")

    if selected_mode == "self_hosted":
        while True:
            raw_tpl = input_fn("Reverse proxy template [nginx/caddy/skip, default=nginx]: ").strip().lower()
            if not raw_tpl:
                template_kind = "nginx"
                break
            if raw_tpl in PROXY_TEMPLATE_KINDS:
                template_kind = raw_tpl
                break
            if raw_tpl in ("skip", "none"):
                template_kind = ""
                break
            output_fn("Enter 'nginx', 'caddy', or 'skip'.")
        if template_kind:
            rendered = render_reverse_proxy_template(template_kind, origin, effective_port)
            output_fn(f"\n--- {template_kind.upper()} Reverse Proxy Template ---")
            output_fn(rendered.rstrip("\n"))
            output_fn("--- End Template ---\n")
            template_printed = True

    enable_oauth = _prompt_yes_no(
        input_fn,
        "Enable OAuth 2.1 advanced authentication instead of secret-url? [y/N]: ",
        default=False,
    )
    remote_auth = "oauth" if enable_oauth else "secret-url"

    custom_secret: str | None = None
    rotate_secret = False
    if remote_auth == "secret-url":
        if existing_secret:
            secret_prompt = (
                'Secret URL token [Enter=keep existing, "rotate"=new 256-bit token, or paste custom 32+ char token]: '
            )
        else:
            secret_prompt = (
                "Secret URL token [Enter=auto-generate 256-bit token, or paste custom 32+ char token]: "
            )
        while True:
            raw_secret = input_fn(secret_prompt).strip()
            if not raw_secret:
                break
            if raw_secret.lower() == "rotate":
                rotate_secret = True
                break
            try:
                custom_secret = validate_token(raw_secret, name="Secret URL token")
                break
            except ValueError as exc:
                output_fn(f"Invalid secret token: {exc}")
    else:
        output_fn(t("proxy.oauth_pairing_hint", directory=state))

    should_probe = False
    should_start_tunnel = False
    if selected_mode == "self_hosted":
        if enable_probe is not None:
            should_probe = enable_probe
        else:
            should_probe = _prompt_yes_no(
                input_fn,
                "Run public /healthz connectivity probe now? [Y/n]: ",
                default=True,
            )
    elif selected_mode == "cloudflare_named":
        if enable_probe is not None:
            should_probe = enable_probe
        else:
            should_probe = _prompt_yes_no(
                input_fn,
                "Run public /healthz connectivity probe now? [Y/n]: ",
                default=True,
            )
        if start_tunnel is not None:
            should_start_tunnel = bool(start_tunnel)
        elif should_probe and cf_status is not None and cf_status.installed:
            should_start_tunnel = _prompt_yes_no(
                input_fn,
                "Start the Cloudflare Named Tunnel temporarily for this probe? [y/N]: ",
                default=False,
            )
    elif selected_mode == "cloudflare_quick" and cf_status is not None and cf_status.installed:
        if start_tunnel is True:
            should_start_tunnel = True
            should_probe = True if enable_probe is None else enable_probe
        elif enable_probe is not None:
            should_probe = enable_probe
            should_start_tunnel = enable_probe
        else:
            test_now = _prompt_yes_no(
                input_fn,
                "Test Quick Tunnel startup and /healthz probe now? [y/N]: ",
                default=False,
            )
            should_probe = test_now
            should_start_tunnel = test_now

    result = apply_wizard_config(
        state,
        proxy_mode=selected_mode,
        origin=origin,
        tunnel_token=tunnel_token,
        remote_auth=remote_auth,
        secret_token=custom_secret,
        rotate_secret=rotate_secret,
        local_port=local_port if local_port is not None else _UNSET,
        template_kind=template_kind or None,
        probe=should_probe,
        start_tunnel=should_start_tunnel,
        probe_adapter=probe_adapter,
        tunnel_adapter=cf_adapter,
        platform=platform,
    )
    for line in format_setup_summary(result, include_template=not template_printed):
        output_fn(line)
    return result


__all__ = [
    "PROXY_TEMPLATE_KINDS",
    "apply_wizard_config",
    "build_remote_mcp_url",
    "check_cloudflared",
    "format_setup_summary",
    "get_wizard_state",
    "probe_public_origin",
    "render_reverse_proxy_template",
    "rotate_remote_secret",
    "run_interactive_setup",
    "start_configured_tunnel",
]
