"""Owner-only Skill discovery and narrowly scoped reads for the model.

The model never supplies a root. A grant pins one directory by identity, its
resolved destination, and the name in its manifest. No workspace is registered.
"""
from contextlib import ExitStack
from functools import cached_property
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat

import yaml

from .connector_store import project_for_connection_id
from .files import build_path_guard
from .i18n import t
from .note_routing import Problem
from .platform_files import open_read, pin_parents, validate_windows_path

MAX_DOCUMENT = 256 * 1024
MAX_SKILLS = 256
RESOURCE_DIRS = {"references", "assets", "scripts", "templates", "examples", "resources"}
TEXT_TYPES = {".md", ".txt", ".rst", ".csv", ".json", ".jsonl", ".yaml", ".yml", ".toml",
              ".html", ".css", ".js", ".mjs", ".ts", ".xml", ".svg", ".py", ".sh", ".ps1", ".sql"}
SKILL_TOOLS = frozenset({"list_skills", "read_skill", "read_skill_resource"})
INVALID = (OSError, ValueError, RuntimeError, yaml.YAMLError, OverflowError)


def _read_text(folder, parts, identity):
    """Open each component without following links, including swapped parents."""
    path = folder.joinpath(*parts)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with ExitStack() as stack:
        if os.name == "nt":
            stack.enter_context(pin_parents(path))
            directory = folder.stat()
            fd = open_read(path)
        else:
            parent = None
            for part in folder.parts:
                parent = os.open(part, flags | os.O_DIRECTORY, dir_fd=parent)
                stack.callback(os.close, parent)
            directory = os.fstat(parent)
            for part in parts[:-1]:
                parent = os.open(part, flags | os.O_DIRECTORY, dir_fd=parent)
                stack.callback(os.close, parent)
            fd = os.open(parts[-1], flags, dir_fd=parent)
        stack.callback(os.close, fd)
        info = os.fstat(fd)
        if ((directory.st_dev, directory.st_ino) != identity or not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1 or info.st_size > MAX_DOCUMENT):
            raise ValueError("Invalid Skill file")
        with os.fdopen(fd, "rb", closefd=False) as file:
            content = file.read(MAX_DOCUMENT + 1)
    if len(content) > MAX_DOCUMENT or b"\x00" in content:
        raise ValueError("Invalid Skill text")
    return content.decode("utf-8-sig")


def _metadata(content):
    header = re.match(r"\A---[ \t]*\r?\n(.*?)^---[ \t]*\r?$", content[:16384], re.M | re.S)
    if not header:
        raise ValueError("Missing front matter")
    raw = header.group(1)
    # Reject aliases before constructing even safe YAML types (merge expansion).
    if any(isinstance(tok, yaml.tokens.AliasToken) for tok in yaml.scan(raw)):
        raise ValueError("Aliases are unsupported")
    meta = yaml.safe_load(raw)
    if not isinstance(meta, dict):
        raise ValueError("Missing Skill metadata")
    name, description = meta.get("name"), meta.get("description")
    if (not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", name)
            or not isinstance(description, str) or not description.strip()):
        raise ValueError("Invalid Skill metadata")
    description = " ".join(description.split())[:1024]
    description.encode("utf-8")  # YAML escape sequences may include unpaired surrogates.
    return {"name": name, "description": description,
            "manualOnly": meta.get("disable-model-invocation", False) is not False}


def _checked_dir(path, guard):
    if not path.is_absolute() or not str(path).isprintable():
        raise ValueError("Invalid directory")
    if os.name == "nt":
        validate_windows_path(path)
    resolved = guard(str(path.resolve(strict=True)))
    if (not resolved.is_dir() or resolved == Path(resolved.anchor)
            or Path.home().resolve().is_relative_to(resolved) or not str(resolved).isprintable()):
        raise ValueError("Invalid Skill directory")
    return resolved


def _entry(path, guard, *, expected=None):
    folder = _checked_dir(path, guard)
    info = folder.stat()
    identity = (info.st_dev, info.st_ino)

    def identifier(name):
        key = json.dumps([str(path), str(folder), identity, name])
        return hashlib.sha256(key.encode()).hexdigest()

    if expected and identifier(expected[0]) != expected[1]:
        raise ValueError("Skill directory changed")
    content = _read_text(folder, ["SKILL.md"], identity)
    meta = _metadata(content)
    if expected and meta["name"] != expected[0]:
        raise ValueError("Skill name changed")
    return dict(meta, id=identifier(meta["name"]), target=str(folder),
                linked=path != folder, folder=path.name, source=str(path.parent)), content, identity


def _summary(item):
    return {key: item[key] for key in ("name", "description", "manualOnly")}


class SkillLibrary:
    def __init__(self, store, cid, project, root):
        self.store, self.cid, self.project, self.root = store, cid, project, str(root)
        with store.tx() as db:
            self.revision, self.settings = self._settings(db)

    @cached_property
    def guard(self):
        return build_path_guard(None, self.store.directory)[0]

    def _settings(self, db):
        row = db.execute("SELECT revision,data FROM skill_settings WHERE cid=? AND project=? AND root=?",
                         (self.cid, self.project, self.root)).fetchone()
        if row:
            return row["revision"], json.loads(row["data"])
        return "", {"autoMatch": False, "custom": [], "grants": {}}

    def _error(self, key):
        return Problem(key, t("skills." + key, directory=self.store.directory))

    def _check_revision(self):
        with self.store.tx() as db:
            if self._settings(db)[0] != self.revision:
                raise self._error("changed")

    def _sources(self):
        yield "user", Path.home() / ".agents" / "skills"
        yield "project", Path(self.root) / ".agents" / "skills"
        for path in self.settings["custom"]:
            yield "custom", Path(path)

    def catalog(self):
        sources, items = [], []
        skipped = 0
        remaining = 800_000  # Leave room for sources and stale grants in the 1 MiB native reply.
        seen = set()
        grants = self.settings["grants"]
        for kind, path in self._sources():
            source = {"kind": kind, "path": str(path), "available": False}
            sources.append(source)
            try:
                folder = _checked_dir(path, self.guard)
                source["available"] = True
                if folder in seen:
                    continue
                seen.add(folder)
                with os.scandir(folder) as entries:
                    for index, child in enumerate(entries):
                        if index >= 1024 or len(items) >= MAX_SKILLS:
                            skipped += 1
                            break
                        if child.name.startswith("."):
                            continue
                        try:
                            item, _, _ = _entry(path / child.name, self.guard)
                        except (FileNotFoundError, NotADirectoryError):
                            continue
                        except INVALID:
                            skipped += 1
                            continue
                        grant = grants.get(item["name"])
                        item["enabled"] = bool(grant and grant["id"] == item["id"])
                        size = len(json.dumps(item, ensure_ascii=False).encode()) + 2
                        if size > remaining:
                            skipped += 1
                            continue
                        remaining -= size
                        items.append(item)
            except INVALID:
                continue
        active = {i["id"] for i in items if i["enabled"]}
        stale = [{"name": name, "id": g["id"]} for name, g in grants.items() if g["id"] not in active]
        return {"revision": self.revision, "autoMatch": self.settings["autoMatch"], "sources": sources,
                "items": sorted(items, key=lambda item: item["name"]), "stale": stale, "skipped": skipped}

    def update(self, request, instance):
        if request["revision"] != self.revision:
            raise self._error("changed")
        change = request["change"]
        if not isinstance(change, dict):
            raise self._error("invalid")
        grants = self.settings["grants"]
        was_automatic = self.settings["autoMatch"]
        action = change.get("action")
        if action == "enable" and not change.keys() - {"action", "id", "confirmTarget"}:
            item = next((i for i in self.catalog()["items"] if i["id"] == change.get("id")), None)
            if not item or (item["linked"] and change.get("confirmTarget") != item["target"]):
                raise self._error("changed")
            name = item["name"]
            if name in grants and grants[name]["id"] != item["id"]:
                raise self._error("duplicate")
            grants[name] = {"id": item["id"], "path": str(Path(item["source"]) / item["folder"])}
        elif action == "disable" and set(change) == {"action", "id"}:
            name = next((n for n, g in grants.items() if g["id"] == change["id"]), None)
            if not name:
                raise self._error("changed")
            del grants[name]
        elif action == "autoMatch" and set(change) == {"action", "value"} and type(change["value"]) is bool:
            self.settings["autoMatch"] = change["value"]
        elif action in ("add", "remove") and set(change) == {"action", "path"}:
            value = change["path"]
            if not isinstance(value, str) or not value.strip() or len(value) > 1024:
                raise self._error("invalid")
            custom = self.settings["custom"]
            if action == "add":
                try:
                    folder = _checked_dir(Path(value.strip()).expanduser(), self.guard)
                    duplicate = any(p.resolve() == folder for _, p in self._sources())
                except INVALID:
                    raise self._error("invalid") from None
                if len(custom) >= 16 or duplicate:
                    raise self._error("invalid")
                custom.append(str(folder))
            elif value in custom:
                custom.remove(value)
                self.settings["grants"] = {n: g for n, g in grants.items()
                                           if Path(g["path"]).parent != Path(value)}
            else:
                raise self._error("invalid")
        else:
            raise self._error("invalid")
        with self.store.tx() as db:
            if self._settings(db)[0] != self.revision:
                raise self._error("changed")
            _validate_scope(db, instance, self.cid, self.project, self.root)
            self.revision = secrets.token_hex(16)
            self.store.invalidate_skill_approvals(db, self.project, self.cid,
                                                  include_scope=was_automatic or self.settings["autoMatch"])
            db.execute("INSERT OR REPLACE INTO skill_settings(cid,project,root,revision,data) VALUES (?,?,?,?,?)",
                       (self.cid, self.project, self.root, self.revision, json.dumps(self.settings)))
            self.store.event(db, None, self.cid, self.project, "skills.update", "succeeded", action)
        return self.catalog()

    def _granted(self, name):
        grant = self.settings["grants"].get(name)
        if grant:
            try:
                return _entry(Path(grant["path"]), self.guard, expected=(name, grant["id"]))
            except INVALID:
                pass
        raise self._error("unavailable")

    def list_enabled(self, *, automatic=False):
        skills = []
        for name in sorted(self.settings["grants"]):
            try:
                item, _, _ = self._granted(name)
            except Problem:
                continue
            if not automatic or not item["manualOnly"]:
                skills.append(_summary(item))
        self._check_revision()
        return {"skills": skills, "autoMatch": self.settings["autoMatch"]}

    def read(self, name):
        item, content, _ = self._granted(name)
        self._check_revision()
        return {**_summary(item), "content": content}

    def resource(self, name, path):
        parts = path.split("/")
        if (len(path) > 1024 or not 2 <= len(parts) <= 16 or parts[0] not in RESOURCE_DIRS
                or any(not p or p.startswith(".") or not p.isprintable() or "\\" in p or ":" in p for p in parts)
                or Path(parts[-1]).suffix.lower() not in TEXT_TYPES):
            raise self._error("unavailable")
        item, _, identity = self._granted(name)
        try:
            content = _read_text(Path(item["target"]), parts, identity)
        except INVALID:
            raise self._error("unavailable") from None
        self._check_revision()
        return {"name": name, "path": path, "content": content}


def _validate_scope(db, instance, cid, project, root):
    row = db.execute("""SELECT data FROM catalogs JOIN current_links USING(instance)
                        WHERE instance=? AND cid=?""", (instance, cid)).fetchone()
    if (not row or project_for_connection_id(cid) not in (None, project)
            or json.loads(row["data"])["projects"].get(project, {}).get("root") != root):
        raise ValueError("Inactive Skill scope")


def skill_control(store, instance, request):
    cid, project = request["connectionId"], request["projectId"]
    if not isinstance(cid, str) or not isinstance(project, str):
        raise ValueError("Invalid scope")
    catalog = store.catalog(instance)
    root = catalog["projects"][project]["root"]
    with store.tx() as db:
        _validate_scope(db, instance, cid, project, root)
        if request["op"] == "skills.enabled" and store.policy(db, cid, project)[1].get("read", "deny") == "deny":
            return {"skills": [], "autoMatch": False, "readDenied": True}
    library = SkillLibrary(store, cid, project, root)
    if request["op"] == "skills.update":
        return library.update(request, instance)
    if request["op"] == "skills.enabled":
        return library.list_enabled()
    return library.catalog()
