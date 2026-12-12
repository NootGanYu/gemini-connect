"""用 Ego 官方 Page API 派发；结果仍由本机任务总线收取。"""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import time

from .delegate_browser import HumanBlock, PROBE_JS
from .delegate_sessions import is_chat_url
from .settings import read_json, write_json


def _invoke(action, **inputs):
    params = json.dumps(dict(action=action, probe=PROBE_JS, **inputs), ensure_ascii=True)
    try:
        script = Path(__file__).with_suffix('.js').read_text(encoding='utf-8')
        proc = subprocess.run(
            ['ego-browser', 'nodejs'],
            input=script + f'\nconsole.log("GC_EGO:" + JSON.stringify(await run({params})));\n',
            encoding='utf-8', capture_output=True, timeout=120 if action == 'send' else 20,
        )
    except subprocess.TimeoutExpired as exc:
        raise HumanBlock('ego_timeout') from exc
    except OSError as exc:
        raise HumanBlock('ego_unavailable') from exc
    # macOS 上 Ego 的 console.log 输出到 stderr，仅解析约定前缀的回执。
    lines = (proc.stdout + '\n' + (proc.stderr or '')).splitlines()
    line = next((s for s in lines if s.startswith('GC_EGO:')), '')
    try:
        result = json.loads(line.removeprefix('GC_EGO:'))
    except ValueError as exc:
        raise HumanBlock('ego_invalid_response') from exc
    if not isinstance(result, dict) or proc.returncode:
        raise HumanBlock('ego_failed')
    if result.get('error'):
        raise HumanBlock(result['error'])
    return result


class EgoPage:
    def __init__(self, directory, project, connector, mode, previous=None):
        self.directory = directory / 'ego_sessions'
        self.project = project
        self.connector = connector
        self.mode = mode
        self.session = None
        self.next_probe = 0
        if previous:
            if not re.fullmatch(r'gc_\d{8}_\d{6}_[0-9a-f]{6}', previous):
                raise HumanBlock('invalid_ego_task')
            record = read_json(self.directory / f'{previous}.json', {})
            if (not isinstance(record, dict) or record.get('project') != project
                    or record.get('connector') != connector or record.get('mode') != mode
                    or not is_chat_url(record.get('chatUrl'))):
                raise HumanBlock('ego_session_mismatch')
            self.session = record

    def send(self, task_id, prompt):
        session = _invoke('send', taskId=task_id, session=self.session, prompt=prompt,
                          connector=self.connector, mode=self.mode)
        if not is_chat_url(session.get('chatUrl')) or (self.session and session['chatUrl'] != self.chat_url()):
            raise HumanBlock('chat_mismatch')
        self.session = dict(session, project=self.project, connector=self.connector, mode=self.mode)
        try:
            write_json(self.directory / f'{task_id}.json', self.session, mode=0o600)
        except OSError as exc:
            raise HumanBlock('ego_session_save_failed') from exc
        self.next_probe = time.monotonic() + 8

    def chat_url(self):
        return self.session['chatUrl']

    def detect_block(self):
        if time.monotonic() < self.next_probe:
            return None
        self.next_probe = time.monotonic() + 8
        try:
            _invoke('probe', session=self.session)
        except HumanBlock as exc:
            return exc.block
        return None

    def finish(self):
        if not self.session or not _invoke('finish', session=self.session).get('finished'):
            raise HumanBlock('ego_finish_failed')
