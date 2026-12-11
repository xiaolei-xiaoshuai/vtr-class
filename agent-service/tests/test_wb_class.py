"""工作台班级/学生结构化能力（wb-class）的测试。

覆盖：yaml 加载 / risk 等级 / 白名单 / 路由断言 / 越权参数保护。
不依赖 VTR 服务与真实模型。
"""

import unittest


class WbClassToolsTest(unittest.TestCase):
    def setUp(self):
        from app.tools.registry import get_tool, load_tools

        self.tools = load_tools()

    def test_yaml_tools_loaded(self):
        for name in (
            "workbench.class_list",
            "workbench.class_create",
            "workbench.class_rename",
            "workbench.student_list",
            "workbench.student_add",
            "workbench.student_remove",
        ):
            self.assertIn(name, self.tools, name)

    def test_read_tools_are_r0(self):
        for name in ("workbench.class_list", "workbench.student_list"):
            self.assertEqual(self.tools[name].risk, "R0", name)

    def test_write_tools_are_r2(self):
        for name in ("workbench.class_create", "workbench.class_rename", "workbench.student_add"):
            self.assertEqual(self.tools[name].risk, "R2", name)

    def test_student_remove_is_r3(self):
        self.assertEqual(self.tools["workbench.student_remove"].risk, "R3")

    def test_paths_point_to_workbench_api(self):
        for name, expected in (
            ("workbench.class_list", "/api/workbench/classes"),
            ("workbench.class_create", "/api/workbench/classes"),
            ("workbench.class_rename", "/api/workbench/classes/{id}"),
            ("workbench.student_list", "/api/workbench/classes/{id}/students"),
            ("workbench.student_add", "/api/workbench/classes/{id}/students"),
            ("workbench.student_remove", "/api/workbench/classes/{id}/students/{studentId}"),
        ):
            self.assertEqual(self.tools[name].path, expected, name)


class WbClassRoutingTest(unittest.TestCase):
    def _route(self, text: str) -> dict:
        from app.routing.router import route

        return route(text)

    def test_class_list(self):
        for text in ("我在工作台有哪些班", "工作台里有几个班", "看看工作台上的班级"):
            result = self._route(text)
            self.assertEqual(result["kind"], "action", text)
            self.assertEqual(result["tool"], "workbench.class_list", text)

    def test_class_create(self):
        result = self._route("在工作台建一个班叫高一三班")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "workbench.class_create")
        self.assertEqual(result["args"].get("name"), "高一三班")

    def test_student_list(self):
        for text in ("工作台的高一三班有多少人", "看看工作台高一三班的学生名单"):
            result = self._route(text)
            self.assertEqual(result["kind"], "action", text)
            self.assertEqual(result["tool"], "workbench.student_list", text)

    def test_student_add(self):
        result = self._route("给工作台的高一三班加个学生叫李雷")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "workbench.student_add")
        self.assertEqual(result["args"].get("className"), "高一三班")
        self.assertEqual(result["args"].get("name"), "李雷")

    def test_ai_template_not_hijacked(self):
        # 24 个模板里带「班会」「评语」的不能被班级/学生路由抢走
        result = self._route("帮我写一份高一三班的班会发言稿")
        self.assertNotEqual(result.get("tool"), "workbench.class_list")
        self.assertNotEqual(result.get("tool"), "workbench.class_create")

    def test_class_overview(self):
        for text in (
            "工作台高一三班的课表",
            "工作台高一(3)班这周的值日怎么排的",
            "看看工作台高一(3)班的座位",
            "工作台高一(3)班的考试成绩",
        ):
            result = self._route(text)
            self.assertEqual(result["kind"], "action", text)
            self.assertEqual(result["tool"], "workbench.class_overview", text)

    def test_bujix_zuoye_is_not_overview(self):
        # 「布置作业」是写意图，不能落到只读全景
        result = self._route("给工作台高一(3)班布置作业")
        self.assertNotEqual(result.get("tool"), "workbench.class_overview")


class WbClassAgentWhitelistTest(unittest.TestCase):
    def test_workbuilder_may_use_wb_class_tools(self):
        from app.guard.tool_policy import describe_agents

        agents = {a["id"]: a for a in describe_agents()}
        self.assertIn("workbench-builder", agents)
        allowed = agents["workbench-builder"].get("allow", [])
        for name in (
            "workbench.class_list",
            "workbench.class_create",
            "workbench.class_rename",
            "workbench.student_list",
            "workbench.student_add",
            "workbench.student_remove",
        ):
            self.assertIn(name, allowed, name)

    def test_other_agents_cannot_use_wb_class_tools(self):
        from app.guard.tool_policy import describe_agents

        agents = {a["id"]: a for a in describe_agents()}
        for agent_id in ("class-builder", "course-builder", "assignment-builder"):
            allowed = agents[agent_id].get("allow", [])
            self.assertNotIn("workbench.class_create", allowed, agent_id)


class WbClassResolutionTest(unittest.TestCase):
    """班级/学生都按 stateId 解析，不按自增主键。

    镜像表每次写入都会全量重建（先删后插），自增主键会变；只有 stateId 稳定。
    """

    CLASSES = [
        {"id": 41, "stateId": "calpha", "name": "高一(3)班", "room": "A-101", "studentCount": 2},
        {"id": 42, "stateId": "cbeta", "name": "高二(1)班", "room": "B-202", "studentCount": 0},
    ]

    STUDENTS = [
        {"id": 71, "stateId": "sli", "name": "李雷", "studentNo": "2026001"},
        {"id": 72, "stateId": "shan", "name": "韩梅梅", "studentNo": "2026002"},
    ]

    def test_class_resolves_to_state_id(self):
        from unittest.mock import patch

        from app.graph.main_agent import _resolve_workbench_class

        state = {"token": "t0k"}
        args = {"className": "高一(3)班"}
        with patch("app.graph.main_agent.call_tool", return_value=self.CLASSES) as calls:
            resolved = _resolve_workbench_class(state, args)

        self.assertEqual(resolved, "calpha")
        self.assertEqual(args["id"], "calpha")
        self.assertEqual(state["workbenchClassId"], "calpha")
        self.assertEqual(calls.call_args[0][0].name, "workbench.class_list")

    def test_class_not_found_says_so(self):
        from unittest.mock import patch

        from app.graph.main_agent import _resolve_workbench_class

        state = {"token": "t0k"}
        with patch("app.graph.main_agent.call_tool", return_value=self.CLASSES):
            resolved = _resolve_workbench_class(state, {"className": "高三(9)班"})

        self.assertIsNone(resolved)
        self.assertEqual(state["status"], "DONE")
        self.assertIn("高一(3)班", state["reply"])

    def test_student_resolves_to_state_id(self):
        from unittest.mock import patch

        from app.graph.main_agent import _resolve_workbench_student

        state = {"token": "t0k", "className": "高一(3)班"}
        with patch("app.graph.main_agent.call_tool", return_value=self.STUDENTS):
            resolved = _resolve_workbench_student(state, {"id": "calpha", "studentName": "韩梅梅"})

        self.assertEqual(resolved, "shan")
        self.assertEqual(state["studentName"], "韩梅梅")

    def test_prepare_action_fills_student_id(self):
        """R3 移除学生时，解析出来的 studentId 必须真的写进 args，否则会报「还缺 studentId」。"""
        from unittest.mock import patch

        from app.graph.main_agent import _prepare_action

        state = {"token": "t0k"}

        def fake_call(spec, args, token):
            if spec.name == "workbench.class_list":
                return self.CLASSES
            if spec.name == "workbench.student_list":
                return self.STUDENTS
            raise AssertionError(spec.name)

        with patch("app.graph.main_agent.call_tool", side_effect=fake_call):
            prepared = _prepare_action(state, "workbench.student_remove",
                                       {"className": "高一(3)班", "studentName": "李雷"})

        self.assertIsNotNone(prepared)
        self.assertEqual(prepared["id"], "calpha")
        self.assertEqual(prepared["studentId"], "sli")


class WbClassOverviewTest(unittest.TestCase):
    """教室全景（课表/值日/座位/成绩/作业/档案）的只读回复。"""

    def _reply(self, data, class_name="高一(3)班"):
        from app.graph.main_agent import _reply_workbench_overview

        state = {"className": class_name}
        action = {"args": {"className": class_name}}
        return _reply_workbench_overview(state, action, data)

    def test_empty_says_no_data(self):
        text = self._reply({"class": {"name": "高一(3)班", "studentCount": 0}})
        self.assertIn("还没有课表、值日、座位、成绩、作业、档案数据", text)

    def test_full_overview_mentions_every_domain(self):
        text = self._reply(
            {
                "class": {"name": "高一(3)班", "studentCount": 12},
                "timetable": [
                    {"day": 1, "dayLabel": "周一", "period": "第1节", "start": "08:00", "kind": "正课", "room": "A-101"}
                ],
                "duty": [{"day": 1, "dayLabel": "周一", "students": ["李雷", "韩梅梅"]}],
                "seats": [{"student": "李雷", "seat": "L0"}, {"student": "韩梅梅", "seat": ""}],
                "exams": [{"name": "期中", "full": 100, "count": 10, "avgRate": 82.5}],
                "homework": [{"title": "第一章练习", "done": 9, "miss": 1, "total": 12}],
                "archive": {"recordTotal": 5},
            }
        )
        for token in ("课表", "值日", "座位", "成绩", "作业", "档案", "12 人"):
            self.assertIn(token, text)
        self.assertIn("还没排：韩梅梅", text)
        self.assertIn("82.5%", text)

    def test_exam_without_scores_is_honest(self):
        text = self._reply(
            {
                "class": {"name": "高一(3)班", "studentCount": 3},
                "exams": [{"name": "月考", "full": 100, "count": 0, "avgRate": None}],
            }
        )
        self.assertIn("还没有录分", text)


if __name__ == "__main__":
    unittest.main()
