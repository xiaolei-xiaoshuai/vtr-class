"""多轮接话：只记住"最近一门课"，说"那课件呢"能接上。"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from app.graph.main_agent import _followup_intent, route_node


class FollowupTest(unittest.TestCase):
    def test_courseware_followup(self):
        with patch("app.graph.main_agent.store.get_session_course", return_value="操作系统原理"):
            result = _followup_intent("那课件呢", "s1")
        self.assertIsNotNone(result)
        self.assertEqual(result["tool"], "courseware.list")
        self.assertEqual(result["args"]["courseName"], "操作系统原理")

    def test_detail_followup(self):
        with patch("app.graph.main_agent.store.get_session_course", return_value="操作系统原理"):
            result = _followup_intent("详情呢", "s1")
        self.assertEqual(result["tool"], "course.detail")

    def test_chapter_followup(self):
        with patch("app.graph.main_agent.store.get_session_course", return_value="操作系统原理"):
            result = _followup_intent("那章节还有吗", "s1")
        self.assertEqual(result["tool"], "chapter.list")

    def test_no_context_no_followup(self):
        with patch("app.graph.main_agent.store.get_session_course", return_value=None):
            self.assertIsNone(_followup_intent("那课件呢", "s1"))

    def test_write_followup_not_guessed(self):
        with patch("app.graph.main_agent.store.get_session_course", return_value="操作系统原理"):
            self.assertIsNone(_followup_intent("那再加一章呢", "s1"))

    def test_long_message_not_followup(self):
        with patch("app.graph.main_agent.store.get_session_course", return_value="操作系统原理"):
            self.assertIsNone(_followup_intent("那课件呢" + "，另外帮我把下学期的教学计划也整理一份出来", "s1"))

    def test_route_node_uses_followup(self):
        state = {"message": "那课件呢", "session_id": "s1"}
        with patch("app.graph.main_agent.store.get_session_course", return_value="操作系统原理"):
            out = route_node(state)
        self.assertEqual(out["route"]["kind"], "action")
        self.assertEqual(out["route"]["tool"], "courseware.list")
        self.assertTrue(out["route"].get("followup"))


if __name__ == "__main__":
    unittest.main()
