"""回复里的核对入口：写操作 / 统计要能点进对应页面。"""
from __future__ import annotations

import unittest

from app.graph.main_agent import _compose_reply
from app.links import target_for, verify_line, verify_line_for_results


class TargetTest(unittest.TestCase):
    def test_course_create_links_to_course_page(self):
        target = target_for("course.create", {"courseName": "数据结构演示课"}, {"courseId": 10, "verified": True})
        self.assertEqual(target[1], "/courseware?courseId=10")
        self.assertIn("数据结构演示课", target[0])

    def test_chapter_create_links_to_course_page(self):
        target = target_for(
            "chapter.create",
            {"courseName": "数据结构演示课", "title": "第 7 章"},
            {"chapterId": 99, "courseId": 10, "verified": True},
        )
        self.assertEqual(target[1], "/courseware?courseId=10")

    def test_assignment_links_keep_course_filter(self):
        target = target_for("assignment.create", {"courseId": 10, "title": "实验一"}, {"verified": True})
        self.assertEqual(target[1], "/assignments?courseId=10")

    def test_workbench_has_no_dead_link(self):
        # 教师工作台页面已删除，不能再给用户一个跳 404 的核对入口
        target = target_for("workbench.class_create", {"name": "高一(8)班"}, {"id": 31})
        self.assertIsNone(target)

    def test_unknown_tool_has_no_link(self):
        self.assertIsNone(target_for("course.list", {}, []))
        self.assertEqual(verify_line("course.list", {}, []), "")

    def test_exam_results_links_to_course(self):
        target = target_for("exam.results", {"courseId": 10, "courseName": "数据结构演示课"}, {})
        self.assertEqual(target[1], "/courseware?courseId=10")

    def test_batch_links_are_deduped(self):
        results = [
            {"tool": "chapter.create", "args": {"courseName": "A"}, "data": {"chapterId": 1, "courseId": 10}},
            {"tool": "courseware.create", "args": {"courseName": "A"}, "data": {"coursewareId": 2, "courseId": 10}},
            {"tool": "workbench.class_create", "args": {"name": "B"}, "data": {"id": 3}},
        ]
        text = verify_line_for_results(results)
        self.assertEqual(text.count("/courseware?courseId=10"), 1)
        self.assertNotIn("/workbench", text)


class ReplyLinkTest(unittest.TestCase):
    def _state(self, tool, args, result):
        return {"action": {"tool": tool, "args": args}, "result": result, "results": [], "status": "DONE"}

    def test_chapter_reply_contains_clickable_link(self):
        reply = _compose_reply(
            self._state(
                "chapter.create",
                {"courseName": "数据结构演示课", "title": "第 7 章", "courseId": 10},
                {"chapterId": 99, "courseId": 10, "verified": True},
            )
        )
        self.assertIn("已添加章节", reply)
        self.assertIn("[在《数据结构演示课》课程页查看章节](/courseware?courseId=10)", reply)

    def test_course_reply_contains_link_even_when_verify_missed(self):
        reply = _compose_reply(
            self._state("course.create", {"courseName": "新课"}, {"courseId": 12, "verified": False})
        )
        self.assertIn("建议去课程页核对", reply)
        self.assertIn("[打开《新课》课程页](/courseware?courseId=12)", reply)

    def test_error_reply_has_no_link(self):
        reply = _compose_reply(
            {
                "action": {"tool": "chapter.create", "args": {"courseName": "A"}},
                "result": None,
                "results": [],
                "error": {"message": "课程不存在", "retryable": False},
            }
        )
        self.assertIn("数据没有被改动", reply)
        self.assertNotIn("核对入口", reply)


if __name__ == "__main__":
    unittest.main()
