import asyncio
import io
import json
import os
import re
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

import test_delegation_probe as probe
from gemini_connect import cli, delegate_ego, workspace_init
from gemini_connect.connector_store import write_connector
from gemini_connect.delegate_browser import HumanBlock
from gemini_connect.settings import write_json


@unittest.skipUnless(hasattr(os, 'O_NOFOLLOW'), '需要支持安全探针的文件系统')
class DelegateReceiptCLITests(unittest.TestCase):
    # 仅复用第一阶段的夹具方法，让临时目录清理注册在本用例上。
    grant = probe.DelegationProbeTests.grant
    call = probe.DelegationProbeTests.call

    def setUp(self):
        probe.DelegationProbeTests.setUp(self)
        self.grant()
        self.bus.cancel(self.task)  # 释放夹具预占的任务，允许真实探针运行。
        state = self.state
        root = state.parent / 'demo'
        self.enterContext(patch.dict(os.environ, GEMINI_CONNECT_STATE_DIR=str(state)))
        write_json(state / 'runtime.json', {'port': 1})
        write_connector(state, 'demo', {'name': 'isolated'})
        self.common = ['--workspace', str(root), '--host', 'desktop', '--project', 'demo',
                       '--require', 'read', '--browser', 'ego', '--json']
        self.live = dict(project='demo', root=str(root), cid=probe.CID, service='isolated',
                         binding='test', effective=dict(read='allow', write='deny'), revision=1,
                         blockers=[], changes=[])
        self.enterContext(patch.object(workspace_init, 'access', side_effect=lambda *a, **kw: self.live.copy()))
        self.report_fields = {}
        self.driver = self.enterContext(patch.object(delegate_ego, '_invoke', side_effect=self.invoke))

        # 由真实探针建立工作区和宿主证据，不替换 readiness 或总线的判断。
        with patch('gemini_connect.connector_setup.prepare_web_connector', return_value={'ok': True}):
            prepared = self.command('workspace-init', 'prepare')
        task = prepared['task_id']
        output = state.parent / 'probe.output'
        write_json(output, self.command('workspace-init', 'verify', '--task-id', task))
        self.command('workspace-init', 'consume', '--task-id', task,
                     '--background-id', 'probe', '--output', str(output))
        self.assertEqual(self.command('readiness')['status'], 'ready')
        self.driver.reset_mock()
        self.baseline = self.task_ids()

    async def respond(self, task_id):
        call = self.call
        task = await call('get_pending_task', project='demo', task_id=task_id)
        match = re.search(r'path=(gc-probe-[0-9a-f]+\.txt)', task['prompt'])
        summary = (await call('read_file', path=match[1]))['content'] if match else 'done'
        report = await call('report_task_done', project='demo', task_id=task_id,
                            lease_token=task['lease_token'], status='completed', summary=summary, **self.report_fields)
        self.assertTrue(report['recorded'])

    def invoke(self, action, **inputs):
        if action == 'finish':
            return {'finished': True}
        self.assertEqual(action, 'send')
        asyncio.run(self.respond(inputs['taskId']))
        return dict(spaceId=5, name='test', label='p1', chatUrl='https://gemini.google.com/app/abc')

    def command(self, name, *args, rejected=False):
        out, err = io.StringIO(), io.StringIO()
        code = 0
        with redirect_stdout(out), redirect_stderr(err):
            try:
                cli.main([name, *self.common, *args])
            except SystemExit as exc:
                code = exc.code
        self.stdout = out.getvalue()
        result = json.loads(self.stdout or err.getvalue())
        self.assertEqual(code != 0, rejected, result.get('reason'))
        if rejected:
            self.assertFalse(result['ok'])
        return result

    def task_ids(self):
        return {task['task_id'] for task in self.bus.list_recent()}

    def receipt_pairs(self):
        with self.bus.store.tx() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='delegation_receipts'").fetchone():
                return []
            return [tuple(row) for row in db.execute('SELECT request_id, task_id FROM delegation_receipts')]

    def receipt(self, action, request, *args, session='session-A', rejected=False):
        return self.command('delegate', '--session-id', session, '--receipt', action,
                            '--request-id', request, *args, rejected=rejected)

    def prepare(self):
        result = self.command('delegate', '--session-id', 'session-A', '--receipt', 'prepare',
                              '--plan-ref', 'plan-1')
        self.assertTrue(result.get('request_id'))
        self.assertEqual(self.task_ids(), self.baseline)
        self.driver.assert_not_called()
        return result['request_id']

    def dispatch(self, request, *, rejected=False):
        return self.command('delegate', '--session-id', 'session-A', '--request-id', request,
                            '--wait', '--prompt', 'text', rejected=rejected)

    def assert_retrieved(self, result, task_id):
        self.assertEqual(result['phase'], 'retrieved')
        self.assertEqual(result['nextAction'], 'review')
        self.assertEqual(result['task_id'], task_id)
        self.assertEqual(result['summary'], 'done')

    def test_parallel_cli_pins_receipts_to_distinct_ego_chats(self):
        write_json(self.state / 'runtime.json', {'port': 1, 'parallelDelegation': 1})
        steps = []
        def browser(action, **inputs):
            task = inputs['taskId']
            steps.append((action, task))
            identity = dict(spaceId=task, name='Gemini '+task, label='p1')
            if action == 'submit':
                key = re.search(r'claim_key="([a-f0-9]+)"', inputs['prompt'])[1]
                grant = asyncio.run(self.call('get_pending_task', project='demo', task_id=task, claim_key=key))
                asyncio.run(self.call('report_task_done', project='demo', task_id=task,
                                      lease_token=grant['lease_token'], status='completed', summary=task))
            if action == 'confirm':
                return dict(identity, chatUrl='https://gemini.google.com/app/'+task)
            return identity
        self.driver.side_effect = browser
        for _ in range(2):
            prepared = self.command('delegate', '--session-id', 'session-A', '--receipt', 'prepare',
                                    '--plan-ref', 'pair', '--parallel', '2')
            result = self.dispatch(prepared['request_id'])
            self.assertEqual(result['summary'], result['task_id'])
            self.assertEqual(steps[-3:], [(stage, result['task_id']) for stage in ('open', 'submit', 'confirm')])
            self.assertNotIn('claim_key', self.stdout)
        self.assertNotEqual(steps[0][1], steps[-1][1])

    def test_parallel_item_approval_only_waits_for_that_item(self):
        write_json(self.state / 'runtime.json', {'port': 1, 'parallelDelegation': 1})
        grants, sent = {}, []

        def browser(action, **inputs):
            task = inputs['taskId']
            identity = dict(spaceId=task, name='Gemini '+task, label='p1')
            if action == 'submit':
                sent.append(task)
                key = re.search(r'claim_key="([a-f0-9]+)"', inputs['prompt'])[1]
                grants[task] = asyncio.run(self.call('get_pending_task', project='demo',
                                                     task_id=task, claim_key=key))
            if action == 'confirm':
                return dict(identity, chatUrl='https://gemini.google.com/app/'+task)
            return identity

        self.driver.side_effect = browser

        def finish_wait(task_id, **kwargs):
            grant = grants[task_id]
            asyncio.run(self.call('report_task_done', project='demo', task_id=task_id,
                                  lease_token=grant['lease_token'], status='completed', summary='done'))
            return self.bus.get(task_id)

        first, second = [self.command('delegate', '--session-id', 'session-A', '--receipt',
                                      'prepare', '--plan-ref', 'approval-pair', '--parallel', '2')['request_id']
                         for _ in range(2)]
        with patch.object(type(self.bus), 'wait', side_effect=finish_wait), \
                patch.object(delegate_ego.EgoPage, 'detect_block', return_value='approval'):
            result = self.dispatch(first)
        self.assertEqual(result['status'], 'completed')
        with patch.object(type(self.bus), 'wait', side_effect=finish_wait), \
                patch.object(delegate_ego.EgoPage, 'detect_block', return_value=None):
            sibling = self.dispatch(second)
        self.assertEqual(sibling['status'], 'completed')
        self.assertEqual(len(sent), 2)
        self.assertNotEqual(result['task_id'], sibling['task_id'])

    def test_parallel_account_blocks_pause_group_dispatch(self):
        write_json(self.state / 'runtime.json', {'port': 1, 'parallelDelegation': 1})

        for index, block in enumerate(('captcha', 'login', 'rate_limited')):
            grants = {}

            def browser(action, **inputs):
                task = inputs['taskId']
                identity = dict(spaceId=task, name='Gemini '+task, label='p1')
                if action == 'submit':
                    key = re.search(r'claim_key="([a-f0-9]+)"', inputs['prompt'])[1]
                    grants[task] = asyncio.run(self.call('get_pending_task', project='demo',
                                                         task_id=task, claim_key=key))
                if action == 'confirm':
                    return dict(identity, chatUrl='https://gemini.google.com/app/'+task)
                return identity

            self.driver.side_effect = browser
            plan = f'blocked-{index}'
            first, second = [self.command('delegate', '--session-id', 'session-A', '--receipt',
                                          'prepare', '--plan-ref', plan, '--parallel', '2')['request_id']
                             for _ in range(2)]
            with patch.object(delegate_ego.EgoPage, 'detect_block', return_value=block):
                failed = self.dispatch(first, rejected=True)
            self.assertEqual(failed['reason'], block)
            self.bus.cancel(failed['task_id'])
            self.driver.reset_mock()
            paused = self.dispatch(second, rejected=True)
            self.assertEqual(paused['reason'], 'parallel_paused')
            self.driver.assert_not_called()

    def test_parallel_send_stage_approval_does_not_pause_group(self):
        write_json(self.state / 'runtime.json', {'port': 1, 'parallelDelegation': 1})
        first, second = [self.command('delegate', '--session-id', 'session-A', '--receipt',
                                      'prepare', '--plan-ref', 'send-approval', '--parallel', '2')['request_id']
                         for _ in range(2)]

        def blocked_send(action, **inputs):
            task = inputs['taskId']
            if action == 'submit':
                raise HumanBlock('approval')
            return dict(spaceId=task, name='Gemini '+task, label='p1')

        self.driver.side_effect = blocked_send
        failed = self.dispatch(first, rejected=True)
        self.assertEqual(failed['reason'], 'approval')

        def browser(action, **inputs):
            task = inputs['taskId']
            identity = dict(spaceId=task, name='Gemini '+task, label='p1')
            if action == 'submit':
                key = re.search(r'claim_key="([a-f0-9]+)"', inputs['prompt'])[1]
                grant = asyncio.run(self.call('get_pending_task', project='demo',
                                              task_id=task, claim_key=key))
                asyncio.run(self.call('report_task_done', project='demo', task_id=task,
                                      lease_token=grant['lease_token'], status='completed', summary=task))
            if action == 'confirm':
                return dict(identity, chatUrl='https://gemini.google.com/app/'+task)
            return identity

        self.driver.side_effect = browser
        sibling = self.dispatch(second)
        self.assertEqual(sibling['status'], 'completed')

    def test_plain_wait_creates_one_receipt_in_task_database(self):
        result = self.command('delegate', '--wait', '--prompt', 'text')
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(self.task_ids() - self.baseline, {result['task_id']})
        self.driver.assert_called_once()
        pairs = self.receipt_pairs()
        self.assertTrue(result.get('request_id'), f"completed: request_id missing, receipts={pairs}")
        self.assertTrue(result.get('session_id'))
        self.assertEqual(pairs, [(result['request_id'], result['task_id'])])
        status = self.receipt('status', result['request_id'], session=result['session_id'])
        self.assertEqual(status['task_id'], result['task_id'])

    def test_readiness_denial_neither_enqueues_nor_sends(self):
        self.live['blockers'] = ['authorization_required']
        self.command('delegate', '--wait', '--prompt', 'text', rejected=True)
        self.assertEqual(self.receipt_pairs(), [])
        self.assertEqual(self.task_ids(), self.baseline)
        self.driver.assert_not_called()

    def test_prepared_request_can_only_dispatch_once(self):
        request = self.prepare()
        result = self.dispatch(request)
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['request_id'], request)
        self.assertEqual(result['session_id'], 'session-A')
        self.dispatch(request, rejected=True)
        self.assertEqual(self.receipt_pairs(), [(request, result['task_id'])])
        self.assertEqual(self.task_ids() - self.baseline, {result['task_id']})
        self.driver.assert_called_once()

    def test_report_approval_leaves_original_wait_active_without_touching_page(self):
        self.exercise_approval_wait(False)

    def test_authorized_return_only_after_the_original_report(self):
        self.exercise_approval_wait(True)

    def test_return_requires_a_bound_request_and_explicit_wait(self):
        self.command('delegate', '--wait', '--prompt', 'text', '--return-after-report', rejected=True)
        request = self.prepare()
        self.command('delegate', '--request-id', request, '--session-id', 'session-A', '--prompt', 'text',
                     '--return-after-report', rejected=True)
        self.receipt('status', request, '--return-after-report', rejected=True)
        self.driver.assert_not_called()

    def exercise_approval_wait(self, opt_in):
        request = self.prepare()

        def send(action, **inputs):
            if action == 'return_after_report':
                self.assertTrue(opt_in)
                self.assertEqual('completed', self.bus.get(waits[0])['status'])
                return {'returned': True}
            self.assertEqual('send', action)
            self.bus.claim(inputs['taskId'], 'demo', bound_cid=probe.CID)
            return dict(spaceId=5, name='test', label='p1', chatUrl='https://gemini.google.com/app/abc')

        waits = []
        def next_event(task_id, **kwargs):
            waits.append(task_id)
            if len(waits) == 2:
                asyncio.run(self.respond(task_id))
            return self.bus.get(task_id)

        self.driver.side_effect = send
        with patch.object(delegate_ego.EgoPage, 'detect_block', return_value='approval') as check, \
                patch.object(type(self.bus), 'wait', side_effect=next_event):
            result = self.command('delegate', '--session-id', 'session-A', '--request-id', request,
                                  '--wait', '--prompt', 'text', *(['--return-after-report'] if opt_in else []))
        self.assertEqual('completed', result['status'])
        self.assertEqual(waits, [result['task_id']] * 2)
        self.assertEqual([c.args[0] for c in self.driver.call_args_list],
                         ['send', 'return_after_report'] if opt_in else ['send'])
        check.assert_called_once()

    def test_approval_before_claim_still_blocks(self):
        request = self.prepare()
        self.driver.side_effect = None
        self.driver.return_value = dict(spaceId=5, name='test', label='p1', chatUrl='https://gemini.google.com/app/abc')
        with patch.object(delegate_ego.EgoPage, 'detect_block', return_value='approval'):
            result = self.dispatch(request, rejected=True)
        self.assertEqual('approval', result['reason'])
        self.driver.assert_called_once()

    def test_notify_claude_footer_must_match_exit_code(self):
        request = self.prepare()
        self.receipt('bind', request, '--background-id', 'job')
        result = self.dispatch(request)
        output = self.state.parent / 'job.output'
        raw = self.stdout
        args = ('--background-id', 'job', '--output', str(output), '--exit-code', '0')
        output.write_text(raw + '\n[exited with code 2]\n')
        self.receipt('notify', request, *args, rejected=True)
        output.write_text(raw + '\n[exited with code 0]\n')
        self.assert_retrieved(self.receipt('notify', request, *args), result['task_id'])
        self.assertEqual(self.receipt('notify', request, *args)['nextAction'], 'inspect')

    def test_notify_accepts_large_result_with_receipt_metadata_once(self):
        request = self.prepare()
        self.receipt('bind', request, '--background-id', 'job')
        self.report_fields['evidence'] = ['x' * 261750]
        result = self.dispatch(request)
        self.assertEqual(result['evidence'], self.report_fields['evidence'])
        output = self.state.parent / 'job.output'
        write_json(output, result)
        self.assertGreater(output.stat().st_size, 256 * 1024)
        args = ('--background-id', 'job', '--output', str(output), '--exit-code', '0')
        self.assert_retrieved(self.receipt('notify', request, *args), result['task_id'])
        self.assertEqual(self.receipt('notify', request, *args)['nextAction'], 'inspect')

    def test_notify_accepts_dispatch_stdout_when_nested_indentation_would_overflow(self):
        request = self.prepare()
        self.receipt('bind', request, '--background-id', 'job')
        self.report_fields['tests'] = {'groups': [['测'] * 26000]}
        result = self.dispatch(request)
        self.assertEqual(result['tests'], self.report_fields['tests'])
        output = self.state.parent / 'job.output'
        output.write_bytes(self.stdout.encode('utf-8'))
        args = ('--background-id', 'job', '--output', str(output), '--exit-code', '0')
        self.assert_retrieved(self.receipt('notify', request, *args), result['task_id'])

    def test_notify_rejects_one_byte_over_limit_without_consuming_receipt(self):
        request = self.prepare()
        self.receipt('bind', request, '--background-id', 'job')
        result = self.dispatch(request)
        output = self.state.parent / 'job.output'
        args = ('--background-id', 'job', '--output', str(output), '--exit-code', '0')
        # 仅填充合法 JSON 空白，确保拒绝原因是文件大小而非内容或关联字段。
        at_limit = self.stdout.encode('utf-8').ljust(320 * 1024, b' ')
        output.write_bytes(at_limit + b' ')
        rejected = self.receipt('notify', request, *args, rejected=True)
        self.assertEqual(rejected['reason'], 'notification_mismatch')
        output.write_bytes(at_limit)
        self.assert_retrieved(self.receipt('notify', request, *args), result['task_id'])

    def test_duplicate_notification_then_review_ack_and_finish(self):
        request = self.prepare()
        self.receipt('bind', request, '--background-id', 'job')
        result = self.dispatch(request)
        output = self.state.parent / 'job.output'
        write_json(output, result)
        args = ('--background-id', 'job', '--output', str(output), '--exit-code', '0')
        self.assert_retrieved(self.receipt('notify', request, *args), result['task_id'])
        duplicate = self.receipt('notify', request, *args)
        self.assertEqual(duplicate['nextAction'], 'inspect')
        self.receipt('review', request, '--decision', 'accept')
        self.assertEqual(self.receipt('ack', request)['nextAction'], 'cleanup')
        self.driver.assert_called_once()
        self.assertEqual(self.receipt('finish', request)['nextAction'], 'resume')
        self.assertEqual([c.args[0] for c in self.driver.call_args_list], ['send', 'finish'])
        self.assertEqual(self.driver.call_args.kwargs['session']['chatUrl'], result['chat_url'])

    def test_wrong_session_cannot_read_or_recover_request(self):
        result = self.command('delegate', '--session-id', 'session-A', '--wait', '--prompt', 'text')
        request = result['request_id']
        for action in ('status', 'recover'):
            self.receipt(action, request, session='session-B', rejected=True)
        self.assert_retrieved(self.receipt('recover', request), result['task_id'])
        self.driver.assert_called_once()

    def test_lost_notification_recovers_original_without_resending(self):
        request = self.prepare()
        result = self.dispatch(request)
        self.receipt('bind', request, '--background-id', 'lost-job')
        self.assert_retrieved(self.receipt('recover', request), result['task_id'])
        self.assertEqual(self.task_ids() - self.baseline, {result['task_id']})
        self.driver.assert_called_once()
