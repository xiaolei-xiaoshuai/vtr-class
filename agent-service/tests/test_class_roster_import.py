"""教学班名单文件导入的测试：工具声明 / 路由 / 附件注入 / 执行层串联。"""

from __future__ import annotations

import unittest

COURSES = [{"id": 10, "courseName": "数据结构演示课"}]
CLASSES = [{"id": 1, "className": "数据结构演示课 1 班", "stateId": "c1"}]
PARSED = {
    "total": 2,
    "skipped": 0,
    "students": [
        {"studentNumber": "2024001", "name": "张三"},
        {"studentNumber": "2024002", "name": "李四"},
    ],
}


class RosterImportToolsTest(unittest.TestCase):
    def test_tool_loaded(self):
        from app.tools.registry import get_tool

        spec = get_tool("class.parse_roster")
        self.assertEqual(spec.risk, "R0")
        self.assertEqual(spec.method, "POST")
        self.assertEqual(spec.path, "/api/students/parse-roster")
        self.assertTrue(spec.multipart)
        self.assertEqual(spec.required, ["file"])

    def test_class_builder_allowed(self):
        from app.guard.tool_policy import describe_agents

        agents = {a["id"]: a for a in describe_agents()}
        self.assertIn("class.*", agents["class-builder"]["allow"])


class RosterImportRoutingTest(unittest.TestCase):
    def test_roster_file_gives_two_steps(self):
        from app.routing.router import route

        result = route(
            "把这份名单导入《数据结构演示课》的 1 班",
            ["名单.csv"],
        )
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "class.parse_roster")
        steps = result["steps"]
        self.assertEqual([s["tool"] for s in steps], ["class.parse_roster", "class.add_students"])
        self.assertEqual(steps[0]["args"]["fileName"], "名单.csv")
        self.assertTrue(steps[1]["args"]["_defer_roster"])
        self.assertEqual(steps[1]["args"]["className"], "数据结构演示课 1 班")

    def test_xlsx_roster(self):
        from app.routing.router import route

        result = route("把《数据结构演示课》的 1 班名单导入", ["学生名单.xlsx"])
        self.assertEqual(result["tool"], "class.parse_roster")
        self.assertEqual(result["steps"][0]["args"]["fileName"], "学生名单.xlsx")

    def test_no_file_asks_for_file_or_numbers(self):
        from app.routing.router import route

        result = route("导入《数据结构演示课》的 1 班名单")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("CSV / Excel", result["reply"])

    def test_numbers_still_go_direct(self):
        from app.routing.router import route

        result = route("把学号 2024001、2024002 导入《数据结构演示课》的 1 班")
        self.assertEqual(result["tool"], "class.add_students")
        self.assertEqual(result["args"]["studentNumbers"], ["2024001", "2024002"])


class RosterImportAttachmentTest(unittest.TestCase):
    def test_file_path_injected(self):
        from app.graph.main_agent import _expand_attachments

        files = [{
            "fileName": "名单.csv",
            "fileType": "text/csv",
            "fileSize": 100,
            "filePath": "/tmp/agent/attachments/roster.csv",
        }]
        steps = [{
            "tool": "class.parse_roster",
            "args": {"fileName": "名单.csv"},
        }]
        out = _expand_attachments({"attachments": files}, steps)
        self.assertEqual(out[0]["tool"], "class.parse_roster")
        self.assertEqual(out[0]["args"]["filePath"], "/tmp/agent/attachments/roster.csv")


class RosterImportPrepareTest(unittest.TestCase):
    def test_defer_roster_skips_student_resolution(self):
        from unittest.mock import patch

        import app.graph.main_agent as ma

        def call(spec, args, token):  # noqa: ARG001
            if spec.name == "course.list":
                return COURSES
            if spec.name == "class.list":
                return CLASSES
            raise AssertionError(f"unexpected tool {spec.name}")

        state = {"token": "t", "session_id": "s", "results": []}
        with patch("app.graph.main_agent.call_tool", side_effect=call):
            args = ma._prepare_action(
                state,
                "class.add_students",
                {
                    "className": "数据结构演示课 1 班",
                    "courseName": "数据结构演示课",
                    "_defer_roster": True,
                },
            )
        self.assertIsNotNone(args, state.get("reply"))
        self.assertTrue(args["_defer_roster"])
        self.assertEqual(args["classroomId"], 1)
        self.assertNotIn("studentNumbers", args)


if __name__ == "__main__":
    unittest.main()
