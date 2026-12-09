"""Real, isolated loopback regression for the optional web tools."""
import asyncio
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import entry_points
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

from mcp.types import ImageContent

from gemini_connect.control_store import KEYS
from gemini_connect.owner_auth import OwnerAuth, digest
from gemini_connect.permission_engine import Permissions, ProtectedMCP
from gemini_connect.plugins import PluginContext
from gemini_connect.project_registry import Projects
from gemini_connect_web.browser import BrowserPool
from gemini_connect_web.network import Origin


class FixtureServer(ThreadingHTTPServer):
    escape_port = 0
    capture_hits = 0
    application_hits = 0


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def response(self, status, body=b"", **headers):
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except BrokenPipeError:
            pass

    def do_GET(self):
        match self.path:
            case "/redirect":
                self.response(302, Location="/app")
            case "/escape":
                self.response(302, Location=f"http://127.0.0.1:{self.server.escape_port}/should-not-hit")
            case "/file":
                self.response(302, Location="file:///nonexistent/local-preview-fixture")
            case "/external":
                self.response(302, Location="http://blocked.example.invalid/")
            case "/other-loopback":
                self.response(302, Location=f"http://localhost:{self.server.server_port}/should-not-hit")
            case "/should-not-hit":
                self.server.capture_hits += 1
                self.response(200, b"unexpected")
            case "/missing":
                self.response(404, b"missing")
            case "/app":
                self.server.application_hits += 1
                page = f"""<!doctype html><title>Local demo</title>
                <style>main{{min-height:580px}}</style><main>
                <input id="name"><button id="submit">Greet</button><p id="result">idle</p>
                <img src="/missing"><img src="http://127.0.0.1:{self.server.escape_port}/should-not-hit">
                <script>
                document.querySelector('#submit').onclick=()=>{{document.querySelector('#result').textContent=
                  'Hello '+document.querySelector('#name').value}};
                console.error('fixture console error');
                setTimeout(()=>{{throw new Error('fixture page exception')}},10);
                </script></main>"""
                self.response(200, page.encode())
            case _:
                self.response(404)


class WebTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.project = root / "project"
        self.project.mkdir()
        self.state = root / "state"
        self.state.mkdir()
        self.left = FixtureServer(("127.0.0.1", 0), Handler)
        self.right = FixtureServer(("127.0.0.1", 0), Handler)
        self.left.escape_port = self.right.server_port
        for server in (self.left, self.right):
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            thread.start()
            self.addCleanup(self.stop_server, server, thread)
        self.url = f"http://127.0.0.1:{self.left.server_port}"
        data = {"default": "demo", "projects": {
            "demo": {"root": str(self.project), "tasks": {}, "instructions": []},
        }}
        config = self.state / "projects.json"
        config.write_text(json.dumps(data))
        self.projects = Projects(config, root, self.state)
        self.auth = OwnerAuth(self.state / "owner.sqlite3", self.url, "fixture")
        with self.auth.tx() as db:
            first = self.auth.issue(db, "first")
            second = self.auth.issue(db, "second")
        self.cid = self.auth.connection_id(digest(first.refresh_token))
        self.other = self.auth.connection_id(digest(second.refresh_token))
        self.mcp = ProtectedMCP("web fixture")
        self.ctx = PluginContext(self.mcp, self.projects, self.state, self.auth)
        self.ctx.load(["web"])
        self.engine = Permissions(self.mcp, self.projects, self.auth,
                                  self.state / "control.sqlite3", self.ctx)
        self.initial_policy()
        self.addAsyncCleanup(self.stop_browsers)

    @staticmethod
    def stop_server(server, thread):
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()

    async def stop_browsers(self):
        for close in self.ctx.shutdown:
            await close()

    def initial_policy(self, read="deny", write="deny", web="allow", revision=0, cid=None):
        policy = dict.fromkeys(KEYS, "deny")
        policy.update(connectionId=cid or self.cid, read=read, write=write, tasks={}, plugins={"web": web})
        self.engine.store.save("demo", policy, revision, self.projects.config["projects"], {"web"})

    async def tool(self, tool, cid=None, **kwargs):
        return await self.engine.call(cid or self.cid, tool, kwargs)

    def capture(self, result):
        meta, image = result.content
        self.assertIsInstance(image, ImageContent)
        self.assertEqual(image.mimeType, "image/webp")
        data = base64.b64decode(image.data)
        self.assertEqual(data[8:12], b"WEBP")
        meta = json.loads(meta.text)
        self.assertEqual(meta["screenshot_bytes"], len(data))
        return meta

    async def test_snapshot_diagnostics_and_same_origin_redirect(self):
        result = await self.tool("web_screenshot", url=self.url + "/redirect", width=480, height=320,
                                 wait_for="#submit", full_page=True)
        meta = self.capture(result)
        self.assertEqual(meta["final_url"], self.url + "/app")
        self.assertEqual(meta["status"], 200)
        self.assertEqual(meta["title"], "Local demo")
        self.assertEqual(meta["viewport"], {"width":480, "height":320})
        self.assertIn("fixture console error", meta["console_errors"])
        self.assertTrue(any("fixture page exception" in error for error in meta["page_errors"]))
        self.assertTrue(any(r.get("status") == 404 for r in meta["failed_requests"]))
        self.assertEqual(self.right.capture_hits, 0)
        ticket = meta["download_url"].rsplit("/", 1)[-1]
        self.engine.verify_ticket(self.auth.consume_download_ticket(ticket))
        self.assertIsNone(self.auth.consume_download_ticket(ticket))

    async def test_session_ownership_actions_and_write_guard(self):
        ticket = self.engine.store.chat_ticket(self.engine.instance, self.cid, "/app/web")["sessionToken"]
        meta = self.capture(await self.tool("web_open", session_id=ticket, url=self.url + "/app",
                                            width=480, height=320))
        key = meta["browser_session_id"]
        ids = {"session_id": ticket, "browser_session_id": key}
        self.assertNotIn("session_id", meta)
        self.initial_policy(cid=self.other)
        with self.assertRaises(PermissionError):
            await self.tool("web_interact", self.other, browser_session_id=key,
                            steps=[{"action":"text","selector":"#result"}])
        steps = [
            {"action":"fill","selector":"#name","text":"Bridge"},
            {"action":"click","selector":"#submit"},
            {"action":"set_viewport","width":400,"height":300},
            {"action":"set_color_scheme","color_scheme":"dark"},
            {"action":"text","selector":"#result"},
        ]
        with self.assertRaises(PermissionError):
            await self.tool("web_interact", **ids, steps=steps, save_path="preview.webp")
        self.assertFalse((self.project / "preview.webp").exists())
        self.initial_policy(write="allow", revision=1)
        with self.assertRaises(PermissionError):
            await self.tool("web_interact", **ids, steps=steps, save_path="../escape.webp")
        snap = self.capture(await self.tool("web_interact", **ids, steps=steps, save_path="preview.webp"))
        self.assertEqual(snap["browser_session_id"], key)
        self.assertEqual(snap["text_results"][0]["text"], "Hello Bridge")
        self.assertEqual(snap["viewport"], {"width":400,"height":300})
        self.assertTrue((self.project / "preview.webp").is_file())
        with self.assertRaises(PermissionError):
            await self.tool("web_close", browser_session_id=key)
        await self.tool("web_close", **ids)
        with self.assertRaises(PermissionError):
            await self.tool("web_close", **ids)

    @unittest.skipUnless("godot" in entry_points(group="gemini_connect.plugins").names, "Godot plugin not installed")
    async def test_plugin_handles_are_distinct_from_chat_ticket_in_catalog(self):
        self.ctx.load(["godot"])
        catalog = {tool.name: tool.inputSchema for tool in await self.mcp.list_tools()}
        groups = {
            "browser_session_id": ("web_interact", "web_close"),
            "game_session_id": ("godot_runtime", "godot_input", "capture_screenshot",
                                "capture_clip", "get_godot_logs", "stop_godot"),
        }
        for handle, tools in groups.items():
            for name in tools:
                with self.subTest(tool=name):
                    schema = catalog[name]
                    self.assertIn(handle, schema["properties"])
                    self.assertIn(handle, schema["required"])
                    self.assertIn("session_id", schema["properties"])
                    self.assertNotIn("session_id", schema["required"])

    async def test_redirect_blocks_and_url_validation(self):
        for path in ("/escape", "/external", "/file", "/other-loopback"):
            with self.subTest(path=path):
                blocked = self.capture(await self.tool("web_screenshot", url=self.url + path, width=400, height=300))
                self.assertEqual(blocked["status"], 403)
                self.assertEqual(blocked["final_url"], self.url + path)
        self.assertEqual(self.left.capture_hits, 0)
        self.assertEqual(self.right.capture_hits, 0)
        for url in ("file:///unavailable", "http://example.invalid/", "https://127.0.0.1/",
                    "http://192.0.2.5/", "http://user@localhost/", "http://2130706433/", "http://localhost./"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                await self.tool("web_screenshot", url=url)

    async def test_approved_preview_starts_only_after_owner_decision(self):
        self.initial_policy(web="ask", revision=1)
        request = await self.tool("web_screenshot", url=self.url + "/app", width=400, height=300)
        receipt = request.structuredContent
        self.assertEqual(receipt["status"], "pending")
        self.assertEqual(self.left.application_hits, 0)
        aid = receipt["id"]
        self.engine.store.decide(aid, "allow_once", instance=self.auth.issuer)
        with self.engine.store.tx() as db:
            row = db.execute("SELECT * FROM approvals WHERE id=?", (aid,)).fetchone()
        await self.engine.run_approved(row)
        result = await self.tool("approval_status", id=aid)
        self.assertEqual(json.loads(result.content[0].text)["status"], "succeeded")
        self.assertEqual(result.content[-1].mimeType, "image/webp")
        self.assertEqual(self.left.application_hits, 1)

    async def test_interaction_approval_identifies_steps_without_exposing_fill_input(self):
        opened = self.capture(await self.tool("web_open", url=self.url + "/app", width=400, height=300))
        browser_session_id = opened["browser_session_id"]
        self.initial_policy(write="allow", web="ask", revision=1)
        cases = (
            ([{"action": "text", "selector": "#result"}], ("共 1 步", '读取文字 "#result"'), None),
            ([{"action": "click", "selector": "#submit"}], ("共 1 步", '点击 "#submit"'), None),
            ([
                {"action": "fill", "selector": "#name", "text": "private-fixture-value"},
                {"action": "click", "selector": "#submit"},
                {"action": "goto", "url": self.url + "/app?value=private-fixture-query"},
            ], ("共 3 步", '填表 "#name"', "输入值已隐藏", '点击 "#submit"', '跳转 "/app"'),
                "preview.webp"),
        )
        for steps, expected, save_path in cases:
            options = {"save_path": save_path} if save_path else {}
            pending = await self.tool("web_interact", browser_session_id=browser_session_id, steps=steps, **options)
            request_id = pending.structuredContent["id"]
            card = next(item for item in self.engine.store.approvals()["items"] if item["id"] == request_id)
            for label in expected:
                self.assertIn(label, card["impact"])
            self.assertNotIn("private-fixture", json.dumps(card))
            if save_path:
                self.assertEqual(card["targets"], [str(self.project / save_path)])

    async def test_capacity_and_reaper(self):
        from gemini_connect_web import browser
        pool = BrowserPool()
        try:
            with patch.object(browser, "MAX_SESSIONS", 1), patch.object(browser, "IDLE_SECONDS", 0.02), patch.object(
                browser, "REAP_SECONDS", 0.01,
            ):
                s = await pool.create(Origin.parse(self.url), self.cid, "demo", lambda: True, 400, 300, "light")
                pool.keep(s)
                with self.assertRaisesRegex(ValueError, "Too many"):
                    await pool.create(Origin.parse(self.url), self.cid, "demo", lambda: True, 400, 300, "light")
                for _ in range(100):
                    if pool.count == 0:
                        break
                    await asyncio.sleep(0.02)
                self.assertEqual(pool.count, 0)
                self.assertFalse(pool.sessions)
        finally:
            await pool.shutdown()


if __name__ == "__main__":
    unittest.main()
