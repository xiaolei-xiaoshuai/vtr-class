"""考试归档（exam.archive）：工具声明 / 路由 / 执行前状态守卫 / 回复 / 回读。

后端事实（ExamController）：
- POST /api/exams/{id}/archive，hasRole('TEACHER')，只能动自己负责的课程；
- 不校验状态：草稿也能归档，但归档后 update / delete 都只认 DRAFT，等于永久锁死；
- 没有「取消归档」端点，归档不可逆。
所以 agent 只在 PUBLISHED 时放行，草稿 / 已归档都在执行前拦住。
不依赖 VTR 服务与真实模型。
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

COURSE = "数据结构演示课"
EXAMS = [
    {"id": 1, "title": "P10成绩统计演示考试", "courseId": 10, "status": "PUBLISHED"},
    {"id": 2, "title": "期中考试", "courseId": 10, "status": "DRAFT"},
    {"id": 4, "title": "组卷验收C", "courseId": 10, "status": "ARCHIVED"},
]


class ExamArchiveToolsTest(unittest.TestCase):
    def setUp(self):
        from app.tools.registry import load_tools

        self.tools = load_tools()

    def test_tool_loaded(self):
        self.assertIn("exam.archive", self.tools)

    def test_spec(self):
        spec = self.tools["exam.archive"]
        self.assertEqual(spec.risk, "R2")
        self.assertEqual(spec.method, "POST")
        self.assertEqual(spec.path, "/api/exams/{id}/archive")
        self.assertEqual(list(spec.required), ["id"])
        self.assertEqual(spec.agent, "course-builder")

    def test_course_builder_allowlist_covers_it(self):
        from app.guard.tool_policy import tool_allowed

        ok, reason = tool_allowed("course-builder", "exam.archive")
        self.assertTrue(ok, reason)


class ExamArchiveRoutingTest(unittest.TestCase):
    def _route(self, text: str) -> dict:
        from app.routing.router import route

        return route(text)

    def test_archive_with_course_and_title(self):
        result = self._route(f"归档《{COURSE}》的考试《期中考试》")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "exam.archive")
        self.assertEqual(
            result["args"], {"courseName": COURSE, "examTitle": "期中考试"}
        )

    def test_archive_without_course_asks_back(self):
        result = self._route("归档考试《期中考试》")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("哪门课", result["reply"])
        self.assertNotIn("tool", result)

    def test_archive_without_title_asks_back(self):
        result = self._route(f"归档《{COURSE}》的考试")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("哪一场", result["reply"])
        self.assertNotIn("tool", result)

    def test_restore_is_still_unsupported(self):
        for text in ("恢复考试《期中考试》", f"恢复《{COURSE}》的考试《期中考试》"):
            result = self._route(text)
            self.assertEqual(result["kind"], "help", text)
            self.assertIn("恢复", result["reply"], text)
            self.assertNotIn("tool", result, text)

    def test_does_not_hijack_other_archives(self):
        self.assertEqual(
            self._route(f"归档课程《{COURSE}》")["tool"], "course.archive"
        )
        self.assertEqual(
            self._route("归档教研活动《集体备课》")["tool"], "activity.archive"
        )
        self.assertEqual(self._route("归档章节《第一章》")["kind"], "help")

    def test_does_not_hijack_exam_delete_or_publish(self):
        deleted = self._route(f"删除《{COURSE}》的考试《期中考试》")
        self.assertEqual(deleted["tool"], "exam.delete")
        published = self._route(f"发布《{COURSE}》的考试《期中考试》")
        self.assertEqual(published["tool"], "exam.publish")


class ExamArchivePrepareTest(unittest.TestCase):
    def _prepare(self, title: str):
        import app.graph.main_agent as ma

        state = {"token": "t0k", "results": []}
        with patch("app.graph.main_agent.call_tool", return_value=EXAMS):
            args = ma._prepare_action(
                state,
                "exam.archive",
                {"courseId": 10, "courseName": COURSE, "examTitle": title},
            )
        return state, args

    def test_published_exam_is_prepared(self):
        state, args = self._prepare("P10成绩统计演示考试")
        self.assertIsNotNone(args)
        self.assertEqual(args["id"], 1)
        self.assertEqual(args["examTitle"], "P10成绩统计演示考试")
        self.assertIn("没有恢复端点", args["_impact"])
        self.assertNotIn("_examStatus", args)

    def test_draft_exam_is_stopped(self):
        state, args = self._prepare("期中考试")
        self.assertIsNone(args)
        self.assertEqual(state["status"], "DONE")
        self.assertIn("草稿", state["reply"])
        self.assertIn("发布", state["reply"])

    def test_archived_exam_is_stopped(self):
        state, args = self._prepare("组卷验收C")
        self.assertIsNone(args)
        self.assertEqual(state["status"], "DONE")
        self.assertIn("已经归档", state["reply"])

    def test_unknown_exam_lists_candidates(self):
        state, args = self._prepare("不存在的考试")
        self.assertIsNone(args)
        self.assertEqual(state["status"], "DONE")
        self.assertIn("没找到考试", state["reply"])
        self.assertIn("P10成绩统计演示考试", state["reply"])


class ExamArchiveReplyTest(unittest.TestCase):
    def _reply(self, data):
        from app.graph.main_agent import _compose_reply

        state = {
            "action": {
                "tool": "exam.archive",
                "args": {"id": 1, "courseId": 10, "courseName": COURSE, "examTitle": "期中考试"},
            },
            "result": data,
            "results": [],
            "examTitle": "期中考试",
        }
        return _compose_reply(state)

    def test_success_reply(self):
        text = self._reply({"examId": 1, "title": "期中考试", "status": "ARCHIVED", "verified": True})
        self.assertIn("已归档考试《期中考试》", text)
        self.assertIn("不能编辑或删除", text)
        self.assertIn("/courseware", text)

    def test_readback_mismatch_reply(self):
        text = self._reply({"examId": 1, "title": "期中考试", "status": "PUBLISHED", "verified": False})
        self.assertIn("回读没确认", text)
        self.assertIn("PUBLISHED", text)


class ExamArchiveVerifyTest(unittest.TestCase):
    def test_verify_expects_archived(self):
        import app.graph.main_agent as ma

        state = {"token": "t0k", "results": []}
        with patch(
            "app.graph.main_agent.call_tool",
            return_value={"id": 1, "title": "期中考试", "status": "ARCHIVED"},
        ):
            payload = ma._verify_exam(state, 1, expect_status="ARCHIVED")
        self.assertTrue(payload["verified"])

    def test_verify_flags_wrong_status(self):
        import app.graph.main_agent as ma

        state = {"token": "t0k", "results": []}
        with patch(
            "app.graph.main_agent.call_tool",
            return_value={"id": 1, "title": "期中考试", "status": "PUBLISHED"},
        ):
            payload = ma._verify_exam(state, 1, expect_status="ARCHIVED")
        self.assertFalse(payload["verified"])


if __name__ == "__main__":
    unittest.main()
