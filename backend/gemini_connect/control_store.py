"""Local owner control plane. SQLite write transactions arbitrate every approval decision."""

import json
import re
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

from .command_policy import command_allow_options, command_prefix, valid_prefixes
from .connector_store import project_for_connection_id
from .i18n import load_ui_lang_pref, resolve_lang, t
from .note_routing import NoteRouting, Problem, stamp

MODES = {"allow", "ask", "deny"}
KEYS = {"read", "write", "delete", "push", "power"}
TTL = 600
_LEGACY_LINK_CID = re.compile(r"^link-[0-9a-f]{32}$")


class Store(NoteRouting):
    def __init__(self, path, *, note_instance=""):
        self.note_instance = note_instance
        self.path = path
        self.directory = Path(path).parent
        with self.tx() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS connections(id TEXT PRIMARY KEY,label TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS catalogs(instance TEXT PRIMARY KEY,data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS current_links(instance TEXT,cid TEXT,PRIMARY KEY(instance,cid));
                CREATE TABLE IF NOT EXISTS policies(cid TEXT,project TEXT,revision INTEGER,data TEXT,
                    PRIMARY KEY(cid,project));
                CREATE TABLE IF NOT EXISTS skill_settings(
                    cid TEXT, project TEXT, root TEXT, revision TEXT, data TEXT NOT NULL,
                    PRIMARY KEY(cid,project));
                CREATE TABLE IF NOT EXISTS approvals(
                    id TEXT PRIMARY KEY, instance TEXT, cid TEXT, project TEXT, action TEXT,
                    targets TEXT, impact TEXT, diff TEXT, args TEXT, snapshot TEXT, revision INTEGER,
                    created REAL, expires REAL, status TEXT, result TEXT);
                CREATE INDEX IF NOT EXISTS approvals_state ON approvals(instance,status);
                CREATE TABLE IF NOT EXISTS owner_notes(
                    id TEXT PRIMARY KEY, cid TEXT NOT NULL, text TEXT NOT NULL, mode TEXT NOT NULL,
                    status TEXT NOT NULL, created_at REAL NOT NULL, delivered_at REAL, delivered_tool TEXT,
                    sender TEXT NOT NULL DEFAULT 'owner', instance TEXT NOT NULL DEFAULT '',
                    scope TEXT NOT NULL DEFAULT 'global', kind TEXT NOT NULL DEFAULT '');
                CREATE INDEX IF NOT EXISTS owner_notes_queue ON owner_notes(status,created_at);
                CREATE TABLE IF NOT EXISTS activity(
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, aid TEXT, cid TEXT, project TEXT,
                    action TEXT, status TEXT, created REAL, summary TEXT, log TEXT);
                CREATE TABLE IF NOT EXISTS active_tool_calls(
                    instance TEXT NOT NULL, id TEXT NOT NULL, project TEXT NOT NULL,
                    action TEXT NOT NULL, started REAL NOT NULL, summary TEXT,
                    cid TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY(instance,id));
                CREATE TABLE IF NOT EXISTS local_job_controls(
                    instance TEXT, id TEXT, approval_id TEXT, cid TEXT, requested INTEGER DEFAULT 0,
                    finished REAL, outcome TEXT, PRIMARY KEY(instance,id));
                CREATE TABLE IF NOT EXISTS last_tool_calls(
                    instance TEXT PRIMARY KEY, id TEXT NOT NULL, project TEXT NOT NULL,
                    action TEXT NOT NULL, status TEXT NOT NULL, finished REAL NOT NULL, summary TEXT);
                CREATE TABLE IF NOT EXISTS handles(
                    id TEXT, kind TEXT, cid TEXT, project TEXT, permission TEXT, target TEXT,
                    PRIMARY KEY(id,kind));
                CREATE TABLE IF NOT EXISTS window_captures(
                    path TEXT PRIMARY KEY, cid TEXT NOT NULL, project TEXT NOT NULL, expires REAL NOT NULL);
            """)
        with self.tx() as db:
            self.migrate_notes(db)
            for tbl in ("active_tool_calls", "last_tool_calls"):
                tcols = {row["name"] for row in db.execute(f"PRAGMA table_info({tbl})").fetchall()}
                if "summary" not in tcols:
                    db.execute(f"ALTER TABLE {tbl} ADD COLUMN summary TEXT")
                if tbl == "active_tool_calls" and "cid" not in tcols:
                    db.execute("ALTER TABLE active_tool_calls ADD COLUMN cid TEXT NOT NULL DEFAULT ''")

    @contextmanager
    def tx(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    def language(self):
        return resolve_lang(load_ui_lang_pref(self.directory))

    def _text(self, key, **kwargs):
        return t(key, directory=self.directory, **kwargs)

    def register_catalog(self, instance, config, links):
        with self.tx() as db:
            # A previous server could have exited during an invocation.
            db.execute("DELETE FROM active_tool_calls WHERE instance=?", (instance,))
            db.execute("DELETE FROM local_job_controls WHERE instance=?", (instance,))
            db.execute("DELETE FROM current_links WHERE instance<>?", (instance,))
            for row in db.execute(
                "SELECT * FROM approvals WHERE instance<>? AND status IN ('pending','approved')",
                (instance,),
            ).fetchall():
                self.finish(db, row, "stale", self._text("activity.connection_changed"))
            previous = db.execute("SELECT data FROM catalogs WHERE instance=?", (instance,)).fetchone()
            if previous:
                old = json.loads(previous["data"])
                if old.get("plugins", []) != config.get("plugins", []):
                    self.reset_plugin_grants(db, links)
                for project, spec in old["projects"].items():
                    if spec != config["projects"].get(project):
                        if spec.get("root") != config["projects"].get(project, {}).get("root"):
                            self.invalidate_skill_approvals(db, project)
                            db.execute("DELETE FROM skill_settings WHERE project=?", (project,))
                        for cid in links:
                            policy = {key: "deny" for key in KEYS}
                            policy.update(connectionId=cid, tasks={}, plugins={})
                            db.execute(
                                "UPDATE policies SET revision=revision+1,data=? WHERE cid=? AND project=?",
                                (json.dumps(policy), cid, project),
                            )
                        rows = db.execute(
                            "SELECT * FROM approvals WHERE instance=? AND project=? AND status IN ('pending','approved')",
                            (instance, project),
                        ).fetchall()
                        for row in rows:
                            self.finish(db, row, "stale", self._text("activity.project_changed"))
            db.execute("INSERT OR REPLACE INTO catalogs VALUES (?,?)", (instance, json.dumps(config)))

    def reset_plugin_grants(self, db, links):
        for cid in links:
            for row in db.execute("SELECT * FROM policies WHERE cid=?", (cid,)).fetchall():
                if row["revision"] == 0 and project_for_connection_id(cid):
                    continue  # 插件变更不是用户确认，不能把继承记录升级为版本 1。
                policy = json.loads(row["data"])
                if policy.get("plugins"):
                    policy["plugins"] = {}
                    db.execute(
                        "UPDATE policies SET revision=revision+1,data=? WHERE cid=? AND project=?",
                        (json.dumps(policy), cid, row["project"]),
                    )
                    self.stale_approvals(db, cid, row["project"])

    @staticmethod
    def readonly(path):
        # 不构造 Store：构造函数会初始化表并执行迁移。
        return closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=2))

    def catalog(self, instance):
        with self.tx() as db:
            row = db.execute("SELECT data FROM catalogs WHERE instance=?", (instance,)).fetchone()
        if not row:
            raise Problem("unavailable", self._text("approval.catalog_unavailable"))
        return json.loads(row[0])

    def sync_links(self, instance, links):
        with self.tx() as db:
            db.execute("DELETE FROM current_links WHERE instance=?", (instance,))
            db.executemany("INSERT OR REPLACE INTO connections VALUES (?,?)", links.items())
            db.executemany("INSERT INTO current_links VALUES (?,?)", ((instance, cid) for cid in links))
            connectors = [{"project": project, "connectionId": cid} for cid in links
                          if (project := project_for_connection_id(cid))]
            db.execute("UPDATE catalogs SET data=json_set(data,'$.connectors',json(?)) WHERE instance=?",
                       (json.dumps(connectors), instance))

    def migrate_legacy_secret_policies(
        self,
        target_cid: str,
        *,
        preferred_cid: str | None = None,
        oauth_cids=(),
    ) -> int:
        """Merge legacy hashed secret-url (link-*) policies into the stable remote-secret connection ID.

        Preserves existing `target_cid` policies, never touches OAuth `link-*` policies, and keeps
        `connections` rows intact so historical activity logs remain readable.
        """
        oauth_set = set(oauth_cids or ())
        migrated = 0
        with self.tx() as db:
            rows = db.execute(
                "SELECT p.cid, p.project, p.revision, p.data, c.label "
                "FROM policies p LEFT JOIN connections c ON c.id = p.cid "
                "WHERE p.cid <> ?",
                (target_cid,),
            ).fetchall()
            by_project: dict[str, list[sqlite3.Row]] = {}
            legacy_cids: set[str] = set()
            for row in rows:
                cid = row["cid"]
                label = row["label"] or ""
                is_preferred = preferred_cid is not None and cid == preferred_cid
                is_legacy_secret = is_preferred or (
                    bool(_LEGACY_LINK_CID.fullmatch(cid))
                    and cid not in oauth_set
                    and (label.startswith("Gemini 客户端") or not label.startswith("Gemini · "))
                )
                if not is_legacy_secret:
                    continue
                legacy_cids.add(cid)
                by_project.setdefault(row["project"], []).append(row)

            for project, candidates in by_project.items():
                existing = db.execute(
                    "SELECT 1 FROM policies WHERE cid=? AND project=?",
                    (target_cid, project),
                ).fetchone()
                if not existing:
                    chosen = max(
                        candidates,
                        key=lambda r: (
                            1 if (preferred_cid is not None and r["cid"] == preferred_cid) else 0,
                            int(r["revision"]),
                            r["cid"],
                        ),
                    )
                    try:
                        policy = json.loads(chosen["data"])
                    except (ValueError, TypeError):
                        policy = None
                    if isinstance(policy, dict):
                        policy["connectionId"] = target_cid
                        db.execute(
                            "INSERT OR REPLACE INTO policies VALUES (?,?,?,?)",
                            (target_cid, project, max(int(chosen["revision"]), 1), json.dumps(policy)),
                        )
                        migrated += 1
            for cid in legacy_cids:
                db.execute("DELETE FROM policies WHERE cid=?", (cid,))
        return migrated

    @staticmethod
    def policy_record(db, cid, project):
        row = db.execute(
            "SELECT revision,data FROM policies WHERE cid=? AND project=?", (cid, project)
        ).fetchone()
        if not row:
            return None, {}
        return row[0], Store._effective_policy(cid, *row)

    @staticmethod
    def _effective_policy(cid, revision, data):
        if revision == 0 and project_for_connection_id(cid):
            # 旧版自动复制的专属策略未经确认。保留原记录，但不执行（含默认 ask 的命令）。
            return dict.fromkeys(KEYS | {"command"}, "deny") | {
                "connectionId": cid, "tasks": {}, "plugins": {}, "commandAllowPrefixes": [],
            }
        return json.loads(data)

    @staticmethod
    def policy(db, cid, project):
        revision, policy = Store.policy_record(db, cid, project)
        return revision or 0, policy

    def save(self, project, policy, revision, projects, plugins, *, commands=False):
        if not isinstance(project, str) or project not in projects or not isinstance(policy, dict):
            raise Problem("invalid_policy", self._text("approval.invalid_policy"))
        tasks = policy.get("tasks")
        plugin_modes = policy.get("plugins")
        required = KEYS | {"tasks", "plugins", "connectionId"}
        allowed = required | ({"command", "commandAllowPrefixes"} if commands else set())
        if (
            not required <= set(policy) <= allowed
            or type(revision) is not int
            or not isinstance(policy["connectionId"], str)
            or any(policy[k] not in MODES for k in KEYS)
            or ("command" in policy and policy["command"] not in MODES)
            or ("commandAllowPrefixes" in policy and not valid_prefixes(policy["commandAllowPrefixes"]))
            or not isinstance(tasks, dict)
            or set(tasks) - set(projects[project]["tasks"])
            or any(v not in MODES for v in tasks.values())
            or not isinstance(plugin_modes, dict)
            or set(plugin_modes) - plugins
            or any(v not in MODES for v in plugin_modes.values())
        ):
            raise Problem("invalid_policy", self._text("approval.invalid_policy_options"))
        cid = policy["connectionId"]
        bound = project_for_connection_id(cid)
        if bound and project != bound:
            raise Problem("project_bound", self._text("approval.scope.project_bound"))
        with self.tx() as db:
            if not db.execute("SELECT 1 FROM current_links WHERE cid=?", (cid,)).fetchone():
                raise Problem("unknown_connection", self._text("approval.unknown_connection"))
            saved_revision, previous = self.policy(db, cid, project)
            if saved_revision != revision:
                raise Problem("revision_conflict", self._text("approval.policy_revision_conflict"))
            policy = dict(policy)
            if commands:
                policy.setdefault("command", previous.get("command", "ask"))
                policy.setdefault("commandAllowPrefixes", previous.get("commandAllowPrefixes", []))
            db.execute(
                "INSERT OR REPLACE INTO policies VALUES (?,?,?,?)",
                (cid, project, revision + 1, json.dumps(policy)),
            )
            self.event(
                db,
                None,
                cid,
                project,
                "policy.save",
                "succeeded",
                self._text("activity.policy_saved", revision=revision + 1),
            )
            self.stale_approvals(db, cid, project)
        return {"projectId": project, "policy": policy, "revision": revision + 1}

    def invalidate_skill_approvals(self, db, project, cid=None, *, include_scope=True):
        """A queued approval or a cached result must not outlive the Skill grant."""
        where = """project=? AND (? IS NULL OR cid=?) AND
                   (action IN ('list_skills','read_skill','read_skill_resource')
                    OR (? AND action='file_access_scope'))"""
        params = (project, cid, cid, include_scope)
        db.execute(f"UPDATE approvals SET result=NULL WHERE result IS NOT NULL AND {where}", params)
        for row in db.execute(
            f"SELECT * FROM approvals WHERE status IN ('pending','approved','running') AND {where}", params
        ).fetchall():
            self.finish(db, row, "stale", self._text("skills.changed"))

    def stale_approvals(self, db, cid, project, keep=None):
        for row in db.execute(
            """SELECT * FROM approvals
            WHERE cid=? AND project=? AND status IN ('pending','approved') AND id IS NOT ?""",
            (cid, project, keep),
        ).fetchall():
            self.finish(db, row, "stale", self._text("approval.policy_changed"))

    @staticmethod
    def event(db, aid, cid, project, action, status, summary, log=None):
        db.execute(
            "INSERT INTO activity(aid,cid,project,action,status,created,summary,log) VALUES (?,?,?,?,?,?,?,?)",
            (aid, cid, project, action, status, time.time(), summary, log),
        )

    def finish(self, db, row, status, summary, result=None, log=None):
        db.execute(
            """UPDATE approvals SET status=?,result=?,
               impact=coalesce(json_extract(snapshot,'$.displayImpact'),impact),
               args=NULL,snapshot=NULL WHERE id=?""",
            (status, result, row["id"]),
        )
        self.event(db, row["id"], row["cid"], row["project"], row["action"], status, summary, log)

    def expire(self, db):
        for row in db.execute(
            "SELECT * FROM approvals WHERE expires<=? AND status IN ('pending','approved')",
            (time.time(),),
        ).fetchall():
            self.finish(db, row, "expired", self._text("activity.expired"))

    def enqueue(
        self, db, instance, cid, project, action, targets, impact, diff, args, signature, revision,
        *, display_impact=None, lang=None,
    ):
        self.expire(db)
        if (
            db.execute(
                "SELECT count(*) FROM approvals WHERE status IN ('pending','approved','running')"
            ).fetchone()[0]
            >= 64
        ):
            raise Problem("queue_full", self._text("approval.queue_full"))
        if isinstance(signature, dict) and signature.get("permissions"):
            lang = lang or self.language()
            if action == "run_command":
                _, policy = self.policy(db, cid, project)
                options = command_allow_options(
                    command_prefix(args["command"]), policy.get("commandAllowPrefixes", []), lang=lang,
                )
            else:
                options = [{
                    "decision": "allow_all",
                    "label": t("approval.allow_all.label", lang=lang),
                    "hint": t("approval.allow_all.hint", lang=lang),
                }]
            signature = dict(signature, allowOptions=options)
            if display_impact is not None and display_impact != impact:
                # Keep impact itself stable for execution revalidation, including older approvals.
                signature["displayImpact"] = display_impact
        aid, now = uuid.uuid4().hex, time.time()
        db.execute(
            "INSERT INTO approvals VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL)",
            (
                aid,
                instance,
                cid,
                project,
                action,
                json.dumps(targets),
                impact,
                diff,
                json.dumps(args),
                json.dumps(signature),
                revision,
                now,
                now + TTL,
                "pending",
            ),
        )
        self.event(db, aid, cid, project, action, "pending", display_impact if display_impact is not None else impact)
        return aid

    @staticmethod
    def item(row):
        item = {
            "id": row["id"],
            "connectionId": row["cid"],
            "source": row["label"],
            "action": row["action"],
            "projectId": row["project"],
            "targets": json.loads(row["targets"]),
            "diff": row["diff"],
            "impact": row["display_impact"] if row["display_impact"] is not None else row["impact"],
            "createdAt": stamp(row["created"]),
            "expiresAt": stamp(row["expires"]),
            "status": "running" if row["status"] == "approved" else row["status"],
        }
        if row["status"] == "pending":
            item["allowOptions"] = json.loads(row["allow_options"] or "[]")
        if row["action"] == "run_command" and row["args"]:
            command = json.loads(row["args"])["command"]
            item.update(command=command, cwd=item["targets"][0], risk="normal" if command_prefix(command) else "high")
        return item

    def decide(self, aid, decision, cid=None, *, instance=None):
        state = {
            "allow_once": "approved",
            "allow_similar": "approved",
            "allow_all": "approved",
            "deny": "denied",
            "cancel": "cancelled",
        }.get(decision)
        if not state or (cid is not None and decision != "cancel"):
            raise Problem("invalid_decision", self._text("approval.invalid_decision"))
        with self.tx() as db:
            self.expire(db)
            query = """SELECT a.*,json_extract(a.snapshot,'$.displayImpact') AS display_impact,c.label
                       FROM approvals a JOIN connections c ON c.id=a.cid WHERE a.id=?"""
            row = db.execute(query, (aid,)).fetchone()
            if not row or (cid is not None and row["cid"] != cid) or (
                instance is not None and row["instance"] != instance
            ):
                raise Problem("not_found", self._text("approval.unknown_request"))
            if row["status"] != "pending" and not (
                state == "cancelled" and row["status"] == "approved"
            ):
                raise Problem("already_decided", self._text("approval.already_decided"))
            if decision in ("allow_all", "allow_similar"):
                self.allow_all(db, row, instance, decision)
            elif state == "approved":
                db.execute("UPDATE approvals SET status=? WHERE id=?", (state, aid))
                self.event(
                    db, aid, row["cid"], row["project"], row["action"], "approved",
                    self._text("activity.allow_once"),
                )
            else:
                key = "activity.denied" if state == "denied" else "activity.cancelled"
                self.finish(db, row, state, self._text(key))
            return self.item(db.execute(query, (aid,)).fetchone())

    def allow_all(self, db, row, instance, decision="allow_all"):
        aid, cid, project = row["id"], row["cid"], row["project"]
        if row["instance"] != instance or not db.execute(
            "SELECT 1 FROM current_links WHERE instance=? AND cid=?", (instance, cid)
        ).fetchone():
            raise Problem("unknown_connection", self._text("approval.connection_unavailable"))

        revision, policy = self.policy(db, cid, project)
        if revision != row["revision"]:
            raise Problem("revision_conflict", self._text("approval.policy_changed"))

        snapshot = json.loads(row["snapshot"])
        if not isinstance(snapshot, dict) or not snapshot.get("permissions"):
            raise Problem(
                "approval_refresh_required",
                self._text("approval.legacy"),
            )
        if snapshot.get("allowOptions") == []:
            raise Problem("invalid_decision", self._text("approval.only_once"))

        changed = []
        if row["action"] == "run_command":
            command = json.loads(row["args"])["command"]
            policy = {
                **dict.fromkeys(KEYS, "deny"), "connectionId": cid, "tasks": {},
                "plugins": {}, "command": "ask", "commandAllowPrefixes": [], **policy,
            }
            if policy["command"] != "ask":
                raise Problem("revision_conflict", self._text("approval.command_permission_changed"))
            if decision == "allow_similar":
                prefix = command_prefix(command)
                prefixes = policy["commandAllowPrefixes"]
                if prefix is None or prefix in prefixes or len(prefixes) >= 64:
                    raise Problem("invalid_decision", self._text("approval.command_prefix_ineligible"))
                policy["commandAllowPrefixes"] = [*prefixes, prefix]
                changed.append(self._text("activity.similar_command", prefix=prefix))
            else:
                policy["command"] = "allow"
                changed.append(self._text("activity.all_commands"))
        elif decision == "allow_similar":
            raise Problem("invalid_decision", self._text("approval.simple_commands_only"))
        else:
            for permission in dict.fromkeys(snapshot["permissions"]):
                if permission.startswith("task:"):
                    modes, key = policy["tasks"], permission[5:]
                elif permission.startswith("plugin:"):
                    modes, key = policy["plugins"], permission[7:]
                elif permission in KEYS:
                    modes, key = policy, permission
                else:
                    raise Problem("invalid_policy", self._text("approval.unknown_permission"))
                mode = modes.get(key)
                if mode == "allow":
                    continue
                if mode != "ask":
                    raise Problem("revision_conflict", self._text("approval.required_permissions_changed"))
                modes[key] = "allow"
                changed.append(permission)
            if not changed:
                raise Problem("revision_conflict", self._text("approval.permissions_already_updated"))

        revision += 1
        snapshot["decision"] = decision
        db.execute(
            "INSERT OR REPLACE INTO policies VALUES (?,?,?,?)",
            (cid, project, revision, json.dumps(policy)),
        )
        db.execute(
            "UPDATE approvals SET status='approved',revision=?,snapshot=? WHERE id=?",
            (revision, json.dumps(snapshot), aid),
        )
        self.event(
            db, aid, cid, project, "policy.save", "succeeded",
            self._text("activity.permissions_allowed", permissions=", ".join(changed), revision=revision),
        )
        self.event(
            db, aid, cid, project, row["action"], "approved",
            self._text("activity.allow_all") if decision == "allow_all" else self._text("activity.allow_similar"),
        )
        self.stale_approvals(db, cid, project, keep=aid)

    @staticmethod
    def start_tool_call(db, instance, project, action, summary=None, cid=""):
        call_id = uuid.uuid4().hex
        db.execute(
            "INSERT INTO active_tool_calls(instance,id,project,action,started,summary,cid) VALUES (?,?,?,?,?,?,?)",
            (instance, call_id, project, action, time.time(), summary, cid or ""),
        )
        return call_id

    def bind_local_job(self, instance, call_id, approval_id, cid):
        with self.tx() as db:
            db.execute("INSERT INTO local_job_controls(instance,id,approval_id,cid) VALUES (?,?,?,?)",
                       (instance, call_id, approval_id, cid))

    def requested_stops(self, instance):
        with closing(sqlite3.connect(self.path)) as db:
            return {row[0] for row in db.execute(
                "SELECT id FROM local_job_controls WHERE instance=? AND requested=1 AND outcome IS NULL",
                (instance,),
            )}

    def stop_call(self, instance, call_id):
        if not isinstance(call_id, str) or len(call_id) != 32:
            raise Problem("invalid_request", self._text("activity.invalid_call_id"))
        with self.tx() as db:
            # Keep completed acknowledgements briefly for concurrent native callers.
            db.execute("DELETE FROM local_job_controls WHERE finished<?",
                       (time.time() - 60,))
            changed = db.execute(
                "UPDATE local_job_controls SET requested=1 WHERE instance=? AND id=? AND outcome IS NULL",
                (instance, call_id),
            ).rowcount
            if not changed:
                raise Problem("not_found", self._text("activity.call_not_stoppable"))
        deadline = time.monotonic() + 8
        with closing(sqlite3.connect(self.path)) as db:
            while time.monotonic() < deadline:
                row = db.execute("SELECT outcome FROM local_job_controls WHERE instance=? AND id=?",
                                 (instance, call_id)).fetchone()
                if row is None or row[0] is not None:
                    if row and row[0] == "interrupted":
                        return {"id": call_id, "stopped": True, "status": "interrupted"}
                    raise Problem("already_finished", self._text("activity.job_already_finished"))
                time.sleep(.04)
        raise Problem("stop_pending", self._text("activity.stop_pending"))

    def finish_tool_call(self, instance, call_id, status, *, background=False):
        with self.tx() as db:
            row = db.execute(
                "SELECT project,action,summary FROM active_tool_calls WHERE instance=? AND id=?",
                (instance, call_id),
            ).fetchone()
            if row is not None:
                if background:
                    job = db.execute("SELECT approval_id,cid FROM local_job_controls WHERE instance=? AND id=?",
                                     (instance, call_id)).fetchone()
                    if job:
                        if job["approval_id"] and status == "interrupted":
                            # The earlier success receipt only returned a background job ID.
                            db.execute("UPDATE approvals SET status=?,result=NULL WHERE id=? AND status='succeeded'",
                                       (status, job["approval_id"]))
                        label = self._text(f"activity.status.{status}")
                        self.event(db, job["approval_id"], job["cid"], row["project"], row["action"],
                                   status, f"{row['action']} · {label}")
                db.execute("DELETE FROM active_tool_calls WHERE instance=? AND id=?", (instance, call_id))
                db.execute("DELETE FROM local_job_controls WHERE instance=? AND id=? AND requested=0",
                           (instance, call_id))
                db.execute("UPDATE local_job_controls SET outcome=?,finished=? WHERE instance=? AND id=?",
                           (status, time.time(), instance, call_id))
                db.execute(
                    "INSERT OR REPLACE INTO last_tool_calls"
                    "(instance,id,project,action,status,finished,summary) VALUES (?,?,?,?,?,?,?)",
                    (instance, call_id, row["project"], row["action"], status, time.time(), row["summary"]),
                )

    def dashboard(self, instance):
        with self.tx() as db:
            self.expire(db)
            last = db.execute("SELECT * FROM last_tool_calls WHERE instance=?", (instance,)).fetchone()
            return {
                "activeCalls": [
                    {
                        "id": row["id"], "action": row["action"], "projectId": row["project"],
                        "connectionId": row["cid"] or "",
                        "startedAt": stamp(row["started"]),
                        **({"summary": row["summary"]} if row["summary"] else {}),
                        **({"stoppable": True} if row["stoppable"] else {}),
                        **({"approvalId": row["approval_id"]} if row["approval_id"] else {}),
                    }
                    for row in db.execute(
                        "SELECT a.*, j.id IS NOT NULL AS stoppable, j.approval_id FROM active_tool_calls a "
                        "LEFT JOIN local_job_controls j USING(instance,id) WHERE a.instance=? ORDER BY a.started DESC,a.id",
                        (instance,),
                    )
                ],
                "lastToolCall": {
                    "id": last["id"], "action": last["action"], "projectId": last["project"],
                    "status": last["status"], "createdAt": stamp(last["finished"]),
                    **({"summary": last["summary"]} if last["summary"] else {}),
                } if last is not None else None,
                "connections": [
                    dict(r)
                    for r in db.execute(
                        "SELECT * FROM connections WHERE id IN (SELECT cid FROM current_links) ORDER BY label,id"
                    )
                ],
                "policies": [
                    {
                        "projectId": r["project"],
                        "policy": self._effective_policy(r["cid"], r["revision"], r["data"]),
                        "revision": r["revision"],
                    }
                    for r in db.execute(
                        "SELECT * FROM policies WHERE cid IN (SELECT cid FROM current_links)"
                    )
                ],
                "pendingCount": db.execute(
                    "SELECT count(*) FROM approvals WHERE status='pending'"
                ).fetchone()[0],
            }

    def approvals(self, cursor=None):
        bound = self.cursor_bound(cursor, directory=self.directory)
        items, size, last = [], 0, None
        with self.tx() as db:
            self.expire(db)
            rows = db.execute(
                """WITH recent AS (
                SELECT rowid AS seq,id,cid,project,action,targets,diff,impact,created,expires,status,
                       json_extract(snapshot,'$.displayImpact') AS display_impact,
                       json_extract(snapshot,'$.allowOptions') AS allow_options,
                       CASE WHEN action='run_command' THEN args END AS args FROM approvals
                ORDER BY (status IN ('pending','approved','running')) DESC,created DESC LIMIT 80)
                SELECT r.*,c.label FROM recent r JOIN connections c ON c.id=r.cid
                WHERE r.seq<? ORDER BY r.seq DESC""",
                (bound,),
            )
            for row in rows:
                item = self.item(row)
                size += len(json.dumps(item))
                if size > 800_000 and items:
                    return {"items": items, "nextCursor": last}
                items.append(item)
                last = str(row["seq"])
        return {"items": items, "nextCursor": None}

    @staticmethod
    def cursor_bound(cursor, *, directory=None):
        if cursor is not None and (
            not isinstance(cursor, str)
            or not cursor.isascii()
            or not cursor.isdigit()
            or len(cursor) > 18
        ):
            raise Problem("invalid_cursor", t("activity.invalid_cursor", directory=directory))
        return int(cursor) if cursor else 2**63 - 1

    def activity(self, cursor):
        bound = self.cursor_bound(cursor, directory=self.directory)
        with self.tx() as db:
            rows = db.execute(
                """SELECT a.*,c.label FROM activity a JOIN connections c ON c.id=a.cid
                WHERE seq<? ORDER BY seq DESC LIMIT 31""",
                (bound,),
            ).fetchall()
        return {
            "items": [
                {
                    "id": str(r["seq"]),
                    "approvalId": r["aid"],
                    "connectionId": r["cid"],
                    "source": r["label"],
                    "projectId": r["project"],
                    "action": r["action"],
                    "status": r["status"],
                    "createdAt": stamp(r["created"]),
                    "summary": r["summary"],
                    "log": r["log"],
                }
                for r in rows[:30]
            ],
            "nextCursor": str(rows[29]["seq"]) if len(rows) > 30 else None,
        }
