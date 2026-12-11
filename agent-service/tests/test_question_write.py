"""题库题目级写操作（question.create / update / delete）测试。

覆盖：yaml 工具声明 / 路由（加题、改题、删题、缺课程名反问、审核 / 解析入库明确没接、
只读「题库里有哪些题」不被劫持）/ 参数归一化与别名映射 / 题目序号 → 真实 id 解析 /
写后回读 / R3 双确认名称 / 核对入口。
不依赖 VTR 服务与真实模型：所有接口调用都用 mock 顶掉。
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

COURSE = "数据结构演示课"

QUESTIONS = [
    {"id": 1, "title": "什么是栈", "stem": "什么是栈？", "status": "PUBLISHED"},
    {"id": 2, "title": "什么是队列", "stem": "什么是队列？", "status": "PUBLISHED"},
    {"id": 3, "title": "什么是图", "stem": "什么是图？", "status": "PUBLISHED"},
]


class QuestionToolsTest(unittest.TestCase):
    def setUp(self):
        from app.tools.registry import load_tools

        self.tools = load_tools()

    def test_write_tools_loaded(self):
        for name in ("question.create", "question.update", "question.delete", "question.list"):
            self.assertIn(name, self.tools, name)

    def test_create_is_r2_and_posts_to_learning_resources(self):
        spec = self.tools["question.create"]
        self.assertEqual(spec.risk, "R2")
        self.assertEqual(spec.method, "POST")
        self.assertEqual(spec.path, "/api/learning-resources/questions")
        for field in ("courseId", "title", "stem", "referenceAnswer", "questionType", "options", "difficulty"):
            self.assertIn(field, spec.body, field)
        self.assertEqual(spec.required, ["courseId", "title", "stem", "referenceAnswer"])

    def test_update_is_r2_put_with_id(self):
        spec = self.tools["question.update"]
        self.assertEqual(spec.risk, "R2")
        self.assertEqual(spec.method, "PUT")
        self.assertEqual(spec.path, "/api/learning-resources/questions/{id}")
        self.assertIn("id", spec.required)

    def test_delete_is_r3(self):
        spec = self.tools["question.delete"]
        self.assertEqual(spec.risk, "R3")
        self.assertEqual(spec.method, "DELETE")
        self.assertEqual(spec.path, "/api/learning-resources/questions/{id}")

    def test_list_is_read_only(self):
        spec = self.tools["question.list"]
        self.assertEqual(spec.risk, "R0")
        self.assertEqual(spec.method, "GET")

    def test_agent_allowlist_covers_write_tools(self):
        from app.guard.tool_policy import tool_allowed

        for name in ("question.create", "question.update", "question.delete", "question.list"):
            ok, reason = tool_allowed("course-builder", name)
            self.assertTrue(ok, f"{name}: {reason}")

    def test_agent_scope_includes_question_write(self):
        from app.guard.tool_policy import load_agent_config

        config = load_agent_config("course-builder")
        self.assertIn("question:write", (config.get("permissions") or {}).get("scopes", []))


class QuestionRoutingTest(unittest.TestCase):
    def _route(self, text: str) -> dict:
        from app.routing.router import route

        return route(text)

    def test_create_routes_to_question_create(self):
        result = self._route(f"在《{COURSE}》的题库里加一道题")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "question.create")
        self.assertEqual(result["agent"], "course-builder")
        self.assertEqual(result["args"]["courseName"], COURSE)

    def test_create_with_bare_course_asks_for_marks(self):
        # 课程名不带书名号时不猜：反问用户把课程名放进书名号
        result = self._route(f"给{COURSE}题库加一道题")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("课程名", result["reply"])

    def test_create_without_course_asks_back(self):
        result = self._route("题库加题：加一道关于栈的单选题")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("课程名", result["reply"])

    def test_update_routes_to_question_update(self):
        for text in (
            f"把《{COURSE}》题库里的第 2 题改一下",
            f"把《{COURSE}》题库里的第 2 题改成判断题",
        ):
            result = self._route(text)
            self.assertEqual(result["tool"], "question.update", text)
            self.assertEqual(result["args"]["courseName"], COURSE, text)

    def test_delete_by_number(self):
        result = self._route(f"删掉《{COURSE}》题库里的第 3 题")
        self.assertEqual(result["tool"], "question.delete")
        self.assertEqual(result["args"]["questionNumber"], 3)

    def test_delete_by_title(self):
        result = self._route(f"把《{COURSE}》题库里的题《什么是队列》删掉")
        self.assertEqual(result["tool"], "question.delete")
        self.assertEqual(result["args"].get("questionTitle"), "什么是队列")

    def test_audit_without_target_asks_which_question(self):
        # 审核 / 归档现在按管理员能力接了：没点名题目时反问哪道题，不再说「还没接」
        result = self._route(f"审核一下《{COURSE}》题库里的题")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("哪道题", result["reply"])
        self.assertNotIn("还没接", result["reply"])

    def test_document_parse_asks_for_course(self):
        result = self._route("把题库文档解析入库")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("哪门课", result["reply"])

    def test_document_import_routes(self):
        result = self._route("把题库文档导入《数据结构演示课》")
        self.assertEqual(result["tool"], "question.import_document")
        self.assertEqual(result["args"]["courseName"], "数据结构演示课")

    def test_read_only_not_hijacked(self):
        for text in (
            f"《{COURSE}》题库里有哪些题",
            "题库里有哪些题",
            "组卷用第 1、2、3 题",
        ):
            result = self._route(text)
            self.assertNotIn(
                result.get("tool"),
                ("question.create", "question.update", "question.delete"),
                text,
            )


class QuestionArgsTest(unittest.TestCase):
    def test_create_required_satisfied_by_course_name(self):
        from app.tools.registry import get_tool, missing_required

        spec = get_tool("question.create")
        self.assertEqual(
            missing_required(spec, {"courseName": COURSE, "title": "T", "stem": "S", "referenceAnswer": "A"}),
            [],
        )

    def test_create_still_requires_stem(self):
        from app.tools.registry import get_tool, missing_required

        spec = get_tool("question.create")
        missing = missing_required(spec, {"courseName": COURSE, "title": "T", "referenceAnswer": "A"})
        self.assertIn("stem", missing)

    def test_delete_number_satisfies_required_id(self):
        from app.tools.registry import get_tool, missing_required

        spec = get_tool("question.delete")
        self.assertEqual(missing_required(spec, {"courseName": COURSE, "questionNumber": 3}), [])

    def test_update_number_satisfies_required_id(self):
        from app.tools.registry import get_tool, missing_required

        spec = get_tool("question.update")
        # id 被 questionNumber 占位满足；内容字段（题干 / 参考答案）仍必须给
        missing = missing_required(spec, {"courseName": COURSE, "questionNumber": 2})
        self.assertNotIn("id", missing)
        self.assertIn("stem", missing)

    def test_normalize_keeps_question_aliases(self):
        from app.tools.registry import get_tool, normalize_args

        spec = get_tool("question.delete")
        args = normalize_args(spec, {"courseName": COURSE, "questionNumber": 3, "questionTitle": "什么是队列"})
        self.assertEqual(args["questionNumber"], 3)
        self.assertEqual(args["questionTitle"], "什么是队列")

    def test_map_question_title_to_body_title(self):
        from app.tools.registry import _map_question_aliases, get_tool

        spec = get_tool("question.update")
        args = {"id": 2, "questionTitle": "改后的题"}
        _map_question_aliases(spec, args)
        self.assertEqual(args["title"], "改后的题")

    def test_non_question_tool_is_untouched(self):
        from app.tools.registry import _map_question_aliases, get_tool

        spec = get_tool("exam.create")
        args = {"questionTitle": "改后的题", "id": 1}
        _map_question_aliases(spec, args)
        self.assertEqual(args.get("title"), None)


class QuestionResolutionTest(unittest.TestCase):
    def _state(self):
        return {"token": "t", "results": []}

    def test_number_resolves_to_real_id(self):
        from app.graph.main_agent import _resolve_question_id

        state = self._state()
        args = {"courseId": 10, "questionNumber": 2}
        with patch("app.graph.main_agent.call_tool", return_value=QUESTIONS):
            ok = _resolve_question_id(state, args)
        self.assertTrue(ok)
        self.assertEqual(args["questionId"], 2)
        self.assertEqual(args["_question_resolved"]["title"], "什么是队列")

    def test_title_resolves_to_real_id(self):
        from app.graph.main_agent import _resolve_question_id

        state = self._state()
        args = {"courseId": 10, "questionTitle": "什么是图"}
        with patch("app.graph.main_agent.call_tool", return_value=QUESTIONS):
            ok = _resolve_question_id(state, args)
        self.assertTrue(ok)
        self.assertEqual(args["questionId"], 3)

    def test_out_of_range_blocks(self):
        from app.graph.main_agent import _resolve_question_id

        state = self._state()
        args = {"courseId": 10, "questionNumber": 9, "courseName": COURSE}
        with patch("app.graph.main_agent.call_tool", return_value=QUESTIONS):
            ok = _resolve_question_id(state, args)
        self.assertFalse(ok)
        self.assertEqual(state["status"], "DONE")
        self.assertIn("第 9 题", state["reply"])

    def test_unknown_title_blocks(self):
        from app.graph.main_agent import _resolve_question_id

        state = self._state()
        args = {"courseId": 10, "questionTitle": "不存在的题", "courseName": COURSE}
        with patch("app.graph.main_agent.call_tool", return_value=QUESTIONS):
            ok = _resolve_question_id(state, args)
        self.assertFalse(ok)
        self.assertIn("不存在的题", state["reply"])

    def test_prepare_action_resolves_delete(self):
        import app.graph.main_agent as ma

        state = self._state()
        with patch.object(ma, "_resolve_course", return_value=10):
            with patch("app.graph.main_agent.call_tool", return_value=QUESTIONS):
                prepared = ma._prepare_action(
                    state,
                    "question.delete",
                    {"courseName": COURSE, "questionNumber": 3},
                )
        self.assertEqual(prepared["id"], 3)
        self.assertEqual(prepared["questionId"], 3)
        self.assertEqual(state["questionTitle"], "什么是图")

    def test_prepare_action_missing_course_blocks(self):
        import app.graph.main_agent as ma

        state = self._state()
        real_course = None

        def failing_resolve(state, args, **kwargs):
            state["reply"] = f"找不到名为《{args.get('courseName')}》的课程。"
            state["status"] = "DONE"
            return None

        with patch.object(ma, "_resolve_course", side_effect=failing_resolve):
            prepared = ma._prepare_action(
                state,
                "question.create",
                {"courseName": "没有这门课"},
            )
        self.assertIsNone(prepared)
        self.assertEqual(state["status"], "DONE")
        self.assertIn("没有这门课", state["reply"])


class QuestionVerifyTest(unittest.TestCase):
    def _state(self):
        return {"token": "t", "results": []}

    def test_verify_question_found(self):
        from app.graph.main_agent import _verify_question

        state = self._state()
        with patch("app.graph.main_agent.call_tool", return_value=QUESTIONS):
            payload = _verify_question(state, 2, 10)
        self.assertTrue(payload["verified"])
        self.assertEqual(payload["title"], "什么是队列")

    def test_verify_question_create_by_title(self):
        from app.graph.main_agent import _verify_question

        state = self._state()
        with patch("app.graph.main_agent.call_tool", return_value=QUESTIONS):
            payload = _verify_question(state, 3, 10, expect_title="什么是图")
        self.assertTrue(payload["verified"])

    def test_verify_question_mismatch(self):
        from app.graph.main_agent import _verify_question

        state = self._state()
        with patch("app.graph.main_agent.call_tool", return_value=QUESTIONS):
            payload = _verify_question(state, 3, 10, expect_title="甲题")
        self.assertFalse(payload["verified"])

    def test_verify_deleted_absent(self):
        from app.graph.main_agent import _verify_question_deleted

        state = self._state()
        remaining = [q for q in QUESTIONS if q["id"] != 2]
        with patch("app.graph.main_agent.call_tool", return_value=remaining):
            payload = _verify_question_deleted(state, {"id": 2, "courseId": 10})
        self.assertTrue(payload["verified"])
        self.assertTrue(payload["deleted"])

    def test_verify_deleted_still_present(self):
        from app.graph.main_agent import _verify_question_deleted

        state = self._state()
        with patch("app.graph.main_agent.call_tool", return_value=QUESTIONS):
            payload = _verify_question_deleted(state, {"id": 2, "courseId": 10})
        self.assertFalse(payload["verified"])


class QuestionR3Test(unittest.TestCase):
    def test_r3_name_from_resolved_title(self):
        from app.graph.main_agent import _public_name_for_pending

        pending = {
            "actions": [
                {
                    "tool": "question.delete",
                    "args": {
                        "courseId": 10,
                        "questionNumber": 2,
                        "questionId": 2,
                        "_question_resolved": {"id": 2, "title": "什么是队列"},
                        "id": 2,
                    },
                }
            ]
        }
        self.assertEqual(_public_name_for_pending(pending), "什么是队列")

    def test_r3_name_falls_back_to_number(self):
        from app.graph.main_agent import _public_name_for_pending

        pending = {
            "actions": [
                {
                    "tool": "question.delete",
                    "args": {"courseId": 10, "questionNumber": 3, "id": 3},
                }
            ]
        }
        self.assertEqual(_public_name_for_pending(pending), "第 3 题")


class QuestionReplyTest(unittest.TestCase):
    def _reply(self, tool, data, args, **extra):
        from app.graph.main_agent import _compose_reply

        state = {
            "action": {"tool": tool, "args": args},
            "result": data,
            "results": [],
            **extra,
        }
        return _compose_reply(state)

    def test_create_reply(self):
        text = self._reply(
            "question.create",
            {"questionId": 4, "verified": True, "questionCount": 4},
            {"courseName": COURSE, "title": "什么是栈"},
            courseName=COURSE,
            questionTitle="什么是栈",
        )
        self.assertIn("新增题目《什么是栈》", text)
        self.assertIn(COURSE, text)

    def test_update_reply(self):
        text = self._reply(
            "question.update",
            {"verified": True},
            {"courseName": COURSE, "id": 2},
            courseName=COURSE,
            questionTitle="什么是队列",
        )
        self.assertIn("已修改", text)
        self.assertIn("PUBLISHED", text)

    def test_delete_reply_verified(self):
        text = self._reply(
            "question.delete",
            {"deleted": True, "verified": True},
            {"courseName": COURSE, "id": 2},
            courseName=COURSE,
            questionTitle="什么是队列",
        )
        self.assertIn("已删除", text)
        self.assertIn("软删除", text)

    def test_delete_reply_not_verified(self):
        text = self._reply(
            "question.delete",
            {"deleted": False, "verified": False},
            {"courseName": COURSE, "id": 2},
            courseName=COURSE,
            questionTitle="什么是队列",
        )
        self.assertIn("回读时还能看到它", text)


class QuestionListReplyTest(unittest.TestCase):
    def test_list_reply(self):
        from app.graph.main_agent import _compose_reply

        text = _compose_reply(
            {
                "action": {"tool": "question.list", "args": {"courseName": COURSE}},
                "result": [
                    {"id": 1, "stem": "下列哪个是 O(n log n) 的排序算法？", "questionType": "SINGLE_CHOICE", "status": "PUBLISHED"},
                    {"id": 2, "stem": "满二叉树每层都填满", "questionType": "JUDGMENT", "status": "PUBLISHED"},
                ],
                "results": [],
                "courseName": COURSE,
            }
        )
        self.assertIn(COURSE, text)
        self.assertIn("2 道题", text)
        self.assertIn("单选", text)
        self.assertIn("判断", text)

    def test_list_reply_empty(self):
        from app.graph.main_agent import _compose_reply

        text = _compose_reply(
            {
                "action": {"tool": "question.list", "args": {"courseName": COURSE}},
                "result": [],
                "results": [],
                "courseName": COURSE,
            }
        )
        self.assertIn("还没有题", text)


class QuestionLinksTest(unittest.TestCase):
    def test_delete_links_to_courseware_question_bank(self):
        from app.links import target_for

        label, path = target_for(
            "question.delete",
            {"courseId": 10, "courseName": COURSE, "questionTitle": "什么是队列"},
            {"deleted": True},
        )
        self.assertIn("什么是队列", label)
        self.assertIn("/courseware", path)
        self.assertIn("courseId=10", path)

    def test_create_link_uses_verified_title(self):
        """create 的题名只在回读结果里，也要出现在核对入口里。"""
        from app.links import target_for

        label, path = target_for(
            "question.create",
            {"courseId": 10, "courseName": COURSE},
            {"id": 9, "title": "二叉树遍历", "verified": True},
        )
        self.assertIn("二叉树遍历", label)
        self.assertIn("courseId=10", path)

    def test_create_link_without_course_falls_back(self):
        from app.links import target_for

        target = target_for("question.create", {"courseName": COURSE}, None)
        self.assertIsNotNone(target)
        self.assertEqual(target[1], "/courseware")


if __name__ == "__main__":
    unittest.main()
