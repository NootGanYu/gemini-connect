import unittest
from dataclasses import replace
from pathlib import Path

from gemini_connect.delegate_lifecycle import Budget, Identity, Target, Watch
from gemini_connect.delegation import DelegationError


class ReadinessTests(unittest.TestCase):
    def setUp(self):
        root = Path.cwd().resolve()
        self.target = Target(root, 'demo', 'host')
        self.ready = dict(ok=True, status='ready', blockers=[], root=str(root), project='demo',
                          host='host', browser='ego', required='read', cid=self.target.cid,
                          effective={'read': 'allow', 'write': 'ask'}, workspaceReady=True,
                          hostResumeVerified=True, verified={'read': 'passed', 'write': 'not_tested'})

    def test_check_scope_and_fail_closed(self):
        self.target.check(self.ready)
        for change in [dict(ok=1), dict(status='pending'), dict(blockers=['cleanup']), dict(project='other'),
                       dict(root='/'), dict(host='new'), dict(browser='cdp'), dict(cid='generic'),
                       dict(hostResumeVerified=False), dict(workspaceReady=False), dict(verified={}),
                       dict(effective={'read': 'ask'}), dict(effective={'read': 'deny'})]:
            with self.subTest(change=change), self.assertRaises(DelegationError):
                self.target.check(dict(self.ready, **change))
        for value in [None, {}, 'ready']:
            with self.assertRaises(DelegationError):
                self.target.check(value)

    def test_write_requires_proof_but_does_not_upgrade_ask(self):
        target = replace(self.target, required='write')
        data = dict(self.ready, required='write')
        with self.assertRaises(DelegationError):
            target.check(data)
        data['verified']['write'] = 'passed'
        target.check(data)
        self.assertEqual(data['effective']['write'], 'ask')
        data['effective']['write'] = 'deny'
        with self.assertRaises(DelegationError):
            target.check(data)


class ObservationTests(unittest.TestCase):
    def setUp(self):
        self.key = Identity('instance', 'demo', 'cid', 'task')
        self.watch = Watch(self.key, 0)
        self.queued = dict(project='demo', task_id='task', status='queued')
        self.claimed = dict(self.queued, status='claimed', claimed_by='cid')
        self.watch.begin_send(5)

    def test_separate_deadlines(self):
        self.assertEqual(self.watch.observe(self.queued, 35).next_action, 'wait')
        self.assertEqual(self.watch.observe(self.queued, 5 + Budget().send).reason, 'send_timeout')
        short = Watch(self.key, 0, Budget(send=30))
        short.begin_send(5)
        self.assertEqual(short.observe(self.queued, 35).reason, 'send_timeout')
        watch = Watch(self.key, 0)
        self.assertEqual(watch.prepare(60).reason, 'prepare_timeout')
        with self.assertRaises(DelegationError):
            watch.begin_send(61)
        watch.begin_send(2)
        watch.observe(self.queued, 4, confirmed=True)
        self.assertEqual(watch.observe(self.queued, 94, confirmed=True).reason, 'claim_timeout')
        with self.assertRaises(DelegationError):
            watch.begin_send(5)
        with self.assertRaises(ValueError):
            Budget(total=float('nan'))

    def test_only_exact_denial_and_terminal_wins(self):
        for name in vars(self.key):
            wrong = replace(self.key, **{name: 'other'})
            self.assertEqual(self.watch.observe(self.queued, 6, denied=wrong).next_action, 'wait')
        self.assertEqual(self.watch.observe(self.queued, 6, denied=self.key).reason, 'permission_denied')
        terminal = dict(self.claimed, status='completed')
        self.assertEqual(self.watch.observe(terminal, 1000, denied=self.key, lost=True).next_action, 'retrieve')
        with self.assertRaises(DelegationError):
            self.watch.observe(dict(self.claimed, claimed_by='other'), 6)

    def test_observation_loss_never_cancels(self):
        self.assertEqual(self.watch.observe(self.queued, 6, lost=True).reason, 'send_uncertain')
        self.assertEqual(self.watch.observe(self.claimed, 7, lost=True).stage, 'report')
        self.assertEqual(self.watch.observe(self.claimed, 900, lost=True).reason, 'total_timeout')
        self.assertEqual(self.claimed['status'], 'claimed')

    def test_grace_and_execution_do_not_reset(self):
        self.watch.observe(self.claimed, 7, page_ended=True)
        self.assertEqual(self.watch.observe(self.claimed, 37, page_ended=True).reason, 'grace_timeout')
        watch = Watch(self.key, 0, Budget(execute=20))
        watch.begin_send(1)
        watch.observe(self.claimed, 3)
        self.assertEqual(watch.observe(self.claimed, 23, page_ended=True).reason, 'report_timeout')

    def test_running_acceptance_and_retry_ignore_stale_page_end(self):
        self.watch.observe(self.claimed, 7, page_ended=True)
        self.assertEqual(self.watch.observe(self.claimed, 40, accepting=True).stage, 'acceptance')
        retry = dict(self.claimed, status='running', acceptance_attempts=1)
        self.assertEqual(self.watch.observe(retry, 100, page_ended=True).stage, 'retry')
        self.assertEqual(self.watch.observe(retry, 105, accepting=True).remaining, 240)
        self.assertEqual(self.watch.observe(retry, 345, accepting=True).reason, 'acceptance_timeout')
