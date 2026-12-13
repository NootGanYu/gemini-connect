"""Tool execution summaries and per-resolution worktree freshness."""
import asyncio
import json
from pathlib import Path
import sqlite3
import subprocess
import threading
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from gemini_connect import native_host, project_edit, project_registry
from gemini_connect.control_store import KEYS, Store
from gemini_connect.permission_engine import Permissions, ProtectedMCP
from gemini_connect.permission_scope import Resolver
from gemini_connect.plugins import PluginContext


class Owner:
    issuer = "https://demo.example.invalid"

    def connections(self):
        return {"fixture-connection": "demo"}


class ToolSummaryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.bridge = root / "bridge"
        self.bridge.mkdir()
        project = root / "project"
        project.mkdir()
        self.file = project / "sample.txt"
        self.file.write_text("original")
        registry = {"default": "demo", "projects": {
            "demo": {"root": str(project), "tasks": {}, "instructions": []},
        }}
        config = self.bridge / "projects.json"
        config.write_text(json.dumps(registry))
        self.projects = project_registry.Projects(config, root, self.bridge)
        self.auth = Owner()
        self.cid = next(iter(self.auth.connections()))
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.mcp = ProtectedMCP("Call summary fixture")

        @self.mcp.tool()
        async def read_file(path: str, fail: bool = False) -> dict:
            self.started.set()
            await self.release.wait()
            if fail:
                raise ValueError("fixture failure")
            return {"content": Path(path).read_text()}

        @self.mcp.tool()
        async def write_file(path: str, content: str, encoding: str = "utf8",
                             overwrite: bool = True) -> dict:
            self.started.set()
            await self.release.wait()
            Path(path).write_text(content)
            return {"written": len(content)}

        self.engine = Permissions(
            self.mcp, self.projects, self.auth, self.bridge / "control.sqlite3",
            PluginContext(self.mcp, self.projects, self.bridge, self.auth),
        )
        self.policy = dict.fromkeys(KEYS, "deny")
        self.policy.update(connectionId=self.cid, read="allow", write="ask", tasks={}, plugins={})
        self.engine.store.save("demo", self.policy, 0, registry["projects"], set())

    def dashboard(self):
        with patch.object(native_host, "state_dir", return_value=self.bridge), patch.object(
            native_host, "health", return_value=(self.auth.issuer, {}),
        ):
            result = native_host.dispatch({"v": 1, "op": "dashboard.get"})
        self.assertTrue(result["ok"], result)
        return result["data"]

    def assert_finished(self, call, status):
        state = self.dashboard()
        self.assertEqual(state["activeCalls"], [])
        summary = state["lastToolCall"]
        self.assertEqual(summary["id"], call["id"])
        self.assertEqual(summary["action"], call["action"])
        self.assertEqual(summary["projectId"], call["projectId"])
        self.assertEqual(summary["status"], status)
        self.assertNotIn("sessionPath", summary)
        self.assertGreaterEqual(summary["createdAt"], call["startedAt"])

    async def test_pending_and_store_actions_do_not_replace_summary(self):
        self.assertIsNone(self.dashboard()["lastToolCall"])
        queued = await self.engine.call(self.cid, "write_file", {
            "path": str(self.file), "content": "updated",
        })
        aid = queued.structuredContent["id"]
        self.assertEqual(
            (await self.engine.call(self.cid, "approval_status", {"id": aid}))["status"], "pending",
        )
        self.assertEqual(self.dashboard()["pendingCount"], 1)
        self.assertEqual(self.dashboard()["activeCalls"], [])
        self.assertIsNone(self.dashboard()["lastToolCall"])
        self.engine.store.decide(aid, "allow_once", instance=self.auth.issuer)
        with self.engine.store.tx() as db:
            row = db.execute("SELECT * FROM approvals WHERE id=?", (aid,)).fetchone()
        task = asyncio.create_task(self.engine.run_approved(row))
        await asyncio.wait_for(self.started.wait(), 2)
        active, = self.dashboard()["activeCalls"]
        self.assertEqual(active["action"], "write_file")
        self.assertNotIn("sessionPath", active)
        self.assertEqual(self.file.read_text(), "original")
        self.release.set()
        await task
        self.assert_finished(active, "succeeded")
        self.assertNotIn("sessionPath", self.dashboard()["lastToolCall"])
        self.assertEqual(self.file.read_text(), "updated")

        last = self.dashboard()["lastToolCall"]
        await self.engine.call(self.cid, "approval_status", {"id": aid})
        self.engine.store.save("demo", self.policy, 1, self.projects.config["projects"], set())
        self.policy["read"] = "deny"
        self.engine.store.save("demo", self.policy, 2, self.projects.config["projects"], set())
        with self.assertRaises(PermissionError):
            await self.engine.call(self.cid, "read_file", {"path": str(self.file)})
        self.assertEqual(self.dashboard()["lastToolCall"], last)

    async def test_failure_and_cancellation_remove_active_entries(self):
        first = asyncio.create_task(self.engine.call(self.cid, "read_file", {
            "path": str(self.file), "fail": True,
        }))
        await asyncio.wait_for(self.started.wait(), 2)
        failed, = self.dashboard()["activeCalls"]
        self.release.set()
        with self.assertRaisesRegex(Exception, "fixture failure"):
            await first
        self.assert_finished(failed, "failed")

        self.started.clear()
        self.release.clear()
        second = asyncio.create_task(self.engine.call(self.cid, "read_file", {"path": str(self.file)}))
        await asyncio.wait_for(self.started.wait(), 2)
        pending, = self.dashboard()["activeCalls"]
        self.assertNotEqual(failed["id"], pending["id"])
        second.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await second
        self.assert_finished(pending, "interrupted")

    def test_legacy_call_tables_with_or_without_chat_path_keep_summaries(self):
        for name, schema, values in (
            (
                "legacy_without_chat_path.sqlite3",
                """
                    CREATE TABLE active_tool_calls(
                        instance TEXT NOT NULL, id TEXT NOT NULL, project TEXT NOT NULL,
                        action TEXT NOT NULL, started REAL NOT NULL, summary TEXT, PRIMARY KEY(instance,id));
                    CREATE TABLE last_tool_calls(
                        instance TEXT PRIMARY KEY, id TEXT NOT NULL, project TEXT NOT NULL,
                        action TEXT NOT NULL, status TEXT NOT NULL, finished REAL NOT NULL, summary TEXT);
                """,
                """
                    INSERT INTO active_tool_calls VALUES ('test','running','demo','read_file',1,'a.txt');
                    INSERT INTO last_tool_calls VALUES ('test','done','demo','write_file','succeeded',1,'b.txt');
                """,
            ),
            (
                "legacy_with_chat_path.sqlite3",
                """
                    CREATE TABLE active_tool_calls(
                        instance TEXT NOT NULL, id TEXT NOT NULL, project TEXT NOT NULL,
                        action TEXT NOT NULL, started REAL NOT NULL, summary TEXT, chat_path TEXT, PRIMARY KEY(instance,id));
                    CREATE TABLE last_tool_calls(
                        instance TEXT PRIMARY KEY, id TEXT NOT NULL, project TEXT NOT NULL,
                        action TEXT NOT NULL, status TEXT NOT NULL, finished REAL NOT NULL, summary TEXT, chat_path TEXT);
                """,
                """
                    INSERT INTO active_tool_calls VALUES ('test','running','demo','read_file',1,'a.txt','/app/old');
                    INSERT INTO last_tool_calls VALUES ('test','done','demo','write_file','succeeded',1,'b.txt','/app/old');
                """,
            ),
        ):
            with self.subTest(db=name):
                path = self.bridge / name
                db = sqlite3.connect(path)
                try:
                    db.executescript(schema + values)
                finally:
                    db.close()
                store = Store(path)
                state = store.dashboard("test")
                active, = state["activeCalls"]
                self.assertEqual(active["summary"], "a.txt")
                self.assertEqual(state["lastToolCall"]["summary"], "b.txt")
                self.assertNotIn("sessionPath", active)
                self.assertNotIn("sessionPath", state["lastToolCall"])
                store.finish_tool_call("test", active["id"], "succeeded")
                self.assertNotIn("sessionPath", store.dashboard("test")["lastToolCall"])

    async def test_slow_batch_read_keeps_dashboard_responsive(self):
        project_edit.add_edit_tools(self.mcp, self.projects)
        started = threading.Event()
        release = threading.Event()
        lines_at = project_edit.lines_at

        def slow_read(path, start, count):
            if path == self.file:
                started.set()
                if not release.wait(3):
                    raise RuntimeError("The event loop did not release the reader")
            return lines_at(path, start, count)

        with patch.object(project_edit, "lines_at", side_effect=slow_read):
            read = asyncio.create_task(self.engine.call(self.cid, "read_project_files", {
                "files": [{"path": "sample.txt"}, {"path": "missing.txt"}],
            }))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 2))
                self.assertFalse(read.done())
                call, = self.dashboard()["activeCalls"]
                self.assertEqual(call["action"], "read_project_files")
            finally:
                release.set()
                result = await read

        entries = (result.structuredContent or json.loads(result.content[0].text))["results"]
        self.assertEqual([item["requested_path"] for item in entries], ["sample.txt", "missing.txt"])
        self.assertEqual(entries[0]["text"], "original")
        self.assertFalse(entries[1]["ok"])
        self.assert_finished(call, "succeeded")

    def test_startup_discards_stale_calls_for_its_instance(self):
        store = self.engine.store
        with store.tx() as db:
            store.start_tool_call(db, self.auth.issuer, "demo", "read_file")
            store.start_tool_call(db, "other", "demo", "search_files")
        self.assertEqual(len(self.dashboard()["activeCalls"]), 1)
        store.register_catalog(self.auth.issuer, self.projects.config, self.auth.connections())
        self.assertEqual(self.dashboard()["activeCalls"], [])
        self.assertEqual(len(store.dashboard("other")["activeCalls"]), 1)


class WorktreeResolutionTests(unittest.TestCase):
    def test_batch_checks_each_repository_once_and_reloads_removed_worktree(self):
        with TemporaryDirectory() as name:
            root = Path(name)
            bridge = root / "bridge"
            bridge.mkdir()
            registered = {}
            for i in range(8):
                repo = root / f"project{i}"
                subprocess.run(["git", "init", "-q", repo], check=True)
                registered[f"p{i}"] = {"root": str(repo), "tasks": {}, "instructions": []}
            main = root / "project0"
            subprocess.run([
                "git", "-C", main, "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                "commit", "--allow-empty", "-qm", "fixture",
            ], check=True)
            linked = root / "linked"
            subprocess.run(["git", "-C", main, "worktree", "add", "--detach", "-q", linked], check=True)
            config = bridge / "projects.json"
            config.write_text(json.dumps({"default": "p0", "projects": registered}))
            resolver = Resolver(project_registry.Projects(config, root, bridge), None, {})
            args = {"worktree": str(linked), "files": [{"path": f"item{i}.txt"} for i in range(12)]}
            with patch.object(project_registry, "git", wraps=project_registry.git) as git:
                scope = resolver.resolve("fixture", "read_project_files", args)
                self.assertEqual(scope.project, "p0")
                self.assertEqual(len(scope.targets), 12)
                # One listing per repo plus one identity check each for the
                # registered root and its linked checkout, independent of batch size.
                self.assertEqual([c.args[1] for c in git.call_args_list].count("worktree"), 8)
                self.assertCountEqual([c.args[0] for c in git.call_args_list if c.args[1] == "rev-parse"],
                                      [main.resolve(), linked.resolve()])
                self.assertEqual(git.call_count, 10)
                subprocess.run(["git", "-C", main, "worktree", "remove", linked], check=True)
                with self.assertRaisesRegex(ValueError, "linked worktree"):
                    resolver.resolve("fixture", "read_project_files", args)
                self.assertEqual(git.call_count, 11)


if __name__ == "__main__":
    unittest.main()
