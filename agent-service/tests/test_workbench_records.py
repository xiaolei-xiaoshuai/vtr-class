"""工作台座位 / 成绩写入（P3 第二批 + 第三批自动排座）的测试。

覆盖：工具声明 / 路由（写、清空、只读转全景、自动排座）/ 执行层班级与学生解析 /
回复文案 / 子 Agent 白名单 / 不抢其它域。不依赖 VTR 服务与真实模型。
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


class WbRecordToolsTest(unittest.TestCase):
    def setUp(self):
        from app.tools.registry import load_tools

        self.tools = load_tools()

    def test_yaml_tools_loaded(self):
        for name in (
            "workbench.seat_set",
            "workbench.seat_clear",
            "workbench.score_set",
            "workbench.score_clear",
            "workbench.seat_auto",
        ):
            self.assertIn(name, self.tools, name)

    def test_all_are_r2(self):
        for name in (
            "workbench.seat_set",
            "workbench.seat_clear",
            "workbench.score_set",
            "workbench.score_clear",
            "workbench.seat_auto",
        ):
            self.assertEqual(self.tools[name].risk, "R2", name)

    def test_methods_and_paths(self):
        expected = {
            "workbench.seat_set": ("PUT", "/api/workbench/classes/{id}/seats"),
            "workbench.seat_clear": ("DELETE", "/api/workbench/classes/{id}/seats"),
            "workbench.score_set": ("PUT", "/api/workbench/classes/{id}/scores"),
            "workbench.score_clear": ("DELETE", "/api/workbench/classes/{id}/scores"),
            "workbench.seat_auto": ("POST", "/api/workbench/classes/{id}/seats/auto"),
        }
        for name, (method, path) in expected.items():
            spec = self.tools[name]
            self.assertEqual(spec.method, method, name)
            self.assertEqual(spec.path, path, name)

    def test_required_fields(self):
        self.assertEqual(
            self.tools["workbench.seat_set"].required, ["id", "student", "seat"]
        )
        self.assertEqual(
            self.tools["workbench.seat_clear"].required, ["id", "student"]
        )
        self.assertEqual(
            self.tools["workbench.score_set"].required,
            ["id", "exam", "student", "score"],
        )
        self.assertEqual(
            self.tools["workbench.score_clear"].required, ["id", "exam", "student"]
        )
        self.assertEqual(
            self.tools["workbench.seat_auto"].required, ["id", "rows", "cols"]
        )

    def test_seat_auto_defaults(self):
        spec = self.tools["workbench.seat_auto"]
        self.assertEqual(spec.defaults.get("startRow"), 0)
        self.assertEqual(spec.defaults.get("startCol"), 0)
        self.assertEqual(spec.defaults.get("keepExisting"), False)

    def test_clear_passes_fields_in_query(self):
        self.assertIn("student", self.tools["workbench.seat_clear"].query)
        for field in ("exam", "student", "part"):
            self.assertIn(field, self.tools["workbench.score_clear"].query)


class WbRecordRoutingTest(unittest.TestCase):
    def _route(self, text: str) -> dict:
        from app.routing.router import route

        return route(text)

    def test_seat_set(self):
        for text, seat in (
            ("把P9全景演示班的张三安排到第3排第2列的座位", "2-1"),
            ("把P9全景演示班张三的座位调到 L0", "L0"),
            ("给工作台高一(3)班的张三安排到 2-1 座位", "2-1"),
        ):
            result = self._route(text)
            self.assertEqual(result["kind"], "action", text)
            self.assertEqual(result["tool"], "workbench.seat_set", text)
            self.assertEqual(result["args"].get("seat"), seat, text)
            self.assertEqual(result["args"].get("studentName"), "张三", text)

    def test_seat_clear(self):
        result = self._route("取消P9全景演示班张三的座位")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "workbench.seat_clear")
        self.assertEqual(result["args"].get("studentName"), "张三")

    def test_single_char_name_with_tongxue(self):
        result = self._route("把P9全景演示班的丙同学安排到第3排第2列的座位")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "workbench.seat_set")
        self.assertEqual(result["args"].get("studentName"), "丙同学")
        self.assertEqual(result["args"].get("seat"), "2-1")

    def test_seat_missing_seat_clarifies(self):
        result = self._route("把P9全景演示班的张三安排座位")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("哪个座位", result.get("reply", ""))

    def test_score_set(self):
        for text, score in (
            ("给P9全景演示班的张三登记《P9 期中演示》成绩 88", 88),
            ("把P9全景演示班张三的《P9 期中演示》成绩改成 90", 90),
            ("P9全景演示班《P9 期中演示》张三 88 分", 88),
        ):
            result = self._route(text)
            self.assertEqual(result["kind"], "action", text)
            self.assertEqual(result["tool"], "workbench.score_set", text)
            self.assertEqual(result["args"].get("examName"), "P9 期中演示", text)
            self.assertEqual(result["args"].get("studentName"), "张三", text)
            self.assertEqual(result["args"].get("score"), score, text)

    def test_score_clear(self):
        result = self._route("清空P9全景演示班张三的《P9 期中演示》成绩")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "workbench.score_clear")
        self.assertEqual(result["args"].get("examName"), "P9 期中演示")
        self.assertEqual(result["args"].get("studentName"), "张三")

    def test_score_missing_exam_clarifies(self):
        result = self._route("给P9全景演示班的张三登记成绩 88")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("哪场考试", result.get("reply", ""))

    def test_score_missing_value_clarifies(self):
        result = self._route("给P9全景演示班的张三登记《P9 期中演示》成绩")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("多少分", result.get("reply", ""))

    def test_reads_go_to_overview(self):
        for text in (
            "P9全景演示班的成绩",
            "P9全景演示班的座位",
            "P9全景演示班的张三座位在哪",
            "P9全景演示班的张三成绩是多少",
        ):
            result = self._route(text)
            self.assertEqual(result["kind"], "action", text)
            self.assertEqual(result["tool"], "workbench.class_overview", text)

    def test_not_hijack_exam_delete(self):
        result = self._route("删除《数据结构演示课》的考试《期中考试》")
        self.assertEqual(result.get("tool"), "exam.delete")

    def test_not_hijack_courseware_delete(self):
        result = self._route("删掉《操作系统原理》里的《第1章讲义.pdf》")
        self.assertEqual(result.get("tool"), "courseware.delete")

    def test_not_hijack_schedule(self):
        result = self._route("给P9全景演示班排周四第6节")
        self.assertEqual(result.get("tool"), "workbench.timetable_set")
        result = self._route("P9全景演示班周三值日：张三、李四")
        self.assertEqual(result.get("tool"), "workbench.duty_set")

    def test_seat_auto_basic(self):
        result = self._route("给P9全景演示班自动排座，5 排 6 列")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "workbench.seat_auto")
        self.assertEqual(result["args"]["className"], "P9全景演示班")
        self.assertEqual(result["args"]["rows"], 5)
        self.assertEqual(result["args"]["cols"], 6)
        self.assertEqual(result["args"]["startRow"], 0)
        self.assertEqual(result["args"]["startCol"], 0)
        self.assertEqual(result["args"]["keepExisting"], False)

    def test_seat_auto_keep_existing(self):
        result = self._route("给P9全景演示班自动排座，4 排 8 列，保留已有座位")
        self.assertEqual(result["tool"], "workbench.seat_auto")
        self.assertTrue(result["args"]["keepExisting"])

    def test_seat_auto_start_offset(self):
        result = self._route("给P9全景演示班自动排座，5 排 6 列，从第 2 排第 3 列开始")
        self.assertEqual(result["tool"], "workbench.seat_auto")
        self.assertEqual(result["args"]["startRow"], 1)
        self.assertEqual(result["args"]["startCol"], 2)

    def test_seat_auto_missing_grid_clarifies(self):
        result = self._route("给P9全景演示班自动排座")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("几排 × 几列", result.get("reply", ""))
        result = self._route("给P9全景演示班自动排座 5 排")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("每排几列", result.get("reply", ""))

    def test_seat_auto_not_single_student(self):
        # 「把张三排座位」是单个学生，应交给 seat_set / 全景，不抢成自动排座
        result = self._route("把P9全景演示班的张三排座位")
        self.assertNotEqual(result.get("tool"), "workbench.seat_auto")

    def test_unsupported_message_mentions_seat_and_score(self):
        result = self._route("帮我写一份值日表")
        self.assertEqual(result["kind"], "help")
        self.assertIn("单个学生的座位", result.get("reply", ""))
        self.assertIn("成绩", result.get("reply", ""))


class WbRecordPrepareTest(unittest.TestCase):
    """执行层：className → stateId；学生姓名 → 学生 stateId；考试标题留在 exam。"""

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

    def test_seat_set_resolves_class_and_student(self):
        state, args = self._prepare(
            "workbench.seat_set",
            {"className": "P9全景演示班", "studentName": "张三", "seat": "2-1"},
        )
        self.assertIsNotNone(args, state.get("reply"))
        self.assertEqual(args["id"], "c_p9_overview")
        self.assertEqual(args["student"], "s_p9_a")
        self.assertEqual(args["seat"], "2-1")

    def test_seat_clear_resolves_student(self):
        state, args = self._prepare(
            "workbench.seat_clear",
            {"className": "P9全景演示班", "studentName": "李四"},
        )
        self.assertIsNotNone(args, state.get("reply"))
        self.assertEqual(args["student"], "s_p9_b")

    def test_seat_set_resolves_single_char_name_with_tongxue(self):
        students = [{"id": 13, "stateId": "s_p9_c", "name": "丙同学", "studentNo": "P9003"}]
        state, args = self._prepare(
            "workbench.seat_set",
            {"className": "P9全景演示班", "studentName": "丙同学", "seat": "2-1"},
            students=students,
        )
        self.assertIsNotNone(args, state.get("reply"))
        self.assertEqual(args["student"], "s_p9_c")

    def test_seat_missing_student_stops(self):
        state, args = self._prepare(
            "workbench.seat_set",
            {"className": "P9全景演示班", "studentName": "赵六", "seat": "2-1"},
        )
        self.assertIsNone(args)
        self.assertEqual(state["status"], "DONE")
        self.assertIn("没有找到", state["reply"])

    def test_score_set_resolves_student_and_keeps_exam(self):
        state, args = self._prepare(
            "workbench.score_set",
            {
                "className": "P9全景演示班",
                "examName": "P9 期中演示",
                "studentName": "张三",
                "score": 88,
            },
        )
        self.assertIsNotNone(args, state.get("reply"))
        self.assertEqual(args["id"], "c_p9_overview")
        self.assertEqual(args["student"], "s_p9_a")
        self.assertEqual(args["exam"], "P9 期中演示")
        self.assertEqual(args["score"], 88)

    def test_score_clear_resolves_student(self):
        state, args = self._prepare(
            "workbench.score_clear",
            {
                "className": "P9全景演示班",
                "examName": "P9 期中演示",
                "studentName": "王五",
            },
        )
        self.assertIsNotNone(args, state.get("reply"))
        self.assertEqual(args["student"], "s_p9_c")
        self.assertEqual(args["exam"], "P9 期中演示")

    def test_score_missing_value_stops(self):
        state, args = self._prepare(
            "workbench.score_set",
            {
                "className": "P9全景演示班",
                "examName": "P9 期中演示",
                "studentName": "张三",
            },
        )
        self.assertIsNone(args)
        self.assertEqual(state["status"], "DONE")
        self.assertIn("多少分", state["reply"])

    def test_class_not_found_stops(self):
        state, args = self._prepare(
            "workbench.seat_set",
            {"className": "不存在的班", "studentName": "张三", "seat": "2-1"},
        )
        self.assertIsNone(args)
        self.assertIn("没找到", state["reply"])

    def test_seat_auto_resolves_class(self):
        state, args = self._prepare(
            "workbench.seat_auto",
            {"className": "P9全景演示班", "rows": 5, "cols": 6},
        )
        self.assertIsNotNone(args, state.get("reply"))
        self.assertEqual(args["id"], "c_p9_overview")
        self.assertEqual(args["rows"], 5)
        self.assertEqual(args["cols"], 6)

    def test_seat_auto_class_not_found_stops(self):
        state, args = self._prepare(
            "workbench.seat_auto",
            {"className": "不存在的班", "rows": 5, "cols": 6},
        )
        self.assertIsNone(args)
        self.assertIn("没找到", state["reply"])


class WbRecordReplyTest(unittest.TestCase):
    def _reply(self, tool, data, args, **extra):
        from app.graph.main_agent import _compose_reply

        state = {
            "action": {"tool": tool, "args": args},
            "result": data,
            "results": [],
            **extra,
        }
        return _compose_reply(state)

    def test_seat_set_reply(self):
        text = self._reply(
            "workbench.seat_set",
            {"className": "P9全景演示班", "student": "张三", "seat": "2-1"},
            {"className": "P9全景演示班", "studentName": "张三", "seat": "2-1"},
        )
        self.assertIn("已把《P9全景演示班》的张三安排到座位 2-1", text)
        self.assertNotIn("/workbench", text)

    def test_seat_clear_reply(self):
        text = self._reply(
            "workbench.seat_clear",
            {"className": "P9全景演示班", "student": "张三", "cleared": True},
            {"className": "P9全景演示班", "studentName": "张三"},
        )
        self.assertIn("已清空《P9全景演示班》张三的座位", text)

    def test_seat_clear_nothing_reply(self):
        text = self._reply(
            "workbench.seat_clear",
            {"className": "P9全景演示班", "student": "张三", "cleared": False},
            {"className": "P9全景演示班", "studentName": "张三"},
        )
        self.assertIn("本来就没排座位", text)

    def test_score_set_reply(self):
        text = self._reply(
            "workbench.score_set",
            {
                "className": "P9全景演示班",
                "student": "张三",
                "examName": "P9 期中演示",
                "part": "成绩",
                "score": 88,
                "full": 100,
            },
            {"className": "P9全景演示班", "studentName": "张三", "examName": "P9 期中演示"},
        )
        self.assertIn("已登记《P9全景演示班》张三的《P9 期中演示》成绩（成绩）：88 / 100", text)

    def test_score_clear_reply(self):
        text = self._reply(
            "workbench.score_clear",
            {
                "className": "P9全景演示班",
                "student": "张三",
                "examName": "P9 期中演示",
                "part": "成绩",
                "cleared": True,
            },
            {"className": "P9全景演示班", "studentName": "张三", "examName": "P9 期中演示"},
        )
        self.assertIn("已清空《P9全景演示班》张三的《P9 期中演示》成绩（成绩）", text)

    def test_score_clear_nothing_reply(self):
        text = self._reply(
            "workbench.score_clear",
            {
                "className": "P9全景演示班",
                "student": "张三",
                "examName": "P9 期中演示",
                "part": "成绩",
                "cleared": False,
            },
            {"className": "P9全景演示班", "studentName": "张三", "examName": "P9 期中演示"},
        )
        self.assertIn("本来就没登记成绩", text)

    def test_seat_auto_reply(self):
        data = {
            "overview": {
                "className": "P9全景演示班",
                "seats": [
                    {"student": "甲同学", "seat": "0-0"},
                    {"student": "乙同学", "seat": "0-1"},
                    {"student": "丙同学", "seat": "0-2"},
                ],
            },
            "verified": True,
        }
        text = self._reply(
            "workbench.seat_auto",
            data,
            {"className": "P9全景演示班", "rows": 1, "cols": 3, "keepExisting": False},
        )
        self.assertIn("先清空原有座位", text)
        self.assertIn("按 1 排 × 3 列自动排座", text)
        self.assertIn("当前 3 人排座", text)
        self.assertIn("甲同学（0-0）", text)
        self.assertNotIn("/workbench", text)

    def test_seat_auto_keep_existing_reply(self):
        data = {
            "overview": {
                "className": "P9全景演示班",
                "seats": [
                    {"student": "甲同学", "seat": "L0"},
                    {"student": "乙同学", "seat": "M0"},
                    {"student": "丙同学", "seat": ""},
                ],
            },
            "verified": True,
        }
        text = self._reply(
            "workbench.seat_auto",
            data,
            {"className": "P9全景演示班", "rows": 1, "cols": 3, "keepExisting": True},
        )
        self.assertIn("保留已有座位", text)
        self.assertIn("当前 2 人排座", text)


class WbRecordWhitelistTest(unittest.TestCase):
    def test_workbuilder_may_use_record_tools(self):
        from app.guard.tool_policy import describe_agents

        agents = {a["id"]: a for a in describe_agents()}
        allowed = agents["workbench-builder"].get("allow", [])
        for name in (
            "workbench.seat_set",
            "workbench.seat_clear",
            "workbench.score_set",
            "workbench.score_clear",
            "workbench.seat_auto",
        ):
            self.assertIn(name, allowed, name)


if __name__ == "__main__":
    unittest.main()
