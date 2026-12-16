"""Tests for per-connection soft turn-budget warning in Permissions.call (Seam 2B)."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import jsonschema

from gemini_connect import project_edit
from gemini_connect.control_store import KEYS
from gemini_connect.file_cards import FileCards
from gemini_connect.permission_engine import Permissions, ProtectedMCP
from gemini_connect.plugins import PluginContext
from gemini_connect.project_registry import Projects
from gemini_connect.project_tree import add_search


class _MultiOwner:
    issuer = "https://budget.example.invalid"

    def connections(self):
        return {"cid-a": "Conn A", "cid-b": "Conn B"}


class TurnBudgetTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.checkout = root / "demo"
        self.checkout.mkdir()
        (self.checkout / "hello.txt").write_text("world\n", encoding="utf-8")
        state = root / "state"
        state.mkdir()
        config = state / "projects.json"
        config.write_text(
            json.dumps({"default": "demo", "projects": {"demo": {"root": str(self.checkout), "tasks": {}, "instructions": []}}}),
            encoding="utf-8",
        )
        self.projects = Projects(config, root, state)
        self.mcp = ProtectedMCP("Turn budget fixture")
        add_search(self.mcp, self.projects)
        project_edit.add_edit_tools(self.mcp, self.projects)
        self.now = 1000.0
        auth = _MultiOwner()
        self.engine = Permissions(
            self.mcp,
            self.projects,
            auth,
            state / "control.sqlite3",
            PluginContext(self.mcp, self.projects, state, auth),
            clock=lambda: self.now,
        )
        self.engine.file_cards = FileCards(self.engine.store, self.engine.instance)
        for cid in ("cid-a", "cid-b"):
            policy = dict.fromkeys(KEYS, "deny")
            policy.update(connectionId=cid, read="allow", write="allow", tasks={}, plugins={})
            self.engine.store.save("demo", policy, 0, self.projects.config["projects"], set())

    async def test_soft_warning_at_30_and_36_with_schema_notes_file_cards_and_isolation(self):
        tools = {t.name: t for t in await self.mcp.list_tools()}
        patch_schema = tools["patch_project_files"].outputSchema
        self.assertIsNotNone(patch_schema)

        def payload(res):
            return res.structuredContent if res.structuredContent is not None else json.loads(res.content[0].text)

        # 29 calls: no budget notice yet
        for _ in range(29):
            res = await self.engine.call("cid-a", "read_lines", {"path": "hello.txt"})
            data = payload(res)
            self.assertNotIn("_turn_budget_notice", data)
            self.now += 1.0

        # 30th call: triggers soft warning while preserving file_cards, _owner_messages, and outputSchema
        self.engine.store.enqueue_note("保持节奏", cid="cid-a")
        res30 = await self.engine.call("cid-a", "read_lines", {"path": "hello.txt"})
        data30 = payload(res30)
        self.assertIn("_turn_budget_notice", data30)
        self.assertIn("30", data30["_turn_budget_notice"])
        self.assertIn("继续", data30["_turn_budget_notice"])
        self.assertIn("_owner_messages", data30)
        self.assertIn("file_cards", data30)

        # Conn B is completely isolated (only 3 calls, no notice)
        for _ in range(3):
            res_b = await self.engine.call("cid-b", "read_lines", {"path": "hello.txt"})
            self.assertNotIn("_turn_budget_notice", payload(res_b))

        # Calls 31..35 stay quiet (low-noise); 36th call emits follow-up warning on structured tool
        for step in range(31, 36):
            self.now += 1.0
            res = await self.engine.call("cid-a", "read_lines", {"path": "hello.txt"})
            self.assertNotIn("_turn_budget_notice", payload(res), f"unexpected at {step}")

        self.now += 1.0
        sha = payload(res30)["sha256"]
        res36 = await self.engine.call(
            "cid-a",
            "patch_project_files",
            {
                "dry_run": True,
                "files": [{"path": "hello.txt", "expected_sha256": sha, "edits": [{"old_text": "world", "new_text": "WORLD"}]}],
            },
        )
        data36 = payload(res36)
        self.assertIn("_turn_budget_notice", data36)
        self.assertIn("36", data36["_turn_budget_notice"])
        jsonschema.validate(data36, patch_schema)

        # Workspace must not have any temporary checkpoint files created
        self.assertEqual(sorted(p.name for p in self.checkout.iterdir()), ["hello.txt"])

    async def test_idle_over_90_seconds_resets_counter(self):
        for _ in range(25):
            await self.engine.call("cid-a", "read_lines", {"path": "hello.txt"})
            self.now += 1.0

        # Idle > 90s resets counter back to 1
        self.now += 91.0
        for i in range(10):
            res = await self.engine.call("cid-a", "read_lines", {"path": "hello.txt"})
            data = res.structuredContent if res.structuredContent is not None else json.loads(res.content[0].text)
            self.assertNotIn("_turn_budget_notice", data, f"false trigger at {i}")
            self.now += 1.0


if __name__ == "__main__":
    unittest.main()
