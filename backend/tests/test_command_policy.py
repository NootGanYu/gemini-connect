import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from gemini_connect.command_policy import command_prefix
from gemini_connect.control_store import KEYS, Problem, Store
from gemini_connect.i18n import save_ui_lang_pref


class CommandPolicyTests(unittest.TestCase):
    def test_similar_requires_one_simple_non_high_risk_command(self):
        self.assertEqual(command_prefix("npm run dev"), "npm")
        for value in ("npm run test && printf extra", "npm run test\nprintf extra",
                      "npm test | grep result", "npm test > output", "npm run $(printf test)",
                      "npm `printf test`", "env npm test", "git -C demo push", "SUDO npm test"):
            with self.subTest(value=value):
                self.assertIsNone(command_prefix(value))

    def test_approval_decisions_are_recorded_in_activity(self):
        cases = (
            ("allow_once", "已批准（仅本次）。", False),
            ("allow_all", "已允许全部并更新项目策略。", True),
            ("allow_similar", "已加入同类放行。", True),
        )
        for decision, summary, changes_policy in cases:
            with self.subTest(decision=decision), TemporaryDirectory() as name:
                save_ui_lang_pref(Path(name), "zh-CN")
                store = Store(Path(name) / "control.sqlite3")
                store.sync_links("test", {"link": "test connection"})
                args = {"command": "echo hello"}
                snapshot = {"permissions": ["command"], "signature": []}
                with store.tx() as db:
                    aid = store.enqueue(
                        db, "test", "link", "demo", "run_command", [name], "fixture",
                        None, args, snapshot, 0,
                    )

                store.decide(aid, decision, instance="test")
                with self.assertRaisesRegex(Problem, "审批已处理"):
                    store.decide(aid, decision, instance="test")

                activity = store.activity(None)["items"]
                self.assertEqual(
                    [(item["action"], item["status"]) for item in activity],
                    [("run_command", "approved")]
                    + ([("policy.save", "succeeded")] if changes_policy else [])
                    + [("run_command", "pending")],
                )
                self.assertTrue(all(item["approvalId"] == aid for item in activity))
                self.assertEqual(activity[0]["summary"], summary)
                with store.tx() as db:
                    row = db.execute("SELECT args, snapshot FROM approvals WHERE id=?", (aid,)).fetchone()
                self.assertEqual(json.loads(row["args"]), args)
                self.assertEqual(json.loads(row["snapshot"])["signature"], snapshot["signature"])

    def test_similar_approval_is_atomic_and_preserves_other_settings(self):
        with TemporaryDirectory() as name:
            save_ui_lang_pref(Path(name), "zh-CN")
            store = Store(Path(name) / "control.sqlite3")
            store.sync_links("test", {"link": "test connection"})
            policy = dict.fromkeys(KEYS, "deny")
            policy.update(connectionId="link", read="allow", tasks={}, plugins={})
            projects = {"demo": {"tasks": {}}}
            saved = store.save("demo", policy, 0, projects, set(), commands=True)
            self.assertEqual(saved["policy"]["command"], "ask")
            with store.tx() as db:
                ids = [store.enqueue(
                    db, "test", "link", "demo", "run_command", [name], "fixture", None,
                    {"command": cmd}, {"permissions": ["command"], "signature": []}, 1,
                ) for cmd in ("npm run test", "npm run test && printf extra")]
            items = {item["id"]: item for item in store.approvals()["items"]}
            self.assertEqual([o["decision"] for o in items[ids[0]]["allowOptions"]], ["allow_similar", "allow_all"])
            self.assertEqual(items[ids[0]]["allowOptions"][0]["label"], "允许同类 (npm)")
            self.assertEqual([o["decision"] for o in items[ids[1]]["allowOptions"]], ["allow_all"])
            with self.assertRaisesRegex(Problem, "不能加入同类"):
                store.decide(ids[1], "allow_similar", instance="test")
            store.decide(ids[0], "allow_similar", instance="test")
            with store.tx() as db:
                version, updated = store.policy(db, "link", "demo")
                rows = dict(db.execute("SELECT id,status FROM approvals"))
                snapshot = json.loads(db.execute("SELECT snapshot FROM approvals WHERE id=?", (ids[0],)).fetchone()[0])
            self.assertEqual(version, 2)
            self.assertEqual(updated, dict(policy, command="ask", commandAllowPrefixes=["npm"]))
            self.assertEqual(rows, {ids[0]: "approved", ids[1]: "stale"})
            self.assertEqual(snapshot["decision"], "allow_similar")


if __name__ == "__main__":
    unittest.main()
