"""delegate_browser 标签复用与 mention 选择纯逻辑测试（FakeCdpClient，无真实浏览器）。"""
from __future__ import annotations

import json
import unittest
from unittest.mock import MagicMock

from gemini_connect.delegate_browser import CdpError, GeminiPage, HumanBlock


class FakeCdpClient:
    def __init__(self, targets=None, probe=None):
        self.targets = list(targets or [])
        self.probe_value = dict(probe or {})
        self.calls = []
        self.ws_url = None
        self.inserted = []
        self.evaluations = []
        self.eval_queue = []

    def list_targets(self):
        self.calls.append(("list_targets",))
        return list(self.targets)

    def find_target(self, target_id):
        for target in self.targets:
            if target.get("id") == target_id:
                return target
        return None

    def new_tab(self, url):
        self.calls.append(("new_tab", url))
        target = {"id": "NEW", "type": "page", "url": url, "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/NEW"}
        self.targets.append(target)
        return target

    def activate(self, target_id):
        self.calls.append(("activate", target_id))

    def connect(self, ws_url):
        self.ws_url = ws_url

    def send(self, method, params=None):
        self.calls.append(("send", method))
        return {}

    def evaluate(self, expression, await_promise=True):
        self.evaluations.append(expression)
        if self.eval_queue:
            value = self.eval_queue.pop(0)
            if callable(value):
                return value(expression)
            return value
        return json.dumps(self.probe_value)

    def click(self, x, y):
        self.calls.append(("click", x, y))

    def insert_text(self, text):
        self.inserted.append(text)

    def press_enter(self):
        self.calls.append(("press_enter",))

    def close(self):
        self.calls.append(("close",))

    def navigate(self, url):
        self.calls.append(("navigate", url))


class GeminiPageTabReuseTests(unittest.TestCase):
    def _page(self, client, **kwargs):
        return GeminiPage(client, ready_timeout=0.01, **kwargs)

    def test_open_or_resume_reuses_existing_target_without_new_tab(self):
        target = {"id": "T1", "type": "page", "url": "https://gemini.google.com/app/abc",
                  "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/T1"}
        client = FakeCdpClient(targets=[target], probe={"url": target["url"], "input_ready": True, "input_empty": True, "ready": "complete", "task_button": True, "task_active": True})
        page = self._page(client, ui_mode="chat")
        page.open_or_resume(target)
        self.assertEqual(page.target_id, "T1")
        self.assertEqual(page.ws_url, target["webSocketDebuggerUrl"])
        self.assertNotIn(("new_tab", "https://gemini.google.com/app"), client.calls)
        self.assertNotIn(("navigate", "https://gemini.google.com/app"), client.calls)

    def test_existing_chat_does_not_need_task_switch(self):
        url = 'https://gemini.google.com/app/abc'
        client = FakeCdpClient(probe={'url': url, 'ready': 'complete', 'input_ready': True})
        page = self._page(client)
        page.open_or_resume({'id': 'T1', 'url': url, 'webSocketDebuggerUrl': 'ws://localhost/T1'})
        self.assertEqual(len(client.evaluations), 1)
        with self.assertRaisesRegex(HumanBlock, 'chat_mismatch'):
            page.wait_ready(expected_chat=url + 'x')

    def test_open_or_resume_creates_when_no_target(self):
        client = FakeCdpClient(probe={"input_ready": True, "input_empty": True, "ready": "complete", "task_button": True, "task_active": True})
        page = self._page(client, ui_mode="chat")
        page.open_or_resume(None)
        self.assertIn(("new_tab", "https://gemini.google.com/app"), client.calls)
        self.assertEqual(page.target_id, "NEW")

    def test_open_or_resume_navigates_non_gemini_tab(self):
        target = {"id": "T1", "type": "page", "url": "https://example.com",
                  "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/T1"}
        client = FakeCdpClient(targets=[target], probe={"input_ready": True, "input_empty": True, "ready": "complete", "task_button": True, "task_active": True})
        page = self._page(client, ui_mode="chat")
        page.open_or_resume(target, navigate=True)
        self.assertIn(("navigate", "https://gemini.google.com/app"), client.calls)

    def test_require_empty_input_blocks_draft(self):
        client = FakeCdpClient(probe={"input_empty": False})
        page = self._page(client)
        with self.assertRaises(HumanBlock) as ctx:
            page.require_empty_input()
        self.assertEqual(ctx.exception.block, "input_not_empty")

    def test_wait_idle_blocks_on_busy(self):
        client = FakeCdpClient(probe={"generating": True, "input_empty": True})
        page = self._page(client)
        with self.assertRaises(HumanBlock) as ctx:
            page.wait_idle(timeout=0.01)
        self.assertEqual(ctx.exception.block, "busy")

    def test_send_prompt_refuses_to_overwrite_draft(self):
        client = FakeCdpClient(probe={"generating": False, "input_empty": False, "approval_card": False})
        page = self._page(client)
        with self.assertRaises(HumanBlock) as ctx:
            page.send_prompt("hello")
        self.assertEqual(ctx.exception.block, "input_not_empty")
        self.assertNotIn("hello", client.inserted)


class MentionFakeClient(FakeCdpClient):
    """按表达式内容区分 mention 查询与页面探测，避免队列顺序依赖。"""

    def __init__(self, mention_result, probe=None):
        super().__init__(probe=probe)
        self.mention_result = mention_result

    def evaluate(self, expression, await_promise=True):
        self.evaluations.append(expression)
        if "wanted" in expression:
            return json.dumps(self.mention_result)
        if "slice(0, 50)" in expression:
            return json.dumps([])
        return json.dumps(self.probe_value)


class MentionSelectionTests(unittest.TestCase):
    def _page(self, client):
        return GeminiPage(client, ready_timeout=0.01, ui_mode="chat")

    def _mention_probe(self):
        return {"input_ready": True, "input_empty": True, "ready": "complete"}

    def test_exact_match_wins_over_prefix(self):
        client = MentionFakeClient({"found": True, "x": 1, "y": 2, "text": "gemini connect · app"}, probe=self._mention_probe())
        page = self._page(client)
        page._select_mention()
        self.assertIn(("click", 1, 2), client.calls)

    def test_ambiguous_mention_is_reported(self):
        client = MentionFakeClient(
            {"found": False, "ambiguous": True, "options": ["Gemini Connect · app", "Gemini Connect · demo"]},
            probe=self._mention_probe(),
        )
        page = self._page(client)
        with self.assertRaises(CdpError) as ctx:
            page._select_mention()
        self.assertEqual(ctx.exception.reason, "app_mention_ambiguous")
        self.assertIn("connector verify", ctx.exception.detail)

    def test_missing_mention_is_reported(self):
        client = MentionFakeClient({"found": False, "ambiguous": False, "options": []}, probe=self._mention_probe())
        page = self._page(client)
        with self.assertRaises(CdpError) as ctx:
            page._select_mention()
        self.assertEqual(ctx.exception.reason, "app_mention_not_found")

    def test_page_ended_tracks_generating_to_idle_and_resets_on_send(self):
        client = FakeCdpClient()
        client.eval_queue = [
            # detect_block #1 (generating) -> #2 (idle => page_ended)
            json.dumps({"generating": True, "input_ready": False}),
            json.dumps({"generating": False, "input_ready": True}),
            # send_prompt("继续", mention_app=False):
            json.dumps({"approval_card": False}),                         # probe approval_card
            json.dumps({"generating": False}),                            # wait_idle
            json.dumps({"input_empty": True}),                            # require_empty_input
            True,                                                         # focus_input
            json.dumps({"input_empty": False}),                           # probe after insert
            json.dumps({"x": 100, "y": 200}),                             # _submit FIND_SEND_JS
            json.dumps({"generating": True, "input_empty": True}),        # _confirm_sent
        ]
        page = self._page(client)
        self.assertFalse(page.page_ended)
        self.assertIsNone(page.detect_block())
        self.assertFalse(page.page_ended)
        self.assertIsNone(page.detect_block())
        self.assertTrue(page.page_ended)

        # Sending a follow-up prompt resets page_ended so stale end signals do not carry over.
        page.send_prompt("继续", mention_app=False)
        self.assertFalse(page.page_ended)


if __name__ == "__main__":
    unittest.main()
