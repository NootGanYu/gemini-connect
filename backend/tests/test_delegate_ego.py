import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gemini_connect.delegate_browser import HumanBlock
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
          page.waitForFunction = () => { if (changeUrl) url += 'x'; };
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
