"""工作台课表 / 值日写入（P3）的测试。

覆盖：工具声明 / 路由（写、删、清空、只读不抢）/ 执行层班级与学生解析 /
回复文案 / 子 Agent 白名单。不依赖 VTR 服务与真实模型。
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

CLASSES = [
    {"id": 3, "stateId": "c_p9_overview", "name": "P9全景演示班", "room": "B-303", "studentCount": 3},
    {"id": 4, "stateId": "cmwr4p05uf6g", "name": "高一(11)班", "room": "", "studentCount": 0},
]
STUDENTS = [
    {"id": 11, "stateId": "s_p9_a", "name": "张三", "studentNo": "P9001"},
    {"id": 12, "stateId": "s_p9_b", "name": "李四", "studentNo": "P9002"},
    {"id": 13, "stateId": "s_p9_c", "name": "王五", "studentNo": "P9003"},
]


def _fake_call(spec, args, token):  # noqa: ARG001
    if spec.name == "workbench.class_list":
        return CLASSES
    if spec.name == "workbench.student_list":
        return STUDENTS
    raise AssertionError(f"unexpected tool {spec.name}")


class WbScheduleToolsTest(unittest.TestCase):
    def setUp(self):
        from app.tools.registry import load_tools

        self.tools = load_tools()

    def test_yaml_tools_loaded(self):
        for name in (
            "workbench.timetable_set",
            "workbench.timetable_remove",
            "workbench.duty_set",
            "workbench.duty_clear",
            "workbench.timetable_batch",
        ):
            self.assertIn(name, self.tools, name)

    def test_all_are_r2(self):
        for name in (
            "workbench.timetable_set",
            "workbench.timetable_remove",
            "workbench.duty_set",
            "workbench.duty_clear",
            "workbench.timetable_batch",
        ):
            self.assertEqual(self.tools[name].risk, "R2", name)

    def test_methods_and_paths(self):
        expected = {
            "workbench.timetable_set": ("PUT", "/api/workbench/classes/{id}/timetable"),
            "workbench.timetable_remove": ("DELETE", "/api/workbench/classes/{id}/timetable"),
            "workbench.duty_set": ("PUT", "/api/workbench/classes/{id}/duty"),
            "workbench.duty_clear": ("DELETE", "/api/workbench/classes/{id}/duty"),
            "workbench.timetable_batch": ("PUT", "/api/workbench/classes/{id}/timetable/batch"),
        }
        for name, (method, path) in expected.items():
            spec = self.tools[name]
            self.assertEqual(spec.method, method, name)
            self.assertEqual(spec.path, path, name)

    def test_required_fields(self):
        self.assertEqual(
            self.tools["workbench.timetable_set"].required, ["id", "day", "period"]
        )
        self.assertEqual(
            self.tools["workbench.timetable_remove"].required, ["id", "day", "period"]
        )
        self.assertEqual(self.tools["workbench.duty_set"].required, ["id", "day", "students"])
        self.assertEqual(self.tools["workbench.duty_clear"].required, ["id", "day"])
        self.assertEqual(self.tools["workbench.timetable_batch"].required, ["id", "cells"])

    def test_timetable_set_has_default_kind(self):
        self.assertEqual(self.tools["workbench.timetable_set"].defaults.get("kind"), "正课")

    def test_remove_and_clear_pass_day_in_query(self):
        self.assertIn("day", self.tools["workbench.timetable_remove"].query)
        self.assertIn("period", self.tools["workbench.timetable_remove"].query)
        self.assertIn("day", self.tools["workbench.duty_clear"].query)


class WbScheduleRoutingTest(unittest.TestCase):
    def _route(self, text: str) -> dict:
        from app.routing.router import route

        return route(text)

    def test_timetable_set(self):
        for text, day, period in (
            ("给P9全景演示班排课：周一第1节", 1, "第1节"),
            ("把P9全景演示班排到周二第3节", 2, "第3节"),
            ("给高一(3)班安排周三第2节", 3, "第2节"),
            ("给P9全景演示班排周四第6节", 4, "第6节"),
        ):
            result = self._route(text)
            self.assertEqual(result["kind"], "action", text)
            self.assertEqual(result["tool"], "workbench.timetable_set", text)
            self.assertEqual(result["args"].get("day"), day, text)
            self.assertEqual(result["args"].get("period"), period, text)

    def test_timetable_set_keeps_room(self):
        result = self._route("把P9全景演示班排到周二第3节，教室B-303")
        self.assertEqual(result["args"].get("room"), "B-303")

    def test_timetable_remove(self):
        for text in (
            "取消P9全景演示班周一第1节的课",
            "把P9全景演示班周一第1节的课删掉",
            "把P9全景演示班周一第1节去掉",
        ):
            result = self._route(text)
            self.assertEqual(result["kind"], "action", text)
            self.assertEqual(result["tool"], "workbench.timetable_remove", text)
            self.assertEqual(result["args"].get("day"), 1, text)
            self.assertEqual(result["args"].get("period"), "第1节", text)

    def test_timetable_batch(self):
        result = self._route("给P9全景演示班整表调课，周一第1节 正课、周二第1节 早读")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "workbench.timetable_batch")
        self.assertEqual(result["args"]["className"], "P9全景演示班")
        cells = result["args"]["cells"]
        self.assertEqual(len(cells), 2)
        self.assertEqual(cells[0]["day"], 1)
        self.assertEqual(cells[0]["period"], "第1节")
        self.assertEqual(cells[0]["kind"], "正课")
        self.assertEqual(cells[1]["day"], 2)
        self.assertEqual(cells[1]["period"], "第1节")
        self.assertEqual(cells[1]["kind"], "早读")

    def test_timetable_batch_missing_class_clarifies(self):
        result = self._route("整表调课，周一第1节 正课")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("班级名", result.get("reply", ""))

    def test_timetable_batch_missing_cells_clarifies(self):
        result = self._route("给P9全景演示班整表调课")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("周几", result.get("reply", ""))

    def test_timetable_set_not_hijacked_by_batch(self):
        # 单格排课不能被「整表调课」抢
        result = self._route("给P9全景演示班排周一第1节")
        self.assertEqual(result.get("tool"), "workbench.timetable_set")

    def test_duty_set(self):
        for text in (
            "P9全景演示班周三值日：张三、李四",
            "把张三和李四排到P9全景演示班周三值日",
            "给P9全景演示班排周三值日：张三、李四",
        ):
            result = self._route(text)
            self.assertEqual(result["kind"], "action", text)
            self.assertEqual(result["tool"], "workbench.duty_set", text)
            self.assertEqual(result["args"].get("day"), 3, text)
            self.assertEqual(result["args"].get("students"), ["张三", "李四"], text)

    def test_duty_clear(self):
        result = self._route("清空P9全景演示班周三的值日")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "workbench.duty_clear")
        self.assertEqual(result["args"].get("day"), 3)

    def test_duty_missing_students_clarifies(self):
        result = self._route("给P9全景演示班排周三值日")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("张三、李四", result.get("reply", ""))

    def test_reads_go_to_overview(self):
        for text in (
            "P9全景演示班的课表",
            "P9全景演示班周一第1节是什么课",
            "P9全景演示班周三值日是谁",
            "工作台高一(3)班这周的值日怎么排的",
            "工作台高一(3)班周三的值日安排",
        ):
            result = self._route(text)
            self.assertEqual(result["kind"], "action", text)
            self.assertEqual(result["tool"], "workbench.class_overview", text)

    def test_write_without_class_clarifies(self):
        result = self._route("排课：周一第1节")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("班级名", result.get("reply", ""))

    def test_not_hijack_exam_delete(self):
        result = self._route("删除《数据结构演示课》的考试《期中考试》")
        self.assertEqual(result.get("tool"), "exam.delete")

    def test_not_hijack_courseware_delete(self):
        result = self._route("删掉《操作系统原理》里的《第1章讲义.pdf》")
        self.assertEqual(result.get("tool"), "courseware.delete")

    def test_not_hijack_templates(self):
        result = self._route("帮我写一份高一三班的班会发言稿")
        self.assertEqual(result.get("tool"), "workbench.banhui")

    def test_unsupported_message_is_current(self):
        result = self._route("帮我写一份值日表")
        self.assertEqual(result["kind"], "help")
        self.assertIn("工作台课表", result.get("reply", ""))
        self.assertIn("单个学生的座位", result.get("reply", ""))


class WbSchedulePrepareTest(unittest.TestCase):
    """执行层：className → stateId；值日姓名 → 学生 stateId。"""

    def _state(self):
        return {"token": "t0k", "session_id": "s1", "results": []}

    def _prepare(self, tool, raw_args, students=None):
        import app.graph.main_agent as ma

        def call(spec, args, token):  # noqa: ARG001
            if spec.name == "workbench.class_list":
                return CLASSES
            if spec.name == "workbench.student_list":
                return students if students is not None else STUDENTS
            raise AssertionError(f"unexpected tool {spec.name}")

        state = self._state()
        with patch("app.graph.main_agent.call_tool", side_effect=call):
            return state, ma._prepare_action(state, tool, raw_args)

    def test_timetable_batch_resolves_class(self):
        state, args = self._prepare(
            "workbench.timetable_batch",
            {
                "className": "P9全景演示班",
                "cells": [
                    {"day": 1, "period": "第1节", "kind": "正课"},
                    {"day": 2, "period": "第1节", "kind": "早读"},
                ],
            },
        )
        self.assertIsNotNone(args, state.get("reply"))
        self.assertEqual(args["id"], "c_p9_overview")
        self.assertEqual(len(args["cells"]), 2)

    def test_timetable_batch_missing_cells_stops(self):
        state, args = self._prepare(
            "workbench.timetable_batch",
            {"className": "P9全景演示班"},
        )
        self.assertIsNone(args)
        self.assertEqual(state["status"], "DONE")
        self.assertIn("周几", state["reply"])

    def test_timetable_batch_class_not_found_stops(self):
        state, args = self._prepare(
            "workbench.timetable_batch",
            {
                "className": "不存在的班",
                "cells": [{"day": 1, "period": "第1节"}],
            },
        )
        self.assertIsNone(args)
        self.assertIn("没找到", state["reply"])

    def test_timetable_set_resolves_class(self):
        state, args = self._prepare(
            "workbench.timetable_set",
            {"className": "P9全景演示班", "day": 1, "period": "第1节"},
        )
        self.assertIsNotNone(args, state.get("reply"))
        self.assertEqual(args["id"], "c_p9_overview")
        self.assertEqual(state["className"], "P9全景演示班")

    def test_timetable_missing_period_stops(self):
        state, args = self._prepare(
            "workbench.timetable_set", {"className": "P9全景演示班", "day": 1}
        )
        self.assertIsNone(args)
        self.assertEqual(state["status"], "DONE")
        self.assertIn("周几", state["reply"])

    def test_duty_set_resolves_students(self):
        state, args = self._prepare(
            "workbench.duty_set",
            {"className": "P9全景演示班", "day": 3, "students": ["张三", "P9002"]},
        )
        self.assertIsNotNone(args, state.get("reply"))
        self.assertEqual(args["id"], "c_p9_overview")
        self.assertEqual(args["students"], ["s_p9_a", "s_p9_b"])

    def test_duty_name_with_tongxue_suffix(self):
        state, args = self._prepare(
            "workbench.duty_set",
            {"className": "P9全景演示班", "day": 3, "students": ["张三同学"]},
        )
        self.assertIsNotNone(args, state.get("reply"))
        self.assertEqual(args["students"], ["s_p9_a"])

    def test_duty_unknown_student_stops(self):
        state, args = self._prepare(
            "workbench.duty_set",
            {"className": "P9全景演示班", "day": 3, "students": ["赵六"]},
        )
        self.assertIsNone(args)
        self.assertEqual(state["status"], "DONE")
        self.assertIn("赵六", state["reply"])
        self.assertIn("没有找到", state["reply"])

    def test_duty_duplicate_name_asks_for_no(self):
        students = [
            {"id": 11, "stateId": "s_a", "name": "张三", "studentNo": "P9001"},
            {"id": 12, "stateId": "s_b", "name": "张三", "studentNo": "P9002"},
        ]
        state, args = self._prepare(
            "workbench.duty_set",
            {"className": "P9全景演示班", "day": 3, "students": ["张三"]},
            students=students,
        )
        self.assertIsNone(args)
        self.assertEqual(state["status"], "DONE")
        self.assertIn("学号", state["reply"])

    def test_duty_empty_students_stops(self):
        state, args = self._prepare(
            "workbench.duty_set",
            {"className": "P9全景演示班", "day": 3, "students": []},
        )
        self.assertIsNone(args)
        self.assertEqual(state["status"], "DONE")
        self.assertIn("哪几位学生", state["reply"])

    def test_duty_clear_resolves_class(self):
        state, args = self._prepare(
            "workbench.duty_clear", {"className": "P9全景演示班", "day": 3}
        )
        self.assertIsNotNone(args, state.get("reply"))
        self.assertEqual(args["id"], "c_p9_overview")

    def test_class_not_found_stops(self):
        state, args = self._prepare(
            "workbench.timetable_set",
            {"className": "不存在的班", "day": 1, "period": "第1节"},
        )
        self.assertIsNone(args)
        self.assertIn("没找到", state["reply"])


class WbScheduleReplyTest(unittest.TestCase):
    def _reply(self, tool, data, args, **extra):
        from app.graph.main_agent import _compose_reply

        state = {
            "action": {"tool": tool, "args": args},
            "result": data,
            "results": [],
            **extra,
        }
        return _compose_reply(state)

    def test_timetable_set_reply(self):
        text = self._reply(
            "workbench.timetable_set",
            {"className": "P9全景演示班", "day": 1, "period": "第1节", "kind": "正课", "room": "B-303"},
            {"className": "P9全景演示班", "day": 1, "period": "第1节"},
        )
        self.assertIn("已把《P9全景演示班》排到周一第1节", text)
        self.assertIn("教室 B-303", text)
        self.assertNotIn("/workbench", text)

    def test_timetable_remove_reply(self):
        text = self._reply(
            "workbench.timetable_remove",
            {"className": "P9全景演示班", "day": 1, "period": "第1节", "removed": True},
            {"className": "P9全景演示班", "day": 1, "period": "第1节"},
        )
        self.assertIn("已取消《P9全景演示班》周一第1节的课", text)

    def test_timetable_remove_nothing_reply(self):
        text = self._reply(
            "workbench.timetable_remove",
            {"className": "P9全景演示班", "day": 1, "period": "第1节", "removed": False},
            {"className": "P9全景演示班", "day": 1, "period": "第1节"},
        )
        self.assertIn("本来就没有", text)

    def test_duty_set_reply(self):
        text = self._reply(
            "workbench.duty_set",
            {"className": "P9全景演示班", "day": 3, "students": ["张三", "李四"]},
            {"className": "P9全景演示班", "day": 3},
        )
        self.assertIn("已把《P9全景演示班》周三的值日排成：张三、李四", text)

    def test_duty_clear_reply(self):
        text = self._reply(
            "workbench.duty_clear",
            {"className": "P9全景演示班", "day": 3, "cleared": True},
            {"className": "P9全景演示班", "day": 3},
        )
        self.assertIn("已清空《P9全景演示班》周三的值日安排", text)

    def test_duty_clear_nothing_reply(self):
        text = self._reply(
            "workbench.duty_clear",
            {"className": "P9全景演示班", "day": 3, "cleared": False},
            {"className": "P9全景演示班", "day": 3},
        )
        self.assertIn("本来就没有值日安排", text)

    def test_timetable_batch_reply(self):
        cells = [
            {"day": 1, "period": "第1节", "kind": "正课"},
            {"day": 2, "period": "第1节", "kind": "早读"},
        ]
        data = {
            "overview": {
                "className": "P9全景演示班",
                "timetable": [
                    {"day": 1, "period": "第1节", "kind": "正课"},
                    {"day": 2, "period": "第1节", "kind": "早读"},
                ],
            },
            "verified": True,
        }
        text = self._reply(
            "workbench.timetable_batch",
            data,
            {"className": "P9全景演示班", "cells": cells},
        )
        self.assertIn("已把《P9全景演示班》整表调课", text)
        self.assertIn("周一第1节", text)
        self.assertIn("周二第1节", text)
        self.assertNotIn("/workbench", text)


class WbScheduleWhitelistTest(unittest.TestCase):
    def test_workbuilder_may_use_schedule_tools(self):
        from app.guard.tool_policy import describe_agents

        agents = {a["id"]: a for a in describe_agents()}
        allowed = agents["workbench-builder"].get("allow", [])
        for name in (
            "workbench.timetable_set",
            "workbench.timetable_remove",
            "workbench.duty_set",
            "workbench.duty_clear",
            "workbench.timetable_batch",
        ):
            self.assertIn(name, allowed, name)


if __name__ == "__main__":
    unittest.main()
