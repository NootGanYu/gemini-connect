"""Auto-continue and --max-continues tests for Ego receipt & CDP delegate drivers (Seam 2C)."""
from __future__ import annotations

import io
import json
import os
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import test_delegation_probe as probe
from gemini_connect import cli, delegate_browser, delegate_ego, workspace_init
from gemini_connect.connector_store import project_connection_id, write_connector
from gemini_connect.control_store import KEYS, Store
from gemini_connect.delegation import DelegationBus
from gemini_connect.project_registry import Projects
from gemini_connect.settings import write_json


class _FakeCdpDelegatePage:
    def __init__(self, steps):
        self.steps = list(steps)
        self.sent_prompts = []
        self.page_ended = False
        self.target_id = "T1"
        self.ws_url = "ws://127.0.0.1:9222/devtools/page/T1"

    def open_or_resume(self, target, *, navigate=False):
        return {}

    def send_prompt(self, prompt, *, mention_app=True):
        self.sent_prompts.append((prompt, mention_app))
        self.page_ended = False

    def detect_block(self):
        if not self.steps:
            return None
        action = self.steps.pop(0)
        return action(self)

    def chat_url(self):
        return "https://gemini.google.com/app/cdp-chat"


class DelegateCdpContinueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.checkout = root / "demo"
        self.checkout.mkdir()
        self.state = root / "state"
        self.state.mkdir()
        projects_map = {"demo": {"root": str(self.checkout), "tasks": {}, "instructions": []}}
        (self.state / "projects.json").write_text(
            json.dumps({"default": "demo", "projects": projects_map}),
            encoding="utf-8",
        )
        write_json(self.state / "runtime.json", {"port": 48765})
        write_connector(self.state, "demo", {"name": "demo-conn"})
        self.projects = Projects(self.state / "projects.json", root, self.state)
        self.store = Store(self.state / "control.sqlite3", note_instance="delegate-cli")
        self.bus = DelegationBus(self.store, self.state, self.projects)
        self.cid = project_connection_id("demo")
        self.store.sync_links("delegate-cli", {self.cid: "Demo"})
        policy = dict.fromkeys(KEYS, "deny")
        policy.update(connectionId=self.cid, read="allow", tasks={}, plugins={})
        self.store.save("demo", policy, 0, projects_map, set())
        self.enterContext(patch.dict(os.environ, GEMINI_CONNECT_STATE_DIR=str(self.state)))

    def _run_cdp(self, page, *extra_args):
        out, err = io.StringIO(), io.StringIO()
        code = 0
        with (
            patch("gemini_connect.delegate_browser.CdpClient"),
            patch("gemini_connect.delegate_cli.GeminiPage", return_value=page),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            try:
                cli.main(["delegate", "--project", "demo", "--prompt", "task", "--json", *extra_args])
            except SystemExit as exc:
                code = exc.code
        return code, json.loads(out.getvalue() or err.getvalue())

    def _claim_and_record_tool(self, task_id, *, record_tool=True):
        task = self.bus.claim(task_id=task_id, project="demo", bound_cid=self.cid)
        if record_tool:
            with self.store.tx() as db:
                self.store.event(db, None, self.cid, "demo", "read_file", "succeeded", "read a.py")
        return task

    def test_cdp_auto_continues_with_tool_progress_and_completes(self):
        claimed = {}

        def step1(page):
            task = self.bus.list_recent()[0]
            claimed["task"] = self._claim_and_record_tool(task["task_id"], record_tool=True)
            page.page_ended = True
            return None

        def step2(page):
            t = claimed["task"]
            self.bus.report(t["task_id"], t["lease_token"], "completed", "done after continue")
            return None

        page = _FakeCdpDelegatePage([step1, step2])
        code, payload = self._run_cdp(page)
        self.assertEqual(code, 0, payload)
        self.assertEqual(payload["status"], "completed")
        self.assertEqual(len(page.sent_prompts), 2)
        self.assertTrue(page.sent_prompts[0][1])  # initial trigger mentions app
        self.assertFalse(page.sent_prompts[1][1])  # continue does not re-mention
        self.assertIn(claimed["task"]["task_id"], page.sent_prompts[1][0])
        self.assertIn("report_task_done", page.sent_prompts[1][0])

    def test_cdp_does_not_continue_without_tool_progress_and_hits_grace_timeout(self):
        def step1(page):
            task = self.bus.list_recent()[0]
            self._claim_and_record_tool(task["task_id"], record_tool=False)
            page.page_ended = True
            return None

        page = _FakeCdpDelegatePage([step1])
        with patch("gemini_connect.delegate_cli.Budget") as mock_budget:
            mock_budget.return_value.grace = 0.05
            code, payload = self._run_cdp(page)
        self.assertNotEqual(code, 0)
        self.assertEqual(payload["status"], "timed_out")
        self.assertEqual(len(page.sent_prompts), 1)

    def test_cdp_respects_max_continues_zero_and_custom_limit(self):
        claimed = {}

        def step_with_progress(page):
            if "task" not in claimed:
                task = self.bus.list_recent()[0]
                claimed["task"] = self._claim_and_record_tool(task["task_id"], record_tool=True)
            else:
                with self.store.tx() as db:
                    self.store.event(db, None, self.cid, "demo", "read_file", "succeeded", "more")
            page.page_ended = True
            return None

        # --max-continues 0 disables auto-continue
        page0 = _FakeCdpDelegatePage([step_with_progress])
        with patch("gemini_connect.delegate_cli.Budget") as mock_budget:
            mock_budget.return_value.grace = 0.05
            code0, payload0 = self._run_cdp(page0, "--max-continues", "0")
        self.assertEqual(payload0["status"], "timed_out")
        self.assertEqual(len(page0.sent_prompts), 1)

        # --max-continues 1 allows 1 continue then falls back to grace_timeout
        claimed.clear()
        page1 = _FakeCdpDelegatePage([step_with_progress, step_with_progress])
        with patch("gemini_connect.delegate_cli.Budget") as mock_budget:
            mock_budget.return_value.grace = 0.05
            code1, payload1 = self._run_cdp(page1, "--max-continues", "1")
        self.assertEqual(payload1["status"], "timed_out")
        self.assertEqual(len(page1.sent_prompts), 2)

    def test_cdp_rejects_negative_max_continues(self):
        page = _FakeCdpDelegatePage([])
        code, payload = self._run_cdp(page, "--max-continues", "-1")
        self.assertNotEqual(code, 0)
        self.assertEqual(payload.get("reason"), "invalid_options")

    def test_cdp_follows_shared_auto_continue_config_when_flag_omitted(self):
        from gemini_connect.config import save_config

        claimed = {}

        def step_with_progress(page):
            if "task" not in claimed:
                task = self.bus.list_recent()[0]
                claimed["task"] = self._claim_and_record_tool(task["task_id"], record_tool=True)
            else:
                with self.store.tx() as db:
                    self.store.event(db, None, self.cid, "demo", "read_file", "succeeded", "more")
            page.page_ended = True
            return None

        # Config default enabled -> one continue with max=1 then grace_timeout
        save_config(self.state, {"auto_continue": True, "auto_continue_max": 1})
        page1 = _FakeCdpDelegatePage([step_with_progress, step_with_progress])
        with patch("gemini_connect.delegate_cli.Budget") as mock_budget:
            mock_budget.return_value.grace = 0.05
            code1, payload1 = self._run_cdp(page1)
        self.assertEqual(payload1["status"], "timed_out")
        self.assertEqual(len(page1.sent_prompts), 2)

        # Config disabled -> no continue even without explicit flag
        claimed.clear()
        save_config(self.state, {"auto_continue": False, "auto_continue_max": 5})
        page2 = _FakeCdpDelegatePage([step_with_progress])
        with patch("gemini_connect.delegate_cli.Budget") as mock_budget:
            mock_budget.return_value.grace = 0.05
            code2, payload2 = self._run_cdp(page2)
        self.assertEqual(payload2["status"], "timed_out")
        self.assertEqual(len(page2.sent_prompts), 1)

    def test_cdp_ignores_policy_save_and_pending_as_tool_progress(self):
        def step1(page):
            task = self.bus.list_recent()[0]
            self._claim_and_record_tool(task["task_id"], record_tool=False)
            with self.store.tx() as db:
                self.store.event(db, None, self.cid, "demo", "policy.save", "succeeded", "policy updated")
                self.store.event(db, "a1", self.cid, "demo", "write_file", "pending", "awaiting approval")
            page.page_ended = True
            return None

        page = _FakeCdpDelegatePage([step1])
        with patch("gemini_connect.delegate_cli.Budget") as mock_budget:
            mock_budget.return_value.grace = 0.05
            code, payload = self._run_cdp(page)
        self.assertNotEqual(code, 0)
        self.assertEqual(payload["status"], "timed_out")
        self.assertEqual(len(page.sent_prompts), 1)

    def test_cdp_does_not_grace_timeout_during_acceptance_or_active_tool_call(self):
        claimed = {}
        call_id = {}

        def step1(page):
            task = self.bus.list_recent()[0]
            claimed["task"] = self._claim_and_record_tool(task["task_id"], record_tool=True)
            with self.store.tx() as db:
                call_id["id"] = self.store.start_tool_call(db, "https://daemon.invalid", "demo", "run_command", "mvn test", self.cid)
            page.page_ended = True
            return None

        def step2(page):
            # Still running active tool past grace_budget (0.05s) -> must not cancel or continue.
            time.sleep(0.08)
            return None

        def step3(page):
            self.store.finish_tool_call("https://daemon.invalid", call_id["id"], "succeeded")
            t = claimed["task"]
            self.bus.report(t["task_id"], t["lease_token"], "completed", "finished cleanly")
            return None

        page = _FakeCdpDelegatePage([step1, step2, step3])
        with patch("gemini_connect.delegate_cli.Budget") as mock_budget:
            mock_budget.return_value.grace = 0.05
            code, payload = self._run_cdp(page, "--max-continues", "0")
        self.assertEqual(code, 0, payload)
        self.assertEqual(payload["status"], "completed")
        self.assertEqual(len(page.sent_prompts), 1)

    def test_cdp_blocks_do_not_auto_continue(self):
        def step1(page):
            task = self.bus.list_recent()[0]
            self._claim_and_record_tool(task["task_id"], record_tool=True)
            page.page_ended = True
            return "captcha"

        page = _FakeCdpDelegatePage([step1])
        code, payload = self._run_cdp(page)
        self.assertNotEqual(code, 0)
        self.assertEqual(payload["status"], "needs_human")
        self.assertEqual(len(page.sent_prompts), 1)


@unittest.skipUnless(hasattr(os, "O_NOFOLLOW"), "需要支持安全探针的文件系统")
class DelegateEgoContinueTests(unittest.TestCase):
    grant = probe.DelegationProbeTests.grant
    call = probe.DelegationProbeTests.call

    def setUp(self):
        probe.DelegationProbeTests.setUp(self)
        self.grant()
        self.bus.cancel(self.task)
        state = self.state
        root = state.parent / "demo"
        self.enterContext(patch.dict(os.environ, GEMINI_CONNECT_STATE_DIR=str(state)))
        write_json(state / "runtime.json", {"port": 1})
        write_connector(state, "demo", {"name": "isolated"})
        self.common = [
            "--workspace", str(root), "--host", "desktop", "--project", "demo",
            "--require", "read", "--browser", "ego", "--json",
        ]
        self.live = dict(
            project="demo", root=str(root), cid=probe.CID, service="isolated",
            binding="test", effective=dict(read="allow", write="deny"), revision=1,
            blockers=[], changes=[],
        )
        self.enterContext(patch.object(workspace_init, "access", side_effect=lambda *a, **kw: self.live.copy()))
        self.send_count = 0
        self.probe_seq = []
        self.sent_prompts = []

        with patch.object(delegate_ego, "_invoke", side_effect=self._init_invoke):
            with patch("gemini_connect.connector_setup.prepare_web_connector", return_value={"ok": True}):
                prepared = self._cmd("workspace-init", "prepare")
            output = state.parent / "probe.output"
            write_json(output, self._cmd("workspace-init", "verify", "--task-id", prepared["task_id"]))
            self._cmd("workspace-init", "consume", "--task-id", prepared["task_id"],
                      "--background-id", "probe", "--output", str(output))
            ready = self._cmd("readiness")
            self.assertEqual(ready.get("status"), "ready", ready)

    def _init_invoke(self, action, **inputs):
        import asyncio, re
        if action == "finish":
            return {"finished": True}
        async def respond(tid):
            task = await self.call("get_pending_task", project="demo", task_id=tid)
            match = re.search(r"path=(gc-probe-[0-9a-f]+\.txt)", task["prompt"])
            summary = (await self.call("read_file", path=match[1]))["content"] if match else "done"
            await self.call("report_task_done", project="demo", task_id=tid,
                            lease_token=task["lease_token"], status="completed", summary=summary)
        asyncio.run(respond(inputs["taskId"]))
        return dict(spaceId=5, name="test", label="p1", chatUrl="https://gemini.google.com/app/abc")

    def _cmd(self, name, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                cli.main([name, *self.common, *args])
            except SystemExit:
                pass
        return json.loads(out.getvalue() or err.getvalue())

    def test_ego_receipt_auto_continues_and_completes(self):
        import asyncio
        lease = {}

        def invoke(action, **inputs):
            if action == "send":
                self.send_count += 1
                self.sent_prompts.append(inputs["prompt"])
                if self.send_count == 1:
                    async def step1():
                        t = await self.call("get_pending_task", project="demo", task_id=inputs["taskId"])
                        lease["token"] = t["lease_token"]
                        await self.call("list_directory", path=".")
                    asyncio.run(step1())
                elif self.send_count == 2:
                    async def step2():
                        await self.call("report_task_done", project="demo", task_id=inputs["taskId"],
                                        lease_token=lease["token"], status="completed", summary="ego continued")
                    asyncio.run(step2())
                return dict(spaceId=5, name="test", label="p1", chatUrl="https://gemini.google.com/app/abc")
            if action == "probe":
                if self.probe_seq:
                    return self.probe_seq.pop(0)
                return {"idle": True}
            return {}

        self.probe_seq = [
            {"generating": True, "allowedTool": {"key": "0:list_directory", "tool": "list_directory", "choice": "once"}},
            {"idle": True},
        ]
        orig_detect = delegate_ego.EgoPage.detect_block

        def fast_detect(self_page):
            self_page.next_probe = 0.0
            return orig_detect(self_page)

        with (
            patch.object(delegate_ego, "_invoke", side_effect=invoke),
            patch.object(delegate_ego.EgoPage, "detect_block", fast_detect),
            patch("gemini_connect.web_consent.allowed_tools", return_value=["list_directory"]),
        ):
            prep = self._cmd("delegate", "--session-id", "s1", "--receipt", "prepare", "--plan-ref", "p1")
            res = self._cmd("delegate", "--session-id", "s1", "--request-id",
                            prep["request_id"], "--wait", "--prompt", "do work")
        self.assertEqual(res.get("status"), "completed", res)
        self.assertEqual(self.send_count, 2)
        # Continue prompt preserves delegate_ego.js confirmTool anchor (get_pending_task + task_id + project).
        self.assertIn("get_pending_task", self.sent_prompts[1])
        self.assertIn(f'task_id="{res["task_id"]}"', self.sent_prompts[1])
        self.assertIn('project="demo"', self.sent_prompts[1])
        self.assertIn("report_task_done", self.sent_prompts[1])
        # First-turn auto-consent audit must survive auto-continue.
        self.assertEqual(res.get("web_allowed_once"), ["list_directory"])

    def test_ego_receipt_respects_max_continues_zero_and_no_tool_progress(self):
        import asyncio
        from gemini_connect.delegate_lifecycle import Budget

        for label, extra_args, do_tool in [
            ("max_continues_zero", ("--max-continues", "0"), True),
            ("no_tool_progress", (), False),
        ]:
            with self.subTest(label=label):
                self.send_count = 0
                self.sent_prompts = []
                self.probe_seq = [{"generating": True}, {"idle": True}]

                def invoke(action, **inputs):
                    if action == "send":
                        self.send_count += 1
                        self.sent_prompts.append(inputs["prompt"])

                        async def claim_only():
                            await self.call("get_pending_task", project="demo", task_id=inputs["taskId"])
                            if do_tool:
                                await self.call("list_directory", path=".")

                        asyncio.run(claim_only())
                        return dict(spaceId=5, name="test", label="p1", chatUrl="https://gemini.google.com/app/abc")
                    if action == "probe":
                        if self.probe_seq:
                            return self.probe_seq.pop(0)
                        return {"idle": True}
                    return {}

                orig_detect = delegate_ego.EgoPage.detect_block

                def fast_detect(self_page):
                    self_page.next_probe = 0.0
                    return orig_detect(self_page)

                with (
                    patch.object(delegate_ego, "_invoke", side_effect=invoke),
                    patch.object(delegate_ego.EgoPage, "detect_block", fast_detect),
                    patch("gemini_connect.delegate_receipt_cli.Budget", return_value=Budget(grace=0.05)),
                ):
                    prep = self._cmd("delegate", "--session-id", f"s-{label}", "--receipt", "prepare", "--plan-ref", f"p-{label}")
                    res = self._cmd("delegate", "--session-id", f"s-{label}", "--request-id",
                                    prep["request_id"], "--wait", "--prompt", "do work", *extra_args)
                self.assertEqual(res.get("reason"), "grace_timeout", res)
                self.assertEqual(self.send_count, 1)
                if res.get("task_id"):
                    self.bus.cancel(res["task_id"], status="cancelled", reason="test cleanup")


if __name__ == "__main__":
    unittest.main()
