"""Global Owner Notes queuing, cancellation, expiration, and MCP delivery."""
import asyncio
import base64
import json
from itertools import count
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import httpx
import jsonschema

from gemini_connect.control_store import Store
from gemini_connect.i18n import save_ui_lang_pref
from gemini_connect.native_host import dispatch
from gemini_connect.owner_auth import secret_connection_id
from gemini_connect.service import build_app


class OwnerNotesTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name) / "state"
        self.state.mkdir()
        self.store = Store(self.state / "control.sqlite3")

    def test_global_and_connection_targeted_notes_deliver_once_per_connection(self):
        self.store.sync_links("", {"A": "Demo", "B": "Other"})
        broadcast = self.store.enqueue_note("广播给所有连接")
        targeted = self.store.enqueue_note("只给 B", cid="B", mode="steer")
        self.assertNotIn("sessionPath", broadcast)
        self.assertEqual((broadcast["cid"], broadcast["status"]), ("*", "queued"))
        self.assertEqual((targeted["cid"], targeted["mode"]), ("B", "steer"))

        with ThreadPoolExecutor(2) as pool:
            batches = list(pool.map(lambda _: self.store.claim_pending_notes("A", "read_file"), range(2)))
        self.assertEqual(sorted(map(len, batches)), [0, 1])
        self.assertEqual((batches[0] or batches[1])[0]["id"], broadcast["id"])
        self.assertEqual(self.store.claim_pending_notes("A", "read_file"), [])

        with self.store.tx() as db:
            self.assertFalse(self.store.pending_steer(db, "A", time.time()))
            self.assertTrue(self.store.pending_steer(db, "B", time.time()))
        self.assertEqual(
            [n["id"] for n in self.store.claim_pending_notes("B", "read_file")],
            [broadcast["id"], targeted["id"]],
        )
        self.assertEqual(self.store.claim_pending_notes("B", "read_file"), [])

    def test_existing_unaddressed_notes_remain_on_dashboard(self):
        path = self.state / "legacy.sqlite3"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("""CREATE TABLE owner_notes (
                id TEXT PRIMARY KEY, cid TEXT NOT NULL, text TEXT NOT NULL, mode TEXT NOT NULL,
                status TEXT NOT NULL, created_at REAL NOT NULL, delivered_at REAL, delivered_tool TEXT)""")
            db.execute("INSERT INTO owner_notes VALUES ('old','*','旧留言','note','queued',?,NULL,NULL)", (time.time(),))
        with ThreadPoolExecutor(2) as pool:
            first, second = pool.map(Store, (path, path))
        old, = first.list_notes()
        self.assertEqual((old["id"], old["text"], old["from"], old["status"]), ("old", "旧留言", "owner", "unassigned"))
        self.assertEqual(second.claim_pending_notes("A", "read_file"), [])

    def test_cancel_partially_delivered_and_expire(self):
        with patch("gemini_connect.control_store.time.time", return_value=10):
            old = self.store.enqueue_note("过期", mode="steer")
        note = self.store.enqueue_note("撤回")
        self.assertEqual(self.store.cancel_note(note["id"])["status"], "cancelled")
        self.assertIsNone(self.store.cancel_note(note["id"]))
        self.assertEqual(self.store.claim_pending_notes("A", "write_file"), [])
        expired = self.store.list_notes()[-1]
        self.assertEqual((expired["id"], expired["status"]), (old["id"], "expired"))

        # Cancelling a global broadcast after A claimed it prevents B from receiving it.
        broadcast = self.store.enqueue_note("只发一半", cid="*")
        self.assertEqual([n["id"] for n in self.store.claim_pending_notes("A", "read_file")], [broadcast["id"]])
        self.assertEqual(self.store.cancel_note(broadcast["id"])["status"], "cancelled")
        self.assertEqual(self.store.claim_pending_notes("B", "read_file"), [])

    def test_notes_are_isolated_by_service_instance(self):
        alpha = Store(self.store.path, note_instance="alpha")
        beta = Store(self.store.path, note_instance="beta")
        note = alpha.enqueue_note("仅 alpha 可见")
        self.assertEqual(beta.list_notes(), [])
        self.assertEqual(beta.claim_pending_notes("cid", "read_file"), [])
        self.assertEqual([n["id"] for n in alpha.claim_pending_notes("cid", "read_file")], [note["id"]])

    def test_native_dashboard_and_mcp_delivery(self):
        save_ui_lang_pref(self.state, "zh-CN")
        origin, secret = "https://notes.example", "owner-notes-test"
        project = self.state.parent / "demo"
        project.mkdir()
        (self.state / "projects.json").write_text(json.dumps({
            "default": "demo", "projects": {"demo": {"root": str(project), "tasks": {}, "instructions": []}},
        }))
        app = build_app(self.state, 48765, origin, nonce="fixture", plugins=[],
                        auth_mode="secret-url", secret_token=secret)

        def raw_native(op, **fields):
            with patch("gemini_connect.native_host.health", return_value=(origin, {})):
                return dispatch({"v": 1, "op": op, **fields}, self.state)

        def native(op, **fields):
            reply = raw_native(op, **fields)
            self.assertTrue(reply["ok"], reply)
            return reply["data"]

        policy = dict(connectionId=secret_connection_id(secret), read="allow", write="ask",
                      command="allow", delete="deny", push="deny", power="deny", tasks={}, plugins={})
        native("policy.save", projectId="demo", policy=policy, revision=0)

        async def exercise():
            async with app.router.lifespan_context(app), httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=origin,
                headers={"Accept": "application/json, text/event-stream"},
            ) as client:
                request_ids = count(1)

                async def request(method, **params):
                    response = await client.post("/mcp/" + secret, json={
                        "jsonrpc": "2.0", "id": next(request_ids), "method": method, "params": params,
                    })
                    return response.json()["result"]

                async def call(name, **arguments):
                    result = await request("tools/call", name=name, arguments=arguments)
                    self.assertFalse(result["isError"], result)
                    return result

                cid = policy["connectionId"]
                # Legacy session fields on notes.enqueue are rejected.
                rejected = raw_native("notes.enqueue", text="旧字段", cid=cid, sessionPath="/app/A")
                self.assertFalse(rejected["ok"])
                self.assertEqual(rejected["error"]["code"], "invalid_request")

                queued = native("notes.enqueue", text="先看目录", cid=cid)["note"]
                self.assertEqual((queued["from"], queued["status"]), ("owner", "queued"))
                self.assertEqual(native("dashboard.get")["ownerNotes"], [queued])
                result = await call("list_directory", path=".")
                self.assertEqual([(n["id"], n["from"]) for n in result["structuredContent"]["_owner_messages"]],
                                 [(queued["id"], "owner")])
                delivered, = native("dashboard.get")["ownerNotes"]
                self.assertEqual((delivered["id"], delivered["status"], delivered["deliveredTool"]),
                                 (queued["id"], "delivered", "list_directory"))
                self.assertIsNotNone(delivered["deliveredAt"])

                cancelled = native("notes.enqueue", text="撤销")["note"]
                self.assertEqual(native("notes.cancel", id=cancelled["id"])["note"]["status"], "cancelled")

                (project / "small.gif").write_bytes(base64.b64decode(
                    "R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw=="))
                native("notes.enqueue", text="保留原图")
                result = await call("read_image", path="small.gif")
                self.assertIn("image", [block["type"] for block in result["content"][:-1]])
                image_note, = json.loads(result["content"][-1]["text"])["_owner_messages"]
                self.assertEqual((image_note["text"], image_note["from"]), ("保留原图", "owner"))

                tools = {tool["name"]: tool for tool in (await request("tools/list"))["tools"]}
                for name, args in [("write_file", dict(path="stop.txt", content="no")),
                                   ("run_command", dict(command="echo no > stop.txt"))]:
                    native("notes.enqueue", text="补充")
                    native("notes.enqueue", text="换方向", cid=cid, mode="steer")
                    data = (await call(name, **args))["structuredContent"]
                    self.assertTrue(data["interrupted_by_owner"])
                    self.assertEqual([n["mode"] for n in data["_owner_messages"]], ["note", "steer"])
                    jsonschema.validate(data, tools[name]["outputSchema"])
                self.assertFalse((project / "stop.txt").exists())
                self.assertEqual(native("dashboard.get")["pendingCount"], 0)

                # A steer arriving after submission must also stop the approval worker.
                receipt = (await call("write_file", path="later.txt", content="no"))["structuredContent"]
                native("notes.enqueue", text="先停一下", mode="steer")
                native("approvals.decide", id=receipt["id"], decision="allow_once")
                async with asyncio.timeout(5):
                    while not any(item["status"] == "interrupted" and item["action"] == "write_file"
                                  and item["approvalId"] == receipt["id"] for item in native("activity.list", cursor=None)["items"]):
                        await asyncio.sleep(0.05)
                data = (await call("approval_status", id=receipt["id"]))["structuredContent"]
                self.assertTrue(data["interrupted_by_owner"])
                self.assertEqual(data["_owner_messages"][0]["text"], "先停一下")
                self.assertFalse((project / "later.txt").exists())

        asyncio.run(exercise())


if __name__ == "__main__":
    unittest.main()
