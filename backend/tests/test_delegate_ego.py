import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gemini_connect.delegate_browser import HumanBlock
from gemini_connect.delegate_browser import PROBE_JS
from gemini_connect.delegate_ego import EgoPage, _invoke


class EgoTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.task = 'gc_20261212_010203_abcdef'
        self.record = dict(chatUrl='https://gemini.google.com/app/abc', spaceId=2, label='p1', name='demo')

    def page(self, previous=None, project='demo'):
        return EgoPage(self.directory, project, 'Gemini Connect', 'task', previous)

    @patch('gemini_connect.delegate_ego.subprocess.run')
    def test_official_cli_and_session_round_trip(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, '', 'notice\nGC_EGO:' + json.dumps(self.record))
        self.page().send(self.task, 'trigger')
        self.assertEqual(run.call_args.args[0], ['ego-browser', 'nodejs'])
        self.assertNotIn('.cdp(', run.call_args.kwargs['input'])
        self.assertEqual(self.page(self.task).chat_url(), self.record['chatUrl'])
        with self.assertRaisesRegex(HumanBlock, 'ego_session_mismatch'):
            self.page(self.task, 'other')
        run.return_value.stdout = 'GC_EGO:{"chatUrl":"https://gemini.google.com/app/def"}'
        with self.assertRaisesRegex(HumanBlock, 'chat_mismatch'):
            self.page(self.task).send('next', 'trigger')

    @patch('gemini_connect.delegate_ego.subprocess.run')
    def test_send_timeout_is_local_to_subprocess(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, 'GC_EGO:' + json.dumps(self.record))
        self.page().send(self.task, 'trigger')
        self.assertEqual(run.call_args.kwargs['timeout'], 120)
        page = self.page(self.task)
        page.send_timeout = 7.25
        run.side_effect = subprocess.TimeoutExpired('ego-browser', 7.25)
        with self.assertRaisesRegex(HumanBlock, 'ego_timeout'):
            page.send('next', 'trigger')
        self.assertEqual(run.call_args.kwargs['timeout'], 7.25)
        self.assertNotIn('7.25', run.call_args.kwargs['input'])
        self.assertEqual(run.call_count, 2)

    @unittest.skipUnless(shutil.which('node'), 'requires Node.js')
    def test_resolved_confirmation_is_not_a_new_approval(self):
        scenario = r'''
        const location = {href:'https://gemini.google.com/app/demo'};
        const getComputedStyle = () => ({});
        const visible = {getBoundingClientRect: () => ({width:10,height:10})};
        const buttons = ["Don't allow", "Allow once", "Always allow"].map(innerText => ({
          ...visible, innerText, disabled:true, getAttribute: () => null,
        }));
        const card = {...visible, textContent:'Let Gemini use Report task done?', querySelectorAll:()=>buttons};
        const document = {
          body:{innerText:''}, documentElement:{lang:'en'}, querySelector:()=>null,
          querySelectorAll:s=>s.startsWith('remy-confirmation')?[card]:
            s.startsWith('button,[role=')?buttons:[],
        };
        const probe = () => JSON.parse(__PROBE__).approval_card;
        const flags = [probe()];
        buttons[1].disabled = false;
        flags.push(probe());
        buttons.length = 0;
        flags.push(probe());
        console.log(JSON.stringify(flags));
        '''
        result = subprocess.run(['node', '--input-type=module'], input=scenario.replace('__PROBE__', PROBE_JS),
                                encoding='utf-8', capture_output=True, timeout=10, check=True)
        self.assertEqual(json.loads(result.stdout), [False, True, True])

    @unittest.skipUnless(shutil.which('node'), 'requires Node.js')
    def test_new_task_does_not_wait_for_unrelated_resources(self):
        script = Path(__file__).parents[1] / 'gemini_connect' / 'delegate_ego.js'
        scenario = r'''
        const page = {
          label: 'p1', openedBy: 'agent',
          goto: async (_, opts) => {
            if (opts?.waitUntil !== 'domcontentloaded' || opts.timeout < 31000)
              throw Error('navigation timed out');
          },
          evaluate: async () => JSON.stringify({input_ready:true, input_empty:false}),
          waitForFunction() {},
        };
        const taskSpace = async () => ({pages: () => [page]});
        console.log(JSON.stringify(await run({action: 'send', taskId: 'probe'})));
        '''
        result = subprocess.run(['node', '--input-type=module'], input=script.read_text(encoding='utf-8') + scenario,
                                encoding='utf-8', capture_output=True, timeout=10, check=True)
        self.assertEqual(json.loads(result.stdout), {'error': 'input_not_empty'})

    @unittest.skipUnless(shutil.which('node'), 'requires Node.js')
    def test_page_rechecks_before_finish_and_send(self):
        script = Path(__file__).parents[1] / 'gemini_connect' / 'delegate_ego.js'
        scenario = r'''
        const session = {spaceId: 2, label: 'p1', name: 'demo', chatUrl: 'https://gemini.google.com/app/abc'};
        const input = {session, connector: 'Gemini Connect', taskId: 'task1', prompt: 'claim task1'};
        const listTaskSpaces = async () => [{id: 2, name: 'demo', ownership: 'agent'}];
        let url, text, sends = 0, closes = 0;
        const page = {
          label: 'p1', openedBy: 'agent', url: async () => url,
          evaluate: async () => JSON.stringify({url, input_ready: true, input_empty: !text, input_text: text}),
          focus() {}, waitForSelector() {},
          click(selector) { if (selector.includes('send-button')) sends++; },
        };
        const taskSpace = async () => ({pages: () => [page], tabs: () => [page], finish() { closes++; }});
        async function exercise(action, changeUrl, extra = '') {
          url = session.chatUrl;
          text = '';
          page.waitForFunction = (_fn, _arg, options) => {
            if (changeUrl) url += 'x';
            if (sends && options.timeout < 45000) throw Error('late chat URL');
          };
          page.keyboard = {type() {}, insertText(value) { text = '@Gemini Connect\u00a0' + value + extra; }};
          const result = await run({...input, action});
          return [result.error || 'ok', sends, closes];
        }
        console.log(JSON.stringify([
          await exercise('finish', true), await exercise('finish', false),
          await exercise('send', false, ' private draft'), await exercise('send', false),
        ]));
        '''
        result = subprocess.run(['node', '--input-type=module'], input=script.read_text(encoding='utf-8') + scenario,
                                encoding='utf-8', capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [
            ['chat_mismatch', 0, 0], ['ok', 0, 1], ['composer_changed', 0, 1], ['ok', 1, 1],
        ])

    @unittest.skipUnless(shutil.which('node'), 'requires Node.js')
    def test_return_after_report_cannot_take_a_user_space_or_changed_chat(self):
        script = Path(__file__).parents[1] / 'gemini_connect' / 'delegate_ego.js'
        scenario = r'''
        const session = {spaceId: 2, label: 'p1', name: 'demo', chatUrl: 'https://gemini.google.com/app/abc'};
        let ownership, url, empty, takes = 0, returns = 0;
        const listTaskSpaces = async () => [{id:2, name:'demo', ownership}];
        const page = {label:'p1', openedBy:'agent', url:()=>url,
          evaluate:()=>JSON.stringify({url, input_ready:true, input_empty:empty, generating:false})};
        const space = {pages:()=>[page], tabs:()=>[page], handOff:()=>{returns++}};
        const takeOverTaskSpace = async () => { takes++; return space; };
        const taskSpace = async () => space;
        async function test(owner, chat, isEmpty, action='return_after_report') {
          ownership = owner; url = chat; empty = isEmpty;
          const result = await run({session, action});
          return [result.returned === true, takes, returns];
        }
        const original = session.chatUrl, handed = 'agentDelegatedToUser';
        console.log(JSON.stringify([
          await test('user', original, true), await test(handed, original, true, 'finish'),
          await test(handed, original+'x', true), await test(handed, original, false),
          await test(handed, original, true),
        ]));
        '''
        result = subprocess.run(['node', '--input-type=module'], input=script.read_text(encoding='utf-8') + scenario,
                                encoding='utf-8', capture_output=True, timeout=10, check=True)
        self.assertEqual(json.loads(result.stdout), [[False, 0, 0], [False, 0, 0], [False, 1, 1],
                                                     [False, 2, 2], [True, 3, 2]])

    @unittest.skipUnless(shutil.which('node'), 'requires Node.js')
    def test_probe_only_reports_idle_in_the_original_ready_chat(self):
        script = Path(__file__).parents[1] / 'gemini_connect' / 'delegate_ego.js'
        scenario = r'''
        const session = {spaceId: 2, label: 'p1', name: 'demo', chatUrl: 'https://gemini.google.com/app/abc'};
        const listTaskSpaces = async () => [{id: 2, name: 'demo', ownership: 'agent'}];
        let snapshot;
        const page = {label: 'p1', openedBy: 'agent', url: () => session.chatUrl,
                      evaluate: () => JSON.stringify(snapshot)};
        const taskSpace = async () => ({pages: () => [page]});
        async function probe(change) {
          snapshot = {url: session.chatUrl, input_ready: true, generating: false, ...change};
          const result = await run({session, action: 'probe'});
          return result.error || [result.generating, result.idle];
        }
        console.log(JSON.stringify([await probe({generating: true}), await probe({input_ready: false}),
          await probe({generating: undefined}), await probe({url: session.chatUrl + 'x'}),
          await probe({rate_limited: true}), await probe({})]));
        '''
        result = subprocess.run(['node', '--input-type=module'], input=script.read_text(encoding='utf-8') + scenario,
                                encoding='utf-8', capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [[True, False], [False, False], [False, False],
                                                     'chat_mismatch', 'rate_limited', [False, True]])

    @patch('gemini_connect.delegate_ego.time.monotonic', return_value=0)
    @patch('gemini_connect.delegate_ego.subprocess.run')
    def test_page_end_requires_generation_then_explicit_idle_per_send(self, run, clock):
        def receipt(data):
            run.return_value = subprocess.CompletedProcess([], 0, 'GC_EGO:' + json.dumps(data))

        page = self.page()
        receipt(self.record)
        page.send(self.task, 'trigger')
        self.assertIs(page.page_ended, False)
        for observation, ended in [({'idle': True}, False), ({'generating': True}, False),
                                   ({'error': 'chat_mismatch'}, False), ({'idle': True}, False),
                                   ({'generating': True}, False), ({'generating': False}, False),
                                   ({'idle': True}, True)]:
            clock.return_value += 9
            receipt(observation)
            self.assertEqual(page.detect_block(), observation.get('error'))
            self.assertIs(page.page_ended, ended)
            self.assertEqual(run.call_args.kwargs['timeout'], 20)
        receipt(self.record)
        page.send('next', 'trigger')
        self.assertIs(page.page_ended, False)
        clock.return_value += 9
        receipt({'idle': True})
        self.assertIsNone(page.detect_block())
        self.assertIs(page.page_ended, False)

    def test_never_fallback_to_new_chat(self):
        for task_id in [self.task, '../other']:
            with self.assertRaises(HumanBlock):
                self.page(task_id)

    @patch('gemini_connect.delegate_ego.subprocess.run')
    def test_no_resend_on_uncertain_result(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, 'GC_EGO:{"error":"send_unconfirmed"}')
        with self.assertRaisesRegex(HumanBlock, 'send_unconfirmed'):
            _invoke('send')
        run.assert_called_once()
