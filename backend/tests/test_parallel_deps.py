"""Phase-three minimal dependency scheduling over the existing local store."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from gemini_connect.control_store import Store
from gemini_connect.delegate_lifecycle import Target
from gemini_connect.delegate_recovery import Receipts
from gemini_connect.delegation import DelegationError
from gemini_connect import parallel_deps


COMMIT = 'a' * 40
TREE = 'b' * 40


class DependencySchedulerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.store = Store(self.root / 'control.sqlite3')
        self.scheduler = parallel_deps.DependencyScheduler(self.store)

    def register(self, plan, node, *deps, request=None, scheduler=None):
        return (scheduler or self.scheduler).register_node(
            plan, node, depends_on=deps, request_id=request)

    def accept(self, plan, node, kind='summary', value='verified', scheduler=None):
        deliverable = ({'kind': 'summary', 'summary': value} if kind == 'summary'
                       else {'kind': 'snapshot', 'commit': value, 'tree': TREE})
        return (scheduler or self.scheduler).record_acceptance(plan, node, deliverable)

    def reasons(self, plan, node):
        blocked = self.scheduler.ready(plan)['blocked']
        return blocked.get(node, [])

    def test_chain_and_dual_dependency_with_unrelated_slow_item(self):
        self.register('chain', 'A')
        self.register('chain', 'C', 'A')
        self.register('chain', 'D')
        self.scheduler.record_state('chain', 'D', parallel_deps.RUNNING)
        first_ready = {item['node_id'] for item in self.scheduler.ready('chain')['ready']}
        self.assertEqual(first_ready, {'A'})
        self.assertEqual(self.reasons('chain', 'C'), ['dependency_not_accepted'])

        self.accept('chain', 'A')
        ready = {item['node_id'] for item in self.scheduler.ready('chain')['ready']}
        # Slow, unrelated D still never blocks C.
        self.assertEqual(ready, {'C'})
        sent = []
        self.scheduler.dispatch('chain', 'C', send=sent.append)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]['dependencies']['A']['version'], 1)
        self.assertEqual(sent[0]['dependencies']['A']['ref']['summary'], 'verified')

        self.register('dual', 'A')
        self.register('dual', 'B')
        self.register('dual', 'C', 'A', 'B')
        self.register('dual', 'D')
        self.scheduler.record_state('dual', 'D', parallel_deps.RUNNING)
        self.accept('dual', 'A')
        self.scheduler.record_state('dual', 'B', parallel_deps.REPORTED)
        self.assertEqual(self.reasons('dual', 'C'), ['dependency_not_accepted'])
        sent = []
        with self.assertRaises(DelegationError) as err:
            self.scheduler.dispatch('dual', 'C', send=sent.append)
        self.assertEqual(err.exception.reason, 'dependency_not_accepted')
        self.assertEqual(sent, [])

        self.accept('dual', 'B')
        self.scheduler.dispatch('dual', 'C', send=sent.append)
        self.assertEqual(len(sent), 1)
        self.assertEqual({dep: ref['version'] for dep, ref in sent[0]['dependencies'].items()},
                         {'A': 1, 'B': 1})

    def test_unknown_dependency_and_cycle_rejected_before_send(self):
        self.register('unknown', 'C', 'MISSING')
        sent = []
        with self.assertRaises(DelegationError) as err:
            self.scheduler.dispatch('unknown', 'C', send=sent.append)
        self.assertEqual(err.exception.reason, 'dependency_unknown')
        self.assertEqual(sent, [])
        self.assertFalse(self.scheduler.validate('unknown')['ok'])

        self.register('cycle-a', 'A', 'B')
        self.register('cycle-a', 'B', 'A')
        self.register('cycle-a', 'C', 'A')
        sent = []
        with self.assertRaises(DelegationError) as err:
            self.scheduler.dispatch('cycle-a', 'C', send=sent.append)
        self.assertEqual(err.exception.reason, 'dependency_cycle')
        self.assertEqual(sent, [])
        self.assertIn('dependency_cycle:A->B->A',
                      self.scheduler.validate('cycle-a')['errors'])

    def test_every_non_accepted_upstream_state_blocks(self):
        cases = {
            parallel_deps.PENDING: 'dependency_not_accepted',
            parallel_deps.RUNNING: 'dependency_running',
            parallel_deps.REPORTED: 'dependency_not_accepted',
            parallel_deps.REWORK: 'dependency_in_rework',
            parallel_deps.FAILED: 'dependency_failed',
            parallel_deps.NEEDS_INPUT: 'dependency_needs_input',
            parallel_deps.CANCELLED: 'dependency_cancelled',
            parallel_deps.PENDING_APPROVAL: 'dependency_pending_approval',
        }
        for state, reason in cases.items():
            plan = 'state-' + state
            self.register(plan, 'U')
            self.register(plan, 'C', 'U')
            if state != parallel_deps.PENDING:
                self.scheduler.record_state(plan, 'U', state)
            self.assertEqual(self.reasons(plan, 'C'), [reason])
            sent = []
            with self.assertRaises(DelegationError) as err:
                self.scheduler.dispatch(plan, 'C', send=sent.append)
            self.assertEqual(err.exception.reason, reason)
            self.assertEqual(sent, [])

    def test_dual_accept_dispatches_once_even_after_restart(self):
        self.register('plan', 'A')
        self.register('plan', 'B')
        self.register('plan', 'C', 'A', 'B')
        self.accept('plan', 'A')
        self.accept('plan', 'B')
        sent = []
        self.scheduler.dispatch('plan', 'C', send=sent.append, request_id='req_c', job='job-1')
        self.assertEqual(len(sent), 1)
        duplicate = self.scheduler.dispatch('plan', 'C', send=sent.append)
        self.assertEqual(duplicate['action'], 'already_dispatched')
        # A host restart builds a new scheduler over the same store.
        restarted = parallel_deps.DependencyScheduler(self.store)
        again = restarted.dispatch('plan', 'C', send=sent.append)
        self.assertEqual(again['action'], 'already_dispatched')
        self.assertEqual(len(sent), 1)
        state = restarted.dispatch_state('plan', 'C')
        self.assertEqual((state['send_state'], state['request_id'], state['job']),
                         ('confirmed', 'req_c', 'job-1'))
        self.assertEqual(restarted.resume('plan', send=sent.append)['dispatched'], [])
        self.assertEqual(len(sent), 1)

    def test_rework_registering_new_acceptance_uses_only_latest_version(self):
        self.register('plan', 'A')
        self.register('plan', 'C', 'A')
        first = self.accept('plan', 'A', value='first answer')
        self.assertEqual(first['version'], 1)
        old_digest = first['reference']['digest']
        self.scheduler.record_rework('plan', 'A', 'main Agent requested changes')
        self.assertEqual(self.reasons('plan', 'C'), ['dependency_in_rework'])

        second = self.accept('plan', 'A', value='final answer')
        self.assertEqual(second['version'], 2)
        with self.assertRaises(DelegationError) as err:
            self.scheduler.deliverable('plan', 'A', version=1)
        self.assertEqual(err.exception.reason, 'stale_version')
        latest = self.scheduler.deliverable('plan', 'A')
        self.assertEqual(latest['version'], 2)
        self.assertEqual(latest['deliverable']['summary'], 'final answer')
        self.assertNotEqual(latest['reference']['digest'], old_digest)

        sent = []
        self.scheduler.dispatch('plan', 'C', send=sent.append)
        dep = sent[0]['dependencies']['A']
        self.assertEqual((dep['version'], dep['ref']['summary']), (2, 'final answer'))
        self.assertNotEqual(dep['digest'], old_digest)

    def test_unknown_send_state_is_inspected_and_never_resent(self):
        self.register('plan', 'A')
        self.register('plan', 'C', 'A')
        self.accept('plan', 'A')
        calls = []

        def interrupted(context):
            calls.append(context)
            raise TimeoutError('send confirmation lost')

        with self.assertRaises(TimeoutError):
            self.scheduler.dispatch('plan', 'C', send=interrupted)
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.scheduler.dispatch_state('plan', 'C')['send_state'], 'unknown')

        restarted = parallel_deps.DependencyScheduler(self.store)
        outcome = restarted.dispatch('plan', 'C', send=calls.append)
        self.assertEqual((outcome['action'], outcome['reason']), ('inspect', 'send_state_unknown'))
        resumed = restarted.resume('plan', send=calls.append)
        self.assertEqual((resumed['dispatched'], len(resumed['inspected'])), ([], 1))
        self.assertEqual(len(calls), 1)

    def test_intent_is_persisted_before_send_and_confirmed_after(self):
        self.register('plan', 'A')
        self.register('plan', 'C', 'A')
        self.accept('plan', 'A')
        observed = {}

        def send(context):
            observed.update(self.scheduler.dispatch_state('plan', 'C'))
            observed['context'] = context
            return {'job': 'job-9'}

        result = self.scheduler.dispatch('plan', 'C', send=send, request_id='req_c')
        self.assertEqual(result['action'], 'dispatched')
        self.assertEqual((observed['send_state'], observed['request_id']), ('intent', 'req_c'))
        state = self.scheduler.dispatch_state('plan', 'C')
        self.assertEqual((state['send_state'], state['job']), ('confirmed', 'job-9'))
        self.assertEqual(state['versions'], {'A': 1})
        self.assertEqual(state['deliverables']['A']['ref']['summary'], 'verified')

    def _git_repo(self):
        repo = self.root / 'repo'
        repo.mkdir()
        env = {**os.environ, 'LC_ALL': 'C', 'GIT_AUTHOR_NAME': 'test',
               'GIT_AUTHOR_EMAIL': 'test@example.com', 'GIT_COMMITTER_NAME': 'test',
               'GIT_COMMITTER_EMAIL': 'test@example.com'}

        def git(*args, input=None):
            return subprocess.run(['git', '-C', str(repo), *args], input=input,
                                  capture_output=True, check=True, env=env)

        git('init', '-q')
        (repo / 'a.txt').write_text('one', encoding='utf-8')
        git('add', 'a.txt')
        git('commit', '-qm', 'first')
        commit = git('rev-parse', 'HEAD').stdout.decode().strip()
        tree = git('rev-parse', 'HEAD^{tree}').stdout.decode().strip()
        blob = git('rev-parse', 'HEAD:a.txt').stdout.decode().strip()
        other_tree = git('mktree', input=b'').stdout.decode().strip()
        return repo, commit, tree, other_tree, blob

    def test_snapshot_validation_is_strict_and_enabled_by_default(self):
        repo, commit, tree, other_tree, blob = self._git_repo()
        check = parallel_deps.git_snapshot_check(repo)
        self.assertTrue(check(commit, tree))
        self.assertTrue(check(commit, ''))
        self.assertTrue(check('', tree))
        for bad_commit, bad_tree in ((blob, ''), (tree, ''), ('', blob), ('', commit),
                                     (commit, other_tree), ('f' * 40, tree)):
            self.assertFalse(check(bad_commit, bad_tree), (bad_commit, bad_tree))

        scheduler = parallel_deps.DependencyScheduler(self.store, repository=repo)
        self.register('snap', 'K', scheduler=scheduler)
        self.register('snap', 'C', 'K', scheduler=scheduler)
        with self.assertRaises(DelegationError) as err:
            scheduler.record_acceptance('snap', 'K', {'kind': 'snapshot', 'commit': blob})
        self.assertEqual(err.exception.reason, 'deliverable_unavailable')
        for deliverable in ({'kind': 'snapshot', 'commit': tree},
                            {'kind': 'snapshot', 'commit': commit, 'tree': other_tree},
                            {'kind': 'snapshot', 'tree': blob}):
            with self.assertRaises(DelegationError) as err:
                scheduler.record_acceptance('snap', 'K', deliverable)
            self.assertEqual(err.exception.reason, 'deliverable_unavailable')
        accepted = scheduler.record_acceptance(
            'snap', 'K', {'kind': 'snapshot', 'commit': commit, 'tree': tree})
        self.assertEqual(accepted['version'], 1)
        self.assertEqual(scheduler.deliverable('snap', 'K')['reference']['ref'],
                         {'commit': commit, 'tree': tree})
        tree_only = scheduler.record_acceptance('snap', 'C', {'kind': 'snapshot', 'tree': tree})
        self.assertEqual(tree_only['version'], 1)

        # A scheduler without a repository argument still enforces validation
        # against the store directory instead of silently accepting anything.
        default = parallel_deps.DependencyScheduler(self.store)
        self.register('snap-default', 'K', scheduler=default)
        with self.assertRaises(DelegationError) as err:
            default.record_acceptance('snap-default', 'K',
                                      {'kind': 'snapshot', 'commit': commit, 'tree': tree})
        self.assertEqual(err.exception.reason, 'deliverable_unavailable')

    def test_repeated_acceptance_same_digest_is_idempotent(self):
        self.register('idem', 'A')
        first = self.accept('idem', 'A', value='same')
        self.assertEqual(first['version'], 1)
        self.assertEqual(self.accept('idem', 'A', value='same'), first)
        with self.store.tx() as db:
            count = db.execute('SELECT COUNT(*) FROM parallel_dependency_versions '
                               'WHERE plan_id=? AND node_id=?', ('idem', 'A')).fetchone()[0]
        self.assertEqual(count, 1)
        self.assertEqual(self.scheduler.deliverable('idem', 'A', version=1)['version'], 1)

        changed = self.accept('idem', 'A', value='changed')
        self.assertEqual(changed['version'], 2)
        self.assertNotEqual(changed['reference']['digest'], first['reference']['digest'])
        with self.assertRaises(DelegationError) as err:
            self.scheduler.deliverable('idem', 'A', version=1)
        self.assertEqual(err.exception.reason, 'stale_version')
        self.scheduler.record_rework('idem', 'A')
        restored = self.accept('idem', 'A', value='changed')
        self.assertEqual(restored['version'], 2)

    def test_resume_limits_concurrency_and_counts_existing_active_nodes(self):
        plan = 'cap'
        for name in 'ABCDE':
            self.register(plan, name)
        self.scheduler.record_state(plan, 'A', parallel_deps.RUNNING)
        self.scheduler.dispatch(plan, 'B', send=lambda context: 'job-b')
        sent = []
        first = self.scheduler.resume(plan, send=sent.append, max_active=3)
        self.assertEqual([item['node_id'] for item in first['dispatched']], ['C'])
        self.assertEqual(len(sent), 1)
        second = self.scheduler.resume(plan, send=sent.append, max_active=3)
        self.assertEqual(second['dispatched'], [])
        self.assertEqual(len(sent), 1)
        self.scheduler.record_state(plan, 'B', parallel_deps.REPORTED)
        third = self.scheduler.resume(plan, send=sent.append, max_active=3)
        self.assertEqual([item['node_id'] for item in third['dispatched']], ['D'])
        self.assertEqual(len(sent), 2)

    def test_resume_uses_plan_width_and_explicit_width_or_max_active(self):
        plan = 'width'
        self.scheduler.register_plan(plan, width=1)
        self.register(plan, 'A')
        self.register(plan, 'B')
        sent = []
        first = self.scheduler.resume(plan, send=sent.append)
        self.assertEqual([item['node_id'] for item in first['dispatched']], ['A'])
        second = self.scheduler.resume(plan, send=sent.append)
        self.assertEqual(second['dispatched'], [])
        self.accept(plan, 'A')
        third = self.scheduler.resume(plan, send=sent.append)
        self.assertEqual([item['node_id'] for item in third['dispatched']], ['B'])
        self.assertEqual(len(sent), 2)

        plan2 = 'width-arg'
        self.scheduler.register_plan(plan2, width=2)
        self.register(plan2, 'A')
        self.register(plan2, 'B')
        sent2 = []
        limited = self.scheduler.resume(plan2, send=sent2.append, width=1)
        self.assertEqual(len(limited['dispatched']), 1)
        self.assertEqual(len(sent2), 1)

    def test_summary_and_snapshot_references_are_checked(self):
        seen = []

        def check(commit, tree):
            seen.append((commit, tree))
            return commit == COMMIT and tree == TREE

        scheduler = parallel_deps.DependencyScheduler(self.store, snapshot_check=check)
        self.register('plan', 'S')
        self.register('plan', 'K')
        self.register('plan', 'C', 'S', 'K')
        self.accept('plan', 'S', kind='summary', value='unique fact', scheduler=scheduler)
        with self.assertRaises(DelegationError) as err:
            scheduler.record_acceptance('plan', 'K', {'kind': 'snapshot', 'commit': 'c' * 40,
                                                      'tree': TREE})
        self.assertEqual(err.exception.reason, 'deliverable_unavailable')
        scheduler.record_acceptance('plan', 'K', {'kind': 'snapshot', 'commit': COMMIT,
                                                  'tree': TREE})
        self.assertEqual(seen[-1], (COMMIT, TREE))
        self.assertEqual(scheduler.reference('plan', 'S')['ref']['summary'], 'unique fact')
        snapshot = scheduler.reference('plan', 'K')['ref']
        self.assertEqual((snapshot['commit'], snapshot['tree']), (COMMIT, TREE))

        sent = []
        scheduler.dispatch('plan', 'C', send=sent.append)
        refs = sent[0]['dependencies']
        self.assertEqual(refs['S']['kind'], 'summary')
        self.assertEqual(refs['S']['ref']['summary'], 'unique fact')
        self.assertEqual(refs['K']['kind'], 'snapshot')


class ReceiptAcceptanceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.store = Store(self.root / 'control.sqlite3')
        self.bus = Mock(instance='instance', store=self.store)
        self.book = Receipts(self.bus, Target(self.root, 'demo', 'desktop'), 'session-A')
        self.scheduler = parallel_deps.DependencyScheduler(self.store)

    def test_acceptance_requires_the_main_agent_review_accept(self):
        request = self.book.create('plan-1')
        self.scheduler.register_node('plan', 'A', request_id=request)
        with self.assertRaises(DelegationError) as err:
            self.scheduler.record_acceptance('plan', 'A',
                                             {'kind': 'summary', 'summary': 'not accepted'})
        self.assertEqual(err.exception.reason, 'receipt_not_accepted')

        with self.store.tx() as db:
            db.execute("UPDATE delegation_receipts SET phase='reviewed', decision='rework', "
                       'outcome=?, next_action=? WHERE request_id=?',
                       ('completed', 'rework', request))
        with self.assertRaises(DelegationError) as err:
            self.scheduler.record_acceptance('plan', 'A',
                                             {'kind': 'summary', 'summary': 'rework'})
        self.assertEqual(err.exception.reason, 'receipt_not_accepted')

        with self.store.tx() as db:
            db.execute("UPDATE delegation_receipts SET decision='accept', next_action='cleanup' "
                       'WHERE request_id=?', (request,))
        accepted = self.scheduler.record_acceptance(
            'plan', 'A', {'kind': 'summary', 'summary': 'accepted'})
        self.assertEqual((accepted['version'], accepted['node_id']), (1, 'A'))

    def test_resume_state_bound_prepared_job_requires_inspection(self):
        request = self.book.create('plan-state')
        self.assertEqual(self.book.resume_state(request)['action'], 'dispatch')
        self.book.bind_job(request, 'job-1')
        state = self.book.resume_state(request)
        self.assertEqual((state['action'], state['reason']),
                         ('inspect', 'job_bound_not_started'))
        with self.store.tx() as db:
            db.execute("UPDATE delegation_receipts SET phase='dispatching', send_state='confirmed' "
                       'WHERE request_id=?', (request,))
        self.assertEqual(self.book.resume_state(request)['action'], 'reuse')
        with self.store.tx() as db:
            db.execute("UPDATE delegation_receipts SET send_state='unknown' WHERE request_id=?",
                       (request,))
        state = self.book.resume_state(request)
        self.assertEqual((state['action'], state['reason']), ('inspect', 'send_state_unknown'))
        fresh = self.book.create('plan-state-2')
        state = self.book.resume_state(fresh)
        self.assertEqual((state['action'], state['reason']), ('dispatch', ''))

    def _ready(self):
        target = self.book.target
        return dict(ok=True, status='ready', blockers=[], root=str(self.root), project='demo',
                    cid=target.cid, host=target.host, required='read', browser='ego',
                    workspaceReady=True, hostResumeVerified=True,
                    effective={'read': 'allow'}, verified={'read': 'passed'})

    def test_same_plan_name_is_independent_across_host_sessions(self):
        other = Receipts(self.bus, self.book.target, 'session-B')
        a = self.book.create('shared', parallel=2)
        b = other.create('shared', parallel=4)
        self.book.register_dependency_node('shared', 'U', request_id=a)
        other.register_dependency_node('shared', 'U', request_id=b)
        self.assertEqual(self.book.scheduler.plan_width(self.book.dependency_plan_id('shared')), 2)
        self.assertEqual(other.scheduler.plan_width(other.dependency_plan_id('shared')), 4)
        with self.assertRaises(DelegationError):
            self.book.register_dependency_node('shared', 'foreign', request_id=b)

    def test_review_accept_registers_node_and_dispatch_checks_dependencies(self):
        plan = 'dep-plan'
        upstream = self.book.create(plan, parallel=2)
        downstream = self.book.create(plan, parallel=2)
        scoped_plan = self.book.dependency_plan_id(plan)
        self.assertEqual(self.book.scheduler.plan_width(scoped_plan), 2)
        self.book.register_dependency_node(plan, 'U', request_id=upstream)
        self.book.register_dependency_node(plan, 'D', depends_on=('U',), request_id=downstream)
        send = Mock()
        with self.assertRaises(DelegationError) as err:
            self.book.dispatch(downstream, 'task prompt', readiness=lambda target: self._ready(),
                               send=send, conversation=Mock())
        self.assertEqual(err.exception.reason, 'dependency_not_accepted')
        send.assert_not_called()

        with self.store.tx() as db:
            db.execute("UPDATE delegation_receipts SET phase='retrieved', outcome='completed', "
                       'task_id=? WHERE request_id=?',
                       ('gc_20261212_123456_123abc', upstream))
        self.assertEqual(self.book.review(upstream, 'accept'), 'accept')
        accepted = self.book.scheduler.deliverable(scoped_plan, 'U')
        self.assertEqual(accepted['version'], 1)
        self.assertEqual(self.book.check_dependencies(downstream),
                         {'D': {'U': accepted['reference']}})

        self.book.bus.enqueue.side_effect = (
            lambda project, prompt, *, task_id, expected_cid, **options: dict(task_id=task_id, project=project))
        watch = self.book.dispatch(downstream, 'task prompt',
                                   readiness=lambda target: self._ready(), send=send,
                                   conversation=Mock())
        self.assertEqual(watch.identity.project, 'demo')
        send.assert_called_once()


if __name__ == '__main__':
    unittest.main()
