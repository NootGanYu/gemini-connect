"""Real Git checkouts, isolated MCP and owner state. No external account or browser."""
import argparse
import asyncio
from contextlib import asynccontextmanager, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import httpx

from gemini_connect import cli, connector_store, delegate_ego, native_host, workspace_access, workspace_init, workspace_probe
from gemini_connect.control_store import Store
from gemini_connect.delegation import DelegationBus
from gemini_connect.owner_auth import ensure_secret_url_token
from gemini_connect.project_registry import Projects
from gemini_connect.service import build_app
from gemini_connect.settings import write_json


@unittest.skipUnless(shutil.which('git'), 'requires Git')
class WorktreeAccessTests(unittest.IsolatedAsyncioTestCase):
    origin = 'https://worktrees.example.test'
    cid = 'remote-secret:demo'

    def git(self, *args):
        subprocess.run(['git', '-C', self.main, *args], check=True, capture_output=True)

    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.main = self.base / 'main'
        self.a, self.b = self.base / 'feature one', self.base / 'feature-two'
        self.main.mkdir()
        self.git('init', '-q')
        (self.main / 'file.txt').write_bytes(b'original\n')
        self.git('add', 'file.txt')
        self.git('-c', 'user.name=Fixture', '-c', 'user.email=test@example.invalid',
                 '-c', 'commit.gpgsign=false', 'commit', '-qm', '初始化工作树测试仓库')
        for tree in (self.a, self.b):
            self.git('worktree', 'add', '-q', '--detach', tree)
        for tree in (self.main, self.a, self.b):
            (tree / 'file.txt').write_bytes((tree.name + '\n').encode())
        (self.a / 'only.txt').write_text('untracked')
        self.state = self.base / 'state'
        self.registry = self.state / 'projects.json'
        other = self.base / 'other'
        other.mkdir()
        self.projects = {k: dict(root=str(p), instructions=[], tasks={})
                         for k, p in [('other', other), ('demo', self.main)]}
        write_json(self.registry, dict(default='other', projects=self.projects))
        ensure_secret_url_token(self.state)
        self.token = connector_store.ensure_project_token(self.state, 'demo')
        connector_store.write_connector(self.state, 'demo', {'name': 'Demo'})
        self.dialog = self.enterContext(patch('gemini_connect.workspace_access.confirm', return_value='cancelled'))
        self.enterContext(patch.object(native_host, 'health', return_value=(self.origin, {})))
        self.web = self.enterContext(patch('gemini_connect.connector_setup.prepare_web_connector', return_value={'ok': True}))
        self.finish = self.enterContext(patch.object(workspace_probe, 'finish'))
        self.dispatch = self.enterContext(patch.object(workspace_probe, 'dispatch'))

    @asynccontextmanager
    async def running(self):
        app = build_app(self.state, 48324, self.origin, nonce='fixture', plugins=[], auth_mode='secret-url')
        self.store = Store(self.state / 'control.sqlite3')
        self.bus = DelegationBus(self.store, self.state, Projects(self.registry, self.base, self.state))
        async with app.router.lifespan_context(app):
            reply = native_host.dispatch(dict(v=1, op='policy.applyPreset', projectId='demo',
                                             connectionId=self.cid, preset='readonly', revision=0), self.state)
            self.assertTrue(reply['ok'], reply.get('error'))
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=self.origin,
                                         headers={'accept': 'application/json, text/event-stream'}) as client:
                self.client = client
                yield

    async def check(self, tree, action=None, project=None, **overrides):
        args = dict(workspace=tree, host='codex-app-queue', project=project, browser='ego',
                    require='read', cdp_port=9222, task_id=None, action=action,
                    command='workspace-init' if action else 'readiness')
        return await asyncio.to_thread(workspace_init.execute, self.state, argparse.Namespace(**(args | overrides)))

    async def test_linked_roots_are_not_new_projects_or_general_overlaps(self):
        before = self.registry.read_bytes()
        async with self.running():
            for tree in (self.main, self.a, self.b):
                for project in (None, 'demo'):
                    result = await self.check(tree, project=project)
                    self.assertEqual(result['blockers'], ['probe_required'], result)
                    self.assertEqual(result['project'], 'demo')
                    self.assertEqual(result['cid'], self.cid)
                    self.assertEqual(result['registeredRoot'], str(self.main))
                    self.assertEqual(result['root'], str(tree))
                    self.assertEqual(result['worktree'], str(tree))
                    self.assertEqual(result['effective']['read'], 'allow')
                    for key in ('write', 'command', 'push', 'delete', 'power'):
                        self.assertEqual(result['effective'][key], 'deny')
            child = self.a / 'src'
            child.mkdir()
            for tree, project, reason in [(self.a, 'other', 'project_mismatch'),
                                          (self.a, 'new', 'project_mismatch'),
                                          (child, None, 'workspace_subdirectory'),
                                          (self.base / 'absent', None, 'workspace_missing')]:
                result = await self.check(tree, 'prepare', project)
                self.assertEqual(result['status'], 'needs_human')
                self.assertEqual(result['reason'], reason)
                self.assertTrue(result['hint'])
                self.assertFalse(result['sent'])
            self.assertEqual(self.registry.read_bytes(), before)
            self.assertEqual(connector_store.project_token(self.state, 'demo'), self.token)
            self.dialog.assert_not_called()
            self.web.assert_not_called()
            self.dispatch.assert_not_called()

    async def test_ambiguous_and_stale_worktrees_fail_closed(self):
        self.projects['other']['root'] = str(self.b)
        write_json(self.registry, dict(default='other', projects=self.projects))
        async with self.running():
            for project in (None, 'demo', 'other'):
                result = await self.check(self.a, project=project)
                self.assertEqual(result['reason'], 'ambiguous_worktree')
            self.dialog.assert_not_called()

    async def test_stale_record_not_treated_as_an_unregistered_folder(self):
        async with self.running():
            self.a.rename(self.base / 'moved')
            self.a.mkdir()
            result = await self.check(self.a, 'prepare')
            self.assertEqual(result['reason'], 'worktree_stale', result)
            self.assertEqual(result['changes'], [])
            self.dialog.assert_not_called()
            self.web.assert_not_called()

    async def test_replaced_checkout_with_independent_git_directory_is_rejected(self):
        self.a.rename(self.base / 'moved')
        self.a.mkdir()
        subprocess.run(['git', 'init', '-q', self.a], check=True)
        (self.a / 'fixture.txt').write_text('outside project')
        async with self.running():
            result = await self.check(self.a, 'prepare')
            self.assertEqual(result['reason'], 'worktree_stale', result)
            self.dialog.assert_not_called()
            await self.assert_outside_project(self.a)
            self.assertEqual((await self.mcp('read_lines', worktree=str(self.b), path='file.txt'))['text'],
                             self.b.name + '\n')

    async def assert_outside_project(self, tree):
        for name, args in [('read_file', dict(path=str(tree / 'fixture.txt'))),
                           ('read_lines', dict(project='demo', worktree=str(tree), path='fixture.txt')),
                           ('git_read', dict(repo_path=str(tree), action='status'))]:
            with self.subTest(tool=name):
                await self.mcp(name, reject=True, **args)
        self.assertNotIn(tree, self.bus.projects.checkouts(self.main))

    async def test_replaced_nested_checkout_is_not_readable_via_parent(self):
        nested = self.main / 'nested'
        self.git('worktree', 'add', '-q', '--detach', nested)
        nested.rename(self.base / 'detached')
        nested.mkdir()
        subprocess.run(['git', 'init', '-q', nested], check=True)
        (nested / 'fixture.txt').write_text('outside project')
        async with self.running():
            await self.assert_outside_project(nested)
            await self.mcp('read_lines', path='nested/fixture.txt', reject=True)
            for include in (False, True):
                matches = await self.mcp('search_files', query='outside project', mode='text', include_ignored=include)
                self.assertEqual(matches['matches'], [])
                await self.mcp('search_files', query='fixture', under='nested', include_ignored=include, reject=True)
            self.assertEqual((await self.check(self.main))['blockers'], ['probe_required'])

    async def test_nested_git_repository_inside_project_is_accessible(self):
        nested = self.main / 'nested'
        nested.mkdir()
        subprocess.run(['git', 'init', '-q', nested], check=True)
        (nested / 'nested.txt').write_text('nested\n')
        subprocess.run(['git', '-C', nested, 'add', 'nested.txt'], check=True)
        subprocess.run(['git', '-C', nested, '-c', 'user.name=Fixture', '-c', 'user.email=test@example.invalid',
                        '-c', 'commit.gpgsign=false', 'commit', '-qm', 'nested repo'], check=True)
        sub = self.main / 'src'
        sub.mkdir()
        (sub / 'untracked.txt').write_text('x')
        async with self.running():
            status = await self.mcp('git_read', repo_path=str(nested), action='status')
            self.assertEqual(status['repo_path'], str(nested))
            self.assertEqual(status['exit_code'], 0)
            log = await self.mcp('git_read', repo_path=str(nested), action='log', args=['--oneline'])
            self.assertIn('nested repo', log['stdout'])
            sub_status = await self.mcp('git_read', repo_path=str(sub), action='status')
            self.assertEqual(sub_status['repo_path'], str(sub))
            self.assertEqual(sub_status['exit_code'], 0)
            self.assertIn('Untracked files', sub_status['stdout'])

    async def test_linked_checkout_registration_can_access_primary_and_sibling(self):
        self.projects['demo']['root'] = str(self.a)
        write_json(self.registry, dict(default='other', projects=self.projects))
        async with self.running():
            for tree in (self.main, self.a, self.b):
                result = await self.check(tree)
                self.assertEqual(result['registeredRoot'], str(self.a))
                self.assertEqual(result['worktree'], str(tree))
                self.assertEqual((await self.mcp('read_lines', worktree=str(tree), path='file.txt'))['text'],
                                 tree.name + '\n')

    async def test_linked_record_requires_a_distinct_git_admin_directory(self):
        self.a.rename(self.base / 'moved')
        self.a.mkdir()
        (self.a / '.git').write_text(f'gitdir: {self.main / ".git"}\n')
        (self.a / 'fixture.txt').write_text('outside project')
        async with self.running():
            self.assertEqual((await self.check(self.a)).get('reason'), 'worktree_stale')
            await self.assert_outside_project(self.a)

    async def test_wrong_backlink_does_not_grant_an_unrelated_checkout(self):
        self.a.rename(self.base / 'moved')
        self.a.mkdir()
        shutil.copyfile(self.b / '.git', self.a / '.git')
        (self.a / 'fixture.txt').write_text('unrelated')
        async with self.running():
            self.assertEqual((await self.check(self.a))['reason'], 'worktree_stale')
            await self.assert_outside_project(self.a)

    async def test_broken_project_is_isolated_but_its_root_stays_reserved(self):
        other = self.base / 'container' / 'broken'
        other.mkdir(parents=True)
        self.projects['other']['root'] = str(other)
        write_json(self.registry, dict(default='other', projects=self.projects))
        (other / '.git').write_text('gitdir: missing\n')
        async with self.running():
            self.assertEqual((await self.check(self.main))['blockers'], ['probe_required'])
            self.assertEqual((await self.check(self.a))['project'], 'demo')
            self.assertEqual((await self.mcp('read_file', path='file.txt'))['content'], 'main\n')
            self.assertEqual((await self.check(other, 'prepare'))['reason'], 'worktree_stale')
            child = other / 'child'
            child.mkdir()
            self.assertEqual((await self.check(child, 'prepare'))['reason'], 'worktree_stale')
            self.assertEqual((await self.check(other.parent, 'prepare'))['reason'], 'overlap')
            self.dialog.assert_not_called()

    async def assert_registration_conflict(self, root, reason):
        before = self.registry.read_bytes()
        result = await self.check(root, 'prepare')
        self.assertEqual(result.get('reason'), reason, result.get('blockers'))
        self.assertFalse(result['changes'])
        reply = await asyncio.to_thread(native_host.dispatch, dict(
            v=1, op='projects.add', path=str(root), name='candidate'), self.state)
        self.assertFalse(reply['ok'])
        self.assertEqual(reply['error']['code'], 'project_conflict')
        self.assertEqual(self.registry.read_bytes(), before)
        self.dialog.assert_not_called()
        self.web.assert_not_called()

    def new_repository(self, checkout):
        repo = self.base / 'candidate'
        subprocess.run(['git', 'clone', '-q', '--local', '--no-hardlinks', self.main, repo], check=True)
        subprocess.run(['git', '-C', repo, 'worktree', 'add', '-q', '--detach', checkout], check=True)
        return repo

    async def test_new_checkout_under_stale_directory_cannot_register(self):
        self.a.rename(self.base / 'moved')
        candidate = self.new_repository(self.a / 'inner')
        async with self.running():
            await self.assert_registration_conflict(candidate, 'overlap')

    async def test_new_checkout_containing_stale_directory_cannot_register(self):
        outer = self.base / 'outer'
        self.git('worktree', 'add', '-q', '--detach', outer / 'old')
        outer.rename(self.base / 'moved')
        candidate = self.new_repository(outer)
        async with self.running():
            await self.assert_registration_conflict(candidate, 'overlap')

    async def test_candidate_stale_checkout_cannot_shadow_an_existing_project(self):
        candidate = self.new_repository(self.base / 'stale')
        (self.base / 'stale').rename(self.base / 'moved')
        self.projects['other']['root'] = str(self.base / 'stale' / 'other')
        Path(self.projects['other']['root']).mkdir(parents=True)
        write_json(self.registry, dict(default='other', projects=self.projects))
        async with self.running():
            await self.assert_registration_conflict(candidate, 'overlap')

    @unittest.skipUnless(hasattr(os, 'O_NOFOLLOW') and hasattr(os, 'O_DIRECTORY'),
                         'safe probes require directory descriptors')
    async def test_refresh_preserves_error_without_registration_metadata(self):
        async with self.running():
            def inspect(*args, **kwargs):
                if kwargs.get('authorize'):
                    return workspace_access._result(self.a, 'demo', 'offline')
                return workspace_access.access(*args, **kwargs)
            with patch.object(workspace_init, 'access', side_effect=inspect):
                result = await self.check(self.a, 'prepare', require='write')
                self.assertEqual(result['blockers'], ['offline'])
                self.assertEqual(result['registeredRoot'], str(self.main))
            self.dispatch.assert_not_called()

    @unittest.skipUnless(hasattr(os, 'O_NOFOLLOW') and hasattr(os, 'O_DIRECTORY'),
                         'safe probes require directory descriptors')
    async def test_refresh_rejects_an_explicit_registration_change(self):
        async with self.running():
            def inspect(*args, **kwargs):
                if kwargs.get('authorize'):
                    return dict(registeredRoot=str(self.b), blockers=[], effective={})
                return workspace_access.access(*args, **kwargs)
            with patch.object(workspace_init, 'access', side_effect=inspect):
                result = await self.check(self.a, 'prepare', require='write')
                self.assertEqual(result['blockers'], ['registration_changed'])
            self.dispatch.assert_not_called()

    async def test_registration_recheck_after_lock_distinguishes_offline_from_move(self):
        async with self.running():
            initial = await asyncio.to_thread(workspace_access.access, self.state, self.a, 'demo', 'read')
            self.assertEqual(initial['registeredRoot'], str(self.main))
            for error, update in [
                ('offline', workspace_access._result(self.a, 'demo', 'offline')),
                ('registration_changed', dict(initial, registeredRoot=str(self.b))),
            ]:
                with patch.object(workspace_init, 'access', side_effect=[initial.copy(), update]):
                    result = await self.check(self.a, 'prepare', project='demo')
                    self.assertEqual(result['blockers'][0], error)
                    self.assertEqual(result['nextAction'], 'needs_human')
                    self.assertFalse(result['sent'])
            self.web.assert_not_called()
            self.dispatch.assert_not_called()

    async def test_missing_git_rejects_descendants_of_external_worktree(self):
        child = self.a / 'src' / 'pkg'
        child.mkdir(parents=True)
        async with self.running():
            with patch.dict(os.environ, GEMINI_GIT_BIN=str(self.base / 'unavailable-git')):
                await self.assert_registration_conflict(child, 'git_unavailable')
                self.assertEqual((await self.check(self.main))['project'], 'demo')
                self.assertEqual((await self.check(self.base / 'other'))['project'], 'other')
            self.dialog.assert_not_called()
            self.web.assert_not_called()

    async def test_missing_git_cannot_turn_a_worktree_into_a_new_registration(self):
        async with self.running():
            with patch.dict(os.environ, GEMINI_GIT_BIN=str(self.base / 'unavailable-git')):
                result = await self.check(self.a, 'prepare')
                self.assertEqual(result['reason'], 'git_unavailable')
                self.assertTrue(result['hint'])
            self.dialog.assert_not_called()

    async def mcp(self, name, *, reject=False, **args):
        resp = await self.client.post('/mcp/' + self.token, headers={'accept': 'application/json, text/event-stream'},
            json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': name, 'arguments': args}})
        result = resp.json()['result']
        self.assertEqual(result['isError'], reject, result['content'][0]['text'][:250])
        if reject:
            return result['content'][0]['text']
        return result.get('structuredContent') or json.loads(result['content'][0]['text'])

    async def complete_probe(self, tree, *, prepared=None, **options):
        loop = asyncio.get_running_loop()

        def simulate_browser(directory, run, port):
            def call(name, **arguments):
                return asyncio.run_coroutine_threadsafe(self.mcp(name, **arguments), loop).result(10)
            job = call('get_pending_task', task_id=run['task_id'], project='demo')
            if tree != self.main:
                self.assertEqual(job['worktree'], str(tree))
                target = dict(path=run['path'], worktree=job['worktree'], project='demo')
                lines = call('read_lines', **target)
                answer = lines['text']
                if run['required'] == 'write':
                    pending = call('apply_patch', **target, expected_sha256=lines['sha256'],
                                   edits=[dict(old_text=answer, new_text=answer + '-ok')])
                    self.assertEqual(pending['status'], 'pending')
                    reply = native_host.dispatch(dict(v=1, op='approvals.decide', id=pending['id'],
                                                      decision='allow_once'), self.state)
                    self.assertTrue(reply['ok'])
                    with patch.dict(os.environ, GEMINI_CONNECT_APPROVAL_WAIT_SECONDS='5'):
                        call('approval_status', id=pending['id'])
                    self.assertEqual(call('read_lines', **target)['text'], answer + '-ok')
            else:
                answer = call('read_file', path=run['path'])['content']
            call('report_task_done', task_id=job['task_id'], project='demo', lease_token=job['lease_token'],
                 status='completed', summary=answer)

        self.dispatch.side_effect = simulate_browser
        prepared = prepared or await self.check(tree, 'prepare', **options)
        self.assertEqual(prepared['status'], 'prepared', prepared)
        task = prepared['task_id']
        self.assertEqual((await self.check(tree, 'prepare', **options))['task_id'], task)
        report = await self.check(tree, 'verify', task_id=task, **options)
        self.assertEqual(report['status'], 'awaiting_notification', report)
        output = self.base / 'job.output'
        write_json(output, report)
        wrong = self.b if tree != self.b else self.a
        notification = dict(task_id=task, background_id='job', output=output, **options)
        self.assertFalse((await self.check(wrong, 'consume', **notification))['ok'])
        result = await self.check(tree, 'consume', **notification)
        self.assertTrue(result['ok'] and result['probeCleaned'], result)
        return result

    @unittest.skipUnless(hasattr(os, 'O_NOFOLLOW'), 'safe probes require directory descriptors')
    async def test_earlier_read_checkpoint_preserves_later_write_proof(self):
        async with self.running():
            reply = native_host.dispatch(dict(v=1, op='policy.applyPreset', projectId='demo',
                                              connectionId=self.cid, preset='standard', revision=1), self.state)
            self.assertTrue(reply['ok'])
            first = await self.check(self.a, 'prepare', host='A')
            self.assertEqual(first['status'], 'prepared')
            write = await self.complete_probe(self.b, host='B', require='write')
            self.assertTrue(write['writeProof']['evidence']['write'])
            read = await self.complete_probe(self.a, host='A', prepared=first)
            self.assertEqual(read['task_id'], first['task_id'])
            for tree in (self.main, self.b, self.a):
                result = await self.check(tree, host='B', require='write')
                self.assertTrue(result['ok'], result['blockers'])
                self.assertEqual(result['writeProof'], write['writeProof'])
            self.assertEqual(self.dispatch.call_count, 2)

    @unittest.skipUnless(hasattr(os, 'O_NOFOLLOW'), 'safe probes require directory descriptors')
    async def test_reuse_verified_main_across_worktrees_without_a_second_probe(self):
        async with self.running():
            first = await self.complete_probe(self.main)
            await self.assert_reuse(first)

    @unittest.skipUnless(hasattr(os, 'O_NOFOLLOW'), 'safe probes require directory descriptors')
    async def test_probe_on_linked_tree_is_audited_and_reusable_in_both_directions(self):
        async with self.running():
            first = await self.complete_probe(self.a)
            await self.assert_reuse(first)

    @unittest.skipUnless(hasattr(os, 'O_NOFOLLOW'), 'safe probes require directory descriptors')
    async def test_missing_write_prepares_only_that_capability_with_existing_connector(self):
        async with self.running():
            await self.complete_probe(self.main)
            self.dialog.return_value = 'approved'
            pending = await self.check(self.a, 'prepare', require='write')
            self.assertEqual(pending['status'], 'prepared', pending)
            self.assertEqual(pending['effective']['write'], 'ask')
            self.assertEqual(pending['effective']['command'], 'deny')
            self.assertEqual(pending['verified'], dict(read='passed', write='not_tested'))
            again = await self.check(self.a, 'prepare', require='write')
            self.assertEqual(again['task_id'], pending['task_id'])
            self.assertTrue((await self.check(self.b))['ok'])
            self.dialog.assert_called_once()
            self.web.assert_called_once()
            self.dispatch.assert_called_once()

    async def assert_reuse(self, first):
        for tree in (self.main, self.a, self.b):
            self.assertFalse(list(tree.glob('gc-probe-*')))
            for op in (None, 'prepare'):
                result = await self.check(tree, op)
                self.assertTrue(result['ok'], result)
                self.assertEqual(result['nextAction'], 'delegate')
                self.assertEqual(result['task_id'], first['task_id'])
                self.assertEqual(result['root'], str(tree))
                self.assertFalse(result['sent'])
        self.assertEqual((await self.check(self.a, host='other'))['blockers'], ['host_resume_unverified'])
        self.assertFalse((await self.check(self.a, browser='cdp'))['workspaceReady'])
        self.assertFalse((await self.check(self.a, require='write'))['ok'])
        self.assertEqual(json.loads(self.registry.read_text())['default'], 'other')
        self.assertEqual(connector_store.project_token(self.state, 'demo'), self.token)
        self.assertEqual(len(self.bus.list_recent()), 1)
        self.dialog.assert_not_called()
        self.web.assert_called_once()
        self.dispatch.assert_called_once()

    def delegate(self, tree, *options, rejected=False):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = 0
            try:
                cli.main(['delegate', '--workspace', str(tree), '--project', 'demo',
                          '--host', 'codex-app-queue', '--require', 'read', '--browser', 'ego',
                          '--json', *options])
            except SystemExit as exc:
                code = exc.code
        result = json.loads(out.getvalue() or err.getvalue())
        self.assertEqual(code != 0, rejected, result)
        return result

    @unittest.skipUnless(hasattr(os, 'O_NOFOLLOW'), 'safe probes require directory descriptors')
    async def test_cli_receipt_and_legacy_queue_bind_the_selected_checkout(self):
        self.enterContext(patch.dict(os.environ, GEMINI_CONNECT_STATE_DIR=str(self.state),
                                     GEMINI_BRIDGE_STATE_DIR=str(self.state)))
        loop = asyncio.get_running_loop()

        async def respond(task_id):
            job = await self.mcp('get_pending_task', task_id=task_id, project='demo')
            self.assertEqual(job['worktree'], str(self.a))
            text = (await self.mcp('read_file', path='only.txt'))['content']
            diff = await self.mcp('git_read', repo_path=job['repo_path'], action='diff')
            self.assertIn('+' + self.a.name, diff['stdout'])
            await self.mcp('report_task_done', task_id=task_id, project='demo',
                           lease_token=job['lease_token'], status='completed', summary=text)

        def send(action, **inputs):
            self.assertEqual(action, 'send')
            asyncio.run_coroutine_threadsafe(respond(inputs['taskId']), loop).result(12)
            return dict(spaceId=5, name='test', label='p1', chatUrl='https://gemini.google.com/app/abc')

        async with self.running():
            write_json(self.state / 'runtime.json', {'port': 1})
            await self.complete_probe(self.main)
            web = self.enterContext(patch.object(delegate_ego, '_invoke', side_effect=send))
            session = ('--session-id', 'session-A')
            prepared = await asyncio.to_thread(self.delegate, self.a, *session, '--receipt', 'prepare',
                                               '--plan-ref', 'plan-1')
            request = (*session, '--request-id', prepared['request_id'])
            wrong = await asyncio.to_thread(self.delegate, self.b, *request, '--receipt', 'status', rejected=True)
            self.assertEqual(wrong['reason'], 'unknown_request')
            web.assert_not_called()
            result = await asyncio.to_thread(self.delegate, self.a, *request, '--wait', '--prompt', 'review',
                                             '--acceptance', 'test -f only.txt', '--max-acceptance-attempts', '1')
            self.assertEqual(result['status'], 'completed')
            self.assertTrue(result['acceptance_passed'])
            self.assertEqual(result['summary'], 'untracked')
            self.assertEqual(result['worktree'], str(self.a))
            self.assertEqual(self.bus.get(result['task_id'])['worktree'], str(self.a))
            queued = await asyncio.to_thread(self.delegate, self.b, '--no-browser', '--prompt', 'review')
            self.assertEqual(queued['checkout'], str(self.b))
            self.assertEqual(self.bus.get(queued['task_id'])['worktree'], str(self.b))
            self.bus.cancel(queued['task_id'])
            web.assert_called_once()
            self.dispatch.assert_called_once()

    async def test_delegated_read_and_diff_follow_the_claim_without_changing_defaults(self):
        async with self.running():
            for tree in (self.main, self.a, self.b):
                task = self.bus.enqueue('demo', 'check', expected_cid=self.cid, worktree=tree)
                claim = await self.mcp('get_pending_task', task_id=task['task_id'], project='demo')
                self.assertEqual(claim['worktree'], str(tree))
                scope = await self.mcp('file_access_scope')
                self.assertEqual(scope['checkout'], str(tree))
                self.assertEqual(scope['file_tools_relative_to'], str(tree))
                self.assertEqual((await self.mcp('read_file', path='file.txt'))['content'], tree.name + '\n')
                self.assertIn(tree.name, (await self.mcp('read_lines', path='file.txt'))['text'])
                diff = await self.mcp('git_read', repo_path='.', action='diff')
                self.assertIn('+' + tree.name, diff['stdout'])
                await self.mcp('read_file', path='only.txt', reject=tree != self.a)
                if tree != self.main:
                    await self.mcp('read_lines', path='file.txt', worktree=str(self.main), reject=True)
                    await self.mcp('git_read', repo_path=str(self.main), action='diff', reject=True)
                await self.mcp('write_file', path=str(tree / 'forbidden'), content='x', reject=True)
                await self.mcp('run_command', command='echo forbidden', worktree=str(tree), reject=True)
                self.assertFalse((tree / 'forbidden').exists())
                await self.mcp('report_task_done', task_id=claim['task_id'], project='demo',
                               lease_token=claim['lease_token'], status='completed', summary='done')
                self.assertEqual((await self.mcp('read_file', path='file.txt'))['content'], 'main\n')

    async def test_shared_connection_cannot_silently_redirect_mutations(self):
        async with self.running():
            task = self.bus.enqueue('demo', 'review', expected_cid=self.cid, worktree=self.a)
            await self.mcp('get_pending_task', task_id=task['task_id'], project='demo')
            for tool, args in [('write_file', dict(path='forbidden', content='x')),
                               ('run_command', dict(command='echo forbidden')),
                               ('git_exec', dict(subcommand='add', repo_path='.', args=['--', 'file.txt']))]:
                error = await self.mcp(tool, reject=True, **args)
                self.assertIn('worktree', error.lower())
            self.bus.cancel(task['task_id'])

    async def test_pending_approval_does_not_transfer_to_a_new_claim_on_the_same_path(self):
        async with self.running():
            reply = native_host.dispatch(dict(v=1, op='policy.applyPreset', projectId='demo',
                                              connectionId=self.cid, preset='standard', revision=1), self.state)
            self.assertTrue(reply['ok'], reply.get('error'))
            first = self.bus.enqueue('demo', 'write', expected_cid=self.cid, worktree=self.a)
            await self.mcp('get_pending_task', task_id=first['task_id'], project='demo')
            pending = await self.mcp('write_file', path=str(self.a / 'later.txt'), content='denied')
            self.assertEqual(pending['status'], 'pending')
            self.bus.cancel(first['task_id'])
            second = self.bus.enqueue('demo', 'review', expected_cid=self.cid, worktree=self.a)
            await self.mcp('get_pending_task', task_id=second['task_id'], project='demo')
            decided = native_host.dispatch(dict(v=1, op='approvals.decide', id=pending['id'],
                                                decision='allow_once'), self.state)
            self.assertTrue(decided['ok'], decided.get('error'))
            async with asyncio.timeout(5):
                while True:
                    with self.store.tx() as db:
                        status = db.execute('SELECT status FROM approvals WHERE id=?', (pending['id'],)).fetchone()[0]
                    if status not in ('approved', 'running'):
                        break
                    await asyncio.sleep(.05)
            self.assertEqual(status, 'stale')
            self.assertFalse((self.a / 'later.txt').exists())
            self.bus.cancel(second['task_id'])

    async def test_removed_target_does_not_fall_back_before_or_after_claim(self):
        async with self.running():
            task = self.bus.enqueue('demo', 'test', expected_cid=self.cid, worktree=self.a)
            await self.mcp('get_pending_task', task_id=task['task_id'], project='demo')
            self.git('worktree', 'remove', '--force', self.a)
            for tool, args in [('read_file', {'path': 'file.txt'}), ('read_lines', {'path': 'file.txt'}),
                               ('git_read', {'repo_path': '.', 'action': 'diff'})]:
                error = await self.mcp(tool, reject=True, **args)
                self.assertIn('worktree', error.lower())
            self.git('worktree', 'add', '-q', '--detach', self.a)
            await self.mcp('read_lines', path='file.txt', reject=True)
            self.bus.cancel(task['task_id'])
            task = self.bus.enqueue('demo', 'test', expected_cid=self.cid, worktree=self.b)
            self.b.rename(self.base / 'moved')
            await self.mcp('get_pending_task', task_id=task['task_id'], project='demo', reject=True)
