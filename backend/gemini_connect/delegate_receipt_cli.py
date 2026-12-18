"""本机工作区 Ego 派发与回执操作；只有派发命令等待，消费由宿主另行发起。"""

from contextlib import nullcontext
from functools import cache
from hashlib import sha256
import json
import re
import secrets
import time

from . import delegate_cli as cli, workspace_init
from .background_output import read_background_output
from .delegate_browser import CdpError, HumanBlock
from .delegate_ego import EgoPage
from .delegate_lifecycle import Budget, Target
from .delegate_recovery import Receipts
from .delegation import DelegationError, RESULT_LIMIT, TERMINAL
from .exit_codes import (EXIT_COMPLETED, EXIT_LOCAL_ERROR, EXIT_NEEDS_HUMAN, EXIT_RATE_LIMITED,
                         EXIT_SERVICE_UNAVAILABLE, EXIT_TIMED_OUT)
from .settings import read_json, state_lock


# 通知还包含回执元数据、JSON 缩进和末尾换行，不计入总线的结果限额。
_NOTIFICATION_LIMIT = RESULT_LIMIT + 64 * 1024
_FIELDS = {'plan_ref', 'parent_request_id', 'background_id', 'output', 'exit_code', 'decision'}
_REQUIRED = {'prepare': {'plan_ref'}, 'bind': {'background_id'},
             'notify': {'background_id', 'output', 'exit_code'}, 'review': {'decision'}}


def receipt_mode(args):
    action = args.receipt
    if getattr(args, 'parallel', None) and action != 'prepare':
        raise DelegationError('invalid_parallel', '--parallel 只能用于 --receipt prepare。')
    if args.return_after_report and (action or not args.request_id or not args.wait):
        raise DelegationError('invalid_receipt_options', '接回空间仅适用于明确等待的已准备请求。')
    fields = {name for name in _FIELDS if getattr(args, name) is not None}
    explicit = action or fields or args.session_id is not None or args.request_id is not None
    eligible = (args.browser == 'ego' and args.workspace and args.host and args.project
                and args.finish is None and args.continue_task is None and not args.no_wait and not args.no_browser)
    if not explicit and not eligible:
        return False
    required = _REQUIRED.get(action, set())
    allowed = required | ({'parent_request_id'} if action == 'prepare' else set())
    max_continues = getattr(args, 'max_continues', None)
    if (not eligible or args.force or args.app_name is not None or args.fresh_tab or args.new_chat
            or (max_continues is not None and max_continues < 0)
            or not required <= fields <= allowed
            or (action and (args.wait or args.title or args.acceptance or args.timeout != 900
                            or args.acceptance_timeout != 180 or args.max_acceptance_attempts != 3
                            or (max_continues is not None and max_continues != 3)))
            or (action == 'prepare' and args.request_id is not None)
            or (action and action != 'prepare' and not args.request_id)
            or ((action or args.request_id is not None) and not args.session_id)
            or args.request_id == '' or args.session_id == ''):
        raise DelegationError('invalid_receipt_options', '请核对工作区 Ego 的会话、请求和操作参数。')
    return True


def _notification(args, row):
    job, path = args.background_id, args.output.expanduser()
    if not job or row['job'] != job or path.name != job + '.output':
        raise DelegationError('notification_mismatch', '后台任务或输出文件不匹配。')
    output = read_background_output(path, limit=_NOTIFICATION_LIMIT, exit_code=args.exit_code)
    if (not isinstance(output, dict) or output.get('request_id') != args.request_id
            or output.get('session_id') != args.session_id):
        raise DelegationError('notification_mismatch', '通知与当前请求或会话不匹配。')
    return output


def _control(book, args, page):
    action, request = args.receipt, args.request_id

    def conversation(task):
        return page(task).chat_url()

    def close(task):
        page(task).finish()
        return dict(ok=True, finished=task)

    if action == 'prepare':
        request = book.create(args.plan_ref, parent=args.parent_request_id, parallel=getattr(args, 'parallel', None))
    elif action == 'bind':
        book.bind_job(request, args.background_id)
    elif action == 'notify':
        output = _notification(args, book.status(request))
        return book.notify(request, args.background_id, args.exit_code, output, conversation=conversation)
    elif action == 'recover':
        return book.recover(request, conversation=conversation, check_open=lambda task: page(task).can_finish())
    elif action == 'review':
        decision = book.review(request, args.decision)
        return dict(phase='reviewed', decision=decision, nextAction='ack')
    elif action in ('ack', 'finish'):
        next_action = book.ack(request) if action == 'ack' else book.finish(request, conversation=conversation, close=close)
        return dict(phase=book.status(request)['phase'], nextAction=next_action)
    return book.status(request)


def _dispatch(book, args, directory, page, prompt, handle, started):
    budget = Budget(total=args.timeout)
    request = args.request_id
    handle['stage'] = 'prepare'
    active = None
    parallel = request and book.status(request).get('parallel')
    if parallel and read_json(directory / 'runtime.json', {}).get('parallelDelegation') != 1:
        raise DelegationError('service_upgrade_required', '请先升级后台服务并刷新 Gemini 工具列表。')
    waiting_for_user = False
    max_continues = cli.resolve_max_continues(directory, args)
    continues_used = 0
    turn_started_wall = time.time()
    watch = None

    @cache
    def check(_target):
        result = workspace_init.readiness(directory, args)
        if result.get('ok') and not read_json(directory / 'runtime.json', {}).get('port'):
            raise DelegationError('service_unavailable', '本机服务未运行。')
        return result

    if request is None:
        # dispatch 的计时从调用时开始，先扣除本次准入检查的耗时。
        book.target.check(check(book.target))
    elapsed = time.monotonic() - started
    if elapsed >= min(budget.prepare, budget.total):
        raise DelegationError('prepare_timeout', '派发准备超时。')
    if request is None:
        request = book.create('plan-' + secrets.token_hex(16))
        handle['request_id'] = request
    budget = Budget(total=budget.total - elapsed, prepare=budget.prepare - elapsed)

    def send(task_id, parent, timeout, **credentials):
        nonlocal active, turn_started_wall
        handle.update(task_id=task_id, stage='send', nextAction='recover')
        active = page(parent)
        active.send_timeout = timeout
        active.required = args.require
        turn_started_wall = time.time()
        active.parallel = bool(parallel)
        if parallel:
            active.before_submit = lambda: book.check_submit(request, task_id)
        cli.send_trigger(active, task_id, args.project, ego=True, **credentials)

    def signals(key):
        nonlocal waiting_for_user, continues_used, turn_started_wall
        events = book.bus.observation_signals(key.task_id, key.project, key.cid)
        if not events['denied'] and not waiting_for_user:
            block = active.detect_block()
            # Approval is attributable to this item and only blocks its own
            # wait. Account-level failures stop new sends across the group.
            if parallel and block in ('captcha', 'login', 'rate_limited'):
                book.stop_sends(request, block)
            if block == 'approval':
                # A card outside the current grant requires a human. Once the
                # page has been handed off, wait only on the original bus.
                task = book.bus.get(key.task_id)
                waiting_for_user = (task.get('status') in ('claimed', 'running') and
                                    task.get('project') == key.project and task.get('claimed_by') == key.cid)
            if block and not waiting_for_user:
                handle['stage'] = 'blocked'
                raise HumanBlock(block)
        if parallel:
            has_local_wait, latest = book.bus.parallel_activity(key.task_id, key.project, key.cid, turn_started_wall)
        else:
            has_local_wait = (
                book.bus.has_active_tool_call(key.project, key.cid)
                or book.bus.has_pending_approval(key.project, key.cid)
            )
        page_ended = not waiting_for_user and not has_local_wait and getattr(active, 'page_ended', False)
        if page_ended and continues_used < max_continues and not events['denied'] and not events['accepting']:
            task = book.bus.get(key.task_id)
            in_retry = (
                task.get('acceptance_attempts', 0) > 0
                or (watch is not None and (watch.accepting is not None or watch.attempts > 0))
            )
            if (
                not in_retry
                and task.get('status') in ('claimed', 'running')
                and task.get('project') == key.project
                and task.get('claimed_by') == key.cid
                and (latest if parallel else
                     book.bus.latest_tool_activity(key.project, key.cid, since=turn_started_wall) is not None)
            ):
                continues_used += 1
                turn_started_wall = time.time()
                cli.send_continue(active, key.task_id, args.project, ego=True)
                if watch is not None:
                    watch.reset_page_end()
                return dict(denied=None, accepting=False, page_ended=False)
        return dict(denied=key if events['denied'] else None, accepting=events['accepting'],
                    page_ended=page_ended)

    watch = book.dispatch(request, prompt, readiness=check, send=send, budget=budget,
                          conversation=lambda task: page(task).chat_url(), enqueue_options=cli._enqueue_options(args))
    handle['stage'] = 'observe'
    try:
        state = book.wait(watch, signals)
    except (Exception, KeyboardInterrupt):
        # 网页探测或观察中断时，总线可能恰好收到了终态回报。
        task = book.bus.get(watch.identity.task_id)
        if task.get('status') not in TERMINAL:
            raise
        state = watch.observe(task, time.monotonic())
    handle['stage'] = state.stage
    if state.next_action != 'retrieve':
        raise DelegationError(state.reason or 'observation_unknown', '观察已停止，请恢复原请求，勿重发。')
    task = book.bus.get(watch.identity.task_id)
    payload = cli._result_payload(task, chat_url=active.chat_url(), duration_ms=int((time.monotonic() - started) * 1000))
    if active.allowed_once:
        payload['web_allowed_once'] = list(active.allowed_once.values())
    if active.allowed_always:
        payload['web_allowed_always'] = list(active.allowed_always.values())
    key = watch.identity
    if (args.return_after_report and waiting_for_user and task.get('status') == 'completed'
            and task.get('task_id') == key.task_id and task.get('project') == key.project
            and task.get('claimed_by') == key.cid and (task.get('result') or {}).get('status') == 'completed'):
        try:
            active.return_after_report()
            payload['space_returned'] = True
        except CdpError:
            # Do not lose a valid report or misrepresent a failed handback.
            payload['space_returned'] = False
    payload.update(request_id=request, session_id=handle['session_id'])
    return payload, cli._STATUS_EXIT[task['status']]


def run_receipt(directory, args, bus, checkout, connector, prompt, started):
    root = args.workspace.expanduser().resolve(strict=True)
    if root != checkout.resolve(strict=True) or not re.fullmatch(r'[a-zA-Z0-9_.:-]{1,80}', args.host):
        raise DelegationError('workspace_mismatch', '工作区与注册项目或宿主不匹配。')
    target = Target(root, args.project, args.host, args.require, args.browser)
    session = args.session_id or secrets.token_hex(16)
    book = Receipts(bus, target, session)
    handle = dict(project=args.project, session_id=session, request_id=args.request_id)

    # 续接和关闭必须使用刚刚通过回执核对的同一份本机映射。
    @cache
    def page(previous):
        return EgoPage(directory, args.project, connector, args.ui_mode, previous)

    try:
        if args.receipt:
            payload = dict(handle, ok=True)
            # A recovery must never race a still-running close of the same tab.
            guard = nullcontext()
            if args.receipt in ('recover', 'finish'):
                guard = state_lock(directory / 'receipt-locks' / sha256(args.request_id.encode()).hexdigest())
            with guard:
                payload.update(_control(book, args, page))
            code = EXIT_COMPLETED
        else:
            payload, code = _dispatch(book, args, directory, page, prompt, handle, started)
    except (Exception, KeyboardInterrupt) as exc:
        fallback = {'send': 'send_uncertain', 'observe': 'observation_unknown'}.get(handle.get('stage'), 'local_error')
        reason = 'interrupted' if isinstance(exc, KeyboardInterrupt) else getattr(exc, 'reason', fallback)
        if (handle.get('stage') == 'send' and handle.get('request_id')
                and reason not in ('approval', 'cancelled', 'parallel_paused')):
            book.stop_sends(handle['request_id'], reason)
        code = EXIT_LOCAL_ERROR
        if reason == 'service_unavailable':
            code = EXIT_SERVICE_UNAVAILABLE
        elif reason == 'rate_limited':
            code = EXIT_RATE_LIMITED
        elif reason.endswith('_timeout'):
            code = EXIT_TIMED_OUT
        elif isinstance(exc, CdpError) or reason in ('workspace_not_ready', 'permission_denied'):
            code = EXIT_NEEDS_HUMAN
        payload = dict(handle, ok=False, exit_code=code, reason=reason, error=reason, detail=str(exc) or reason)
    if not args.receipt and 'status' in payload:
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        if len(text.encode('utf-8')) + 1 > _NOTIFICATION_LIMIT:
            text = json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
        print(text)
    else:
        cli._print(payload, args.json)
    return code
