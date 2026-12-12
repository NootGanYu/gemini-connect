"""Resolve per-task web consent against the same dedicated policy as the panel."""

import json
from pathlib import Path
import sqlite3
import time

from .connector_setup import ConnectorError, _web_binding
from .connector_store import project_connection_id
from .control_store import Store
from .delegation import stable_instance
from .i18n import UI_PREFS_FILENAME
from .native_host import health
from .permission_scope import infer_permission_preset
from .settings import read_json
from .workspace_access import access


_READ = ('file_access_scope', 'read_file', 'read_lines', 'read_project_files', 'read_image',
         'list_directory', 'search_files', 'inspect_audio')
_WRITE = ('write_file', 'write_project_files', 'patch_project_files', 'create_directory', 'apply_patch')


def prefer_always(directory):
    """Selection preference only. It cannot add a tool to the current grant."""
    try:
        prefs = read_json(directory / UI_PREFS_FILENAME, {})
    except (OSError, ValueError, RecursionError):
        return False
    return isinstance(prefs, dict) and prefs.get('webToolConsent') == 'always'


def allowed_tools(directory, project, name, task_id, required):
    """Grant no web clicks on stale, ambiguous or non-project evidence."""
    try:
        current, _, root, _ = _web_binding(directory, project)
        if current != name or required not in ('read', 'write'):
            return ()
        live = access(directory, Path(root), project, required)
        cid = project_connection_id(project)
        if (live['blockers'] or live['cid'] != cid or live['root'] != root or live['project'] != project
                or not live.get('binding') or not live.get('revision')):
            return ()
        instance, _ = health(directory)
        if not instance:
            return ()
        with Store.readonly(directory / 'control.sqlite3') as db:
            db.execute('BEGIN')
            revision, policy = Store.policy_record(db, cid, project)
            if not revision or revision != live['revision'] or policy.get('connectionId') != cid:
                return ()
            row = db.execute('SELECT data FROM catalogs WHERE instance=?', (instance,)).fetchone()
            if not row:
                return ()
            catalog = json.loads(row[0])
            preset = infer_permission_preset(policy, tasks=catalog['projects'][project]['tasks'],
                plugins=[p['permissionKey'] for p in catalog['plugins']])
            if preset != 'full_trust':
                return ()
            entry = db.execute(
                'SELECT status,claimed_by,lease_expires_at,expires_at FROM delegation_tasks '
                'WHERE task_id=? AND instance=? AND project=? AND expected_cid=?',
                (task_id, stable_instance(directory), project, cid)).fetchone()
        if not entry:
            return ()
        status, claimed_by, lease_expiry, expiry = entry
        if status == 'queued' and not claimed_by and expiry > time.time():
            return ('get_pending_task', 'file_access_scope')
        if status in ('claimed', 'running') and claimed_by == cid and lease_expiry > time.time():
            return ('report_task_done',) + _READ + (_WRITE if required == 'write' else ())
    except (ConnectorError, OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError):
        pass
    return ()
