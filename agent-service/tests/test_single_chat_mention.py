"""单聊（/agent）里 @ 其他 Bot 的回归测试。"""

from __future__ import annotations

import unittest

from app.graph.bot_persona import resolve_session_bot
from app.memory import store


class SingleChatMentionTest(unittest.TestCase):
    def setUp(self):
        self.owner = "u-" + __import__("uuid").uuid4().hex[:8]
        store.init()
        self.sid = "sess_single_mention_" + self.owner[-6:]
        store.ensure_group(self.sid, self.owner, title="教学机器人", kind="direct")

    def test_mentions_bot_not_in_group_members(self):
        # 单聊群里只有教学机器人；@通知机器人 应能解析到通知机器人
        r = resolve_session_bot(self.sid, self.owner, ["bot-notify"])
        self.assertIsNotNone(r)
        self.assertEqual(r["bot"]["botId"], "bot-notify")

    def test_no_mention_keeps_default_bot(self):
        r = resolve_session_bot(self.sid, self.owner, [])
        self.assertIsNotNone(r)
        self.assertEqual(r["bot"]["botId"], "bot-teaching")


if __name__ == "__main__":
    unittest.main()
