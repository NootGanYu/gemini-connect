import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from gemini_connect.agent_cli_adapters import approval_notice, match_dispatch, prepare_dispatch, reply_session


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.store = Mock()
        self.store.issue_reply.return_value = "c0de1234"
        self.session = reply_session.set("private-test-token")
        self.addCleanup(reply_session.reset, self.session)

    def prepare(self, cmd, **options):
        return prepare_dispatch(self.store, "demo", cmd, ["gemini-connect", "reply"], {}, **options)

    def test_builtin_agent_adapters_disabled_and_commands_stay_env_only(self):
        for cmd in (
            "npm test",
            "python3 scripts/build.py",
            "codex queue --message '看 a,b 与 $HOME' --resume --thread \"线程 A\"",
            "codex queue --thread a --message x | cat",
            "claude hello",
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNone(match_dispatch(cmd))
                self.assertEqual(self.prepare(cmd), (cmd, {"GEMINI_CONNECT_REPLY_ID": "c0de1234"}))
                self.assertIn("环境变量", approval_notice(cmd, lang="zh-CN"))
                notice = approval_notice(cmd, lang="en")
                self.assertIn("environment variable", notice)
                self.assertNotIn("codex", notice)

    def test_unticketed_execution_does_not_mint_or_modify(self):
        token = reply_session.set(None)
        try:
            cmd = "python3 scripts/build.py"
            self.assertEqual(self.prepare(cmd), (cmd, {}))
            self.store.issue_reply.assert_not_called()
        finally:
            reply_session.reset(token)
