"""Local global owner-notes mailbox (no per-chat session routing or reply callbacks)."""

import time
import uuid
from datetime import datetime, timezone

NOTE_TTL = 30 * 60


class Problem(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def stamp(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat(timespec="milliseconds")


class NoteRouting:
    def migrate_notes(self, db):
        columns = {r["name"] for r in db.execute("PRAGMA table_info(owner_notes)")}
        if "sender" not in columns:
            db.execute("ALTER TABLE owner_notes ADD COLUMN sender TEXT NOT NULL DEFAULT 'owner'")
        if "instance" not in columns:
            db.execute("ALTER TABLE owner_notes ADD COLUMN instance TEXT NOT NULL DEFAULT ''")
            # Open-source installs previously used a private database per service.
            db.execute("UPDATE owner_notes SET instance=coalesce((SELECT min(instance) FROM catalogs "
                       "HAVING count(*)=1), ?)", (self.note_instance or "",))
        if "scope" not in columns:
            db.execute("ALTER TABLE owner_notes ADD COLUMN scope TEXT NOT NULL DEFAULT 'unassigned'")
            db.execute("UPDATE owner_notes SET status='unassigned' WHERE status='queued'")
        if "kind" not in columns:
            db.execute("ALTER TABLE owner_notes ADD COLUMN kind TEXT NOT NULL DEFAULT ''")
        db.execute("""CREATE TABLE IF NOT EXISTS note_deliveries(
            note_id TEXT NOT NULL, cid TEXT NOT NULL, recipient TEXT NOT NULL,
            PRIMARY KEY(note_id,cid,recipient))""")
        db.execute("CREATE INDEX IF NOT EXISTS owner_note_route ON owner_notes(instance,scope,created_at)")

    def _note(self, row):
        return {
            "id": row["id"], "cid": row["cid"], "text": row["text"], "mode": row["mode"],
            "from": row["sender"], "status": row["status"], "createdAt": stamp(row["created_at"]),
            "deliveredAt": stamp(row["delivered_at"]) if row["delivered_at"] is not None else None,
            "deliveredTool": row["delivered_tool"],
        }

    def _insert_note(self, db, text, cid, mode, sender, *, kind=""):
        if not isinstance(text, str) or not text.strip() or not isinstance(cid, str) or not cid.strip():
            raise Problem("invalid_request", self._text("note.text_and_connection_required"))
        if mode not in ("note", "steer"):
            raise Problem("invalid_request", self._text("note.invalid_mode"))
        if not isinstance(sender, str) or not sender.strip() or len(sender) > 64 or not sender.isprintable():
            raise Problem("invalid_request", self._text("note.invalid_sender"))
        if self.note_instance is None:
            raise Problem("unavailable", self._text("note.mailbox_unavailable"))
        return db.execute(
            """INSERT INTO owner_notes(id,instance,cid,text,mode,sender,scope,status,created_at,kind)
               VALUES (?,?,?,?,?,?,?,?,?,?) RETURNING *""",
            (uuid.uuid4().hex[:16], self.note_instance, cid, text, mode, sender.strip(),
             "global", "queued", time.time(), kind),
        ).fetchone()

    def enqueue_default_workspace_note(self, db, text, *, sender="owner"):
        if self.note_instance is None:
            return None
        db.execute(
            """UPDATE owner_notes SET status='cancelled'
               WHERE instance=? AND kind='default_workspace_changed' AND status IN ('queued','delivered')""",
            (self.note_instance,),
        )
        row = self._insert_note(db, text, "*", "note", sender, kind="default_workspace_changed")
        return self._note(row)

    def enqueue_note(self, text, *, cid="*", mode="note", sender="owner"):
        with self.tx() as db:
            row = self._insert_note(db, text, cid, mode, sender)
            return self._note(row)

    def cancel_note(self, note_id):
        with self.tx() as db:
            row = db.execute(
                """UPDATE owner_notes SET status='cancelled' WHERE id=? AND instance=?
                   AND (status IN ('queued','unassigned') OR (scope='global' AND status='delivered'))
                   RETURNING *""", (note_id, self.note_instance),
            ).fetchone()
            return self._note(row) if row else None

    def list_notes(self, limit=10):
        with self.tx() as db:
            db.execute("UPDATE owner_notes SET status='expired' WHERE instance=? AND status='queued' AND created_at<?",
                       (self.note_instance, time.time() - NOTE_TTL))
            rows = db.execute("SELECT * FROM owner_notes WHERE instance=? ORDER BY created_at DESC,rowid DESC LIMIT ?",
                              (self.note_instance, limit))
            return [self._note(row) for row in rows]

    def _eligible_notes(self, db, cid, now, *, steer_only=False):
        query = """SELECT n.* FROM owner_notes n WHERE n.instance=? AND n.cid IN ('*',?)
            AND n.created_at>=? AND n.scope='global' AND n.status IN ('queued','delivered')
            AND (n.kind != 'default_workspace_changed' OR (? != 'local-cli' AND ? NOT LIKE 'remote-secret:%'))
            AND NOT EXISTS (
                SELECT 1 FROM note_deliveries d WHERE d.note_id=n.id AND d.cid=? AND d.recipient=''
            )"""
        query += " AND n.mode='steer' LIMIT 1" if steer_only else " ORDER BY n.created_at,n.rowid"
        return db.execute(query, (self.note_instance, cid, now - NOTE_TTL, cid, cid, cid))

    def pending_steer(self, db, cid, now):
        return self._eligible_notes(db, cid, now, steer_only=True).fetchone() is not None

    def claim_notes(self, db, cid, tool_name, now):
        rows = self._eligible_notes(db, cid, now).fetchall()
        db.executemany("INSERT INTO note_deliveries(note_id,cid,recipient) VALUES (?,?,?)",
                       ((r["id"], cid, "") for r in rows))
        db.executemany("UPDATE owner_notes SET status='delivered',delivered_at=?,delivered_tool=? WHERE id=?",
                       ((now, tool_name, r["id"]) for r in rows))
        return [{"id": r["id"], "mode": r["mode"], "text": r["text"], "from": r["sender"],
                 "createdAt": stamp(r["created_at"])} for r in rows]

    def claim_pending_notes(self, cid, tool_name):
        with self.tx() as db:
            return self.claim_notes(db, cid, tool_name, time.time())
