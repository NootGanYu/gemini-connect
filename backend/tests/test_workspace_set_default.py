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

    async def test_set_default_enqueues_note_only_for_general_connections_and_cancels_stale(self):
        from gemini_connect.control_store import KEYS
        from gemini_connect.files import add_file_tools
        from gemini_connect.owner_auth import LOCAL_CONNECTION_ID
        from gemini_connect.permission_engine import Permissions, ProtectedMCP
        from gemini_connect.plugins import PluginContext
        from gemini_connect.project_registry import bound_project
        from gemini_connect.service import SERVER_INSTRUCTIONS

        self.assertIn("默认工作区已切换", SERVER_INSTRUCTIONS)
        self.assertIn("file_access_scope", SERVER_INSTRUCTIONS)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            state.mkdir()
            alpha, beta, gamma = root / "alpha", root / "beta", root / "gamma"
            for d in (alpha, beta, gamma):
                d.mkdir()
            (alpha / "only_alpha.txt").write_text("alpha-data", encoding="utf-8")
            (gamma / "only_gamma.txt").write_text("gamma-data", encoding="utf-8")
            projects_map = {
                "alpha": {"root": str(alpha), "instructions": [], "tasks": {}},
                "beta": {"root": str(beta), "instructions": [], "tasks": {}},
                "gamma": {"root": str(gamma), "instructions": [], "tasks": {}},
            }
            (state / "projects.json").write_text(
                json.dumps({"default": "alpha", "projects": projects_map}),
                encoding="utf-8",
            )
            projects = Projects(state / "projects.json", root, state)
            origin = "https://note-route.example.com"

            class _Auth:
                issuer = origin

                def connections(self):
                    return {
                        "remote-secret": "Remote",
                        "oauth-client-1": "OAuth",
                        "remote-secret:alpha": "Project Alpha",
                        LOCAL_CONNECTION_ID: "Local CLI",
                    }

            mcp = ProtectedMCP("Default switch fixture")
            add_file_tools(mcp, root, state, projects=projects)
            auth = _Auth()
            engine = Permissions(
                mcp,
                projects,
                auth,
                state / "control.sqlite3",
                PluginContext(mcp, projects, state, auth),
            )
            store = engine.store
            store.register_catalog(
                origin,
                {"default": "alpha", "projects": projects_map, "plugins": [], "capabilities": {"command": True}},
                auth.connections(),
            )
            for proj in ("alpha", "beta", "gamma"):
                for cid in auth.connections():
                    if cid.startswith("remote-secret:") and cid != f"remote-secret:{proj}":
                        continue
                    policy = dict.fromkeys(KEYS, "deny")
                    policy.update(connectionId=cid, read="allow", tasks={}, plugins={})
                    store.save(proj, policy, 0, projects_map, set())

            def on_default(db, project_id):
                store.enqueue_default_workspace_note(
                    db,
                    f"默认工作区已切换为 {project_id}，请调用 file_access_scope 确认。",
                )

            admin = WorkspaceAdmin(projects, store, origin, state / "projects.json", write_json, on_default=on_default)
            async with admin.listen():
                with patch.object(native_host, "health", return_value=(origin, {})):
                    # Consecutive switches: beta then gamma; first note must be cancelled.
                    r1 = await asyncio.to_thread(
                        native_host.dispatch,
                        {"v": 1, "op": "projects.setDefault", "projectId": "beta"},
                        directory=state,
                    )
                    self.assertTrue(r1["ok"], r1)
                    r2 = await asyncio.to_thread(
                        native_host.dispatch,
                        {"v": 1, "op": "projects.setDefault", "projectId": "gamma"},
                        directory=state,
                    )
                    self.assertTrue(r2["ok"], r2)
                    # Same project again does not emit duplicate note.
                    r3 = await asyncio.to_thread(
                        native_host.dispatch,
                        {"v": 1, "op": "projects.setDefault", "projectId": "gamma"},
                        directory=state,
                    )
                    self.assertTrue(r3["ok"], r3)

            # Seam 1C: non-bound remote-secret receives latest _owner_messages (mode=note) and reads gamma by default.
            res_remote = await engine.call("remote-secret", "list_directory", {"path": "."})
            data_remote = res_remote.structuredContent or json.loads(res_remote.content[0].text)
            self.assertEqual([e["name"] for e in data_remote["entries"]], ["only_gamma.txt"])
            self.assertEqual(len(data_remote.get("_owner_messages", [])), 1)
            self.assertEqual(data_remote["_owner_messages"][0]["mode"], "note")
            self.assertIn("gamma", data_remote["_owner_messages"][0]["text"])

            # Explicit cross-project absolute path read remains permitted (no hard block).
            res_cross = await engine.call("remote-secret", "read_file", {"path": str(alpha / "only_alpha.txt")})
            data_cross = res_cross.structuredContent or json.loads(res_cross.content[0].text)
            self.assertEqual(data_cross["content"], "alpha-data")
            self.assertNotIn("_owner_messages", data_cross)

            # OAuth receives the latest note once.
            oauth_notes = store.claim_pending_notes("oauth-client-1", "read_file")
            self.assertEqual(len(oauth_notes), 1)
            self.assertEqual(oauth_notes[0]["mode"], "note")
            self.assertIn("gamma", oauth_notes[0]["text"])

            # Project-bound connector stays strictly bound to alpha and receives no default-switch note.
            token = bound_project.set("alpha")
            try:
                res_bound = await engine.call("remote-secret:alpha", "list_directory", {"path": "."})
                data_bound = res_bound.structuredContent or json.loads(res_bound.content[0].text)
                self.assertEqual([e["name"] for e in data_bound["entries"]], ["only_alpha.txt"])
                self.assertNotIn("_owner_messages", data_bound)
            finally:
                bound_project.reset(token)

            # Local CLI receives no default-switch note.
            self.assertEqual(store.claim_pending_notes(LOCAL_CONNECTION_ID, "read_file"), [])


if __name__ == "__main__":
    unittest.main()
