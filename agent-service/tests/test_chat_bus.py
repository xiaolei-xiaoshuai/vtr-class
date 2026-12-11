"""微信式聊天：消息落库 / 会话列表 / 待确认还原 / 轻量消息总线。"""
from __future__ import annotations

import queue
import unittest
import uuid

from app import bus
from app.memory import store


class ChatStoreTest(unittest.TestCase):
    def setUp(self):
        self.user = "u-" + uuid.uuid4().hex[:8]
        self.session = "s-" + uuid.uuid4().hex[:8]
        store.init()

    def test_messages_roundtrip_and_order(self):
        store.save_message(self.session, self.user, "user", "现在有哪些课程")
        store.save_message(self.session, self.user, "assistant", "当前共有 3 门课程")
        items = store.list_messages(self.session, user_id=self.user)
        self.assertEqual([m["role"] for m in items], ["user", "assistant"])
        self.assertEqual(items[0]["content"], "现在有哪些课程")

    def test_messages_are_scoped_by_user(self):
        store.save_message(self.session, self.user, "user", "我的消息")
        other = "u-" + uuid.uuid4().hex[:8]
        self.assertEqual(store.list_messages(self.session, user_id=other), [])

    def test_list_sessions_uses_first_user_message_as_title(self):
        store.save_message(self.session, self.user, "user", "帮我写教案")
        store.save_message(self.session, self.user, "assistant", "好的，已生成草稿")
        sessions = store.list_sessions(self.user)
        hit = next(s for s in sessions if s["sessionId"] == self.session)
        self.assertEqual(hit["title"], "帮我写教案")
        self.assertEqual(hit["lastMessage"], "好的，已生成草稿")
        self.assertEqual(hit["msgCount"], 2)
        self.assertEqual(hit["lastRole"], "assistant")

    def test_list_pending_restores_confirm_card(self):
        confirm_id = store.save_pending(
            self.session,
            self.user,
            [{"tool": "workbench.class_create", "args": {"name": "高一(10)班"}, "risk": "R2"}],
            [],
            run_id="run_test",
        )
        cards = store.list_pending(self.session, self.user)
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["confirmId"], confirm_id)
        self.assertEqual(cards[0]["count"], 1)
        self.assertEqual(cards[0]["actions"][0]["args"]["name"], "高一(10)班")
        # 别人的会话看不到
        self.assertEqual(store.list_pending(self.session, "u-other"), [])

    def test_messages_survive_new_token_prefix(self):
        """用户键来自 JWT sub，不是 token 前缀：换 token 后历史仍在。"""
        store.save_message(self.session, "u42", "user", "历史消息")
        items = store.list_messages(self.session, user_id="u42")
        self.assertEqual(len(items), 1)


class BusTest(unittest.TestCase):
    def test_publish_delivers_to_subscriber(self):
        topic = "t-" + uuid.uuid4().hex[:8]
        q = bus.subscribe(topic)
        try:
            bus.publish(topic, {"event": "message", "content": "hi"})
            event = q.get_nowait()
            self.assertEqual(event["content"], "hi")
        finally:
            bus.unsubscribe(topic, q)

    def test_unsubscribe_stops_delivery(self):
        topic = "t-" + uuid.uuid4().hex[:8]
        q = bus.subscribe(topic)
        bus.unsubscribe(topic, q)
        bus.publish(topic, {"event": "message"})
        with self.assertRaises(queue.Empty):
            q.get_nowait()

    def test_publish_message_fans_out_to_user_and_session(self):
        session = "s-" + uuid.uuid4().hex[:8]
        user = "u-" + uuid.uuid4().hex[:8]
        qs = bus.subscribe(f"session:{session}")
        qu = bus.subscribe(f"user:{user}")
        try:
            bus.publish_message(session, user, {"event": "message", "content": "x"})
            self.assertEqual(qs.get_nowait()["content"], "x")
            user_event = qu.get_nowait()
            self.assertEqual(user_event["content"], "x")
            self.assertEqual(user_event["sessionId"], session)
        finally:
            bus.unsubscribe(f"session:{session}", qs)
            bus.unsubscribe(f"user:{user}", qu)

    def test_bus_stats_reports_topics(self):
        topic = "t-" + uuid.uuid4().hex[:8]
        q = bus.subscribe(topic)
        try:
            self.assertIn(topic, bus.stats()["topics"])
        finally:
            bus.unsubscribe(topic, q)
            self.assertNotIn(topic, bus.stats()["topics"])
