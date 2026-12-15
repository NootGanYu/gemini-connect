import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import uuid

from gemini_connect import codex_host as host


class CodexHostTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state = self.root / 'local'
        self.state.mkdir()
        self.codex = self.root / 'codex'
        self.codex.touch(mode=0o700)
        self.thread = str(uuid.uuid4())
        self.enterContext(patch.dict(os.environ, CODEX_THREAD_ID=self.thread, CODEX_SESSION_ID=self.thread,
                                     CODEX_APP_RUNTIME_CLI_PATH=str(self.codex)))
        self.worker = self.enterContext(patch.object(host.subprocess, 'Popen'))
        self.calls = []
        self.queues = []
        self.exit_code = 0
        self.queue_code = 0
        self.awaiting = False
        self.run = self.enterContext(patch.object(host.subprocess, 'run', side_effect=self.fake))
        self.task = 'gc_20261212_123456_123abc'
        self.request = 'req_' + 'a' * 32
        self.args = ['--workspace', str(self.root), '--project', 'demo']
        self.prompt = self.root / 'task.txt'
        self.prompt.write_text('private prompt')
        self.job = None

    def invoke(self, *argv):
        parser = argparse.ArgumentParser()
        host.arguments(parser)
        return host.execute(self.state, parser.parse_args(argv))

    def fake(self, command, **kwargs):
        command = list(map(str, command))
        if command[0] == str(self.codex):
            if '--help' in command:
                return subprocess.CompletedProcess(command, 0, b'queue --thread <id> --message <text>', b'')
            self.queues.append(command)
            return subprocess.CompletedProcess(command, self.queue_code, b'', b'private warning')
        args = command[command.index('gemini_connect.cli')+1:]
        self.calls.append(args)
        if '--receipt' in args:
            mode = args[args.index('--receipt')+1]
            data = dict(ok=True, phase='prepared', job=None)
            if mode == 'bind':
                data.update(job=args[args.index('--background-id')+1])
            if mode == 'notify':
                data.update(phase='retrieved', nextAction='review', summary='authoritative')
        elif args[0] == 'readiness':
            data = dict(ok=False, task_id=self.task, nextAction='verify', root=str(self.root), project='demo',
                        stage='prepared', cid='remote-secret:demo', host=host.HOST, required='read', browser='ego')
            if self.awaiting:
                data.update(stage='awaiting_notification', nextAction='consume')
        elif args[0] == 'delegate':
            data = dict(ok=True, task_id=self.task, session_id=host.session_id(self.thread), request_id=self.request,
                        project='demo', status='completed', summary='private answer', chat_url='https://example.test/app/abc')
        elif 'consume' in args:
            data = dict(ok=True, status='ready', workspaceReady=True, hostResumeVerified=True)
        else:
            data = dict(ok=True, task_id=self.task, project='demo', host=host.HOST, root=str(self.root),
                        cid='remote-secret:demo', browser='ego', required='read', status='awaiting_notification',
                        evidence=dict(claimed=True, read=True, reported=True, write=False), receipt='private receipt')
        return subprocess.CompletedProcess(command, self.exit_code, json.dumps(data).encode(), b'')

    def start(self, delegate=False):
        args = ['delegate', '--request-id', self.request, '--prompt-file', str(self.prompt)] if delegate else [
            'verify', '--task-id', self.task]
        data = self.invoke(*args, *self.args)
        self.assertTrue(data['ok'], data)
        self.job = data['job']
        self.assertNotIn('ticket', data)
        self.assertNotIn(self.thread, str(data))
        self.worker.assert_called_once()
        self.assertTrue(self.worker.call_args.kwargs['start_new_session'])
        self.assertEqual(self.worker.call_args.kwargs['stdin'], subprocess.DEVNULL)
        self.assertFalse(self.queues)

    def complete(self):
        host.worker(self.state, self.job)
        self.assertEqual(len(self.queues), 1)
        command = self.queues[0]
        self.assertEqual(command[command.index('--thread')+1], self.thread)
        message = command[command.index('--message')+1]
        self.assertIn(self.job, message)
        for private in ['private', self.request, self.task, self.thread, 'example.test', str(self.root)]:
            self.assertNotIn(private, message)
        self.ticket = re.search(r'--ticket ([a-f0-9]{32})', message)[1]

    def receive(self):
        return self.invoke('receive', '--job', self.job, '--ticket', self.ticket)

    def test_verify_and_consume_once(self):
        self.start()
        self.complete()
        self.assertEqual(self.receive()['status'], 'ready')
        self.assertEqual(self.receive()['nextAction'], 'inspect')
        self.assertEqual(sum('consume' in a for a in self.calls), 1)

    def test_delegate_binds_before_send_and_reviews_only_database_result(self):
        self.start(True)
        self.assertIn('bind', self.calls[-1])
        self.assertIn(self.job, self.calls[-1])
        self.prompt.write_text('changed after launch')
        self.complete()
        self.assertIn('--wait', self.calls[-1])
        self.assertNotIn('--return-after-report', self.calls[-1])
        self.assertNotIn('private prompt', str(self.worker.call_args))
        data = self.receive()
        self.assertEqual((data['summary'],data['nextAction']), ('authoritative','review'))
        self.assertIn('notify', self.calls[-1])
        self.assertNotIn('review', self.calls[-1])
        self.assertEqual(self.receive()['nextAction'], 'inspect')

    def test_missing_host_does_not_launch(self):
        with patch.dict(os.environ, CODEX_THREAD_ID=''):
            self.assertFalse(self.invoke('verify', '--task-id', self.task, *self.args)['ok'])
        self.worker.assert_not_called()

    def test_wrong_thread_or_token_does_not_consume(self):
        self.start()
        self.complete()
        other = str(uuid.uuid4())
        with patch.dict(os.environ, CODEX_THREAD_ID=other, CODEX_SESSION_ID=other):
            self.assertFalse(self.receive()['ok'])
        real = self.ticket
        self.ticket = 'c' * 32
        self.assertFalse(self.receive()['ok'])
        self.assertFalse(any('consume' in c for c in self.calls))
        self.ticket = real
        self.assertTrue(self.receive()['ok'])

    def test_output_tamper_not_accepted(self):
        self.start()
        self.complete()
        path = next(self.state.rglob(self.job+'.output'))
        path.write_bytes(path.read_bytes()+b' ')
        self.assertFalse(self.receive()['ok'])
        self.assertFalse(any('consume' in c for c in self.calls))

    def test_failed_verify_never_consumed(self):
        self.start()
        self.exit_code = 2
        self.complete()
        self.assertFalse(self.receive()['ok'])
        self.assertFalse(any('consume' in c for c in self.calls))

    def test_queue_failure_does_not_redeliver_or_resend(self):
        self.start()
        self.queue_code = 1
        self.complete()
        self.assertEqual(self.invoke('status','--job',self.job)['stage'], 'queue_failed')
        self.assertEqual(len(self.queues),1)
        self.assertEqual(sum('verify' in c for c in self.calls),1)

    def test_same_checkpoint_cannot_trigger_twice(self):
        self.start()
        self.assertFalse(self.invoke('verify', '--task-id', self.task, *self.args)['ok'])
        self.worker.assert_called_once()

    def test_symlink_is_never_accepted_as_notification_evidence(self):
        self.start()
        self.complete()
        output = next(self.state.rglob(self.job+'.output'))
        other = output.rename(self.root / 'outside')
        try:
            output.symlink_to(other)
        except OSError as exc:
            self.skipTest(f"filesystem does not allow symlinks: {exc}")
        self.assertFalse(self.receive()['ok'])
        self.assertFalse(any('consume' in c for c in self.calls))

    def test_cannot_claim_another_job_or_read_before_notice(self):
        self.start()
        self.assertFalse(self.invoke('status', '--job', '../escape')['ok'])
        self.assertFalse(self.invoke('receive', '--job', self.job, '--ticket', '0'*32)['ok'])
        self.assertFalse(any('consume' in c for c in self.calls))

    def test_worker_reentry_never_replays(self):
        self.start()
        self.complete()
        with self.assertRaises(FileExistsError):
            host.worker(self.state, self.job)
        self.assertEqual(len(self.queues),1)

    def recover(self):
        self.awaiting = True
        return self.invoke('recover', '--task-id', self.task, *self.args)

    def test_recover_requeues_existing_verified_output_only(self):
        self.start()
        self.queue_code = 1
        self.complete()
        output = next(self.state.rglob(self.job+'.output'))
        original = output.read_bytes()
        self.queue_code = 0
        recovered = self.recover()
        self.assertTrue(recovered['ok'], recovered)
        self.assertEqual(recovered['job'], self.job)
        self.assertEqual(recovered['nextAction'], 'await_notification')
        self.assertEqual(len(self.queues), 2)
        self.worker.assert_called_once()
        self.assertEqual(output.read_bytes(), original)
        self.assertFalse(self.receive()['ok'], 'the old ticket was invalidated')
        self.ticket = re.search(r'--ticket ([a-f0-9]{32})', self.queues[-1][-1])[1]
        self.assertEqual(self.receive()['status'], 'ready')
        self.assertFalse(self.recover()['ok'])
        self.assertEqual(len(self.queues), 2)
        self.assertEqual(sum('verify' in a for a in self.calls), 1)
        self.assertEqual(sum('consume' in a for a in self.calls), 1)
        self.assertFalse(any('recover' in a for a in self.calls))

    def test_lost_notice_recovery_requires_finished_job_and_original_thread(self):
        self.start()
        self.assertFalse(self.recover()['ok'])
        self.complete()
        other = str(uuid.uuid4())
        with patch.dict(os.environ, CODEX_THREAD_ID=other, CODEX_SESSION_ID=other):
            self.assertFalse(self.recover()['ok'])
        self.assertEqual(len(self.queues), 1)
        self.assertTrue(self.recover()['ok'])
        self.assertEqual(len(self.queues), 2)

    def test_recover_refuses_failed_verification(self):
        self.start()
        self.exit_code = 2
        self.complete()
        self.assertFalse(self.recover()['ok'])
        self.assertEqual(len(self.queues), 1)

    def test_recovery_does_not_reissue_a_changed_file(self):
        self.start()
        self.complete()
        output = next(self.state.rglob(self.job+'.output'))
        output.write_bytes(output.read_bytes() + b' ')
        self.assertEqual(self.recover()['reason'], 'output_changed')
        self.assertEqual(len(self.queues), 1)

    def test_new_ticket_can_be_consumed_before_queue_returns(self):
        self.start()
        self.complete()
        delivered = []
        def instant_queue(command, **kwargs):
            result = self.fake(command, **kwargs)
            if 'queue' in command and '--message' in command:
                self.ticket = re.search(r'--ticket ([a-f0-9]{32})', command[-1])[1]
                delivered.append(self.receive())
            return result
        self.run.side_effect = instant_queue
        self.assertTrue(self.recover()['ok'])
        self.assertTrue(delivered[0]['ok'], delivered)
        self.assertEqual(self.receive()['nextAction'], 'inspect')

    def test_launch_failure_releases_rework_job_and_erases_private_prompt(self):
        from gemini_connect.delegate_lifecycle import Target
        from gemini_connect.delegate_recovery import Receipts
        from gemini_connect.workspace_probe import task_bus
        book = Receipts(task_bus(self.state), Target(self.root, 'demo', host.HOST), host.session_id(self.thread))
        parent = book.create('same-plan')
        with book.bus.store.tx() as db:
            db.execute("UPDATE delegation_receipts SET phase='acknowledged', next_action='rework' "
                       "WHERE request_id=?", (parent,))
        self.request = book.create('same-plan', parent=parent)
        def control(directory, args):
            if 'bind' in args:
                book.bind_job(self.request, args[args.index('--background-id')+1])
            return dict(ok=True, **book.status(self.request))
        self.worker.side_effect = OSError('bootstrap failed')
        with patch.object(host, '_control', side_effect=control):
            cmd = ['delegate', '--request-id', self.request, '--prompt-file', str(self.prompt), *self.args]
            failure = self.invoke(*cmd)
            self.assertEqual(failure['reason'], 'launch_failed')
            self.assertFalse(list(self.state.rglob('prompt')))
            self.assertIsNone(book.status(self.request)['job'])
            self.assertEqual(book.status(self.request)['phase'], 'prepared')
            self.worker.side_effect = None
            retry = self.invoke(*cmd)
            self.assertTrue(retry['ok'], retry)
            self.assertEqual(book.status(self.request)['job'], retry['job'])
            self.assertEqual(book.status(self.request)['parent'], parent)
