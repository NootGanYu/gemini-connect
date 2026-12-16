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


def _invoke(action, *, timeout=None, **inputs):
    if timeout is None:
        timeout = 120 if action == 'send' else 20
    params = json.dumps(dict(action=action, probe=PROBE_JS, **inputs), ensure_ascii=True)
    try:
        script = Path(__file__).with_suffix('.js').read_text(encoding='utf-8')
        proc = subprocess.run(
            ['ego-browser', 'nodejs'],
            input=script + f'\nconsole.log("GC_EGO:" + JSON.stringify(await run({params})));\n',
            encoding='utf-8', capture_output=True, timeout=timeout,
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
        self.required = 'read'
        self.task_id = None
        self.allowed_once = {}
        self.allowed_always = {}
        self.session = None
        self.send_timeout = None
        self.next_probe = 0
        self._reset_progress()
        if previous:
            if not re.fullmatch(r'gc_\d{8}_\d{6}_[0-9a-f]{6}', previous):
                raise HumanBlock('invalid_ego_task')
            record = read_json(self.directory / f'{previous}.json', {})
            if (not isinstance(record, dict) or record.get('project') != project
                    or record.get('connector') != connector or record.get('mode') != mode
                    or not is_chat_url(record.get('chatUrl'))):
                raise HumanBlock('ego_session_mismatch')
            self.session = record

    def _reset_progress(self):
        self._saw_generating = False
        self.page_ended = False

    def send(self, task_id, prompt, *, preserve_consents=False):
        self._reset_progress()
        if not preserve_consents:
            self.allowed_once.clear()
            self.allowed_always.clear()
        self.task_id = task_id
        session = _invoke('send', taskId=task_id, session=self.session, prompt=prompt,
                          connector=self.connector, mode=self.mode, timeout=self.send_timeout)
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

    def can_finish(self):
        return bool(self.session and _invoke('probe', session=self.session).get('canFinish') is True)

    def return_after_report(self):
        if not self.session or _invoke('return_after_report', session=self.session).get('returned') is not True:
            raise HumanBlock('ego_space_unavailable')

    def detect_block(self):
        if time.monotonic() < self.next_probe:
            return None
        self.next_probe = time.monotonic() + 8
        consent = None
        if self.task_id and self.session and self.mode == 'task':
            from .web_consent import allowed_tools, prefer_always
            tools = allowed_tools(self.directory.parent, self.project, self.connector, self.task_id, self.required)
            if tools:
                consent = dict(taskId=self.task_id, project=self.project, connector=self.connector,
                               tools=tools, seen=[*self.allowed_once, *self.allowed_always],
                               preferAlways=prefer_always(self.directory.parent), expires=int(time.time()*1000) + 4000)
        try:
            state = _invoke('probe', session=self.session, consent=consent)
        except HumanBlock as exc:
            if exc.block == 'chat_mismatch':
                self._reset_progress()
            return exc.block
        clicked = state.get('allowedTool')
        if clicked and consent and clicked.get('tool') in consent['tools']:
            log = self.allowed_always if clicked.get('choice') == 'always' else self.allowed_once
            log[clicked['key']] = clicked['tool']
        if state.get('generating') is True:
            self._saw_generating = True
            self.page_ended = False
        elif self._saw_generating and state.get('idle') is True:
            self.page_ended = True
        return None

    def finish(self):
        if not self.session or not _invoke('finish', session=self.session).get('finished'):
            raise HumanBlock('ego_finish_failed')
