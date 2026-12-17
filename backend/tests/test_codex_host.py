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

    def test_parallel_waits_for_first_only_and_rejects_replay(self):
        from gemini_connect.settings import write_json

        write_json(self.state / 'runtime.json', dict(parallelDelegation=1))
        ready = dict(ok=True, status='ready', blockers=[], root=str(self.root), project='demo',
                     cid='remote-secret:demo', host=host.HOST, required='read', browser='ego',
                     workspaceReady=True, hostResumeVerified=True, verified={'read':'passed'},
                     effective={'read':'allow'})
        original = host._control

        def control(directory, argv):
            return ready if argv[0] == 'readiness' else original(directory, argv)

        def launch(argv, **kwargs):
            # Complete only the second worker. Neither job may wait for its sibling.
            if self.worker.call_count == 2:
                with patch.dict(os.environ, kwargs['env']):
                    self.assertTrue(os.environ['GEMINI_CONNECT_FIRST_TICKET'])
                    host.worker(self.state, argv[-1])

        self.worker.side_effect = launch
        base = ['parallel', *self.args, '--plan-ref', 'read-pair']
        run = [*base, '--prompt-file', str(self.prompt), '--prompt-file', str(self.prompt), '--wait-first']
        with patch.object(host, '_control', side_effect=control):
            result = self.invoke(*run)
            self.assertTrue(result['ok'], result)
            slow, fast = result['jobs']
            self.assertEqual(result['first']['job'], fast['job'])
            self.assertEqual(result['first']['nextAction'], 'review')
            self.assertEqual(self.invoke('status', '--job', slow['job'])['stage'], 'started')
            self.assertEqual(len(self.queues), 1)
            ticket = re.search(r'--ticket ([a-f0-9]{32})', self.queues[0][-1])[1]
            self.assertNotIn(ticket, str(result))
            again = self.invoke('receive', '--job', fast['job'], '--ticket', ticket)
            self.assertEqual(again['nextAction'], 'inspect')
            self.assertEqual(self.invoke(*run)['reason'], 'plan_already_started')
            self.assertEqual(self.worker.call_count, 2)
            self.assertEqual(len(self.invoke(*base, '--status')['requests']), 2)
            self.assertEqual(self.invoke(*base, '--cancel')['requests'][0]['phase'], 'cancelled')
            with patch.dict(os.environ, CODEX_THREAD_ID=str(uuid.uuid4()), CODEX_SESSION_ID=''):
                self.assertFalse(self.invoke(*base, '--status')['ok'])

    def ready_control(self):
        ready = dict(ok=True, status='ready', blockers=[], root=str(self.root), project='demo',
                     cid='remote-secret:demo', host=host.HOST, required='read', browser='ego',
                     workspaceReady=True, hostResumeVerified=True, verified={'read': 'passed'},
                     effective={'read': 'allow'})
        original = host._control

        def control(directory, argv):
            return ready if argv[0] == 'readiness' else original(directory, argv)

        return patch.object(host, '_control', side_effect=control)

    def parallel_book(self):
        from gemini_connect.delegate_lifecycle import Target
        from gemini_connect.delegate_recovery import Receipts
        from gemini_connect.workspace_probe import task_bus

        return Receipts(task_bus(self.state), Target(self.root, 'demo', host.HOST),
                        host.session_id(self.thread))

    def test_parallel_resume_reuses_confirmed_jobs_without_restarting(self):
        from gemini_connect.settings import write_json

        write_json(self.state / 'runtime.json', dict(parallelDelegation=1))
        base = ['parallel', *self.args, '--plan-ref', 'resume-confirmed']
        run = [*base, '--prompt-file', str(self.prompt), '--prompt-file', str(self.prompt)]
        with self.ready_control():
            started = self.invoke(*run)
            self.assertTrue(started['ok'], started)
            self.assertEqual(self.worker.call_count, 2)
            ids = [item['request_id'] for item in started['jobs']]
            book = self.parallel_book()
            with book.bus.store.tx() as db:
                db.execute("UPDATE delegation_receipts SET phase='dispatching', send_state='confirmed', "
                           "task_id=? WHERE request_id=?", (self.task, ids[0]))
            result = self.invoke(*run, '--resume')
            self.assertTrue(result['ok'], result)
            self.assertEqual(result['jobs'], started['jobs'])
            self.assertEqual([item['request_id'] for item in result['pending']], [ids[1]])
            self.assertEqual(result['pending'][0]['reason'], 'job_bound_not_started')
            self.assertEqual(self.worker.call_count, 2)
            self.assertEqual(book.status(ids[0])['send_state'], 'confirmed')
            self.assertEqual(book.status(ids[1])['send_state'], 'not_sent')
            self.assertEqual(book.status(ids[1])['job'], started['jobs'][1]['job'])

    def test_parallel_resume_redispatches_not_sent_once(self):
        from gemini_connect.settings import write_json

        write_json(self.state / 'runtime.json', dict(parallelDelegation=1))
        base = ['parallel', *self.args, '--plan-ref', 'resume-unsent']
        run = [*base, '--prompt-file', str(self.prompt), '--prompt-file', str(self.prompt)]
        launched = []

        def fail_second(argv, **kwargs):
            launched.append(argv[-1])
            if len(launched) == 2:
                raise OSError('bootstrap failed')

        self.worker.side_effect = fail_second
        with self.ready_control():
            partial = self.invoke(*run)
            self.assertFalse(partial['ok'])
            self.assertEqual(partial['reason'], 'launch_interrupted')
            self.assertEqual(self.worker.call_count, 2)
            requests = partial['requests']
            first_id, second_id = requests[0]['request_id'], requests[1]['request_id']
            first_job = requests[0]['job']
            self.assertTrue(first_job)
            self.assertIsNone(requests[1]['job'])
            book = self.parallel_book()
            with book.bus.store.tx() as db:
                db.execute("UPDATE delegation_receipts SET phase='dispatching', send_state='confirmed', "
                           "task_id=? WHERE request_id=?", (self.task, first_id))
            self.worker.side_effect = None
            resumed = self.invoke(*run, '--resume')
            self.assertTrue(resumed['ok'], resumed)
            self.assertEqual(self.worker.call_count, 3)
            jobs = {item['request_id']: item['job'] for item in resumed['jobs']}
            self.assertEqual(jobs[first_id], first_job)
            self.assertIsNotNone(jobs[second_id])
            self.assertNotEqual(jobs[second_id], first_job)
            self.assertEqual(book.status(second_id)['job'], jobs[second_id])
            self.assertEqual(book.status(second_id)['send_state'], 'not_sent')
            self.assertEqual(resumed['pending'], [])
            again = self.invoke(*run, '--resume')
            self.assertTrue(again['ok'], again)
            self.assertEqual(self.worker.call_count, 3)
            self.assertEqual(again['jobs'], resumed['jobs'])

    def test_parallel_resume_holds_unknown_send_without_retry(self):
        from gemini_connect.settings import write_json

        write_json(self.state / 'runtime.json', dict(parallelDelegation=1))
        base = ['parallel', *self.args, '--plan-ref', 'resume-unknown']
        run = [*base, '--prompt-file', str(self.prompt), '--prompt-file', str(self.prompt)]
        with self.ready_control():
            started = self.invoke(*run)
            self.assertTrue(started['ok'], started)
            ids = [item['request_id'] for item in started['jobs']]
            book = self.parallel_book()
            book.bus.enqueue('demo', 'queued but send unknown', task_id=self.task)
            with book.bus.store.tx() as db:
                db.execute("UPDATE delegation_receipts SET phase='dispatching', send_state='unknown', "
                           "task_id=? WHERE request_id=?", (self.task, ids[0]))
                db.execute("UPDATE delegation_receipts SET phase='dispatching', send_state='confirmed', "
                           "task_id=? WHERE request_id=?", (self.task + '-b', ids[1]))
            result = self.invoke(*run, '--resume')
            self.assertTrue(result['ok'], result)
            self.assertEqual(self.worker.call_count, 2)
            self.assertEqual(result['nextAction'], 'inspect')
            self.assertEqual([item['request_id'] for item in result['pending']], [ids[0]])
            self.assertEqual(result['pending'][0]['send_state'], 'unknown')
            self.assertEqual(result['pending'][0]['reason'], 'send_state_unknown')
            self.assertEqual(book.status(ids[0])['send_state'], 'unknown')
            self.assertEqual(book.bus.get(self.task)['status'], 'queued')
            self.assertEqual(len(result['jobs']), 2)

    def test_parallel_resume_rejects_mismatched_plan_and_is_idempotent(self):
        from gemini_connect.settings import write_json

        write_json(self.state / 'runtime.json', dict(parallelDelegation=1))
        first_prompt = self.root / 'first.txt'
        second_prompt = self.root / 'second.txt'
        first_prompt.write_text('first task')
        second_prompt.write_text('second task')
        base = ['parallel', *self.args, '--plan-ref', 'resume-guard']
        run = [*base, '--prompt-file', str(first_prompt), '--prompt-file', str(second_prompt)]
        with self.ready_control():
            started = self.invoke(*run)
            self.assertTrue(started['ok'], started)
            count = self.worker.call_count
            self.assertEqual(self.invoke(*run)['reason'], 'plan_already_started')
            second_prompt.write_text('changed task')
            self.assertEqual(self.invoke(*run, '--resume')['reason'], 'plan_mismatch')
            second_prompt.write_text('second task')
            third_prompt = self.root / 'third.txt'
            third_prompt.write_text('third task')
            wrong_width = self.invoke(*base, '--prompt-file', str(first_prompt),
                                      '--prompt-file', str(second_prompt),
                                      '--prompt-file', str(third_prompt), '--resume')
            self.assertEqual(wrong_width['reason'], 'plan_mismatch')
            wrong_plan = self.invoke('parallel', *self.args, '--plan-ref', 'different-plan',
                                     '--prompt-file', str(first_prompt),
                                     '--prompt-file', str(second_prompt), '--resume')
            self.assertEqual(wrong_plan['reason'], 'unknown_plan')
            wrong_project = self.invoke('parallel', '--workspace', str(self.root), '--project', 'other',
                                        '--plan-ref', 'resume-guard', '--prompt-file', str(first_prompt),
                                        '--prompt-file', str(second_prompt), '--resume')
            self.assertEqual(wrong_project['reason'], 'unknown_plan')
            other = str(uuid.uuid4())
            with patch.dict(os.environ, CODEX_THREAD_ID=other, CODEX_SESSION_ID=other):
                self.assertEqual(self.invoke(*run, '--resume')['reason'], 'unknown_plan')
            self.assertEqual(self.invoke(*run, '--resume', '--status')['reason'], 'invalid_options')
            self.assertEqual(self.worker.call_count, count)
            again = self.invoke(*run, '--resume')
            self.assertTrue(again['ok'], again)
            self.assertEqual(self.worker.call_count, count)
            self.assertEqual(again['jobs'], started['jobs'])

    def test_parallel_cancel_includes_rework_and_preserves_completed_siblings(self):
        from gemini_connect.settings import write_json
        from gemini_connect.delegation import DelegationError

        write_json(self.state / 'runtime.json', dict(parallelDelegation=1))
        base = ['parallel', *self.args, '--plan-ref', 'pair']
        with self.ready_control():
            started = self.invoke(*base, '--prompt-file', str(self.prompt),
                                  '--prompt-file', str(self.prompt))
        book = self.parallel_book()
        parent, sibling = [item['request_id'] for item in started['jobs']]
        with book.bus.store.tx() as db:
            db.execute("UPDATE delegation_receipts SET phase='acknowledged', next_action='rework' "
                       "WHERE request_id IN (?,?)", (parent, sibling))
        child = book.create('pair', parent=parent)
        other = book.create('other', parallel=2)
        status = self.invoke(*base, '--status')
        self.assertIn(child, [r['request_id'] for r in status['requests']])
        self.assertTrue(self.invoke(*base, '--cancel')['ok'])
        self.assertEqual(book.status(child)['phase'], 'cancelled')
        self.assertEqual(book.status(sibling)['phase'], 'acknowledged')
        self.assertEqual(book.status(other)['phase'], 'prepared')
        with self.assertRaises(DelegationError):
            book.create('pair', parent=sibling)

    def test_parallel_resume_respects_pause_and_cancel(self):
        from gemini_connect.settings import write_json

        write_json(self.state / 'runtime.json', dict(parallelDelegation=1))
        paused_base = ['parallel', *self.args, '--plan-ref', 'resume-paused']
        paused_run = [*paused_base, '--prompt-file', str(self.prompt), '--prompt-file', str(self.prompt)]
        cancelled_base = ['parallel', *self.args, '--plan-ref', 'resume-cancelled']
        cancelled_run = [*cancelled_base, '--prompt-file', str(self.prompt), '--prompt-file', str(self.prompt)]
        with self.ready_control():
            started = self.invoke(*paused_run)
            self.assertTrue(started['ok'], started)
            count = self.worker.call_count
            book = self.parallel_book()
            book.stop_sends(started['jobs'][0]['request_id'], 'rate_limited')
            paused = self.invoke(*paused_run, '--resume')
            self.assertFalse(paused['ok'])
            self.assertEqual(paused['reason'], 'parallel_paused')
            self.assertEqual(self.worker.call_count, count)
            started = self.invoke(*cancelled_run)
            self.assertTrue(started['ok'], started)
            count = self.worker.call_count
            self.assertTrue(self.invoke(*cancelled_base, '--cancel')['ok'])
            cancelled = self.invoke(*cancelled_run, '--resume')
            self.assertFalse(cancelled['ok'])
            self.assertEqual(cancelled['reason'], 'cancelled')
            self.assertEqual(self.worker.call_count, count)

    def test_worker_skips_queue_for_already_received_job_and_delivers_others(self):
        self.start(True)
        consumed = self.job
        path = host._location(self.state, consumed)
        (path / 'received').touch(mode=0o600)
        with patch.dict(os.environ, GEMINI_CONNECT_FIRST_TICKET='a' * 32):
            host.worker(self.state, consumed)
        self.assertEqual(self.queues, [])
        self.assertEqual(self.invoke('status', '--job', consumed)['stage'], 'received')

        self.request = 'req_' + 'b' * 32
        second = self.invoke('delegate', '--request-id', self.request,
                             '--prompt-file', str(self.prompt), *self.args)
        self.assertTrue(second['ok'], second)
        host.worker(self.state, second['job'])
        self.assertEqual(len(self.queues), 1)
        message = self.queues[0][self.queues[0].index('--message') + 1]
        self.assertIn(second['job'], message)

    def test_per_job_receive_and_queue_locks_do_not_block_other_jobs(self):
        self.start(True)
        first = self.job
        self.request = 'req_' + 'c' * 32
        second = self.invoke('delegate', '--request-id', self.request,
                             '--prompt-file', str(self.prompt), *self.args)
        self.assertTrue(second['ok'], second)
        first_path = host._location(self.state, first)
        second_path = host._location(self.state, second['job'])
        with host._job_lock(first_path):
            started = {}
            def queue_for_other():
                started['stage'] = host._queue(self.state, second_path, second['job'],
                                               str(self.codex), 'b' * 32)
            import threading
            thread = threading.Thread(target=queue_for_other)
            thread.start()
            thread.join(timeout=3)
            self.assertFalse(thread.is_alive(), 'another job must not be blocked')
            self.assertEqual(started.get('stage'), 'queued')
        self.assertEqual(len(self.queues), 1)
