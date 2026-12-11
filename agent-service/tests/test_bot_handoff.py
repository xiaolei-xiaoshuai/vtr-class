"""Bot 间交接（coordinate_bots / bot.delegate）回归测试。"""

from __future__ import annotations

import unittest
from unittest import mock

from app.memory import store
from app.tools.registry import ToolError


class DelegateRoutingTest(unittest.TestCase):
    def test_routes_delegate_action(self):
        from app.routing.router import route

        r = route("把任务交给通知机器人：帮我写一条考试安排通知")
        self.assertEqual(r.get("tool"), "bot.delegate")
        self.assertIn("通知机器人", r["args"]["targetBot"])
        self.assertIn("考试安排", r["args"]["task"])

    def test_routes_let_bot_do(self):
        from app.routing.router import route

        r = route("让备课小助整理一份数据结构复习提纲")
        self.assertEqual(r.get("tool"), "bot.delegate")
        self.assertIn("备课小助", r["args"]["targetBot"])

    def test_short_task_clarifies(self):
        from app.routing.router import route

        r = route("让通知机器人")
        self.assertEqual(r.get("kind"), "clarify")
        self.assertIn("任务书", r.get("reply", ""))


class DelegateExecutionTest(unittest.TestCase):
    def setUp(self):
        self.owner = "u-" + __import__("uuid").uuid4().hex[:8]
        store.init()

    def test_resolve_bot_by_id_and_name(self):
        from app import bot_handoff

        b = bot_handoff._resolve_bot(self.owner, "bot-teaching")
        self.assertEqual(b["botId"], "bot-teaching")
        b2 = bot_handoff._resolve_bot(self.owner, "教学机器人")
        self.assertEqual(b2["botId"], "bot-teaching")
        with self.assertRaises(ToolError):
            bot_handoff._resolve_bot(self.owner, "不存在的机器人")

    def test_system_uses_bot_identity(self):
        from app import bot_handoff

        b = store.get_bot("bot-teaching", self.owner)
        b["soul"] = "耐心、先确认再动手"
        b["persona"] = "你是备课助手"
        prompt = bot_handoff._system_prompt(b)
        self.assertIn("教学机器人", prompt)
        self.assertIn("耐心、先确认再动手", prompt)
        self.assertIn("你是备课助手", prompt)

    def test_execute_writes_result_to_session_with_bot_sender(self):
        from app import bot_handoff, llm

        state = {"user_id": self.owner, "session_id": "sess_handoff", "bot_name": "教学机器人"}
        args = {
            "targetBot": "bot-teaching",
            "task": "整理一份数据结构复习提纲，包含三个重点章节",
        }
        with mock.patch.object(llm, "chat", return_value=("提纲：1. 复杂度 2. 树 3. 图", None)):
            out = bot_handoff.execute("bot.delegate", args, state)
        self.assertEqual(out["toBot"], "教学机器人")
        self.assertEqual(out["toBotId"], "bot-teaching")
        msgs = store.list_messages("sess_handoff", user_id=self.owner)
        self.assertTrue(msgs)
        last = msgs[-1]
        self.assertEqual(last["role"], "assistant")
        self.assertEqual(last["senderId"], "bot-teaching")
        self.assertEqual(last["senderName"], "教学机器人")
        self.assertEqual(last["content"], "提纲：1. 复杂度 2. 树 3. 图")
        self.assertIn("messageId", out)

    def test_short_task_rejected(self):
        from app import bot_handoff

        state = {"user_id": self.owner, "session_id": "sess_handoff"}
        with self.assertRaises(ToolError):
            bot_handoff.execute("bot.delegate", {"targetBot": "bot-teaching", "task": "做"}, state)


if __name__ == "__main__":
    unittest.main()
