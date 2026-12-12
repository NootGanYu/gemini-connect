import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

from gemini_connect.control_store import Store
from gemini_connect.delegate_lifecycle import Budget, Target
from gemini_connect.delegate_recovery import Receipts
from gemini_connect.delegation import DelegationError


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.target = Target(root, 'demo', 'desktop')
        self.bus = Mock(instance='instance', store=Store(root / 'control.sqlite3'))
        self.bus.enqueue.side_effect = self.enqueue
        self.bus.get.side_effect = lambda key: self.tasks[key]
        self.tasks = {}
        self.book = Receipts(self.bus, self.target, 'session-A')
        self.ready = dict(ok=True, status='ready', blockers=[], root=str(root), project='demo',
                          host='desktop', browser='ego', required='read', cid=self.target.cid,
                          workspaceReady=True, hostResumeVerified=True, effective={'read': 'allow'},
                          verified={'read': 'passed', 'write': 'not_tested'})
        self.readiness = Mock(return_value=self.ready)
        self.chat = Mock(return_value='https://gemini.google.com/app/example')
        self.send = Mock()
        self.request = self.book.create('plan-1')

    def enqueue(self, project, prompt, *, task_id, expected_cid):
        self.assertEqual(expected_cid, self.target.cid)
        self.assertNotIn(task_id, self.tasks)
        self.tasks[task_id] = dict(project=project, task_id=task_id, status='queued', prompt=prompt)
        return self.tasks[task_id]

    def dispatch(self, **kwargs):
        return self.book.dispatch(self.request, 'private-prompt', readiness=self.readiness,
                                  conversation=self.chat, send=self.send, **kwargs)

    def complete(self, status='completed'):
        key = self.book.status(self.request)['task_id']
        self.tasks[key].update(status=status, claimed_by=self.target.cid,
                               result=dict(status=status, summary='private-answer'))
        return dict(task_id=key, project='demo', status=status, chat_url=self.chat.return_value)

    def recover(self):
        return self.book.recover(self.request, conversation=self.chat)

    def test_enqueue_options_cannot_override_dispatch_identity_or_force(self):
        for invalid in ({'task_id': 'other'}, {'expected_cid': 'other'}, {'force': True}, []):
            with self.assertRaises(DelegationError):
                self.dispatch(enqueue_options=invalid)
        self.bus.enqueue.assert_not_called()
        self.send.assert_not_called()
        options = dict(title='check', ttl=300, acceptance=['test'], acceptance_timeout_sec=45,
                       max_acceptance_attempts=2)
        self.bus.enqueue.side_effect = lambda project, prompt, **kw: dict(project=project, **kw)
        key = self.dispatch(enqueue_options=options).identity
        self.bus.enqueue.assert_called_once_with('demo', 'private-prompt', task_id=key.task_id,
                                                 expected_cid=self.target.cid, **options)

    def test_zero_side_effect_on_denial_off_or_timeout(self):
        for change in [dict(cid='generic'), dict(effective={'read': 'deny'}),
                       dict(blockers=['identity_not_loaded']), dict(hostResumeVerified=False)]:
            self.readiness.return_value = dict(self.ready, **change)
            with self.assertRaises(DelegationError):
                self.dispatch()
        self.readiness.return_value = self.ready
        with self.assertRaises(DelegationError):
            self.dispatch(enabled=False)
        with self.assertRaises(DelegationError):
            self.dispatch(clock=Mock(side_effect=[0, 61]))
        self.bus.enqueue.assert_not_called()
        self.send.assert_not_called()

    def test_job_before_task_notification_and_cleanup_retry(self):
        self.book.bind_job(self.request, 'job')
        self.dispatch()
        output = self.complete()
        def notify(data, job='job', code=0):
            return self.book.notify(self.request, job, code, data, conversation=self.chat)
        for name in ('task_id', 'project', 'chat_url', 'status'):
            with self.assertRaises(DelegationError):
                notify(dict(output, **{name: 'other'}))
        with self.assertRaises(DelegationError):
            notify(output, job='other')
        with self.assertRaises(DelegationError):
            notify(output, code=1)
        result = notify(dict(output, summary='forged'))
        self.assertEqual(result['summary'], 'private-answer')
        self.assertNotIn('prompt', result)
        self.assertEqual(notify(output)['nextAction'], 'inspect')
        self.book.review(self.request, 'accept')
        self.assertEqual(self.book.ack(self.request), 'cleanup')
        self.assertEqual(self.book.ack(self.request), 'inspect')
        close = Mock(side_effect=[{'ok': False}, {'ok': True, 'finished': output['task_id']}])
        for action in ['cleanup', 'resume']:
            self.assertEqual(self.book.finish(self.request, conversation=self.chat, close=close), action)
        with self.assertRaises(DelegationError):
            self.book.finish(self.request, conversation=self.chat, close=close)
        self.assertEqual(close.call_count, 2)
        self.assertEqual(notify(output)['nextAction'], 'inspect')
        self.send.assert_called_once()

    def test_task_first_wrong_session_and_job_rebinding(self):
        task = self.dispatch().identity.task_id
        with self.assertRaises(DelegationError):
            self.book.bind_job(self.request, task)
        self.book.bind_job(self.request, 'job')
        self.book.bind_job(self.request, 'job')
        with self.assertRaises(DelegationError):
            self.book.bind_job(self.request, 'new-job')
        with self.assertRaises(DelegationError):
            self.book.bind_job(self.book.create('plan-2'), 'job')
        for change in (dict(host='other'), dict(project='other'), dict(required='write')):
            other = Receipts(self.bus, replace(self.target, **change), 'session-A')
            with self.assertRaises(DelegationError):
                other.status(self.request)
        with self.assertRaises(DelegationError):
            Receipts(self.bus, self.target, 'session-B').recover(self.request, conversation=self.chat)
        self.bus.get.assert_not_called()

    def test_release_only_original_prepared_job(self):
        self.book.bind_job(self.request, 'job')
        stranger = Receipts(self.bus, self.target, 'another-session')
        self.assertFalse(stranger.release_unstarted_job(self.request, 'job'))
        self.assertFalse(self.book.release_unstarted_job(self.request, 'wrong-job'))
        self.assertTrue(self.book.release_unstarted_job(self.request, 'job'))
        self.book.bind_job(self.request, 'replacement')
        self.assertFalse(self.book.release_unstarted_job(self.request, 'job'))
        self.dispatch()
        self.assertFalse(self.book.release_unstarted_job(self.request, 'replacement'))
        self.assertEqual(self.book.status(self.request)['job'], 'replacement')

    def test_interrupted_before_enqueue_requires_inspection_without_resend(self):
        self.bus.enqueue.side_effect = InterruptedError
        with self.assertRaises(InterruptedError):
            self.dispatch()
        self.book = Receipts(self.bus, self.target, 'session-A')
        task_id = self.book.status(self.request)['task_id']
        self.bus.get.side_effect = lambda key: self.tasks.get(key, {})
        result = self.recover()
        self.assertIs(result['ok'], False)
        self.assertEqual((result['phase'], result['reason'], result['nextAction']),
                         ('dispatching', 'unknown_task', 'inspect'))
        self.bus.get.assert_called_once_with(task_id)
        with self.assertRaises(DelegationError):
            self.dispatch()
        self.bus.enqueue.assert_called_once()
        self.send.assert_not_called()

    def test_lost_send_recover_original_then_interrupted_review(self):
        self.send.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.dispatch()
        self.assertEqual(self.book.status(self.request)['send_state'], 'unknown')
        self.assertEqual(self.recover()['phase'], 'queued')
        with self.assertRaises(DelegationError):
            self.dispatch()
        self.complete()
        self.book = Receipts(self.bus, self.target, 'session-A')
        self.assertEqual(self.recover()['nextAction'], 'review')
        self.book.review(self.request, 'accept')
        self.book = Receipts(self.bus, self.target, 'session-A')
        self.assertEqual(self.recover(), dict(phase='reviewed', nextAction='inspect'))
        with self.assertRaises(DelegationError):
            self.book.review(self.request, 'accept')
        self.assertEqual(self.book.ack(self.request), 'cleanup')
        self.send.assert_called_once()
        with self.bus.store.tx() as db:
            data = str([dict(row) for row in db.execute('SELECT * FROM delegation_receipts')])
        for text in ('private-prompt', 'private-answer', self.chat.return_value, 'session-A'):
            self.assertNotIn(text, data)

    def test_two_reworks_same_chat_then_takeover(self):
        previous = None
        for turn in range(3):
            task = self.dispatch().identity.task_id
            self.assertEqual(self.send.call_args.args[:2], (task, previous))
            self.complete()
            self.recover()
            self.book.review(self.request, 'rework')
            self.assertEqual(self.book.ack(self.request), 'rework' if turn < 2 else 'takeover')
            if turn < 2:
                previous = task
                parent = self.request
                self.request = self.book.create('plan-1', parent=parent)
                with self.assertRaises(DelegationError):
                    self.book.create('plan-1', parent=parent)
        with self.assertRaises(DelegationError):
            self.book.create('plan-1', parent=self.request)
        self.assertEqual(len(self.tasks), 3)
        self.assertEqual(self.readiness.call_count, 3)

    def test_chat_drift_blocks_before_and_after_dispatch(self):
        self.dispatch()
        self.complete()
        self.recover()
        self.book.review(self.request, 'rework')
        self.book.ack(self.request)
        self.request = self.book.create('plan-1', parent=self.request)
        original = self.chat.return_value
        self.chat.return_value = 'https://gemini.google.com/app/other'
        with self.assertRaises(DelegationError):
            self.dispatch()
        self.send.assert_called_once()
        self.chat.return_value = original
        self.dispatch()
        self.chat.return_value = 'https://gemini.google.com/app/other'
        self.complete()
        with self.assertRaises(DelegationError):
            self.recover()

    def test_failed_report_can_be_consumed_but_not_accepted(self):
        self.dispatch()
        output = self.complete('failed')
        self.tasks[output['task_id']]['claimed_by'] = 'other'
        with self.assertRaises(DelegationError):
            self.recover()
        self.complete('failed')
        self.assertFalse(self.recover()['ok'])
        for decision in ['accept', 'rework']:
            with self.assertRaises(DelegationError):
                self.book.review(self.request, decision)
        self.book.review(self.request, 'takeover')
        self.assertEqual(self.book.ack(self.request), 'takeover')

    def test_late_report_wins_denial_race_and_off_disables_rework(self):
        watch = self.dispatch()
        def revoke(key):
            self.tasks[key.task_id] = dict(self.tasks[key.task_id])
            self.complete()
            return dict(denied=key)
        self.assertEqual(self.book.wait(watch, revoke).next_action, 'retrieve')
        self.recover()
        self.assertEqual(self.book.review(self.request, 'rework', enabled=False), 'takeover')
        self.bus.cancel.assert_not_called()

    def test_busy_project_never_adopts_an_unrelated_task(self):
        self.bus.enqueue.side_effect = DelegationError('project_busy', '已有任务')
        with self.assertRaises(DelegationError):
            self.dispatch()
        self.assertEqual(self.recover()['phase'], 'rejected')
        self.bus.get.assert_not_called()
        self.send.assert_not_called()

    def test_uncertain_cleanup_cannot_close_twice(self):
        self.dispatch()
        self.complete()
        self.recover()
        self.book.review(self.request, 'accept')
        self.book.ack(self.request)
        close = Mock(return_value={'ok': True, 'finished': 'other'})
        for _ in range(2):
            with self.assertRaises(DelegationError):
                self.book.finish(self.request, conversation=self.chat, close=close)
        close.assert_called_once()
        self.assertEqual(self.recover()['phase'], 'finishing')

    def test_only_explicit_recovery_of_a_proven_open_chat_unlocks_cleanup(self):
        self.dispatch()
        task_id = self.complete()['task_id']
        self.recover()
        self.book.review(self.request, 'accept')
        self.book.ack(self.request)
        with self.assertRaises(RuntimeError):
            self.book.finish(self.request, conversation=self.chat, close=Mock(side_effect=RuntimeError))
        def recover(open_chat):
            return self.book.recover(self.request, conversation=self.chat, check_open=open_chat)
        self.assertEqual(recover(lambda _: False)['nextAction'], 'inspect')
        self.assertEqual(self.book.status(self.request)['phase'], 'finishing')
        proof = Mock(return_value=True)
        check = recover(proof)
        self.assertEqual((check['phase'], check['nextAction']), ('acknowledged', 'cleanup'))
        proof.assert_called_once_with(task_id)
        self.assertEqual(self.book.finish(self.request, conversation=self.chat,
                                         close=lambda t: dict(ok=True, finished=t)), 'resume')
        self.assertEqual(recover(proof)['nextAction'], 'inspect')
        proof.assert_called_once()

    def test_timeout_does_not_mutate_task_or_reset_deadline(self):
        clock = Mock(return_value=0)
        watch = self.dispatch(clock=clock, budget=Budget(claim=2))
        def advance(key, timeout, poll):
            clock.return_value += timeout
            return self.tasks[key]
        self.bus.wait.side_effect = advance
        state = self.book.wait(watch, lambda key: {}, clock=clock)
        self.assertEqual(state.reason, 'claim_timeout')
        self.assertEqual(self.bus.wait.call_count, 2)
        self.bus.cancel.assert_not_called()
        self.complete()
        self.assertEqual(self.recover()['status'], 'completed')

    def test_slow_ego_send_keeps_the_original_chat_and_never_replays(self):
        clock = Mock(return_value=0)
        def delayed(task, parent, timeout):
            # Navigation, editor, mode controls, mention and chat URL waits.
            self.assertGreater(timeout, 45 + 45 + 12 + 8 + 8 + 60)
            clock.return_value += 35
        self.send.side_effect = delayed
        watch = self.dispatch(clock=clock)
        self.assertEqual(watch.sent, 35)
        self.complete()
        self.assertEqual(self.recover()['nextAction'], 'review')
        self.send.assert_called_once()

    def test_send_cannot_borrow_time_already_spent_in_preparation(self):
        clock = Mock(return_value=0)
        def delayed_readiness(_target):
            clock.return_value += 7
            return self.ready
        self.readiness.side_effect = delayed_readiness
        self.dispatch(clock=clock, budget=Budget(total=50))
        self.assertEqual(self.send.call_args.args[2], 43)
