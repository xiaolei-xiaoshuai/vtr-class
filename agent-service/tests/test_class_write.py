"""教学班写入（class.create / update / add_students / remove_student / archive）测试。

覆盖：yaml 工具声明 / 路由（建班、改名、加学生、移出、归档、只读不被劫持）/
姓名 → 学生 id 解析 / 参数归一化 / 回复文案 / R3 双确认 / 核对入口 / 写后回读。
不依赖 VTR 服务与真实模型：所有接口调用都用 mock 顶掉。
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

COURSE = "数据结构演示课"

CLASSES = [
    {"id": 1, "className": "数据结构演示课 · 2026 级 1 班", "courseId": 10, "studentCount": 4},
    {"id": 2, "className": "数据结构演示课 · 2026 级 2 班", "courseId": 10, "studentCount": 3},
    {"id": 3, "className": "操作系统原理 · 2026 级 1 班", "courseId": 11, "studentCount": 5},
]

STUDENTS = [
    {"id": 101, "nickname": "张三", "username": "zhangsan"},
    {"id": 102, "nickname": "李四", "username": "lisi"},
    {"id": 103, "nickname": "王五", "username": "wangwu"},
]


class ClassWriteToolsTest(unittest.TestCase):
    def setUp(self):
        from app.tools.registry import load_tools

        self.tools = load_tools()

    def test_write_tools_loaded(self):
        for name in (
            "class.create",
            "class.update",
            "class.add_students",
            "class.remove_student",
            "class.archive",
        ):
            self.assertIn(name, self.tools, name)

    def test_create_is_r2_and_posts_to_classrooms(self):
        spec = self.tools["class.create"]
        self.assertEqual(spec.risk, "R2")
        self.assertEqual(spec.method, "POST")
        self.assertEqual(spec.path, "/api/classrooms")
        self.assertIn("courseId", spec.body)
        self.assertIn("className", spec.body)

    def test_update_is_r2_put(self):
        spec = self.tools["class.update"]
        self.assertEqual(spec.risk, "R2")
        self.assertEqual(spec.method, "PUT")
        self.assertEqual(spec.path, "/api/classrooms/{id}")

    def test_add_students_is_r2_and_supports_two_inputs(self):
        spec = self.tools["class.add_students"]
        self.assertEqual(spec.risk, "R2")
        self.assertEqual(spec.path, "/api/classrooms/students")
        self.assertIn("studentIds", spec.body)
        self.assertIn("studentNumbers", spec.body)

    def test_remove_student_is_r3(self):
        spec = self.tools["class.remove_student"]
        self.assertEqual(spec.risk, "R3")
        self.assertEqual(spec.method, "DELETE")
        self.assertEqual(spec.path, "/api/classrooms/{classroomId}/students/{studentId}")

    def test_archive_is_r2(self):
        spec = self.tools["class.archive"]
        self.assertEqual(spec.risk, "R2")
        self.assertEqual(spec.path, "/api/classrooms/{id}/archive")

    def test_agent_allowlist_covers_write_tools(self):
        from app.guard.tool_policy import tool_allowed

        for name in (
            "class.create",
            "class.update",
            "class.add_students",
            "class.remove_student",
            "class.archive",
        ):
            ok, reason = tool_allowed("class-builder", name)
            self.assertTrue(ok, f"{name}: {reason}")


class ClassWriteRoutingTest(unittest.TestCase):
    def _route(self, text: str) -> dict:
        from app.routing.router import route

        return route(text)

    def test_create_with_both_names(self):
        result = self._route(f"在《{COURSE}》下建一个《1 班》")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "class.create")
        self.assertEqual(result["args"]["courseName"], COURSE)
        self.assertEqual(result["args"]["className"], "1 班")

    def test_create_with_name_call(self):
        result = self._route(f"在《{COURSE}》下建一个教学班，名字叫 2 班")
        self.assertEqual(result["tool"], "class.create")
        self.assertEqual(result["args"]["className"], "2 班")

    def test_create_without_course_asks_back(self):
        result = self._route("建一个教学班《1 班》")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("课程名", result["reply"])

    def test_create_without_class_name_asks_back(self):
        result = self._route(f"在《{COURSE}》下建一个教学班")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("叫什么名字", result["reply"])

    def test_update_name(self):
        result = self._route(f"把《{COURSE}》的 1 班改名叫 甲班")
        self.assertEqual(result["tool"], "class.update")
        self.assertEqual(result["args"]["newClassName"], "甲班")
        self.assertIn("1 班", result["args"]["className"])

    def test_update_name_without_jiao_prefix(self):
        result = self._route(f"把《{COURSE}》的 1 班改名 乙班")
        self.assertEqual(result["tool"], "class.update")
        self.assertEqual(result["args"]["newClassName"], "乙班")

    def test_update_without_new_name_asks_back(self):
        result = self._route(f"把《{COURSE}》的 1 班改名")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("改名叫什么", result["reply"])

    def test_add_students_by_names(self):
        result = self._route(f"把张三、李四加进《{COURSE}》的 1 班")
        self.assertEqual(result["tool"], "class.add_students")
        self.assertEqual(result["args"]["studentNames"], ["张三", "李四"])

    def test_add_students_by_numbers(self):
        result = self._route(f"把学号 2024001、2024002 加进《{COURSE}》的 1 班")
        self.assertEqual(result["tool"], "class.add_students")
        self.assertEqual(result["args"]["studentNumbers"], ["2024001", "2024002"])

    def test_add_students_short_number_asks_back(self):
        """「把 3 加进…」不能当学号，也不能悄悄建一个空名单。"""
        result = self._route(f"把 3 加进《{COURSE}》的 1 班")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("学生姓名", result["reply"])

    def test_remove_student(self):
        for text in (
            f"把张三从《{COURSE}》的 1 班移出",
            f"把李雷从《{COURSE}》的 1 班移走",
        ):
            result = self._route(text)
            self.assertEqual(result["tool"], "class.remove_student", text)
            self.assertTrue(result["args"]["studentName"], text)

    def test_archive(self):
        result = self._route(f"归档《{COURSE}》的 1 班")
        self.assertEqual(result["tool"], "class.archive")
        self.assertIn("1 班", result["args"]["className"])

    def test_read_only_not_hijacked(self):
        cases = {
            "我有哪些教学班": "class.list",
            f"《{COURSE}》的 1 班的学生名单": "class.students",
            f"《{COURSE}》有几个学生": None,
        }
        for text, tool in cases.items():
            result = self._route(text)
            self.assertNotIn(
                result.get("tool"),
                ("class.create", "class.update", "class.add_students", "class.remove_student", "class.archive"),
                text,
            )
            if tool:
                self.assertEqual(result.get("tool"), tool, text)

    def test_workbench_class_not_hijacked(self):
        result = self._route("在工作台建一个班叫高一(3)班")
        self.assertEqual(result["tool"], "workbench.class_create")


class ClassWriteArgsTest(unittest.TestCase):
    def test_class_name_alias_satisfies_required_id(self):
        from app.tools.registry import get_tool, missing_required

        spec = get_tool("class.update")
        self.assertEqual(missing_required(spec, {"className": "1 班", "newClassName": "甲班"}), [])

    def test_course_name_satisfies_required_course_id(self):
        from app.tools.registry import get_tool, missing_required

        spec = get_tool("class.create")
        self.assertEqual(missing_required(spec, {"courseName": COURSE, "className": "1 班"}), [])

    def test_student_name_satisfies_required_student_id(self):
        from app.tools.registry import get_tool, missing_required

        spec = get_tool("class.remove_student")
        self.assertEqual(
            missing_required(spec, {"className": "1 班", "studentName": "张三"}),
            [],
        )

    def test_normalize_keeps_class_aliases(self):
        from app.tools.registry import get_tool, normalize_args

        spec = get_tool("class.add_students")
        args = normalize_args(
            spec,
            {"className": "1 班", "studentNames": ["张三"], "studentNumbers": ["2024001"]},
        )
        self.assertEqual(args["className"], "1 班")
        self.assertEqual(args["studentNames"], ["张三"])
        self.assertEqual(args["studentNumbers"], ["2024001"])

    def test_update_maps_new_name_to_body(self):
        from app.tools.registry import _map_class_aliases, get_tool

        spec = get_tool("class.update")
        args = {"className": "数据结构演示课 · 2026 级 1 班", "newClassName": "甲班", "id": 1}
        _map_class_aliases(spec, args)
        self.assertEqual(args["className"], "甲班")

    def test_non_class_tool_is_untouched(self):
        from app.tools.registry import _map_class_aliases, get_tool

        spec = get_tool("course.create")
        args = {"className": "1 班", "newClassName": "甲班"}
        _map_class_aliases(spec, args)
        self.assertEqual(args["className"], "1 班")


class ClassStudentResolutionTest(unittest.TestCase):
    def _state(self):
        return {"token": "t0k", "session_id": "s1", "className": "1 班"}

    def test_names_resolve_to_ids(self):
        from app.graph.main_agent import _resolve_class_student_ids

        state = self._state()
        args = {"className": "1 班", "studentNames": ["张三", "李四"]}
        with patch("app.graph.main_agent.call_tool", return_value={"list": STUDENTS}):
            ok = _resolve_class_student_ids(state, args)
        self.assertTrue(ok)
        self.assertEqual(args["studentIds"], [101, 102])

    def test_unknown_name_blocks(self):
        from app.graph.main_agent import _resolve_class_student_ids

        state = self._state()
        args = {"className": "1 班", "studentNames": ["赵六"]}
        with patch("app.graph.main_agent.call_tool", return_value={"list": STUDENTS}):
            ok = _resolve_class_student_ids(state, args)
        self.assertFalse(ok)
        self.assertEqual(state["status"], "DONE")
        self.assertIn("查不到", state["reply"])

    def test_tool_error_blocks(self):
        from app.graph.main_agent import _resolve_class_student_ids
        from app.tools.registry import ToolError

        state = self._state()
        args = {"className": "1 班", "studentNames": ["张三"]}
        with patch(
            "app.graph.main_agent.call_tool",
            side_effect=ToolError("boom", code=500),
        ):
            ok = _resolve_class_student_ids(state, args)
        self.assertFalse(ok)
        self.assertIn("没法读取", state["reply"])

    def test_numbers_pass_through(self):
        from app.graph.main_agent import _resolve_class_student_ids

        state = self._state()
        args = {"className": "1 班", "studentNumbers": ["2024001"]}
        with patch("app.graph.main_agent.call_tool") as call:
            ok = _resolve_class_student_ids(state, args)
        self.assertTrue(ok)
        call.assert_not_called()

    def test_no_names_asks_back(self):
        from app.graph.main_agent import _resolve_class_student_ids

        state = self._state()
        args = {"className": "1 班", "studentNames": []}
        ok = _resolve_class_student_ids(state, args)
        self.assertFalse(ok)
        self.assertIn("要加哪些学生", state["reply"])

    def test_remove_resolves_exact_name(self):
        from app.graph.main_agent import _resolve_class_student_id

        state = self._state()
        args = {"className": "1 班", "studentName": "张三"}
        with patch("app.graph.main_agent.call_tool", return_value={"list": STUDENTS}):
            ok = _resolve_class_student_id(state, args)
        self.assertTrue(ok)
        self.assertEqual(args["studentId"], 101)

    def test_remove_unknown_name_blocks(self):
        from app.graph.main_agent import _resolve_class_student_id

        state = self._state()
        args = {"className": "1 班", "studentName": "赵六"}
        with patch("app.graph.main_agent.call_tool", return_value={"list": STUDENTS}):
            ok = _resolve_class_student_id(state, args)
        self.assertFalse(ok)
        self.assertIn("查不到", state["reply"])

    def test_remove_duplicate_name_blocks(self):
        from app.graph.main_agent import _resolve_class_student_id

        dup = [
            {"id": 201, "nickname": "张三"},
            {"id": 202, "nickname": "张三"},
        ]
        state = self._state()
        args = {"className": "1 班", "studentName": "张三"}
        with patch("app.graph.main_agent.call_tool", return_value={"list": dup}):
            ok = _resolve_class_student_id(state, args)
        self.assertFalse(ok)
        self.assertIn("2 个学生", state["reply"])


class ClassWriteReplyTest(unittest.TestCase):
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
            "class.create",
            1,
            {"courseName": COURSE, "className": "1 班", "courseId": 10},
            courseName=COURSE,
            className="1 班",
        )
        self.assertIn("建好教学班《1 班》", text)
        self.assertIn(f"《{COURSE}》", text)
        self.assertIn("/courses/10", text)

    def test_update_reply_mentions_new_name(self):
        text = self._reply(
            "class.update",
            None,
            {"className": "1 班", "newClassName": "甲班", "id": 1, "courseId": 10},
            className="1 班",
        )
        self.assertIn("改名为《甲班》", text)

    def test_archive_reply(self):
        text = self._reply(
            "class.archive",
            None,
            {"className": "1 班", "id": 1, "courseId": 10},
            className="1 班",
        )
        self.assertIn("已归档教学班《1 班》", text)
        self.assertIn("学生关系保留", text)

    def test_add_students_reply_by_name(self):
        text = self._reply(
            "class.add_students",
            None,
            {"className": "1 班", "studentNames": ["张三", "李四"], "classroomId": 1},
            className="1 班",
        )
        self.assertIn("张三、李四", text)
        self.assertIn("加进教学班《1 班》", text)

    def test_add_students_reply_by_number(self):
        text = self._reply(
            "class.add_students",
            None,
            {"className": "1 班", "studentNumbers": ["2024001"], "classroomId": 1},
            className="1 班",
        )
        self.assertIn("学号 2024001", text)

    def test_remove_student_reply(self):
        text = self._reply(
            "class.remove_student",
            None,
            {"className": "1 班", "studentName": "张三", "classroomId": 1, "studentId": 101},
            className="1 班",
        )
        self.assertIn("已把张三移出教学班《1 班》", text)
        self.assertIn("账号和课程学习记录都还在", text)


class ClassWriteLinksTest(unittest.TestCase):
    def test_class_links_point_to_course_workspace(self):
        from app.links import target_for

        label, path = target_for(
            "class.add_students",
            {"className": "1 班", "courseId": 10},
            None,
        )
        self.assertIn("1 班", label)
        self.assertEqual(path, "/courses/10")

    def test_class_link_without_course_falls_back(self):
        from app.links import target_for

        target = target_for("class.archive", {"className": "1 班"}, None)
        self.assertIsNotNone(target)
        self.assertEqual(target[1], "/courseware")


class ClassVerifyTest(unittest.TestCase):
    def test_verify_class_found_by_id(self):
        from app.graph.main_agent import _verify_class

        state = {"token": "t", "results": []}
        with patch("app.graph.main_agent.call_tool", return_value={"list": CLASSES}):
            payload = _verify_class(state, 1)
        self.assertTrue(payload["verified"])
        self.assertEqual(payload["className"], "数据结构演示课 · 2026 级 1 班")

    def test_verify_class_rename(self):
        from app.graph.main_agent import _verify_class

        state = {"token": "t", "results": []}
        renamed = [{"id": 1, "className": "甲班", "courseId": 10}]
        with patch("app.graph.main_agent.call_tool", return_value={"list": renamed}):
            payload = _verify_class(state, 1, "甲班")
        self.assertTrue(payload["verified"])

    def test_verify_class_rename_mismatch(self):
        from app.graph.main_agent import _verify_class

        state = {"token": "t", "results": []}
        with patch("app.graph.main_agent.call_tool", return_value={"list": CLASSES}):
            payload = _verify_class(state, 1, "甲班")
        self.assertFalse(payload["verified"])

    def test_verify_archived_absent_from_active(self):
        from app.graph.main_agent import _verify_class_archived

        state = {"token": "t", "results": []}
        remaining = [c for c in CLASSES if c["id"] != 1]
        with patch("app.graph.main_agent.call_tool", return_value={"list": remaining}):
            payload = _verify_class_archived(state, 1)
        self.assertTrue(payload["verified"])
        self.assertTrue(payload["archived"])

    def test_verify_archived_still_present(self):
        from app.graph.main_agent import _verify_class_archived

        state = {"token": "t", "results": []}
        with patch("app.graph.main_agent.call_tool", return_value={"list": CLASSES}):
            payload = _verify_class_archived(state, 1)
        self.assertFalse(payload["verified"])

    def test_verify_roster_added(self):
        from app.graph.main_agent import _verify_class_roster

        state = {"token": "t", "results": []}
        with patch("app.graph.main_agent.call_tool", return_value={"list": STUDENTS}):
            payload = _verify_class_roster(state, 1, expect_ids=[101])
        self.assertTrue(payload["verified"])

    def test_verify_roster_removed(self):
        from app.graph.main_agent import _verify_class_roster

        state = {"token": "t", "results": []}
        remaining = [s for s in STUDENTS if s["id"] != 101]
        with patch("app.graph.main_agent.call_tool", return_value={"list": remaining}):
            payload = _verify_class_roster(state, 1, expect_ids=[101], absent=True)
        self.assertTrue(payload["verified"])


if __name__ == "__main__":
    unittest.main()
