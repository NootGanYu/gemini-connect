"""Project-scoped parallel delegation. The connection alone never selects a slot."""
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest
import json
import time

from . import parallel_write
from .connector_store import project_for_connection_id

READ = frozenset(('file_access_scope', 'read_file', 'read_lines', 'read_project_files',
                  'list_directory', 'search_files', 'read_image'))
CONTROL = frozenset(('get_pending_task', 'report_task_done'))
APPROVAL = frozenset(('approval_status', 'cancel_approval'))
WRITE = parallel_write.WRITE_TOOLS
current = ContextVar('parallel_route', default=None)


def digest(key):
    if not isinstance(key, str) or not key:
        raise PermissionError('Missing delegation credential.')
    return sha256(key.encode()).hexdigest()


@dataclass(frozen=True)
class Route:
    task: str
    claim: str
    project: str
    allow_write: str = ''
    worktree: str = ''

    def write_scope(self):
        return parallel_write.scope_from_json(self.allow_write)

    def check(self, db, cid):
        row = db.execute("""SELECT claim_hash, allow_write, checkout_binding FROM delegation_tasks
            WHERE task_id=? AND project=? AND expected_cid=? AND claimed_by=?
            AND status IN ('claimed','running') AND lease_expires_at>?""",
                         (self.task, self.project, cid, cid, time.time())).fetchone()
        if not row or not compare_digest(row[0] or '', self.claim):
            raise PermissionError('Invalid or expired task lease.')
        stored_scope = row[1] or ''
        if stored_scope != self.allow_write:
            raise PermissionError('The task write scope changed.')
        if self.worktree:
            binding = json.loads(row[2]) if row[2] else {}
            if binding.get('worktree') != self.worktree:
                raise PermissionError('The task worktree changed.')

    def authorize(self, scope, name):
        if scope.project != self.project:
            raise PermissionError('Outside delegated project scope.')
        if name in CONTROL:
            return
        if name in READ:
            if scope.permissions != ('read',):
                raise PermissionError('Outside delegated read scope.')
            return
        if name in WRITE:
            closure = self.write_scope()
            if not closure or not self.worktree:
                raise PermissionError('Tool unavailable to parallel readers.')
            if not scope.permissions or any(
                    right not in ('read', 'write') for right in scope.permissions):
                raise PermissionError('Outside delegated write scope.')
            parallel_write.targets_in_scope(self.worktree, closure, scope.targets)
            return
        raise PermissionError('Tool unavailable to parallel readers.')


def route(bus, cid, name, arguments):
    project = project_for_connection_id(cid)
    if not project or not bus:
        if bus and name in READ | APPROVAL | WRITE and ('task_id' in arguments or 'lease_token' in arguments):
            raise PermissionError('A parallel task needs a project connection.')
        return None
    task = arguments.get('task_id')
    with bus.store.tx() as db:
        slot = db.execute("""SELECT t.project, t.expected_cid, p.key_hash, t.allow_write, t.checkout_binding
            FROM delegation_tasks t JOIN parallel_tasks p USING(task_id)
            WHERE t.instance=? AND t.task_id=?""",
                          (bus.instance, task if isinstance(task, str) else None)).fetchone()
        if not slot:
            if name in APPROVAL and db.execute(
                    "SELECT 1 FROM approvals WHERE id=? AND cid=? AND json_extract(snapshot,'$.route.task') IS NOT NULL",
                    (arguments.get('id'), cid)).fetchone():
                raise PermissionError('Approval belongs to a parallel task.')
            active = db.execute("""SELECT 1 FROM delegation_tasks JOIN parallel_tasks USING(task_id)
                WHERE instance=? AND project=? AND status IN ('queued','claimed','running')""",
                                (bus.instance, project)).fetchone()
            # list_tools exposes task_id/lease_token as optional on every READ
            # tool, so non-parallel callers may send them too. Only an active
            # parallel group rejects calls without a valid slot.
            if active:
                raise PermissionError('An explicit parallel task_id and lease_token are required.')
            return None
        if slot[0] != project or slot[1] != cid:
            raise PermissionError('Invalid task connection.')
        binding = json.loads(slot[4]) if slot[4] else {}
        worktree = binding.get('worktree', '')
        scope = slot[3] or ''
        if name == 'get_pending_task':
            if not compare_digest(slot[2], digest(arguments.get('claim_key'))):
                raise PermissionError('Invalid task claim key.')
            return Route(task, '', project, scope, worktree)
        result = Route(task, digest(arguments.get('lease_token')), project, scope, worktree)
        if name == 'report_task_done':
            # Validate before consuming another worker's budget. The bus also
            # checks expiry and accepts exact terminal retries under its lock.
            saved = db.execute('SELECT claim_hash FROM delegation_tasks WHERE task_id=?', (task,)).fetchone()
            if not saved[0] or not compare_digest(saved[0], result.claim):
                raise PermissionError('Invalid task lease.')
            return result
        if name in WRITE and not scope:
            raise PermissionError('Tool unavailable to parallel readers.')
        if name not in READ | APPROVAL | WRITE:
            raise PermissionError('Tool unavailable to parallel readers.')
        result.check(db, cid)
        if name in APPROVAL:
            approval = db.execute('SELECT snapshot FROM approvals WHERE id=? AND cid=?',
                                  (arguments.get('id'), cid)).fetchone()
            snapshot = json.loads(approval[0]) if approval else None
            if not isinstance(snapshot, dict) or snapshot.get('route') != vars(result):
                raise PermissionError('Approval belongs to another task.')
        arguments.pop('task_id')
        arguments.pop('lease_token')
        return result
