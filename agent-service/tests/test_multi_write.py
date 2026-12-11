"""跨域写编排：一句话建课 + 加章 + 布置作业，一张确认卡、顺序执行。"""
from __future__ import annotations

import unittest

from app.graph.main_agent import _prepare_action
from app.routing.router import route


class MultiWriteRouteTest(unittest.TestCase):
    def test_course_chapters_assignment(self):
        result = route(
            "帮我建一门《数据结构实验》，加两章：绪论、线性表，再布置作业《实验一》，下周五截止"
        )
        self.assertEqual(result["kind"], "action")
        self.assertIn("跨域写编排", result["reason"])
        steps = result["steps"]
        self.assertEqual([s["tool"] for s in steps], [
            "course.create", "chapter.create", "chapter.create", "assignment.create",
        ])
        self.assertEqual(steps[1]["args"]["chapterTitle"], "绪论")
        self.assertEqual(steps[2]["args"]["chapterTitle"], "线性表")
        self.assertEqual(steps[3]["args"]["title"], "实验一")
        # 截止时间必须真解析成日期，而不是原样四个字
        self.assertRegex(steps[3]["args"]["deadline"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:00$")

    def test_course_and_assignment_only(self):
        result = route("建《算法分析》，然后布置作业《实验二》，下周五截止")
        steps = result["steps"]
        self.assertEqual([s["tool"] for s in steps], ["course.create", "assignment.create"])
        # 相对日期必须解析成具体的未来 ISO 时间，不能原样把「下周五」塞进参数
        self.assertRegex(steps[1]["args"]["deadline"], r"^\d{4}-\d{2}-\d{2}T23:59:00$")

    def test_missing_deadline_asks_before_confirm(self):
        result = route("帮我建《新课程》，再布置作业《实验一》")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("截止时间", result["reply"])

    def test_single_domain_not_stolen(self):
        self.assertEqual(route("帮我建一门《数据结构》")["tool"], "course.create")
        self.assertEqual(
            route("在《数据结构演示课》里布置作业《实验三》，下周五截止")["tool"],
            "assignment.create",
        )

    def test_chapters_not_greedy(self):
        result = route("建《算法分析》并加一章：递归，然后布置作业《实验二》，下周五截止")
        titles = [s["args"].get("chapterTitle") for s in result["steps"] if s["tool"] == "chapter.create"]
        self.assertEqual(titles, ["递归"])


class MultiWritePrepareTest(unittest.TestCase):
    def test_assignment_defers_course_and_class(self):
        state = {"token": "", "message": ""}
        prepared = _prepare_action(
            state,
            "assignment.create",
            {
                "courseName": "数据结构实验",
                "title": "实验一",
                "deadline": "2026-11-27T23:59:00",
                "className": "数据结构实验 1 班",
            },
            will_create=frozenset({"数据结构实验"}),
        )
        self.assertTrue(prepared["_defer_course"])
        self.assertTrue(prepared["_defer_class"])
        self.assertNotIn("courseId", prepared)

    def test_chapter_defers_course(self):
        state = {"token": "", "message": ""}
        prepared = _prepare_action(
            state,
            "chapter.create",
            {"courseName": "数据结构实验", "chapterTitle": "绪论"},
            will_create=frozenset({"数据结构实验"}),
        )
        self.assertTrue(prepared["_defer_course"])
        self.assertEqual(prepared["title"], "绪论")


if __name__ == "__main__":
    unittest.main()
