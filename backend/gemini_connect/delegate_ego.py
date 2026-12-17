"""用 Ego 官方 Page API 派发；结果仍由本机任务总线收取。"""
from __future__ import annotations

from contextlib import ExitStack
import json
from pathlib import Path
import re
import subprocess
import time

from .delegate_browser import HumanBlock, PROBE_JS
from .delegate_sessions import is_chat_url
from .settings import read_json, state_lock, write_json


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
    # Parallel send phases cover the worst-case browser work in delegate_ego.js
    # (open navigation/editor readiness, focus-bound submit, post-click confirm).
    # The total active budget is split across these phases so a slow open cannot
    # consume submit time; lock-queue time is tracked separately.
    PHASE_WEIGHTS = {'open': 95.0, 'submit': 40.0, 'confirm': 65.0}
    LOCK_POLL = 0.15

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
        self.parallel = False
        self.before_submit = None
        # Queue wait is separate from active phase budgets; None scales it
        # from send_timeout (twice the active budget) and can be overridden.
        self.queue_timeout = None
        self.timings = {}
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
        inputs = dict(taskId=task_id, session=self.session, connector=self.connector, mode=self.mode)
        if self.parallel:
            session = self._send_parallel(prompt, inputs)
        else:
            started = time.monotonic()
            try:
                session = _invoke('send', prompt=prompt, timeout=self.send_timeout, **inputs)
            finally:
                self.timings = {'send': time.monotonic() - started}
        if not is_chat_url(session.get('chatUrl')) or (self.session and session['chatUrl'] != self.chat_url()):
            raise HumanBlock('chat_mismatch')
        self.session = dict(session, project=self.project, connector=self.connector, mode=self.mode)
        try:
            write_json(self.directory / f'{task_id}.json', self.session, mode=0o600)
        except OSError as exc:
            raise HumanBlock('ego_session_save_failed') from exc
        self.next_probe = time.monotonic() + 8

    def _send_parallel(self, prompt, inputs):
        active_budget = float(self.send_timeout or 120)
        weight_total = sum(self.PHASE_WEIGHTS.values())

        def phase_timeout(phase):
            # Each phase has its own allowance: opening the page and waiting
            # for the cross-process send lock must not drain submit/confirm.
            return active_budget * self.PHASE_WEIGHTS[phase] / weight_total

        queue_limit = self.queue_timeout
        if queue_limit is None:
            queue_limit = active_budget * 2

        timings = {'open': 0.0, 'lock_wait': 0.0, 'submit': 0.0, 'confirm': 0.0,
                   'execution': 0.0, 'total': 0.0}
        self.timings = timings
        overall_started = time.monotonic()
        try:
            # Navigation and the post-click wait are independent across tabs.
            opened = None
            if not self.session:
                phase_started = time.monotonic()
                try:
                    opened = _invoke('open', timeout=phase_timeout('open'), **inputs)
                finally:
                    timings['open'] = time.monotonic() - phase_started
            # Only focus-owning submit work is serialized. Queue time has its
            # own limit and is excluded from the active phase budgets.
            lock_started = time.monotonic()
            lock_acquired = False
            with ExitStack() as locks:
                try:
                    while True:
                        try:
                            locks.enter_context(state_lock(self.directory / 'send'))
                            break
                        except ValueError:
                            waited = time.monotonic() - lock_started
                            if waited >= queue_limit:
                                raise HumanBlock('ego_timeout') from None
                            delay = min(self.LOCK_POLL, max(0.0, queue_limit - waited))
                            time.sleep(delay)
                    lock_acquired = True
                    timings['lock_wait'] = time.monotonic() - lock_started
                    if self.before_submit:
                        self.before_submit()
                    submit_started = time.monotonic()
                    try:
                        sent = _invoke('submit', opened=opened, prompt=prompt,
                                       timeout=phase_timeout('submit'), **inputs)
                    finally:
                        timings['submit'] = time.monotonic() - submit_started
                finally:
                    if not lock_acquired:
                        timings['lock_wait'] = time.monotonic() - lock_started
            confirm_started = time.monotonic()
            try:
                session = _invoke('confirm', opened=sent, timeout=phase_timeout('confirm'), **inputs)
            finally:
                timings['confirm'] = time.monotonic() - confirm_started
            return session
        finally:
            timings['execution'] = timings['open'] + timings['submit'] + timings['confirm']
            timings['total'] = time.monotonic() - overall_started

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
