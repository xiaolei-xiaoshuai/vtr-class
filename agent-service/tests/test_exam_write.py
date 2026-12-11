"""考试写操作（exam.create / exam.publish）与组卷的测试。

覆盖：yaml 工具声明 / 路由（创建、组卷、发布、只读不被劫持）/
题目序号 → 真实题目 id 的解析 / 参数归一化 / 回复文案 / 失败提示。
不依赖 VTR 服务与真实模型：所有接口调用都用 mock 顶掉。
"""

import unittest
from unittest.mock import patch

COURSE = "数据结构演示课"

QUESTIONS = [
    {"id": 1, "title": "数据结构P10第1题", "status": "PUBLISHED"},
    {"id": 2, "title": "数据结构P10第2题", "status": "PUBLISHED"},
    {"id": 3, "title": "数据结构P10第3题", "status": "PUBLISHED"},
    {"id": 9, "title": "还没审核的题", "status": "DRAFT"},
]

EXAMS = [
    {"id": 1, "title": "P10成绩统计演示考试", "courseId": 10, "status": "PUBLISHED"},
    {"id": 2, "title": "期中考试", "courseId": 10, "status": "DRAFT"},
]


class ExamWriteToolsTest(unittest.TestCase):
    def setUp(self):
        from app.tools.registry import load_tools

        self.tools = load_tools()

    def test_create_and_publish_loaded(self):
        for name in ("exam.create", "exam.publish", "exam.questions"):
            self.assertIn(name, self.tools, name)

    def test_create_is_r2_and_posts_to_exams(self):
        spec = self.tools["exam.create"]
        self.assertEqual(spec.risk, "R2")
        self.assertEqual(spec.method, "POST")
        self.assertEqual(spec.path, "/api/exams")
        self.assertIn("questionIds", spec.body)

    def test_publish_is_r2_and_posts_to_publish(self):
        spec = self.tools["exam.publish"]
        self.assertEqual(spec.risk, "R2")
        self.assertEqual(spec.path, "/api/exams/{id}/publish")

    def test_questions_is_read_only(self):
        spec = self.tools["exam.questions"]
        self.assertEqual(spec.risk, "R0")
        self.assertEqual(spec.method, "GET")

    def test_agent_allowlist_covers_write_tools(self):
        from app.guard.tool_policy import tool_allowed

        for name in ("exam.create", "exam.publish", "exam.questions"):
            ok, reason = tool_allowed("course-builder", name)
            self.assertTrue(ok, f"{name}: {reason}")


class ExamWriteRoutingTest(unittest.TestCase):
    def _route(self, text: str) -> dict:
        from app.routing.router import route

        return route(text)

    def test_create_with_course_and_title(self):
        result = self._route(f"在《{COURSE}》创建考试《期中考试》")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "exam.create")
        self.assertEqual(result["args"]["courseName"], COURSE)
        self.assertEqual(result["args"]["examTitle"], "期中考试")
        self.assertNotIn("questionIds", result["args"])

    def test_create_with_question_numbers(self):
        result = self._route(f"在《{COURSE}》创建考试《期中考试》，用题库第 1、2、3 题")
        self.assertEqual(result["tool"], "exam.create")
        self.assertEqual(result["args"]["questionIds"], [1, 2, 3])

    def test_delete_assignment_title_with_domain_words(self):
        """「删除作业《P10批改演示作业》」：标题里的「批改 / 演示」不能被当成其他域。"""
        for text in ("删除作业《P10批改演示作业》", "删掉作业《P10批改演示作业》"):
            result = self._route(text)
            self.assertEqual(result["kind"], "action", text)
            self.assertEqual(result["tool"], "assignment.delete", text)
            self.assertEqual(result["args"]["assignmentTitle"], "P10批改演示作业", text)

    def test_update_assignment_with_deadline_only(self):
        result = self._route("把作业《实验一》的截止时间改成 12月20日")
        self.assertEqual(result["tool"], "assignment.update")
        self.assertEqual(result["args"]["assignmentTitle"], "实验一")
        self.assertRegex(result["args"]["deadline"], r"^\d{4}-12-20T\d{2}:\d{2}:\d{2}$")

    def test_update_assignment_not_hijacked_by_create(self):
        """「布置作业…下周五截止」是 create，不能被 update 触发词「截止」误判。"""
        result = self._route(f"在《{COURSE}》的 1 班布置作业《实验二》，下周五截止")
        self.assertEqual(result["tool"], "assignment.create")
        self.assertNotIn("assignment.update", [result.get("tool")])

    def test_create_with_first_n(self):
        result = self._route(f"在《{COURSE}》创建考试《期中考试》，用前 2 道题")
        self.assertEqual(result["args"]["questionIds"], [1, 2])

    def test_create_with_two_separate_numbers(self):
        result = self._route(f"在《{COURSE}》创建考试《期中考试》，用第 1 题和第 4 题")
        self.assertEqual(result["args"]["questionIds"], [1, 4])

    def test_publish_with_title(self):
        result = self._route(f"发布《{COURSE}》的考试《期中考试》")
        self.assertEqual(result["tool"], "exam.publish")
        self.assertEqual(result["args"]["examTitle"], "期中考试")

    def test_create_without_title_asks_back(self):
        result = self._route(f"在《{COURSE}》创建考试")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("叫什么名字", result["reply"])

    def test_publish_without_title_asks_back(self):
        result = self._route(f"发布《{COURSE}》的考试")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("哪一场", result["reply"])

    def test_publish_without_course_asks_back(self):
        result = self._route("帮我发布考试")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("哪门课", result["reply"])

    def test_read_only_not_hijacked(self):
        cases = {
            f"《{COURSE}》有哪些考试": "exam.list",
            f"《{COURSE}》有哪些已发布的考试": "exam.list",
            f"《{COURSE}》的及格率": "exam.results",
            f"《{COURSE}》的考试分析": None,
        }
        for text, tool in cases.items():
            result = self._route(text)
            self.assertNotEqual(result.get("tool"), "exam.create", text)
            self.assertNotEqual(result.get("tool"), "exam.publish", text)
            if tool:
                self.assertEqual(result.get("tool"), tool, text)


class ExamQuestionResolutionTest(unittest.TestCase):
    def _state(self):
        return {"token": "t0k", "courseName": COURSE}

    def test_numbers_map_to_real_ids(self):
        from app.graph.main_agent import _resolve_exam_question_ids

        state = self._state()
        args = {"courseId": 10, "courseName": COURSE, "questionIds": [1, 3]}
        with patch("app.graph.main_agent.call_tool", return_value=QUESTIONS):
            ok = _resolve_exam_question_ids(state, args)

        self.assertTrue(ok)
        self.assertEqual(args["questionIds"], [1, 3])

    def test_draft_questions_are_skipped(self):
        from app.graph.main_agent import _resolve_exam_question_ids

        state = self._state()
        args = {"courseId": 10, "courseName": COURSE, "questionIds": [4]}
        with patch("app.graph.main_agent.call_tool", return_value=QUESTIONS):
            ok = _resolve_exam_question_ids(state, args)

        # 第 4 道已发布的题不存在（题库里只有 3 道 PUBLISHED），不能悄悄拿到 DRAFT 那题
        self.assertFalse(ok)
        self.assertIn("对不上", state["reply"])

    def test_out_of_range_is_rejected(self):
        from app.graph.main_agent import _resolve_exam_question_ids

        state = self._state()
        args = {"courseId": 10, "courseName": COURSE, "questionIds": [1, 8]}
        with patch("app.graph.main_agent.call_tool", return_value=QUESTIONS):
            ok = _resolve_exam_question_ids(state, args)

        self.assertFalse(ok)
        self.assertEqual(state["status"], "DONE")
        self.assertIn("8", state["reply"])

    def test_tool_error_is_reported(self):
        from app.graph.main_agent import _resolve_exam_question_ids
        from app.tools.registry import ToolError

        state = self._state()
        args = {"courseId": 10, "courseName": COURSE, "questionIds": [1]}
        with patch("app.graph.main_agent.call_tool", side_effect=ToolError("boom", code=500)):
            ok = _resolve_exam_question_ids(state, args)

        self.assertFalse(ok)
        self.assertIn("没法读取", state["reply"])


class ExamWriteArgsTest(unittest.TestCase):
    def test_normalize_keeps_question_ids(self):
        from app.tools.registry import get_tool, normalize_args

        spec = get_tool("exam.create")
        args = normalize_args(spec, {"courseName": COURSE, "examTitle": "期中考试", "questionIds": [1, 2]})
        self.assertEqual(args["questionIds"], [1, 2])
        self.assertEqual(args["examTitle"], "期中考试")

    def test_question_ids_become_questions_payload(self):
        from app.tools.registry import _map_question_ids, get_tool

        spec = get_tool("exam.create")
        args = {"questionIds": [1, 2]}
        _map_question_ids(spec, args)
        self.assertEqual(args["questions"], [{"questionId": 1, "score": 10}, {"questionId": 2, "score": 10}])
        self.assertNotIn("questionIds", args)

    def test_no_question_ids_means_empty_paper(self):
        from app.tools.registry import _map_question_ids, get_tool

        spec = get_tool("exam.create")
        args = {}
        _map_question_ids(spec, args)
        self.assertNotIn("questions", args)

    def test_exam_title_satisfies_required_title(self):
        from app.tools.registry import get_tool, missing_required

        spec = get_tool("exam.create")
        missing = missing_required(spec, {"courseId": 10, "examTitle": "期中考试"})
        self.assertEqual(missing, [])

    def test_publish_missing_id_is_reported(self):
        from app.tools.registry import get_tool, missing_required

        spec = get_tool("exam.publish")
        self.assertEqual(missing_required(spec, {}), ["id"])


class ExamWriteReplyTest(unittest.TestCase):
    def _reply(self, tool, data, args):
        from app.graph.main_agent import _compose_reply

        state = {
            "action": {"tool": tool, "args": args},
            "result": data,
            "results": [],
            "courseName": args.get("courseName", ""),
            "examTitle": args.get("examTitle", ""),
        }
        return _compose_reply(state)

    def test_create_with_questions_mentions_count(self):
        text = self._reply(
            "exam.create",
            2,
            {"courseName": COURSE, "examTitle": "期中考试", "courseId": 10, "questionIds": [1, 2]},
        )
        self.assertIn("创建考试《期中考试》", text)
        self.assertIn("组了 2 道题", text)
        self.assertIn("草稿不会影响学生", text)
        self.assertIn("/courseware", text)

    def test_create_without_questions_points_to_exam_page(self):
        text = self._reply(
            "exam.create", 2, {"courseName": COURSE, "examTitle": "期中考试", "courseId": 10}
        )
        self.assertIn("题目还是空的", text)

    def test_publish_mentions_notification(self):
        text = self._reply(
            "exam.publish", None, {"courseName": COURSE, "examTitle": "期中考试", "courseId": 10, "id": 2}
        )
        self.assertIn("已发布", text)
        self.assertIn("站内通知", text)
        self.assertIn("/courseware", text)

    def test_failure_hint_is_human_readable(self):
        from app.graph.main_agent import _compose_reply

        state = {
            "action": {"tool": "exam.publish", "args": {"examTitle": "期中考试"}},
            "actions": [{"tool": "exam.publish", "args": {}}],
            "results": [],
            "error": {
                "message": "第 1 步（发布一场考试草稿（会校验每道题目已 PUBLISHED））失败："
                "子 Agent 调用 exam.publish 失败：请先从题库选择至少一道题目。",
                "retryable": False,
            },
            "failedStep": 1,
        }
        text = _compose_reply(state)
        self.assertNotIn("第 1 步", text)
        self.assertNotIn("子 Agent 调用", text)
        self.assertIn("请先从题库选择至少一道题目", text)
        self.assertIn("加几道已发布的题", text)


class ExamEditRoutingTest(unittest.TestCase):
    """改 / 删考试走 exam.update / exam.delete；批改答卷走测验批阅，不被别的规则截走。"""

    def _route(self, text: str) -> dict:
        from app.routing.router import route

        return route(text)

    def test_delete_exam_not_treated_as_courseware(self):
        result = self._route("删除《数据结构演示课》的考试《期中考试》")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "exam.delete")
        self.assertNotEqual(result.get("tool"), "courseware.delete")
        self.assertEqual(result["args"]["examTitle"], "期中考试")

    def test_edit_exam_time_not_guessed_as_template(self):
        result = self._route("把考试的时长改成 90 分钟")
        self.assertEqual(result["kind"], "clarify")
        self.assertNotIn("workbench", str(result.get("tool") or ""))
        self.assertIn("哪门课", result["reply"])

    def test_edit_exam_time_with_course(self):
        result = self._route("把《数据结构演示课》的考试《期中考试》时长改成 90 分钟")
        self.assertEqual(result["tool"], "exam.update")
        self.assertEqual(result["args"]["durationMinutes"], 90)

    def test_review_exam_not_guessed(self):
        result = self._route("批改考试《期中考试》里张三的答卷")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("哪门课", result["reply"])

    def test_banhui_template_still_wins(self):
        """「期中考试后的反思与调整」是班会文案，不能被改考试规则抢走。"""
        result = self._route("帮我设计一节主题班会：期中考试后的反思与调整")
        self.assertEqual(result["tool"], "workbench.banhui")

    def test_create_and_publish_still_work(self):
        self.assertEqual(self._route(f"在《{COURSE}》创建考试《期中考试》")["tool"], "exam.create")
        self.assertEqual(self._route(f"发布《{COURSE}》的考试《期中考试》")["tool"], "exam.publish")


if __name__ == "__main__":
    unittest.main()
