"""课件原文件下载（签名短链）的测试：工具声明 / 路由 / 执行层解析 / 回复。"""

from __future__ import annotations

import unittest
from unittest.mock import patch

COURSES = [{"id": 10, "courseName": "数据结构演示课"}]
COURSEWARE = [
    {"id": 11, "title": "第1章讲义.pdf", "fileName": "第1章讲义.pdf"},
    {"id": 12, "title": "第2章讲义.pdf", "fileName": "第2章讲义.pdf"},
]


class CoursewareDownloadToolsTest(unittest.TestCase):
    def setUp(self):
        from app.tools.registry import load_tools

        self.tools = load_tools()

    def test_tool_loaded(self):
        spec = self.tools["courseware.download_link"]
        self.assertEqual(spec.risk, "R0")
        self.assertEqual(spec.method, "GET")
        self.assertEqual(spec.path, "/api/courseware/{id}/download-link")
        self.assertEqual(spec.required, ["id"])

    def test_course_builder_allowed(self):
        from app.guard.tool_policy import describe_agents

        agents = {a["id"]: a for a in describe_agents()}
        self.assertIn("courseware.*", agents["course-builder"]["allow"])


class CoursewareDownloadRoutingTest(unittest.TestCase):
    def _route(self, text):
        from app.routing.router import route

        return route(text)

    def test_download_by_course_and_title(self):
        for text in (
            "下载《数据结构演示课》里《第1章讲义.pdf》的原文件",
            "给我《数据结构演示课》里《第1章讲义.pdf》的下载链接",
            "下载课件《数据结构演示课》的《第1章讲义.pdf》",
        ):
            result = self._route(text)
            self.assertEqual(result.get("tool"), "courseware.download_link", text)
            self.assertEqual(result["args"]["courseName"], "数据结构演示课", text)
            self.assertEqual(result["args"]["coursewareTitle"], "第1章讲义.pdf", text)

    def test_missing_course_or_title_clarifies(self):
        result = self._route("下载课件《第1章讲义.pdf》")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("课程名", result.get("reply", ""))

    def test_not_hijack_delete(self):
        result = self._route("删掉《数据结构演示课》里的《第1章讲义.pdf》")
        self.assertEqual(result.get("tool"), "courseware.delete")


class CoursewareDownloadPrepareTest(unittest.TestCase):
    def _prepare(self, raw_args):
        import app.graph.main_agent as ma

        def call(spec, args, token):  # noqa: ARG001
            if spec.name == "course.list":
                return COURSES
            if spec.name == "courseware.list":
                return COURSEWARE
            raise AssertionError(f"unexpected tool {spec.name}")

        state = {"token": "t0k", "session_id": "s1", "results": []}
        with patch("app.graph.main_agent.call_tool", side_effect=call):
            return state, ma._prepare_action(
                state, "courseware.download_link", raw_args
            )

    def test_resolves_course_and_courseware(self):
        state, args = self._prepare(
            {"courseName": "数据结构演示课", "coursewareTitle": "第1章讲义.pdf"}
        )
        self.assertIsNotNone(args, state.get("reply"))
        self.assertEqual(args["courseId"], 10)
        self.assertEqual(args["id"], 11)

    def test_missing_courseware_stops(self):
        state, args = self._prepare(
            {"courseName": "数据结构演示课", "coursewareTitle": "不存在的课件.pdf"}
        )
        self.assertIsNone(args)
        self.assertEqual(state["status"], "DONE")
        self.assertIn("没找到", state["reply"])


class CoursewareDownloadReplyTest(unittest.TestCase):
    def _reply(self, data):
        from app.graph.main_agent import _compose_reply

        state = {
            "action": {
                "tool": "courseware.download_link",
                "args": {"id": 11},
            },
            "result": data,
            "results": [],
        }
        return _compose_reply(state)

    def test_markdown_link(self):
        text = self._reply(
            {
                "coursewareId": 11,
                "fileName": "第1章讲义.pdf",
                "url": "/api/courseware/11/signed-download?token=abc",
                "expiresInSeconds": 300,
            }
        )
        self.assertIn("原文件下载链接", text)
        self.assertIn("[下载 第1章讲义.pdf](http://127.0.0.1:8080/api/courseware/11/signed-download?token=abc)", text)
        self.assertIn("300 秒内有效", text)

    def test_missing_url_says_so(self):
        text = self._reply({"fileName": "x.pdf"})
        self.assertIn("没有返回下载链接", text)


if __name__ == "__main__":
    unittest.main()
