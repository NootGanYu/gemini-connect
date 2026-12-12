import asyncio
import json
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from mcp.server.fastmcp.exceptions import ToolError

from gemini_connect.connector_store import project_connection_id, project_for_connection_id
from gemini_connect.control_store import Store
from gemini_connect.delegation import DelegationBus, DelegationError, add_delegation_tools, new_task_id
from gemini_connect.files import add_file_tools
from gemini_connect.permission_engine import Permissions, ProtectedMCP
from gemini_connect.permission_scope import bound_project, expand_permission_preset
from gemini_connect.plugins import PluginContext
from gemini_connect.project_edit import add_edit_tools
from gemini_connect.project_registry import Projects


CID = project_connection_id("demo")
GENERIC = "remote-secret"
PATH = "sub/probe.txt"
ANSWER = "fixture-only-random-answer"
EMPTY = dict(claimed=False, read=False, write=False, reported=False)
CLAIMED = dict(EMPTY, claimed=True)
READ = dict(CLAIMED, read=True)
QUIET = dict(denied=False, accepting=False)


class Owner:
    issuer = "https://probe.invalid"

    def connections(self):
        return {CID: "Project", GENERIC: "Generic"}


class DelegationProbeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.state = root / "state"
        self.state.mkdir()
        projects = {}
        for name in ("demo", "other"):
            checkout = root / name
            (checkout / "sub").mkdir(parents=True)
            (checkout / PATH).write_text(ANSWER, encoding="utf-8")
            projects[name] = dict(root=str(checkout), tasks={}, instructions=[])
        self.file = root / "demo" / PATH
        config = self.state / "projects.json"
        config.write_text(json.dumps(dict(default="other", projects=projects)), encoding="utf-8")
        registry = Projects(config, root, self.state)
        mcp = ProtectedMCP("Isolated probe")
        add_file_tools(mcp, root, self.state, projects=registry)
        add_edit_tools(mcp, registry)
        auth = Owner()
        self.engine = Permissions(mcp, registry, auth, self.state / "control.sqlite3",
                                  PluginContext(mcp, registry, self.state, auth), approval_wait=0)
        self.store = self.engine.store
        self.bus = DelegationBus(self.store, self.state, registry)
        add_delegation_tools(mcp, self.bus, registry)
        self.grant(GENERIC, "full_trust")
        self.grant(GENERIC, "full_trust", project="other")
        self.task = new_task_id()
        self.bus.enqueue("demo", f"read {PATH}", task_id=self.task, expected_cid=CID)

    def grant(self, cid=CID, preset="readonly", project="demo", **overrides):
        policy = expand_permission_preset(preset, connection_id=cid, commands=False)
        policy.update(overrides)
        with self.store.tx() as db:
            revision, _ = self.store.policy(db, cid, project)
        self.store.save(project, policy, revision, self.engine.projects.config["projects"], set())

    async def call(self, name, *, cid=CID, **args):
        token = bound_project.set(project_for_connection_id(cid))
        try:
            result = await self.engine.call(cid, name, args)
        finally:
            bound_project.reset(token)
        self.assertFalse(result.isError)
        if result.structuredContent is not None:
            return result.structuredContent
        return json.loads(result.content[0].text)

    def evidence(self, path=PATH, cid=CID):
        return self.bus.probe_evidence(self.task, cid, path)

    async def approve(self, receipt):
        self.assertEqual(receipt["status"], "pending")
        self.store.decide(receipt["id"], "allow_once", instance=Owner.issuer)
        with self.store.tx() as db:
            row = db.execute("SELECT * FROM approvals WHERE id=?", (receipt["id"],)).fetchone()
        await self.engine.run_approved(row)
        self.assertEqual(self.engine.status(CID, receipt["id"]).structuredContent["status"], "succeeded")

    def expire_lease(self):
        with self.store.tx() as db:
            db.execute("UPDATE delegation_tasks SET lease_expires_at=0 WHERE task_id=?", (self.task,))

    async def test_binding_survives_reopen_and_cannot_be_spoofed_or_replaced(self):
        bus = DelegationBus(Store(self.store.path), self.state)
        self.assertEqual(bus.get(self.task)["task_id"], self.task)
        with self.assertRaises(DelegationError):
            bus.enqueue("demo", "collision", task_id=self.task, force=True)
        for cid in (None, GENERIC, "demo"):
            with self.assertRaises(DelegationError):
                bus.claim(self.task, claimed_by=CID, bound_cid=cid)
            self.assertFalse(bus.claim(project="demo", claimed_by=CID, bound_cid=cid)["has_task"])
        other = bus.enqueue("other", "ordinary")
        self.assertEqual(bus.claim(bound_cid=GENERIC)["task_id"], other["task_id"])
        self.assertEqual(self.evidence(), EMPTY)
        lease = bus.claim(project="demo", bound_cid=CID)["lease_token"]
        self.assertEqual(bus.get(self.task)["claimed_by"], CID)
        self.assertNotIn(lease, str(bus.list_recent()))
        with self.assertRaises(DelegationError):
            bus.claim(self.task, claimed_by=CID)
        with self.assertRaises(DelegationError):
            bus.report(self.task, lease, "completed", "fake", bound_cid=CID, project="other")
        with self.assertRaises(DelegationError):
            bus.report(self.task, lease, "completed", "fake")
        self.assertEqual(self.evidence(), CLAIMED)

    def signals(self):
        return self.bus.observation_signals(self.task, "demo", CID)

    async def test_only_explicit_project_claim_denial_is_observable_until_claim(self):
        self.grant(GENERIC, read="deny")
        other = self.bus.enqueue("other", ANSWER, expected_cid=project_connection_id("other"))
        for args in ({}, dict(task_id=other["task_id"]), dict(task_id=self.task, project="other"),
                     dict(task_id=self.task, project="demo", cid=GENERIC)):
            with self.assertRaises(PermissionError):
                await self.call("get_pending_task", **args)
        self.assertEqual(self.signals(), QUIET)
        self.assertEqual(self.bus.observation_signals(other["task_id"], "other", project_connection_id("other")), QUIET)
        before = self.bus.get(self.task)
        with self.assertRaises(PermissionError):
            await self.call("get_pending_task", task_id=self.task)
        observer = DelegationBus(Store(self.store.path), self.state)
        self.assertEqual(observer.observation_signals(self.task, "demo", CID), dict(QUIET, denied=True))
        self.assertEqual(observer.observation_signals(self.task, "other", CID), QUIET)
        self.assertEqual(observer.observation_signals(self.task, "demo", GENERIC), QUIET)
        foreign = DelegationBus(self.store, self.state / "another")
        self.assertEqual(foreign.observation_signals(self.task, "demo", CID), QUIET)
        self.assertEqual(self.bus.get(self.task), before)
        self.grant()
        await self.call("get_pending_task", task_id=self.task)
        self.assertEqual(self.signals(), QUIET)
        self.grant(read="deny")
        with self.assertRaises(PermissionError):
            await self.call("get_pending_task", task_id=self.task)
        self.assertEqual(self.signals(), QUIET)

    async def test_report_denial_requires_current_lease_and_never_survives_reclaim(self):
        lease = self.bus.claim(self.task, bound_cid=CID)["lease_token"]
        report = dict(task_id=self.task, project="demo", lease_token=lease, status="completed", summary=ANSWER)
        self.grant(GENERIC, read="deny")
        for invalid in (dict(cid=GENERIC), dict(lease_token="wrong"), dict(project="other")):
            with self.assertRaises(PermissionError):
                await self.call("report_task_done", **dict(report, **invalid))
            self.assertEqual(self.signals(), QUIET)
        with self.assertRaises(PermissionError):
            await self.call("report_task_done", **report)
        self.assertEqual(self.signals(), dict(QUIET, denied=True))
        self.assert_private_logs(lease)
        self.expire_lease()
        self.assertEqual(self.signals(), QUIET)
        new = self.bus.claim(self.task, bound_cid=CID)["lease_token"]
        with self.assertRaises(PermissionError):
            await self.call("report_task_done", **report)
        self.assertEqual(self.signals(), QUIET)
        with self.assertRaises(PermissionError):
            await self.call("report_task_done", **dict(report, lease_token=new))
        self.assertEqual(self.signals(), dict(QUIET, denied=True))
        self.bus.report(self.task, new, "completed", ANSWER, bound_cid=CID)
        self.assertEqual(self.signals(), QUIET)
        self.assert_private_logs(new)

    def claim_with_gate(self):
        task = self.bus.enqueue("demo", ANSWER, force=True, expected_cid=CID, acceptance=["true"])
        self.task = task["task_id"]
        lease = self.bus.claim(self.task, bound_cid=CID)["lease_token"]
        return dict(task_id=self.task, project="demo", lease_token=lease, status="completed", summary=ANSWER)

    async def test_live_acceptance_excludes_duplicate_reports_and_ends_for_retry(self):
        report = self.claim_with_gate()
        observer = DelegationBus(Store(self.store.path), self.state)
        started, release = Event(), Event()

        def gate(command, **kwargs):
            self.assertFalse(started.is_set(), "duplicate acceptance command")
            started.set()
            self.assertTrue(release.wait(5))
            return subprocess.CompletedProcess(command, 1, stdout=ANSWER)

        with self.assertRaises(PermissionError):
            await self.call("report_task_done", **report)
        with patch("subprocess.run", side_effect=gate):
            first = asyncio.create_task(asyncio.to_thread(self.bus.report, bound_cid=CID, **report))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 5))
                self.assertEqual(observer.observation_signals(self.task, "demo", CID), dict(QUIET, accepting=True))
                self.assertEqual(observer.observation_signals(self.task, "demo", GENERIC), QUIET)
                with self.assertRaises(PermissionError):
                    await self.call("report_task_done", **report)
                self.grant()
                await self.call("read_file", path=PATH)
                self.assertEqual(self.signals(), dict(QUIET, accepting=True))
                for status in ("completed", "failed"):
                    with self.assertRaises(DelegationError) as duplicate:
                        observer.report(bound_cid=CID, **dict(report, status=status))
                    self.assertEqual(duplicate.exception.reason, "acceptance_in_progress")
            finally:
                release.set()
                retry = await first
        self.assertEqual(retry["acceptance_attempts"], 1)
        self.assertEqual(self.signals(), QUIET)
        result = await self.call("report_task_done", **report)
        self.assertTrue(result["acceptance_passed"])
        self.assertEqual(result["acceptance_attempts"], 2)
        self.assertEqual(self.signals(), QUIET)
        self.assert_private_logs(report["lease_token"])

    async def test_expired_gate_does_not_block_reclaim_or_overwrite_new_report(self):
        report = self.claim_with_gate()

        def reclaim(command, **kwargs):
            self.expire_lease()
            self.assertEqual(self.signals(), QUIET)
            new = self.bus.claim(self.task, bound_cid=CID)["lease_token"]
            self.assertEqual(self.signals(), QUIET)
            self.bus.report(self.task, new, "failed", "new report", bound_cid=CID)
            return subprocess.CompletedProcess(command, 0)

        with patch("subprocess.run", side_effect=reclaim), self.assertRaises(DelegationError) as stale:
            self.bus.report(bound_cid=CID, **report)
        self.assertEqual(stale.exception.reason, "task_changed")
        self.assertEqual(self.bus.get(self.task)["result"]["summary"], "new report")
        self.assertEqual(self.signals(), QUIET)

    async def test_acceptance_exception_releases_gate_without_logging_payload(self):
        self.grant()
        report = self.claim_with_gate()
        with patch("subprocess.run", side_effect=OSError(ANSWER)), self.assertRaises(ToolError):
            await self.call("report_task_done", **report)
        self.assertEqual(self.signals(), QUIET)
        self.assert_private_logs(report["lease_token"])
        self.assertTrue((await self.call("report_task_done", **report))["recorded"])

    async def test_real_engine_identity_read_only_report_and_log_privacy(self):
        with self.assertRaises(PermissionError):
            await self.call("get_pending_task", task_id=self.task)
        with self.assertRaises(ToolError):
            await self.call("get_pending_task", cid=GENERIC, project="demo", task_id=self.task)
        pending = await self.call("get_pending_task", cid=GENERIC, project="demo")
        self.assertFalse(pending["has_task"])
        self.assertNotIn("lease_token", pending)
        self.grant()
        claim = await self.call("get_pending_task")
        self.assertEqual(claim["task_id"], self.task)
        lease = claim["lease_token"]
        self.assertEqual((await self.call("get_pending_task", task_id=self.task))["lease_token"], lease)
        with self.assertRaises(ToolError) as rejected:
            await self.call("get_pending_task", cid=GENERIC, task_id=self.task, project="demo")
        self.assertNotIn(lease, str(rejected.exception))
        report = dict(task_id=self.task, project="demo", lease_token=lease, status="completed", summary=ANSWER)
        with self.assertRaises(ToolError):
            await self.call("report_task_done", cid=GENERIC, **report)
        self.assertEqual((await self.call("read_file", path=PATH))["content"], ANSWER)
        self.assertEqual(self.evidence(), READ)
        with self.assertRaises(PermissionError):
            await self.call("write_file", path=PATH, content=ANSWER, overwrite=True)
        with self.assertRaises(ToolError):
            await self.call("report_task_done", **dict(report, lease_token="wrong"))
        self.assertEqual(self.evidence(), READ)
        self.assertTrue((await self.call("report_task_done", **report))["recorded"])
        self.assertTrue((await self.call("report_task_done", **report))["idempotent"])
        for invalid in (dict(cid=GENERIC), dict(lease_token="wrong")):
            with self.assertRaises(ToolError):
                await self.call("report_task_done", **dict(report, **invalid))
        reopened = DelegationBus(Store(self.store.path), self.state)
        self.assertEqual(reopened.probe_evidence(self.task, CID, PATH), dict(READ, reported=True))
        self.assertEqual(self.evidence(cid=GENERIC), EMPTY)
        self.assertEqual(self.evidence("probe.txt"), CLAIMED)
        self.assertEqual(reopened.get(self.task)["result"]["summary"], ANSWER)
        self.assert_private_logs(lease)

    def assert_private_logs(self, lease):
        with self.store.tx() as db:
            for table in ("delegation_events", "activity", "last_tool_calls"):
                log = str([tuple(r) for r in db.execute(f"SELECT * FROM {table}")])
                self.assertNotIn(ANSWER, log)
                self.assertNotIn(lease, log)

    async def test_wrong_path_identity_order_and_self_report_are_not_proof(self):
        self.grant(preset="full_trust")
        await self.call("read_file", path=PATH)
        lease = (await self.call("get_pending_task", task_id=self.task))["lease_token"]
        await self.call("read_file", cid=GENERIC, path=str(self.file))
        await self.call("read_file", cid=GENERIC, path=PATH)
        await self.call("read_lines", cid=GENERIC, project="demo", path=PATH)
        self.assertEqual((await self.call("read_lines", path=PATH, start_line=2))["text"], "")
        await self.call("read_file", path=PATH, offset=9999)
        other = self.file.parent.parent / "probe.txt"
        other.write_bytes(b"unrelated")
        await self.call("read_file", path=other.name)
        with self.assertRaises(ToolError):
            await self.call("read_file", path="missing.txt")
        with self.store.tx() as db:
            self.store.event(db, None, CID, "demo", "read_file", "succeeded", str(self.file))
        self.assertEqual(self.evidence(), CLAIMED)
        self.assertEqual(self.evidence("missing.txt"), CLAIMED)
        self.assertEqual(self.evidence(str(self.file)), EMPTY)
        self.assertEqual(self.evidence("sub/../sub/probe.txt"), EMPTY)
        self.bus.report(self.task, lease, "completed", ANSWER, bound_cid=CID,
                        changed_files=[PATH], evidence=["read_file succeeded"])
        await self.call("read_file", path=PATH)
        self.assertEqual(self.evidence(), CLAIMED)

    async def test_approved_patch_only_counts_after_publication(self):
        self.grant(preset="standard")
        lease = (await self.call("get_pending_task", project="demo"))["lease_token"]
        lines = await self.call("read_lines", project="demo", path=PATH)
        self.assertEqual(lines["text"], ANSWER)
        self.assertEqual(self.evidence(), READ)
        args = dict(path=PATH, expected_sha256=lines["sha256"],
                    edits=[dict(old_text=ANSWER, new_text="replacement")])
        await self.call("apply_patch", dry_run=True, **args)
        self.assertEqual(self.evidence(), READ)
        pending = await self.call("apply_patch", **args)
        self.assertEqual(self.evidence(), READ)
        await self.approve(pending)
        self.assertEqual(self.file.read_bytes(), b"replacement")
        self.assertEqual(self.evidence(), dict(READ, write=True))
        await self.call("report_task_done", project="demo", task_id=self.task, lease_token=lease,
                        status="completed", summary=ANSWER)
        self.assertEqual(self.evidence(), dict(READ, write=True, reported=True))
        self.assert_private_logs(lease)

    async def test_failed_and_noop_patch_do_not_log_content_or_count_as_writes(self):
        self.grant(preset="full_trust")
        lease = (await self.call("get_pending_task"))["lease_token"]
        await self.call("read_file", path=PATH)
        sha = (await self.call("read_lines", path=PATH))["sha256"]
        with self.assertRaises(ToolError):
            await self.call("apply_patch", path=PATH, expected_sha256=sha,
                            edits=[dict(old_text=ANSWER + "typo", new_text="oops")])
        await self.call("apply_patch", path=PATH, expected_sha256=sha,
                        edits=[dict(old_text=ANSWER, new_text=ANSWER)])
        self.assertEqual(self.evidence(), READ)
        self.assert_private_logs(lease)

    async def test_reclaim_cannot_inherit_io_or_pending_approval(self):
        self.grant(preset="standard")
        old = (await self.call("get_pending_task"))["lease_token"]
        await self.call("read_file", path=PATH)
        pending = await self.call("write_file", path=PATH, overwrite=True, content="pending")
        self.expire_lease()
        with self.assertRaises(DelegationError):
            self.bus.report(self.task, old, "completed", ANSWER, bound_cid=CID)
        lease = (await self.call("get_pending_task", task_id=self.task))["lease_token"]
        self.assertNotEqual(lease, old)
        self.assertEqual(self.evidence(), CLAIMED)
        await self.call("read_file", path=PATH)
        await self.approve(pending)
        self.assertEqual(self.file.read_bytes(), b"pending")
        self.assertEqual(self.evidence(), READ)
        self.bus.cancel(self.task, status="completed")
        self.assertEqual(self.evidence(), READ)

    async def test_write_file_requires_prior_read_same_path_and_live_lease(self):
        self.grant(preset="full_trust")
        await self.call("get_pending_task")
        await self.call("write_file", path=PATH, overwrite=True, content="before")
        await self.call("read_file", path=PATH)
        await self.call("write_file", path="probe.txt", content="other")
        with self.assertRaises(ToolError):
            await self.call("write_file", path=PATH, content="exists")
        self.assertEqual(self.evidence(), READ)
        await self.call("write_file", path=PATH, overwrite=True, content="after")
        self.assertEqual(self.file.read_bytes(), b"after")
        self.assertEqual(self.evidence(), dict(READ, write=True))
        self.expire_lease()
        await self.call("read_file", path="probe.txt")
        self.assertEqual(self.evidence("probe.txt"), CLAIMED)
