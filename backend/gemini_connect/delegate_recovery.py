"""仅供本机宿主使用的消费记录。任务正文、结果与对话仍由已有总线和会话映射保管。"""
from __future__ import annotations

from hashlib import sha256
import json
import re
import secrets
import time

from .delegate_cli import _STATUS_EXIT, _result_payload
from .delegate_lifecycle import Budget, Identity, Target, Watch
from .delegate_sessions import is_chat_url
from .delegation import DelegationError, REPORT_STATUSES, TERMINAL, new_task_id


def _digest(*parts):
    return sha256(json.dumps(parts).encode()).hexdigest()


def _require(condition, reason):
    if not condition:
        raise DelegationError(reason, '无法安全推进委派，请核对本机任务关联与当前阶段。')


class Receipts:
    def __init__(self, bus, target: Target, session: str):
        _require(session and session.strip() and session != target.host, 'missing_host_session')
        self.bus = bus
        self.target = target
        root = target.root.resolve(strict=True)
        stat = root.stat()
        self.owner = _digest(bus.instance, str(root), stat.st_dev, stat.st_ino, target.project,
                             target.host, session, target.required, target.browser)
        with bus.store.tx() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS delegation_receipts(
                request_id TEXT PRIMARY KEY, owner TEXT NOT NULL, project TEXT NOT NULL,
                plan_ref TEXT NOT NULL, parent TEXT UNIQUE, round INTEGER NOT NULL,
                task_id TEXT UNIQUE, job TEXT, phase TEXT NOT NULL, send_state TEXT NOT NULL,
                outcome TEXT, conversation TEXT, decision TEXT, next_action TEXT,
                UNIQUE(owner, job))''')
            db.execute('''CREATE TABLE IF NOT EXISTS parallel_stops(
                group_id TEXT PRIMARY KEY, reason TEXT NOT NULL)''')
            db.execute('''CREATE TABLE IF NOT EXISTS parallel_requests(
                request_id TEXT PRIMARY KEY, group_id TEXT NOT NULL, width INTEGER NOT NULL)''')
        from . import parallel_deps
        self.scheduler = parallel_deps.DependencyScheduler(
            bus.store, snapshot_check=parallel_deps.git_snapshot_check(self.target.root))

    def _get(self, db, request_id):
        row = db.execute('SELECT * FROM delegation_receipts WHERE request_id=? AND owner=?',
                         (request_id, self.owner)).fetchone()
        _require(row, 'unknown_request')
        result = dict(row)
        group = db.execute('SELECT group_id,width FROM parallel_requests WHERE request_id=?', (request_id,)).fetchone()
        if group:
            result.update(group_id=group[0], parallel=group[1])
            stop = db.execute('SELECT reason FROM parallel_stops WHERE group_id=?', (group[0],)).fetchone()
            if stop:
                result['paused'] = stop[0]
        return result

    def status(self, request_id):
        with self.bus.store.tx() as db:
            row = self._get(db, request_id)
            return {k: v for k, v in row.items() if k not in ('owner', 'conversation')}

    def resume_state(self, request_id):
        """Classify an interrupted request without ever guessing that a send did not happen."""
        row = self.status(request_id)
        phase, send_state, job = row['phase'], row['send_state'], row.get('job')
        if phase == 'cancelled' or row.get('paused') == 'cancelled':
            action, reason = 'cancelled', 'cancelled'
        elif row.get('paused'):
            action, reason = 'paused', 'parallel_paused'
        elif send_state == 'unknown':
            action, reason = 'inspect', 'send_state_unknown'
        elif phase == 'prepared' and send_state == 'not_sent' and job:
            action, reason = 'inspect', 'job_bound_not_started'
        elif job:
            action, reason = 'reuse', ''
        elif send_state == 'not_sent' and phase == 'prepared':
            action, reason = 'dispatch', ''
        elif send_state == 'not_sent':
            action, reason = 'inspect', 'send_not_confirmed'
        elif send_state == 'confirmed':
            action, reason = 'inspect', 'job_missing'
        else:
            action, reason = 'inspect', 'state_unknown'
        return dict(action=action, reason=reason, state=row)

    def create(self, plan_ref, *, parent=None, parallel=None):
        # 只记录宿主计划的非敏感句柄，不接收任务正文或文件路径。
        _require(re.fullmatch(r'[\w.-]{1,128}', plan_ref), 'invalid_plan_ref')
        with self.bus.store.tx() as db:
            turn = 0
            if parent is not None:
                previous = self._get(db, parent)
                _require(previous['phase'] == 'acknowledged' and previous['next_action'] == 'rework'
                         and previous['plan_ref'] == plan_ref, 'rework_not_allowed')
                _require(parallel is None or parallel == previous.get('parallel'), 'group_mismatch')
                parallel = previous.get('parallel')
                turn = previous['round'] + 1
                _require(not db.execute('SELECT 1 FROM delegation_receipts WHERE parent=?', (parent,)).fetchone(),
                         'rework_already_created')
            request_id = 'req_' + secrets.token_hex(16)
            db.execute('''INSERT INTO delegation_receipts
                (request_id, owner, project, plan_ref, parent, round, phase, send_state)
                VALUES (?,?,?,?,?,?,'prepared','not_sent')''',
                       (request_id, self.owner, self.target.project, plan_ref, parent, turn))
            if parallel is not None:
                _require(type(parallel) is int and 2 <= parallel <= 8 and self.target.required == 'read'
                         and self.target.browser == 'ego', 'invalid_parallel')
                group_id = self.dependency_plan_id(plan_ref)
                _require(not db.execute("SELECT 1 FROM parallel_stops WHERE group_id=? AND reason='cancelled'",
                                        (group_id,)).fetchone(), 'cancelled')
                db.execute('INSERT INTO parallel_requests VALUES(?,?,?)',
                           (request_id, group_id, parallel))
        if parallel is not None:
            self.scheduler.set_plan_width(group_id, parallel)
        return request_id

    def dependency_plan_id(self, plan_ref):
        """Use the same owner-scoped key for scheduling, cancellation and receipts."""
        _require(re.fullmatch(r'[\w.-]{1,128}', plan_ref), 'invalid_plan_ref')
        return _digest(self.owner, plan_ref)

    def parallel_plan(self, plan_ref, *, cancel=False):
        """Include rework receipts created after the initial launch manifest."""
        group = self.dependency_plan_id(plan_ref)
        with self.bus.store.tx() as db:
            ids = [r[0] for r in db.execute(
                'SELECT request_id FROM parallel_requests JOIN delegation_receipts r USING(request_id) '
                'WHERE group_id=? AND owner=? AND plan_ref=? ORDER BY r.rowid', (group, self.owner, plan_ref))]
            _require(ids, 'unknown_plan')
            if cancel:
                # Block new revisions and revoke outstanding leases in the same transaction.
                db.execute("INSERT OR REPLACE INTO parallel_stops VALUES(?, 'cancelled')", (group,))
                for request_id in ids:
                    self._cancel_parallel(db, request_id)
        return [self.status(request_id) for request_id in ids]

    def cancel_parallel(self, request_id):
        """Revoke only this owner's lease. Never claim that a web generation stopped."""
        with self.bus.store.tx() as db:
            self._cancel_parallel(db, request_id)

    def _cancel_parallel(self, db, request_id):
        row = self._get(db, request_id)
        _require(row.get('parallel'), 'not_parallel')
        if row['phase'] not in ('prepared', 'dispatching'):
            return
        task = row['task_id'] and self.bus._row(db, row['task_id'])
        if task:
            if task['status'] in TERMINAL:
                return
            self.bus.cancel_in_transaction(db, row['task_id'], 'cancelled', 'Cancelled by the original host.')
        db.execute("UPDATE delegation_receipts SET phase='cancelled' WHERE request_id=?", (request_id,))

    def stop_sends(self, request_id, reason):
        with self.bus.store.tx() as db:
            row = self._get(db, request_id)
            if row.get('parallel'):
                db.execute('INSERT OR IGNORE INTO parallel_stops VALUES(?,?)', (row['group_id'], reason))

    def check_submit(self, request_id, task_id):
        with self.bus.store.tx() as db:
            row = self._get(db, request_id)
            _require(row['phase'] == 'dispatching' and row['task_id'] == task_id, 'cancelled')
            task = self.bus._row(db, task_id)
            _require(task and task['status'] not in TERMINAL, 'cancelled')
            stopped = row.get('paused')
            if stopped and task['status'] == 'queued':
                self.bus.cancel_in_transaction(db, task_id, 'cancelled', 'Parallel sends paused.')
                db.execute("UPDATE delegation_receipts SET phase='cancelled',send_state='not_sent' "
                           "WHERE request_id=?", (request_id,))
        _require(not stopped, 'parallel_paused')

    def bind_job(self, request_id, job):
        with self.bus.store.tx() as db:
            row = self._get(db, request_id)
            _require(re.fullmatch(r'[\w-]{1,128}', job) and job not in (request_id, row['task_id'])
                     and row['job'] in (None, job), 'job_mismatch')
            other = db.execute('SELECT request_id FROM delegation_receipts WHERE owner=? AND job=?',
                               (self.owner, job)).fetchone()
            _require(not other or other['request_id'] == request_id, 'job_reused')
            db.execute('UPDATE delegation_receipts SET job=? WHERE request_id=?', (job, request_id))

    def release_unstarted_job(self, request_id, job):
        """Only the launching host may undo a bind after a definite spawn failure."""
        with self.bus.store.tx() as db:
            released = db.execute(
                """UPDATE delegation_receipts SET job=NULL
                   WHERE owner=? AND request_id=? AND job=? AND phase='prepared'
                     AND task_id IS NULL AND send_state='not_sent'""",
                (self.owner, request_id, job))
            return released.rowcount == 1

    def dispatch(self, request_id, prompt, *, readiness, send, conversation, enabled=True,
                 budget=Budget(), clock=time.monotonic, enqueue_options=None):
        """send(task_id, parent_task_id, timeout) 复用共享驱动，观察只在后台命令内进行。"""
        _require(enabled, 'delegation_off')
        _require(enqueue_options is None or isinstance(enqueue_options, dict), 'invalid_enqueue_options')
        options = dict(enqueue_options or {})
        _require(options.keys() <= {'title', 'ttl', 'acceptance', 'acceptance_timeout_sec',
                                    'max_acceptance_attempts'}, 'invalid_enqueue_options')
        self.scheduler.check_request_dispatch(request_id)
        key = Identity(self.bus.instance, self.target.project, self.target.cid, new_task_id())
        watch = Watch(key, clock(), budget)
        ready = readiness(self.target)
        self.target.check(ready)
        if ready.get('worktree') is not None:
            _require(ready['worktree'] == str(self.target.root.resolve(strict=True)), 'workspace_mismatch')
            options['worktree'] = self.target.root
        _require(not watch.prepare(clock()).reason, 'prepare_timeout')
        parent_id = None
        with self.bus.store.tx() as db:
            row = self._get(db, request_id)
            _require(row['phase'] == 'prepared', 'already_started')
            _require(not row.get('paused'), 'parallel_paused')
            if row.get('parallel'):
                options.update(group=row['group_id'], width=row['parallel'], claim_key=secrets.token_hex(12))
            if row['parent']:
                parent = self._get(db, row['parent'])
                parent_id = parent['task_id']
                _require(_digest(conversation(parent_id)) == parent['conversation'], 'chat_mismatch')
            task_id = key.task_id
            _require(row['job'] != task_id, 'job_mismatch')
            db.execute("UPDATE delegation_receipts SET phase='dispatching', task_id=? WHERE request_id=?",
                       (task_id, request_id))
        # 持久化身份早于入队，即使命令中断也不能以同一请求重发。
        try:
            task = self.bus.enqueue(self.target.project, prompt, task_id=task_id,
                                    expected_cid=self.target.cid, **options)
        except DelegationError:
            with self.bus.store.tx() as db:
                db.execute("UPDATE delegation_receipts SET phase='rejected', task_id=NULL WHERE request_id=?",
                           (request_id,))
            raise
        _require(task['task_id'] == task_id and task['project'] == self.target.project, 'task_mismatch')
        watch.begin_send(clock())
        with self.bus.store.tx() as db:
            updated = db.execute("UPDATE delegation_receipts SET send_state='unknown' "
                                 "WHERE request_id=? AND phase='dispatching'", (request_id,)).rowcount
        if not updated:
            self.bus.cancel(task_id, reason='Cancelled before send.')
            raise DelegationError('cancelled', '请求已取消。')
        remaining = min(watch.sending + budget.send, watch.started + budget.total) - clock()
        _require(remaining > 0, 'send_timeout')
        if row.get('parallel'):
            send(task_id, parent_id, remaining, claim_key=options['claim_key'])
        else:
            send(task_id, parent_id, remaining)
        watch.sent = clock()
        with self.bus.store.tx() as db:
            db.execute("UPDATE delegation_receipts SET send_state='confirmed' WHERE request_id=?", (request_id,))
        return watch

    def wait(self, watch, signals, *, clock=time.monotonic):
        """仅供后台 CLI 等待；退出观察不改变任务、租约或验收状态。"""
        key = watch.identity
        _require((key.instance, key.project, key.cid) == (self.bus.instance, self.target.project, self.target.cid),
                 'task_mismatch')
        task = self.bus.get(key.task_id)
        while True:
            events = {} if task.get('status') in TERMINAL else signals(key)
            state = watch.observe(task, clock(), **events)
            if state.next_action != 'wait':
                # 网页观察期间总线可能已经接收回报，返回前再核对一次。
                if state.next_action != 'retrieve':
                    task = self.bus.get(key.task_id)
                    if task.get('status') in TERMINAL:
                        state = watch.observe(task, clock())
                return state
            delay = min(1, state.remaining)
            task = self.bus.wait(key.task_id, timeout=delay, poll=min(0.5, delay))

    def notify(self, request_id, job, exit_code, output, *, conversation):
        """仅在宿主匹配通知并首次读取输出之后调用，不信任输出携带的答案。"""
        row = self.status(request_id)
        _require(job and row['job'] == job and row['task_id'] and isinstance(output, dict)
                 and output.get('task_id') == row['task_id'] and output.get('project') == row['project']
                 and isinstance(output.get('status'), str) and output['status'] in TERMINAL
                 and type(exit_code) is int and exit_code == _STATUS_EXIT[output['status']],
                 'notification_mismatch')
        return self.recover(request_id, conversation=conversation, notification=output)

    def recover(self, request_id, *, conversation, notification=None, check_open=None):
        row = self.status(request_id)
        task_id = row['task_id']
        # Explicit recovery only. No second close after an ambiguous result:
        # the exact original space, tab and conversation must still be open.
        if (notification is None and check_open and row['phase'] == 'finishing'
                and row['decision'] == 'accept' and row['next_action'] == 'cleanup'
                and task_id and self.target.browser == 'ego' and check_open(task_id) is True):
            with self.bus.store.tx() as db:
                current = self._get(db, request_id)
                _require(current['phase'] == 'finishing' and current['task_id'] == task_id and
                         current['conversation'] == _digest(conversation(task_id)), 'chat_mismatch')
                db.execute("UPDATE delegation_receipts SET phase='acknowledged' WHERE request_id=?",
                           (request_id,))
            return dict(phase='acknowledged', nextAction='cleanup')
        if not task_id or row['phase'] in ('reviewed', 'acknowledged', 'finishing', 'finished'):
            return dict(phase=row['phase'], nextAction='inspect')
        task = self.bus.get(task_id)
        if not task and row['phase'] == 'dispatching':
            return dict(ok=False, phase='dispatching', task_id=task_id, reason='unknown_task', nextAction='inspect')
        _require(task and task.get('project') == self.target.project and task.get('task_id') == task_id,
                 'task_mismatch')
        status = task['status']
        if notification is not None:
            _require(notification['status'] == status, 'notification_mismatch')
        if status not in TERMINAL:
            return dict(phase=status, nextAction='wait')
        if status in REPORT_STATUSES:
            _require(task.get('claimed_by') == self.target.cid and (task.get('result') or {}).get('status') == status,
                     'unverified_report')
        chat = conversation(task_id) if status == 'completed' and self.target.browser == 'ego' else ''
        if status == 'completed' and self.target.browser == 'ego':
            _require(is_chat_url(chat), 'chat_mismatch')
            if notification is not None:
                _require(notification.get('chat_url') == chat, 'chat_mismatch')
        with self.bus.store.tx() as db:
            current = self._get(db, request_id)
            if current['phase'] != 'dispatching':
                if notification is not None or current['phase'] != 'retrieved':
                    return dict(phase=current['phase'], nextAction='inspect')
                _require(current['conversation'] == _digest(chat), 'chat_mismatch')
            if chat and row['parent']:
                _require(self._get(db, row['parent'])['conversation'] == _digest(chat), 'chat_mismatch')
            db.execute("""UPDATE delegation_receipts SET phase='retrieved', outcome=?, conversation=?
                          WHERE request_id=?""", (status, _digest(chat), request_id))
        return dict(_result_payload(task, chat_url=chat), phase='retrieved', nextAction='review')

    def review(self, request_id, decision, *, enabled=True, deliverable=None):
        # 只有赢得这次转换的主会话才能整合；中断后先核对产物，禁止盲目重放。
        accepted = None
        with self.bus.store.tx() as db:
            row = self._get(db, request_id)
            _require(row['phase'] == 'retrieved', 'review_not_allowed')
            _require(decision in ('accept', 'rework', 'takeover'), 'invalid_decision')
            _require(row['outcome'] == 'completed' or decision == 'takeover', 'not_completed')
            if decision == 'rework' and (not enabled or row['round'] >= 2 or self.target.browser != 'ego'):
                decision = 'takeover'
            action = 'cleanup' if decision == 'accept' and self.target.browser == 'ego' else decision
            if action == 'accept':
                action = 'resume'
            db.execute("UPDATE delegation_receipts SET phase='reviewed', decision=?, next_action=? WHERE request_id=?",
                       (decision, action, request_id))
            if decision == 'accept':
                accepted = (row.get('task_id'), row.get('outcome'))
        if accepted is not None:
            task_id, outcome = accepted
            content = deliverable if deliverable is not None else {
                'kind': 'summary',
                'summary': f'accepted:{outcome or ""}:{task_id or request_id}',
            }
            try:
                self.scheduler.accept_request(request_id, content)
            except DelegationError:
                # 回执本身仍保持原语义；未注册或无待验收节点时不影响 review。
                pass
        return decision

    def register_dependency_node(self, plan_id, node_id, *, depends_on=(), request_id=None,
                                 width=None):
        if request_id is not None:
            _require(self.status(request_id)['plan_ref'] == plan_id, 'plan_mismatch')
        return self.scheduler.register_node(self.dependency_plan_id(plan_id), node_id, depends_on=depends_on,
                                            request_id=request_id, width=width)

    def check_dependencies(self, request_id):
        return self.scheduler.check_request_dispatch(request_id)

    def ack(self, request_id):
        with self.bus.store.tx() as db:
            row = self._get(db, request_id)
            if row['phase'] in ('acknowledged', 'finishing', 'finished'):
                return 'inspect'
            _require(row['phase'] == 'reviewed', 'not_reviewed')
            db.execute("UPDATE delegation_receipts SET phase='acknowledged' WHERE request_id=?", (request_id,))
            return row['next_action']

    def finish(self, request_id, *, conversation, close):
        with self.bus.store.tx() as db:
            row = self._get(db, request_id)
            _require(row['phase'] == 'acknowledged' and row['next_action'] == 'cleanup', 'cleanup_not_allowed')
            task_id = row['task_id']
            _require(_digest(conversation(task_id)) == row['conversation'], 'chat_mismatch')
            db.execute("UPDATE delegation_receipts SET phase='finishing' WHERE request_id=?", (request_id,))
        result = close(task_id)
        if result.get('ok') is False:
            phase, action = 'acknowledged', 'cleanup'
        else:
            _require(result.get('ok') is True and result.get('finished') == task_id, 'uncertain_cleanup')
            phase, action = 'finished', 'resume'
        with self.bus.store.tx() as db:
            db.execute('UPDATE delegation_receipts SET phase=?, next_action=? WHERE request_id=?',
                       (phase, action, request_id))
        return action
