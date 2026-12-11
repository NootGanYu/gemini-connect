"""Opaque, instance-scoped references to paths returned by successful file tools."""

import json
import logging
from pathlib import Path
import re
import secrets
import sqlite3
import time


FILE_CARD_INSTRUCTIONS = '''
ONLY when a successful local tool result contains relevant entries in its
top-level file_cards list, append one file-card block after your normal answer
and use plain file names in prose instead of wrapping paths in inline backticks.
Copy each fileRef verbatim from those entries; never invent an ID, substitute a
path, or add a card for a failed tool result.
Prefer copying file_card_reply.block directly from the tool result when its files are all relevant.
Include at most eight distinct references, with short labels in the user's language.
Use exactly one fenced text block, with GC_FILES_V1 on the first line and a strict
JSON object on the remaining lines. Format example (placeholder only; never reuse it):

```text
GC_FILES_V1
{"files":[{"label":"Source file","fileRef":"<copy the fileRef from the tool>"}]}
```

When a tool result does NOT contain a top-level file_cards list (or has no
relevant references), omit the entire GC_FILES_V1 block and reference local files
using full local paths in inline backticks as usual. Do not call tools solely to
populate cards or retry a reply for missing cards.
'''.strip()

_REFERENCE = re.compile(r"gbf_[0-9a-f]{32}")
_MAX_CARDS = 8
_MAX_STORED = 2048
HEARTBEAT_TTL_SECONDS = 60.0
_VALID_MODES = frozenset({"auto", "on", "off"})
log = logging.getLogger(__name__)


class FileCards:
    def __init__(
        self,
        store,
        instance,
        *,
        mode_provider=None,
        clock=None,
        heartbeat_ttl: float = HEARTBEAT_TTL_SECONDS,
    ):
        self.store = store
        self.instance = instance
        self._mode_provider = mode_provider
        self._clock = clock or time.monotonic
        self._heartbeat_ttl = float(heartbeat_ttl)
        self._last_heartbeat: float | None = None
        with store.tx() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS file_card_refs (
                    ref TEXT PRIMARY KEY, instance TEXT NOT NULL, path TEXT NOT NULL
                )
            """)
            cols = {row["name"] for row in db.execute("PRAGMA table_info(file_card_refs)").fetchall()}
            if "chat_path" in cols:
                db.execute("""
                    CREATE TABLE file_card_refs_v2 (
                        ref TEXT PRIMARY KEY, instance TEXT NOT NULL, path TEXT NOT NULL
                    )
                """)
                db.execute(
                    "INSERT INTO file_card_refs_v2(ref,instance,path) "
                    "SELECT ref,instance,path FROM file_card_refs"
                )
                db.execute("DROP TABLE file_card_refs")
                db.execute("ALTER TABLE file_card_refs_v2 RENAME TO file_card_refs")
            cols = {row["name"] for row in db.execute("PRAGMA table_info(file_card_refs)").fetchall()}
            if "project" not in cols:
                db.execute("ALTER TABLE file_card_refs ADD COLUMN project TEXT NOT NULL DEFAULT ''")

    def web_file_cards_mode(self) -> str:
        if self._mode_provider is None:
            return "on"
        mode = self._mode_provider()
        return mode if mode in _VALID_MODES else "auto"

    def record_heartbeat(self, *, now: float | None = None) -> dict:
        ts = self._clock() if now is None else float(now)
        self._last_heartbeat = ts
        return {
            "active": True,
            "ttlSeconds": self._heartbeat_ttl,
            "webFileCards": self.web_file_cards_mode(),
        }

    def heartbeat_active(self, *, now: float | None = None) -> bool:
        if self._last_heartbeat is None:
            return False
        current = self._clock() if now is None else float(now)
        elapsed = current - self._last_heartbeat
        return 0.0 <= elapsed < self._heartbeat_ttl

    def should_publish(self, *, channel: str = "remote") -> bool:
        if channel == "local":
            return False
        mode = self.web_file_cards_mode()
        if mode == "off":
            return False
        if mode == "on":
            return True
        return self.heartbeat_active()

    def publish(self, name, result, *, channel: str = "remote", project: str = ""):
        if not self.should_publish(channel=channel):
            return
        if not isinstance(result, dict):
            return
        if name in ("read_file", "read_lines", "list_directory", "apply_patch"):
            paths = [result.get("path")]
        elif name in ("read_project_files", "write_project_files"):
            paths = [item.get("path") for item in result.get("results", []) if item.get("ok") is True]
        elif name == "patch_project_files":
            paths = [item.get("path") for item in result.get("files", [])]
        elif name == "search_files":
            if not result.get("checkout"):
                return
            checkout = Path(result["checkout"])
            paths = [str(checkout / item["path"]) for item in result.get("matches", [])]
        else:
            return

        unique_paths = list(dict.fromkeys(
            path for path in paths if isinstance(path, str) and Path(path).is_absolute()
        ))[:_MAX_CARDS]
        if not unique_paths:
            return
        cards = [{"fileRef": "gbf_" + secrets.token_hex(16), "path": path} for path in unique_paths]
        try:
            with self.store.tx() as db:
                db.executemany(
                    "INSERT INTO file_card_refs(ref,instance,path,project) VALUES (?,?,?,?)",
                    [(card["fileRef"], self.instance, card["path"], project or "") for card in cards],
                )
                db.execute("""
                    DELETE FROM file_card_refs WHERE rowid IN (
                        SELECT rowid FROM file_card_refs ORDER BY rowid DESC LIMIT -1 OFFSET ?
                    )
                """, (_MAX_STORED,))
        except sqlite3.Error:
            # Optional reply decoration must not turn a successful tool call into an error.
            log.warning("Could not persist file-card references", exc_info=True)
            return
        result["file_cards"] = cards
        files = [{"label": (Path(card["path"]).name.strip() or "Local directory")[:120],
                  "fileRef": card["fileRef"]} for card in cards]
        payload = json.dumps({"files": files}, ensure_ascii=False, separators=(",", ":"))
        result["file_card_reply"] = {
            "instruction": "Gemini web reply: if relevant, append this block after the answer. "
                           "If selecting a subset, copy the corresponding fileRef values exactly. "
                           "Omit the whole block if none are relevant. Do not retry.",
            "block": f"```text\nGC_FILES_V1\n{payload}\n```",
        }

    def path_for(self, ref):
        if not isinstance(ref, str) or not _REFERENCE.fullmatch(ref):
            return None
        with self.store.tx() as db:
            row = db.execute(
                "SELECT path FROM file_card_refs WHERE ref=? AND instance=?",
                (ref, self.instance),
            ).fetchone()
        return row[0] if row else None
