import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from gemini_connect import web_consent
from gemini_connect.control_store import Store
from gemini_connect.delegation import DelegationBus, new_task_id
from gemini_connect.permission_scope import expand_permission_preset


class WebConsentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name).resolve()
        self.store = Store(self.state / 'control.sqlite3')
        self.bus = DelegationBus(self.store, self.state)
        self.cid = 'remote-secret:demo'
        self.task = new_task_id()
        self.bus.enqueue('demo', 'read only', task_id=self.task, expected_cid=self.cid)
        self.live = dict(root=str(self.state), project='demo', cid=self.cid, binding='active',
                         blockers=[], revision=1, effective={'read':'allow'})
        self.enterContext(patch.object(web_consent, '_web_binding', return_value=('Test app', 'private', str(self.state), True)))
        self.enterContext(patch.object(web_consent, 'access', side_effect=lambda *_: self.live))
        catalog = {'projects':{'demo':{'tasks':{}}},'plugins':[]}
        self.enterContext(patch.object(web_consent, 'health', return_value=('instance',{})))
        with self.store.tx() as db:
            db.execute("INSERT OR REPLACE INTO catalogs(instance,data) VALUES(?,?)", ('instance', json.dumps(catalog)))

    def policy(self, preset, cid=None, revision=1, **overrides):
        cid = cid or self.cid
        p = expand_permission_preset(preset, connection_id=cid)
        p.update(overrides)
        with self.store.tx() as db:
            db.execute('INSERT OR REPLACE INTO policies VALUES (?,?,?,?)', (cid, 'demo', revision, json.dumps(p)))

    def allowed(self, **change):
        params = dict(project='demo', name='Test app', task_id=self.task, required='read')
        return web_consent.allowed_tools(self.state, **dict(params, **change))

    def test_only_explicit_live_scoped_full_trust(self):
        self.policy('full_trust', 'remote-secret')
        self.assertFalse(self.allowed())
        for preset in ['readonly', 'standard']:
            self.policy(preset)
            self.assertFalse(self.allowed())
        self.policy('full_trust', revision=0)
        self.assertFalse(self.allowed())
        self.policy('full_trust', power='deny')
        self.assertFalse(self.allowed())
        self.policy('full_trust')
        self.assertIn('get_pending_task', self.allowed())
        self.assertNotIn('report_task_done', self.allowed())
        self.bus.claim(self.task, 'demo', bound_cid=self.cid)
        self.assertIn('report_task_done', self.allowed())
        self.assertFalse(self.allowed(name='Other app'))
        self.assertFalse(self.allowed(task_id=new_task_id()))
        self.assertNotIn('apply_patch', self.allowed())
        self.assertIn('apply_patch', self.allowed(required='write'))
        self.live['revision'] = 2
        self.assertFalse(self.allowed())
        self.policy('readonly', revision=2)
        self.assertFalse(self.allowed())

    def test_terminal_task_and_revoked_binding_never_auto_approve(self):
        self.policy('full_trust')
        self.live['blockers'] = ['binding_revoked']
        self.assertFalse(self.allowed())
        self.live['blockers'] = []
        self.bus.cancel(self.task)
        self.assertFalse(self.allowed())

    def test_only_explicit_user_preference_selects_always(self):
        path = self.state / 'ui_prefs.json'
        self.assertFalse(web_consent.prefer_always(self.state))
        for raw in ['{', 'null', '{"webToolConsent":true}', '{"webToolConsent":"once"}']:
            path.write_text(raw)
            self.assertFalse(web_consent.prefer_always(self.state))
        path.write_text('{"webToolConsent":"always"}')
        self.assertTrue(web_consent.prefer_always(self.state))
        self.policy('readonly')
        self.assertFalse(self.allowed())

    @unittest.skipUnless(shutil.which('node'), 'requires Node.js')
    def test_once_button_bound_to_live_task_and_unique_unambiguous_card(self):
        js = (Path(__file__).parents[1] / 'gemini_connect' / 'delegate_ego.js').read_text(encoding='utf-8')
        scenario = r"""
        const location = new URL('https://gemini.google.com/app/abc');
        const window = {}; window.top = window;
        const getComputedStyle = () => ({});
        let once = 0, persistent = 0;
        const node = (innerText, click) => ({innerText, click, isConnected:true, getAttribute:()=>null,
          closest:()=>null, getBoundingClientRect:()=>({width:30,height:10})});
        const question = node('Let Gemini use report task done?');
        const button = node('Allow once',()=>once++);
        const more = node('Always allow',()=>persistent++);
        const buttons=[question,node("Don't allow"),button,more];
        const heading=node('Test app');
        const card=node('');
        card.querySelectorAll = s => s.includes('button')?buttons:s.includes('h3')?[heading]:[];
        const query=node('get_pending_task task_id="task1" and project="demo"');
        const cards=[card];
        const document = {querySelectorAll:s=>s.includes('remy-confirmation')?cards:s.includes('user-query')?[query]:[],
                           querySelector:()=>null};
        const params={project:'demo',connector:'Test app',taskId:'task1',tools:['report_task_done'],
                      chatUrl:location.href, expires:Date.now()+5000, seen:[]};
        const runOnce = extra => confirmTool({...params,...extra});
        const assert=(await import('node:assert/strict')).default;
        for(const change of [{taskId:'task2'}, {project:'other'}, {connector:'Other'}, {tools:[]},
              {expires:0}, {chatUrl:location.href+'x'}]) assert.ok(!runOnce(change));
        cards.push(card); assert.ok(!runOnce({}));cards.pop();
        question.innerText='Let Gemini use delete file?';assert.ok(!runOnce({}));
        question.innerText='Let Gemini use report task done?';button.disabled=true;assert.ok(!runOnce({}));
        button.disabled=false;buttons.push(node('Allow once'));assert.ok(!runOnce({}));buttons.pop();
        const approved=runOnce({});assert.equal(approved.tool,'report_task_done');
        assert.ok(!runOnce({seen:[approved.key]}));
        assert.deepEqual([once,persistent],[1,0]);
        assert.ok(!runOnce({preferAlways:true, connector:'Another app'}));
        assert.ok(!runOnce({preferAlways:true, tools:[]}));
        buttons.push(node('始终允许'));
        assert.ok(!runOnce({preferAlways:true}));
        buttons.pop();
        const saved = runOnce({preferAlways:true});
        assert.equal(saved.choice, 'always');
        assert.deepEqual([once,persistent],[1,1]);
        assert.ok(!runOnce({preferAlways:true,seen:[saved.key]}));
        more.innerText = '始终允许';
        assert.equal(runOnce({preferAlways:true}).choice,'always');
        assert.deepEqual([once,persistent],[1,2]);
        more.disabled = true;
        assert.equal(runOnce({preferAlways:true}).choice,'once');
        assert.deepEqual([once,persistent],[2,2]);
        """
        sub = subprocess.run(['node', '--input-type=module'], input=js+scenario, capture_output=True,
                             text=True, timeout=10)
        self.assertEqual(sub.returncode, 0, sub.stderr)
