"""Offline tests only: disposable owner state, fake daemon and browser transports."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from gemini_connect import connector_ego, connector_setup, connector_store as cs, native_host
from gemini_connect.settings import write_json


class WebConnectorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        write_json(self.state / 'projects.json', {'projects': {'demo': {'root': tmp.name}}, 'default': 'other'})
        self.token = 'PrivateFake' * 4
        self.secret = {'token': 'FakeShared' * 4, 'projects': {'demo': {'token': self.token}}}
        cs.write_secret_config(self.state, self.secret)
        self.origin = 'https://live.example:9443'
        self.service = {'origin': self.origin, 'remoteEnabled': True, 'authMode': 'secret-url'}
        self.health = self.enterContext(patch.object(native_host, 'health', return_value=(self.origin, self.service)))
        self.ego = self.enterContext(patch.object(connector_ego.subprocess, 'run'))
        self.cdp = self.enterContext(patch('gemini_connect.delegate_browser.CdpClient'))
        self.actions = []

    def prepare(self, *statuses, browser='ego'):
        results = iter(statuses)

        def invoke(cmd, **kwargs):
            self.assertEqual(cmd, ['ego-browser', 'nodejs'])
            self.assertNotIn(self.token, str(kwargs))
            req = json.loads(kwargs['input'].split('await runConnector(')[-1].split('));\n')[0])
            self.actions.append(req['params']['action'])
            self.assertEqual(req['params']['name'], cs.connector_name(self.state, 'demo'))
            self.assertEqual(req['params']['digest'], hashlib.sha256(f'{self.origin}/mcp/{self.token}'.encode()).hexdigest())
            result = next(results)
            if isinstance(result, Exception):
                raise result
            return subprocess.CompletedProcess(cmd, 0, self.token, 'GC_CONNECTOR:' + result)

        self.ego.side_effect = invoke
        result = connector_setup.prepare_web_connector(self.state, 'demo', browser, cdp_port=9229)
        self.assertNotIn(self.token, json.dumps(result))
        for path in self.state.rglob('*.json'):
            if path.name != cs.SECRET_URL_FILENAME:
                self.assertNotIn(self.token, path.read_text())
        return result

    def test_create_then_reopen_and_recheck_without_verifying(self):
        result = self.prepare('focused', 'missing', 'absent', 'opened', 'ready', 'submitted', 'created',
                              'focused', 'listed', 'details', 'matched', 'finished')
        self.assertEqual(result, {'ok': True, 'reason': 'probe_possible', 'expected_cid': 'remote-secret:demo'})
        self.assertEqual(cs.connector_name(self.state, 'demo'), 'Gemini Connect · demo')
        self.assertEqual(cs.read_connector(self.state, 'demo')['verifiedAt'], 0)
        self.assertEqual(cs.read_secret_config(self.state), self.secret)
        self.assertTrue(self.prepare('focused', 'listed', 'matched', 'finished')['ok'])
        self.assertEqual(self.actions.count('submit'), 1)
        self.cdp.assert_not_called()

    def test_old_verified_metadata_or_unique_menu_alone_are_not_evidence(self):
        old = {'name': 'My App', 'lastVerify': 'ok', 'verifiedAt': 45}
        cs.write_connector(self.state, 'demo', old)
        for statuses in [('focused', 'missing', 'absent'), ('focused', 'listed', 'binding_unconfirmed'),
                         ('focused', 'missing', 'matched'), ('focused', 'duplicate_name')]:
            self.assertFalse(self.prepare(*statuses)['ok'])
        self.assertNotIn('open', self.actions)
        self.assertTrue(self.prepare('focused', 'listed', 'matched', 'finished')['ok'])
        self.assertEqual(cs.read_connector(self.state, 'demo'), old)

    def test_crash_barrier_is_written_before_submit_and_survives_rotation(self):
        first = self.prepare('focused', 'missing', 'absent', 'opened', 'ready', RuntimeError(self.token))
        self.assertEqual(first['reason'], 'submission_uncertain')
        self.assertTrue(json.loads(next((self.state / 'web_connectors').glob('*.json')).read_text())['observeOnly'])
        self.token = 'RotatedFake' * 4
        self.secret['projects']['demo']['token'] = self.token
        cs.write_secret_config(self.state, self.secret)
        self.assertFalse(self.prepare('focused', 'missing', 'absent')['ok'])
        self.assertEqual(self.actions.count('open'), 1)
        self.assertTrue(self.prepare('focused', 'listed', 'matched', 'finished')['ok'])

    def test_manual_consent_never_replays(self):
        first = self.prepare('focused', 'missing', 'absent', 'opened', 'ready', 'submitted', 'needs_human')
        self.assertEqual(first['reason'], 'needs_human')
        self.assertFalse(self.prepare('focused', 'missing', 'absent')['ok'])
        self.assertEqual(self.actions.count('submit'), 1)

    def test_offline_or_disabled_never_uses_config(self):
        write_json(self.state / 'config.json', {'origin': 'https://stale.example'})
        for response in [(None, {}), (self.origin, dict(self.service, remoteEnabled=False)),
                         (self.origin, dict(self.service, authMode='oauth'))]:
            self.health.return_value = response
            self.assertFalse(self.prepare()['ok'])
        self.ego.assert_not_called()
        self.assertIsNone(cs.read_connector(self.state, 'demo'))

    def test_reject_missing_or_shared_token_without_writing_credentials(self):
        for raw in [{}, {'token': self.token}, dict(self.secret, token=self.token)]:
            cs.write_secret_config(self.state, raw)
            self.assertEqual(self.prepare()['reason'], 'project_binding_required')
            self.assertEqual(cs.read_secret_config(self.state), raw)
        self.ego.assert_not_called()

    def test_legacy_requires_explicit_project_binding(self):
        cs.write_secret_config(self.state, {'token': self.token, 'project': 'demo'})
        self.assertTrue(self.prepare('focused', 'listed', 'matched', 'finished')['ok'])

    def test_duplicate_metadata_and_unknown_transport(self):
        cs.write_connector(self.state, 'other', {'name': 'gemini connect · DEMO'})
        self.assertEqual(self.prepare()['reason'], 'duplicate_name')
        self.assertFalse(self.prepare(browser='chrome')['ok'])
        self.ego.assert_not_called()
        self.cdp.assert_not_called()

    def test_live_origin_drift_stops_before_fill(self):
        self.health.side_effect = [(self.origin, self.service)] * 2 + [(None, {})]
        self.assertFalse(self.prepare('focused', 'missing', 'absent', 'opened', 'ready')['ok'])
        self.assertNotIn('submit', self.actions)

    def test_untrusted_transport_output_is_not_forwarded(self):
        self.assertEqual(self.prepare(self.token)['reason'], 'browser_unavailable')
        self.cdp.assert_not_called()

    def test_explicit_cdp_only(self):
        client = self.cdp.return_value
        client.evaluate.side_effect = ['focused', 'listed', 'matched']
        self.assertTrue(self.prepare(browser='cdp')['ok'])
        self.cdp.assert_called_once_with(9229, timeout=15)
        self.ego.assert_not_called()
        client.close.assert_called_once()


@unittest.skipUnless(shutil.which('node'), 'Node needed for offline DOM fixtures')
class DomTests(unittest.TestCase):
    def test_guarded_dom_and_task_space(self):
        test = Path(__file__).with_name('test_connector_ego.mjs')
        subprocess.run(['node', str(test)], check=True, timeout=15)

    def test_menu_fallback_only_removes_mention_typed_by_this_run(self):
        script = Path(__file__).parents[1] / 'gemini_connect' / 'connector_ego.js'
        scenario = r'''
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {webcrypto} from 'node:crypto';

const pageScript = readFileSync(__SCRIPT__, 'utf8');

class FakeElement {
  constructor(text = '', attrs = {}, width = 100) {
    this.tagName = 'DIV';
    this.innerText = text;
    this.attrs = {...attrs};
    this.offsetWidth = width;
    this.parentElement = null;
    this.children = [];
  }
  getAttribute(name) {
    return Object.prototype.hasOwnProperty.call(this.attrs, name) ? this.attrs[name] : null;
  }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  removeAttribute(name) { delete this.attrs[name]; }
  closest() { return null; }
  contains(child) { return child === this; }
  getBoundingClientRect() { return {width: 100, height: 22}; }
  querySelectorAll() { return []; }
  click() { this.clicks = (this.clicks || 0) + 1; }
}

function makeHarness(options = {}) {
  let now = 1000000;
  const navigations = [];
  const typed = [];
  const presses = [];
  const state = {
    entries: options.entries || [],
    menuItems: options.menuItems !== false,
    dialogs: [],
  };
  let editor = new FakeElement(options.text || '', {contenteditable: 'true'});
  const menuItem = new FakeElement(options.menuText ?? 'My App', {role: 'menuitem'});
  const manage = options.manage
    ? new FakeElement('管理关联应用', {role: 'menuitem'})
    : null;
  const docState = {activeElement: options.active === false ? null : editor};
  const makeDocument = () => ({
    body: {innerText: ''},
    readyState: 'complete',
    get activeElement() { return docState.activeElement; },
    set activeElement(value) { docState.activeElement = value; },
    querySelectorAll(selector) {
      const s = String(selector).replace(/\s+/g, ' ').trim();
      if (s.includes('ql-editor')) return [editor];
      if (s === '[role=menu] [role=menuitem]' || s === '[role="menu"] [role="menuitem"]')
        return state.menuItems ? [menuItem] : [];
      if (s === '[role="menuitem"],[role="option"],mat-option,.mention-item')
        return state.menuItems ? [menuItem] : [];
      if (s.startsWith('button,[role="button"],a')) {
        const items = [];
        if (state.menuItems) items.push(menuItem);
        if (manage) items.push(manage);
        return items;
      }
      if (s.includes('dialog') || s.includes('alertdialog') || s.includes('aria-modal'))
        return state.dialogs;
      return [];
    },
    querySelector(selector) {
      return this.querySelectorAll(selector)[0] || null;
    },
  });
  const doc = makeDocument();
  const bindEditor = node => {
    node.focus = () => { docState.activeElement = node; };
    return node;
  };
  bindEditor(editor);
  const rerender = text => {
    const previous = editor;
    editor = bindEditor(new FakeElement(text, {contenteditable: 'true'}));
    docState.activeElement = editor;
    return previous;
  };
  const advanceTime = ms => { now += ms; };
  let context;
  const page = {
    label: 'p1',
    openedBy: 'agent',
    url: async () => context.location.href,
    goto: async (url, opts) => {
      navigations.push({url, opts});
      context.location = new URL(url);
    },
    evaluate: async (fn, arg) => fn(arg),
    focus: async selector => { doc.activeElement = doc.querySelector(selector); },
    keyboard: {
      type: async text => {
        typed.push(text);
        doc.activeElement = editor;
        editor.innerText = (editor.innerText || '') + text;
      },
      press: async key => {
        presses.push(key);
        if (key === 'Backspace') editor.innerText = (editor.innerText || '').slice(0, -1);
      },
      insertText: async text => {
        typed.push(text);
        editor.innerText = (editor.innerText || '') + text;
      },
    },
    waitForFunction: async (fn, arg) => {
      if (!fn(arg)) throw Error('waitForFunction');
    },
    waitForSelector: async () => true,
  };
  const space = {
    pages: () => [page],
    tabs: () => [page],
    handOff: async () => {},
    finish: async () => {},
  };
  const win = {};
  win.top = win;
  context = vm.createContext({
    console,
    document: doc,
    window: win,
    location: new URL('https://gemini.google.com/app'),
    URL,
    Date: {now: () => { now += 100; return now; }},
    Math,
    JSON,
    Promise,
    setTimeout: fn => { fn(); return 0; },
    getComputedStyle: () => ({}),
    crypto: webcrypto,
    TextEncoder,
    HTMLInputElement: class {},
    HTMLTextAreaElement: class {},
    Event: class {},
    listTaskSpaces: async () => state.entries,
    taskSpace: async () => space,
  });
  vm.runInContext(pageScript, context);
  const recontext = () => {
    context.document = makeDocument();
    context.location = new URL(context.location.href);
    return context.document;
  };
  const run = (params, extra = {}) => context.runConnector({
    spaceName: 'demo', resume: false, params, ...extra,
  });
  return {
    context, doc, menuItem, manage, state, page, run,
    get editor() { return editor; },
    window: win,
    rerender, recontext, advanceTime,
    navigations, typed, presses,
    location: () => context.location.href,
    active: () => doc.activeElement,
  };
}

const results = {};

// A single @ typed by this setup run is recorded and can be removed.
{
  const h = makeHarness({text: '', active: true, menuText: 'My App'});
  const start = await h.run({action: 'start', name: 'My App', digest: 'd'});
  const afterStart = {
    text: h.editor.innerText,
    typed: [...h.typed],
    marker: !!h.window.__geminiConnectTypedMention,
  };
  const menu = await h.run({action: 'menu', name: 'My App', digest: 'd'});
  results.proven = {
    start, afterStart, menu,
    text: h.editor.innerText,
    typed: h.typed,
    presses: h.presses,
    nav: h.navigations.map(x => x.url),
    location: h.location(),
    markerCleared: h.window.__geminiConnectTypedMention === undefined,
  };
}

// Opening the @ menu re-renders the editor node inside the same document.
// Ownership must still hold without any editor reference or DOM attribute.
{
  const h = makeHarness({text: '', active: true, menuText: 'My App'});
  const start = await h.run({action: 'start', name: 'My App', digest: 'd'});
  const oldEditor = h.editor;
  h.rerender('@');
  const rerendered = {
    oldDetached: h.editor !== oldEditor,
    text: h.editor.innerText,
    active: h.active() === h.editor,
    marker: !!h.window.__geminiConnectTypedMention,
  };
  const menu = await h.run({action: 'menu', name: 'My App', digest: 'd'});
  results.rerendered = {
    start, rerendered, menu,
    text: h.editor.innerText,
    presses: h.presses,
    nav: h.navigations.map(x => x.url),
    markerCleared: h.window.__geminiConnectTypedMention === undefined,
  };
}

// Each ego-browser round may expose a different document wrapper object.
// The persisted window marker plus matching href still proves this page.
{
  const h = makeHarness({text: '', active: true, menuText: 'My App'});
  const start = await h.run({action: 'start', name: 'My App', digest: 'd'});
  const previousDoc = h.doc;
  const alternate = h.recontext();
  const cross = {
    documentIdentityChanged: alternate !== previousDoc,
    pageSeesAlternate: vm.runInContext('document', h.context) === alternate,
    marker: !!h.window.__geminiConnectTypedMention,
    text: h.editor.innerText,
  };
  const menu = await h.run({action: 'menu', name: 'My App', digest: 'd'});
  results.crossContext = {
    start, cross, menu, text: h.editor.innerText, presses: h.presses,
    nav: h.navigations.map(x => x.url),
    markerCleared: h.window.__geminiConnectTypedMention === undefined,
  };
}

// Real setup can span minutes: 250s exceeds the old 120s TTL but not 600s.
{
  const h = makeHarness({text: '', active: true, menuText: 'My App'});
  const start = await h.run({action: 'start', name: 'My App', digest: 'd'});
  h.advanceTime(250000);
  const menu = await h.run({action: 'menu', name: 'My App', digest: 'd'});
  results.longSetup = {
    start, menu, text: h.editor.innerText, presses: h.presses,
    nav: h.navigations.map(x => x.url),
    markerCleared: h.window.__geminiConnectTypedMention === undefined,
  };
}

// Beyond the widened TTL an unproven single @ is preserved.
{
  const h = makeHarness({text: '', active: true, menuText: 'My App'});
  const start = await h.run({action: 'start', name: 'My App', digest: 'd'});
  h.advanceTime(650000);
  const menu = await h.run({action: 'menu', name: 'My App', digest: 'd'});
  results.expired = {
    start, menu, text: h.editor.innerText, presses: h.presses,
    nav: h.navigations.length,
  };
}

// A pre-existing user @, normal draft, or blurred editor is preserved.
{
  const h = makeHarness({text: '@', active: true, menuText: 'My App'});
  const menu = await h.run({action: 'menu', name: 'My App', digest: 'd'});
  results.unownedAt = {
    menu, text: h.editor.innerText, presses: h.presses, nav: h.navigations.length,
  };
}
{
  const h = makeHarness({text: '@', active: false, menuText: 'My App'});
  const menu = await h.run({action: 'menu', name: 'My App', digest: 'd'}, {typedMention: true});
  results.blurred = {
    menu, text: h.editor.innerText, presses: h.presses,
    nav: h.navigations.length, focuses: h.active() === null,
  };
}
{
  const h = makeHarness({text: '@draft', active: true, menuText: 'My App'});
  const menu = await h.run({action: 'menu', name: 'My App', digest: 'd'});
  const h2 = makeHarness({text: 'hello', active: true});
  const startDraft = await h2.run({action: 'start', name: 'My App', digest: 'd'});
  results.drafts = {
    menu, text: h.editor.innerText, presses: h.presses,
    startDraft, startText: h2.editor.innerText, startTyped: h2.typed,
  };
}

// An explicit driver-side typedMention flag is accepted as ownership.
{
  const h = makeHarness({text: '@', active: true, menuText: 'Other App'});
  const menu = await h.run({action: 'menu', name: 'My App', digest: 'd', typedMention: true});
  results.explicit = {
    menu, text: h.editor.innerText, presses: h.presses,
    nav: h.navigations.map(x => x.url),
  };
}

// Existing open menu can be reused only while focused; fresh starts keep drafts.
{
  const h = makeHarness({text: '@\n', active: true, manage: true, menuText: 'My App'});
  const stepOpen = await h.context.connectorStep({
    action: 'start', name: 'My App', digest: 'd', reuseMenu: true,
  });
  const h2 = makeHarness({
    text: '@\n', active: true, manage: true, menuText: 'My App',
    entries: [{name: 'demo', id: 2, ownership: 'agent'}],
  });
  const reopen = await h2.run({action: 'start', name: 'My App', digest: 'd'});
  const h3 = makeHarness({text: '@\n', active: false, manage: true, menuText: 'My App'});
  const stepBlur = await h3.context.connectorStep({
    action: 'start', name: 'My App', digest: 'd', reuseMenu: true,
  });
  const h4 = makeHarness({text: '@\n', active: true, manage: false, menuText: 'My App'});
  const stepMenu = await h4.context.connectorStep({
    action: 'start', name: 'My App', digest: 'd', reuseMenu: true,
  });
  const h5 = makeHarness({text: '@\n', active: true, manage: false, menuText: 'My App'});
  const stepFresh = await h5.context.connectorStep({
    action: 'start', name: 'My App', digest: 'd',
  });
  results.reuse = {
    stepOpen, reopen, reopenTyped: h2.typed, reopenText: h2.editor.innerText,
    stepBlur, blurText: h3.editor.innerText,
    stepMenu, menuOpenText: h4.editor.innerText,
    stepFresh, freshText: h5.editor.innerText,
  };
}

console.log(JSON.stringify(results));
'''
        result = subprocess.run(['node', '--input-type=module'],
                                input=scenario.replace('__SCRIPT__', json.dumps(str(script))),
                                encoding='utf-8', capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data['proven']['start'], 'focused')
        self.assertEqual(data['proven']['afterStart'],
                         {'text': '@', 'typed': ['@'], 'marker': True})
        self.assertEqual(data['proven']['menu'], 'listed')
        self.assertEqual(data['proven']['text'], '')
        self.assertEqual(data['proven']['typed'], ['@'])
        self.assertEqual(data['proven']['presses'], ['Escape', 'End', 'Backspace'])
        self.assertIn('/customize/connectors', data['proven']['location'])
        self.assertEqual(data['proven']['nav'][-1],
                         'https://gemini.google.com/customize/connectors')
        self.assertTrue(data['proven']['markerCleared'])
        self.assertEqual(data['rerendered']['start'], 'focused')
        self.assertEqual(data['rerendered']['rerendered'],
                         {'oldDetached': True, 'text': '@', 'active': True, 'marker': True})
        self.assertEqual(data['rerendered']['menu'], 'listed')
        self.assertEqual(data['rerendered']['text'], '')
        self.assertEqual(data['rerendered']['presses'], ['Escape', 'End', 'Backspace'])
        self.assertEqual(data['rerendered']['nav'][-1],
                         'https://gemini.google.com/customize/connectors')
        self.assertTrue(data['rerendered']['markerCleared'])
        self.assertEqual(data['crossContext']['start'], 'focused')
        self.assertEqual(data['crossContext']['cross'],
                         {'documentIdentityChanged': True, 'pageSeesAlternate': True,
                          'marker': True, 'text': '@'})
        self.assertEqual(data['crossContext']['menu'], 'listed')
        self.assertEqual(data['crossContext']['text'], '')
        self.assertEqual(data['crossContext']['presses'], ['Escape', 'End', 'Backspace'])
        self.assertEqual(data['crossContext']['nav'][-1],
                         'https://gemini.google.com/customize/connectors')
        self.assertTrue(data['crossContext']['markerCleared'])
        self.assertEqual(data['longSetup']['start'], 'focused')
        self.assertEqual(data['longSetup']['menu'], 'listed')
        self.assertEqual(data['longSetup']['text'], '')
        self.assertEqual(data['longSetup']['presses'], ['Escape', 'End', 'Backspace'])
        self.assertEqual(data['longSetup']['nav'][-1],
                         'https://gemini.google.com/customize/connectors')
        self.assertTrue(data['longSetup']['markerCleared'])
        self.assertEqual(data['expired'],
                         {'start': 'focused', 'menu': 'input_not_empty', 'text': '@',
                          'presses': [], 'nav': 1})
        self.assertEqual(data['unownedAt'],
                         {'menu': 'input_not_empty', 'text': '@', 'presses': [], 'nav': 0})
        self.assertEqual(data['blurred'],
                         {'menu': 'input_not_empty', 'text': '@', 'presses': [],
                          'nav': 0, 'focuses': True})
        self.assertEqual(data['drafts'],
                         {'menu': 'input_not_empty', 'text': '@draft', 'presses': [],
                          'startDraft': 'input_not_empty', 'startText': 'hello', 'startTyped': []})
        self.assertEqual(data['explicit']['menu'], 'missing')
        self.assertEqual(data['explicit']['text'], '')
        self.assertEqual(data['explicit']['presses'], ['Escape', 'End', 'Backspace'])
        self.assertEqual(data['explicit']['nav'],
                         ['https://gemini.google.com/customize/connectors'])
        self.assertEqual(data['reuse'], {
            'stepOpen': 'menu_open', 'reopen': 'focused', 'reopenTyped': [],
            'reopenText': '@\n', 'stepBlur': 'input_not_empty', 'blurText': '@\n',
            'stepMenu': 'menu_open', 'menuOpenText': '@\n',
            'stepFresh': 'input_not_empty', 'freshText': '@\n',
        })
