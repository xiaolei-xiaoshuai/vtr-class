"""作业批改（P10）的测试。

覆盖：yaml 工具 / 路由 / 作业标题解析 / 学生名 → 最近一次提交 / 写后回读 / 回复文案。
不依赖 VTR 服务与真实模型：所有接口调用都用 mock 顶掉。
"""

import unittest
from unittest.mock import patch


ASSIGNMENTS = [
    {"id": 11, "title": "实验一", "courseId": 10, "classroomId": 1},
    {"id": 12, "title": "实验二", "courseId": 10, "classroomId": 1},
    {"id": 13, "title": "实验一（补考）", "courseId": 11, "classroomId": 2},
]

SUBMISSIONS = [
    {
        "id": 101,
        "assignmentId": 11,
        "assignmentTitle": "实验一",
        "studentId": 53,
        "studentName": "张三",
        "status": "PENDING",
        "autoTestScore": 60,
        "manualReviewScore": None,
        "totalScore": 60,
        "submittedAt": "2026-11-20T10:00:00",
    },
    {
        "id": 102,
        "assignmentId": 11,
        "assignmentTitle": "实验一",
        "studentId": 53,
        "studentName": "张三",
        "status": "SUBMITTED",
        "autoTestScore": 70,
        "manualReviewScore": None,
        "totalScore": 70,
        "submittedAt": "2026-11-21T09:00:00",
    },
    {
        "id": 103,
        "assignmentId": 11,
        "assignmentTitle": "实验一",
        "studentId": 54,
        "studentName": "李四",
        "status": "GRADED",
        "autoTestScore": 80,
        "manualReviewScore": 10,
        "totalScore": 90,
        "submittedAt": "2026-11-20T12:00:00",
    },
]


class AssignmentReviewToolsTest(unittest.TestCase):
    def setUp(self):
        from app.tools.registry import load_tools

        self.tools = load_tools()

    def test_tools_loaded(self):
        self.assertIn("assignment.submissions", self.tools)
        self.assertIn("assignment.review", self.tools)

    def test_risk_levels(self):
        self.assertEqual(self.tools["assignment.submissions"].risk, "R0")
        self.assertEqual(self.tools["assignment.review"].risk, "R2")

    def test_paths_and_params(self):
        submissions = self.tools["assignment.submissions"]
        self.assertEqual(submissions.path, "/api/assignments/{assignmentId}/submissions/all")
        self.assertIn("assignmentId", submissions.required)

        review = self.tools["assignment.review"]
        self.assertEqual(review.path, "/api/submissions/{submissionId}/review")
        self.assertEqual(review.method, "POST")
        self.assertIn("score", review.body)
        self.assertNotIn("studentName", review.body)  # 学生名只是解析线索，不发给后端


class AssignmentReviewRoutingTest(unittest.TestCase):
    def _route(self, text: str) -> dict:
        from app.routing.router import route

        return route(text)

    def test_submissions(self):
        result = self._route("作业《实验一》交了多少人，谁还没交")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "assignment.submissions")
        self.assertEqual(result["args"].get("assignmentTitle"), "实验一")

    def test_review_with_comment(self):
        result = self._route("批改作业《实验一》里张三的提交，给 88 分，评语：思路清晰")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "assignment.review")
        self.assertEqual(result["args"].get("assignmentTitle"), "实验一")
        self.assertEqual(result["args"].get("studentName"), "张三")
        self.assertEqual(result["args"].get("score"), 88)
        self.assertEqual(result["args"].get("comment"), "思路清晰")

    def test_review_score_only(self):
        result = self._route("给张三的提交打 90 分")
        self.assertEqual(result["tool"], "assignment.review")
        self.assertEqual(result["args"].get("studentName"), "张三")
        self.assertEqual(result["args"].get("score"), 90)

    def test_title_with_review_word_is_not_review(self):
        # 作业标题本身就叫「批改演示作业」时，「查成绩」不能变成「要批改」
        result = self._route("作业《P10批改演示作业》的成绩")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "assignment.submissions")
        self.assertEqual(result["args"].get("assignmentTitle"), "P10批改演示作业")

    def test_scoring_rule_question_is_not_review(self):
        result = self._route("《P10批改演示作业》的评分标准是什么")
        self.assertNotEqual(result.get("tool"), "assignment.review")

    def test_review_progress_goes_to_submissions(self):
        result = self._route("批改进度")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "assignment.submissions")

    def test_review_with_course_uses_second_title(self):
        result = self._route("在《数据结构演示课》里批改作业《实验一》，给张三 88 分")
        self.assertEqual(result["tool"], "assignment.review")
        self.assertEqual(result["args"].get("assignmentTitle"), "实验一")

    def test_review_clarify_without_student(self):
        result = self._route("帮我批改作业")
        self.assertEqual(result["kind"], "clarify")

    def test_review_clarify_without_score(self):
        result = self._route("批改作业《实验一》里张三的提交")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("多少分", result["reply"])

    def test_template_not_hijacked(self):
        # 裸「评语」仍然走工作台模板，不要被作业批改规则抢走
        result = self._route("给《数据结构演示课》的学生写评语")
        self.assertEqual(result["tool"], "workbench.comments")

    def test_workbench_assignment_not_hijacked(self):
        result = self._route("工作台高一(3)班作业交了多少")
        self.assertEqual(result["tool"], "workbench.class_overview")

    def test_student_submit_still_unsupported_for_teacher(self):
        result = self._route("学生交作业")
        self.assertEqual(result["kind"], "help")
        self.assertIn("不能代学生提交", result["reply"])


class AssignmentResolutionTest(unittest.TestCase):
    def test_assignment_resolves_by_title(self):
        from app.graph.main_agent import _resolve_assignment

        state = {"token": "t0k"}
        args = {"assignmentTitle": "实验二"}
        with patch("app.graph.main_agent.call_tool", return_value={"list": ASSIGNMENTS, "total": 3}):
            resolved = _resolve_assignment(state, args)

        self.assertEqual(resolved, 12)
        self.assertEqual(args["assignmentId"], 12)
        self.assertEqual(state["assignmentTitle"], "实验二")

    def test_assignment_missing_title_lists_choices(self):
        from app.graph.main_agent import _resolve_assignment

        state = {"token": "t0k"}
        with patch("app.graph.main_agent.call_tool", return_value={"list": ASSIGNMENTS, "total": 3}):
            resolved = _resolve_assignment(state, {})

        self.assertIsNone(resolved)
        self.assertEqual(state["status"], "DONE")
        self.assertIn("实验一", state["reply"])

    def test_assignment_title_not_found(self):
        from app.graph.main_agent import _resolve_assignment

        state = {"token": "t0k"}
        with patch("app.graph.main_agent.call_tool", return_value={"list": ASSIGNMENTS, "total": 3}):
            resolved = _resolve_assignment(state, {"assignmentTitle": "实验九"})

        self.assertIsNone(resolved)
        self.assertIn("没找到", state["reply"])

    def test_assignment_ambiguous_title_asks(self):
        from app.graph.main_agent import _resolve_assignment

        duplicated = [
            {"id": 21, "title": "实验一", "courseId": 10},
            {"id": 22, "title": "实验一", "courseId": 11},
        ]
        state = {"token": "t0k"}
        with patch("app.graph.main_agent.call_tool", return_value={"list": duplicated, "total": 2}):
            resolved = _resolve_assignment(state, {"assignmentTitle": "实验一"})

        self.assertIsNone(resolved)
        self.assertEqual(state["status"], "DONE")
        self.assertIn("2 份作业", state["reply"])

    def test_submission_picks_latest_attempt(self):
        from app.graph.main_agent import _resolve_submission

        state = {"token": "t0k", "assignmentTitle": "实验一"}
        args = {"assignmentId": 11, "studentName": "张三"}
        with patch(
            "app.graph.main_agent.call_tool",
            return_value={"list": SUBMISSIONS, "total": len(SUBMISSIONS)},
        ):
            resolved = _resolve_submission(state, args)

        self.assertEqual(resolved, 102)  # 11-21 的那次更新
        self.assertEqual(args["submissionId"], 102)

    def test_submission_missing_student_says_who_submitted(self):
        from app.graph.main_agent import _resolve_submission

        state = {"token": "t0k", "assignmentTitle": "实验一"}
        with patch(
            "app.graph.main_agent.call_tool",
            return_value={"list": SUBMISSIONS, "total": len(SUBMISSIONS)},
        ):
            resolved = _resolve_submission(state, {"assignmentId": 11, "studentName": "王五"})

        self.assertIsNone(resolved)
        self.assertIn("张三", state["reply"])


class AssignmentPrepareActionTest(unittest.TestCase):
    def test_prepare_review_fills_ids(self):
        from app.graph.main_agent import _prepare_action

        state = {"token": "t0k"}

        def fake_call(spec, args, token):
            if spec.name == "assignment.list":
                return {"list": ASSIGNMENTS, "total": 3}
            if spec.name == "assignment.submissions":
                return {"list": SUBMISSIONS, "total": len(SUBMISSIONS)}
            raise AssertionError(spec.name)

        with patch("app.graph.main_agent.call_tool", side_effect=fake_call):
            prepared = _prepare_action(
                state,
                "assignment.review",
                {"assignmentTitle": "实验一", "studentName": "张三", "score": 88},
            )

        self.assertIsNotNone(prepared)
        self.assertEqual(prepared["assignmentId"], 11)
        self.assertEqual(prepared["submissionId"], 102)
        self.assertEqual(prepared["score"], 88)

    def test_prepare_submissions_resolves_assignment(self):
        from app.graph.main_agent import _prepare_action

        state = {"token": "t0k"}
        with patch("app.graph.main_agent.call_tool", return_value={"list": ASSIGNMENTS, "total": 3}):
            prepared = _prepare_action(
                state, "assignment.submissions", {"assignmentTitle": "实验二"}
            )

        self.assertIsNotNone(prepared)
        self.assertEqual(prepared["assignmentId"], 12)


class AssignmentReviewReplyTest(unittest.TestCase):
    def _reply(self, tool, data, args=None):
        from app.graph.main_agent import _compose_reply

        state = {"action": {"tool": tool, "args": args or {}}, "result": data, "results": []}
        return _compose_reply(state)

    def test_review_reply_reports_manual_and_total(self):
        text = self._reply(
            "assignment.review",
            {
                "assignmentTitle": "实验一",
                "studentName": "张三",
                "manualReviewScore": 10,
                "autoTestScore": 80,
                "totalScore": 90,
                "status": "GRADED",
                "comment": "思路清晰",
                "verified": True,
            },
            {"studentName": "张三", "score": 10},
        )
        self.assertIn("已批改", text)
        self.assertIn("人工分 10", text)
        self.assertIn("总分 90", text)
        self.assertIn("自动分 80", text)
        self.assertIn("思路清晰", text)

    def test_review_reply_honest_when_unverified(self):
        text = self._reply(
            "assignment.review",
            {"manualReviewScore": 88, "verified": False},
            {"studentName": "张三", "score": 88},
        )
        self.assertIn("回读没对上", text)
        self.assertNotIn("已回读确认", text)

    def test_submissions_reply_latest_per_student(self):
        text = self._reply(
            "assignment.submissions",
            {"list": SUBMISSIONS, "total": len(SUBMISSIONS)},
            {"assignmentTitle": "实验一"},
        )
        self.assertIn("收到 3 份提交", text)
        self.assertIn("2 名学生", text)
        self.assertIn("已评分 1 人", text)
        self.assertIn("张三", text)
        # 张三只显示最近一次（70 分），不把 60 分那份也算成一个人
        self.assertIn("总分 70", text)
        self.assertNotIn("总分 60", text)

    def test_submissions_reply_empty(self):
        text = self._reply("assignment.submissions", {"list": [], "total": 0}, {})
        self.assertIn("还没有提交记录", text)


class AssignmentBuilderWhitelistTest(unittest.TestCase):
    def test_assignment_builder_may_review(self):
        from app.guard.tool_policy import tool_allowed

        for name in ("assignment.submissions", "assignment.review"):
            ok, reason = tool_allowed("assignment-builder", name)
            self.assertTrue(ok, f"{name}: {reason}")

    def test_other_agents_cannot_review(self):
        from app.guard.tool_policy import tool_allowed

        for agent_id in ("course-builder", "class-builder", "workbench-builder"):
            ok, _ = tool_allowed(agent_id, "assignment.review")
            self.assertFalse(ok, agent_id)


if __name__ == "__main__":
    unittest.main()
