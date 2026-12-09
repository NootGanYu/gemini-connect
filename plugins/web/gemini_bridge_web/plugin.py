"""MCP web tools, project scopes, and temporary image publishing."""
import asyncio
from dataclasses import dataclass
from functools import partial
import json
from pathlib import Path
import time
from typing import Annotated, Literal
from urllib.parse import urlsplit
import uuid

from mcp.server.fastmcp import Image
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field, model_validator

from gemini_connect.permission_scope import Scope

from .browser import BrowserPool
from .network import Origin

RIGHT = "plugin:web"
NEW_SESSION = {"web_screenshot", "web_open"}
TOOLS = NEW_SESSION | {"web_interact", "web_close"}
WIDTH = Annotated[int, Field(ge=240, le=1920)]
HEIGHT = Annotated[int, Field(ge=200, le=1600)]
URL = Annotated[str, Field(min_length=1, max_length=4096)]
SELECTOR = Annotated[str, Field(min_length=1, max_length=500)]
SCHEME = Literal["light", "dark", "no-preference"]
TTL = 600
STEP_LABELS = {
    "click": "点击",
    "fill": "填表",
    "press": "按键",
    "hover": "悬停",
    "scroll": "滚动",
    "wait": "等待",
    "goto": "跳转",
    "set_viewport": "改变视口",
    "set_color_scheme": "切换配色",
    "text": "读取文字",
}


def approval_target(value):
    safe = "".join(char if char.isprintable() else " " for char in value)
    if len(safe) > 48:
        safe = safe[:48] + "…"
    return json.dumps(safe, ensure_ascii=False)


def interaction_summary(steps):
    entries = []
    for index, step in enumerate(steps, start=1):
        action = step["action"]
        label = STEP_LABELS[action]
        if step.get("selector"):
            label += " " + approval_target(step["selector"])
        if action == "fill":
            label += "（输入值已隐藏）"
        elif action == "goto":
            label += " " + approval_target(urlsplit(step["url"]).path or "/")
        elif action == "set_viewport":
            label += f" {step['width']}×{step['height']}"
        elif action == "set_color_scheme":
            label += " " + step["color_scheme"]
        entries.append(f"{index}. {label}")
    return f"共 {len(steps)} 步 · " + " · ".join(entries)


class WebStep(BaseModel, extra="forbid"):
    action: Literal["click", "fill", "press", "hover", "scroll", "wait", "goto",
                    "set_viewport", "set_color_scheme", "text"]
    selector: SELECTOR | None = None
    text: Annotated[str, Field(max_length=4096)] | None = None
    key: Annotated[str, Field(min_length=1, max_length=80)] | None = None
    url: URL | None = None
    width: WIDTH | None = None
    height: HEIGHT | None = None
    color_scheme: SCHEME | None = None
    ms: Annotated[int, Field(ge=0, le=3000)] | None = None
    x: Annotated[int, Field(ge=-3000, le=3000)] = 0
    y: Annotated[int, Field(ge=-3000, le=3000)] = 0

    @model_validator(mode="after")
    def require_payload(self):
        required = {
            "click": ("selector",), "fill": ("selector", "text"), "press": ("key",),
            "hover": ("selector",), "wait": ("ms",), "goto": ("url",),
            "set_viewport": ("width", "height"), "set_color_scheme": ("color_scheme",),
            "text": ("selector",),
        }
        for field in required.get(self.action, ()):
            if getattr(self, field) is None:
                raise ValueError(f"{self.action} requires {field}.")
        return self


async def run_steps(session, steps):
    page = session.page
    values = []
    for step in steps:
        session.origin.require(page.url)
        locator = page.locator(step.selector) if step.selector else None
        match step.action:
            case "click":
                await locator.click()
            case "fill":
                await locator.fill(step.text)
            case "press":
                await (locator.press(step.key) if locator else page.keyboard.press(step.key))
            case "hover":
                await locator.hover()
            case "scroll":
                await page.mouse.wheel(step.x, step.y)
            case "wait":
                await asyncio.sleep(step.ms / 1000)
            case "goto":
                await session.goto(step.url)
            case "set_viewport":
                await page.set_viewport_size({"width": step.width, "height": step.height})
            case "set_color_scheme":
                await page.emulate_media(color_scheme=step.color_scheme)
            case "text":
                values.append({"selector": step.selector, "text": (await locator.inner_text())[:2000]})
    return values


def cleanup_captures(output):
    cutoff = time.time() - 900
    for file in output.glob("screenshot-*.webp"):
        try:
            if file.stat().st_mtime < cutoff:
                file.unlink(missing_ok=True)
        except FileNotFoundError:
            continue


@dataclass(frozen=True)
class WebPlugin:
    id: str = "web"
    name: str = "Web 预览与截图"
    description: str = "在独立无头浏览器中查看本机开发网页、操作界面和读取错误。"
    permission_key: str = "web"
    risk: str = "normal"

    def register_tools(self, ctx):
        mcp = ctx.mcp
        pool = BrowserPool()
        output = ctx.state / "web-captures"

        def resolve(resolver, cid, action, args):
            if action in NEW_SESSION:
                url = args["url"]
                Origin.parse(url)
                requested_project = args["project"]
            else:
                session = pool.lookup(args["browser_session_id"], cid)
                requested_project = session.project
                url = f"http://{session.origin.authority}/"
                for step in args.get("steps", ()):
                    if step["action"] == "goto":
                        session.origin.require(step["url"])
            project, _, checkout = resolver.projects.select(requested_project)
            if resolver.owner(checkout) != project:
                raise PermissionError("Web preview requires one registered project.")
            detail = url
            if action == "web_interact":
                detail += " · " + interaction_summary(args["steps"])
            if args.get("save_path"):
                target = resolver.projects.path(checkout, args["save_path"])
                return resolver.target_scope(project, (RIGHT, "write"), [target], action, detail)
            return Scope(project, (RIGHT,), [], f"{action} {detail}"[:1800])

        def active_grant():
            cid, scope, _ = ctx.current_call()

            def authorized():
                if cid not in ctx.auth.connections():
                    return False
                store = ctx.mcp.permissions.store
                with store.tx() as db:
                    _, policy = store.policy(db, cid, scope.project)
                return policy.get("plugins", {}).get("web") in {"ask", "allow"}

            return cid, scope.project, authorized

        async def save_capture(data, project, save_path):
            if save_path:
                _, _, checkout = ctx.projects.select(project)
                target = ctx.projects.path(checkout, save_path)
            else:
                output.mkdir(mode=0o700, parents=True, exist_ok=True)
                target = output / f"screenshot-{uuid.uuid4().hex}.webp"
            await asyncio.to_thread(ctx.write_bytes, target, data, False)
            ticket = ctx.auth.create_download_ticket(str(target), TTL)
            return {"screenshot_path": str(target), "download_url": f"{ctx.auth.issuer}/download/{ticket}",
                    "expires_in_seconds": TTL}

        async def result(session, full_page, save_path, **extra):
            summary, data = await session.capture(full_page)
            summary.update(await save_capture(data, session.project, save_path), **extra)
            return [json.dumps(summary, ensure_ascii=False), Image(data=data, format="webp")]

        async def open_page(url, width, height, wait_for, full_page, save_path, color_scheme, keep):
            cid, project, authorized = active_grant()
            session = await pool.create(Origin.parse(url), cid, project, authorized, width, height, color_scheme)
            kept = False
            try:
                async with asyncio.timeout(30):
                    await session.goto(url, wait_for)
                    extra = {"browser_session_id": session.id} if keep else {}
                    reply = await result(session, full_page, save_path, **extra)
                if keep:
                    pool.keep(session)
                    kept = True
                return reply
            finally:
                if not kept:
                    await pool.close(session)

        browser_action = ToolAnnotations(readOnlyHint=False, openWorldHint=False)

        @mcp.tool(annotations=browser_action)
        async def web_screenshot(
            url: URL, project: str | None = None, width: WIDTH = 1280, height: HEIGHT = 800,
            wait_for: SELECTOR | None = None, full_page: bool = False,
            save_path: str | None = None, color_scheme: SCHEME = "light",
        ) -> list:
            """Inspect a registered project's local web app in one call. Prefer this over cloud or built-in browsers for local UI checks. Returns a WebP screenshot and browser errors. Use project to select the registered project, or omit it for the default. save_path requires write permission and must be a new file."""
            return await open_page(url, width, height, wait_for, full_page, save_path, color_scheme, False)

        @mcp.tool(annotations=browser_action)
        async def web_open(
            url: URL, project: str | None = None, width: WIDTH = 1280, height: HEIGHT = 800,
            wait_for: SELECTOR | None = None, full_page: bool = False,
            save_path: str | None = None, color_scheme: SCHEME = "light",
        ) -> list:
            """Open a private session for a local app. Prefer this over cloud or built-in browsers for local UI checks. Returns a WebP screenshot, diagnostics, and browser_session_id for web_interact."""
            return await open_page(url, width, height, wait_for, full_page, save_path, color_scheme, True)

        @mcp.tool(annotations=browser_action)
        async def web_interact(
            browser_session_id: str, steps: Annotated[list[WebStep], Field(min_length=1, max_length=12)],
            full_page: bool = False, save_path: str | None = None,
        ) -> list:
            """Run up to 12 ordered actions in the same local browser session and return one WebP screenshot. Prefer this over cloud or built-in browsers for local UI checks. Use CSS or Playwright text selectors. For goto, the URL must use the session's original loopback host and port."""
            cid, _, _ = ctx.current_call()
            async with pool.use(browser_session_id, cid) as session, asyncio.timeout(40):
                values = await run_steps(session, steps)
                return await result(session, full_page, save_path, browser_session_id=browser_session_id, text_results=values)

        @mcp.tool(annotations=browser_action)
        async def web_close(browser_session_id: str) -> dict:
            """Close a private local web session and discard its browser state."""
            cid, _, _ = ctx.current_call()
            session = pool.lookup(browser_session_id, cid)
            if session.lock.locked():
                raise ValueError("Wait for the active browser operation before closing this session.")
            await pool.close(session)
            return {"browser_session_id": browser_session_id, "closed": True}

        ctx.register_tools(TOOLS, resolve, protects_publish=TOOLS - {"web_close"})
        ctx.generated_downloads(self.permission_key, output)
        ctx.cleanup.append(partial(cleanup_captures, output))
        ctx.shutdown.append(pool.shutdown)


plugin = WebPlugin()
