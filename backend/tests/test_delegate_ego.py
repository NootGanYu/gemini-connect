from contextlib import contextmanager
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

    def test_parallel_send_splits_phase_budgets_and_records_timings(self):
        clock = [0.0]
        timeline = []
        held = [False]
        attempts = [0]
        opened = {'spaceId': 2, 'name': 'demo', 'label': 'p1'}

        class FakeTime:
            @staticmethod
            def monotonic():
                return clock[0]

            @staticmethod
            def sleep(_delay):
                clock[0] += 25.0

        @contextmanager
        def fake_lock(path):
            attempts[0] += 1
            self.assertEqual(path, self.directory / 'ego_sessions' / 'send')
            timeline.append(('lock_try', attempts[0], held[0]))
            if attempts[0] <= 2:
                raise ValueError('busy')
            held[0] = True
            try:
                yield
            finally:
                held[0] = False

        def fake_invoke(action, *, timeout=None, **inputs):
            timeline.append((action, timeout, held[0]))
            if action == 'open':
                self.assertNotIn('opened', inputs)
                clock[0] += 60.0
                return dict(opened)
            if action == 'submit':
                self.assertEqual(inputs['opened'], opened)
                clock[0] += 5.0
                return dict(opened)
            if action == 'confirm':
                self.assertEqual(inputs['opened'], opened)
                clock[0] += 30.0
                return dict(self.record)
            self.fail(f'unexpected action {action}')

        page = self.page()
        page.parallel = True
        page.send_timeout = 200.0
        page.before_submit = lambda: timeline.append(('before_submit', held[0]))
        secret = 'SECRET-TRIGGER-TOKEN'
        with (patch('gemini_connect.delegate_ego.time', FakeTime),
              patch('gemini_connect.delegate_ego._invoke', side_effect=fake_invoke),
              patch('gemini_connect.delegate_ego.state_lock', side_effect=fake_lock)):
            page.send(self.task, secret)
        self.assertEqual(timeline, [
            ('open', 95.0, False),
            ('lock_try', 1, False), ('lock_try', 2, False), ('lock_try', 3, False),
            ('before_submit', True), ('submit', 40.0, True),
            ('confirm', 65.0, False),
        ])
        self.assertAlmostEqual(page.timings['open'], 60.0)
        self.assertAlmostEqual(page.timings['lock_wait'], 50.0)
        self.assertAlmostEqual(page.timings['submit'], 5.0)
        self.assertAlmostEqual(page.timings['confirm'], 30.0)
        self.assertAlmostEqual(page.timings['execution'], 95.0)
        self.assertAlmostEqual(page.timings['total'], 145.0)
        self.assertNotIn(secret, repr(page.timings))
        self.assertEqual(page.chat_url(), self.record['chatUrl'])

    def test_parallel_before_submit_failure_releases_lock_without_submit_or_confirm(self):
        held = [False]
        calls = []

        @contextmanager
        def fake_lock(_path):
            held[0] = True
            calls.append(('lock', held[0]))
            try:
                yield
            finally:
                held[0] = False
                calls.append(('unlock', held[0]))

        def fake_invoke(action, *, timeout=None, **inputs):
            calls.append((action, held[0]))
            if action == 'open':
                return {'spaceId': 2, 'name': 'demo', 'label': 'p1'}
            self.fail(f'unexpected action {action}')

        def before_submit():
            calls.append(('before_submit', held[0]))
            raise HumanBlock('parallel_paused')

        page = self.page()
        page.parallel = True
        page.send_timeout = 200.0
        page.before_submit = before_submit
        with (patch('gemini_connect.delegate_ego._invoke', side_effect=fake_invoke),
              patch('gemini_connect.delegate_ego.state_lock', side_effect=fake_lock)):
            with self.assertRaisesRegex(HumanBlock, 'parallel_paused'):
                page.send(self.task, 'trigger')
        self.assertEqual(calls, [
            ('open', False), ('lock', True), ('before_submit', True),
            ('unlock', False),
        ])
        self.assertFalse(held[0])
        self.assertGreaterEqual(page.timings['open'], 0.0)
        self.assertEqual(page.timings['submit'], 0.0)
        self.assertEqual(page.timings['confirm'], 0.0)

    def test_parallel_queue_timeout_is_independent_of_send_budget(self):
        clock = [0.0]
        calls = []
        attempts = [0]

        class FakeTime:
            @staticmethod
            def monotonic():
                return clock[0]

            @staticmethod
            def sleep(_delay):
                clock[0] += 0.6

        def always_busy(_path):
            attempts[0] += 1
            calls.append(('lock', clock[0]))
            raise ValueError('busy')

        def fake_invoke(action, *, timeout=None, **inputs):
            calls.append((action, False))
            if action == 'open':
                return {'spaceId': 2, 'name': 'demo', 'label': 'p1'}
            self.fail(f'unexpected action {action}')

        page = self.page()
        page.parallel = True
        page.send_timeout = 50.0
        page.queue_timeout = 1.0
        with (patch('gemini_connect.delegate_ego.time', FakeTime),
              patch('gemini_connect.delegate_ego._invoke', side_effect=fake_invoke),
              patch('gemini_connect.delegate_ego.state_lock', side_effect=always_busy)):
            with self.assertRaises(HumanBlock) as raised:
                page.send(self.task, 'trigger')
        self.assertEqual(raised.exception.block, 'ego_timeout')
        self.assertEqual([entry[0] for entry in calls], ['open', 'lock', 'lock', 'lock'])
        self.assertEqual(attempts[0], 3)
        self.assertGreater(page.timings['lock_wait'], 1.0)
        self.assertEqual(page.timings['submit'], 0.0)
        self.assertEqual(page.timings['confirm'], 0.0)
        self.assertEqual(page.timings['execution'], 0.0)
        self.assertIsNone(page.session)

    @unittest.skipUnless(shutil.which('node'), 'requires Node.js')
    def test_task_mode_waits_retries_once_and_reports_distinct_stages(self):
        script = Path(__file__).parents[1] / 'gemini_connect' / 'delegate_ego.js'
        scenario = r'''
let document, getComputedStyle, taskSpace;
function timeoutError(message = 'timeout') {
  const err = new Error(message);
  err.name = 'TimeoutError';
  return err;
}
async function scenario(config = {}) {
  const editor = {offsetWidth: 100, innerText: ''};
  const waits = [];
  const clicks = [];
  const state = {active: false, taskClicks: 0, sends: 0, ...config};
  const taskButton = {
    innerText: '任务',
    offsetWidth: state.hidden ? 0 : 100,
    disabled: !!state.disabled,
    getAttribute(name) {
      if (name === 'aria-pressed') return state.active ? 'true' : 'false';
      if (name === 'aria-disabled') return state.disabled ? 'true' : null;
      return null;
    },
    getBoundingClientRect() {
      return state.hidden ? {width: 0, height: 0} : {width: 100, height: 32};
    },
  };
  document = {
    querySelectorAll(sel) {
      if (sel === 'button[aria-pressed], button.gem-segmented-button-action')
        return state.noButton ? [] : [taskButton];
      if (sel.includes('ql-editor') || sel.includes('contenteditable')) return [editor];
      return [];
    },
    querySelector() { return null; },
  };
  getComputedStyle = () => ({display: 'inline-flex', visibility: 'visible', opacity: '1', pointerEvents: 'auto'});
  const current = () => {
    const text = editor.innerText || '';
    return {
      url: 'https://gemini.google.com/app', input_ready: true,
      input_empty: text.trim() === '', input_text: text,
      generating: false, task_active: state.active,
      login_redirect: false, captcha_required: false,
      approval_card: false, rate_limited: false,
    };
  };
  const page = {
    label: 'p1', openedBy: 'agent',
    goto: async () => {},
    evaluate: async (fnOrProbe, arg) => {
      if (typeof fnOrProbe === 'string') return JSON.stringify(current());
      return fnOrProbe(arg);
    },
    focus: async () => {},
    keyboard: {
      type: async text => { editor.innerText = (editor.innerText || '') + text; },
      insertText: async text => { editor.innerText = (editor.innerText || '') + text; },
    },
    waitForSelector: async () => {},
    waitForFunction: async (fn, arg, opts = {}) => {
      waits.push(opts.timeout);
      if (opts.timeout === 45000) {
        if (!fn(arg)) throw timeoutError('editor wait');
        return;
      }
      if (opts.timeout === 30000) {
        if (!fn(arg)) throw timeoutError('task button wait');
        return;
      }
      if (opts.timeout === 15000) {
        state.confirmWaits = (state.confirmWaits || 0) + 1;
        if (state.confirmThrows > 0) {
          state.confirmThrows--;
          throw timeoutError('confirm timeout');
        }
        if (!fn(arg)) throw timeoutError('confirm wait');
        return;
      }
      throw Error(`unexpected timeout ${opts.timeout}`);
    },
    click: async (selector, opts = {}) => {
      clicks.push({selector, label: opts.label || ''});
      if (selector.startsWith('loc=role:button')) {
        state.taskClicks++;
        if (state.clickThrows > 0) {
          state.clickThrows--;
          const err = new Error('click failed');
          err.name = 'ClickError';
          throw err;
        }
        if (!state.activateOn || state.taskClicks >= state.activateOn) state.active = true;
        return;
      }
      if (selector.startsWith('loc=role:menuitem')) return;
      if (selector.includes('send-button')) state.sends++;
    },
  };
  taskSpace = async () => ({spaceId: 2, name: 'demo', pages: async () => [page]});
  const result = await run({
    action: 'submit', taskId: 'task1', connector: 'Gemini Connect',
    prompt: 'claim task1', mode: 'task', probe: 'probe',
  });
  return {
    result, waits, taskClicks: state.taskClicks, sends: state.sends,
    confirms: state.confirmWaits || 0,
    taskClicksUi: clicks.filter(c => c.selector.startsWith('loc=role:button'))
      .map(c => [c.selector, c.label]),
  };
}

console.log(JSON.stringify({
  missing: await scenario({noButton: true}),
  hidden: await scenario({hidden: true}),
  clickFailed: await scenario({clickThrows: 2}),
  retryClick: await scenario({clickThrows: 1, activateOn: 2}),
  retryConfirm: await scenario({activateOn: 2}),
  activeOnTimeout: await scenario({confirmThrows: 1}),
  success: await scenario({}),
}));
'''
        result = subprocess.run(['node', '--input-type=module'],
                                input=script.read_text(encoding='utf-8') + scenario,
                                encoding='utf-8', capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        identity = {'spaceId': 2, 'name': 'demo', 'label': 'p1'}
        self.assertEqual(data['missing']['result'],
                         {'error': 'task_mode_missing', 'code': 'TimeoutError'})
        self.assertEqual(data['missing']['taskClicks'], 0)
        self.assertEqual(data['missing']['waits'], [45000, 30000])
        self.assertEqual(data['hidden']['result'],
                         {'error': 'task_mode_missing', 'code': 'TimeoutError'})
        self.assertEqual(data['hidden']['taskClicks'], 0)
        self.assertEqual(data['clickFailed']['result'],
                         {'error': 'task_mode_click_failed', 'code': 'ClickError'})
        self.assertEqual(data['clickFailed']['taskClicks'], 2)
        self.assertEqual(data['clickFailed']['sends'], 0)
        for name in ('retryClick', 'retryConfirm', 'activeOnTimeout', 'success'):
            self.assertEqual(data[name]['result'], identity)
            self.assertEqual(data[name]['sends'], 1)
        self.assertEqual(data['retryClick']['taskClicks'], 2)
        self.assertIn(30000, data['retryClick']['waits'])
        self.assertIn(15000, data['retryClick']['waits'])
        self.assertEqual(data['retryConfirm']['taskClicks'], 2)
        self.assertEqual(data['retryConfirm']['confirms'], 2)
        self.assertEqual(data['activeOnTimeout']['taskClicks'], 1)
        self.assertEqual(data['activeOnTimeout']['confirms'], 1)
        self.assertEqual(data['success']['taskClicks'], 1)
        self.assertEqual(data['success']['waits'], [45000, 30000, 30000, 15000])
        self.assertEqual(data['success']['taskClicksUi'],
                         [['loc=role:button[name="任务"]', '切换 Gemini 任务模式']])
