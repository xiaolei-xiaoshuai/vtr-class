"""通知 / 公告 / 考试 / 章节测验：只读工具 + 路由规则。

这里只做规则和配置校验，不打 VTR（路由评测另有 evals/router_cases.json）。
后端真实接口：
  · 公告  GET /api/notices、GET /api/notices/{id}
  · 消息  GET /api/notifications、GET /api/notifications/unread-count
  · 考试  GET /api/exams?courseId=、GET /api/exams/{id}
  · 测验  GET /api/chapter-quizzes?courseId=&sectionId=（sectionId 必填）
"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from app.guard.tool_policy import tool_allowed, validate_configs
from app.routing.router import route
from app.tools.registry import get_tool, load_tools, missing_required

NEW_TOOLS = {
    "notice.list": ("class-builder", "/api/notices"),
    "notice.detail": ("class-builder", "/api/notices/{id}"),
    "notification.list": ("class-builder", "/api/notifications"),
    "notification.unread": ("class-builder", "/api/notifications/unread-count"),
    "exam.list": ("course-builder", "/api/exams"),
    "exam.detail": ("course-builder", "/api/exams/{id}"),
    "quiz.list": ("course-builder", "/api/chapter-quizzes"),
}


class ReadOnlyToolDefinitionTest(unittest.TestCase):
    def test_new_tools_registered_as_read_only(self):
        tools = load_tools()
        for name, (agent, path) in NEW_TOOLS.items():
            with self.subTest(tool=name):
                self.assertIn(name, tools)
                spec = tools[name]
                self.assertEqual(spec.risk, "R0")
                self.assertEqual(spec.method, "GET")
                self.assertEqual(spec.agent, agent)
                self.assertEqual(spec.path, path)
                self.assertFalse(spec.internal)
                self.assertFalse(spec.body, "只读工具不应有请求体")
                self.assertTrue(spec.description)

    def test_no_write_verb_in_new_tools(self):
        for name in NEW_TOOLS:
            self.assertNotIn(get_tool(name).method, ("POST", "PUT", "PATCH", "DELETE"), name)

    def test_required_params(self):
        self.assertEqual(get_tool("notice.detail").required, ["id"])
        self.assertEqual(get_tool("exam.detail").required, ["id"])
        self.assertEqual(get_tool("exam.list").required, ["courseId"])
        self.assertEqual(get_tool("quiz.list").required, ["courseId", "sectionId"])

    def test_notice_list_paginates_with_page_and_size(self):
        spec = get_tool("notice.list")
        self.assertEqual(spec.query, ["keyword", "type", "status", "page", "size"])
        self.assertEqual(spec.defaults["page"], 1)
        self.assertEqual(spec.defaults["status"], "PUBLISHED")
        self.assertEqual(missing_required(spec, {}), [])

    def test_quiz_without_section_is_missing_required(self):
        spec = get_tool("quiz.list")
        self.assertEqual(missing_required(spec, {"courseId": 10}), ["sectionId"])

    def test_agents_whitelist_their_new_tools(self):
        for name, (agent, _path) in NEW_TOOLS.items():
            ok, reason = tool_allowed(agent, name)
            self.assertTrue(ok, f"{agent} 不能调 {name}: {reason}")

    def test_other_agents_stay_denied(self):
        self.assertFalse(tool_allowed("assignment-builder", "exam.list")[0])
        self.assertFalse(tool_allowed("assignment-builder", "notice.list")[0])

    def test_config_validation_ok(self):
        report = validate_configs()
        self.assertTrue(report["ok"], report["issues"])


class NoticeRoutingTest(unittest.TestCase):
    def test_unread_notifications(self):
        result = route("我有哪些没读的通知")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "notification.list")
        self.assertEqual(result["agent"], "class-builder")
        self.assertTrue(result["args"]["unreadOnly"])

    def test_my_messages(self):
        result = route("看看我的消息")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "notification.list")
        self.assertEqual(result["args"], {})

    def test_new_notification_means_unread(self):
        result = route("有没有新的通知")
        self.assertEqual(result["tool"], "notification.list")
        self.assertTrue(result["args"]["unreadOnly"])

    def test_unread_count(self):
        for text in ("我有几条未读消息", "未读消息有多少条"):
            result = route(text)
            self.assertEqual(result["tool"], "notification.unread", text)

    def test_announcement_list(self):
        for text in ("看看学校的公告", "最近有什么公告"):
            result = route(text)
            self.assertEqual(result["tool"], "notice.list", text)
            self.assertEqual(result["args"], {}, text)

    def test_announcement_detail_asks_first(self):
        result = route("公告详情")
        self.assertEqual(result["kind"], "clarify")
        self.assertNotIn("tool", result)

    def test_write_notice_still_not_supported(self):
        # 「发通知」是工作台模板/未开通能力，不能被只读规则吞掉
        self.assertEqual(route("给我发个通知")["kind"], "help")
        self.assertNotEqual(route("发一条公告")["kind"], "action")


class ExamRoutingTest(unittest.TestCase):
    def test_exam_list_with_course(self):
        result = route("《数据结构演示课》有哪些考试")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "exam.list")
        self.assertEqual(result["agent"], "course-builder")
        self.assertEqual(result["args"], {"courseName": "数据结构演示课"})

    def test_exam_schedule_with_course_prefix(self):
        result = route("在操作系统原理课下有什么考试")
        self.assertEqual(result["tool"], "exam.list")
        self.assertEqual(result["args"]["courseName"], "操作系统原理")

    def test_missing_course_asks_back(self):
        for text in ("查一下考试", "这门课的考试安排"):
            result = route(text)
            self.assertEqual(result["kind"], "clarify", text)
            self.assertNotIn("args", result, text)
            self.assertIn("哪门课", result["reply"], text)

    def test_score_and_grading_not_hijacked(self):
        for text in ("查一下考试成绩", "把张三的成绩改成 90"):
            result = route(text)
            self.assertNotEqual(result.get("tool"), "exam.list", text)

    def test_exam_analysis_stays_workbench(self):
        result = route("《数据结构演示课》的考试分析")
        self.assertEqual(result["tool"], "workbench.report")

    def test_write_exam_not_routed_to_read(self):
        self.assertNotEqual(route("帮我新建一场考试")["kind"], "action")


class QuizRoutingTest(unittest.TestCase):
    def test_quiz_without_course_asks_back(self):
        result = route("这门课有章节测验吗")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("小节", result["reply"])

    def test_quiz_without_section_asks_back(self):
        result = route("《数据结构演示课》有章节测验吗")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("数据结构演示课", result["reply"])
        self.assertIn("小节", result["reply"])

    def test_chapter_test_is_not_chapter_create(self):
        result = route("章节测试")
        self.assertEqual(result["kind"], "clarify")
        self.assertNotEqual(result.get("tool"), "chapter.create")

    def test_exam_not_treated_as_quiz(self):
        result = route("《数据结构演示课》有哪些考试")
        self.assertEqual(result["tool"], "exam.list")


class PrepareActionTest(unittest.TestCase):
    """路由只给 courseName；执行前要换成 courseId，缺 sectionId 时反问而不是编。"""

    def test_exam_list_resolves_course_name(self):
        from app.graph.main_agent import _prepare_action

        state = {"message": "《数据结构演示课》有哪些考试", "token": "t"}
        with patch("app.graph.main_agent._resolve_course", return_value=10) as resolver:
            args = _prepare_action(state, "exam.list", {"courseName": "数据结构演示课"})
        self.assertEqual(args["courseId"], 10)
        self.assertEqual(resolver.call_count, 1)

    def test_exam_list_without_course_asks_back(self):
        from app.graph.main_agent import _prepare_action

        state = {"message": "查一下考试", "token": "t"}
        self.assertIsNone(_prepare_action(state, "exam.list", {}))
        self.assertIn("哪门课", state["reply"])

    def test_quiz_without_section_asks_back(self):
        from app.graph.main_agent import _prepare_action

        state = {"message": "《数据结构演示课》的章节测验", "token": "t"}
        with patch("app.graph.main_agent._resolve_course", return_value=10):
            args = _prepare_action(state, "quiz.list", {"courseName": "数据结构演示课"})
        self.assertIsNone(args)
        self.assertIn("小节", state["reply"])


if __name__ == "__main__":
    unittest.main()
