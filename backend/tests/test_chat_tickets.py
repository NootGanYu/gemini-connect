import asyncio
import json
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import httpx

from gemini_connect.control_store import Problem, Store
from gemini_connect.i18n import save_ui_lang_pref
from gemini_connect.native_host import dispatch
from gemini_connect.owner_auth import secret_connection_id
from gemini_connect.service import build_app


class ChatTicketTests(unittest.TestCase):
    def test_binding_is_per_connection_and_idempotent(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "store.db")
            store.sync_links("local", {"link": "Gemini", "other": "CLI"})
            draft = "draft:" + str(uuid.uuid4())
            def issue(path, candidate=None):
                return store.chat_ticket("local", "link", path, candidate)["sessionToken"]

            token = issue(draft)
            self.assertRegex(token, r"^GC-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}$")
            self.assertEqual(issue(draft), token)
            self.assertEqual(issue("/app/A", token), token)
            self.assertEqual(issue("/app/A"), token)
            self.assertNotEqual(issue("/app/B"), token)
            with self.assertRaises(Problem):
                issue("/app/B", token)
            with self.assertRaises(Problem):
                issue("/app/C", token)
            with self.assertRaises(PermissionError):
                store.check_chat_ticket("other", token)
            store.check_chat_ticket("other", None)

    def test_sibling_gemini_oauth_links_share_ticket_on_same_origin(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "store.db")
            store.sync_links("origin-a", {
                "link-a1": "Gemini · 11111111",
                "link-a2": "Gemini · 22222222",
                "cli-1": "CLI",
            })
            token = store.chat_ticket("origin-a", "link-a1", "/app/chat-1")["sessionToken"]
            exact = store.check_chat_ticket("link-a1", token)
            self.assertEqual(exact["path"], "/app/chat-1")
            sibling = store.check_chat_ticket("link-a2", token)
            self.assertEqual(sibling["path"], "/app/chat-1")
            self.assertEqual(sibling["token"], token)
            with self.assertRaises(PermissionError):
                store.check_chat_ticket("link-a2", "GC-0000-0000-0000")
            with self.assertRaises(PermissionError):
                store.check_chat_ticket("cli-1", token)
            store.sync_links("origin-b", {"link-b1": "Gemini · 33333333"})
            with self.assertRaises(PermissionError):
                store.check_chat_ticket("link-b1", token)

    def test_missing_ticket_precedes_effects_and_note_delivery(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            state, project = base / "state", base / "demo"
            state.mkdir()
            save_ui_lang_pref(state, "zh-CN")
            project.mkdir()
            (state / "projects.json").write_text(json.dumps({"default": "demo", "projects": {
                "demo": {"root": str(project), "tasks": {}, "instructions": []}}}))
            origin, secret = "https://tickets.example", "test-connection"
            cid = secret_connection_id(secret)
            app = build_app(state, 48765, origin, nonce="fixture", plugins=[],
                            auth_mode="secret-url", secret_token=secret)

            def native(op, **fields):
                with patch("gemini_connect.native_host.health", return_value=(origin, {})):
                    reply = dispatch({"v": 1, "op": op, **fields}, state)
                self.assertTrue(reply["ok"], reply)
                return reply["data"]

            async def exercise():
                async with app.router.lifespan_context(app), httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url=origin,
                    headers={"Accept": "application/json, text/event-stream"},
                ) as client:
                    async def request(method, **params):
                        reply = await client.post("/mcp/" + secret, json={
                            "jsonrpc": "2.0", "id": 1, "method": method, "params": params})
                        return reply.json()["result"]

                    tools = (await request("tools/list"))["tools"]
                    self.assertTrue(all("session_id" in tool["inputSchema"]["properties"] for tool in tools))
                    native("policy.save", projectId="demo", revision=0, policy=dict(
                        connectionId=cid, read="allow", write="allow", delete="deny", command="ask",
                        push="deny", power="deny", tasks={}, plugins={}))
                    token = native("session.ticket", cid=cid, path="/app/A")["sessionToken"]
                    native("notes.enqueue", text="补充", cid=cid, sessionPath="/app/A")
                    args = {"path": "out.txt", "content": "ok"}
                    for extra in ({}, {"session_id": "invalid"}, {"session_token": "invalid"}):
                        result = await request("tools/call", name="write_file", arguments={**args, **extra})
                        self.assertTrue(result["isError"])
                        self.assertIn("填入凭证", result["content"][0]["text"])
                        self.assertFalse((project / "out.txt").exists())
                        self.assertEqual(native("dashboard.get")["ownerNotes"][0]["status"], "queued")
                    # 新参数 session_id 可正常通过
                    result = await request("tools/call", name="write_file", arguments={**args, "session_id": token})
                    self.assertFalse(result["isError"], result)
                    self.assertEqual((project / "out.txt").read_text(), "ok")
                    # 兼容旧参数 session_token 仍可通过
                    result_legacy = await request("tools/call", name="write_file", arguments={"path": "out2.txt", "content": "legacy", "session_token": token})
                    self.assertFalse(result_legacy["isError"], result_legacy)
                    self.assertEqual((project / "out2.txt").read_text(), "legacy")
            asyncio.run(exercise())

    def test_session_modes_isolate_concurrent_chats_and_respect_project_deny(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            state, project = base / "state", base / "demo"
            state.mkdir()
            save_ui_lang_pref(state, "zh-CN")
            project.mkdir()
            (project / "readme.txt").write_text("hello")
            (state / "projects.json").write_text(json.dumps({"default": "demo", "projects": {
                "demo": {"root": str(project), "tasks": {}, "instructions": []}}}))
            origin, secret = "https://modes.example", "session-modes-test"
            cid = secret_connection_id(secret)
            app = build_app(state, 48766, origin, nonce="fixture", plugins=[],
                            auth_mode="secret-url", secret_token=secret)

            def native(op, **fields):
                with patch("gemini_connect.native_host.health", return_value=(origin, {})):
                    reply = dispatch({"v": 1, "op": op, **fields}, state)
                self.assertTrue(reply["ok"], reply)
                return reply["data"]

            async def exercise():
                async with app.router.lifespan_context(app), httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url=origin,
                    headers={"Accept": "application/json, text/event-stream"},
                ) as client:
                    async def call_tool(name, **arguments):
                        reply = await client.post("/mcp/" + secret, json={
                            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                            "params": {"name": name, "arguments": arguments}})
                        return reply.json()["result"]

                    native("policy.save", projectId="demo", revision=0, policy=dict(
                        connectionId=cid, read="allow", write="allow", delete="deny", command="ask",
                        push="deny", power="deny", tasks={}, plugins={}))
                    token_a = native("session.ticket", cid=cid, path="/app/A")["sessionToken"]
                    token_b = native("session.ticket", cid=cid, path="/app/B")["sessionToken"]

                    # A 设为仅只读，B 保持继承默认（可写）
                    updated_a = native("session.mode", cid=cid, path="/app/A", mode="readonly")
                    self.assertEqual(updated_a["mode"], "readonly")
                    self.assertEqual(updated_a["revision"], 2)

                    dash = native("dashboard.get")
                    self.assertTrue(dash["capabilities"].get("sessionModes"))
                    sessions_by_path = {s["path"]: s for s in dash["chatSessions"]}
                    self.assertEqual(sessions_by_path["/app/A"]["mode"], "readonly")
                    self.assertEqual(sessions_by_path["/app/B"]["mode"], "inherit")
                    self.assertNotIn("token", sessions_by_path["/app/A"])
                    self.assertNotIn("sessionToken", sessions_by_path["/app/A"])

                    # 并发验证：A 读成功、A 写被拒；B 读成功、B 写成功
                    read_a, write_a, read_b, write_b = await asyncio.gather(
                        call_tool("read_file", path="readme.txt", session_token=token_a),
                        call_tool("write_file", path="a.txt", content="from-a", session_token=token_a),
                        call_tool("read_file", path="readme.txt", session_token=token_b),
                        call_tool("write_file", path="b.txt", content="from-b", session_token=token_b),
                    )
                    self.assertFalse(read_a["isError"], read_a)
                    result_a = json.loads(read_a["content"][0]["text"])
                    (card_a,) = result_a["file_cards"]
                    self.assertIn(card_a["fileRef"], result_a["file_card_reply"]["block"])
                    target_a = await asyncio.to_thread(
                        native, "fileCards.resolve", fileRef=card_a["fileRef"], chatPath="/app/A")
                    self.assertEqual(target_a, {"path": str(project / "readme.txt"), "kind": "file"})
                    self.assertTrue(write_a["isError"])
                    self.assertIn("仅只读", write_a["content"][0]["text"])
                    self.assertFalse((project / "a.txt").exists())
                    self.assertFalse(read_b["isError"], read_b)
                    self.assertFalse(write_b["isError"], write_b)
                    self.assertEqual((project / "b.txt").read_text(), "from-b")

                    # A 设为 disabled：A 连读也被拒，B 仍可读
                    native("session.mode", cid=cid, path="/app/A", mode="disabled")
                    dis_a = await call_tool("read_file", path="readme.txt", session_token=token_a)
                    ok_b = await call_tool("read_file", path="readme.txt", session_token=token_b)
                    self.assertTrue(dis_a["isError"])
                    self.assertIn("暂停", dis_a["content"][0]["text"])
                    self.assertFalse(ok_b["isError"], ok_b)

                    # A 设为 ask：写操作降级为 pending 审批，A 切回 readonly 时仅 A 的待审批变 stale，不影响 B
                    native("session.mode", cid=cid, path="/app/A", mode="ask")
                    native("session.mode", cid=cid, path="/app/B", mode="ask")
                    pend_a = await call_tool("write_file", path="a_ask.txt", content="1", session_token=token_a)
                    pend_b = await call_tool("write_file", path="b_ask.txt", content="2", session_token=token_b)
                    aid_a = pend_a["structuredContent"]["id"]
                    aid_b = pend_b["structuredContent"]["id"]
                    self.assertEqual(pend_a["structuredContent"]["status"], "pending")
                    self.assertEqual(pend_b["structuredContent"]["status"], "pending")
                    cards = {card["id"]: card for card in native("approvals.list")["items"]}
                    self.assertEqual(cards[aid_b]["allowOptions"], [])
                    with self.assertRaisesRegex(Problem, "只支持单次"):
                        Store(state / "control.sqlite3").decide(aid_b, "allow_all", instance=origin)

                    native("session.mode", cid=cid, path="/app/A", mode="readonly")
                    st_a = await call_tool("approval_status", id=aid_a, session_token=token_a)
                    st_b = await call_tool("approval_status", id=aid_b, session_token=token_b)
                    self.assertEqual(st_a["structuredContent"]["status"], "stale")
                    self.assertEqual(st_b["structuredContent"]["status"], "pending")
                    self.assertFalse((project / "a_ask.txt").exists())
                    self.assertFalse((project / "b_ask.txt").exists())
                    native("approvals.decide", id=aid_b, decision="allow_once")
                    async with asyncio.timeout(5):
                        while not (project / "b_ask.txt").exists():
                            await asyncio.sleep(0.05)
                    self.assertEqual((project / "b_ask.txt").read_text(), "2")

                    # 项目明确禁止优先：项目 write="deny" 时，即使 B 是 inherit 也拒绝写入
                    native("session.mode", cid=cid, path="/app/B", mode="inherit")
                    native("policy.save", projectId="demo", revision=1, policy=dict(
                        connectionId=cid, read="allow", write="deny", delete="deny", command="ask",
                        push="deny", power="deny", tasks={}, plugins={}))
                    denied_b = await call_tool("write_file", path="b_denied.txt", content="no", session_token=token_b)
                    self.assertTrue(denied_b["isError"])
                    self.assertFalse((project / "b_denied.txt").exists())
            asyncio.run(exercise())
