import argparse
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from gemini_connect import workspace_init as init, workspace_probe as probe
from gemini_connect.connector_store import write_connector
from gemini_connect.delegate_browser import HumanBlock
from gemini_connect.settings import write_json


@unittest.skipUnless(hasattr(os, 'O_NOFOLLOW'), '需要支持安全探针的文件系统')
class WorkspaceInitTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.directory = base / 'state'
        self.root = base / 'demo'
        self.root.mkdir()
        self.directory.mkdir()
        self.live = dict(project='demo', root=str(self.root), cid='remote-secret:demo', service='v1',
                         binding='generation1', effective=dict(read='allow', write='deny'), revision=1,
                         blockers=[], changes=[])
        self.bus = probe.task_bus(self.directory)
        write_connector(self.directory, 'demo', {'name': 'test'})
        self.args = dict(project=None, workspace=self.root, require='read', host='test', browser='ego',
                         cdp_port=9222, background_id='job1', output=base / 'job1.output')
        self.access = self.mock(init, 'access', side_effect=lambda *a, **kw: self.live.copy())
        from gemini_connect import connector_setup
        self.prepare = self.mock(connector_setup, 'prepare_web_connector', return_value={'ok': True})
        self.dispatch = self.mock(probe, 'dispatch', side_effect=self.send)
        self.finish = self.mock(probe, 'finish')
        self.mock(probe, 'task_bus', return_value=self.bus)
        self.evidence = self.mock(self.bus, 'probe_evidence', return_value=dict(
            claimed=True, read=True, write=False, reported=True))

    def mock(self, target, name, **kwargs):
        p = patch.object(target, name, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def execute(self, action=None, **options):
        args = argparse.Namespace(**dict(self.args, **options), action=action,
                                  command='workspace-init' if action else 'readiness')
        return init.execute(self.directory, args)

    def send(self, directory, run, port):
        task = self.bus.claim(run['task_id'], 'demo', bound_cid=self.live['cid'])
        path = self.root / run['path']
        self.answer = path.read_text()
        self.assertNotIn(self.answer, task['prompt'])
        if run['required'] == 'write':
            path.write_text(self.answer + '-ok')
        self.bus.report(task['task_id'], task['lease_token'], 'completed', self.answer,
                        bound_cid=self.live['cid'], project='demo')

    def start(self):
        result = self.execute('prepare')
        self.assertEqual('prepared', result['status'], result)
        self.args['task_id'] = result['task_id']
        return self.execute('verify')

    def consume(self, message):
        write_json(self.args['output'], message)
        return self.execute('consume')

    def test_denied_no_send_and_no_mutation_on_check(self):
        self.live.update(blockers=['authorization_required'], effective={'read': 'deny'})
        before = list(self.directory.iterdir())
        self.assertEqual('prepare', self.execute()['nextAction'])
        self.assertEqual(before, list(self.directory.iterdir()))
        self.access.side_effect = lambda *a, authorize=False: dict(
            self.live, blockers=['cancelled'] if authorize else ['authorization_required'])
        self.assertEqual(['cancelled'], self.execute('prepare')['blockers'])
        self.assertFalse(self.bus.list_recent())
        self.dispatch.assert_not_called()
        self.prepare.assert_not_called()

    def test_read_notification_rerun_host_and_scope(self):
        result = self.start()
        self.assertEqual('awaiting_notification', result['status'], result)
        self.assertTrue(self.execute()['workspaceReady'])
        self.assertFalse(self.execute()['hostResumeVerified'])
        self.assertFalse(self.execute('verify')['ok'])
        self.assertFalse(self.consume(dict(result, receipt='wrong'))['ok'])
        write_json(self.args['output'], result)
        self.assertFalse(self.execute('consume', background_id='other')['ok'])
        self.assertTrue(self.consume(result)['cleaned'])
        self.assertEqual('ready', self.execute('prepare')['status'])
        self.assertEqual('not_tested', self.execute()['verified']['write'])
        self.assertFalse(list(self.root.iterdir()))
        self.execute('consume')
        self.dispatch.assert_called_once()
        self.finish.assert_called_once()
        self.prepare.assert_called_once()
        self.assertTrue(self.execute(host='other')['workspaceReady'])
        self.assertFalse(self.execute(host='other')['hostResumeVerified'])
        state = next((self.directory / 'workspace-init').glob('*/state.json')).read_text()
        self.assertNotIn(self.answer, state + json.dumps(result))
        self.assertNotIn(result['receipt'], state)
        self.live['revision'] += 1
        self.assertTrue(self.execute()['ok'])
        self.live['binding'] = 'rotated'
        self.assertFalse(self.execute()['workspaceReady'])
        self.live['blockers'] = ['binding_revoked']
        self.assertEqual('needs_human', self.execute()['nextAction'])

    def test_claude_completed_output_preserves_original_receipt(self):
        message = self.start()
        output = self.args['output']
        raw = json.dumps(message, indent=2) + '\n'
        for suffix in ('\n[exited with code 2]\n', '\n[exited with code 0]\nextra', '{}'):
            output.write_text(raw + suffix)
            self.assertFalse(self.execute('consume')['ok'])
            self.assertFalse(self.execute()['hostResumeVerified'])
        original = raw + '\n[exited with code 0]\n'
        output.write_text(original)
        self.assertTrue(self.execute('consume')['ok'])
        self.assertEqual(output.read_text(), original)
        self.dispatch.assert_called_once()

    def test_write_approval_and_independent_readback(self):
        self.args['require'] = 'write'
        self.live['effective']['write'] = 'ask'
        self.evidence.return_value['write'] = True
        result = self.consume(self.start())
        self.assertEqual({'read': 'passed', 'write': 'passed'}, result['verified'])
        self.assertFalse(list(self.root.iterdir()))

    def test_correct_answer_without_identity_audit_fails(self):
        self.evidence.return_value['read'] = False
        self.assertIn('missing_read', self.start()['blockers'])
        self.assertFalse(self.execute()['workspaceReady'])
        self.assertTrue(self.execute('abandon')['cleaned'])
        self.finish.assert_not_called()

    def test_uncertain_send_recovers_only_original_task(self):
        def lost(*a):
            self.send(*a)
            raise HumanBlock('send_unconfirmed')
        self.dispatch.side_effect = lost
        self.assertEqual('unknown', self.start()['sent'])
        self.assertEqual('recover', self.execute()['nextAction'])
        self.assertTrue(self.consume(self.execute('recover'))['ok'])
        self.dispatch.assert_called_once()

    def test_missing_ego_session_does_not_block_probe_cleanup(self):
        self.finish.side_effect = HumanBlock('ego_session_mismatch')
        result = self.consume(self.start())
        self.assertTrue(result['ok'])
        self.assertFalse(result['cleaned'])
        self.assertEqual('space_cleanup_failed', result['warning'])
        self.assertFalse(list(self.root.iterdir()))
        self.assertTrue(self.execute('prepare')['ok'])
        self.dispatch.assert_called_once()

    def test_read_only_host_preserves_only_still_valid_write_evidence(self):
        self.live['effective']['write'] = 'ask'
        self.args.update(host='A', require='write')
        self.evidence.return_value['write'] = True
        first = self.consume(self.start())
        self.args.update(host='B', require='read')
        self.evidence.return_value['write'] = False
        self.assertTrue(self.consume(self.start())['ok'])
        result = self.execute(host='A', require='write')
        self.assertTrue(result['ok'])
        self.assertEqual(first['task_id'], result['writeProof']['task_id'])
        self.live['effective']['write'] = 'allow'
        self.assertFalse(self.execute(host='A', require='write')['ok'])
        self.assertEqual(2, self.dispatch.call_count)

    def test_read_receipt_does_not_copy_write_proof_after_binding_rotation(self):
        self.live['effective']['write'] = 'ask'
        self.args.update(host='A', require='write')
        self.evidence.return_value['write'] = True
        self.assertTrue(self.consume(self.start())['writeProof'])
        self.live['binding'] = 'generation2'
        self.args.update(host='B', require='read')
        self.evidence.return_value['write'] = False
        self.assertTrue(self.consume(self.start())['ok'])
        result = self.execute(require='write')
        self.assertTrue(result['hostResumeVerified'])
        self.assertEqual(result['verified']['write'], 'not_tested')
        self.assertIsNone(result['writeProof'])

    def test_read_receipt_does_not_relabel_write_proof_with_new_permission(self):
        self.live['effective']['write'] = 'ask'
        self.args.update(host='A', require='write')
        self.evidence.return_value['write'] = True
        self.assertTrue(self.consume(self.start())['writeProof'])
        self.live['effective']['write'] = 'allow'
        self.args.update(host='B', require='read')
        self.evidence.return_value['write'] = False
        self.assertTrue(self.consume(self.start())['ok'])
        self.assertIsNone(self.execute(require='write')['writeProof'])

    def test_cleanup_does_not_remove_replacement(self):
        def replace(*a):
            path, = self.root.iterdir()
            path.unlink()
            path.symlink_to(self.args['output'])
        self.finish.side_effect = replace
        result = self.consume(self.start())
        self.assertIn('probe_cleanup_failed', result['blockers'])
        self.assertTrue(self.args['output'].is_file())
        self.assertEqual('cleanup', self.execute()['nextAction'])
        self.assertFalse(self.execute('prepare')['ok'])
        self.dispatch.assert_called_once()

    def test_drift_after_prepare_blocks_enqueue(self):
        task = self.execute('prepare')['task_id']
        self.live['revision'] = 2
        self.assertEqual('needs_human', self.execute()['nextAction'])
        self.assertFalse(self.execute('verify', task_id=task)['ok'])
        self.assertFalse(self.bus.list_recent())
        self.dispatch.assert_not_called()

    def test_changed_write_permission_can_clean_an_audited_atomic_replacement(self):
        self.args['require'] = 'write'
        self.live['effective']['write'] = 'ask'
        self.evidence.return_value['write'] = True

        def approve_then_replace(directory, run, port):
            self.send(directory, run, port)
            path = self.root / run['path']
            replacement = path.with_suffix('.tmp')
            replacement.write_bytes(path.read_bytes())
            replacement.replace(path)
            self.live['revision'] += 1
            self.live['effective']['write'] = 'allow'

        self.dispatch.side_effect = approve_then_replace
        self.assertIn('access_changed', self.start()['blockers'])
        self.assertFalse(self.execute()['workspaceReady'])
        self.assertTrue(self.execute('abandon')['probeCleaned'])
        self.assertFalse(list(self.root.iterdir()))
        self.assertEqual('prepare', self.execute()['nextAction'])
        self.dispatch.assert_called_once()

    def test_cleanup_after_drift_requires_original_scope_but_not_old_policy(self):
        self.start()
        path, = self.root.iterdir()
        path.write_text('unrelated changes')
        self.live['revision'] += 1
        self.assertIn('probe_cleanup_unsafe', self.execute('abandon')['blockers'])
        self.assertEqual('cleanup', self.execute()['nextAction'])
        self.assertFalse(self.execute('cleanup')['ok'])
        self.assertEqual('unrelated changes', path.read_text())
        path.unlink()
        for change in [dict(host='other'), dict(project='wrong'), dict(require='write'),
                       dict(browser='cdp'), dict(task_id='other')]:
            self.assertFalse(self.execute('cleanup', **change)['ok'])
        original = self.root.rename(self.root.with_name('original'))
        self.root.mkdir()
        self.assertFalse(self.execute('cleanup')['ok'])
        self.root.rmdir()
        original.rename(self.root)
        self.live['blockers'] = ['binding_revoked']
        self.assertTrue(self.execute('cleanup')['probeCleaned'])
        self.live['blockers'] = []
        self.assertEqual('prepare', self.execute()['nextAction'])
        self.assertFalse(self.execute()['hostResumeVerified'])
        self.dispatch.assert_called_once()
