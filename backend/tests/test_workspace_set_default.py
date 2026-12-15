import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gemini_connect import native_host
from gemini_connect.control_store import Store
from gemini_connect.project_registry import Projects
from gemini_connect.settings import write_json
from gemini_connect.workspace_admin import WorkspaceAdmin


class WorkspaceSetDefaultTests(unittest.IsolatedAsyncioTestCase):
    async def test_set_default_hot_reloads_and_persists(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            state.mkdir()
            alpha = root / "alpha"
            beta = root / "beta"
            alpha.mkdir()
            beta.mkdir()
            projects_map = {
                "alpha": {"root": str(alpha), "instructions": [], "tasks": {}},
                "beta": {"root": str(beta), "instructions": [], "tasks": {}},
            }
            (state / "projects.json").write_text(
                json.dumps({"default": "alpha", "projects": projects_map}),
                encoding="utf-8",
            )
            projects = Projects(state / "projects.json", root, state)
            origin = "https://set-default.example.com"
            store = Store(state / "control.sqlite3", note_instance=origin)
            store.register_catalog(
                origin,
                {"default": "alpha", "projects": projects_map, "plugins": [], "capabilities": {"command": True}},
                {"remote-secret": "Remote"},
            )
            store.sync_links(origin, {"remote-secret": "Remote"})
            store.save(
                "alpha",
                {
                    "connectionId": "remote-secret",
                    "read": "allow",
                    "write": "allow",
                    "delete": "deny",
                    "push": "deny",
                    "power": "deny",
                    "command": "ask",
                    "tasks": {},
                    "plugins": {},
                },
                0,
                projects_map,
                set(),
                commands=True,
            )

            admin = WorkspaceAdmin(projects, store, origin, state / "projects.json", write_json)
            async with admin.listen():
                with patch.object(native_host, "health", return_value=(origin, {})):
                    reply = await asyncio.to_thread(
                        native_host.dispatch,
                        {"v": 1, "op": "projects.setDefault", "projectId": "beta"},
                        directory=state,
                    )
                    self.assertTrue(reply["ok"], reply)
                    self.assertEqual(reply["data"]["defaultProjectId"], "beta")
                    self.assertEqual(reply["data"]["id"], "beta")
                    self.assertTrue(reply["data"]["isDefault"])

                    # Hot-updated in-process Projects.select() (used by file_access_scope)
                    selected_name, _, selected_checkout = projects.select()
                    self.assertEqual(selected_name, "beta")
                    self.assertEqual(selected_checkout, beta.resolve())

                    # Dashboard reflects new default & preserves alpha policy
                    dash = (
                        await asyncio.to_thread(
                            native_host.dispatch,
                            {"v": 1, "op": "dashboard.get"},
                            directory=state,
                        )
                    )["data"]
                    by_id = {p["id"]: p for p in dash["projects"]}
                    self.assertFalse(by_id["alpha"]["isDefault"])
                    self.assertTrue(by_id["beta"]["isDefault"])
                    self.assertEqual(len(dash["policies"]), 1)
                    self.assertEqual(dash["policies"][0]["projectId"], "alpha")
                    self.assertEqual(dash["policies"][0]["policy"]["read"], "allow")

                    # Unknown project returns not_found
                    missing = await asyncio.to_thread(
                        native_host.dispatch,
                        {"v": 1, "op": "projects.setDefault", "projectId": "missing"},
                        directory=state,
                    )
                    self.assertFalse(missing["ok"])
                    self.assertEqual(missing["error"]["code"], "not_found")

            # Service offline returns unavailable
            with patch.object(native_host, "health", return_value=(None, {})):
                offline = await asyncio.to_thread(
                    native_host.dispatch,
                    {"v": 1, "op": "projects.setDefault", "projectId": "alpha"},
                    directory=state,
                )
                self.assertFalse(offline["ok"])
                self.assertEqual(offline["error"]["code"], "unavailable")

            # Restarted Projects still uses beta as default
            restarted = Projects(state / "projects.json", root, state)
            restarted_name, _, restarted_checkout = restarted.select()
            self.assertEqual(restarted_name, "beta")
            self.assertEqual(restarted_checkout, beta.resolve())


if __name__ == "__main__":
    unittest.main()
