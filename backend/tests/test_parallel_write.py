"""Phase-two isolated parallel writing. Local synthetic Git repositories only."""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gemini_connect import parallel_write
from gemini_connect.command_runtime import register_commands
from gemini_connect.connector_store import project_connection_id, project_for_connection_id
from gemini_connect.control_store import Store
from gemini_connect.delegation import DelegationBus, DelegationError, add_delegation_tools
from gemini_connect.files import add_file_tools
from gemini_connect.git_tools import add_git_tools
from gemini_connect.permission_engine import Permissions, ProtectedMCP
from gemini_connect.permission_scope import bound_project, expand_permission_preset
from gemini_connect.plugins import PluginContext
from gemini_connect.project_edit import add_edit_tools
from gemini_connect.project_registry import Projects
from gemini_connect.project_trash import add_trash
from gemini_connect.settings import write_json

CID = project_connection_id("demo")


class Owner:
    issuer = "https://parallel-write.invalid"

    def connections(self):
        return {CID: "Project"}


class ParallelWriteTests(unittest.IsolatedAsyncioTestCase):
    """Two write tasks share one committed base but never share a worktree."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.state = self.root / "state"
        self.state.mkdir()
        self.project = self.root / "demo"
        (self.project / "src").mkdir(parents=True)
        (self.project / "tests").mkdir()
        (self.project / "src" / "app.py").write_text("base app\n", encoding="utf-8")
        (self.project / "src" / "delete.txt").write_text("delete me\n", encoding="utf-8")
        (self.project / "src" / "old.txt").write_text("rename me\n", encoding="utf-8")
        (self.project / "tests" / "existing.txt").write_text("existing\n", encoding="utf-8")
        self.git("init", "-q")
        self.git("add", ".")
        self.git("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-qm", "base")
        self.base_head = self.git("rev-parse", "HEAD").strip()
        # The source checkout is deliberately dirty before any group exists.
        (self.project / "src" / "app.py").write_text("source dirty edit\n", encoding="utf-8")
        (self.project / "scratch.txt").write_text("source untracked\n", encoding="utf-8")
        self.initial_status = self.current_status()

        config = self.state / "projects.json"
        write_json(config, dict(default="demo", projects={
            "demo": dict(root=str(self.project), tasks={}, instructions=[]),
        }))
        registry = Projects(config, self.root, self.state)
        mcp = ProtectedMCP("Parallel write probe")
        add_file_tools(mcp, self.root, self.state, projects=registry)
        add_edit_tools(mcp, registry)
        add_trash(mcp, registry)
        add_git_tools(mcp, self.root, self.state, registry)
        auth = Owner()
        self.plugins = PluginContext(mcp, registry, self.state, auth)
        register_commands(self.plugins)
        self.plugins.capabilities["command"] = True
        self.engine = Permissions(
            mcp, registry, auth, self.state / "control.sqlite3",
            self.plugins, approval_wait=0,
        )
        self.store = self.engine.store
        self.bus = DelegationBus(self.store, self.state, registry)
        add_delegation_tools(mcp, self.bus, registry)
        self.grant("full_trust")
        self.group_number = 0

    def git(self, *args, cwd=None):
        return subprocess.run(
            ["git", "-C", str(cwd or self.project), *args],
            check=True, capture_output=True, text=True,
        ).stdout

    def current_status(self):
        return self.git("status", "--porcelain=v1", "--untracked-files=all")

    def grant(self, preset="full_trust"):
        policy = expand_permission_preset(preset, connection_id=CID, commands=False)
        with self.store.tx() as db:
            revision, _ = self.store.policy(db, CID, "demo")
        self.store.save("demo", policy, revision, self.engine.projects.config["projects"], set())

    async def call(self, name, **args):
        token = bound_project.set(project_for_connection_id(CID))
        try:
            result = await self.engine.call(CID, name, args)
        finally:
            bound_project.reset(token)
        self.assertFalse(result.isError, result)
        if result.structuredContent is not None:
            return result.structuredContent
        return json.loads(result.content[0].text)

    async def fails(self, name, message=None, **args):
        with self.assertRaises(PermissionError) as raised:
            await self.call(name, **args)
        if message is not None:
            self.assertEqual(str(raised.exception), message)
        return raised.exception

    def enqueue_pair(self, scopes, *, width=2, group=None):
        self.group_number += 1
        group = group or f"write-group-{self.group_number}"
        items = []
        for index, scope in enumerate(scopes):
            key = os.urandom(12).hex()
            task = self.bus.enqueue(
                "demo", f"write task {index}", expected_cid=CID, group=group, width=width,
                claim_key=key, worktree=self.project, allow_write=scope,
            )
            items.append(dict(task_id=task["task_id"], claim_key=key, project="demo", task=task))
        return group, items

    async def claim(self, item):
        grant = await self.call("get_pending_task", **{k: item[k] for k in ("task_id", "claim_key", "project")})
        return {
            "task_id": grant["task_id"], "lease_token": grant["lease_token"],
            "worktree": grant["worktree"], "allow_write": grant["allow_write"],
            "project": grant["project"],
        }

    async def report(self, auth, summary="done", changed_files=None):
        credentials = {key: value for key, value in auth.items() if key != "project"}
        return await self.call(
            "report_task_done", project="demo", status="completed", summary=summary,
            changed_files=changed_files or [], **credentials,
        )

    def approval_status(self, approval_id):
        result = self.engine.status(CID, approval_id)
        return result.structuredContent if hasattr(result, "structuredContent") else result

    async def test_two_write_worktrees_are_isolated_and_source_is_untouched(self):
        before_head = self.git("rev-parse", "HEAD").strip()
        before_branch = self.git("branch", "--show-current").strip()
        before_index = (self.project / ".git" / "index").read_bytes()
        before_dirty = (self.project / "src" / "app.py").read_text()
        before_untracked = (self.project / "scratch.txt").read_text()
        group, items = self.enqueue_pair([["src/a.txt"], ["src/b.txt"]])
        first, second = items
        self.assertNotEqual(first["task"]["worktree"], second["task"]["worktree"])
        for item in items:
            worktree = Path(item["task"]["worktree"])
            self.assertFalse(worktree.is_relative_to(self.project))
            self.assertTrue(worktree.is_dir())
        grants = [await self.claim(item) for item in items]
        self.assertNotEqual(grants[0]["worktree"], grants[1]["worktree"])
        await asyncio.gather(
            self.call("write_file", path="src/a.txt", content="one", **grants[0]),
            self.call("write_file", path="src/b.txt", content="two", **grants[1]),
        )
        self.assertEqual((Path(grants[0]["worktree"]) / "src/a.txt").read_text(), "one")
        self.assertEqual((Path(grants[1]["worktree"]) / "src/b.txt").read_text(), "two")
        self.assertFalse((Path(grants[0]["worktree"]) / "src/b.txt").exists())
        self.assertFalse((Path(grants[1]["worktree"]) / "src/a.txt").exists())
        self.assertFalse((self.project / "src" / "a.txt").exists())
        self.assertFalse((self.project / "src" / "b.txt").exists())
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), before_head)
        self.assertEqual(self.git("branch", "--show-current").strip(), before_branch)
        self.assertEqual((self.project / ".git" / "index").read_bytes(), before_index)
        self.assertEqual((self.project / "src" / "app.py").read_text(), before_dirty)
        self.assertEqual((self.project / "scratch.txt").read_text(), before_untracked)
        self.assertEqual(self.current_status(), self.initial_status)
        # The declared scope is enforced for each task and across tasks.
        await self.fails("write_file", message="Write target is outside the task's allow_write scope.",
                         path="tests/elsewhere.txt", content="x", **grants[0])
        await self.fails("write_file", message="Write target is outside the task's allow_write scope.",
                         path="src/b.txt", content="x", **grants[0])
        await self.fails("write_file", message="Write path is outside the task worktree.",
                         path=str(Path(grants[1]["worktree"]) / "src/a.txt"),
                         content="x", **grants[0])
        denied_tools = {
            "run_command": dict(command="touch denied-run-command", project="demo"),
            "git_exec": dict(repo_path=grants[0]["worktree"], subcommand="add", args=["-A"]),
            "delete_file": dict(path="src/app.py", mode="preview", project="demo"),
            "move_file": dict(source="src/a.txt", destination="src/z.txt"),
            "create_directory": dict(path="src/created"),
        }
        handler_calls = []

        async def denied_handler(*args, **kwargs):
            handler_calls.append((args, kwargs))
            raise AssertionError("A tool handler ran despite the parallel route denial.")

        for name, payload in denied_tools.items():
            with self.subTest(tool=name):
                self.assertIsNotNone(self.engine.mcp._tool_manager.get_tool(name), name)
                with patch.object(self.engine, "_invoke_tool", new=denied_handler):
                    await self.fails(
                        name, message="Tool unavailable to parallel readers.",
                        task_id=grants[0]["task_id"], lease_token=grants[0]["lease_token"],
                        **payload,
                    )
        self.assertEqual(handler_calls, [])
        first_worktree = Path(grants[0]["worktree"])
        self.assertFalse((first_worktree / "src" / "created").exists())
        self.assertFalse((first_worktree / "src" / "z.txt").exists())
        self.assertTrue((first_worktree / "src" / "a.txt").exists())
        self.assertTrue((first_worktree / "src" / "app.py").exists())
        await self.report(grants[0])
        await self.report(grants[1])
        diff = parallel_write.task_diff(self.bus, first["task_id"])
        self.assertTrue(diff["ok"], diff)
        self.assertEqual(diff["base_head"], self.base_head)

    async def test_preflight_rejects_ambiguous_unsafe_and_overlapping_scopes(self):
        bad_scopes = [
            [],
            ["/tmp/absolute"],
            ["../escape"],
            ["src", "src/a.txt"],
            ["src/a.txt", "src/./a.txt"],
            ["src\\a.txt"],
            ["src/.git/config"],
            ["src/A.txt", "src/a.txt"],
        ]
        for index, scope in enumerate(bad_scopes):
            with self.subTest(scope=scope):
                with self.assertRaises(DelegationError) as raised:
                    self.bus.enqueue(
                        "demo", f"bad {index}", expected_cid=CID, group=f"bad-{index}", width=2,
                        claim_key=os.urandom(12).hex(), worktree=self.project, allow_write=scope,
                    )
                self.assertIn(raised.exception.reason, ("invalid_write_scope", "write_scope_overlap"))
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_text("outside")
        (self.project / "src" / "link-out").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(DelegationError) as raised:
            self.bus.enqueue(
                "demo", "link", expected_cid=CID, group="bad-link", width=2,
                claim_key=os.urandom(12).hex(), worktree=self.project, allow_write=["src/link-out"],
            )
        self.assertEqual(raised.exception.reason, "invalid_write_scope")
        with self.assertRaises(DelegationError):
            self.bus.enqueue(
                "demo", "link dir", expected_cid=CID, group="bad-link-dir", width=2,
                claim_key=os.urandom(12).hex(), worktree=self.project, allow_write=["src"],
            )
        (self.project / "src" / "link-out").unlink()
        hard = self.project / "src" / "hard.txt"
        hard.write_text("hard\n")
        os.link(hard, self.project / "src" / "hard-alias.txt")
        with self.assertRaises(DelegationError) as raised:
            self.bus.enqueue(
                "demo", "hardlink", expected_cid=CID, group="bad-hardlink", width=2,
                claim_key=os.urandom(12).hex(), worktree=self.project, allow_write=["src/hard.txt"],
            )
        self.assertEqual(raised.exception.reason, "invalid_write_scope")
        hard.unlink()
        (self.project / "src" / "hard-alias.txt").unlink()
        key = os.urandom(12).hex()
        self.bus.enqueue(
            "demo", "first", expected_cid=CID, group="overlap-group", width=2,
            claim_key=key, worktree=self.project, allow_write=["src/a.txt"],
        )
        with self.assertRaises(DelegationError) as raised:
            self.bus.enqueue(
                "demo", "overlap", expected_cid=CID, group="overlap-group", width=2,
                claim_key=os.urandom(12).hex(), worktree=self.project, allow_write=["src/a.txt"],
            )
        self.assertEqual(raised.exception.reason, "write_scope_overlap")

    async def test_interleaved_writes_and_lease_fence(self):
        group, items = self.enqueue_pair([["src/a.txt"], ["src/b.txt"]])
        first, second = await asyncio.gather(*(self.claim(item) for item in items))
        await asyncio.gather(
            self.call("write_file", path="src/a.txt", content="a1", **first),
            self.call("write_file", path="src/b.txt", content="b1", **second),
        )
        # An expired lease fences further writes but not the sibling.
        with self.store.tx() as db:
            db.execute("UPDATE delegation_tasks SET lease_expires_at=0 WHERE task_id=?", (first["task_id"],))
        await self.fails("write_file", message="Invalid or expired task lease.",
                         path="src/a.txt", content="a2", overwrite=True, **first)
        await self.call("write_file", path="src/b.txt", content="b2", overwrite=True, **second)
        self.assertEqual((Path(first["worktree"]) / "src/a.txt").read_text(), "a1")
        self.assertEqual((Path(second["worktree"]) / "src/b.txt").read_text(), "b2")

    async def test_write_revalidation_failure_clears_active_call(self):
        _, items = self.enqueue_pair([["src/a.txt"], ["src/b.txt"]])
        first = await self.claim(items[0])
        with patch.object(self.bus, "verify_parallel_write", side_effect=PermissionError("stale")):
            await self.fails("write_file", message="stale", path="src/a.txt", content="one", **first)
        self.assertFalse(self.bus.has_active_tool_call("demo", CID))
        self.assertFalse((Path(first["worktree"]) / "src/a.txt").exists())

    async def test_approval_is_stale_when_scope_or_worktree_changes(self):
        self.grant("standard")
        group, items = self.enqueue_pair([["src/a.txt"], ["src/b.txt"]])
        first = await self.claim(items[0])
        pending = await self.call("write_file", path="src/a.txt", content="approved", **first)
        self.assertEqual(pending["status"], "pending")
        with self.store.tx() as db:
            db.execute("UPDATE delegation_tasks SET allow_write=? WHERE task_id=?",
                       (parallel_write.scope_to_json(("src/other.txt",)), first["task_id"]))
        self.store.decide(pending["id"], "allow_once", instance=Owner.issuer)
        with self.store.tx() as db:
            row = db.execute("SELECT * FROM approvals WHERE id=?", (pending["id"],)).fetchone()
        await self.engine.run_approved(row)
        self.assertEqual(self.approval_status(pending["id"])["status"], "stale")
        self.assertFalse((Path(first["worktree"]) / "src/a.txt").exists())

        second = await self.claim(items[1])
        pending = await self.call("write_file", path="src/b.txt", content="approved", **second)
        self.assertEqual(pending["status"], "pending")
        with self.store.tx() as db:
            db.execute("UPDATE delegation_tasks SET checkout_binding=? WHERE task_id=?",
                       (json.dumps(self.bus.projects.checkout_identity(
                           "demo", items[0]["task"]["worktree"])), second["task_id"]))
        self.store.decide(pending["id"], "allow_once", instance=Owner.issuer)
        with self.store.tx() as db:
            row = db.execute("SELECT * FROM approvals WHERE id=?", (pending["id"],)).fetchone()
        await self.engine.run_approved(row)
        self.assertEqual(self.approval_status(pending["id"])["status"], "stale")
        self.assertFalse((Path(second["worktree"]) / "src/b.txt").exists())

    async def test_git_diff_reports_added_deleted_renamed_and_untracked(self):
        group, items = self.enqueue_pair([["src"], ["tests"]])
        first = await self.claim(items[0])
        worktree = Path(first["worktree"])
        (worktree / "src" / "app.py").write_text("staged app\n")
        self.git("add", "src/app.py", cwd=worktree)
        (worktree / "src" / "app.py").write_text("unstaged app\n")
        (worktree / "src" / "added.txt").write_text("added\n")
        self.git("add", "src/added.txt", cwd=worktree)
        (worktree / "src" / "untracked.txt").write_text("untracked\n")
        (worktree / "src" / "delete.txt").unlink()
        self.git("mv", "src/old.txt", "src/renamed.txt", cwd=worktree)
        diff = parallel_write.task_diff(self.bus, first["task_id"])
        self.assertTrue(diff["ok"], diff)
        by_path = {item["path"]: item for item in diff["files"]}
        self.assertEqual(by_path["src/added.txt"]["status"], "added")
        self.assertEqual(by_path["src/delete.txt"]["status"], "deleted")
        self.assertEqual(by_path["src/renamed.txt"]["status"], "renamed")
        self.assertEqual(by_path["src/renamed.txt"]["old_path"], "src/old.txt")
        self.assertEqual(by_path["src/untracked.txt"]["status"], "untracked")
        self.assertIn("src/app.py", diff["staged"])
        self.assertIn("src/app.py", diff["unstaged"])
        self.assertIn("src/untracked.txt", diff["untracked"])
        (worktree / "outside.txt").write_text("outside\n")
        violation = parallel_write.task_diff(self.bus, first["task_id"])
        self.assertFalse(violation["ok"])
        self.assertEqual(violation["reason"], "scope_violation")
        self.assertEqual([item["path"] for item in violation["violations"]], ["outside.txt"])

    async def test_integration_merges_both_tasks_and_runs_combined_tests(self):
        group, items = self.enqueue_pair([["src/feature.txt"], ["tests/test_feature.txt"]])
        first, second = await asyncio.gather(*(self.claim(item) for item in items))
        await self.call("write_file", path="src/feature.txt", content="feature one\n", **first)
        await self.call("write_file", path="tests/test_feature.txt", content="feature two\n", **second)
        await self.report(first, changed_files=["src/feature.txt"])
        await self.report(second, changed_files=["tests/test_feature.txt"])
        test = [sys.executable, "-c",
                "from pathlib import Path\n"
                "assert Path('src/feature.txt').read_text().strip() == 'feature one'\n"
                "assert Path('tests/test_feature.txt').read_text().strip() == 'feature two'"]
        result = self.bus.integrate_parallel_write(group, tests=[test])
        self.assertTrue(result["ok"], result)
        integration = result["integration"]
        self.assertTrue(integration["commit"])
        self.assertTrue(integration["tree"])
        self.assertEqual(integration["tests"][0]["passed"], True)
        worktree = Path(integration["worktree"])
        self.assertFalse(worktree.is_relative_to(self.project))
        self.assertEqual(self.git("show", f"{integration['commit']}:src/feature.txt", cwd=worktree),
                         "feature one\n")
        self.assertEqual(self.git("show", f"{integration['commit']}:tests/test_feature.txt", cwd=worktree),
                         "feature two\n")
        self.assertEqual(self.git("rev-parse", f"{integration['commit']}^", cwd=worktree).strip(),
                         self.base_head)
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), self.base_head)
        self.assertEqual((self.project / "src" / "app.py").read_text(), "source dirty edit\n")
        self.assertEqual((self.project / "scratch.txt").read_text(), "source untracked\n")
        self.assertFalse((self.project / "src" / "feature.txt").exists())
        self.assertTrue(Path(first["worktree"]).is_dir())
        self.assertTrue(Path(second["worktree"]).is_dir())

    async def test_integration_stops_on_failed_tests_and_keeps_evidence(self):
        group, items = self.enqueue_pair([["src/feature.txt"], ["tests/test_feature.txt"]])
        first, second = await asyncio.gather(*(self.claim(item) for item in items))
        await self.call("write_file", path="src/feature.txt", content="one\n", **first)
        await self.call("write_file", path="tests/test_feature.txt", content="two\n", **second)
        await self.report(first, changed_files=["src/feature.txt"])
        await self.report(second, changed_files=["tests/test_feature.txt"])
        result = self.bus.integrate_parallel_write(group, tests=[[sys.executable, "-c", "raise SystemExit(7)"]])
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "tests_failed")
        integration = result["integration"]
        self.assertIsNone(integration["commit"])
        self.assertEqual(integration["tests"][0]["exit_code"], 7)
        worktree = Path(integration["worktree"])
        self.assertTrue(worktree.is_dir())
        self.assertEqual((worktree / "src" / "feature.txt").read_text(), "one\n")
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), self.base_head)
        self.assertTrue(Path(first["worktree"]).is_dir())
        self.assertTrue(Path(second["worktree"]).is_dir())

    async def test_integration_stops_on_baseline_drift(self):
        group, items = self.enqueue_pair([["src/feature.txt"], ["tests/test_feature.txt"]])
        first, second = await asyncio.gather(*(self.claim(item) for item in items))
        await self.call("write_file", path="src/feature.txt", content="one\n", **first)
        await self.call("write_file", path="tests/test_feature.txt", content="two\n", **second)
        await self.report(first, changed_files=["src/feature.txt"])
        await self.report(second, changed_files=["tests/test_feature.txt"])
        (self.project / "drift.txt").write_text("drift\n")
        self.git("add", "drift.txt")
        self.git("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-qm", "source moved")
        drifted_head = self.git("rev-parse", "HEAD").strip()
        result = self.bus.integrate_parallel_write(group, tests=[[sys.executable, "-c", "pass"]])
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "baseline_drift")
        self.assertIsNone(result["integration"])
        self.assertEqual(result["base_head"], self.base_head)
        self.assertEqual(result["baseline_head"], drifted_head)
        self.assertTrue(Path(first["worktree"]).is_dir())
        self.assertTrue(Path(second["worktree"]).is_dir())

    async def test_integration_conflict_preserves_both_task_worktrees(self):
        group, items = self.enqueue_pair([["src/a.txt"], ["src/b.txt"]])
        first = await self.claim(items[0])
        second = await self.claim(items[1])
        # Simulate a corrupted/over-broad declaration so Git itself must detect
        # the conflict; normal preflight rejects overlapping declarations.
        with self.store.tx() as db:
            db.execute("UPDATE delegation_tasks SET allow_write=? WHERE task_id IN (?,?)",
                       (parallel_write.scope_to_json((".",)), first["task_id"], second["task_id"]))
        (Path(first["worktree"]) / "src" / "app.py").write_text("first version\n")
        (Path(second["worktree"]) / "src" / "app.py").write_text("second version\n")
        await self.report(first, changed_files=["src/app.py"])
        await self.report(second, changed_files=["src/app.py"])
        result = self.bus.integrate_parallel_write(group, tests=[[sys.executable, "-c", "pass"]])
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "merge_conflict")
        integration = result["integration"]
        self.assertIsNone(integration["commit"])
        self.assertEqual(integration["status"], "conflict")
        self.assertTrue(Path(integration["worktree"]).is_dir())
        self.assertTrue(Path(first["worktree"]).is_dir())
        self.assertTrue(Path(second["worktree"]).is_dir())
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), self.base_head)

    async def test_integration_rejects_mismatched_changed_files_report(self):
        scenarios = {
            "empty": (["src/a.txt"], {"src/a.txt": "a\n"}, []),
            "omitted": (
                ["src/a.txt", "src/b.txt"],
                {"src/a.txt": "a\n", "src/b.txt": "b\n"},
                ["src/a.txt"],
            ),
            "extra": (
                ["src/a.txt", "src/b.txt"],
                {"src/a.txt": "a\n"},
                ["src/a.txt", "src/b.txt"],
            ),
            "wrong_path": (
                ["src/a.txt", "src/b.txt"],
                {"src/a.txt": "a\n"},
                ["src/b.txt"],
            ),
        }
        before_head = self.git("rev-parse", "HEAD").strip()
        for label, (scope, files, reported) in scenarios.items():
            with self.subTest(scenario=label):
                group, items = self.enqueue_pair([scope, ["tests/second.txt"]])
                first, second = await asyncio.gather(*(self.claim(item) for item in items))
                worktree = Path(first["worktree"])
                for name, content in files.items():
                    target = worktree / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(content, encoding="utf-8")
                await self.report(first, changed_files=reported)
                await self.report(second, changed_files=[])
                result = self.bus.integrate_parallel_write(group)
                self.assertFalse(result["ok"], result)
                self.assertEqual(result["reason"], "report_mismatch", result)
                self.assertIsNone(result["integration"])
                self.assertIsNone(result["commit"])
                self.assertTrue(worktree.is_dir())
                self.assertTrue(Path(second["worktree"]).is_dir())
                for name, content in files.items():
                    self.assertEqual((worktree / name).read_text(encoding="utf-8"), content)
                self.assertEqual(self.git("rev-parse", "HEAD").strip(), before_head)
                self.assertEqual(self.current_status(), self.initial_status)
                mismatch = result["report_mismatch"][0]
                self.assertEqual(mismatch["task_id"], first["task_id"])

    async def test_integration_matches_normalized_report_with_rename_delete_and_untracked(self):
        group, items = self.enqueue_pair([["src"], ["tests/second.txt"]])
        first, second = await asyncio.gather(*(self.claim(item) for item in items))
        worktree = Path(first["worktree"])
        (Path(second["worktree"]) / "tests" / "second.txt").write_text("second\n", encoding="utf-8")
        (worktree / "src" / "app.py").write_text("changed\n", encoding="utf-8")
        (worktree / "src" / "added.txt").write_text("added\n", encoding="utf-8")
        self.git("add", "src/added.txt", cwd=worktree)
        (worktree / "src" / "untracked.txt").write_text("untracked\n", encoding="utf-8")
        (worktree / "src" / "delete.txt").unlink()
        self.git("mv", "src/old.txt", "src/renamed.txt", cwd=worktree)
        await self.report(first, changed_files=[
            "./src/app.py",
            "src//added.txt",
            "src/untracked.txt",
            "src/delete.txt",
            "src/old.txt",
            "src/renamed.txt",
        ])
        await self.report(second, changed_files=["tests/second.txt"])
        diff = parallel_write.task_diff(self.bus, first["task_id"])
        self.assertTrue(diff["ok"], diff)
        by_path = {item["path"]: item for item in diff["files"]}
        self.assertEqual(by_path["src/renamed.txt"]["old_path"], "src/old.txt")
        self.assertEqual(by_path["src/delete.txt"]["status"], "deleted")
        self.assertEqual(by_path["src/untracked.txt"]["status"], "untracked")
        result = self.bus.integrate_parallel_write(group)
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["commit"])
        self.assertTrue(result["tree"])
        integration_worktree = Path(result["integration"]["worktree"])
        self.assertEqual(
            self.git("show", f"{result['commit']}:src/renamed.txt", cwd=integration_worktree),
            "rename me\n",
        )
        tree_paths = self.git(
            "ls-tree", "-r", "--name-only", result["commit"], cwd=integration_worktree
        ).splitlines()
        self.assertIn("src/renamed.txt", tree_paths)
        self.assertIn("src/added.txt", tree_paths)
        self.assertIn("src/untracked.txt", tree_paths)
        self.assertNotIn("src/old.txt", tree_paths)
        self.assertNotIn("src/delete.txt", tree_paths)

    async def test_read_only_parallel_group_creates_no_worktree(self):
        before = self.git("worktree", "list", "--porcelain")
        key = os.urandom(12).hex()
        task = self.bus.enqueue(
            "demo", "read only", expected_cid=CID, group="read-group", width=2,
            claim_key=key, worktree=self.project,
        )
        self.assertEqual(self.git("worktree", "list", "--porcelain"), before)
        grant = await self.call("get_pending_task", task_id=task["task_id"], claim_key=key, project="demo")
        self.assertEqual(grant["worktree"], str(self.project))
        self.assertNotIn("allow_write", grant)
        await self.call("read_file", path="src/app.py", task_id=grant["task_id"],
                        lease_token=grant["lease_token"])
        await self.fails("write_file", message="Tool unavailable to parallel readers.",
                         path="src/a.txt", content="x",
                         task_id=grant["task_id"], lease_token=grant["lease_token"])


if __name__ == "__main__":
    unittest.main()
