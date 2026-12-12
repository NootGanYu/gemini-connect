"""Per-project Gemini Custom MCP App connectors.

Each local project gets its own connector URL (project-scoped token) so a
Gemini tab can only touch that directory. Registration in Gemini's settings
is attempted automatically through CDP; anything requiring human consent
(login, CAPTCHA, terms) is left to the owner.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import unicodedata
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

from . import connector_store as cs
from .config import load_config
from .delegate_sessions import GEMINI_HOME, SessionStore, is_gemini_url, make_record
from .settings import read_json, state_lock, validate_https_origin, write_json

# Opening the connector settings: the CLI never hardcodes a guessed Gemini
# settings URL. It opens Gemini and tries the "Manage connected apps" entry in
# the @ menu; a user-provided override can point straight at the settings page.
ALLOWED_SETTINGS_HOSTS = ("gemini.google.com",)


def _settings_url() -> str:
    return os.environ.get("GEMINI_CONNECT_CONNECTOR_SETTINGS_URL", "").strip() or GEMINI_HOME


def _validate_settings_url(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_SETTINGS_HOSTS:
        raise ConnectorError("invalid_settings_url", "Connector settings URL must be an https Gemini URL.")
    return url


class ConnectorError(RuntimeError):
    def __init__(self, reason: str, detail: str = ""):
        super().__init__(detail or reason)
        self.reason = reason
        self.detail = detail


def _stable_origin(directory: Path) -> str:
    runtime = read_json(directory / "runtime.json", {})
    origin = (runtime.get("origin") or load_config(directory).get("origin") or "").rstrip("/")
    if not origin.startswith("https://"):
        raise ConnectorError(
            "unstable_origin",
            "Configure a stable HTTPS origin (Cloudflare Named Tunnel or self-hosted proxy) before creating connectors.",
        )
    host = urlsplit(origin).hostname or ""
    if host.endswith("trycloudflare.com"):
        raise ConnectorError(
            "unstable_origin",
            "Quick Tunnel origins change on restart; use a Named Tunnel or self-hosted origin for stable connectors.",
        )
    return origin


def _web_binding(directory: Path, project: str, *, register_name: bool = False) -> tuple:
    """Resolve the live endpoint, never the saved proxy config or shared URL."""
    from .native_host import health

    registry = read_json(directory / 'projects.json', {})
    spec = registry.get('projects', {}).get(project)
    if not project or not isinstance(spec, dict) or not spec.get('root'):
        raise ConnectorError('unknown_project')
    origin, service = health(directory)
    if not origin or service.get('origin') != origin:
        raise ConnectorError('service_unavailable')
    if service.get('remoteEnabled') is not True or service.get('authMode') != 'secret-url':
        raise ConnectorError('remote_secret_url_required')
    try:
        origin = validate_https_origin(origin)
    except ValueError:
        raise ConnectorError('unstable_origin') from None
    if urlsplit(origin).hostname.endswith('trycloudflare.com'):
        raise ConnectorError('unstable_origin')

    # A legacy top-level token only counts if explicitly bound to this project.
    token = cs.resolved_project_token(directory, project)
    bindings = cs.token_bindings(directory)
    matches = [b for b in bindings if b.project == project]
    raw = cs.read_secret_config(directory)
    values = [raw.get('token')] + [r.get('token') for r in raw.get('projects', {}).values()
                                   if isinstance(r, dict)]
    if (not token or values.count(token) != 1 or len(matches) != 1 or matches[0].token != token
            or matches[0].cid != cs.project_connection_id(project)):
        raise ConnectorError('project_binding_required')

    # Don't overwrite malformed metadata via the store's tolerant reader.
    records = read_json(directory / cs.CONNECTORS_FILENAME, {'projects': {}})['projects']
    record = records.get(project)
    name = (cs.connector_name(directory, project) if project in records
            else cs.default_connector_name(project, registry.get('default')))
    if (not name or any(ord(c) < 32 for c in name) or any(b.token in name or b.token in project for b in bindings)
            or any(not isinstance(r, dict) or not isinstance(r.get('name'), str) or not r['name'].strip()
                   for r in records.values())):
        raise ConnectorError('invalid_connector_metadata')

    def key(text):
        return ' '.join(unicodedata.normalize('NFKC', text).casefold().split())

    if any(key(r['name']) == key(name) for other, r in records.items() if other != project):
        raise ConnectorError('duplicate_name')
    if record is None and register_name:
        record = cs.write_connector(directory, project, {
            'name': name, 'originHint': origin, 'tokenSource': 'legacy' if raw.get('token') == token else 'project',
            'verifiedAt': 0, 'lastVerify': '',
        })
    if record is None or cs.connector_name(directory, project) != name:
        raise ConnectorError('connector_changed')
    return name, f'{origin}/mcp/{token}', spec['root'], bool(record.get('verifiedAt') or record.get('lastVerify') == 'ok')


def prepare_web_connector(directory: Path, project: str, browser: str, *, cdp_port: int = 9222) -> dict:
    """Explicit, post-approval init only. Never issue credentials or dispatch a task.

    Old and new connectors require a unique @ option AND an independent live
    settings readback of the exact project endpoint. A historical verify, a
    submit receipt or a checkpoint alone is never enough. The caller still
    gates the real probe on live permissions and verifies its audit/lease.
    """
    if browser not in ('ego', 'cdp'):
        return {'ok': False, 'reason': 'invalid_browser'}
    if browser == 'cdp' and (type(cdp_port) is not int or not 1 <= cdp_port <= 65535):
        return {'ok': False, 'reason': 'invalid_cdp_port'}
    if not (directory / 'projects.json').is_file():
        return {'ok': False, 'reason': 'state_not_initialized'}
    # A separate lock: the daemon owns the top-level instance lock. Serialize
    # name registration and the write-ahead submit barrier across both drivers.
    base = directory / 'web_connectors'
    try:
        with state_lock(base):
            return _prepare_web(directory, base, project, browser, cdp_port)
    except ConnectorError as exc:
        return {'ok': False, 'reason': exc.reason}
    except ValueError:
        return {'ok': False, 'reason': 'busy_or_invalid_state'}
    except Exception:
        # Neither driver errors nor subprocess output are safe for CLI JSON.
        return {'ok': False, 'reason': 'connector_unavailable'}


def _prepare_web(directory, base, project, browser, cdp_port):
    from .connector_ego import ConnectorPage

    path = base / (hashlib.sha256(project.encode()).hexdigest() + '.json')
    previous = read_json(path, None)
    if path.exists() and (not isinstance(previous, dict) or type(previous.get('observeOnly')) is not bool):
        raise ConnectorError('invalid_checkpoint')
    binding = _web_binding(directory, project, register_name=True)
    name, url, root, historical = binding
    digest = hashlib.sha256(json.dumps([project, root, name, url]).encode()).hexdigest()
    state = {'binding': digest, 'observeOnly': historical, 'space': secrets.token_hex(12)}
    if previous:
        state['observeOnly'] |= previous['observeOnly'] or previous.get('binding') != digest
        state['space'] = previous['space']

    def save(phase):
        state['phase'] = phase
        write_json(path, state, mode=0o600)

    def recheck():
        if _web_binding(directory, project) != binding:
            raise ConnectorError('binding_changed')

    def stop(reason):
        if reason in ('duplicate_name', 'binding_unconfirmed', 'submission_uncertain'):
            state['observeOnly'] = True
        save(reason)
        return {'ok': False, 'reason': reason}

    save('checking')
    page = ConnectorPage(directory, project, browser, cdp_port, state['space'], name, url)
    try:
        for attempt in range(2):
            menu = page.step('start')
            if menu != 'focused':
                return stop(menu)
            listed = page.step('menu')
            if listed not in ('listed', 'missing'):
                return stop(listed)
            if listed == 'listed':
                state['observeOnly'] = True
            save(listed)
            status = page.step('inspect')
            if status == 'details':
                status = page.step('details')
            if status == 'matched':
                state['observeOnly'] = True
                if listed != 'listed':
                    return stop('mention_missing')
                recheck()
                page.finish()
                save('probe_possible')
                return {'ok': True, 'reason': 'probe_possible', 'expected_cid': cs.project_connection_id(project)}
            if status != 'absent':
                return stop(status)
            if state['observeOnly'] or attempt:
                return stop('binding_unconfirmed')
            recheck()
            status = page.step('open')
            if status != 'opened':
                return stop(status)
            save('opened')
            status = page.step('form')
            if status != 'ready':
                return stop(status)
            recheck()
            # Persist BEFORE the first secret-bearing operation. Even loss of
            # the entire process now permits only inspection, never resubmit.
            state['observeOnly'] = True
            save('submission_uncertain')
            status = page.step('submit')
            if status != 'submitted':
                return stop(status)
            status = page.step('after')
            if status != 'created':
                return stop(status)
            save('submitted')
        return stop('binding_unconfirmed')
    finally:
        page.close()


def setup_project_connector(
    directory: Path,
    project: str,
    *,
    name: str | None = None,
    new_token: bool = False,
    rotate: bool = False,
    open_page: bool = True,
    auto_submit: bool = True,
    cdp_port: int = 9222,
) -> dict:
    projects_path = directory / "projects.json"
    if not projects_path.is_file():
        raise ConnectorError("state_not_initialized", "Run `gemini-connect init` first.")
    registry = read_json(projects_path, {"projects": {}, "default": None})
    if project not in registry.get("projects", {}):
        raise ConnectorError("unknown_project", f"Unknown registered project {project!r}.")
    origin = _stable_origin(directory)

    default_project = registry.get("default")
    legacy_bound = cs.legacy_token_binding(directory)
    legacy_revoked = False
    if (new_token or rotate) and legacy_bound == project:
        # 默认项目改用独立 token 时，旧 legacy URL 必须失效，而不是保留成无绑定 URL。
        legacy_revoked = cs.revoke_legacy_token(directory)
    use_legacy = (
        not new_token
        and not rotate
        and project == default_project
        and legacy_bound in (None, project)
    )
    if use_legacy:
        if legacy_bound is None:
            cs.bind_legacy_token(directory, project)
        token = cs.resolved_project_token(directory, project)
        if token is None:
            token = cs.ensure_project_token(directory, project)
        token_source = "legacy"
    else:
        token = cs.ensure_project_token(directory, project, rotate=rotate)
        token_source = "project"

    connector_name = (name or "").strip() or cs.default_connector_name(project, default_project)
    existing_names = {
        record.get("name")
        for other, record in cs.read_connectors(directory).items()
        if other != project
    }
    if connector_name in existing_names:
        raise ConnectorError("duplicate_name", f"Another project already uses connector name {connector_name!r}.")

    previous = cs.read_connector(directory, project) or {}
    preserve_verification = (
        previous.get("name") == connector_name
        and previous.get("originHint") == origin
        and previous.get("tokenSource") == token_source
        and not rotate
        and not new_token
    )
    record = {
        "name": connector_name,
        "tokenSource": token_source,
        "originHint": origin,
        "verifiedAt": (previous.get("verifiedAt") or 0) if preserve_verification else 0,
        "lastVerify": (previous.get("lastVerify") or "") if preserve_verification else "",
    }
    cs.write_connector(directory, project, record)
    _write_connector_doc(directory)
    url = f"{origin}/mcp/{token}"
    payload = {
        "ok": True,
        "project": project,
        "name": connector_name,
        "redactedUrl": f"{origin}/mcp/{cs.redact_token(token)}",
        "settingsUrl": _settings_url(),
        "tokenSource": token_source,
        "legacyTokenRevoked": legacy_revoked,
        "needsHuman": True,
        "restartRequired": True,
        "message": (
            "Restart the Gemini Connect daemon so the new connector URL is accepted, create it in "
            f"Gemini if needed, then run `gemini-connect connector verify {project}`."
        ),
    }
    if open_page:
        automation = try_autofill(
            directory, project, connector_name, url, auto_submit=auto_submit, cdp_port=cdp_port
        )
        payload["automation"] = automation
        if automation.get("submitted"):
            # 创建成功后立即验证并写回 verifiedAt；失败不影响 setup 结果。
            try:
                verified = verify_connector(directory, project, cdp_port=cdp_port)
                automation["verified"] = bool(verified.get("verified"))
                payload["needsHuman"] = False
            except ConnectorError as exc:
                automation["verified"] = False
                automation["verifyError"] = exc.reason
    return payload


def copy_to_clipboard(text: str) -> bool:
    if sys.platform == "darwin" and shutil.which("pbcopy"):
        proc = subprocess.run(["pbcopy"], input=text.encode(), check=False)
        return proc.returncode == 0
    if sys.platform == "win32":
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", "Set-Clipboard -Value ([Console]::In.ReadToEnd())"],
                input=text.encode(), check=False,
            )
            return proc.returncode == 0
        except OSError:
            return False
    if shutil.which("xclip"):
        return subprocess.run(["xclip", "-selection", "clipboard"], input=text.encode(), check=False).returncode == 0
    return False


def _autofill_js(name: str, url: str) -> str:
    return f"""
(() => {{
  const name = {json.dumps(name)};
  const url = {json.dumps(url)};
  const visible = (el) => {{
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 1 && r.height > 1 && s.display !== 'none' && s.visibility !== 'hidden';
  }};
  const setValue = (el, value) => {{
    el.focus();
    const proto = el.tagName === 'TEXTAREA'
      ? HTMLTextAreaElement.prototype
      : el.tagName === 'INPUT' ? HTMLInputElement.prototype : null;
    const setter = proto ? Object.getOwnPropertyDescriptor(proto, 'value').set : null;
    if (setter) setter.call(el, value); else el.value = value;
    el.dispatchEvent(new Event('input', {{bubbles: true}}));
    el.dispatchEvent(new Event('change', {{bubbles: true}}));
  }};
  const fields = [...document.querySelectorAll('input, textarea')].filter(visible);
  const label = (el) => (el.getAttribute('aria-label') || el.getAttribute('placeholder')
    || el.name || el.id || '');
  // 只填明确标注为 URL/endpoint/server 与 name/title 的连接器表单；
  // 找不到字段就回退人工，绝不把含密钥的 URL 填进任意输入框。
  const urlField = fields.find((el) => /mcp|url|endpoint|server|\\u5730\\u5740/i.test(label(el)));
  const nameField = fields.find((el) => el !== urlField && /name|title|\\u540d\\u79f0/i.test(label(el)));
  if (!urlField) return JSON.stringify({{ok: false, reason: 'form_not_found'}});
  if (!nameField) return JSON.stringify({{ok: false, reason: 'name_field_not_found'}});
  setValue(urlField, url);
  setValue(nameField, name);
  return JSON.stringify({{ok: true, formMatched: true}});
}})()
"""


OPEN_SETTINGS_JS = f"""
(() => {{
  const norm = (value) => (value || '').normalize('NFKC').replace(/\\s+/g, ' ').trim().toLowerCase();
  const visible = (el) => {{
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 1 && r.height > 1 && s.display !== 'none' && s.visibility !== 'hidden';
  }};
  const entries = [...document.querySelectorAll('[role="menuitem"], [role="option"], button, a')].filter(visible);
  const target = entries.find((el) => /^(查看所有关联应用|查看所有应用|view all\\s*(connected\\s*)?(apps|extensions)|manage\\s*(connected\\s*)?(apps|extensions)|connected apps)$/.test(norm(el.textContent)));
  if (!target) return JSON.stringify({{ok: false, reason: 'settings_entry_not_found'}});
  target.click();
  return JSON.stringify({{ok: true}});
}})()
"""


def _open_settings_entry(client) -> dict:
    """Open Gemini's connected-apps entry through the @ menu when possible."""
    client.insert_text("@")
    time.sleep(0.8)
    value = client.evaluate(OPEN_SETTINGS_JS)
    try:
        result = json.loads(value) if isinstance(value, str) else {"ok": False}
    except json.JSONDecodeError:
        result = {"ok": False}
    time.sleep(2.0)
    return result


def _submit_connector_js(url: str) -> str:
    return f"""
(() => {{
  const expected = {json.dumps(url)};
  const norm = (value) => (value || '').normalize('NFKC').replace(/\\s+/g, ' ').trim().toLowerCase();
  const visible = (el) => {{
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 1 && r.height > 1 && s.display !== 'none' && s.visibility !== 'hidden';
  }};
  const bodyText = document.body ? document.body.innerText : '';
  // 登录、验证码、条款/授权页面绝不自动提交。
  const blocked = /captcha|verify (that )?you are human|人机验证|i agree|terms of service|\\u540c\\u610f|\\u6388\\u6743/i.test(bodyText);
  // 提交前确认页面里仍有我们刚填入的完整连接器 URL，防止在无关表单上点保存。
  const filled = [...document.querySelectorAll('input, textarea')].filter(visible)
    .some((el) => el.value === expected);
  const buttons = [...document.querySelectorAll('button, [role="button"]')].filter(visible);
  const target = buttons.find((el) => /^(create|add|save|\\u521b\\u5efa|\\u6dfb\\u52a0|\\u4fdd\\u5b58)$/.test(norm(el.textContent || el.getAttribute('aria-label') || ''))
    && el.getAttribute('aria-disabled') !== 'true' && !el.disabled);
  if (blocked) return JSON.stringify({{ok: false, reason: 'consent_required'}});
  if (!filled) return JSON.stringify({{ok: false, reason: 'form_changed'}});
  if (!target) return JSON.stringify({{ok: false, reason: 'submit_not_found'}});
  target.click();
  return JSON.stringify({{ok: true, submitted: true}});
}})()
"""


def try_autofill(directory: Path, project: str, name: str, url: str, *, auto_submit: bool = True, cdp_port: int = 9222) -> dict:
    """Best-effort: open the connector form, fill it, and optionally submit.

    Returns a structured status. Only explicitly labelled name/URL fields are
    filled; unknown forms are left to the owner.
    """
    try:
        from .delegate_browser import CdpClient
    except Exception as exc:  # pragma: no cover - import guard
        return {"attempted": False, "reason": "unavailable", "detail": str(exc)}
    client = None
    settings_url = _settings_url()
    try:
        settings_url = _validate_settings_url(settings_url)
        client = CdpClient(cdp_port, timeout=8.0)
        target = client.new_tab(settings_url)
        client.connect(target["webSocketDebuggerUrl"])
        client.send("Page.enable")
        client.send("Runtime.enable")
        time.sleep(1.5)
        opened = _open_settings_entry(client)
        value = client.evaluate(_autofill_js(name, url))
        result = json.loads(value) if isinstance(value, str) else {"ok": False}
        if not result.get("ok") and not opened.get("ok"):
            # 没找到设置入口时清掉临时 '@'，避免污染后续人工操作。
            client.send(
                "Input.dispatchKeyEvent",
                {"type": "rawKeyDown", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27},
            )
            client.send(
                "Input.dispatchKeyEvent",
                {"type": "rawKeyDown", "key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8},
            )
        if not result.get("ok"):
            return {
                "attempted": True,
                "ok": False,
                "reason": result.get("reason", "form_not_found"),
                "settingsUrl": settings_url,
                "openedSettingsEntry": bool(opened.get("ok")),
                "message": (
                    "Open Gemini's connected-apps settings and create the connector manually, "
                    f"then run `gemini-connect connector verify {project}`."
                ),
            }
        submitted = False
        submit_reason = ""
        if auto_submit:
            submit_value = client.evaluate(_submit_connector_js(url))
            try:
                submit = json.loads(submit_value) if isinstance(submit_value, str) else {"ok": False}
            except json.JSONDecodeError:
                submit = {"ok": False}
            submitted = bool(submit.get("submitted"))
            submit_reason = submit.get("reason", "")
            if submitted:
                time.sleep(2.0)
        return {
            "attempted": True,
            "ok": True,
            "submitted": submitted,
            "submitReason": submit_reason,
            "settingsUrl": settings_url,
            "message": (
                "Form submitted. Run connector verify to confirm."
                if submitted
                else "Form pre-filled. Review it in Gemini and click Create/Save, then run connector verify."
            ),
        }
    except Exception as exc:  # noqa: BLE001 - automation must degrade, not crash
        reason = getattr(exc, "reason", "automation_failed")
        return {
            "attempted": True,
            "ok": False,
            "reason": reason,
            "detail": str(exc)[:400],
            "settingsUrl": settings_url,
            "message": "Automation failed; create the connector manually, then run connector verify.",
        }
    finally:
        if client is not None:
            client.close()


def verify_connector(directory: Path, project: str, *, cdp_port: int = 9222) -> dict:
    record = cs.read_connector(directory, project)
    if not record:
        raise ConnectorError("not_configured", f"Run `gemini-connect connector setup {project}` first.")
    name = record.get("name") or cs.DEFAULT_CONNECTOR_NAME
    origin = _stable_origin(directory)
    if record.get("originHint") and record["originHint"] != origin:
        cs.write_connector(directory, project, {**record, "lastVerify": "origin_changed"})
        raise ConnectorError(
            "origin_changed",
            f"Connector origin changed ({record['originHint']} -> {origin}); update the URL in Gemini.",
        )
    from .delegate_browser import CdpClient, CdpError, GeminiPage, HumanBlock

    sessions = SessionStore(directory)
    client = None
    page = None
    try:
        client = CdpClient(cdp_port, timeout=10.0)
        stored = sessions.get(project)
        target = None
        if stored is not None:
            for item in client.list_targets():
                if item.get("id") == stored.target_id:
                    target = item
                    break
        if target is None:
            target = client.new_tab(GEMINI_HOME)
        page = GeminiPage(client, app_name=name, ui_mode="chat")
        page._attach(target)
        if not is_gemini_url(target.get("url")):
            # 复用的旧标签被导航到别处：先回 Gemini，再进行 @ 菜单校验。
            client.navigate(GEMINI_HOME)
            time.sleep(1.5)
        page.wait_ready()
        names = page.list_mentions()
        normalized = {item.strip().lower(): item for item in names}
        matched = normalized.get(name.strip().lower())
        if matched is None:
            partial = [item for item in names if name.strip().lower() in item.strip().lower()]
            if len(partial) != 1:
                cs.write_connector(directory, project, {**record, "lastVerify": "not_found"})
                raise ConnectorError(
                    "not_found",
                    f"Connector {name!r} is not in the Gemini @ menu. Options: {names}",
                )
        sessions.put(
            project,
            make_record(
                target_id=page.target_id or "",
                ws_url=page.ws_url or target["webSocketDebuggerUrl"],
                cdp_port=cdp_port,
                connector_name=name,
                chat_url=page.chat_url(),
            ),
        )
        updated = {
            **record,
            "verifiedAt": int(time.time()),
            "lastVerify": "ok",
            "originHint": origin,
        }
        cs.write_connector(directory, project, updated)
        _write_connector_doc(directory)
        return {"ok": True, "project": project, "name": name, "verified": True, "options": names[:20]}
    except HumanBlock as exc:
        cs.write_connector(directory, project, {**record, "lastVerify": exc.block})
        raise ConnectorError(exc.block, exc.detail or exc.block) from exc
    except CdpError as exc:
        cs.write_connector(directory, project, {**record, "lastVerify": exc.reason})
        raise ConnectorError(exc.reason, exc.detail) from exc
    finally:
        if page is not None:
            page.close()
        if client is not None:
            client.close()


def _write_connector_doc(directory: Path) -> None:
    """Human-readable local cheat sheet (no full tokens)."""
    rows = list_connectors(directory)
    lines = [
        "# Gemini Connect 项目连接器",
        "",
        "> 本文件由 gemini-connect 自动生成，不包含完整密钥。",
        "> 复制完整 MCP URL：`gemini-connect connector url <project> --copy`",
        "",
        "| 项目 | 连接器名称 | 脱敏 URL | 最近验证 |",
        "| --- | --- | --- | --- |",
    ]
    for row in rows:
        lines.append(
            f"| {row['project']} | {row['name']} | {row['urlRedacted']} | {row['lastVerify'] or 'unverified'} |"
        )
    lines += [
        "",
        "每个项目只需在 Gemini 中创建一次 Custom MCP App；之后 `gemini-connect delegate --project <project>` 会自动复用项目标签与连接器。",
        "",
    ]
    path = directory / "connectors.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass


def list_connectors(directory: Path) -> list[dict]:
    origin = ""
    try:
        origin = _stable_origin(directory)
    except ConnectorError:
        runtime = read_json(directory / "runtime.json", {})
        origin = (runtime.get("origin") or "").rstrip("/")
    rows = []
    for project, record in sorted(cs.read_connectors(directory).items()):
        token = cs.resolved_project_token(directory, project) or ""
        rows.append(
            {
                "project": project,
                "name": record.get("name") or "",
                "urlRedacted": f"{origin}/mcp/{cs.redact_token(token)}" if (origin and token) else "",
                "verifiedAt": record.get("verifiedAt") or 0,
                "lastVerify": record.get("lastVerify") or "",
                "originHint": record.get("originHint") or "",
            }
        )
    return rows


def retire_legacy(directory: Path, *, confirm: bool = False) -> dict:
    """Explicitly revoke the legacy top-level secret URL."""
    bound = cs.legacy_token_binding(directory)
    has_token = bool(cs.read_secret_config(directory).get("token"))
    if not has_token:
        return {"ok": True, "revoked": False, "message": "No legacy secret URL token exists."}
    if not confirm:
        raise ConnectorError(
            "confirmation_required",
            "This revokes the legacy secret URL for every client. Re-run with `--yes` to confirm.",
        )
    revoked = cs.revoke_legacy_token(directory)
    connector_removed = False
    if bound:
        record = cs.read_connector(directory, bound) or {}
        if record.get("tokenSource") == "legacy":
            cs.remove_connector(directory, bound)
            SessionStore(directory).remove(bound)
            connector_removed = True
    _write_connector_doc(directory)
    return {
        "ok": True,
        "revoked": revoked,
        "project": bound,
        "connectorRemoved": connector_removed,
        "restartRequired": False,
        "message": "The legacy URL is rejected immediately; restart only to refresh displayed connections.",
    }


def remove_connector(directory: Path, project: str) -> dict:
    binding = cs.remove_project_binding(directory, project)
    cs.remove_connector(directory, project)
    SessionStore(directory).remove(project)
    _write_connector_doc(directory)
    return {
        "ok": True,
        "project": project,
        "removed": True,
        "legacyTokenRevoked": bool(binding.get("legacyTokenRevoked")),
        "restartRequired": True,
        "message": (
            "The removed token is rejected immediately. Restart the daemon only to refresh "
            "displayed connections; workspace policies are preserved until the project is removed."
        ),
    }


def full_url(directory: Path, project: str) -> str:
    record = cs.read_connector(directory, project)
    if not record:
        raise ConnectorError("not_configured", f"Run `gemini-connect connector setup {project}` first.")
    token = cs.resolved_project_token(directory, project)
    if not token:
        raise ConnectorError("not_configured", "No token is bound to this connector.")
    return f"{_stable_origin(directory)}/mcp/{token}"


__all__ = [
    "ConnectorError",
    "copy_to_clipboard",
    "full_url",
    "list_connectors",
    "prepare_web_connector",
    "remove_connector",
    "setup_project_connector",
    "try_autofill",
    "verify_connector",
]
