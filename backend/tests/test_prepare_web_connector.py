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
