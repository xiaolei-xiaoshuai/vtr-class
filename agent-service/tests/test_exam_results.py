"""考试成绩统计（exam.results）的测试。

覆盖：yaml 工具 / 路由 / 考试标题解析 / 回复文案。
不依赖 VTR 服务与真实模型：所有接口调用都用 mock 顶掉。
"""

import unittest
from unittest.mock import patch


EXAMS = [
    {"id": 1, "title": "P10成绩统计演示考试", "courseId": 10, "status": "PUBLISHED", "totalScore": 100},
    {"id": 2, "title": "期中考试", "courseId": 10, "status": "PUBLISHED", "totalScore": 100},
    {"id": 3, "title": "期末考试", "courseId": 11, "status": "PUBLISHED", "totalScore": 100},
]


class ExamResultsToolsTest(unittest.TestCase):
    def setUp(self):
        from app.tools.registry import load_tools

        self.tools = load_tools()

    def test_tool_loaded(self):
        self.assertIn("exam.results", self.tools)

    def test_risk_and_path(self):
        spec = self.tools["exam.results"]
        self.assertEqual(spec.risk, "R0")
        self.assertEqual(spec.path, "/api/exams/{id}/results")
        self.assertEqual(spec.method, "GET")


class ExamResultsRoutingTest(unittest.TestCase):
    def _route(self, text: str) -> dict:
        from app.routing.router import route

        return route(text)

    def test_results_with_course(self):
        for text in (
            "《数据结构演示课》的考试成绩统计",
            "《数据结构演示课》的及格率",
            "《数据结构演示课》的得分率",
            "《数据结构演示课》的考试平均分",
            "《数据结构演示课》的最低分",
        ):
            result = self._route(text)
            self.assertEqual(result["kind"], "action", text)
            self.assertEqual(result["tool"], "exam.results", text)
            self.assertEqual(result["args"].get("courseName"), "数据结构演示课", text)

    def test_list_not_stolen(self):
        result = self._route("《数据结构演示课》有哪些考试")
        self.assertEqual(result["tool"], "exam.list")

    def test_exam_title_respected(self):
        result = self._route("《数据结构演示课》的期中考试谁考得最好")
        self.assertEqual(result["tool"], "exam.results")
        self.assertEqual(result["args"].get("examTitle"), "期中考试")

    def test_workbench_not_hijacked(self):
        result = self._route("工作台高一(3)班的考试成绩")
        self.assertEqual(result["tool"], "workbench.class_overview")

    def test_assignment_submissions_not_hijacked(self):
        result = self._route("关于作业提交的正确率统计")
        self.assertEqual(result["tool"], "assignment.submissions")

    def test_clarify_without_course(self):
        for text in ("考试平均分", "这次考试最高分是多少"):
            result = self._route(text)
            self.assertEqual(result["kind"], "clarify", text)


class ExamResolutionTest(unittest.TestCase):
    def test_resolves_by_title(self):
        from app.graph.main_agent import _resolve_exam

        state = {"token": "t0k"}
        args = {"examTitle": "期中考试"}
        with patch("app.graph.main_agent.call_tool", return_value=EXAMS):
            resolved = _resolve_exam(state, args)

        self.assertEqual(resolved, 2)
        self.assertEqual(args["id"], 2)

    def test_missing_title_lists_choices(self):
        from app.graph.main_agent import _resolve_exam

        state = {"token": "t0k"}
        with patch("app.graph.main_agent.call_tool", return_value=EXAMS):
            resolved = _resolve_exam(state, {})

        self.assertIsNone(resolved)
        self.assertEqual(state["status"], "DONE")
        self.assertIn("期中考试", state["reply"])

    def test_title_not_found(self):
        from app.graph.main_agent import _resolve_exam

        state = {"token": "t0k"}
        with patch("app.graph.main_agent.call_tool", return_value=EXAMS):
            resolved = _resolve_exam(state, {"examTitle": "月考"})

        self.assertIsNone(resolved)
        self.assertIn("没找到", state["reply"])

    def test_title_ambiguous_lists_choices(self):
        from app.graph.main_agent import _resolve_exam

        duplicated = [
            {"id": 11, "title": "期中考试", "courseId": 10},
            {"id": 12, "title": "期中考试", "courseId": 11},
        ]
        state = {"token": "t0k"}
        with patch("app.graph.main_agent.call_tool", return_value=duplicated):
            resolved = _resolve_exam(state, {"examTitle": "期中考试"})

        self.assertIsNone(resolved)
        self.assertEqual(state["status"], "DONE")
        self.assertIn("2 场考试", state["reply"])


class ExamResultsReplyTest(unittest.TestCase):
    def _reply(self, data, args=None):
        from app.graph.main_agent import _compose_reply

        state = {"action": {"tool": "exam.results", "args": args or {}}, "result": data, "results": []}
        return _compose_reply(state)

    def test_reply_reports_summary(self):
        info = {
            "exam": {
                "examTitle": "P10成绩统计演示考试",
                "totalScore": 100,
                "studentCount": 4,
                "average": 61,
                "max": 80,
                "min": 40,
                "passRate": 50,
                "distribution": {"0-59": 2, "60-74": 1, "75-89": 1, "90-100": 0},
                "questionStats": [
                    {"questionId": 1, "title": "第1题", "sortOrder": 1, "correctRate": 50.0},
                    {"questionId": 2, "title": "第2题", "sortOrder": 2, "correctRate": 80.0},
                ],
                "students": [
                    {"studentId": 53, "percent": 80, "status": "SUBMITTED"},
                    {"studentId": 54, "percent": 70, "status": "SUBMITTED"},
                    {"studentId": 55, "percent": 55, "status": "SUBMITTED"},
                    {"studentId": 56, "percent": 40, "status": "SUBMITTED"},
                ],
            }
        }
        text = self._reply(info, {"examTitle": "P10成绩统计演示考试"})
        self.assertIn("共 4 人参与", text)
        self.assertIn("平均 61 分", text)
        self.assertIn("最高 80", text)
        self.assertIn("最低 40", text)
        self.assertIn("及格率 50%", text)
        self.assertIn("0-59 段 2 人", text)

    def test_reply_empty_when_no_students(self):
        info = {"exam": {"examTitle": "P10成绩统计演示考试", "studentCount": 0}}
        text = self._reply(info, {})
        self.assertIn("还没有学生提交答卷", text)


class ExamBuilderWhitelistTest(unittest.TestCase):
    def test_course_builder_may_use_exam_results(self):
        from app.guard.tool_policy import tool_allowed

        ok, reason = tool_allowed("course-builder", "exam.results")
        self.assertTrue(ok, reason)

    def test_other_agents_cannot_use_exam_results(self):
        from app.guard.tool_policy import tool_allowed

        for agent_id in ("assignment-builder", "class-builder", "workbench-builder"):
            ok, _ = tool_allowed(agent_id, "exam.results")
            self.assertFalse(ok, agent_id)


if __name__ == "__main__":
    unittest.main()
