"""P3：工作台 6 高频模板 + ai.list/ai.review 路由。"""
from __future__ import annotations

import unittest

from app.routing.router import route


class WorkbenchRouteTest(unittest.TestCase):
    def test_lesson_plan(self):
        result = route("帮我写《数据结构演示课》的教案")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "workbench.lesson_plan")
        self.assertEqual(result["args"]["courseName"], "数据结构演示课")
        self.assertIn("message", result["args"])

    def test_ppt_outline(self):
        result = route("出一份《操作系统原理》的课件大纲")
        self.assertEqual(result["tool"], "workbench.ppt_outline")
        self.assertEqual(result["args"]["courseName"], "操作系统原理")

    def test_homework(self):
        result = route("出一份《数据结构演示课》的二叉树分层作业")
        self.assertEqual(result["tool"], "workbench.homework")
        self.assertEqual(result["args"]["courseName"], "数据结构演示课")
        # 不能被 assignment.list 抢
        self.assertNotEqual(result["tool"], "assignment.list")

    def test_reflection(self):
        result = route("写一篇《操作系统原理》的教学反思：讲内存管理太赶")
        self.assertEqual(result["tool"], "workbench.reflection")
        self.assertEqual(result["args"]["courseName"], "操作系统原理")

    def test_summary(self):
        result = route("帮我写《数据结构演示课》的教学总结")
        self.assertEqual(result["tool"], "workbench.summary")
        self.assertEqual(result["args"]["courseName"], "数据结构演示课")

    def test_comments(self):
        result = route("给《操作系统原理》的学生写评语")
        self.assertEqual(result["tool"], "workbench.comments")
        self.assertEqual(result["args"]["courseName"], "操作系统原理")

    def test_missing_course_clarifies(self):
        result = route("帮我写一份教案")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("哪门课", result["reply"])

    def test_not_hijacked_by_assignment(self):
        self.assertEqual(route("我布置了哪些作业")["tool"], "assignment.list")
        self.assertEqual(route("在《数据结构演示课》的 1 班布置作业《实验一》，下周五截止")["tool"], "assignment.create")
        self.assertEqual(route("把《操作系统原理》的章节都看一下")["tool"], "chapter.list")
        self.assertEqual(route("帮我建一门《编译原理》")["tool"], "course.create")

    def test_other_workbench_not_handled(self):
        # 没接的 18 个模板不应命中
        self.assertNotEqual(route("帮我做一份调座位方案").get("tool"), "workbench.lesson_plan")
        self.assertNotEqual(route("帮我写一份值日表").get("tool"), "workbench.lesson_plan")

    def test_ai_list(self):
        result = route("《数据结构演示课》下有哪些 AI 产物")
        self.assertEqual(result["tool"], "ai.list")
        self.assertEqual(result["args"]["courseName"], "数据结构演示课")

    def test_ai_list_missing_course_clarifies(self):
        result = route("查产物")
        self.assertEqual(result["kind"], "clarify")

    def test_ai_retrieve(self):
        result = route("检索《数据结构演示课》里关于二叉树的讲解")
        self.assertEqual(result["tool"], "ai.retrieve")
        self.assertEqual(result["args"]["courseName"], "数据结构演示课")
        self.assertEqual(result["args"]["query"], "二叉树")

    def test_ai_retrieve_strips_wrapper_words(self):
        for text, expected in (
            ("查教材《操作系统原理》里内存管理的片段", "内存管理"),
            ("帮我找依据《数据结构演示课》二叉树遍历", "二叉树遍历"),
            ("检索《数据结构演示课》里关于排序的内容", "排序"),
        ):
            result = route(text)
            self.assertEqual(result["tool"], "ai.retrieve", text)
            self.assertEqual(result["args"]["query"], expected, text)

    def test_ai_retrieve_missing_course_clarifies(self):
        result = route("检索一下二叉树")
        self.assertEqual(result["kind"], "clarify")


if __name__ == "__main__":
    unittest.main()
