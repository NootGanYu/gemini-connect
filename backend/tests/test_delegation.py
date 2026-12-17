import asyncio
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

import httpx

from gemini_connect import cli
from gemini_connect import config as gc_config
from gemini_connect.control_store import Store
from gemini_connect.delegation import DelegationBus, DelegationError
from gemini_connect.permission_scope import expand_permission_preset
from gemini_connect.project_registry import Projects
from gemini_connect.service import build_app
from gemini_connect.settings import write_json

MCP_HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}


class DelegationBusTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.state = self.root / "state"
        self.state.mkdir()
        self.project = self.root / "demo"
        self.project.mkdir()
        write_json(
            self.state / "projects.json",
            {"default": "demo", "projects": {"demo": {"root": str(self.project), "instructions": [], "tasks": {}}}},
        )
        self.store = Store(self.state / "control.sqlite3", note_instance="test")
        self.projects = Projects(self.state / "projects.json", Path("/"), self.state)
        self.bus = DelegationBus(self.store, self.state, self.projects)

    def test_enqueue_claim_report_and_idempotent(self):
        task = self.bus.enqueue("demo", "write hello.txt\n", title="hello")
        self.assertEqual(task["status"], "queued")
        claimed = self.bus.claim(task_id=task["task_id"], project="demo")
        self.assertTrue(claimed["has_task"])
        self.assertTrue(claimed["lease_token"])
        self.assertEqual(claimed["prompt"], "write hello.txt")
        result = self.bus.report(
            task["task_id"],
            claimed["lease_token"],
            "completed",
            "done",
            changed_files=["hello.txt"],
            tests={"passed": 1, "failed": 0, "skipped": 0},
        )
        self.assertTrue(result["recorded"])
        final = self.bus.get(task["task_id"])
        self.assertEqual(final["status"], "completed")
        self.assertEqual(final["result"]["changed_files"], ["hello.txt"])
        again = self.bus.report(task["task_id"], claimed["lease_token"], "completed", "done")
        self.assertTrue(again["idempotent"])

    def test_one_active_task_per_project_and_force(self):
        first = self.bus.enqueue("demo", "first")
        with self.assertRaises(DelegationError) as raised:
            self.bus.enqueue("demo", "second")
        self.assertEqual(raised.exception.reason, "project_busy")
        forced = self.bus.enqueue("demo", "third", force=True)
        self.assertEqual(forced["status"], "queued")
        self.assertEqual(self.bus.get(first["task_id"])["status"], "cancelled")

    def test_expire_stale_lease(self):
        task = self.bus.enqueue("demo", "long task")
        claimed = self.bus.claim(task_id=task["task_id"], project="demo")
        with self.bus.store.tx() as db:
            db.execute("UPDATE delegation_tasks SET lease_expires_at=0 WHERE task_id=?", (task["task_id"],))
        self.assertEqual(self.bus.expire_stale(), 1)
        self.assertEqual(self.bus.get(task["task_id"])["status"], "timed_out")

    def test_acceptance_gate_retry_then_success(self):
        task = self.bus.enqueue("demo", "create hello.txt", acceptance=["test -f hello.txt"])
        claimed = self.bus.claim(task_id=task["task_id"], project="demo")
        failed = self.bus.report(
            task["task_id"], claimed["lease_token"], "completed", "wrote it", changed_files=["hello.txt"]
        )
        self.assertFalse(failed["recorded"])
        self.assertEqual(failed["status"], "running")
        self.assertEqual(failed["acceptance_attempts"], 1)
        (self.project / "hello.txt").write_text("hello\n", encoding="utf-8")
        passed = self.bus.report(
            task["task_id"], claimed["lease_token"], "completed", "wrote it", changed_files=["hello.txt"]
        )
        self.assertTrue(passed["recorded"])
        final = self.bus.get(task["task_id"])
        self.assertEqual(final["status"], "completed")
        self.assertTrue(final["result"]["acceptance_passed"])
        self.assertEqual(final["acceptance_attempts"], 2)


class DelegationMCPTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.state = self.root / "state"
        self.state.mkdir()
        self.project = self.root / "demo"
        self.project.mkdir()
        write_json(
            self.state / "projects.json",
            {"default": "demo", "projects": {"demo": {"root": str(self.project), "instructions": [], "tasks": {}}}},
        )
        self.store = Store(self.state / "control.sqlite3", note_instance="test")
        self.projects = Projects(self.state / "projects.json", Path("/"), self.state)
        self.bus = DelegationBus(self.store, self.state, self.projects)

    async def _call(self, client, path, headers, name, arguments):
        response = await client.post(
            path,
            headers=headers,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                  "params": {"name": name, "arguments": arguments}},
        )
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()["result"]
        self.assertFalse(result["isError"], result)
        return json.loads(result["content"][0]["text"])

    def test_local_channel_tools(self):
        task = self.bus.enqueue("demo", "write hello.txt\n")
        token = gc_config.ensure_local_token(self.state)
        port = 48199
        app = build_app(self.state, port, nonce="local-delegation", plugins=[], remote_enabled=False)

        async def exercise():
            async with app.router.lifespan_context(app):
                transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50001))
                async with httpx.AsyncClient(transport=transport, base_url=f"http://127.0.0.1:{port}") as client:
                    headers = {**MCP_HEADERS, "authorization": f"Bearer {token}"}
                    claimed = await self._call(client, "/mcp/local", headers, "get_pending_task",
                                               {"task_id": task["task_id"], "project": "demo"})
                    self.assertTrue(claimed["has_task"])
                    self.assertTrue(claimed["lease_token"])
                    reported = await self._call(client, "/mcp/local", headers, "report_task_done", {
                        "task_id": task["task_id"],
                        "project": "demo",
                        "lease_token": claimed["lease_token"],
                        "status": "completed",
                        "summary": "done",
                        "changed_files": ["hello.txt"],
                    })
                    self.assertTrue(reported["recorded"])

        asyncio.run(exercise())
        self.assertEqual(self.bus.get(task["task_id"])["status"], "completed")

    def test_remote_secret_channel_tools_with_full_trust(self):
        task = self.bus.enqueue("demo", "write hello.txt\n")
        port = 48200
        origin = f"http://127.0.0.1:{port}"
        secret = "test-secret-token-1234567890"
        self.store.sync_links(origin, {"remote-secret": "Remote", "local-cli": "Local CLI"})
        policy = expand_permission_preset("full_trust", connection_id="remote-secret", tasks=(), plugins=(), commands=True)
        self.store.save("demo", policy, 0, self.projects.config["projects"], set(), commands=True)
        app = build_app(
            self.state, port, origin=origin, auth_mode="secret-url", secret_token=secret,
            nonce="remote-delegation", plugins=[], remote_enabled=True,
        )

        async def exercise():
            async with app.router.lifespan_context(app):
                transport = httpx.ASGITransport(app=app, client=("198.51.100.8", 50002))
                async with httpx.AsyncClient(transport=transport, base_url=origin) as client:
                    headers = {**MCP_HEADERS, "origin": "https://gemini.google.com"}
                    claimed = await self._call(client, f"/mcp/{secret}", headers, "get_pending_task",
                                               {"task_id": task["task_id"], "project": "demo"})
                    self.assertTrue(claimed["lease_token"])
                    reported = await self._call(client, f"/mcp/{secret}", headers, "report_task_done", {
                        "task_id": task["task_id"],
                        "project": "demo",
                        "lease_token": claimed["lease_token"],
                        "status": "completed",
                        "summary": "done",
                    })
                    self.assertTrue(reported["recorded"])

        asyncio.run(exercise())
        self.assertEqual(self.bus.get(task["task_id"])["status"], "completed")


    def test_parallel_workers_share_one_project_endpoint(self):
        secret = 'parallel-test-endpoint-' + 'x' * 16
        write_json(self.state / 'secret_url.json', dict(token=secret, project='demo'))
        origin, cid = 'http://127.0.0.1:48200', 'remote-secret:demo'
        self.store.sync_links(origin, {cid: 'Project'})
        self.store.save('demo', expand_permission_preset('readonly', connection_id=cid),
                        0, self.projects.config['projects'], set(), commands=True)
        app = build_app(self.state, 48200, origin=origin, auth_mode='secret-url',
                        secret_token=secret, nonce='test', plugins=[], remote_enabled=True)
        headers = {**MCP_HEADERS, 'origin': 'https://gemini.google.com'}
        path = f'/mcp/{secret}'

        async def exercise():
            async with app.router.lifespan_context(app):
                transport = httpx.ASGITransport(app=app, client=('198.51.100.8', 50002))
                async with httpx.AsyncClient(transport=transport, base_url=origin, headers=headers) as client:
                    async def call(name, **args):
                        return await self._call(client, path, headers, name, args)

                    for width in (2, 4, 8):
                        barrier = asyncio.Barrier(width)
                        grants = []
                        for index in range(width):
                            marker = os.urandom(16).hex()
                            (self.project / f'{index}.txt').write_text(marker)
                            key = os.urandom(12).hex()
                            task = self.bus.enqueue('demo', str(index), expected_cid=cid,
                                                    group='test', width=width, claim_key=key, worktree=self.project)
                            grants.append((task['task_id'], key, marker))

                        async def worker(index):
                            task, key, marker = grants[index]
                            claim = await call('get_pending_task', task_id=task, claim_key=key, project='demo')
                            self.assertEqual(claim['prompt'], str(index))
                            auth = dict(task_id=task, lease_token=claim['lease_token'])
                            result = await call('read_file', path=claim['prompt'] + '.txt', **auth)
                            self.assertEqual(result['content'], marker)
                            await asyncio.wait_for(barrier.wait(), 10)
                            report = await call('report_task_done', status='completed', project='demo',
                                                summary=result['content'], **auth)
                            self.assertTrue(report['recorded'])

                        await asyncio.gather(*(worker(i) for i in range(width)))
                        for task, _, marker in grants:
                            self.assertEqual(self.bus.get(task)['result']['summary'], marker)

        asyncio.run(exercise())


class DelegationCLITests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.state = self.root / "state"
        self.state.mkdir()
        self.project = self.root / "demo"
        self.project.mkdir()
        write_json(
            self.state / "projects.json",
            {"default": "demo", "projects": {"demo": {"root": str(self.project), "instructions": [], "tasks": {}}}},
        )

    def test_ego_rate_limit_before_send(self):
        from unittest.mock import patch
        from gemini_connect.delegate_browser import HumanBlock

        write_json(self.state / 'runtime.json', {'port': 48199})
        output = io.StringIO()
        with patch_env({'GEMINI_CONNECT_STATE_DIR': str(self.state)}), contextlib.redirect_stdout(output), patch(
            'gemini_connect.delegate_ego._invoke', side_effect=HumanBlock('rate_limited')
        ), self.assertRaises(SystemExit) as stopped:
            cli.main(['delegate', '--project', 'demo', '--browser', 'ego', '--json', '--prompt', 'task'])
        self.assertEqual(stopped.exception.code, 15)
        self.assertEqual(json.loads(output.getvalue())['status'], 'rate_limited')

    def test_ego_dispatch_continue_and_finish(self):
        from unittest.mock import patch

        write_json(self.state / 'runtime.json', {'port': 48199})
        bus = DelegationBus(Store(self.state / 'control.sqlite3'), self.state)
        record = dict(spaceId=5, name='test', label='p1', chatUrl='https://gemini.google.com/app/abc')

        def invoke(action, session, **inputs):
            if action == 'finish':
                self.assertEqual(session['spaceId'], 5)
                return {'finished': True}
            self.assertEqual(action, 'send')
            self.assertNotIn('private content', inputs['prompt'])
            task = bus.claim(inputs['taskId'], 'demo')
            self.assertEqual(bool(session), task['prompt'].endswith('retry'))
            bus.report(inputs['taskId'], task['lease_token'], 'completed', 'ok')
            return record.copy()

        def run(*args):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                cli.main(['delegate', '--project', 'demo', '--browser', 'ego', '--json', *args])
            return json.loads(output.getvalue())

        with patch_env({'GEMINI_CONNECT_STATE_DIR': str(self.state)}), patch(
            'gemini_connect.delegate_ego._invoke', side_effect=invoke
        ):
            first = run('--prompt', 'private content')
            second = run('--continue', first['task_id'], '--prompt', 'private content retry')
            self.assertNotEqual(first['task_id'], second['task_id'])
            self.assertEqual(first['chat_url'], second['chat_url'])
            self.assertEqual(second['summary'], 'ok')
            self.assertTrue(run('--finish', second['task_id'])['ok'])
            self.assertEqual(len(bus.list_recent()), 2)

    def test_delegate_no_wait_queues_task(self):
        output = io.StringIO()
        with patch_env({"GEMINI_CONNECT_STATE_DIR": str(self.state)}), contextlib.redirect_stdout(output):
            cli.main(["delegate", "--project", "demo", "--prompt", "queued task", "--no-wait", "--json"])
        payload = json.loads(output.getvalue())
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["status"], "queued")
        self.assertEqual(payload["connector"], "Gemini Connect")
        self.assertNotIn("/mcp/", output.getvalue())
        store = Store(self.state / "control.sqlite3")
        bus = DelegationBus(store, self.state, Projects(self.state / "projects.json", Path("/"), self.state))
        tasks = bus.list_recent()
        self.assertEqual(tasks[0]["task_id"], payload["task_id"])
        self.assertEqual(tasks[0]["status"], "queued")

    def test_delegate_no_wait_uses_project_connector_name(self):
        from gemini_connect import connector_store

        connector_store.write_connector(self.state, "demo", {"name": "Gemini Connect · demo"})
        output = io.StringIO()
        with patch_env({"GEMINI_CONNECT_STATE_DIR": str(self.state)}), contextlib.redirect_stdout(output):
            cli.main(["delegate", "--project", "demo", "--prompt", "queued task", "--no-wait", "--json"])
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["connector"], "Gemini Connect · demo")
        self.assertIn("Gemini Connect · demo", payload["next"])

    def test_delegate_accepts_fresh_tab_and_new_chat_flags(self):
        output = io.StringIO()
        with patch_env({"GEMINI_CONNECT_STATE_DIR": str(self.state)}), contextlib.redirect_stdout(output):
            cli.main([
                "delegate", "--project", "demo", "--prompt", "queued task",
                "--no-wait", "--json", "--fresh-tab", "--new-chat",
            ])
        self.assertTrue(json.loads(output.getvalue())["ok"])


class _patch_env:
    def __init__(self, values):
        self.values = values
        self.old = {}

    def __enter__(self):
        for key, value in self.values.items():
            self.old[key] = os.environ.get(key)
            os.environ[key] = value
        return self

    def __exit__(self, exc_type, exc, tb):
        for key, value in self.old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        return False


def patch_env(values):
    return _patch_env(values)


if __name__ == "__main__":
    unittest.main()
