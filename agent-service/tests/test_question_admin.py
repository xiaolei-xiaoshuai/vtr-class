"""题库题目审核 / 归档（管理员）：question.review / question.archive 测试。

覆盖：
- yaml 工具声明（R2 / POST / 单条 agent=admin-builder / 路径与必填参数）
- 路由：「审核通过 / 驳回 / 归档 + 课程 + 第 N 题或题名」→ 对应工具与 args；
  缺课程 / 缺题目 / 缺通过驳回 / 发布新题 都反问或不劫持
- 不抢论坛审核、考试发布、课程归档、题库加题 / 只读
- 参数别名（questionNumber / questionTitle 满足 required id）
- 执行前：教师 / 学生提前拒绝；管理员按课程题库解析真实题目 id
- 写后回读状态（PUBLISHED / REJECTED / ARCHIVED）
- 回复文案 / 核对链接 / 子 Agent 白名单与配置校验
不依赖 VTR 服务与真实模型。
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

COURSE = "数据结构演示课"

QUESTIONS = [
    {"id": 1, "title": "什么是栈", "stem": "什么是栈？", "status": "PUBLISHED"},
    {"id": 2, "title": "什么是队列", "stem": "什么是队列？", "status": "REJECTED"},
    {"id": 3, "title": "什么是图", "stem": "什么是图？", "status": "PUBLISHED"},
]


class QuestionAdminToolsTest(unittest.TestCase):
    def setUp(self):
        from app.tools.registry import load_tools

        self.tools = load_tools()

    def test_review_spec(self):
        spec = self.tools["question.review"]
        self.assertEqual(spec.risk, "R2")
        self.assertEqual(spec.method, "POST")
        self.assertEqual(spec.path, "/api/learning-resources/questions/{id}/review")
        self.assertEqual(spec.agent, "admin-builder")
        self.assertEqual(set(spec.required), {"id", "action"})
        self.assertIn("remark", spec.body)

    def test_archive_spec(self):
        spec = self.tools["question.archive"]
        self.assertEqual(spec.risk, "R2")
        self.assertEqual(spec.method, "POST")
        self.assertEqual(spec.path, "/api/learning-resources/questions/{id}/archive")
        self.assertEqual(spec.agent, "admin-builder")
        self.assertEqual(spec.required, ["id"])


class QuestionAdminRoutingTest(unittest.TestCase):
    def test_approve_by_number(self):
        result = self._route(f"审核通过《{COURSE}》题库里的第 2 题")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "question.review")
        self.assertEqual(result["agent"], "admin-builder")
        self.assertEqual(result["args"]["courseName"], COURSE)
        self.assertEqual(result["args"]["questionNumber"], 2)
        self.assertEqual(result["args"]["action"], "APPROVE")

    def test_reject_with_remark(self):
        result = self._route(f"驳回《{COURSE}》题库里的第 2 题，原因：题干不完整")
        self.assertEqual(result["tool"], "question.review")
        self.assertEqual(result["args"]["action"], "REJECT")
        self.assertEqual(result["args"]["remark"], "题干不完整")

    def test_approve_by_title(self):
        result = self._route(f"审核通过《{COURSE}》题库里的题《什么是栈》")
        self.assertEqual(result["tool"], "question.review")
        self.assertEqual(result["args"]["questionTitle"], "什么是栈")
        self.assertEqual(result["args"]["action"], "APPROVE")

    def test_archive_by_number(self):
        result = self._route(f"归档《{COURSE}》题库里的第 3 题")
        self.assertEqual(result["tool"], "question.archive")
        self.assertEqual(result["args"]["courseName"], COURSE)
        self.assertEqual(result["args"]["questionNumber"], 3)

    def test_reject_without_remark_asks_back(self):
        result = self._route(f"驳回《{COURSE}》题库里的第 2 题")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("原因", result["reply"])

    def test_missing_course_asks_back(self):
        result = self._route("题目审核")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("哪门课", result["reply"])

    def test_missing_question_asks_back(self):
        result = self._route(f"审核一下《{COURSE}》题库里的题")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("哪道题", result["reply"])

    def test_missing_verdict_asks_back(self):
        result = self._route(f"审核《{COURSE}》题库第 2 题")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("通过还是驳回", result["reply"])

    def test_title_after_timu_is_not_course(self):
        result = self._route("审核通过题目《什么是栈》")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("哪门课", result["reply"])

    def test_teacher_still_gets_action_then_prepare_blocks(self):
        """权限不在路由判断（和论坛 / 公告一致）；执行前按角色提前说清。"""
        result = self._route(f"审核通过《{COURSE}》题库第 2 题", role="TEACHER")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "question.review")

    def _route(self, text: str, role: str | None = None) -> dict:
        from app.routing.router import route

        return route(text, role=role)


class QuestionAdminNoHijackTest(unittest.TestCase):
    def _route(self, text: str) -> dict:
        from app.routing.router import route

        return route(text)

    def test_forum_audit_stays_forum(self):
        result = self._route("审核通过论坛帖子《第一次教研活动复盘》")
        self.assertEqual(result["tool"], "forum.audit")

    def test_exam_publish_stays_exam(self):
        result = self._route(f"发布《{COURSE}》的考试《期中考试》")
        self.assertEqual(result["tool"], "exam.publish")

    def test_course_archive_stays_course(self):
        result = self._route(f"归档课程《{COURSE}》")
        self.assertEqual(result["tool"], "course.archive")

    def test_question_create_stays_create(self):
        for text in (
            f"在《{COURSE}》的题库里加一道题",
            f"发布一道新题到《{COURSE}》题库",
        ):
            result = self._route(text)
            self.assertEqual(result["tool"], "question.create", text)

    def test_question_read_stays_read(self):
        result = self._route(f"《{COURSE}》题库里有哪些题")
        self.assertEqual(result["tool"], "question.list")


class QuestionAdminArgsTest(unittest.TestCase):
    def test_number_satisfies_required_id(self):
        from app.tools.registry import get_tool, missing_required

        spec = get_tool("question.review")
        self.assertEqual(
            missing_required(
                spec,
                {"courseName": COURSE, "questionNumber": 2, "action": "APPROVE"},
            ),
            [],
        )

    def test_archive_number_satisfies_required_id(self):
        from app.tools.registry import get_tool, missing_required

        spec = get_tool("question.archive")
        self.assertEqual(
            missing_required(spec, {"courseName": COURSE, "questionNumber": 3}),
            [],
        )

    def test_normalize_keeps_question_aliases(self):
        from app.tools.registry import get_tool, normalize_args

        spec = get_tool("question.review")
        args = normalize_args(
            spec,
            {"courseName": COURSE, "questionTitle": "什么是栈", "action": "APPROVE"},
        )
        self.assertEqual(args["questionTitle"], "什么是栈")
        self.assertEqual(args["action"], "APPROVE")


class QuestionAdminPrepareTest(unittest.TestCase):
    def _state(self, role: str = "ADMIN"):
        return {"token": "t", "results": [], "role": role}

    def test_teacher_blocked_before_confirmation(self):
        import app.graph.main_agent as ma

        state = self._state("TEACHER")
        prepared = ma._prepare_action(
            state, "question.review", {"courseName": COURSE, "questionNumber": 2, "action": "APPROVE"}
        )
        self.assertIsNone(prepared)
        self.assertEqual(state["status"], "DONE")
        self.assertIn("管理员", state["reply"])
        self.assertIn("没有执行", state["reply"])

    def test_student_blocked_before_confirmation(self):
        import app.graph.main_agent as ma

        state = self._state("STUDENT")
        prepared = ma._prepare_action(
            state, "question.archive", {"courseName": COURSE, "questionNumber": 2}
        )
        self.assertIsNone(prepared)
        self.assertIn("管理员", state["reply"])

    def test_admin_resolves_question_id(self):
        import app.graph.main_agent as ma

        state = self._state()
        with patch.object(ma, "_resolve_course", return_value=10):
            with patch("app.graph.main_agent.call_tool", return_value=QUESTIONS):
                prepared = ma._prepare_action(
                    state,
                    "question.review",
                    {"courseName": COURSE, "questionNumber": 2, "action": "APPROVE"},
                )
        self.assertIsNotNone(prepared)
        self.assertEqual(prepared["id"], 2)
        self.assertEqual(prepared["courseId"], 10)
        self.assertEqual(state["questionTitle"], "什么是队列")

    def test_admin_archive_resolves_by_title(self):
        import app.graph.main_agent as ma

        state = self._state()
        with patch.object(ma, "_resolve_course", return_value=10):
            with patch("app.graph.main_agent.call_tool", return_value=QUESTIONS):
                prepared = ma._prepare_action(
                    state,
                    "question.archive",
                    {"courseName": COURSE, "questionTitle": "什么是图"},
                )
        self.assertIsNotNone(prepared)
        self.assertEqual(prepared["id"], 3)

    def test_unknown_question_blocks(self):
        import app.graph.main_agent as ma

        state = self._state()
        with patch.object(ma, "_resolve_course", return_value=10):
            with patch("app.graph.main_agent.call_tool", return_value=QUESTIONS):
                prepared = ma._prepare_action(
                    state,
                    "question.review",
                    {"courseName": COURSE, "questionNumber": 9, "action": "APPROVE"},
                )
        self.assertIsNone(prepared)
        self.assertEqual(state["status"], "DONE")
        self.assertIn("第 9 题", state["reply"])

    def test_missing_course_blocks(self):
        import app.graph.main_agent as ma

        state = self._state()

        def failing_resolve(state, args, **kwargs):
            state["reply"] = f"找不到名为《{args.get('courseName')}》的课程。"
            state["status"] = "DONE"
            return None

        with patch.object(ma, "_resolve_course", side_effect=failing_resolve):
            prepared = ma._prepare_action(
                state, "question.review", {"courseName": "没有这门课", "questionNumber": 1}
            )
        self.assertIsNone(prepared)
        self.assertIn("没有这门课", state["reply"])


class QuestionAdminVerifyTest(unittest.TestCase):
    def _state(self):
        return {"token": "t", "results": []}

    def test_verify_published(self):
        from app.graph.main_agent import _verify_question_status

        state = self._state()
        with patch("app.graph.main_agent.call_tool", return_value=QUESTIONS):
            payload = _verify_question_status(state, 3, 10, expect_status="PUBLISHED")
        self.assertTrue(payload["verified"])
        self.assertEqual(payload["status"], "PUBLISHED")
        self.assertEqual(payload["title"], "什么是图")

    def test_verify_rejected(self):
        from app.graph.main_agent import _verify_question_status

        state = self._state()
        with patch("app.graph.main_agent.call_tool", return_value=QUESTIONS):
            payload = _verify_question_status(state, 2, 10, expect_status="REJECTED")
        self.assertTrue(payload["verified"])

    def test_verify_status_mismatch(self):
        from app.graph.main_agent import _verify_question_status

        state = self._state()
        with patch("app.graph.main_agent.call_tool", return_value=QUESTIONS):
            payload = _verify_question_status(state, 1, 10, expect_status="ARCHIVED")
        self.assertFalse(payload["verified"])
        self.assertEqual(payload["status"], "PUBLISHED")

    def test_verify_missing_question(self):
        from app.graph.main_agent import _verify_question_status

        state = self._state()
        with patch("app.graph.main_agent.call_tool", return_value=QUESTIONS):
            payload = _verify_question_status(state, 99, 10, expect_status="PUBLISHED")
        self.assertFalse(payload["verified"])


class QuestionAdminReplyTest(unittest.TestCase):
    def _reply(self, tool, data, args, **extra):
        from app.graph.main_agent import _compose_reply

        state = {
            "action": {"tool": tool, "args": args},
            "result": data,
            "results": [],
            **extra,
        }
        return _compose_reply(state)

    def test_approve_reply(self):
        text = self._reply(
            "question.review",
            {"verified": True, "status": "PUBLISHED", "title": "什么是栈"},
            {"courseName": COURSE, "id": 1, "action": "APPROVE"},
            courseName=COURSE,
            questionTitle="什么是栈",
        )
        self.assertIn("已通过", text)
        self.assertIn("PUBLISHED", text)
        self.assertIn("什么是栈", text)

    def test_reject_reply(self):
        text = self._reply(
            "question.review",
            {"verified": True, "status": "REJECTED", "title": "什么是队列"},
            {"courseName": COURSE, "id": 2, "action": "REJECT"},
            courseName=COURSE,
            questionTitle="什么是队列",
        )
        self.assertIn("已驳回", text)
        self.assertIn("REJECTED", text)

    def test_archive_reply(self):
        text = self._reply(
            "question.archive",
            {"verified": True, "status": "ARCHIVED", "title": "什么是图"},
            {"courseName": COURSE, "id": 3},
            courseName=COURSE,
            questionTitle="什么是图",
        )
        self.assertIn("已归档", text)
        self.assertIn("ARCHIVED", text)

    def test_verify_failed_reply(self):
        text = self._reply(
            "question.review",
            {"verified": False, "status": "REJECTED", "title": "什么是栈"},
            {"courseName": COURSE, "id": 1, "action": "APPROVE"},
            courseName=COURSE,
            questionTitle="什么是栈",
        )
        self.assertIn("回读没确认", text)


class QuestionAdminLinksTest(unittest.TestCase):
    def test_review_links_to_course_question_bank(self):
        from app.links import target_for

        label, path = target_for(
            "question.review",
            {"courseId": 10, "courseName": COURSE, "questionTitle": "什么是栈"},
            {"status": "PUBLISHED", "verified": True},
        )
        self.assertIn("什么是栈", label)
        self.assertIn("/courseware", path)
        self.assertIn("courseId=10", path)

    def test_archive_links_to_course_question_bank(self):
        from app.links import target_for

        label, path = target_for(
            "question.archive",
            {"courseId": 10, "courseName": COURSE, "questionTitle": "什么是图"},
            {"status": "ARCHIVED", "verified": True},
        )
        self.assertIn("什么是图", label)
        self.assertIn("courseId=10", path)


class QuestionAdminPolicyTest(unittest.TestCase):
    def test_admin_builder_can_call_review_and_archive(self):
        from app.guard.tool_policy import tool_allowed

        for name in ("question.review", "question.archive", "question.list"):
            ok, reason = tool_allowed("admin-builder", name)
            self.assertTrue(ok, f"{name}: {reason}")

    def test_admin_builder_cannot_create_or_delete_questions(self):
        from app.guard.tool_policy import tool_allowed

        for name in ("question.create", "question.update", "question.delete"):
            ok, _ = tool_allowed("admin-builder", name)
            self.assertFalse(ok, name)

    def test_course_builder_cannot_call_admin_question_tools(self):
        from app.guard.tool_policy import tool_allowed

        for name in ("question.review", "question.archive"):
            ok, _ = tool_allowed("course-builder", name)
            self.assertFalse(ok, name)

    def test_admin_builder_roles_exclude_teacher(self):
        from app.guard.tool_policy import load_agent_config

        roles = load_agent_config("admin-builder")["permissions"]["roles"]
        self.assertIn("ADMIN", roles)
        self.assertNotIn("TEACHER", roles)

    def test_config_validation_ok(self):
        from app.guard.tool_policy import validate_configs

        result = validate_configs()
        self.assertTrue(result["ok"], result["issues"])


if __name__ == "__main__":
    unittest.main()
