"""教研任务写操作（research.create / claim / submit / archive）与只读列表的测试。

覆盖：yaml 工具声明 / 路由（创建、认领、提交、归档、只读列表、跨域不被抢）/
任务名 → id 解析 / 参数归一化 / 回复文案 / R3 双确认 / 核对入口 / 写后回读。
不依赖 VTR 服务与真实模型：所有接口调用都用 mock 顶掉。
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

COURSE = "数据结构演示课"

TASKS = [
    {"id": 1, "title": "集体备课", "type": "RESEARCH", "status": "PUBLISHED", "courseId": 10},
    {"id": 2, "title": "公开课磨课", "type": "WORKSHOP", "status": "PUBLISHED", "courseId": 10},
    {"id": 3, "title": "集体备课", "type": "LECTURE", "status": "PUBLISHED", "courseId": 11},
]

COURSES = [
    {"id": 10, "courseName": "数据结构演示课"},
    {"id": 11, "courseName": "操作系统原理"},
]


class ResearchToolsTest(unittest.TestCase):
    def setUp(self):
        from app.tools.registry import load_tools

        self.tools = load_tools()

    def test_write_tools_loaded(self):
        for name in ("research.create", "research.claim", "research.submit", "research.archive", "research.list"):
            self.assertIn(name, self.tools, name)

    def test_create_is_r2(self):
        spec = self.tools["research.create"]
        self.assertEqual(spec.risk, "R2")
        self.assertEqual(spec.method, "POST")
        self.assertEqual(spec.path, "/api/research-tasks")
        self.assertIn("courseId", spec.body)
        self.assertIn("title", spec.body)
        self.assertIn("type", spec.body)

    def test_claim_and_submit_are_r2(self):
        for name, path in (
            ("research.claim", "/api/research-tasks/{id}/claim"),
            ("research.submit", "/api/research-tasks/{id}/submissions"),
        ):
            spec = self.tools[name]
            self.assertEqual(spec.risk, "R2", name)
            self.assertEqual(spec.path, path, name)

    def test_archive_is_r3(self):
        spec = self.tools["research.archive"]
        self.assertEqual(spec.risk, "R3")
        self.assertEqual(spec.path, "/api/research-tasks/{id}/archive")

    def test_list_is_read_only(self):
        spec = self.tools["research.list"]
        self.assertEqual(spec.risk, "R0")
        self.assertEqual(spec.method, "GET")

    def test_agent_allowlist_covers_tools(self):
        from app.guard.tool_policy import tool_allowed

        for name in ("research.create", "research.claim", "research.submit", "research.archive", "research.list"):
            ok, reason = tool_allowed("research-builder", name)
            self.assertTrue(ok, f"{name}: {reason}")


class ResearchRoutingTest(unittest.TestCase):
    def _route(self, text: str) -> dict:
        from app.routing.router import route

        return route(text)

    def test_create_with_all_fields(self):
        result = self._route(
            f"在《{COURSE}》下创建教研任务《集体备课》，类型 RESEARCH，描述是 集体备下周的课"
        )
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "research.create")
        self.assertEqual(result["args"]["courseName"], COURSE)
        self.assertEqual(result["args"]["title"], "集体备课")
        self.assertEqual(result["args"]["type"], "RESEARCH")
        self.assertEqual(result["args"]["description"], "集体备下周的课")

    def test_create_without_type_asks_back(self):
        result = self._route(f"在《{COURSE}》下创建教研任务《集体备课》，描述是 集体备下周的课")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("任务类型", result["reply"])

    def test_create_without_description_asks_back(self):
        result = self._route(f"在《{COURSE}》下创建教研任务《集体备课》，类型 RESEARCH")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("任务描述", result["reply"])

    def test_create_without_course_asks_back(self):
        result = self._route("创建教研任务《集体备课》，类型 RESEARCH")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("课程名", result["reply"])

    def test_claim(self):
        result = self._route("认领教研任务《集体备课》")
        self.assertEqual(result["tool"], "research.claim")
        self.assertEqual(result["args"]["taskTitle"], "集体备课")

    def test_submit_with_content(self):
        result = self._route("给教研任务《集体备课》提交成果：我上传了备课课件")
        self.assertEqual(result["tool"], "research.submit")
        self.assertEqual(result["args"]["taskTitle"], "集体备课")
        self.assertEqual(result["args"]["content"], "我上传了备课课件")

    def test_submit_without_content_asks_back(self):
        result = self._route("给教研任务《集体备课》提交成果")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("成果内容", result["reply"])

    def test_archive(self):
        result = self._route("归档教研任务《集体备课》")
        self.assertEqual(result["tool"], "research.archive")
        self.assertEqual(result["args"]["taskTitle"], "集体备课")

    def test_archive_without_title_asks_back(self):
        result = self._route("归档教研任务")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("任务标题", result["reply"])

    def test_list_read_only(self):
        for text in (f"《{COURSE}》有哪些教研任务", "教研任务列表"):
            result = self._route(text)
            self.assertEqual(result["tool"], "research.list", text)

    def test_title_not_treated_as_course(self):
        """「认领教研任务《集体备课》」没有课程名，任务名不能被当成课程名。"""
        result = self._route("认领教研任务《集体备课》")
        self.assertNotIn("courseName", result["args"])

    def test_activity_not_hijacked(self):
        result = self._route("创建教研活动《秋季公开课研讨》")
        self.assertEqual(result["tool"], "activity.create")
        self.assertNotIn("courseName", result["args"])

    def test_activity_read_not_hijacked(self):
        result = self._route(f"《{COURSE}》有哪些教研活动")
        self.assertEqual(result["tool"], "activity.list")

    def test_workbench_template_not_hijacked(self):
        """「教研任务」不能被「备课教案」模板抢走。"""
        result = self._route(f"在《{COURSE}》下创建教研任务《集体备课》，类型 RESEARCH，描述是 集体备下周的课")
        self.assertEqual(result["tool"], "research.create")
        self.assertNotEqual(result.get("tool"), "workbench.lesson_plan")

    def test_class_write_not_hijacked(self):
        result = self._route(f"在《{COURSE}》下建一个《1 班》")
        self.assertEqual(result["tool"], "class.create")

    def test_lesson_plan_template_still_works(self):
        result = self._route(f"帮我写《{COURSE}》的教案")
        self.assertEqual(result["tool"], "workbench.lesson_plan")


class ResearchResolveTest(unittest.TestCase):
    def _state(self):
        return {"token": "t0k", "session_id": "s1"}

    def test_exact_title_resolves(self):
        from app.graph.main_agent import _resolve_research_task_id

        state = self._state()
        args = {"courseId": 10, "taskTitle": "公开课磨课"}
        with patch("app.graph.main_agent.call_tool", return_value=TASKS):
            task_id = _resolve_research_task_id(state, args)
        self.assertEqual(task_id, 2)

    def test_unknown_title_blocks(self):
        from app.graph.main_agent import _resolve_research_task_id

        state = self._state()
        args = {"courseId": 10, "taskTitle": "不存在的任务"}
        with patch("app.graph.main_agent.call_tool", return_value=TASKS):
            task_id = _resolve_research_task_id(state, args)
        self.assertIsNone(task_id)
        self.assertEqual(state["status"], "DONE")
        self.assertIn("没有找到", state["reply"])

    def test_ambiguous_title_blocks(self):
        from app.graph.main_agent import _resolve_research_task_id

        state = self._state()
        args = {"taskTitle": "集体备课"}
        with patch("app.graph.main_agent.call_tool") as call:
            def fake(spec, a, token):
                name = getattr(spec, "name", "")
                if name == "course.list":
                    return COURSES
                cid = (a or {}).get("courseId")
                if cid is None:
                    return TASKS
                return [t for t in TASKS if str(t.get("courseId")) == str(cid)]

            call.side_effect = fake
            task_id = _resolve_research_task_id(state, args)
        self.assertIsNone(task_id)
        self.assertIn("2 个教研任务", state["reply"])

    def test_tool_error_blocks(self):
        from app.graph.main_agent import _resolve_research_task_id
        from app.tools.registry import ToolError

        state = self._state()
        args = {"courseId": 10, "taskTitle": "集体备课"}
        with patch("app.graph.main_agent.call_tool", side_effect=ToolError("boom", code=500)):
            task_id = _resolve_research_task_id(state, args)
        self.assertIsNone(task_id)
        self.assertIn("没法读取", state["reply"])


class ResearchArgsTest(unittest.TestCase):
    def test_title_satisfies_required_id(self):
        from app.tools.registry import get_tool, missing_required

        spec = get_tool("research.claim")
        self.assertEqual(missing_required(spec, {"taskTitle": "集体备课"}), [])

    def test_course_name_satisfies_required_course_id(self):
        from app.tools.registry import get_tool, missing_required

        spec = get_tool("research.create")
        self.assertEqual(
            missing_required(
                spec,
                {"courseName": COURSE, "title": "集体备课", "description": "集体备下周的课", "type": "RESEARCH"},
            ),
            [],
        )

    def test_normalize_keeps_task_title(self):
        from app.tools.registry import get_tool, normalize_args

        spec = get_tool("research.submit")
        args = normalize_args(spec, {"taskTitle": "集体备课", "content": "成果"})
        self.assertEqual(args["taskTitle"], "集体备课")
        self.assertEqual(args["content"], "成果")

    def test_list_resolves_course_name(self):
        """research.list 的 courseId 是后端必填：给了课程名要先解析成 id。"""
        from app.graph.main_agent import _prepare_action

        state = {"token": "", "session_id": "s-list"}
        with patch("app.graph.main_agent.call_tool", return_value=COURSES):
            args = _prepare_action(state, "research.list", {"courseName": COURSE})
        self.assertEqual(args["courseId"], 10)
        self.assertEqual(args["courseName"], COURSE)

    def test_list_falls_back_to_last_course(self):
        """只说「教研任务列表」时，接本会话 / 记忆里最近一门课，不去扫全部课程组。"""
        from app.graph.main_agent import _prepare_action

        state = {"token": "", "session_id": "s-memo", "user_id": "u1"}
        with patch("app.graph.main_agent.call_tool", return_value=COURSES), patch(
            "app.graph.main_agent.store.get_session_course", return_value=None
        ), patch("app.graph.main_agent.store.get_user_memory", return_value=COURSE):
            args = _prepare_action(state, "research.list", {})
        self.assertEqual(args["courseId"], 10)
        self.assertEqual(args["courseName"], COURSE)

    def test_list_without_course_asks_back(self):
        """既没点名也没有记忆时反问，不拿全部课程组去猜。"""
        from app.graph.main_agent import _prepare_action

        state = {"token": "", "session_id": "s-none", "user_id": "u2"}
        with patch("app.graph.main_agent.store.get_session_course", return_value=None), patch(
            "app.graph.main_agent.store.get_user_memory", return_value=None
        ):
            prepared = _prepare_action(state, "research.list", {})
        self.assertIsNone(prepared)
        self.assertEqual(state["status"], "DONE")
        self.assertIn("课程组", state["reply"])

    def test_non_research_tool_untouched(self):
        from app.tools.registry import _map_research_aliases, get_tool

        spec = get_tool("class.create")
        args = {"taskTitle": "集体备课"}
        _map_research_aliases(spec, args)
        self.assertEqual(args["taskTitle"], "集体备课")


class ResearchReplyTest(unittest.TestCase):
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
            "research.create",
            {"id": 1, "title": "集体备课", "verified": True},
            {"courseName": COURSE, "title": "集体备课", "type": "RESEARCH", "courseId": 10},
            courseName=COURSE,
            taskTitle="集体备课",
        )
        self.assertIn("创建教研任务《集体备课》", text)
        self.assertIn("RESEARCH", text)
        self.assertIn("/research-tasks", text)

    def test_claim_reply(self):
        text = self._reply(
            "research.claim",
            {"verified": True},
            {"taskTitle": "集体备课", "id": 1},
            taskTitle="集体备课",
        )
        self.assertIn("已认领教研任务《集体备课》", text)

    def test_submit_reply(self):
        text = self._reply(
            "research.submit",
            {"verified": True},
            {"taskTitle": "集体备课", "content": "成果", "id": 1},
            taskTitle="集体备课",
        )
        self.assertIn("已给教研任务《集体备课》提交成果", text)

    def test_archive_reply(self):
        text = self._reply(
            "research.archive",
            {"verified": True},
            {"taskTitle": "集体备课", "id": 1},
            taskTitle="集体备课",
        )
        self.assertIn("已归档教研任务《集体备课》", text)
        self.assertIn("ARCHIVED", text)

    def test_verify_failure_is_honest(self):
        text = self._reply(
            "research.create",
            {"id": 1, "title": "集体备课", "verified": False},
            {"courseName": COURSE, "title": "集体备课", "type": "RESEARCH", "courseId": 10},
            courseName=COURSE,
            taskTitle="集体备课",
        )
        self.assertIn("回读时没对上", text)


class ResearchListReplyTest(unittest.TestCase):
    def test_list_reply(self):
        from app.graph.main_agent import _compose_reply

        text = _compose_reply(
            {
                "action": {"tool": "research.list", "args": {}},
                "result": [
                    {"id": 1, "title": "集体备课", "type": "RESEARCH", "status": "PUBLISHED", "dueAt": "2026-12-20T23:59:00"}
                ],
                "results": [],
            }
        )
        self.assertIn("集体备课", text)
        self.assertIn("RESEARCH", text)
        self.assertIn("2026-12-20 23:59", text)

    def test_list_reply_empty(self):
        from app.graph.main_agent import _compose_reply

        text = _compose_reply(
            {"action": {"tool": "research.list", "args": {}}, "result": [], "results": []}
        )
        self.assertIn("还没有教研任务", text)


class ResearchLinksTest(unittest.TestCase):
    def test_link_points_to_research_tasks(self):
        from app.links import target_for

        label, path = target_for("research.create", {"title": "集体备课", "courseId": 10}, None)
        self.assertIn("集体备课", label)
        self.assertEqual(path, "/research-tasks?courseId=10")

    def test_link_without_course_falls_back(self):
        from app.links import target_for

        target = target_for("research.archive", {"taskTitle": "集体备课"}, None)
        self.assertIsNotNone(target)
        self.assertEqual(target[1], "/research-tasks")


class ResearchVerifyTest(unittest.TestCase):
    def test_verify_found_by_id(self):
        from app.graph.main_agent import _verify_research_task

        state = {"token": "t", "results": []}
        with patch("app.graph.main_agent.call_tool", return_value=TASKS):
            payload = _verify_research_task(state, 1, course_id=10)
        self.assertTrue(payload["verified"])
        self.assertEqual(payload["title"], "集体备课")

    def test_verify_title_mismatch(self):
        from app.graph.main_agent import _verify_research_task

        state = {"token": "t", "results": []}
        with patch("app.graph.main_agent.call_tool", return_value=TASKS):
            payload = _verify_research_task(state, 2, course_id=10, expect_title="集体备课")
        self.assertFalse(payload["verified"])


if __name__ == "__main__":
    unittest.main()
