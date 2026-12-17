"""Minimal Chrome DevTools Protocol driver for a logged-in Gemini web chat.

The browser only needs to open a new chat, mention the Gemini Connect Custom MCP
App, and send the trigger prompt. The authoritative task result comes back
through the MCP task bus, so this module does not parse assistant replies.
"""

from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from urllib.parse import urlsplit

from websockets.sync.client import connect

from .delegate_sessions import is_chat_url


class CdpError(RuntimeError):
    """CDP transport or Gemini page error with a stable reason code."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(detail or reason)
        self.reason = reason
        self.detail = detail


class HumanBlock(CdpError):
    """The Gemini page needs a human (login, CAPTCHA, or an Allow/Deny card)."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(reason, detail)
        self.block = reason


class CdpClient:
    def __init__(self, port: int = 9222, timeout: float = 10.0):
        if not 1 <= int(port) <= 65535:
            raise CdpError("invalid_cdp_port", f"Invalid CDP port {port!r}.")
        self.port = int(port)
        self.timeout = float(timeout)
        self.ws = None
        self._next_id = 0

    # ------------------------------------------------------------------ HTTP
    def _http(self, path: str, method: str = "GET", timeout: float | None = None):
        url = f"http://127.0.0.1:{self.port}{path}"
        request = urllib.request.Request(url, method=method)
        try:
            with urllib.request.urlopen(request, timeout=timeout or 5.0) as response:
                raw = response.read().decode("utf-8", "replace")
        except Exception as exc:  # noqa: BLE001 - surface a stable reason
            raise CdpError(
                "cdp_unavailable",
                f"Cannot reach Chrome CDP at 127.0.0.1:{self.port}: {exc}",
            ) from exc
        try:
            return json.loads(raw) if raw.strip() else None
        except json.JSONDecodeError:
            return raw

    def list_targets(self) -> list[dict]:
        targets = self._http("/json/list")
        if not isinstance(targets, list):
            raise CdpError("cdp_invalid_response", "CDP /json/list did not return a list.")
        return [item for item in targets if item.get("type") == "page" and item.get("webSocketDebuggerUrl")]

    def find_target(self, target_id: str) -> dict | None:
        if not target_id:
            return None
        for target in self.list_targets():
            if target.get("id") == target_id or target.get("targetId") == target_id:
                return target
        return None

    def new_tab(self, url: str) -> dict:
        encoded = urllib.parse.quote(url, safe=":/?&=%")
        try:
            target = self._http(f"/json/new?{encoded}", method="PUT")
        except CdpError:
            target = self._http(f"/json/new?{encoded}", method="GET")
        if not isinstance(target, dict) or not target.get("webSocketDebuggerUrl"):
            raise CdpError("cdp_new_tab_failed", f"CDP did not return a debuggable target: {target!r}")
        return target

    def activate(self, target_id: str) -> None:
        if not target_id or any(char in target_id for char in "/?# "):
            raise CdpError("invalid_target", f"Invalid CDP target id {target_id!r}.")
        try:
            self._http(f"/json/activate/{target_id}", timeout=3.0)
        except CdpError:
            pass

    def close_tab(self, target_id: str) -> None:
        if not target_id or any(char in target_id for char in "/?# "):
            return
        try:
            self._http(f"/json/close/{target_id}", timeout=3.0)
        except CdpError:
            pass

    def navigate(self, url: str) -> None:
        if not url.startswith("https://"):
            raise CdpError("invalid_navigation", f"Refusing to navigate to {url!r}.")
        self.send("Page.navigate", {"url": url})

    # --------------------------------------------------------------- websocket
    def connect(self, ws_url: str) -> None:
        parsed = urlsplit(ws_url)
        if parsed.scheme != "ws" or parsed.hostname not in {"127.0.0.1", "localhost"}:
            raise CdpError("invalid_ws_url", f"Refusing non-loopback CDP WebSocket {ws_url!r}.")
        if "@" in parsed.netloc:
            raise CdpError("invalid_ws_url", "Refusing a CDP WebSocket URL with userinfo.")
        try:
            self.ws = connect(ws_url, open_timeout=self.timeout, max_size=20 * 1024 * 1024)
        except Exception as exc:  # noqa: BLE001
            raise CdpError("cdp_connect_failed", f"Cannot connect to CDP page WebSocket: {exc}") from exc

    def close(self) -> None:
        if self.ws is not None:
            try:
                self.ws.close()
            except Exception:  # noqa: BLE001
                pass
            self.ws = None

    def send(self, method: str, params: dict | None = None):
        if self.ws is None:
            raise CdpError("cdp_not_connected", "CDP WebSocket is not connected.")
        self._next_id += 1
        message_id = self._next_id
        try:
            self.ws.send(json.dumps({"id": message_id, "method": method, "params": params or {}}))
        except Exception as exc:  # noqa: BLE001
            raise CdpError("cdp_send_failed", f"CDP send failed: {exc}") from exc
        while True:
            try:
                message = json.loads(self.ws.recv(timeout=self.timeout))
            except TimeoutError as exc:
                raise CdpError("cdp_timeout", f"CDP {method} timed out.") from exc
            except Exception as exc:  # noqa: BLE001
                raise CdpError("cdp_receive_failed", f"CDP receive failed: {exc}") from exc
            if message.get("id") != message_id:
                continue
            if "error" in message:
                error = message["error"]
                raise CdpError("cdp_error", f"{method}: {error.get('message', error)}")
            return message.get("result", {})

    # ------------------------------------------------------------------ actions
    def evaluate(self, expression: str, await_promise: bool = True):
        result = self.send(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": await_promise,
                "userGesture": True,
            },
        )
        if result.get("exceptionDetails"):
            details = result["exceptionDetails"]
            text = details.get("text") or json.dumps(details, ensure_ascii=False)
            raise CdpError("javascript_error", text)
        return result.get("result", {}).get("value")

    def insert_text(self, text: str) -> None:
        self.send("Input.insertText", {"text": text})

    def press_enter(self) -> None:
        base = {
            "key": "Enter",
            "code": "Enter",
            "windowsVirtualKeyCode": 13,
            "nativeVirtualKeyCode": 13,
        }
        self.send("Input.dispatchKeyEvent", {**base, "type": "rawKeyDown"})
        self.send("Input.dispatchKeyEvent", {**base, "type": "char", "text": "\r", "unmodifiedText": "\r"})
        self.send("Input.dispatchKeyEvent", {**base, "type": "keyUp"})

    def click(self, x: float, y: float) -> None:
        self.send(
            "Input.dispatchMouseEvent",
            {"type": "mouseMoved", "x": x, "y": y, "button": "none"},
        )
        self.send(
            "Input.dispatchMouseEvent",
            {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1},
        )
        self.send(
            "Input.dispatchMouseEvent",
            {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1},
        )


_VISIBLE = """
const isVisible = (el) => {
  if (!el) return false;
  const style = getComputedStyle(el);
  const rect = el.getBoundingClientRect();
  return rect.width > 1 && rect.height > 1 && style.visibility !== 'hidden'
    && style.display !== 'none' && style.opacity !== '0' && !el.hidden;
};
const norm = (value) => (value || '').normalize('NFKC').replace(/[\\u200b-\\u200d\\ufeff]/g, '')
  .replace(/[\\u2018\\u2019]/g, "'").replace(/\\s+/g, ' ').trim()
  .replace(/[.!?:\\u3002\\uff01\\uff1f\\uff1a]+$/g, '').toLowerCase();
const buttonText = (el) => norm(el.innerText || el.textContent || '');
"""

PROBE_JS = f"""
(() => {{
  {_VISIBLE}
  const inputs = [...document.querySelectorAll(
    'div.ql-editor[contenteditable="true"], rich-textarea [contenteditable="true"], div[role="textbox"][contenteditable="true"]'
  )].filter(isVisible);
  const sendButtons = [...document.querySelectorAll(
    'button[aria-label*="Send"], button[aria-label*="\\u53d1\\u9001"], button[aria-label*="\\u63d0\\u4ea4"], button[data-test-id="send-button"], button.send-button'
  )].filter(isVisible);
  const stopButtons = [...document.querySelectorAll(
    'button[aria-label*="Stop"], button[aria-label*="\\u505c\\u6b62"], button[data-test-id="stop-button"], button.stop-button'
  )].filter(isVisible);
  const buttons = [...document.querySelectorAll('button,[role="button"]')].filter(isVisible);
  const allow = /^(allow|allow once|allow this time|always allow|\\u5141\\u8bb8|\\u5141\\u8a31|\\u4e00\\u5f8b\\u5141\\u8bb8|\\u59cb\\u7ec8\\u5141\\u8bb8)$/;
  const deny = /^(don't allow|do not allow|deny|decline|reject|\\u4e0d\\u5141\\u8bb8|\\u62d2\\u7edd|\\u62d2\\u7d55)$/;
  const enabled = (el) => !el.disabled && el.getAttribute('aria-disabled') !== 'true';
  const allowButton = buttons.find((el) => enabled(el) && allow.test(buttonText(el)));
  const denyButton = buttons.find((el) => enabled(el) && deny.test(buttonText(el)));
  const approvalCards = [...document.querySelectorAll(
    'remy-confirmation-card-v2, gem-banner.remy-confirmation-card-v2'
  )];
  const approvalCard = approvalCards.filter(isVisible).some((el) => {{
    if (!/let gemini use|choose to let gemini|\\u8ba9 gemini \\u4f7f\\u7528|\\u5141\\u8bb8 gemini/i.test(el.textContent || '')) return false;
    // Completed Gemini tasks retain the entire card, including disabled
    // buttons. Unknown or partially rendered controls must still block.
    const choices = [...el.querySelectorAll('button,[role="button"]')].filter(isVisible);
    const decisions = choices.filter(b => allow.test(buttonText(b)) || deny.test(buttonText(b)));
    return !decisions.some(b => allow.test(buttonText(b))) ||
      !decisions.some(b => deny.test(buttonText(b))) || decisions.some(enabled);
  }});
  const login = location.href.includes('accounts.google.com') || location.href.includes('servicelogin');
  const loginCta = [...document.querySelectorAll('button,a')].some((el) => isVisible(el)
    && /^(sign in|\\u767b\\u5f55|\\u767b\\u5165)$/.test(buttonText(el)));
  const account = /Google \\u8d26\\u53f7|Google Account/i.test(document.body ? document.body.innerText : '')
    || !!document.querySelector('a[href*="SignOutOptions"]');
  const captcha = location.href.includes('/sorry/')
    || [...document.querySelectorAll('iframe')].some((el) => isVisible(el)
      && /recaptcha|hcaptcha|challenges\\.cloudflare\\.com/.test(el.src || ''))
    || /unusual traffic|verify (that )?you are human|\\u4eba\\u673a\\u9a8c\\u8bc1/i.test(document.body ? document.body.innerText : '');
  const rate = /too many requests|rate[- ]limit|usage limit|reached .*limit|\\u8bf7\\u6c42\\u8fc7\\u4e8e\\u9891\\u7e41|\\u8d85\\u51fa.{0,12}(\\u9650\\u989d|\\u9650\\u5236)|\\u8fbe\\u5230.{0,12}(\\u4e0a\\u9650|\\u9650\\u989d)/i.test(document.body ? document.body.innerText : '');
  const taskButton = buttons.find((el) => /^(task|\\u4efb\\u52a1)$/.test(buttonText(el)));
  const taskActive = taskButton
    ? (taskButton.getAttribute('aria-pressed') === 'true'
      || /selected|active/i.test(taskButton.parentElement ? taskButton.parentElement.className : ''))
    : false;
  const picker = document.querySelector('button[data-test-id="bard-mode-menu-button"], button[aria-label*="mode picker"]');
  return JSON.stringify({{
    url: location.href,
    title: document.title,
    lang: document.documentElement.lang,
    ready: document.readyState,
    logged_in: !login && !loginCta && (account || inputs.length > 0),
    login_redirect: login,
    input_ready: inputs.length > 0,
    input_empty: inputs.length > 0 && (inputs[0].innerText || '').trim().length === 0,
    input_text: inputs.length > 0 ? (inputs[0].innerText || '').slice(0, 2000) : '',
    send_enabled: sendButtons.some((el) => !el.disabled && el.getAttribute('aria-disabled') !== 'true'),
    generating: stopButtons.length > 0,
    approval_card: !!(approvalCard || (allowButton && denyButton)),
    captcha_required: captcha,
    rate_limited: rate,
    task_button: !!taskButton,
    task_active: taskActive,
    model: picker ? norm(picker.innerText || picker.getAttribute('aria-label') || '') : null,
    reply_count: document.querySelectorAll(
      'message-content, model-response, [data-test-id="message-content"]'
    ).length,
    text: (document.body ? document.body.innerText : '').slice(0, 1200),
  }});
}})()
"""


FOCUS_INPUT_JS = f"""
(() => {{
  {_VISIBLE}
  const input = [...document.querySelectorAll(
    'div.ql-editor[contenteditable="true"], rich-textarea [contenteditable="true"], div[role="textbox"][contenteditable="true"]'
  )].filter(isVisible)[0];
  if (!input) return false;
  input.focus();
  input.click();
  return true;
}})()
"""

FIND_SEND_JS = f"""
(() => {{
  {_VISIBLE}
  const button = [...document.querySelectorAll(
    'button[aria-label*="Send"], button[aria-label*="\\u53d1\\u9001"], button[aria-label*="\\u63d0\\u4ea4"], button[data-test-id="send-button"], button.send-button'
  )].filter(isVisible).find((el) => !el.disabled && el.getAttribute('aria-disabled') !== 'true');
  if (!button) return null;
  const rect = button.getBoundingClientRect();
  return JSON.stringify({{x: rect.x + rect.width / 2, y: rect.y + rect.height / 2}});
}})()
"""

FIND_MENTION_JS = f"""
(() => {{
  {_VISIBLE}
  const wanted = {json.dumps("__APP__")};
  const options = [...document.querySelectorAll(
    '[role="option"], [role="menuitem"], mat-option, .mention-item'
  )].filter(isVisible);
  const display = (el) => buttonText(el).split(/[,\\uff0c]/)[0].trim();
  const names = options.map(display);
  const exact = options.filter((el) => display(el) === wanted);
  const partial = options.filter((el) => display(el).includes(wanted));
  // 精确匹配优先；否则只有唯一子串候选才接受，避免多连接器时选错项目。
  let target = exact[0] || (partial.length === 1 ? partial[0] : null);
  if (exact.length > 1) target = null;
  if (!target) return JSON.stringify({{
    found: false,
    ambiguous: partial.length > 1 && exact.length === 0,
    wanted,
    options: names.slice(0, 20),
  }});
  const rect = target.getBoundingClientRect();
  return JSON.stringify({{found: true, x: rect.x + rect.width / 2, y: rect.y + rect.height / 2, text: buttonText(target)}});
}})()
"""

LIST_MENTIONS_JS = f"""
(() => {{
  {_VISIBLE}
  const display = (el) => buttonText(el).split(/[,\\uff0c]/)[0].trim();
  return JSON.stringify([...document.querySelectorAll(
    '[role="option"], [role="menuitem"], mat-option, .mention-item'
  )].filter(isVisible).map(display).slice(0, 50));
}})()
"""

ENSURE_TASK_JS = f"""
(() => {{
  {_VISIBLE}
  const button = [...document.querySelectorAll('button,[role="button"]')].filter(isVisible)
    .find((el) => /^(task|\\u4efb\\u52a1)$/.test(buttonText(el)));
  if (!button) return JSON.stringify({{found: false}});
  const active = button.getAttribute('aria-pressed') === 'true'
    || /selected|active/i.test(button.parentElement ? button.parentElement.className : '');
  if (!active) button.click();
  const rect = button.getBoundingClientRect();
  return JSON.stringify({{found: true, active, x: rect.x + rect.width / 2, y: rect.y + rect.height / 2}});
}})()
"""


class GeminiPage:
    def __init__(
        self,
        client: CdpClient,
        *,
        app_name: str = "Gemini Connect",
        ui_mode: str = "task",
        ready_timeout: float = 60.0,
    ):
        self.client = client
        self.app_name = app_name
        self.ui_mode = ui_mode
        self.ready_timeout = float(ready_timeout)
        self.target_id: str | None = None
        self.ws_url: str | None = None
        self._reset_progress()

    def _reset_progress(self) -> None:
        self._saw_generating = False
        self.page_ended = False

    def _attach(self, target: dict, *, bring_to_front: bool = True) -> dict:
        self.target_id = target.get("id") or target.get("targetId")
        self.ws_url = target.get("webSocketDebuggerUrl")
        if self.target_id and bring_to_front:
            self.client.activate(self.target_id)
        self.client.connect(target["webSocketDebuggerUrl"])
        self.client.send("Page.enable")
        self.client.send("Runtime.enable")
        if bring_to_front:
            self.client.send("Page.bringToFront")
        return target

    def open_new_chat(self) -> dict:
        target = self.client.new_tab("https://gemini.google.com/app")
        self._attach(target)
        time.sleep(1.0)
        probe = self.wait_ready()
        if self.ui_mode == "task" and not probe.get("task_active"):
            self.ensure_task_mode()
            probe = self.probe()
        return probe

    def open_or_resume(self, target: dict | None, *, navigate: bool = False) -> dict:
        """Attach to an existing project tab (or create one) and wait until ready.

        Reusing a tab keeps the previous conversation for human review; we only
        navigate when the tab no longer shows Gemini.
        """
        if target is None:
            return self.open_new_chat()
        self._attach(target)
        time.sleep(0.6)
        if navigate:
            self.client.navigate("https://gemini.google.com/app")
            time.sleep(1.5)
        expected = target.get("url") if not navigate and is_chat_url(target.get("url")) else None
        probe = self.wait_ready(expected_chat=expected)
        if self.ui_mode == "task" and not expected and not probe.get("task_active"):
            self.ensure_task_mode()
            probe = self.probe()
        return probe

    def probe(self) -> dict:
        value = self.client.evaluate(PROBE_JS)
        if not isinstance(value, str):
            raise CdpError("probe_failed", f"Unexpected probe value: {value!r}")
        try:
            return json.loads(value)
        except json.JSONDecodeError as exc:
            raise CdpError("probe_failed", f"Cannot parse page probe: {value[:400]}") from exc

    def wait_ready(self, *, expected_chat: str | None = None) -> dict:
        deadline = time.monotonic() + self.ready_timeout
        stable = 0
        last = {}
        while time.monotonic() < deadline:
            try:
                last = self.probe()
            except CdpError:
                time.sleep(0.5)
                continue
            if last.get("login_redirect"):
                raise HumanBlock("login", "Gemini web is not logged in.")
            if last.get("captcha_required"):
                raise HumanBlock("captcha", "Gemini web requires human verification.")
            if last.get("approval_card"):
                raise HumanBlock("approval", "A Gemini web Allow/Deny card is visible.")
            if last.get("rate_limited"):
                raise HumanBlock("rate_limited", "Gemini web reports a rate limit.")
            if last.get("input_ready") and not last.get("generating"):
                if expected_chat and last.get("url") != expected_chat:
                    raise HumanBlock("chat_mismatch")
                if self.ui_mode == "task" and not expected_chat and not last.get("task_button"):
                    stable = 0
                    time.sleep(0.75)
                    continue
                stable += 1
                if last.get("ready") == "complete" or stable >= 2:
                    return last
            else:
                stable = 0
            time.sleep(0.75)
        detail = json.dumps(last, ensure_ascii=False)[:800]
        raise CdpError("gemini_not_ready", f"Gemini input did not become ready: {detail}")

    def ensure_task_mode(self) -> None:
        deadline = time.monotonic() + 12.0
        info = {"found": False}
        while time.monotonic() < deadline:
            value = self.client.evaluate(ENSURE_TASK_JS)
            try:
                info = json.loads(value)
            except (TypeError, json.JSONDecodeError):
                info = {"found": False}
            if info.get("found"):
                break
            time.sleep(0.5)
        if not info.get("found"):
            raise CdpError("task_mode_unavailable", "The Gemini Task/Chat switch was not found.")
        if not info.get("active"):
            # Angular may ignore a synthetic click; try a real mouse click at the button center.
            time.sleep(1.0)
            current = self.probe()
            if current.get("task_active"):
                return
            self.client.click(info["x"], info["y"])
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            current = self.probe()
            if current.get("task_active"):
                return
            time.sleep(0.4)
        raise CdpError(
            "task_mode_unavailable",
            "Could not activate Gemini Task mode; Custom MCP Apps require Task mode.",
        )

    def focus_input(self) -> None:
        if not self.client.evaluate(FOCUS_INPUT_JS):
            raise CdpError("input_not_found", "Gemini input box was not found.")

    def _insert_chunks(self, text: str) -> None:
        chunk = []
        size = 0
        for char in text:
            encoded = len(char.encode("utf-8"))
            if chunk and size + encoded > 1800:
                self.client.insert_text("".join(chunk))
                time.sleep(0.15)
                chunk = []
                size = 0
            chunk.append(char)
            size += encoded
        if chunk:
            self.client.insert_text("".join(chunk))
            time.sleep(0.15)

    def _find_mention(self) -> dict:
        value = self.client.evaluate(FIND_MENTION_JS.replace("__APP__", self.app_name.lower()))
        try:
            return json.loads(value) if isinstance(value, str) else {"found": False}
        except json.JSONDecodeError:
            return {"found": False}

    def _select_mention(self) -> None:
        self.focus_input()
        self.client.insert_text("@")
        time.sleep(0.25)
        self.client.insert_text(self.app_name)
        deadline = time.monotonic() + 2.5
        last = None
        while time.monotonic() < deadline:
            last = self._find_mention()
            if last.get("found"):
                self.client.click(last["x"], last["y"])
                time.sleep(0.3)
                self.client.insert_text(" ")
                return
            if last.get("ambiguous"):
                break
            time.sleep(0.2)
        self._cancel_mention()
        if last and last.get("ambiguous"):
            raise CdpError(
                "app_mention_ambiguous",
                f"Multiple Gemini connectors match {self.app_name!r}; run `gemini-connect connector verify` "
                f"and use an exact name. Options: {last.get('options')}",
            )
        raise CdpError(
            "app_mention_not_found",
            "The Gemini Connect app mention was not found; refresh the Custom MCP App in "
            f"Gemini Developer Mode. Options seen: {last.get('options') if last else None}",
        )

    def _cancel_mention(self) -> None:
        try:
            self.client.send(
                "Input.dispatchKeyEvent",
                {"type": "rawKeyDown", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27},
            )
        except CdpError:
            pass

    def list_mentions(self) -> list[str]:
        """Return the visible @ menu candidates without leaving a draft behind."""
        probe = self.probe()
        if not probe.get("input_empty"):
            raise HumanBlock("input_not_empty", "Clear the Gemini input box before verifying connectors.")
        self.focus_input()
        self.client.insert_text("@")
        deadline = time.monotonic() + 2.0
        names: list[str] = []
        while time.monotonic() < deadline:
            value = self.client.evaluate(LIST_MENTIONS_JS)
            try:
                names = json.loads(value) if isinstance(value, str) else []
            except json.JSONDecodeError:
                names = []
            if names:
                break
            time.sleep(0.2)
        self._cancel_mention()
        self.client.send("Input.dispatchKeyEvent", {"type": "rawKeyDown", "key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8})
        return names

    def wait_idle(self, timeout: float = 90.0) -> None:
        """Wait until Gemini is not generating; keeps the conversation intact."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            probe = self.probe()
            if not probe.get("generating"):
                return
            time.sleep(1.0)
        raise HumanBlock("busy", "Gemini is still generating; wait for it to finish and retry.")

    def require_empty_input(self) -> None:
        if not self.probe().get("input_empty"):
            raise HumanBlock("input_not_empty", "The Gemini input box has a draft; clear it or use a fresh tab.")

    def send_prompt(self, prompt: str, *, mention_app: bool = True) -> None:
        self._reset_progress()
        if self.probe().get("approval_card"):
            raise HumanBlock("approval", "A Gemini web Allow/Deny card is visible before sending.")
        self.wait_idle()
        # 复用常驻标签时绝不覆盖人工草稿；有草稿就交还给人处理。
        self.require_empty_input()
        if mention_app:
            self._select_mention()
        else:
            self.focus_input()
        self._insert_chunks(prompt)
        time.sleep(0.3)
        if self.probe().get("input_empty"):
            raise CdpError("prompt_not_inserted", "The delegated prompt did not appear in the Gemini input box.")
        self._submit()
        self._confirm_sent(prompt)

    def _submit(self) -> None:
        value = self.client.evaluate(FIND_SEND_JS)
        point = None
        if value:
            try:
                point = json.loads(value)
            except (TypeError, json.JSONDecodeError):
                point = None
        if point:
            self.client.click(point["x"], point["y"])
        else:
            self.focus_input()
            self.client.press_enter()

    def _confirm_sent(self, prompt: str) -> None:
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            try:
                probe = self.probe()
            except CdpError:
                time.sleep(0.5)
                continue
            if probe.get("generating") or probe.get("input_empty"):
                return
            time.sleep(0.4)
        # 仅当输入框仍包含本次提示词时才允许一次重发；否则可能覆盖人工会话或重复发送。
        probe = self.probe()
        marker = prompt.strip()[:120]
        if marker and marker in (probe.get("input_text") or ""):
            self._submit()
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline:
                try:
                    probe = self.probe()
                except CdpError:
                    time.sleep(0.5)
                    continue
                if probe.get("generating") or probe.get("input_empty"):
                    return
                time.sleep(0.4)
        raise CdpError("send_failed", "Gemini did not confirm that the prompt was sent; check the tab manually.")

    def detect_block(self) -> str | None:
        try:
            probe = self.probe()
        except CdpError:
            return None
        if probe.get("login_redirect"):
            return "login"
        if probe.get("captcha_required"):
            return "captcha"
        if probe.get("approval_card"):
            return "approval"
        if probe.get("rate_limited"):
            return "rate_limited"
        if probe.get("generating"):
            self._saw_generating = True
            self.page_ended = False
        elif self._saw_generating and probe.get("input_ready"):
            self.page_ended = True
        return None

    def chat_url(self) -> str:
        try:
            return self.probe().get("url", "")
        except CdpError:
            return ""

    def close(self) -> None:
        self.client.close()
