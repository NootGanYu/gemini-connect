"""A single authenticated project connection serves all workers in each case."""
import asyncio
import secrets
import unittest

import test_delegation_probe as probe
from gemini_connect import parallel
from gemini_connect.delegate_lifecycle import Target
from gemini_connect.delegate_recovery import Receipts
from gemini_connect.delegation import DelegationError
from mcp.server.fastmcp.exceptions import ToolError


class ParallelTests(unittest.IsolatedAsyncioTestCase):
    call = probe.DelegationProbeTests.call
    grant = probe.DelegationProbeTests.grant

    def setUp(self):
        probe.DelegationProbeTests.setUp(self)
        self.bus.cancel(self.task)
        self.grant(preset='full_trust')
        self.root = self.file.parents[1]
        self.book = Receipts(self.bus, Target(self.root, 'demo', 'desktop'), 'original-chat')

    def enqueue(self, i, width=2, **options):
        key = secrets.token_hex(12)
        task = self.bus.enqueue('demo', f'Only slot {i}', expected_cid=probe.CID, group='batch',
                                width=width, claim_key=key, worktree=self.root, **options)
        return dict(task_id=task['task_id'], claim_key=key, project='demo')

    async def claim(self, initial):
        grant = await self.call('get_pending_task', **initial)
        return {k: grant[k] for k in ('task_id', 'lease_token')}

    async def test_non_parallel_optional_task_fields_use_normal_route(self):
        task = self.bus.enqueue('demo', 'ordinary task', expected_cid=probe.CID)
        lease = self.bus.claim(task['task_id'], project='demo', bound_cid=probe.CID)['lease_token']
        args = dict(path=probe.PATH, task_id=task['task_id'], lease_token=lease)
        self.assertIsNone(parallel.route(self.bus, probe.CID, 'read_file', dict(args)))
        result = await self.call('read_file', **args)
        self.assertEqual(result['content'], probe.ANSWER)

    async def test_active_group_rejects_calls_without_valid_slot(self):
        await self.claim(self.enqueue(1))
        for bad in ({}, {'task_id': 'missing'}, {'task_id': 'missing', 'lease_token': 'wrong'}):
            with self.assertRaises(PermissionError) as err:
                await self.call('read_file', path=probe.PATH, **bad)
            self.assertEqual(str(err.exception), 'An explicit parallel task_id and lease_token are required.')

    async def test_interleaved_and_out_of_order(self):
        for width in (2, 4, 8):
            inputs = [self.enqueue(i, width) for i in range(width)]
            with self.assertRaises(DelegationError):
                self.enqueue(width, width)
            with self.assertRaises(DelegationError):
                self.bus.enqueue('demo', 'overwrite', force=True)
            grants = await asyncio.gather(*(self.claim(item) for item in inputs))
            markers = [secrets.token_hex(16) for _ in inputs]
            for i, value in enumerate(markers):
                (self.root / f'{i}.txt').write_text(value)
            reads = await asyncio.gather(*(self.call('read_file', path=f'{i}.txt', **g)
                                           for i, g in enumerate(grants)))
            self.assertEqual([r['content'] for r in reads], markers)
            for i in reversed(range(width)):
                grant = grants[i]
                await self.call('report_task_done', project='demo', status='completed',
                                summary=reads[i]['content'], **grant)
                self.assertEqual(self.bus.get(grant['task_id'])['result']['summary'], markers[i])
                if i:
                    self.assertEqual(self.bus.get(grants[0]['task_id'])['status'], 'claimed')
                with self.assertRaises(PermissionError):
                    await self.call('read_file', path=probe.PATH, **grant)

    async def test_wrong_credential_and_ambient_power(self):
        a, b = self.enqueue(1), self.enqueue(2)
        with self.assertRaises(DelegationError):
            self.bus.claim(project='demo', bound_cid=probe.CID)
        with self.assertRaises(PermissionError):
            await self.claim(dict(a, claim_key=b['claim_key']))
        first, second = await self.claim(a), await self.claim(b)
        wrong = dict(first, lease_token=second['lease_token'])
        for bad in ({}, {'task_id': first['task_id']}, wrong):
            with self.assertRaises(PermissionError):
                await self.call('read_file', path=probe.PATH, **bad)
        with self.assertRaises((ToolError, PermissionError)):
            await self.call('report_task_done', project='demo', status='completed', summary='wrong', **wrong)
        for name in ('write_file', 'run_command', 'git_exec', 'create_download_url'):
            with self.assertRaises(PermissionError):
                await self.call(name, path=probe.PATH, content='bad', overwrite=True, **first)
        self.assertEqual(self.file.read_text(), probe.ANSWER)
        await self.call('read_file', path=probe.PATH, **first)
        for g, active in ((first, True), (second, False)):
            self.assertEqual(self.bus.parallel_activity(g['task_id'], 'demo', probe.CID, 0), (False, active))
            self.assertIn((probe.CID, g['task_id']), self.engine._turn_budgets)

    async def test_deferred_approval_and_cancelled_ticket(self):
        first, second = await self.claim(self.enqueue(1)), await self.claim(self.enqueue(2))
        self.grant(read='ask')
        item = await self.call('read_file', path=probe.PATH, **first)
        with self.assertRaises(PermissionError):
            await self.call('approval_status', id=item['id'], **second)
        self.assertEqual(self.bus.parallel_activity(first['task_id'], 'demo', probe.CID, 0), (True, False))
        self.assertEqual(self.bus.parallel_activity(second['task_id'], 'demo', probe.CID, 0), (False, False))
        self.store.decide(item['id'], 'allow_once', instance=probe.Owner.issuer)
        self.bus.cancel(first['task_id'])
        with self.store.tx() as db:
            row = db.execute('SELECT * FROM approvals WHERE id=?', (item['id'],)).fetchone()
            self.assertNotIn(first['lease_token'], row['args'] + row['snapshot'])
        await self.engine.run_approved(row)
        self.assertEqual(self.engine.status(probe.CID, item['id'])['status'], 'stale')

    async def test_schema_and_receipt_retry(self):
        tools = {t.name: t.inputSchema['properties'] for t in await self.engine.mcp.list_tools()}
        self.assertTrue({'task_id', 'lease_token'} <= tools['read_file'].keys())
        self.assertIn('claim_key', tools['get_pending_task'])
        request = self.book.create('phase1', parallel=2)
        ready = dict(ok=True, status='ready', blockers=[], root=str(self.root), worktree=str(self.root),
                     project='demo', host='desktop', browser='ego', required='read', cid=probe.CID,
                     workspaceReady=True, hostResumeVerified=True, effective={'read': 'allow'},
                     verified={'read': 'passed'})
        sent = []

        def send(task, parent, timeout, claim_key):
            sent.append(task)
            raise TimeoutError()

        def start():
            self.book.dispatch(request, 'test', readiness=lambda _: ready, send=send, conversation=None)

        with self.assertRaises(TimeoutError):
            start()
        with self.assertRaises(DelegationError):
            start()
        self.assertEqual(len(sent), 1)
        self.assertEqual(self.book.status(request)['send_state'], 'unknown')

    async def test_send_success_is_confirmed_and_existing_job_reused(self):
        ready = dict(ok=True, status='ready', blockers=[], root=str(self.root), worktree=str(self.root),
                     project='demo', host='desktop', browser='ego', required='read', cid=probe.CID,
                     workspaceReady=True, hostResumeVerified=True, effective={'read': 'allow'},
                     verified={'read': 'passed'})
        fresh = self.book.create('fresh', parallel=2)
        self.assertEqual(self.book.resume_state(fresh)['action'], 'dispatch')
        request = self.book.create('confirmed', parallel=2)
        self.book.bind_job(request, 'job-existing')
        interrupted = self.book.resume_state(request)
        self.assertEqual((interrupted['action'], interrupted['reason']),
                         ('inspect', 'job_bound_not_started'))
        self.assertEqual(interrupted['state']['phase'], 'prepared')
        self.assertEqual(interrupted['state']['send_state'], 'not_sent')
        self.assertEqual(interrupted['state']['job'], 'job-existing')
        sent = []

        def send(task, parent, timeout, claim_key):
            state = self.book.status(request)
            self.assertEqual((state['phase'], state['send_state'], state['job']),
                             ('dispatching', 'unknown', 'job-existing'))
            sent.append(task)

        self.book.dispatch(request, 'test', readiness=lambda _: ready, send=send, conversation=None)
        state = self.book.status(request)
        self.assertEqual((state['send_state'], state['job']), ('confirmed', 'job-existing'))
        self.assertEqual(len(sent), 1)
        with self.assertRaises(DelegationError):
            self.book.dispatch(request, 'test', readiness=lambda _: ready, send=send, conversation=None)
        self.assertEqual(len(sent), 1)
        with self.book.bus.store.tx() as db:
            db.execute("UPDATE delegation_receipts SET send_state='unknown' WHERE request_id=?", (request,))
        outcome = self.book.resume_state(request)
        self.assertEqual((outcome['action'], outcome['reason']), ('inspect', 'send_state_unknown'))
        self.book.stop_sends(request, 'rate_limited')
        self.assertEqual(self.book.resume_state(request)['action'], 'paused')

    async def test_stop_prevents_waiting_sends_and_preserves_completed_sibling(self):
        ready = dict(ok=True, status='ready', blockers=[], root=str(self.root), worktree=str(self.root),
                     project='demo', host='desktop', browser='ego', required='read', cid=probe.CID,
                     workspaceReady=True, hostResumeVerified=True, effective={'read': 'allow'},
                     verified={'read': 'passed'})
        first, queued, unscheduled = [self.book.create('pause', parallel=3) for _ in range(3)]
        sent = []
        def send(task, parent, timeout, claim_key):
            sent.append(dict(task_id=task, claim_key=claim_key, project='demo'))

        def dispatch(request, submit):
            self.book.dispatch(request, 'read', readiness=lambda _: ready, send=submit, conversation=None)

        dispatch(first, send)
        grant = await self.claim(sent[0])
        self.assertEqual(await self.claim(sent[0]), grant)
        await self.call('report_task_done', project='demo', status='completed', summary='intact', **grant)

        def stopped(task, parent, timeout, claim_key):
            self.book.stop_sends(first, 'rate_limited')
            self.book.check_submit(queued, task)

        with self.assertRaises(DelegationError) as err:
            dispatch(queued, stopped)
        self.assertEqual(err.exception.reason, 'parallel_paused')
        self.assertEqual(self.book.status(queued)['send_state'], 'not_sent')
        with self.assertRaises(DelegationError):
            dispatch(unscheduled, send)
        self.book.cancel_parallel(first)
        self.book.cancel_parallel(unscheduled)
        self.assertEqual(len(sent), 1)
        self.assertEqual(self.bus.get(grant['task_id'])['result']['summary'], 'intact')
        self.assertEqual(self.book.status(first)['phase'], 'dispatching')
        self.assertEqual(self.book.status(unscheduled)['phase'], 'cancelled')

    async def test_prior_lease_does_not_survive_rotation(self):
        initial = self.enqueue(0)
        original = await self.claim(initial)
        await self.call('read_file', path=probe.PATH, **original)
        with self.store.tx() as db:
            db.execute("UPDATE delegation_tasks SET lease_expires_at=0 WHERE task_id=?", (initial['task_id'],))
        fresh = await self.claim(initial)
        self.assertNotEqual(original, fresh)
        with self.assertRaises(PermissionError):
            await self.call('read_file', path=probe.PATH, **original)
        self.assertEqual(self.bus.parallel_activity(initial['task_id'], 'demo', probe.CID, 0), (False, False))
        with self.assertRaises(PermissionError):
            await self.call('read_file', cid=probe.GENERIC, path=probe.PATH, **fresh)
        self.bus.cancel(initial['task_id'])
        with self.assertRaises(PermissionError):
            await self.call('read_file', path=probe.PATH, **fresh)
