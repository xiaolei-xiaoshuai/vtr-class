"""P5：跨会话记忆（用户级 last_course）+ 接话。"""
from __future__ import annotations

import unittest
import uuid

from app.graph.main_agent import _followup_intent
from app.memory import store


class UserMemoryTest(unittest.TestCase):
    def setUp(self):
        self.user = "u-" + uuid.uuid4().hex[:8]
        self.session = "s-" + uuid.uuid4().hex[:8]

    def test_user_memory_roundtrip(self):
        self.assertIsNone(store.get_user_memory(self.user, "last_course"))
        store.set_user_memory(self.user, "last_course", "操作系统原理")
        self.assertEqual(store.get_user_memory(self.user, "last_course"), "操作系统原理")
        store.set_user_memory(self.user, "last_course", "数据结构演示课")
        self.assertEqual(store.get_user_memory(self.user, "last_course"), "数据结构演示课")

    def test_followup_falls_back_to_user_memory(self):
        store.set_user_memory(self.user, "last_course", "操作系统原理")
        result = _followup_intent("那课件呢", self.session, self.user)
        self.assertIsNotNone(result)
        self.assertEqual(result["tool"], "courseware.list")
        self.assertEqual(result["args"]["courseName"], "操作系统原理")
        self.assertTrue(result["fromMemory"])
        self.assertIn("上次用的课程", result["reason"])

    def test_session_memory_wins(self):
        store.set_session_course(self.session, "数据结构演示课")
        store.set_user_memory(self.user, "last_course", "操作系统原理")
        result = _followup_intent("那章节呢", self.session, self.user)
        self.assertEqual(result["args"]["courseName"], "数据结构演示课")
        self.assertFalse(result["fromMemory"])

    def test_followup_assignment_and_artifact(self):
        store.set_session_course(self.session, "数据结构演示课")
        homework = _followup_intent("这门课有哪些作业", self.session, self.user)
        self.assertEqual(homework["tool"], "assignment.list")
        self.assertEqual(homework["agent"], "assignment-builder")
        artifacts = _followup_intent("那产物呢", self.session, self.user)
        self.assertEqual(artifacts["tool"], "ai.list")

    def test_write_words_not_followed_up(self):
        store.set_session_course(self.session, "数据结构演示课")
        self.assertIsNone(_followup_intent("在《数据结构演示课》加一章", self.session, self.user))


if __name__ == "__main__":
    unittest.main()
