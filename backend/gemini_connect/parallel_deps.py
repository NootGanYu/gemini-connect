"""Minimal local dependency scheduling for parallel delegation plans.

This is phase-three support for the existing delegation/receipt plan model; it
adds no gateway, no external manifest and no automatic merge.  Each plan records
direct prerequisites, the main Agent's accepted result version, the handoff
reference (verified summary or immutable snapshot) and every downstream dispatch
intent/result.

Public entry points (all persisted in the existing control SQLite store)::

    from gemini_connect.control_store import Store
    from gemini_connect import parallel_deps

    scheduler = parallel_deps.DependencyScheduler(store)
    scheduler.register_node('plan-1', 'A')
    scheduler.register_node('plan-1', 'B')
    scheduler.register_node('plan-1', 'C', depends_on=('A', 'B'))
    scheduler.record_acceptance('plan-1', 'A', {'kind': 'summary', 'summary': '...'})
    scheduler.record_acceptance('plan-1', 'B', {'kind': 'snapshot', 'commit': '<40-hex>'})
    scheduler.resume('plan-1', send=lambda context: dispatch(context))

A node is dispatchable only when every direct prerequisite is accepted.  The
dispatch record is written before ``send`` is called, so a duplicate event,
a restart or an ambiguous send can never silently dispatch the same node twice.
"""

from __future__ import annotations

from hashlib import sha256
import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Iterable

from .delegation import DelegationError

NODE_ID = re.compile(r'[\w.-]{1,128}')
_HEX = re.compile(r'[0-9a-f]{40,64}')

# Explicit lifecycle for one plan node.  Only "accepted" satisfies a
# prerequisite; "reported" is the web report that the main Agent has not yet
# reviewed and accepted.
PENDING = 'pending'
RUNNING = 'running'
REPORTED = 'reported'
ACCEPTED = 'accepted'
REWORK = 'rework'
FAILED = 'failed'
NEEDS_INPUT = 'needs_input'
CANCELLED = 'cancelled'
PENDING_APPROVAL = 'pending_approval'

STATES = {PENDING, RUNNING, REPORTED, ACCEPTED, REWORK, FAILED, NEEDS_INPUT,
          CANCELLED, PENDING_APPROVAL}
TERMINAL_STATES = {FAILED, NEEDS_INPUT, CANCELLED}

# Stable reason codes, ordered by clarity for the caller.
_BLOCK_REASONS = {
    PENDING: 'dependency_not_accepted',
    RUNNING: 'dependency_running',
    REPORTED: 'dependency_not_accepted',
    REWORK: 'dependency_in_rework',
    FAILED: 'dependency_failed',
    NEEDS_INPUT: 'dependency_needs_input',
    CANCELLED: 'dependency_cancelled',
    PENDING_APPROVAL: 'dependency_pending_approval',
}
_SEND_UNCONFIRMED = {'intent', 'sending', 'unknown'}


def _now() -> float:
    return time.time()


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _digest(value: Any) -> str:
    return sha256(_canonical(value).encode('utf-8')).hexdigest()


def _require_node_id(value: str, label: str) -> str:
    if not isinstance(value, str) or not NODE_ID.fullmatch(value):
        raise DelegationError('invalid_node_id',
                              f'{label} must match {NODE_ID.pattern}.')
    return value


def normalize_deliverable(deliverable: dict) -> dict:
    """Validate and canonicalize a handoff reference.

    ``summary`` carries a main-Agent verified digest.  ``snapshot`` carries an
    explicit commit and/or tree; old versions are never read from the main
    workspace.  An optional digest supplied by the caller must match.
    """
    if not isinstance(deliverable, dict):
        raise DelegationError('invalid_deliverable', 'A handoff deliverable must be an object.')
    kind = deliverable.get('kind')
    if kind == 'summary':
        summary = deliverable.get('summary')
        if not isinstance(summary, str) or not summary.strip():
            raise DelegationError('invalid_deliverable', 'A summary deliverable needs non-empty text.')
        digest = sha256(summary.encode('utf-8')).hexdigest()
        result = {'kind': 'summary', 'summary': summary, 'digest': digest}
    elif kind == 'snapshot':
        commit = deliverable.get('commit') or ''
        tree = deliverable.get('tree') or ''
        if not isinstance(commit, str) or not isinstance(tree, str):
            raise DelegationError('invalid_deliverable', 'Snapshot commit/tree must be strings.')
        if not commit and not tree:
            raise DelegationError('invalid_deliverable',
                                  'A snapshot deliverable needs a commit or tree.')
        for name, value in (('commit', commit), ('tree', tree)):
            if value and not _HEX.fullmatch(value):
                raise DelegationError('invalid_deliverable',
                                      f'The snapshot {name} is not an immutable Git object ID.')
        result = {'kind': 'snapshot'}
        if commit:
            result['commit'] = commit
        if tree:
            result['tree'] = tree
        result['digest'] = _digest(result)
    else:
        raise DelegationError('invalid_deliverable',
                              "The handoff kind must be 'summary' or 'snapshot'.")
    supplied = deliverable.get('digest')
    if supplied is not None and supplied != result['digest']:
        raise DelegationError('deliverable_mismatch',
                              'The supplied digest does not match the handoff content.')
    return result


class DependencyScheduler:
    """Persist dependency edges, accepted versions and exactly-once dispatch."""

    def __init__(self, store, *, snapshot_check: Callable[[str, str], bool] | None = None,
                 clock: Callable[[], float] = _now, repository=None,
                 max_active: int | None = None):
        self.store = store
        self.clock = clock
        self.max_active = (self._valid_limit(max_active, 'max_active')
                           if max_active is not None else None)
        if snapshot_check is None:
            root = repository
            if root is None:
                root = getattr(store, 'directory', None)
            if root is None:
                root = Path(store.path).parent
            snapshot_check = git_snapshot_check(root)
        self.snapshot_check = snapshot_check
        with store.tx() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS parallel_dependency_plans(
                    plan_id TEXT PRIMARY KEY,
                    created_at REAL NOT NULL,
                    width INTEGER
                );
                CREATE TABLE IF NOT EXISTS parallel_dependency_nodes(
                    plan_id TEXT NOT NULL,
                    node_id TEXT NOT NULL,
                    request_id TEXT,
                    state TEXT NOT NULL DEFAULT 'pending',
                    state_reason TEXT NOT NULL DEFAULT '',
                    accepted_version INTEGER NOT NULL DEFAULT 0,
                    deliverable TEXT,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY(plan_id,node_id)
                );
                CREATE TABLE IF NOT EXISTS parallel_dependency_edges(
                    plan_id TEXT NOT NULL,
                    node_id TEXT NOT NULL,
                    depends_on TEXT NOT NULL,
                    PRIMARY KEY(plan_id,node_id,depends_on)
                );
                CREATE TABLE IF NOT EXISTS parallel_dependency_versions(
                    plan_id TEXT NOT NULL,
                    node_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    deliverable TEXT NOT NULL,
                    digest TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    PRIMARY KEY(plan_id,node_id,version)
                );
                CREATE TABLE IF NOT EXISTS parallel_dependency_dispatches(
                    plan_id TEXT NOT NULL,
                    node_id TEXT NOT NULL,
                    request_id TEXT,
                    job TEXT,
                    send_state TEXT NOT NULL,
                    versions TEXT NOT NULL DEFAULT '{}',
                    deliverables TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY(plan_id,node_id)
                );
                """
            )
            columns = {row[1] for row in db.execute(
                'PRAGMA table_info(parallel_dependency_plans)')}
            if 'width' not in columns:
                db.execute('ALTER TABLE parallel_dependency_plans ADD COLUMN width INTEGER')

    @staticmethod
    def _valid_limit(value, label: str) -> int:
        if type(value) is not int or value < 1:
            raise DelegationError('invalid_limit', f'{label} must be a positive integer.')
        return value

    # ------------------------------------------------------------- registration
    def register_plan(self, plan_id: str, *, width: int | None = None) -> dict:
        """Record an optional per-plan concurrency width."""
        _require_node_id(plan_id, 'plan_id')
        if width is not None:
            width = self._valid_limit(width, 'width')
        timestamp = self.clock()
        with self.store.tx() as db:
            db.execute('INSERT OR IGNORE INTO parallel_dependency_plans'
                       '(plan_id,created_at,width) VALUES(?,?,?)',
                       (plan_id, timestamp, width))
            if width is not None:
                db.execute('UPDATE parallel_dependency_plans SET width=? WHERE plan_id=?',
                           (width, plan_id))
            row = db.execute('SELECT width FROM parallel_dependency_plans WHERE plan_id=?',
                             (plan_id,)).fetchone()
            return {'plan_id': plan_id, 'width': row['width'] if row else width}

    def set_plan_width(self, plan_id: str, width: int) -> dict:
        return self.register_plan(plan_id, width=width)

    def plan_width(self, plan_id: str) -> int | None:
        _require_node_id(plan_id, 'plan_id')
        with self.store.tx() as db:
            row = db.execute('SELECT width FROM parallel_dependency_plans WHERE plan_id=?',
                             (plan_id,)).fetchone()
        return row['width'] if row else None

    def register_node(self, plan_id: str, node_id: str, *, depends_on: Iterable[str] = (),
                      request_id: str | None = None, width: int | None = None) -> dict:
        """Register one task and its direct prerequisites.

        Registration is idempotent only for the same dependency set and request
        binding; changing an existing node raises so a stale plan is never
        silently reinterpreted.
        """
        _require_node_id(plan_id, 'plan_id')
        _require_node_id(node_id, 'node_id')
        deps = list(dict.fromkeys(str(dep) for dep in depends_on))
        for dep in deps:
            _require_node_id(dep, 'dependency')
        if node_id in deps:
            raise DelegationError('dependency_cycle', 'A task cannot depend on itself.')
        if request_id is not None:
            _require_node_id(request_id, 'request_id')
        if width is not None:
            width = self._valid_limit(width, 'width')
        timestamp = self.clock()
        with self.store.tx() as db:
            db.execute('INSERT OR IGNORE INTO parallel_dependency_plans'
                       '(plan_id,created_at,width) VALUES(?,?,?)',
                       (plan_id, timestamp, width))
            if width is not None:
                db.execute('UPDATE parallel_dependency_plans SET width=? WHERE plan_id=?',
                           (width, plan_id))
            row = db.execute('SELECT * FROM parallel_dependency_nodes WHERE plan_id=? AND node_id=?',
                             (plan_id, node_id)).fetchone()
            stored = {edge[0] for edge in db.execute(
                'SELECT depends_on FROM parallel_dependency_edges WHERE plan_id=? AND node_id=?',
                (plan_id, node_id))}
            if row:
                if stored != set(deps) or (row['request_id'] or None) != (request_id or None):
                    raise DelegationError('node_exists',
                                          'The task is already registered with different dependencies.')
                return self._node_dict(db, row, sorted(stored))
            db.execute('INSERT INTO parallel_dependency_nodes'
                       '(plan_id,node_id,request_id,state,state_reason,accepted_version,deliverable,updated_at)'
                       " VALUES(?,?,?,?,?,0,NULL,?)",
                       (plan_id, node_id, request_id, PENDING, '', timestamp))
            for dep in deps:
                db.execute('INSERT INTO parallel_dependency_edges VALUES(?,?,?)',
                           (plan_id, node_id, dep))
            row = db.execute('SELECT * FROM parallel_dependency_nodes WHERE plan_id=? AND node_id=?',
                             (plan_id, node_id)).fetchone()
            return self._node_dict(db, row, deps)

    # ---------------------------------------------------------------- validation
    def validate(self, plan_id: str) -> dict:
        """Return unknown-dependency and cycle errors without touching dispatch."""
        _require_node_id(plan_id, 'plan_id')
        with self.store.tx() as db:
            nodes = {row['node_id']: row for row in db.execute(
                'SELECT * FROM parallel_dependency_nodes WHERE plan_id=? ORDER BY node_id', (plan_id,))}
            if not nodes:
                raise DelegationError('unknown_plan', f'Unknown dependency plan {plan_id!r}.')
            edges = {}
            for row in db.execute('SELECT node_id,depends_on FROM parallel_dependency_edges '
                                  'WHERE plan_id=? ORDER BY node_id,depends_on', (plan_id,)):
                edges.setdefault(row['node_id'], []).append(row['depends_on'])
        errors = []
        for node_id, deps in edges.items():
            for dep in deps:
                if dep not in nodes:
                    errors.append(f'unknown_dependency:{node_id}->{dep}')
        order = self._topological(nodes, edges, errors)
        return {'ok': not errors, 'errors': errors, 'order': order}

    @staticmethod
    def _topological(nodes, edges, errors) -> list[str]:
        indegree = {node: 0 for node in nodes}
        reverse = {node: [] for node in nodes}
        for node, deps in edges.items():
            for dep in deps:
                if dep in nodes:
                    indegree[node] += 1
                    reverse[dep].append(node)
        ready = sorted(node for node, degree in indegree.items() if degree == 0)
        order = []
        while ready:
            node = ready.pop(0)
            order.append(node)
            for child in sorted(reverse[node]):
                indegree[child] -= 1
                if indegree[child] == 0:
                    ready.append(child)
                    ready.sort()
        if len(order) != len(nodes):
            cycle = DependencyScheduler._find_cycle(nodes, edges)
            errors.append('dependency_cycle:' + '->'.join(cycle))
        return order

    @staticmethod
    def _find_cycle(nodes, edges) -> list[str]:
        temporary, permanent = set(), set()
        stack = []

        def visit(node):
            if node in permanent:
                return None
            if node in temporary:
                return stack[stack.index(node):] + [node]
            temporary.add(node)
            stack.append(node)
            for dep in sorted(edges.get(node, [])):
                if dep not in nodes:
                    continue
                found = visit(dep)
                if found:
                    return found
            stack.pop()
            temporary.discard(node)
            permanent.add(node)
            return None

        for node in sorted(nodes):
            found = visit(node)
            if found:
                return found
        return ['?']

    def _raise_invalid(self, plan_id: str) -> list[str]:
        result = self.validate(plan_id)
        if not result['ok']:
            reason = 'dependency_cycle' if any(
                item.startswith('dependency_cycle') for item in result['errors']) else 'dependency_unknown'
            raise DelegationError(reason, '; '.join(result['errors']))
        return result['order']

    # --------------------------------------------------------------- lifecycle
    def record_state(self, plan_id: str, node_id: str, state: str, reason: str = '') -> dict:
        """Record an upstream event without registering acceptance."""
        _require_node_id(plan_id, 'plan_id')
        _require_node_id(node_id, 'node_id')
        if state not in STATES - {ACCEPTED}:
            raise DelegationError('invalid_state', f'{state!r} is not a task state.')
        with self.store.tx() as db:
            row = self._node(db, plan_id, node_id)
            db.execute('UPDATE parallel_dependency_nodes SET state=?, state_reason=?, updated_at=? '
                       'WHERE plan_id=? AND node_id=?',
                       (state, str(reason or '')[:500], self.clock(), plan_id, node_id))
            return self._node_dict(db, self._node(db, plan_id, node_id), self._deps(db, plan_id, node_id))

    def record_rework(self, plan_id: str, node_id: str, reason: str = '') -> dict:
        return self.record_state(plan_id, node_id, REWORK, reason)

    def record_acceptance(self, plan_id: str, node_id: str, deliverable: dict, *,
                          snapshot_check: Callable[[str, str], bool] | None = None) -> dict:
        """Register the main Agent's accepted result as the next version.

        When the node is bound to a receipt, the receipt must already be in an
        accepted review phase.  Old versions remain only for audit and cannot be
        resolved by downstream dispatch.
        """
        _require_node_id(plan_id, 'plan_id')
        _require_node_id(node_id, 'node_id')
        normalized = normalize_deliverable(deliverable)
        check = snapshot_check if snapshot_check is not None else self.snapshot_check
        if normalized['kind'] == 'snapshot':
            if check is None or not check(normalized.get('commit', ''), normalized.get('tree', '')):
                raise DelegationError('deliverable_unavailable',
                                      'The referenced snapshot is not available.')
        timestamp = self.clock()
        digest = normalized['digest']
        with self.store.tx() as db:
            row = self._node(db, plan_id, node_id)
            if row['state'] in TERMINAL_STATES:
                raise DelegationError('task_terminal',
                                      f'A {row["state"]!r} task cannot be accepted without a new run.')
            self._require_receipt_accepted(db, row)
            latest = db.execute(
                'SELECT version,deliverable,digest FROM parallel_dependency_versions '
                'WHERE plan_id=? AND node_id=? ORDER BY version DESC LIMIT 1',
                (plan_id, node_id)).fetchone()
            if latest is not None and latest['digest'] == digest:
                version = latest['version']
                stored_encoded = latest['deliverable']
                stored = json.loads(stored_encoded)
                if (row['state'] != ACCEPTED or row['accepted_version'] != version
                        or row['deliverable'] != stored_encoded):
                    db.execute('UPDATE parallel_dependency_nodes SET state=?, state_reason=?, '
                               'accepted_version=?, deliverable=?, updated_at=? '
                               'WHERE plan_id=? AND node_id=?',
                               (ACCEPTED, '', version, stored_encoded, timestamp,
                                plan_id, node_id))
                return {'node_id': node_id, 'version': version,
                        'reference': self._reference(node_id, version, stored)}
            version = max(row['accepted_version'],
                          latest['version'] if latest is not None else 0) + 1
            encoded = json.dumps(normalized, ensure_ascii=False, sort_keys=True)
            db.execute('INSERT INTO parallel_dependency_versions VALUES(?,?,?,?,?,?)',
                       (plan_id, node_id, version, encoded, digest, timestamp))
            db.execute('UPDATE parallel_dependency_nodes SET state=?, state_reason=?, '
                       'accepted_version=?, deliverable=?, updated_at=? WHERE plan_id=? AND node_id=?',
                       (ACCEPTED, '', version, encoded, timestamp, plan_id, node_id))
            return {'node_id': node_id, 'version': version,
                    'reference': self._reference(node_id, version, normalized)}

    def _require_receipt_accepted(self, db, node) -> None:
        request_id = node['request_id']
        if not request_id:
            return
        table = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                           "AND name='delegation_receipts'").fetchone()
        if not table:
            return
        row = db.execute('SELECT phase,decision,outcome FROM delegation_receipts WHERE request_id=?',
                         (request_id,)).fetchone()
        if row is None:
            raise DelegationError('unknown_receipt',
                                  'The bound host receipt no longer exists.')
        if row['decision'] != 'accept' or row['phase'] not in (
                'reviewed', 'acknowledged', 'finishing', 'finished'):
            raise DelegationError('receipt_not_accepted',
                                  'The main Agent has not accepted this receipt.')

    def nodes_for_request(self, request_id: str) -> list[tuple[str, str]]:
        if not isinstance(request_id, str) or not request_id:
            return []
        with self.store.tx() as db:
            rows = db.execute(
                'SELECT plan_id,node_id FROM parallel_dependency_nodes '
                'WHERE request_id=? ORDER BY plan_id,node_id', (request_id,)).fetchall()
        return [(row['plan_id'], row['node_id']) for row in rows]

    def accept_request(self, request_id: str, deliverable: dict) -> list[dict]:
        """Record acceptance for every node bound to this receipt request."""
        return [self.record_acceptance(plan_id, node_id, deliverable)
                for plan_id, node_id in self.nodes_for_request(request_id)]

    def check_dependencies(self, plan_id: str, node_id: str) -> dict:
        """Validate a downstream node's direct prerequisites without sending."""
        _require_node_id(plan_id, 'plan_id')
        _require_node_id(node_id, 'node_id')
        self._raise_invalid(plan_id)
        with self.store.tx() as db:
            self._node(db, plan_id, node_id)
            dependency_refs = {}
            reasons = []
            for dep in self._deps(db, plan_id, node_id):
                dep_row = self._node(db, plan_id, dep)
                if dep_row['state'] != ACCEPTED or not dep_row['accepted_version']:
                    reasons.append(_BLOCK_REASONS.get(dep_row['state'], 'dependency_not_accepted'))
                    continue
                deliverable = json.loads(dep_row['deliverable'])
                dependency_refs[dep] = self._reference(
                    dep, dep_row['accepted_version'], deliverable)
            if reasons:
                raise DelegationError(sorted(reasons)[0],
                                      'Downstream is blocked: ' + ', '.join(sorted(set(reasons))))
            return dependency_refs

    def check_request_dispatch(self, request_id: str) -> dict | None:
        """Check any dependency nodes registered for a receipt request."""
        nodes = self.nodes_for_request(request_id)
        if not nodes:
            return None
        return {node_id: self.check_dependencies(plan_id, node_id)
                for plan_id, node_id in nodes}

    # ---------------------------------------------------------------- versions
    @staticmethod
    def _reference(node_id: str, version: int, deliverable: dict) -> dict:
        return {'node_id': node_id, 'version': version,
                'kind': deliverable['kind'],
                'digest': deliverable['digest'],
                'ref': {key: value for key, value in deliverable.items()
                        if key not in ('kind', 'digest')}}

    def deliverable(self, plan_id: str, node_id: str, version: int | None = None) -> dict:
        """Resolve the latest accepted handoff; older versions are stale."""
        _require_node_id(plan_id, 'plan_id')
        _require_node_id(node_id, 'node_id')
        with self.store.tx() as db:
            node = self._node(db, plan_id, node_id)
            latest = node['accepted_version']
            if version is not None and version != latest:
                raise DelegationError('stale_version',
                                      'Only the latest accepted version may be used downstream.')
            if not latest or not node['deliverable']:
                raise DelegationError('dependency_not_accepted',
                                      'The task has no accepted deliverable.')
            encoded = node['deliverable']
        deliverable = json.loads(encoded)
        if _digest_content(deliverable) != deliverable.get('digest'):
            raise DelegationError('deliverable_mismatch', 'The stored deliverable was modified.')
        return {'node_id': node_id, 'version': latest,
                'reference': self._reference(node_id, latest, deliverable),
                'deliverable': deliverable}

    def reference(self, plan_id: str, node_id: str, version: int | None = None) -> dict:
        return self.deliverable(plan_id, node_id, version)['reference']

    # ------------------------------------------------------------------ ready
    def ready(self, plan_id: str) -> dict:
        """List dispatchable downstream nodes and clear block reasons."""
        validation = self.validate(plan_id)
        if not validation['ok']:
            return {'ok': False, 'errors': validation['errors'], 'ready': [], 'blocked': {}}
        ready, blocked = [], {}
        with self.store.tx() as db:
            rows = db.execute('SELECT * FROM parallel_dependency_nodes WHERE plan_id=? ORDER BY node_id',
                              (plan_id,)).fetchall()
            dispatches = {row['node_id']: row for row in db.execute(
                'SELECT * FROM parallel_dependency_dispatches WHERE plan_id=?', (plan_id,))}
            for node in rows:
                node_id = node['node_id']
                reasons = []
                if node['state'] not in (PENDING,):
                    reasons.append(f'node_{node["state"]}')
                dispatch = dispatches.get(node_id)
                if dispatch:
                    if dispatch['send_state'] == 'confirmed':
                        reasons.append('already_dispatched')
                    elif dispatch['send_state'] in _SEND_UNCONFIRMED:
                        reasons.append('send_state_unknown')
                    else:
                        reasons.append('dispatch_not_confirmed')
                deps = self._deps(db, plan_id, node_id)
                dependency_refs = {}
                for dep in deps:
                    dep_row = self._node(db, plan_id, dep)
                    if dep_row['state'] != ACCEPTED or not dep_row['accepted_version']:
                        reasons.append(_BLOCK_REASONS.get(dep_row['state'], 'dependency_not_accepted'))
                        continue
                    deliverable = json.loads(dep_row['deliverable'])
                    dependency_refs[dep] = self._reference(dep, dep_row['accepted_version'], deliverable)
                if reasons:
                    blocked[node_id] = sorted(set(reasons))
                else:
                    ready.append({'node_id': node_id, 'dependencies': dependency_refs,
                                  'references': [dependency_refs[dep] for dep in deps]})
        return {'ok': True, 'errors': [], 'ready': ready, 'blocked': blocked}

    # --------------------------------------------------------------- dispatch
    def dispatch(self, plan_id: str, node_id: str, *, send: Callable[[dict], Any],
                 request_id: str | None = None, job: str | None = None) -> dict:
        """Dispatch one ready node at most once.

        The intent is committed before ``send`` runs.  A normal return confirms
        the dispatch; an exception or abandoned intent leaves ``send_state``
        unknown/incomplete so recovery inspects instead of resending.
        """
        order = self._raise_invalid(plan_id)
        _require_node_id(node_id, 'node_id')
        context = self._prepare_intent(plan_id, node_id, request_id, job, order)
        if context.get('action') != 'send':
            return context
        try:
            outcome = send(context['context'])
        except BaseException:
            with self.store.tx() as db:
                db.execute("UPDATE parallel_dependency_dispatches SET send_state='unknown',updated_at=? "
                           'WHERE plan_id=? AND node_id=?', (self.clock(), plan_id, node_id))
            raise
        with self.store.tx() as db:
            if isinstance(outcome, dict) and outcome.get('job'):
                db.execute("UPDATE parallel_dependency_dispatches SET send_state='confirmed',job=?,updated_at=? "
                           'WHERE plan_id=? AND node_id=?',
                           (str(outcome['job']), self.clock(), plan_id, node_id))
            else:
                db.execute("UPDATE parallel_dependency_dispatches SET send_state='confirmed',updated_at=? "
                           'WHERE plan_id=? AND node_id=?', (self.clock(), plan_id, node_id))
            row = db.execute('SELECT * FROM parallel_dependency_dispatches WHERE plan_id=? AND node_id=?',
                             (plan_id, node_id)).fetchone()
        return {'action': 'dispatched', 'plan_id': plan_id, 'node_id': node_id,
                'context': context['context'], 'dispatch': self._dispatch_dict(row)}

    def _prepare_intent(self, plan_id, node_id, request_id, job, order) -> dict:
        if request_id is not None:
            _require_node_id(request_id, 'request_id')
        timestamp = self.clock()
        with self.store.tx() as db:
            node = self._node(db, plan_id, node_id)
            existing = db.execute('SELECT * FROM parallel_dependency_dispatches '
                                  'WHERE plan_id=? AND node_id=?', (plan_id, node_id)).fetchone()
            if existing:
                state = existing['send_state']
                if state == 'confirmed':
                    return {'action': 'already_dispatched', 'plan_id': plan_id, 'node_id': node_id,
                            'dispatch': self._dispatch_dict(existing)}
                return {'action': 'inspect', 'reason': 'send_state_unknown', 'plan_id': plan_id,
                        'node_id': node_id, 'dispatch': self._dispatch_dict(existing)}
            if node['state'] != PENDING:
                raise DelegationError('node_not_ready',
                                      f'The task is {node["state"]!r}, not pending.')
            deps = self._deps(db, plan_id, node_id)
            dependency_refs = {}
            reasons = []
            for dep in deps:
                dep_row = self._node(db, plan_id, dep)
                if dep_row['state'] != ACCEPTED or not dep_row['accepted_version']:
                    reasons.append(_BLOCK_REASONS.get(dep_row['state'], 'dependency_not_accepted'))
                    continue
                deliverable = json.loads(dep_row['deliverable'])
                dependency_refs[dep] = self._reference(dep, dep_row['accepted_version'], deliverable)
            if reasons:
                raise DelegationError(sorted(reasons)[0],
                                      'Downstream is blocked: ' + ', '.join(sorted(set(reasons))))
            versions = {dep: ref['version'] for dep, ref in dependency_refs.items()}
            db.execute('INSERT INTO parallel_dependency_dispatches'
                       '(plan_id,node_id,request_id,job,send_state,versions,deliverables,created_at,updated_at)'
                       " VALUES(?,?,?,?, 'intent',?,?,?,?)",
                       (plan_id, node_id, request_id, job, json.dumps(versions, sort_keys=True),
                        json.dumps(dependency_refs, ensure_ascii=False, sort_keys=True),
                        timestamp, timestamp))
            row = db.execute('SELECT * FROM parallel_dependency_dispatches WHERE plan_id=? AND node_id=?',
                             (plan_id, node_id)).fetchone()
            dispatch = self._dispatch_dict(row)
        context = {'plan_id': plan_id, 'node_id': node_id, 'request_id': request_id,
                   'job': job, 'order_index': order.index(node_id),
                   'dependencies': dependency_refs}
        return {'action': 'send', 'context': context, 'dispatch': dispatch}

    def _active_count(self, plan_id: str) -> int:
        with self.store.tx() as db:
            nodes = {row['node_id']: row['state'] for row in db.execute(
                'SELECT node_id,state FROM parallel_dependency_nodes WHERE plan_id=?',
                (plan_id,))}
            dispatches = {row['node_id']: row['send_state'] for row in db.execute(
                'SELECT node_id,send_state FROM parallel_dependency_dispatches '
                'WHERE plan_id=?', (plan_id,))}
        active = set()
        for node_id, state in nodes.items():
            if state == RUNNING:
                active.add(node_id)
            send_state = dispatches.get(node_id)
            if send_state is not None and (
                    send_state in _SEND_UNCONFIRMED
                    or (send_state == 'confirmed' and state in (PENDING, RUNNING))):
                active.add(node_id)
        return len(active)

    def resume(self, plan_id: str, *, send: Callable[[dict], Any],
               max_active: int | None = None, width: int | None = None) -> dict:
        """Dispatch ready nodes once, bounded by plan width/max_active."""
        self._raise_invalid(plan_id)
        if max_active is not None:
            cap = self._valid_limit(max_active, 'max_active')
        elif self.max_active is not None:
            cap = self.max_active
        elif width is not None:
            cap = self._valid_limit(width, 'width')
        else:
            stored_width = self.plan_width(plan_id)
            cap = (self._valid_limit(stored_width, 'width')
                   if stored_width is not None else None)
        state = self.ready(plan_id)
        dispatched, inspected, already = [], [], []
        # Surface pre-existing dispatch records before planning new sends: an
        # intent with no confirmation must be inspected, never replayed.
        for row in self._dispatch_rows(plan_id):
            entry = {'action': 'already_dispatched' if row['send_state'] == 'confirmed' else 'inspect',
                     'plan_id': plan_id, 'node_id': row['node_id'],
                     'reason': '' if row['send_state'] == 'confirmed' else 'send_state_unknown',
                     'dispatch': self._dispatch_dict(row)}
            (already if row['send_state'] == 'confirmed' else inspected).append(entry)
        ready_items = state['ready']
        if cap is not None:
            slots = max(0, cap - self._active_count(plan_id))
            ready_items = ready_items[:slots]
        for item in ready_items:
            result = self.dispatch(plan_id, item['node_id'], send=send)
            action = result['action']
            if action == 'dispatched':
                dispatched.append(result)
            elif action == 'inspect':
                inspected.append(result)
            else:
                already.append(result)
        return {'ok': True, 'dispatched': dispatched, 'inspected': inspected,
                'already': already, 'blocked': state['blocked']}

    # ------------------------------------------------------------------ reads
    def dispatch_state(self, plan_id: str, node_id: str) -> dict:
        with self.store.tx() as db:
            row = db.execute('SELECT * FROM parallel_dependency_dispatches '
                             'WHERE plan_id=? AND node_id=?', (plan_id, node_id)).fetchone()
            if row is None:
                return {}
            return self._dispatch_dict(row)

    def _dispatch_rows(self, plan_id: str) -> list:
        with self.store.tx() as db:
            return db.execute('SELECT * FROM parallel_dependency_dispatches '
                              'WHERE plan_id=? ORDER BY node_id', (plan_id,)).fetchall()

    def plan_state(self, plan_id: str) -> dict:
        with self.store.tx() as db:
            nodes = []
            for row in db.execute('SELECT * FROM parallel_dependency_nodes '
                                  'WHERE plan_id=? ORDER BY node_id', (plan_id,)):
                nodes.append(self._node_dict(db, row, self._deps(db, plan_id, row['node_id'])))
            dispatch = {row['node_id']: self._dispatch_dict(row) for row in db.execute(
                'SELECT * FROM parallel_dependency_dispatches WHERE plan_id=?', (plan_id,))}
        return {'plan_id': plan_id, 'nodes': nodes, 'dispatches': dispatch,
                'ready': self.ready(plan_id)}

    def _node(self, db, plan_id, node_id):
        row = db.execute('SELECT * FROM parallel_dependency_nodes WHERE plan_id=? AND node_id=?',
                         (plan_id, node_id)).fetchone()
        if row is None:
            raise DelegationError('unknown_node', f'Unknown dependency task {node_id!r}.')
        return row

    @staticmethod
    def _deps(db, plan_id, node_id) -> list[str]:
        return sorted(row[0] for row in db.execute(
            'SELECT depends_on FROM parallel_dependency_edges WHERE plan_id=? AND node_id=?',
            (plan_id, node_id)))

    @staticmethod
    def _node_dict(db, row, deps) -> dict:
        deliverable = json.loads(row['deliverable']) if row['deliverable'] else None
        return {'plan_id': row['plan_id'], 'node_id': row['node_id'],
                'request_id': row['request_id'], 'depends_on': deps,
                'state': row['state'], 'state_reason': row['state_reason'],
                'accepted_version': row['accepted_version'], 'deliverable': deliverable}

    @staticmethod
    def _dispatch_dict(row) -> dict:
        return {'plan_id': row['plan_id'], 'node_id': row['node_id'],
                'request_id': row['request_id'], 'job': row['job'],
                'send_state': row['send_state'],
                'versions': json.loads(row['versions'] or '{}'),
                'deliverables': json.loads(row['deliverables'] or '{}'),
                'created_at': row['created_at'], 'updated_at': row['updated_at']}


def _digest_content(deliverable: dict) -> str:
    if deliverable.get('kind') == 'summary':
        return sha256(str(deliverable.get('summary', '')).encode('utf-8')).hexdigest()
    content = {key: value for key, value in deliverable.items() if key != 'digest'}
    return _digest(content)


# ------------------------------------------------------------ module helpers
def register_node(store, plan_id, node_id, *, depends_on=(), request_id=None):
    return DependencyScheduler(store).register_node(plan_id, node_id, depends_on=depends_on,
                                                    request_id=request_id)


def validate(store, plan_id):
    return DependencyScheduler(store).validate(plan_id)


def record_acceptance(store, plan_id, node_id, deliverable, *, snapshot_check=None):
    return DependencyScheduler(store, snapshot_check=snapshot_check).record_acceptance(
        plan_id, node_id, deliverable)


def record_state(store, plan_id, node_id, state, reason=''):
    return DependencyScheduler(store).record_state(plan_id, node_id, state, reason)


def ready(store, plan_id):
    return DependencyScheduler(store).ready(plan_id)


def dispatch(store, plan_id, node_id, *, send, request_id=None, job=None):
    return DependencyScheduler(store).dispatch(plan_id, node_id, send=send,
                                               request_id=request_id, job=job)


def resume(store, plan_id, *, send, max_active=None, width=None):
    return DependencyScheduler(store).resume(plan_id, send=send,
                                             max_active=max_active, width=width)


def deliverable(store, plan_id, node_id, version=None):
    return DependencyScheduler(store).deliverable(plan_id, node_id, version)


def build_reference(store, plan_id, node_id, version=None):
    return DependencyScheduler(store).reference(plan_id, node_id, version)


def git_snapshot_check(root):
    """Build a strict snapshot checker for local Git objects.

    Commit references must be commits, tree references must be trees (blobs can
    never impersonate either), and a declared tree must equal the commit's
    resolved ``commit^{tree}``.  Only the object database is inspected; the
    main worktree is never read.
    """
    repo = str(Path(root))

    def run_git(*args):
        try:
            result = subprocess.run(
                ['git', '-C', repo, *args],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return None
        if result.returncode != 0:
            return None
        return result.stdout.decode('ascii', 'replace').strip()

    def object_type(revision: str) -> str:
        if not isinstance(revision, str) or not _HEX.fullmatch(revision):
            return ''
        return run_git('cat-file', '-t', revision) or ''

    def check(commit: str, tree: str) -> bool:
        if not commit and not tree:
            return False
        if commit and (not isinstance(commit, str) or not _HEX.fullmatch(commit)):
            return False
        if tree and (not isinstance(tree, str) or not _HEX.fullmatch(tree)):
            return False
        if commit:
            if object_type(commit) != 'commit':
                return False
            resolved_tree = run_git('rev-parse', '--verify', f'{commit}^{{tree}}')
            if not resolved_tree or not _HEX.fullmatch(resolved_tree):
                return False
            if object_type(resolved_tree) != 'tree':
                return False
            if tree and resolved_tree != tree:
                return False
        if tree and object_type(tree) != 'tree':
            return False
        return True

    return check
