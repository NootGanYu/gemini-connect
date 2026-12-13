"""接入探针：只对独占创建的随机文件做有界验收，不运行项目命令。"""
from __future__ import annotations

from contextlib import closing, contextmanager
import hashlib
import os
import re
import secrets
import stat
import time

from .connector_store import connector_name
from .control_store import Store
from .delegate_browser import CdpClient, GeminiPage
from .delegate_cli import send_trigger
from .delegate_ego import EgoPage
from .delegation import DelegationBus, TERMINAL, stable_instance
from .project_registry import Projects


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def busy(directory, project):
    with Store.readonly(directory / 'control.sqlite3') as db:
        return bool(db.execute(
            "SELECT 1 FROM delegation_tasks WHERE instance=? AND project=? "
            "AND status IN ('queued','claimed','running') LIMIT 1", (stable_instance(directory), project)
        ).fetchone())


def task_bus(directory):
    registry = directory / 'projects.json'
    projects = Projects(registry, None, directory) if registry.is_file() else None
    return DelegationBus(Store(directory / 'control.sqlite3', note_instance='workspace-init'), directory, projects)


def _path(run):
    path = run['path']
    if not re.fullmatch(r'gc-probe-[0-9a-f]{32}\.txt', path):
        raise ValueError('invalid_probe')
    return path


@contextmanager
def _root(root, run):
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if [info.st_dev, info.st_ino] != run['scope']['directory']:
            raise ValueError('workspace_changed')
        yield fd
    finally:
        os.close(fd)


def create(root, run, save):
    original = secrets.token_hex(20)
    run.update(path=f'gc-probe-{secrets.token_hex(16)}.txt', original=digest(original),
               expected=digest(original + ('-ok' if run['required'] == 'write' else '')), stage='creating')
    save()
    with _root(root, run) as parent:
        fd = os.open(_path(run), os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=parent)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(original.encode())
            info = os.fstat(fd)
            run['file'] = [info.st_dev, info.st_ino]
    run['stage'] = 'created'
    save()


def check_file(root, run, *, cleanup=False):
    path = _path(run)
    with _root(root, run) as parent:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                return False
            value = hashlib.sha256(os.read(fd, 128)).hexdigest()
            identity = [info.st_dev, info.st_ino]
            # apply_patch 以原子替换发布；只接受有写审计且内容吻合的那次替换。
            if cleanup:
                if identity != run.get('verifiedFile', run.get('file')) or value != run.get('verifiedHash', run['original']):
                    return False
                if not os.path.samestat(info, os.stat(path, dir_fd=parent, follow_symlinks=False)):
                    return False
                os.unlink(path, dir_fd=parent)
            else:
                if value != run['expected'] or (run['required'] == 'read' and identity != run['file']):
                    return False
                if identity != run.get('verifiedFile', identity):
                    return False
                run.update(verifiedFile=identity, verifiedHash=value)
            return True
        finally:
            os.close(fd)


def prompt(run):
    write = run['required'] == 'write'
    change = ('Use apply_patch with the returned expected_sha256 to append exactly -ok to the token, '
              'no newline. Respect approvals. Read it back with read_lines. ' if write else 'Do not modify anything. ')
    read = 'read_lines with project and path' if write else 'read_file with only the relative path'
    if run.get('registeredScope', run['scope'])['root'] != run['scope']['root']:
        read = 'read_lines with the worktree from get_pending_task, project and path'
        if write:
            change = 'Pass that same worktree to apply_patch and the readback. ' + change
    return (f"Only use project={run['scope']['project']} path={_path(run)}. Call {read} on this file. "
            + change + 'No other files or commands. Report completed with summary exactly the ORIGINAL '
            'token without line numbers, formatting or whitespace. If blocked report failed.')


def dispatch(directory, run, port):
    project = run['scope']['project']
    name = connector_name(directory, project)
    task_id = run['task_id']
    if run['scope']['browser'] == 'ego':
        page = EgoPage(directory, project, name, 'task')
        page.required = run['required']
        send_trigger(page, task_id, project, ego=True)
        return page
    else:
        with closing(CdpClient(port, timeout=10)) as client:
            page = GeminiPage(client, app_name=name, ui_mode='task')
            page.open_or_resume(None, navigate=True)
            send_trigger(page, task_id, project, ego=False)


def finish(directory, run):
    project = run['scope']['project']
    EgoPage(directory, project, connector_name(directory, project), 'task', run['task_id']).finish()


def wait(bus, run, save, page=None):
    # 即使网页观察丢失也只等待原任务，不另开空间。恢复不会重置期限。
    task_id = run['task_id']
    while True:
        task = bus.wait(task_id, timeout=1)
        if not task:
            raise ValueError('missing_task')
        status = task['status']
        if status in TERMINAL:
            return task
        claimed = status in ('claimed', 'running')
        if claimed and 'claimedAt' not in run:
            run.update(claimedAt=time.time(), stage='claimed')
            save()
        if page is not None:
            if page.detect_block():
                # No further page control after a handoff or uncertain observation.
                page = None
            else:
                if page.allowed_once:
                    run['webAllowedOnce'] = list(page.allowed_once.values())
                if page.allowed_always:
                    run['webAllowedAlways'] = list(page.allowed_always.values())
        deadline = run['started'] + 120
        if claimed:
            deadline = min(run['started'] + 360, run['claimedAt'] + 240)
        if time.time() >= deadline:
            reason = 'report_timeout' if claimed else 'claim_timeout'
            return bus.cancel(task_id, status='timed_out', reason=reason)


def validate(bus, root, run, task):
    if task.get('task_id') != run['task_id'] or task.get('project') != run['scope']['project']:
        return 'task_mismatch'
    evidence = bus.probe_evidence(run['task_id'], run['scope']['cid'], _path(run))
    run['evidence'] = evidence
    if task.get('status') != 'completed':
        if task.get('error') in ('claim_timeout', 'report_timeout'):
            return task['error']
        return 'task_' + task['status']
    for key in ('claimed', 'read', 'write', 'reported'):
        if key == 'write' and run['required'] == 'read':
            if evidence.get(key):
                return 'unexpected_write'
        elif not evidence.get(key):
            return 'missing_' + key
    result = task.get('result') or {}
    if digest(result.get('summary', '')) != run['original'] or result.get('commands'):
        return 'answer_mismatch'
    if not check_file(root, run):
        return 'probe_changed'
    return None
