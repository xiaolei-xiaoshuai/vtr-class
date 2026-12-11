"""OpenMausBot 对齐：Thread / 未读 / Bot 富状态 / 群置顶。"""

from __future__ import annotations

import unittest

from app.memory import store


class BotThreadTest(unittest.TestCase):
    def test_thread_crud(self):
        owner = "uth_owner"
        t = store.create_thread("sess_t", owner, "备课线程", bot_id="bot-teaching")
        self.assertTrue(t["threadId"].startswith("th_"))
        self.assertEqual(t["title"], "备课线程")
        self.assertFalse(t["pinned"])
        self.assertTrue(store.set_thread_status(t["threadId"], owner, "waiting-on-you", True))
        got = store.get_thread(t["threadId"], owner)
        self.assertEqual(got["status"], "waiting-on-you")
        self.assertTrue(got["pinned"])
        self.assertEqual(len(store.list_threads("sess_t", owner)), 1)

    def test_unread(self):
        owner = "uth_owner2"
        self.assertEqual(store.unread_count("sess_u", owner), 0)
        store.mark_unread("sess_u", owner, 2)
        store.mark_unread("sess_u", owner, 1)
        self.assertEqual(store.unread_count("sess_u", owner), 3)
        store.mark_read("sess_u", owner)
        self.assertEqual(store.unread_count("sess_u", owner), 0)

    def test_bot_rich_fields(self):
        owner = "uth_owner3"
        bid = store.create_bot(owner, "富状态助手")["botId"]
        got = store.set_bot_rich(
            bid, owner, soul="你是备课助手", color="green",
            activity="waiting-on-you", pinned=True, peers=["bot-teaching"],
            memory_enabled=True, main_thread_id="th_x",
        )
        self.assertEqual(got["soul"], "你是备课助手")
        self.assertEqual(got["activity"], "waiting-on-you")
        self.assertTrue(got["pinned"])
        self.assertIn("bot-teaching", got["peers"])
        self.assertTrue(got["memoryEnabled"])

    def test_create_bot_with_rich_fields(self):
        owner = "uth_owner_rich"
        bot = store.create_bot(
            owner, "富字段助手", soul="你是备课助手", color="green",
            activity="working", pinned=True, peers=["bot-teaching", "bot-notify"],
            memory_enabled=True, main_thread_id="th_main",
        )
        self.assertEqual(bot["soul"], "你是备课助手")
        self.assertEqual(bot["color"], "green")
        self.assertEqual(bot["activity"], "working")
        self.assertTrue(bot["pinned"])
        self.assertIn("bot-teaching", bot["peers"])
        self.assertTrue(bot["memoryEnabled"])
        self.assertEqual(bot["mainThreadId"], "th_main")

    def test_group_pinned(self):
        owner = "uth_owner4"
        g = store.create_group(owner, "置顶测试群", kind="group", with_notify=False)
        got = store.set_group_pinned(g["groupId"], owner, True)
        self.assertTrue(got["pinned"])

    def test_message_thread_isolation(self):
        """主聊天与线程的消息互不串；聚合视图（None）才看到全部。"""
        sid, uid = "sess_thread_iso", "uth_iso"
        store.save_message(sid, uid, "user", "主聊天消息")
        store.save_message(sid, uid, "user", "线程A消息", thread_id="th_A")
        store.save_message(sid, uid, "assistant", "线程A回复", thread_id="th_A")
        store.save_message(sid, uid, "user", "线程B消息", thread_id="th_B")

        main = store.list_messages(sid, user_id=uid, thread_id="")
        self.assertEqual([m["content"] for m in main], ["主聊天消息"])
        self.assertTrue(all(m["threadId"] == "" for m in main))

        a = store.list_messages(sid, user_id=uid, thread_id="th_A")
        self.assertEqual([m["content"] for m in a], ["线程A消息", "线程A回复"])
        self.assertTrue(all(m["threadId"] == "th_A" for m in a))

        b = store.list_messages(sid, user_id=uid, thread_id="th_B")
        self.assertEqual([m["content"] for m in b], ["线程B消息"])

        all_msgs = store.list_messages(sid, user_id=uid, thread_id=None)
        self.assertEqual(len(all_msgs), 4)

    def test_recent_history_uses_thread_filter(self):
        """_recent_history 把 thread_id 透传给 list_messages，空串=主聊天过滤。"""
        from unittest import mock
        from app.main import _recent_history

        with mock.patch("app.main.store.list_messages", return_value=[]) as m:
            _recent_history("s", "u", thread_id="th_X")
            self.assertEqual(m.call_args.kwargs.get("thread_id"), "th_X")
        with mock.patch("app.main.store.list_messages", return_value=[]) as m:
            _recent_history("s", "u")
            self.assertEqual(m.call_args.kwargs.get("thread_id"), "")


if __name__ == "__main__":
    unittest.main()
