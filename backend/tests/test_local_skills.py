"""Exercise the owner and model boundaries against the same isolated service."""
import asyncio
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from gemini_connect import connector_store, native_host, skill_library
from gemini_connect.control_store import Store
from gemini_connect.owner_auth import ensure_secret_url_token
from gemini_connect.service import build_app
from gemini_connect.settings import write_json


def make_skill(base, name="audit", description="Review code", extra=""):
    folder = base / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: >-\n  {description}\n{extra}---\n# Private instructions\n", encoding="utf-8"
    )
    return folder


def needs_symlinks(test):
    """Probe the test home itself so a missing OS privilege skips before the async lifespan starts."""
    async def run(self):
        probe = self.home / ".symlink-probe"
        try:
            (probe / "target").mkdir(parents=True)
            (probe / "link").symlink_to(probe / "target", target_is_directory=True)
            (probe / "file.txt").write_text("probe", encoding="utf-8")
            (probe / "file-link.txt").symlink_to(probe / "file.txt")
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"filesystem does not allow symlinks: {exc}")
        finally:
            shutil.rmtree(probe, ignore_errors=True)
        return await test(self)
    return run


def with_service(test):
    async def run(self):
        async with self.app.router.lifespan_context(self.app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.app), base_url=self.origin,
                headers={"accept": "application/json, text/event-stream"},
            ) as self.client:
                await test(self)
    return run


class LocalSkillsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home), "USERPROFILE": str(self.home)}))
        self.state = self.home / "state"
        self.state.mkdir()
        self.project = self.home / "app"
        self.project.mkdir()
        self.user = self.home / ".agents" / "skills"
        self.folder = make_skill(self.user)
        self.local = self.project / ".agents" / "skills"
        make_skill(self.local, "debug")
        write_json(self.state / "projects.json", {"default": "app", "projects": {
            "app": {"root": str(self.project), "instructions": [], "tasks": {}},
        }})
        self.origin = "https://local.example.com"
        self.shared = ensure_secret_url_token(self.state)
        self.token = connector_store.ensure_project_token(self.state, "app")
        self.cid = connector_store.project_connection_id("app")
        self.enterContext(patch("gemini_connect.native_host.health", return_value=(self.origin, {})))
        self.app = build_app(self.state, 48123, self.origin, nonce="test", plugins=[], auth_mode="secret-url")
        for cid in (self.cid, "remote-secret"):
            self.owner("policy.applyPreset", connectionId=cid, preset="readonly", revision=0)

    def owner(self, op="skills.get", *, reject=False, **fields):
        reply = native_host.dispatch({"v": 1, "op": op, "projectId": "app", "connectionId": self.cid, **fields},
                                     directory=self.state)
        self.assertEqual(reply["ok"], not reject, reply.get("error"))
        return reply.get("data", reply.get("error"))

    def change(self, change, *, previous=None, reject=False):
        previous = previous or self.owner()
        return self.owner("skills.update", revision=previous["revision"], change=change, reject=reject)

    def item(self, name="audit"):
        return next(i for i in self.owner()["items"] if i["name"] == name)

    def enable(self, name="audit"):
        item = self.item(name)
        change = {"action": "enable", "id": item["id"]}
        if item["linked"]:
            change["confirmTarget"] = item["target"]
        return self.change(change)

    async def call(self, tool, *, reject=False, token=None, **args):
        resp = await self.client.post("/mcp/" + (token or self.token), json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args},
        })
        self.assertEqual(resp.status_code, 200)
        result = resp.json()["result"]
        self.assertEqual(result["isError"], reject, result["content"][0]["text"][:150])
        if reject:
            return result["content"][0]["text"]
        return result.get("structuredContent") or json.loads(result["content"][0]["text"])

    @with_service
    async def test_discovery_requires_owner_opt_in_and_preserves_project_boundary(self):
        catalog = self.owner()
        self.assertEqual({i["name"] for i in catalog["items"]}, {"audit", "debug"})
        self.assertFalse(catalog["autoMatch"])
        self.assertFalse(any(i["enabled"] for i in catalog["items"]))
        self.assertNotIn("Private instructions", str(catalog))
        self.assertEqual((await self.call("list_skills"))["skills"], [])
        await self.call("read_skill", name="audit", reject=True)
        self.enable()
        summary = await self.call("list_skills")
        self.assertEqual([i["name"] for i in summary["skills"]], ["audit"])
        self.assertNotIn(str(self.home), str(summary))
        self.assertNotIn("Private instructions", str(summary))
        self.assertIn("Private instructions", (await self.call("read_skill", name="audit"))["content"])
        self.assertNotIn("skills", await self.call("file_access_scope"))
        self.assertEqual((await self.call("list_skills", token=self.shared))["skills"], [])
        await self.call("read_skill", token=self.shared, name="audit", reject=True)
        await self.call("read_skill", project="other", name="audit", reject=True)
        await self.call("read_file", path=str(self.folder / "SKILL.md"), reject=True)
        self.change({"action": "disable", "id": self.item()["id"]})
        await self.call("read_skill", name="audit", reject=True)

    @with_service
    async def test_only_auto_matching_summaries_in_scope_and_current_resources(self):
        make_skill(self.local, "manual", extra="disable-model-invocation: true\n")
        self.enable("manual")
        self.enable()
        self.change({"action": "autoMatch", "value": True})
        scope = await self.call("file_access_scope")
        self.assertEqual([s["name"] for s in scope["skills"]], ["audit"])
        self.assertNotIn("Private instructions", str(scope))
        self.assertNotIn("skills", await self.call("file_access_scope", token=self.shared))
        self.assertEqual(len(self.owner("skills.enabled")["skills"]), 2)
        self.assertNotIn(str(self.home), str(self.owner("skills.enabled")))
        resource = self.folder / "references" / "how.md"
        resource.parent.mkdir()
        resource.write_text("first", encoding="utf-8")
        async def read(path, **kwargs):
            return await self.call("read_skill_resource", name="audit", path=path, **kwargs)
        self.assertEqual((await read("references/how.md"))["content"], "first")
        resource.write_text("second", encoding="utf-8")
        self.assertEqual((await read("references/how.md"))["content"], "second")
        for bad in ("../SKILL.md", "references/../SKILL.md", str(resource), "references/.env",
                    "references/../../other.md", "references\\how.md", "C:/x", "bad", "references/.git/id.md"):
            await read(bad, reject=True)
        self.change({"action": "autoMatch", "value": False})
        self.assertNotIn("skills", await self.call("file_access_scope"))
        self.assertIn("content", await self.call("read_skill", name="manual"))

    @with_service
    async def test_custom_source_removal_and_stale_changes(self):
        custom = self.home / "other"
        make_skill(custom, "lint")
        before = self.owner()
        self.change({"action": "add", "path": str(custom)})
        self.change({"action": "add", "path": str(custom)}, reject=True)
        self.change({"action": "add", "path": str(self.home)}, reject=True)
        self.change({"action": "add", "path": str(self.state)}, reject=True)
        self.change({"action": "add", "path": "."}, reject=True)
        self.enable("lint")
        self.assertIn("content", await self.call("read_skill", name="lint"))
        self.change({"action": "autoMatch", "value": True}, previous=before, reject=True)
        self.change({"action": "remove", "path": str(custom)})
        await self.call("read_skill", name="lint", reject=True)
        self.change({"action": "add", "path": str(custom)})
        self.assertFalse(self.item("lint")["enabled"])
        self.owner(projectId="unrelated", reject=True)
        self.owner(connectionId="remote-secret:another", reject=True)
        self.owner("skills.update", revision="", change={"action": "disable"}, extra=1, reject=True)

    @with_service
    async def test_skill_approval_obeys_read_policy_and_cannot_outlive_revocation(self):
        self.enable()
        store = Store(self.state / "control.sqlite3")

        def set_read(mode):
            with store.tx() as db:
                revision, policy = store.policy(db, self.cid, "app")
            store.save("app", dict(policy, read=mode), revision, store.catalog(self.origin)["projects"],
                       set(), commands=True)

        set_read("deny")
        await self.call("list_skills", reject=True)
        await self.call("read_skill", name="audit", reject=True)
        self.assertEqual(self.owner("skills.enabled")["skills"], [])
        set_read("ask")
        aid = (await self.call("read_skill", name="audit"))["id"]
        with store.tx() as db:
            snapshot = db.execute("SELECT snapshot FROM approvals WHERE id=?", (aid,)).fetchone()[0]
        self.assertIn("audit", json.loads(snapshot)["displayImpact"])
        store.decide(aid, "allow_once", instance=self.origin)
        for _ in range(60):
            reply = await self.call("approval_status", id=aid)
            if reply["status"] == "succeeded":
                break
            await asyncio.sleep(.05)
        self.assertIn("Private instructions", str(reply))
        pending = (await self.call("read_skill", name="audit"))["id"]
        self.change({"action": "disable", "id": self.item()["id"]})
        self.assertNotIn("result", await self.call("approval_status", id=aid))
        self.assertEqual((await self.call("approval_status", id=pending))["status"], "stale")

    @with_service
    async def test_malformed_manifests_conflicts_and_live_changes(self):
        for name, header in [("bad", "description: ["), ("alias", "a: &v test\ndescription: *v"),
                             ("invalid", 'description: "\\uD800"')]:
            path = make_skill(self.local, name)
            (path / "SKILL.md").write_text(f"---\nname: {name}\n{header}\n---\n", encoding="utf-8")
        self.assertEqual(self.owner()["skipped"], 3)
        self.enable()
        make_skill(self.local, "audit")
        other = next(i for i in self.owner()["items"] if i["name"] == "audit" and not i["enabled"])
        self.assertEqual(self.change({"action": "enable", "id": other["id"]}, reject=True)["code"], "duplicate")
        manifest = self.folder / "SKILL.md"
        manifest.write_text(manifest.read_text(encoding="utf-8") + "new version", encoding="utf-8")
        self.assertIn("new version", (await self.call("read_skill", name="audit"))["content"])
        manifest.write_bytes(b"x" * (skill_library.MAX_DOCUMENT + 1))
        await self.call("read_skill", name="audit", reject=True)

    @needs_symlinks
    @with_service
    async def test_external_link_target_is_pinned_and_nested_links_are_rejected(self):
        first = make_skill(self.home / "custom1", "linked")
        second = make_skill(self.home / "custom2", "linked")
        link = self.user / "linked"
        link.symlink_to(first, target_is_directory=True)
        item = self.item("linked")
        self.assertTrue(item["linked"])
        self.change({"action": "enable", "id": item["id"]}, reject=True)
        self.enable("linked")
        self.assertIn("content", await self.call("read_skill", name="linked"))
        (first / "references").symlink_to(second, target_is_directory=True)
        await self.call("read_skill_resource", name="linked", path="references/SKILL.md", reject=True)
        (first / "assets").mkdir()
        (first / "assets" / "secret.md").symlink_to(second / "SKILL.md")
        await self.call("read_skill_resource", name="linked", path="assets/secret.md", reject=True)
        link.unlink()
        link.symlink_to(second, target_is_directory=True)
        self.assertFalse(self.item("linked")["enabled"])
        self.assertEqual(self.owner()["stale"][0]["id"], item["id"])
        with patch.object(skill_library, "_read_text", wraps=skill_library._read_text) as opened:
            await self.call("read_skill", name="linked", reject=True)
            opened.assert_not_called()
        self.change({"action": "enable", "id": item["id"], "confirmTarget": item["target"]}, reject=True)
        self.change({"action": "disable", "id": item["id"]})
        self.enable("linked")
        self.assertIn("content", await self.call("read_skill", name="linked"))
