"""Isolated connector settings tab. Both transports run the same guarded DOM steps."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import subprocess

from .config import SECRET_URL_FILENAME
from .delegate_sessions import GEMINI_HOME


# No page text, exceptions, URLs or arbitrary fields cross this boundary.
_RESULTS = {
    'focused', 'listed', 'missing', 'absent', 'details', 'matched', 'opened', 'ready',
    'submitted', 'created', 'finished', 'wrong_origin', 'needs_human', 'duplicate_name',
    'binding_unconfirmed', 'form_changed', 'submission_uncertain', 'settings_unavailable',
    'input_not_empty', 'ego_unavailable', 'ego_user_control', 'binding_changed',
}


class ConnectorPage:
    def __init__(self, directory, project, browser, port, space, name, url):
        if not re.fullmatch('[0-9a-f]{24}', space):
            raise ValueError('Invalid space')
        self.script = Path(__file__).with_suffix('.js').read_text(encoding='utf-8')
        self.space = 'Gemini connector ' + space
        self.name = name
        self.url = url
        self.digest = hashlib.sha256(url.encode()).hexdigest()
        self.secret_path = str((directory / SECRET_URL_FILENAME).resolve())
        self.project = project
        self.client = None
        self.started = False
        if browser == 'cdp':
            from .delegate_browser import CdpClient

            self.client = CdpClient(port, timeout=15)
            target = self.client.new_tab(GEMINI_HOME)
            self.target_id = target['id']
            self.client.connect(target['webSocketDebuggerUrl'])

    def step(self, action):
        params = {'action': action, 'name': self.name, 'digest': self.digest}
        try:
            if self.client is None:
                result = self._ego(params)
            else:
                result = self._cdp(params)
            self.started = True
            if isinstance(result, str) and result in _RESULTS:
                return result
        except Exception:
            # Transport exceptions may contain the entire expression or stderr.
            pass
        return 'submission_uncertain' if action in ('submit', 'after') else 'browser_unavailable'

    def _ego(self, params):
        # The CLI may retain script source. Never interpolate a credential even
        # on stdin: Node reads the original owner file only on the submit step.
        request = {'spaceName': self.space, 'resume': self.started, 'params': params}
        if params['action'] == 'submit':
            request.update(secretPath=self.secret_path, project=self.project, origin=self.url.rsplit('/mcp/', 1)[0])
        script = self.script + '\nconsole.log("GC_CONNECTOR:" + await runConnector(' + json.dumps(request) + '));\n'
        proc = subprocess.run(['ego-browser', 'nodejs'], input=script, capture_output=True,
                              encoding='utf-8', timeout=45, check=False)
        receipts = [line.removeprefix('GC_CONNECTOR:') for line in
                    (proc.stdout + '\n' + proc.stderr).splitlines() if line.startswith('GC_CONNECTOR:')]
        if not proc.returncode and len(receipts) == 1:
            return receipts[0]
        return None

    def _cdp(self, params):
        client = self.client
        if params['action'] == 'start' and self.started:
            client.navigate(GEMINI_HOME)
        if params['action'] == 'submit':
            # websockets frame debugging can include plaintext outgoing data.
            if getattr(client.ws, 'debug', False) or getattr(client.ws.protocol, 'debug', False):
                return 'needs_human'
            params['url'] = self.url
        dom = self.script.partition('async function runConnector(')[0]
        result = client.evaluate(f'({dom})({json.dumps(params)})')
        if params['action'] == 'start' and result == 'focused':
            client.insert_text('@')
        return result

    def finish(self):
        if self.client is None:
            if self.step('finish') != 'finished':
                raise RuntimeError('Ego space unavailable')
        else:
            self.client.close_tab(self.target_id)

    def close(self):
        if self.client is not None:
            self.client.close()
