"""班级名解析：班级名命中 / 一班 → 1 班 / 用课程名找班 / 多个候选 / 没有班级。"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from app.graph.main_agent import _resolve_class
from app.tools.registry import ToolError

CLASSES = [
    {"id": 1, "className": "数据结构演示课 · 2026 级 1 班", "courseId": 10, "studentCount": 4},
    {"id": 2, "className": "数据结构演示课 · 2026 级 2 班", "courseId": 10, "studentCount": 3},
    {"id": 3, "className": "操作系统原理 · 2026 级 1 班", "courseId": 11, "studentCount": 5},
]

COURSES = [
    {"id": 10, "courseName": "数据结构演示课"},
    {"id": 11, "courseName": "操作系统原理"},
]


def _state(**extra):
    return {"token": "t", "session_id": "s1", **extra}


def _fake_call(spec, args, token):
    name = getattr(spec, "name", "")
    if name == "course.list":
        return COURSES
    return {"list": CLASSES, "total": len(CLASSES)}


class ResolveClassTest(unittest.TestCase):
    def _resolve(self, name, state=None):
        args = {"className": name}
        state = state if state is not None else _state()

        class Spec:
            def __init__(self, n):
                self.name = n

        with patch("app.graph.main_agent.get_tool", side_effect=lambda n: Spec(n)), patch(
            "app.graph.main_agent.call_tool", side_effect=_fake_call
        ):
            return _resolve_class(state, args), args, state

    def test_full_name_match(self):
        class_id, _, state = self._resolve("操作系统原理 · 2026 级 1 班")
        self.assertEqual(class_id, 3)
        self.assertEqual(state["className"], "操作系统原理 · 2026 级 1 班")
        self.assertEqual(state["classId"], 3)

    def test_chinese_numeral(self):
        class_id, _, state = self._resolve("一班")
        # 两个"1 班"都命中 → 不猜，列候选
        self.assertIsNone(class_id)
        self.assertIn("2 个教学班", state["reply"])

    def test_unique_numeral(self):
        only = [{"id": 1, "className": "数据结构演示课 · 2026 级 1 班", "courseId": 10}]
        args = {"className": "一班"}
        state = _state()
        with patch("app.graph.main_agent.get_tool", return_value=object()), patch(
            "app.graph.main_agent.call_tool", return_value={"list": only}
        ):
            class_id = _resolve_class(state, args)
        self.assertEqual(class_id, 1)

    def test_course_name_finds_class(self):
        class_id, _, state = self._resolve("操作系统原理")
        self.assertEqual(class_id, 3)
        self.assertIn("操作系统原理", state["className"])

    def test_not_found_lists_candidates(self):
        class_id, _, state = self._resolve("编译原理")
        self.assertIsNone(class_id)
        self.assertIn("没找到", state["reply"])
        self.assertIn("数据结构演示课", state["reply"])

    def test_no_classes(self):
        args = {"className": "一班"}
        state = _state()
        with patch("app.graph.main_agent.get_tool", return_value=object()), patch(
            "app.graph.main_agent.call_tool", return_value={"list": [], "total": 0}
        ):
            class_id = _resolve_class(state, args)
        self.assertIsNone(class_id)
        self.assertIn("还没有教学班", state["reply"])

    def test_permission_error_is_explained(self):
        args = {"className": "一班"}
        state = _state()
        with patch("app.graph.main_agent.get_tool", return_value=object()), patch(
            "app.graph.main_agent.call_tool", side_effect=ToolError("没有权限", code=403)
        ):
            class_id = _resolve_class(state, args)
        self.assertIsNone(class_id)
        self.assertIn("没有权限", state["reply"])


if __name__ == "__main__":
    unittest.main()
