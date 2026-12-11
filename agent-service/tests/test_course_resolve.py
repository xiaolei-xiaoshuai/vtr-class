"""课程名解析：全名命中 / 唯一相近 / 多个相近 / 找不到。"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from app.graph.main_agent import _resolve_course
from app.tools.registry import ToolError

COURSES = [
    {"id": 10, "courseName": "数据结构演示课"},
    {"id": 11, "courseName": "操作系统原理"},
    {"id": 12, "courseName": "操作系统实验"},
]


def _state(**extra):
    return {"token": "t", "session_id": "s1", **extra}


class ResolveCourseTest(unittest.TestCase):
    def _resolve(self, name, state=None):
        args = {"courseName": name}
        state = state if state is not None else _state()
        with patch("app.graph.main_agent.get_tool", return_value=object()), patch(
            "app.graph.main_agent.call_tool", return_value=COURSES
        ):
            return _resolve_course(state, args), args, state

    def test_exact_match(self):
        course_id, args, _ = self._resolve("操作系统原理")
        self.assertEqual(course_id, 11)
        self.assertEqual(args["courseName"], "操作系统原理")

    def test_unique_near_match_rewrites_name(self):
        courses = [{"id": 11, "courseName": "操作系统原理"}]
        args = {"courseName": "操作系统"}
        state = _state()
        with patch("app.graph.main_agent.get_tool", return_value=object()), patch(
            "app.graph.main_agent.call_tool", return_value=courses
        ):
            course_id = _resolve_course(state, args)
        self.assertEqual(course_id, 11)
        self.assertEqual(args["courseName"], "操作系统原理")
        self.assertEqual(state["courseName"], "操作系统原理")

    def test_multiple_near_matches_ask_user(self):
        course_id, args, state = self._resolve("操作系统")
        self.assertIsNone(course_id)
        self.assertEqual(args["courseName"], "操作系统")
        self.assertEqual(state["status"], "DONE")
        self.assertIn("操作系统原理", state["reply"])
        self.assertIn("操作系统实验", state["reply"])
        self.assertIn("说全一点", state["reply"])

    def test_not_found(self):
        course_id, _, state = self._resolve("编译原理")
        self.assertIsNone(course_id)
        self.assertIn("找不到", state["reply"])
        self.assertIn("编译原理", state["reply"])

    def test_gather_reports_fuzzy_match_once(self):
        courses = [{"id": 11, "courseName": "操作系统原理"}]
        events: list[dict] = []
        state = _state(emit=events.append)
        with patch("app.graph.main_agent.get_tool", return_value=object()), patch(
            "app.graph.main_agent.call_tool", return_value=courses
        ):
            _resolve_course(state, {"courseName": "操作系统"})
        gathers = [e for e in events if e["event"] == "gather"]
        self.assertEqual(len(gathers), 1)
        self.assertEqual(gathers[0]["matched"], "操作系统原理")
        self.assertEqual(gathers[0]["requested"], "操作系统")

    def test_cache_does_not_refetch_or_reemit(self):
        events: list[dict] = []
        state = _state(emit=events.append, _courses_cache=COURSES)
        with patch("app.graph.main_agent.get_tool", return_value=object()), patch(
            "app.graph.main_agent.call_tool", return_value=COURSES
        ) as call:
            course_id = _resolve_course(state, {"courseName": "操作系统原理"})
        self.assertEqual(course_id, 11)
        call.assert_not_called()
        self.assertEqual([e for e in events if e["event"] == "gather"], [])

    def test_permission_error_is_not_blamed_on_data(self):
        state = _state()
        with patch("app.graph.main_agent.get_tool", return_value=object()), patch(
            "app.graph.main_agent.call_tool",
            side_effect=ToolError("子 Agent course-builder 不允许角色 STUDENT 调用", code=403),
        ):
            result = _resolve_course(state, {"courseName": "操作系统"})
        self.assertIsNone(result)
        self.assertIn("没有权限", state["reply"])
        self.assertNotIn("先建一门课", state["reply"])


if __name__ == "__main__":
    unittest.main()
