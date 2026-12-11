"""学生收藏 / 自测作答：工具声明、路由、参数解析、回复。

覆盖 P2-1 / P2-2 学生侧剩余缺口：
- student.favorite / student.unfavorite / student.favorites / student.submit_practice
- 「收藏《课程》第 3 题」「收藏《题目》这道题」「我的收藏」「取消收藏」
- 「作答《课程》第 3 题：B」：缺题 / 缺答案一律反问
不依赖 VTR 服务与真实模型：接口调用全部 mock。
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

COURSE = "数据结构演示课"
QUESTIONS = [
    {"id": 7, "title": "栈的特点", "stem": "栈的特点是？", "chapter": "栈"},
    {"id": 9, "title": "队列的特点", "stem": "队列的特点是？", "chapter": "队列"},
    {"id": 11, "title": "冒泡排序", "stem": "冒泡排序的时间复杂度？", "chapter": "排序"},
]
COURSES = [{"id": 10, "courseName": COURSE}]


class StudentFavoriteToolsTest(unittest.TestCase):
    def setUp(self):
        from app.tools.registry import load_tools

        self.tools = load_tools()

    def test_tools_loaded(self):
        for name in (
            "student.favorite",
            "student.unfavorite",
            "student.favorites",
            "student.submit_practice",
        ):
            self.assertIn(name, self.tools, name)

    def test_favorite_is_r1_post(self):
        spec = self.tools["student.favorite"]
        self.assertEqual(spec.risk, "R1")
        self.assertEqual(spec.method, "POST")
        self.assertEqual(spec.path, "/api/learning-resources/questions/{id}/favorite")

    def test_unfavorite_is_r1_delete(self):
        spec = self.tools["student.unfavorite"]
        self.assertEqual(spec.risk, "R1")
        self.assertEqual(spec.method, "DELETE")
        self.assertEqual(spec.path, "/api/learning-resources/questions/{id}/favorite")

    def test_favorites_is_r0_with_course(self):
        spec = self.tools["student.favorites"]
        self.assertEqual(spec.risk, "R0")
        self.assertEqual(spec.path, "/api/learning-resources/favorites")
        self.assertIn("courseId", spec.required)

    def test_submit_practice_is_r2_with_answer(self):
        spec = self.tools["student.submit_practice"]
        self.assertEqual(spec.risk, "R2")
        self.assertEqual(spec.method, "POST")
        self.assertEqual(spec.path, "/api/learning-resources/questions/{id}/attempts")
        self.assertIn("answer", spec.body)
        self.assertIn("answer", spec.required)


class StudentFavoriteRoutingTest(unittest.TestCase):
    def _route(self, text: str) -> dict:
        from app.routing.router import route

        return route(text, role="STUDENT")

    def test_favorite_by_number(self):
        result = self._route(f"收藏《{COURSE}》第 3 题")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "student.favorite")
        self.assertEqual(result["agent"], "student-diagnosis")
        self.assertEqual(result["args"]["courseName"], COURSE)
        self.assertEqual(result["args"]["questionNumber"], 3)

    def test_favorite_by_title_does_not_treat_title_as_course(self):
        result = self._route("收藏《冒泡排序》这道题")
        self.assertEqual(result["tool"], "student.favorite")
        self.assertEqual(result["args"]["questionTitle"], "冒泡排序")
        self.assertNotIn("courseName", result["args"])

    def test_cancel_favorite(self):
        result = self._route(f"取消收藏《{COURSE}》第 3 题")
        self.assertEqual(result["tool"], "student.unfavorite")
        self.assertEqual(result["args"]["questionNumber"], 3)

    def test_my_favorites_requires_course(self):
        result = self._route("我的收藏")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("哪门课", result["reply"])

    def test_my_favorites_with_course(self):
        result = self._route(f"看看《{COURSE}》的我的收藏")
        self.assertEqual(result["tool"], "student.favorites")
        self.assertEqual(result["args"]["courseName"], COURSE)

    def test_favorite_without_question_asks_back(self):
        result = self._route("帮我收藏一道题")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("哪道题", result["reply"])

    def test_submit_practice_with_answer(self):
        result = self._route(f"作答《{COURSE}》第 3 题：B")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "student.submit_practice")
        self.assertEqual(result["args"]["questionNumber"], 3)
        self.assertEqual(result["args"]["answer"], "B")

    def test_submit_practice_missing_answer_asks_back(self):
        result = self._route(f"作答《{COURSE}》第 3 题")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("答案", result["reply"])

    def test_submit_practice_missing_question_asks_back(self):
        result = self._route("提交答案：B")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("哪道题", result["reply"])


class StudentFavoriteExecutionTest(unittest.TestCase):
    def _state(self):
        return {"token": "t0k", "session_id": "s1", "results": [], "role": "STUDENT"}

    def test_favorite_resolves_course_and_question_id(self):
        import app.graph.main_agent as ma

        state = self._state()
        raw = {"courseName": COURSE, "questionNumber": 2}

        def fake_call(spec, args, token):
            if spec.name == "student.courses":
                return COURSES
            if spec.name == "question.list":
                return QUESTIONS
            raise AssertionError(spec.name)

        with patch("app.graph.main_agent.call_tool", side_effect=fake_call):
            args = ma._prepare_action(state, "student.favorite", raw)
        self.assertIsNotNone(args, state.get("reply"))
        self.assertEqual(args["courseId"], 10)
        self.assertEqual(args["id"], 9)
        self.assertIsInstance(args["id"], int)
        self.assertEqual(state["questionTitle"], "队列的特点")

    def test_unknown_question_blocks(self):
        import app.graph.main_agent as ma

        state = self._state()

        def fake_call(spec, args, token):
            if spec.name == "student.courses":
                return COURSES
            if spec.name == "question.list":
                return QUESTIONS
            raise AssertionError(spec.name)

        with patch("app.graph.main_agent.call_tool", side_effect=fake_call):
            args = ma._prepare_action(state, "student.unfavorite", {"courseName": COURSE, "questionNumber": 99})
        self.assertIsNone(args)
        self.assertEqual(state["status"], "DONE")
        self.assertIn("第 99 题", state["reply"])

    def test_submit_practice_keeps_answer_and_resolves_id(self):
        import app.graph.main_agent as ma

        state = self._state()

        def fake_call(spec, args, token):
            if spec.name == "student.courses":
                return COURSES
            if spec.name == "question.list":
                return QUESTIONS
            raise AssertionError(spec.name)

        with patch("app.graph.main_agent.call_tool", side_effect=fake_call):
            args = ma._prepare_action(
                state, "student.submit_practice", {"courseName": COURSE, "questionTitle": "冒泡排序", "answer": "B"}
            )
        self.assertIsNotNone(args, state.get("reply"))
        self.assertEqual(args["id"], 11)
        self.assertEqual(args["answer"], "B")
        self.assertEqual(args["elapsedSeconds"], 0)


class StudentFavoriteReplyTest(unittest.TestCase):
    def _state(self, tool: str, data, **extra):
        state = {
            "action": {"tool": tool, "args": {"courseName": COURSE}},
            "result": data,
            "courseName": COURSE,
            "results": [],
        }
        state.update(extra)
        return state

    def test_favorite_reply(self):
        from app.graph.main_agent import _compose_reply

        text = _compose_reply(
            self._state("student.favorite", None, questionTitle="栈的特点")
        )
        self.assertIn("已收藏", text)
        self.assertIn("栈的特点", text)

    def test_unfavorite_reply(self):
        from app.graph.main_agent import _compose_reply

        text = _compose_reply(
            self._state("student.unfavorite", None, questionTitle="栈的特点")
        )
        self.assertIn("已取消收藏", text)

    def test_favorites_reply_lists_titles(self):
        from app.graph.main_agent import _compose_reply

        text = _compose_reply(self._state("student.favorites", QUESTIONS[:2]))
        self.assertIn("共收藏 2 道题", text)
        self.assertIn("栈的特点", text)
        self.assertIn("队列的特点", text)
        self.assertIn("（栈）", text)

    def test_favorites_reply_empty(self):
        from app.graph.main_agent import _compose_reply

        text = _compose_reply(self._state("student.favorites", []))
        self.assertIn("还没有收藏", text)

    def test_submit_practice_correct(self):
        from app.graph.main_agent import _compose_reply

        data = {"correct": True, "pendingReview": False, "reviewStatus": "AUTO", "analysis": "后进先出。"}
        text = _compose_reply(self._state("student.submit_practice", data, questionTitle="栈的特点"))
        self.assertIn("答对了", text)
        self.assertIn("后进先出", text)

    def test_submit_practice_wrong_shows_reference(self):
        from app.graph.main_agent import _compose_reply

        data = {
            "correct": False,
            "pendingReview": False,
            "reviewStatus": "AUTO",
            "referenceAnswer": "B",
            "analysis": "栈是后进先出。",
        }
        text = _compose_reply(self._state("student.submit_practice", data, questionTitle="栈的特点"))
        self.assertIn("答错了", text)
        self.assertIn("参考答案：B", text)

    def test_submit_practice_subjective_pending(self):
        from app.graph.main_agent import _compose_reply

        data = {"correct": None, "pendingReview": True, "reviewStatus": "PENDING"}
        text = _compose_reply(self._state("student.submit_practice", data, questionTitle="简答题"))
        self.assertIn("等老师批改", text)


class StudentFavoritePolicyTest(unittest.TestCase):
    def test_student_diagnosis_allowlist_covers_new_tools(self):
        from app.guard.tool_policy import tool_allowed

        for name in (
            "student.favorite",
            "student.unfavorite",
            "student.favorites",
            "student.submit_practice",
        ):
            ok, reason = tool_allowed("student-diagnosis", name)
            self.assertTrue(ok, f"{name}: {reason}")


if __name__ == "__main__":
    unittest.main()
