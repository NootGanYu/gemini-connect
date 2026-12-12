"""隔离的初始化控制面测试；不执行真实本机对话框或外部 HTTP 请求。"""
import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx

from gemini_connect import connector_store as cs, native_host, workspace_access as wa
from gemini_connect.config import ensure_secret_url_token
from gemini_connect.control_store import Store
from gemini_connect.permission_scope import expand_permission_preset
from gemini_connect.service import build_app
from gemini_connect.settings import read_json, write_json
from gemini_connect.workspace_admin import WorkspaceError, native_workspace_request


class WorkspaceAccessTests(unittest.IsolatedAsyncioTestCase):
    origin = "https://workspace.example.test"
    cid = "remote-secret:demo"

    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.base = Path(tmp).resolve()
        self.state = self.base / "state"
        self.demo = self.base / "demo"
        self.demo.mkdir()
        (self.demo / "sample.txt").write_text("sandbox sample")
        self.registry = self.state / "projects.json"
        self.entries = {"demo": dict(root=str(self.demo), tasks={}, instructions=[])}
        write_json(self.registry, dict(default="demo", projects=self.entries))
        self.real_confirm = wa.confirm
        self.dialog = self.enterContext(patch.object(wa, "confirm", return_value="cancelled"))

    @asynccontextmanager
    async def running(self, **options):
        app = build_app(self.state, 48321, self.origin, nonce="isolated", plugins=[],
                        auth_mode="secret-url", **options)
        self.store = Store(self.state / "control.sqlite3")
        with patch.object(native_host, "health", return_value=(self.origin, {})):
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=self.origin) as client:
                    self.client = client
                    yield

    async def inspect(self, root=None, project=None, required="read", authorize=False):
        return await asyncio.to_thread(wa.access, self.state, root or self.demo, project, required, authorize=authorize)

    async def read(self, token):
        return await self.client.post(f"/mcp/{token}", headers={"accept": "application/json, text/event-stream"},
                                      json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                            "params": {"name": "read_lines", "arguments": {"path": "sample.txt"}}})

    async def test_no_bootstrap_or_self_approval(self):
        missing = self.base / "missing"
        self.assertEqual(wa.access(missing, self.demo, None, "read", authorize=True)["blockers"], ["offline"])
        with patch.object(native_host, "health", return_value=(self.origin, {})):
            self.assertEqual(wa.access(missing, self.demo, None, "read")["blockers"], ["catalog_unavailable"])
        self.assertFalse(missing.exists())
        async with self.running():
            catalog = self.store.catalog(self.origin)
            with self.assertRaises(WorkspaceError) as exc:
                await asyncio.to_thread(native_workspace_request, catalog, dict(op="init.authorize", approved=True,
                                        path=str(self.demo), required="read"), directory=self.state)
            self.assertEqual(exc.exception.code, "invalid_request")
            with patch.object(Store, "__init__", side_effect=AssertionError("no migrations")):
                self.assertEqual((await self.inspect())["blockers"], ["authorization_required"])
            self.dialog.assert_not_called()

    async def test_add_cancel_then_authorize_and_reuse_without_switching_default(self):
        root = self.base / "another project"
        root.mkdir()
        async with self.running():
            before = cs.read_secret_config(self.state)
            cancelled = await self.inspect(root, "custom", "write", True)
            self.assertIn("cancelled", cancelled["blockers"])
            self.assertEqual(cs.read_secret_config(self.state), before)
            self.assertEqual(read_json(self.registry, {})["projects"], self.entries)
            self.dialog.return_value = "approved"
            result = await self.inspect(root, "custom", "write", True)
            self.assertEqual(result["blockers"], [])
            self.assertEqual(result["effective"], dict(read="allow", write="ask", delete="deny", command="deny",
                                                       push="deny", power="deny"))
            self.assertEqual(result["cid"], "remote-secret:custom")
            self.assertEqual(read_json(self.registry, {})["default"], "demo")
            self.assertEqual(cs.read_secret_config(self.state)["token"], before["token"])
            self.assertEqual(await self.inspect(root, required="write", authorize=True), result)
            self.assertEqual(self.dialog.call_count, 2)
            self.assertNotIn(cs.project_token(self.state, "custom"), json.dumps(result))
            self.assertNotIn(self.origin, json.dumps(result))

    async def test_general_trust_never_copied_hotload_restart_rotate_revoke(self):
        async with self.running():
            self.store.save("demo", expand_permission_preset("full_trust", connection_id="remote-secret"),
                            0, self.entries, set(), commands=True)
            await self.inspect()  # 让后台 worker 完成启动时的第一次同步。
            token = cs.ensure_project_token(self.state, "demo")
            # 新令牌存在但权限引擎尚未同步：不能据此再请求授权。
            pending = await self.inspect(authorize=True)
            self.assertEqual(pending["blockers"], ["identity_not_loaded"])
            self.dialog.assert_not_called()
            self.assertTrue((await self.read(token)).json()["result"]["isError"])
        async with self.running():
            pending = await self.inspect()
            self.assertEqual(pending["blockers"], ["authorization_required"])
            self.assertIsNone(pending["revision"])
            self.assertEqual(pending["effective"]["read"], "deny")
            self.dialog.return_value = "approved"
            approved = await self.inspect(authorize=True)
            self.assertEqual(approved["blockers"], [])
            self.assertEqual(approved["revision"], 1)
            self.assertEqual(approved["effective"]["write"], "deny")
            self.assertIn("sandbox sample", (await self.read(token)).text)
        async with self.running():
            self.assertEqual(await self.inspect(authorize=True), approved)
            self.dialog.assert_called_once()
            new = cs.ensure_project_token(self.state, "demo", rotate=True)
            self.assertNotEqual((await self.inspect())["binding"], approved["binding"])
            self.assertEqual((await self.read(token)).status_code, 404)
            self.assertIn("sandbox sample", (await self.read(new)).text)
            cs.remove_project_binding(self.state, "demo")
            self.assertEqual((await self.inspect(authorize=True))["blockers"], ["binding_revoked"])
            self.assertEqual((await self.read(new)).status_code, 404)
            self.dialog.assert_called_once()

    async def test_confirmed_new_token_works_immediately_and_revision_zero_fails_closed(self):
        async with self.running():
            self.dialog.return_value = "approved"
            result = await self.inspect(authorize=True)
            self.assertEqual(result["blockers"], [])
            token = cs.project_token(self.state, "demo")
            self.assertIn("sandbox sample", (await self.read(token)).text)
            inherited = expand_permission_preset("full_trust", connection_id=self.cid)
            with self.store.tx() as db:
                db.execute("UPDATE policies SET revision=0,data=? WHERE cid=?", (json.dumps(inherited), self.cid))
        async with self.running():
            self.assertTrue((await self.read(token)).json()["result"]["isError"])
            result = await self.inspect()
            self.assertEqual(result["revision"], 0)
            self.assertEqual(result["effective"]["read"], "deny")
            self.assertIn("replace_inherited_policy", result["changes"])
            replaced = await self.inspect(authorize=True)
            self.assertEqual(replaced["revision"], 1)
            self.assertEqual(replaced["effective"]["push"], "deny")
            self.assertIn("sandbox sample", (await self.read(token)).text)

    async def test_plan_drift_and_ambiguous_bindings_stop_before_save(self):
        legacy = ensure_secret_url_token(self.state)
        cs.bind_legacy_token(self.state, "demo")
        async with self.running():
            def concurrent_change(plan):
                self.store.save("demo", expand_permission_preset("readonly", connection_id=self.cid),
                                0, self.entries, set(), commands=True)
                return "approved"
            self.dialog.side_effect = concurrent_change
            result = await self.inspect(required="write", authorize=True)
            self.assertIn("confirmation_changed", result["blockers"])
            self.assertEqual(result["revision"], 1)
            self.assertEqual(result["effective"]["write"], "deny")
            cs.ensure_project_token(self.state, "demo")
            self.assertEqual((await self.inspect(authorize=True))["blockers"], ["binding_conflict"])
            self.dialog.assert_called_once()
            cs.remove_project_binding(self.state, "demo")
            self.assertEqual((await self.read(legacy)).status_code, 404)

    async def test_dialog_uses_fixed_script_and_only_accepts_explicit_confirmation(self):
        root = self.base / "quoted ' directory"
        root.mkdir()
        async with self.running():
            await self.inspect(root, authorize=True)
            plan = self.dialog.call_args.args[0]
        with patch.object(wa.sys, "platform", "darwin"), patch.object(wa.subprocess, "run") as run:
            run.return_value.stdout = "unexpected"
            self.assertEqual(self.real_confirm(plan), "needs_human")
            argv = run.call_args.args[0]
            self.assertEqual(argv[:3], ["/usr/bin/osascript", "-e", wa._DIALOG])
            self.assertNotIn(str(root), wa._DIALOG)
            self.assertIn(str(root), argv[3])
            self.assertIn(plan.result["cid"], argv[3])
            self.assertIn("不含业务内容", argv[3])
            run.return_value.stdout = "approved\n"
            self.assertEqual(self.real_confirm(plan), "approved")

    async def test_mismatched_id_nested_root_and_disabled_remote(self):
        child = self.demo / "nested"
        child.mkdir()
        async with self.running():
            for root, name in [(child, None), (self.demo, "wrong"), (child, "demo")]:
                self.assertEqual((await self.inspect(root, name, authorize=True))["blockers"], ["project_conflict"])
        async with self.running(remote_enabled=False):
            self.assertEqual((await self.inspect(authorize=True))["blockers"], ["remote_disabled"])
        self.dialog.assert_not_called()
