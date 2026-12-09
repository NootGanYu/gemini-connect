"""Bounded private Chromium sessions for local application QA."""
import asyncio
from collections import deque
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from io import BytesIO
import logging
import os
import time
import uuid

from PIL import Image as PillowImage
from playwright.async_api import async_playwright

from .network import LoopbackProxy, Origin

MAX_SESSIONS = 4
IDLE_SECONDS = 180
REAP_SECONDS = 15
MAX_IMAGE = 5 * 1024 * 1024
LOGGER = logging.getLogger(__name__)


def encode_webp(png):
    with PillowImage.open(BytesIO(png)) as image, BytesIO() as result:
        image.save(result, "WEBP", quality=85)
        data = result.getvalue()
    if len(data) > MAX_IMAGE:
        raise ValueError("Screenshot exceeds 5 MiB. Reduce the viewport or avoid full-page capture.")
    return data


class Session:
    def __init__(self, resources, page, origin, cid, project, authorized, network):
        self.resources = resources
        self.page = page
        self.origin = origin
        self.cid = cid
        self.project = project
        self.authorized = authorized
        self.network = network
        self.id = uuid.uuid4().hex
        self.touched = time.monotonic()
        self.lock = asyncio.Lock()
        self.status = None
        self.console = deque(maxlen=24)
        self.errors = deque(maxlen=24)
        self.failed = deque(maxlen=24)
        page.on("console", self.on_console)
        page.on("pageerror", lambda exc: self.errors.append(str(exc)[:500]))
        page.on("requestfailed", lambda req: self.add_failure(req.url, error=req.failure))
        page.on("response", self.on_response)

    def on_console(self, message):
        if message.type == "error":
            self.console.append(message.text[:500])

    def add_failure(self, url, **details):
        self.failed.append({"url": url[:500], **details})

    def on_response(self, response):
        if response.status >= 400:
            self.add_failure(response.url, status=response.status)
        request = response.request
        if request.is_navigation_request() and request.frame == self.page.main_frame:
            self.status = response.status

    async def goto(self, url, wait_for=None):
        await self.page.goto(self.origin.require(url), wait_until="load")
        if wait_for:
            await self.page.locator(wait_for).wait_for(state="visible")
        self.origin.require(self.page.url)

    async def capture(self, full_page=False):
        page = self.page
        final_url = self.origin.require(page.url)
        options = {}
        if full_page:
            width, height = await page.evaluate(
                "() => [document.documentElement.scrollWidth, document.documentElement.scrollHeight]"
            )
            if max(width, height) > 4096 or width * height > 8_000_000:
                raise ValueError("Page exceeds the full-page capture limit. Try a viewport screenshot.")
            options = {"full_page": True, "clip": {"x": 0, "y": 0, "width": width, "height": height}}
        png = await page.screenshot(type="png", animations="disabled", **options)
        self.origin.require(page.url)
        data = await asyncio.to_thread(encode_webp, png)
        return {
            "final_url": final_url, "title": (await page.title())[:240], "status": self.status,
            "viewport": page.viewport_size, "console_errors": list(self.console),
            "page_errors": list(self.errors), "failed_requests": list(self.failed),
            "screenshot_bytes": len(data),
        }, data


class BrowserPool:
    def __init__(self):
        self.sessions = {}
        self.count = 0
        self.reaper = None

    async def create(self, origin, cid, project, authorized, width, height, color_scheme):
        if self.count >= MAX_SESSIONS:
            raise ValueError("Too many local preview sessions. Close a session and retry.")
        self.count += 1
        try:
            async with AsyncExitStack() as resources:
                network = {"enabled": True}
                proxy = LoopbackProxy(origin, lambda: network["enabled"] and authorized())
                resources.push_async_callback(proxy.close)
                address = await proxy.start()
                playwright = await resources.enter_async_context(async_playwright())
                binary = os.environ.get("GEMINI_CONNECT_WEB_BROWSER_BIN")
                browser = await playwright.chromium.launch(
                    executable_path=binary or None, headless=True, chromium_sandbox=True,
                    proxy={"server": address, "bypass": "<-loopback>"},
                    args=[
                        "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
                        "--disable-quic",
                        "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                    ],
                    timeout=15_000,
                )
                resources.push_async_callback(browser.close)
                context = await browser.new_context(
                    viewport={"width": width, "height": height}, device_scale_factor=1,
                    color_scheme=color_scheme, accept_downloads=False, service_workers="block",
                )
                resources.push_async_callback(context.close)

                async def route_http(route):
                    try:
                        origin.require(route.request.url)
                    except ValueError:
                        await route.abort("blockedbyclient")
                    else:
                        await route.continue_()

                async def close_socket(ws):
                    await ws.close(code=1008, reason="Local preview supports HTTP only")

                await context.route("**/*", route_http)
                await context.route_web_socket("**/*", close_socket)
                page = await context.new_page()
                page.set_default_timeout(5000)
                page.set_default_navigation_timeout(10000)

                async def close_popup(popup):
                    await popup.close()

                page.on("popup", close_popup)
                return Session(resources.pop_all(), page, origin, cid, project, authorized, network)
        except BaseException:
            self.count -= 1
            raise

    def keep(self, session):
        session.network["enabled"] = False
        session.touched = time.monotonic()
        self.sessions[session.id] = session
        if self.reaper is None:
            self.reaper = asyncio.create_task(self.reap())

    def lookup(self, key, cid):
        session = self.sessions.get(key)
        if not session or session.cid != cid or time.monotonic() - session.touched >= IDLE_SECONDS:
            raise PermissionError("Unknown or expired web session for this connection.")
        return session

    @asynccontextmanager
    async def use(self, key, cid):
        session = self.lookup(key, cid)
        if session.lock.locked():
            raise ValueError("This web session is already running another step.")
        async with session.lock:
            session.network["enabled"] = True
            try:
                yield session
            finally:
                session.network["enabled"] = False
                session.touched = time.monotonic()

    async def close(self, session):
        session.network["enabled"] = False
        self.sessions.pop(session.id, None)
        try:
            await session.resources.aclose()
        finally:
            self.count -= 1

    async def reap(self):
        try:
            while self.sessions:
                await asyncio.sleep(REAP_SECONDS)
                for session in list(self.sessions.values()):
                    if session.lock.locked():
                        continue
                    try:
                        authorized = await asyncio.to_thread(session.authorized)
                    except Exception:
                        LOGGER.exception("Could not recheck web session permissions")
                        authorized = False
                    if session.lock.locked() or session.id not in self.sessions:
                        continue
                    if time.monotonic() - session.touched >= IDLE_SECONDS or not authorized:
                        try:
                            await self.close(session)
                        except Exception:
                            LOGGER.exception("Web session cleanup failed")
        finally:
            self.reaper = None

    async def shutdown(self):
        if self.reaper is not None:
            task = self.reaper
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        await asyncio.gather(*(self.close(session) for session in list(self.sessions.values())),
                             return_exceptions=True)
