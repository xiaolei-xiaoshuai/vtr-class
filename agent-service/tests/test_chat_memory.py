"""完整对话记忆：历史按预算截断，并作为真实对话轮次进模型 messages。"""

from __future__ import annotations

import unittest

from app.graph.main_agent import _answer_messages
from app.main import _recent_history


class ChatMemoryTest(unittest.TestCase):
    def test_answer_messages_includes_history_as_turns(self):
        state = {
            "role": "TEACHER",
            "message": "我刚才说了什么？",
            "history": [
                {"role": "user", "content": "记住暗号：紫水晶香蕉"},
                {"role": "assistant", "content": "好的，紫水晶香蕉"},
            ],
        }
        msgs = _answer_messages(state)
        roles = [m["role"] for m in msgs]
        self.assertEqual(roles, ["system", "user"])
        self.assertIn("紫水晶香蕉", msgs[1]["content"])
        self.assertIn("题目：我刚才说了什么？", msgs[1]["content"])

    def test_no_history_keeps_two_messages(self):
        msgs = _answer_messages({"role": "TEACHER", "message": "你好"})
        self.assertEqual([m["role"] for m in msgs], ["system", "user"])

    def test_remember_fact_and_match(self):
        from unittest import mock
        from app.graph.main_agent import _remember_fact, _matched_facts, respond_node

        store = {}
        with mock.patch("app.graph.main_agent.store.set_user_memory",
                        side_effect=lambda u, k, v: store.__setitem__(k, v)), \
             mock.patch("app.graph.main_agent.store.get_user_memory",
                        side_effect=lambda u, k: store.get(k)):
            state = {"user_id": "u1", "message": "记住暗号是紫水晶香蕉。", "mode": "run"}
            _remember_fact(state)
            self.assertEqual(store.get("fact:暗号"), "紫水晶香蕉")
            q = {"user_id": "u1", "message": "我刚才记住的暗号是什么？", "mode": "run"}
            self.assertEqual(_matched_facts(q), [("暗号", "紫水晶香蕉")])

    def test_recent_history_budget(self):
        rows = [
            {"role": "user", "content": "A" * 300},
            {"role": "assistant", "content": "B" * 300},
            {"role": "user", "content": "C" * 300},
        ]
        from unittest import mock

        with mock.patch("app.main.store.list_messages", return_value=rows):
            h = _recent_history("s", "u", max_tokens=100)
        self.assertEqual(len(h), 1)
        self.assertEqual(h[0]["content"], "C" * 300)


if __name__ == "__main__":
    unittest.main()
