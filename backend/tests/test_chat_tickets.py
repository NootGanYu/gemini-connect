"""Regression tests for removing session tickets, session modes, and reply CLI."""
import asyncio
from contextlib import closing, redirect_stderr
from io import StringIO
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from gemini_connect.cli import main as cli
from gemini_connect.control_store import Store
from gemini_connect.file_cards import FileCards
from gemini_connect.i18n import save_ui_lang_pref
from gemini_connect.native_host import dispatch
from gemini_connect.owner_auth import secret_connection_id
from gemini_connect.service import SERVER_INSTRUCTIONS, build_app


class TicketlessContractTests(unittest.TestCase):
    def test_server_instructions_omit_session_tickets_and_reply_routing(self):
        for forbidden in ("GC-XXXX", "session_id", "填入凭证", "会话编号", "构建任务回执"):
            self.assertNotIn(forbidden, SERVER_INSTRUCTIONS)
        self.assertIn("_owner_messages", SERVER_INSTRUCTIONS)
        self.assertIn("interrupted_by_owner", SERVER_INSTRUCTIONS)

    def test_reply_cli_subcommand_is_removed(self):
        stderr = StringIO()
        with redirect_stderr(stderr), self.assertRaises(SystemExit) as exc:
            cli(["reply", "dummy-id", "hello"])
        self.assertNotEqual(exc.exception.code, 0)

    def test_legacy_sqlite_with_chat_sessions_and_chat_path_opens_cleanly(self):
        with tempfile.TemporaryDirectory() as folder:
            db_path = Path(folder) / "control.sqlite3"
            with closing(sqlite3.connect(db_path)) as db, db:
                db.executescript("""
                    CREATE TABLE chat_sessions(
                        cid TEXT NOT NULL, chat_path TEXT NOT NULL, token TEXT NOT NULL UNIQUE,
                        mode TEXT NOT NULL DEFAULT 'inherit', revision INTEGER NOT NULL DEFAULT 1,
                        PRIMARY KEY(cid,chat_path));
                    INSERT INTO chat_sessions VALUES ('cid-1', '/app/old', 'GC-1111-2222-3333', 'disabled', 3);
                    CREATE TABLE reply_bindings(
                        reply_id TEXT PRIMARY KEY, instance TEXT NOT NULL, cid TEXT NOT NULL,
                        session_token TEXT NOT NULL, agent_from TEXT NOT NULL, expires REAL NOT NULL,
                        note_id TEXT);
                    CREATE TABLE active_tool_calls(
                        instance TEXT NOT NULL, id TEXT NOT NULL, project TEXT NOT NULL,
                        action TEXT NOT NULL, started REAL NOT NULL, summary TEXT, chat_path TEXT,
                        PRIMARY KEY(instance,id));
                    CREATE TABLE last_tool_calls(
                        instance TEXT PRIMARY KEY, id TEXT NOT NULL, project TEXT NOT NULL,
                        action TEXT NOT NULL, status TEXT NOT NULL, finished REAL NOT NULL, summary TEXT, chat_path TEXT);
                    CREATE TABLE file_card_refs(
                        ref TEXT PRIMARY KEY, instance TEXT NOT NULL, chat_path TEXT NOT NULL, path TEXT NOT NULL);
                    INSERT INTO file_card_refs VALUES (
                        'gbf_0123456789abcdef0123456789abcdef', 'inst-1', '/app/old', '/tmp/legacy.txt');
                """)

            store = Store(db_path, note_instance="inst-1")
            self.assertFalse(hasattr(store, "chat_ticket"))
            self.assertFalse(hasattr(store, "check_chat_ticket"))
            self.assertFalse(hasattr(store, "set_chat_mode"))
            self.assertFalse(hasattr(store, "list_chat_sessions"))
            self.assertFalse(hasattr(store, "issue_reply"))
            self.assertFalse(hasattr(store, "receive_reply"))

            cards = FileCards(store, "inst-1")
            self.assertEqual(cards.path_for("gbf_0123456789abcdef0123456789abcdef"), "/tmp/legacy.txt")
            new_path = str(Path(folder) / "new.txt")
            out = {"path": new_path}
            cards.publish("read_file", out)
            self.assertEqual(len(out["file_cards"]), 1)
            self.assertEqual(cards.path_for(out["file_cards"][0]["fileRef"]), new_path)

            with store.tx() as db:
                cid = store.start_tool_call(db, "inst-1", "demo", "read_file", summary="new.txt")
            dash = store.dashboard("inst-1")
            self.assertEqual(len(dash["activeCalls"]), 1)
            self.assertNotIn("sessionPath", dash["activeCalls"][0])
            store.finish_tool_call("inst-1", cid, "succeeded")
            self.assertNotIn("sessionPath", store.dashboard("inst-1")["lastToolCall"])

    def test_direct_tool_calls_without_session_id_and_removed_native_ops(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            state, project = base / "state", base / "demo"
            state.mkdir()
            save_ui_lang_pref(state, "zh-CN")
            project.mkdir()
            (project / "readme.txt").write_text("hello")
            (state / "projects.json").write_text(json.dumps({"default": "demo", "projects": {
                "demo": {"root": str(project), "tasks": {}, "instructions": []}}}))
            origin, secret = "https://ticketless.example", "test-connection"
            cid = secret_connection_id(secret)
            app = build_app(state, 48765, origin, nonce="fixture", plugins=[],
                            auth_mode="secret-url", secret_token=secret)

            def raw_native(op, **fields):
                with patch("gemini_connect.native_host.health", return_value=(origin, {})):
                    return dispatch({"v": 1, "op": op, **fields}, state)

            def native(op, **fields):
                reply = raw_native(op, **fields)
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
                    self.assertTrue(tools)
                    self.assertTrue(all("session_id" not in tool["inputSchema"].get("properties", {}) for tool in tools))

                    dash = native("dashboard.get")
                    self.assertNotIn("chatSessions", dash)
                    self.assertNotIn("sessionTickets", dash["capabilities"])
                    self.assertNotIn("sessionModes", dash["capabilities"])
                    self.assertNotIn("ownerNoteScopes", dash["capabilities"])

                    for removed_op, fields in (
                        ("session.ticket", {"cid": cid, "path": "/app/A"}),
                        ("session.mode", {"cid": cid, "path": "/app/A", "mode": "readonly"}),
                    ):
                        resp = raw_native(removed_op, **fields)
                        self.assertFalse(resp["ok"], resp)
                        self.assertEqual(resp["error"]["code"], "unsupported")

                    native("policy.save", projectId="demo", revision=0, policy=dict(
                        connectionId=cid, read="allow", write="allow", delete="deny", command="allow",
                        push="deny", power="deny", tasks={}, plugins={}))

                    # Direct write & read succeed without any session_id
                    write_res = await request("tools/call", name="write_file",
                                              arguments={"path": "out.txt", "content": "ok"})
                    self.assertFalse(write_res["isError"], write_res)
                    self.assertEqual((project / "out.txt").read_text(), "ok")

                    await asyncio.to_thread(native, "extension.heartbeat")
                    read_res = await request("tools/call", name="read_file", arguments={"path": "readme.txt"})
                    self.assertFalse(read_res["isError"], read_res)
                    read_data = json.loads(read_res["content"][0]["text"])
                    (card,) = read_data["file_cards"]
                    self.assertIn(card["fileRef"], read_data["file_card_reply"]["block"])
                    resolved = await asyncio.to_thread(native, "fileCards.resolve", fileRef=card["fileRef"])
                    self.assertEqual(resolved, {"path": str(project / "readme.txt"), "kind": "file"})

                    # run_command no longer injects GEMINI_CONNECT_REPLY_ID
                    env_cmd = ('Write-Output $env:GEMINI_CONNECT_REPLY_ID' if os.name == "nt"
                               else 'printf %s "${GEMINI_CONNECT_REPLY_ID:-}"')
                    cmd_res = await request("tools/call", name="run_command", arguments={"command": env_cmd})
                    self.assertFalse(cmd_res["isError"], cmd_res)
                    self.assertEqual(cmd_res["structuredContent"]["stdout_tail"].strip(), "")

                    # Approval flow still works when project policy is "ask"
                    native("policy.save", projectId="demo", revision=1, policy=dict(
                        connectionId=cid, read="allow", write="ask", delete="deny", command="ask",
                        push="deny", power="deny", tasks={}, plugins={}))
                    pending = await request("tools/call", name="write_file",
                                            arguments={"path": "gated.txt", "content": "approved"})
                    self.assertFalse(pending["isError"], pending)
                    aid = pending["structuredContent"]["id"]
                    self.assertEqual(pending["structuredContent"]["status"], "pending")
                    native("approvals.decide", id=aid, decision="allow_once")
                    async with asyncio.timeout(5):
                        while not (project / "gated.txt").exists():
                            await asyncio.sleep(0.05)
                    self.assertEqual((project / "gated.txt").read_text(), "approved")

                    # Project deny still blocks writes
                    native("policy.save", projectId="demo", revision=2, policy=dict(
                        connectionId=cid, read="allow", write="deny", delete="deny", command="ask",
                        push="deny", power="deny", tasks={}, plugins={}))
                    denied = await request("tools/call", name="write_file",
                                           arguments={"path": "blocked.txt", "content": "no"})
                    self.assertTrue(denied["isError"])
                    self.assertFalse((project / "blocked.txt").exists())

            asyncio.run(exercise())


if __name__ == "__main__":
    unittest.main()
