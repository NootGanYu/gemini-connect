"""工作区接入状态机。只读复核、后台验证、通知消费共用相同的作用域和证据。"""
from __future__ import annotations

import os
from pathlib import Path
import re
import secrets
import sqlite3
import time

from . import workspace_probe as probe
from .background_output import read_background_output
from .connector_store import connector_name, project_connection_id, read_connector
from .delegate_browser import CdpError
from .i18n import t
from .delegation import DelegationError, new_task_id
from .settings import read_json, state_lock, write_json
from .workspace_access import access


def _scope(directory, root, args, live):
    project = live['project']
    info = root.stat()
    return dict(root=str(root), directory=[info.st_dev, info.st_ino], project=project, cid=live['cid'],
                binding=live['binding'], service=live['service'], browser=args.browser,
                connector=probe.digest(connector_name(directory, project)) if read_connector(directory, project) else None)


def _allowed(live, required):
    rights = live.get('effective', {})
    return rights.get('read') == 'allow' and (required == 'read' or rights.get('write') in ('allow', 'ask'))


class Workspace:
    def __init__(self, directory, root, args):
        self.directory, self.root, self.args = directory, root, args
        self.path = directory / 'workspace-init' / probe.digest(str(root)) / 'state.json'
        self.state = read_json(self.path, {'version': 1, 'hosts': {}})
        if self.state.get('version') != 1:
            raise ValueError('unsupported_state')
        self.run = self.state.get('pending')
        self.host = args.host
        self.required = args.require
        self.refresh()
        # A pending task owns one directory and its cleanup checkpoint. Only
        # completed verification can cross checkouts of the same registration.
        self.shared = directory / 'workspace-init' / probe.digest(str(self.registered))
        self.proof_path = self.shared / ('verified-' + probe.digest(args.browser) + '.json')
        if not self.run and (self.scope or self.live['blockers'] == ['authorization_required']):
            saved = read_json(self.proof_path, None)
            if saved is None:
                # Upgrade existing, consumed main-checkout proofs without a new probe.
                saved = read_json(self.shared / 'state.json', {})
            if not saved.get('pending'):
                self.state.update(workspace=saved.get('workspace', {}), hosts=saved.get('hosts', {}))

    def refresh(self, *, authorize=False):
        self.live = access(self.directory, self.root, self.args.project, self.required, authorize=authorize)
        if 'offline' in self.live['blockers'] and not (self.directory / 'projects.json').exists():
            self.live['blockers'] = ['installation_required']
        live = self.live
        self.scope = None
        if live.get('registeredRoot'):
            registered = Path(live['registeredRoot'])
            if hasattr(self, 'registered') and registered != self.registered:
                live['blockers'] = ['registration_changed']
            self.registered = registered
        elif not hasattr(self, 'registered'):
            self.registered = self.root
        elif live['blockers']:
            # A failed lookup cannot establish that the registration changed.
            live['registeredRoot'] = str(self.registered)
        elif self.registered != self.root:
            live['blockers'] = ['access_unconfirmed']
        self.proof_scope = None
        if not live['blockers']:
            if (not live.get('project') or live.get('root') != str(self.root)
                    or self.args.project and live['project'] != self.args.project
                    or live.get('cid') != project_connection_id(live['project'])
                    or not live.get('binding') or not live.get('service') or not _allowed(live, self.required)):
                live['blockers'] = ['access_unconfirmed']
            else:
                self.scope = _scope(self.directory, self.root, self.args, live)
                self.proof_scope = self.scope if self.registered == self.root else _scope(
                    self.directory, self.registered, self.args, live)

    def save(self):
        write_json(self.path, self.state, mode=0o600)

    def status(self):
        live = self.live
        errors = list(live['blockers'])
        proof = self.state.get('workspace', {})
        valid = bool(self.scope and self.scope['connector'] and proof.get('scope') == self.proof_scope)
        rights = live.get('effective', {})
        verified = {key: ('passed' if valid and proof.get('verified', {}).get(key)
                          and proof['effective'].get(key) == rights.get(key) else 'not_tested')
                    for key in ('read', 'write')}
        workspace = verified['read'] == verified[self.required] == 'passed'
        host = self.state['hosts'].get(self.host, {})
        resumed = bool(valid and host.get('scope') == self.proof_scope and host.get('consumedAt'))
        pending = self.run or {}
        if pending:
            errors.append(pending.get('error') or pending['stage'])
        if not errors and not workspace:
            errors.append('probe_required')
        if not errors and not resumed:
            errors.append('host_resume_unverified')
        ready = workspace and resumed and not errors
        if pending.get('stage') == 'cleanup' and self.same_local_run():
            step = 'cleanup'
        elif pending and not self.unchanged():
            errors.append('access_or_host_changed')
            step = 'needs_human'
        elif pending:
            step = {'prepared': 'verify', 'awaiting_notification': 'consume', 'cleanup': 'cleanup',
                    'creating': 'needs_human', 'created': 'needs_human'}.get(pending['stage'], 'recover')
        elif ready:
            step = 'delegate'
        elif not live['blockers'] or live['blockers'] == ['authorization_required']:
            step = 'prepare'
        else:
            step = 'needs_human'
        return dict(ok=ready, status='ready' if ready else ('needs_human' if step == 'needs_human' else 'pending'),
                    root=str(self.root), project=live.get('project'), cid=live.get('cid'), host=self.host,
                    registeredRoot=live.get('registeredRoot'), worktree=str(self.root),
                    **{key: live[key] for key in ('reason', 'hint') if key in live},
                    required=self.required, browser=self.args.browser, effective=rights, verified=verified,
                    revision=live.get('revision'), workspaceReady=workspace, hostResumeVerified=resumed,
                    blockers=errors, changes=live.get('changes', []), nextAction=step,
                    task_id=pending.get('task_id') or (proof.get('task_id') if valid else None), sent=pending.get('sent', False),
                    stage=pending.get('stage'), evidence=pending.get('evidence') or (proof.get('evidence') if valid else None),
                    writeProof=proof.get('writeProof') if verified['write'] == 'passed' else None,
                    verifiedAt=proof.get('verifiedAt') if valid else None)

    def stop(self, reason, *, remember=False):
        if remember:
            self.run['error'] = reason
            self.save()
        result = self.status()
        return dict(result, ok=False, status='needs_human', blockers=[reason] + [
            item for item in result['blockers'] if item != reason], nextAction='needs_human')

    def prepare(self):
        from .connector_setup import prepare_web_connector

        if self.run or self.status()['ok']:
            return self.status()
        if not hasattr(os, 'O_NOFOLLOW') or not hasattr(os, 'O_DIRECTORY'):
            return self.stop('safe_probe_unavailable')
        applied = []
        if self.live['blockers'] == ['authorization_required']:
            proposed = self.live['changes']
            self.refresh(authorize=True)
            if not self.live['blockers']:
                applied = proposed
                self.refresh()
        if not self.scope:
            return self.status()
        project = self.scope['project']
        if probe.busy(self.directory, project):
            return self.stop('project_busy')
        # A verified read already established the browser connector. A write
        # upgrade still requires its own approved, audited write and readback.
        if self.status()['verified']['read'] != 'passed':
            before = dict(self.scope)
            web = prepare_web_connector(self.directory, project, self.args.browser, cdp_port=self.args.cdp_port)
            if not web['ok']:
                return self.stop(web['reason'])
            self.refresh()
            if not self.scope or not self.scope['connector'] or dict(self.scope, connector=before['connector']) != before:
                return self.stop('connector_scope_changed')
        self.run = self.state['pending'] = dict(stage='prepared', task_id=new_task_id(), scope=self.scope,
                                               registeredScope=self.proof_scope,
                                               host=self.host, required=self.required, sent=False,
                                               revision=self.live['revision'])
        self.save()
        return dict(self.status(), ok=True, status='prepared', applied=applied)

    def unchanged(self):
        return (self.scope == self.run['scope'] and self.live['revision'] == self.run['revision']
                and self.proof_scope == self.run.get('registeredScope', self.run['scope'])
                and self.required == self.run['required'] and self.host == self.run['host'])

    def same_local_run(self):
        """Local cleanup still belongs to the original host and directory after a policy change."""
        scope = self.run['scope']
        info = self.root.stat()
        return (scope['root'] == str(self.root) and scope['directory'] == [info.st_dev, info.st_ino]
                and (self.args.project is None or self.args.project == scope['project'])
                and self.host == self.run['host'] and self.required == self.run['required']
                and self.args.browser == scope['browser'])

    def verify(self, *, recover):
        run = self.run
        page = None
        task_id = run['task_id']
        bus = probe.task_bus(self.directory)
        if not recover:
            if run['stage'] != 'prepared':
                return self.stop('already_started')
            if probe.busy(self.directory, self.scope['project']):
                return self.stop('project_busy')
            probe.create(self.root, run, self.save)
            self.refresh()
            if not self.unchanged():
                return self.stop('access_changed', remember=True)
            bus.enqueue(self.scope['project'], probe.prompt(run), task_id=task_id,
                        expected_cid=self.scope['cid'], ttl=420,
                        worktree=self.root if self.root != self.registered else None)
            run.update(stage='dispatching', sent='unknown', started=time.time())
            self.save()
            try:
                page = probe.dispatch(self.directory, run, self.args.cdp_port)
            except CdpError as exc:
                return self.stop(exc.reason, remember=True)
            run.update(stage='sent', sent=True)
            self.save()
        elif 'started' not in run or run['stage'] == 'cleanup':
            return self.stop('nothing_to_resume')
        task = probe.wait(bus, run, self.save, page)
        self.refresh()
        # A write approval can advance the policy while apply_patch replaces the
        # file. Record its identity only after validating the original audited
        # report. A changed policy must still prevent issuing a readiness proof.
        error = probe.validate(bus, self.root, run, task)
        if not self.unchanged():
            return self.stop('access_changed', remember=True)
        if error:
            return self.stop(error, remember=True)
        receipt = secrets.token_hex(24)
        run.pop('error', None)
        run.update(stage='awaiting_notification', receiptHash=probe.digest(receipt), sent=True)
        verified_at = time.time()
        # 新宿主只验读时，沿用同作用域且写权限未变的独立写证据。
        write_proof = self.status()['writeProof']
        if self.required == 'write':
            write_proof = dict(task_id=task_id, evidence=run['evidence'], verifiedAt=verified_at,
                               revision=self.live['revision'])
        self.state['workspace'] = dict(scope=self.proof_scope, revision=self.live['revision'], effective=self.live['effective'],
                                       verified={'read': True, 'write': bool(write_proof)}, writeProof=write_proof,
                                       task_id=task_id, evidence=run['evidence'], verifiedAt=verified_at)
        self.save()
        return dict(self.status(), ok=True, status='awaiting_notification', receipt=receipt,
                    webAllowedOnce=run.get('webAllowedOnce', []), webAllowedAlways=run.get('webAllowedAlways', []))

    def consume(self):
        run = self.run
        job, output = self.args.background_id, self.args.output
        if (run['stage'] != 'awaiting_notification' or not job or not re.fullmatch(r'[\w-]{1,128}', job)
                or job == run['task_id'] or not output or output.name != job + '.output'):
            return self.stop('notification_mismatch')
        message = read_background_output(output, limit=32768, exit_code=0)
        if (not message or message.get('status') != 'awaiting_notification' or not message.get('ok')
                or any(message.get(key) != self.status()[key] for key in ('project', 'cid', 'host', 'task_id', 'root'))
                or probe.digest(message.get('receipt', '')) != run['receiptHash']):
            return self.stop('notification_mismatch')
        bus = probe.task_bus(self.directory)
        error = probe.validate(bus, self.root, run, bus.get(run['task_id']))
        if error:
            return self.stop(error, remember=True)
        self.state['hosts'][self.host] = dict(scope=self.proof_scope, task_id=run['task_id'], backgroundId=job,
                                              consumedAt=time.time())
        # Publish only after validating the host's one-time receipt and probe file.
        previous = read_json(self.proof_path, {})
        # Another checkout may have consumed a write probe since this read
        # checkpoint was prepared. Merge under the registration lock, using
        # only the latest proof for the same identity and effective grant.
        if self.required == 'read' and 'workspace' in previous:
            saved = previous['workspace']
            proof = saved.get('writeProof') if (
                saved.get('scope') == self.proof_scope
                and saved.get('verified', {}).get('write')
                and saved.get('effective', {}).get('write') == self.live['effective'].get('write')
                and self.live['effective'].get('write') in ('ask', 'allow')
            ) else None
            self.state['workspace']['verified']['write'] = bool(proof)
            self.state['workspace']['writeProof'] = proof
        hosts = {**self.state['hosts'], **previous.get('hosts', {}), self.host: self.state['hosts'][self.host]}
        write_json(self.proof_path, dict(workspace=self.state['workspace'], hosts=hosts), mode=0o600)
        run.update(stage='cleanup', finish=self.args.browser == 'ego')
        self.save()
        return self.cleanup()

    def cleanup(self):
        run = self.run
        if run['stage'] != 'cleanup':
            return self.stop('not_accepted')
        if run.get('finish'):
            try:
                probe.finish(self.directory, run)
            except (CdpError, OSError, ValueError):
                # 会话丢失时不能猜测并关闭其他空间，也不能阻止本地探针清理。
                run['warning'] = 'space_cleanup_failed'
            run['finish'] = False
            self.save()
        if run.get('path'):
            try:
                if not probe.check_file(self.root, run, cleanup=True):
                    return self.stop('probe_cleanup_unsafe', remember=True)
            except FileNotFoundError:
                pass
            except OSError:
                return self.stop('probe_cleanup_failed', remember=True)
        del self.state['pending']
        self.run = None
        self.save()
        return dict(self.status(), ok=True, cleaned=not run.get('warning'), warning=run.get('warning'),
                    probeCleaned=True, sent=run['sent'], task_id=run['task_id'])

    def apply(self):
        action = self.args.action
        if action == 'prepare':
            return self.prepare()
        if not self.run or self.args.task_id != self.run['task_id']:
            return self.stop('no_matching_checkpoint')
        if action in ('abandon', 'cleanup') and not self.same_local_run():
            return self.stop('access_or_host_changed')
        if action == 'cleanup':
            return self.cleanup()
        if action == 'abandon':
            if self.run['stage'] == 'cleanup':
                return self.stop('cleanup_required')
            bus = probe.task_bus(self.directory)
            task = bus.get(self.run['task_id'])
            if task and task['status'] not in probe.TERMINAL:
                bus.cancel(task['task_id'], reason='owner abandoned probe')
            self.run.update(stage='cleanup', finish=False)
            self.save()
            return self.cleanup()
        if not self.unchanged():
            return self.stop('access_or_host_changed')
        if action == 'consume':
            return self.consume()
        return self.verify(recover=action == 'recover')


def readiness(directory: Path, args):
    from argparse import Namespace

    return execute(directory, Namespace(**dict(vars(args), command='readiness')))


def execute(directory: Path, args):
    failure = dict(ok=False, status='needs_human', project=args.project, required=args.require,
                   workspaceReady=False, hostResumeVerified=False, verified={'read': 'not_tested', 'write': 'not_tested'},
                   effective={}, nextAction='needs_human', sent=False)
    try:
        try:
            root = args.workspace.expanduser().resolve(strict=True)
        except (FileNotFoundError, NotADirectoryError):
            return dict(failure, blockers=['workspace_missing'], reason='workspace_missing',
                        hint=t('workspace.workspace_missing', directory=directory))
        if not root.is_dir() or not re.fullmatch(r'[a-zA-Z0-9_.:-]{1,80}', args.host):
            return dict(failure, blockers=['invalid_workspace_or_host'])
        workspace = Workspace(directory, root, args)
        if args.command == 'readiness':
            return workspace.status()
        if not workspace.run:
            if args.action != 'prepare':
                return workspace.stop('no_matching_checkpoint')
            if workspace.status()['nextAction'] in ('needs_human', 'delegate'):
                return workspace.status()
        with state_lock(workspace.shared):
            locked = workspace.shared
            workspace = Workspace(directory, root, args)
            if workspace.shared != locked:
                if workspace.live['blockers'] and not workspace.live.get('registeredRoot'):
                    return workspace.status()
                return workspace.stop('registration_changed')
            return workspace.apply()
    except (OSError, ValueError, KeyError, TypeError, AttributeError, sqlite3.Error, CdpError) as exc:
        reason = exc.reason if isinstance(exc, (DelegationError, CdpError)) else 'state_or_service_unavailable'
        if 'workspace' in locals() and workspace.run:
            return workspace.stop(reason)
        return dict(failure, blockers=[reason])
