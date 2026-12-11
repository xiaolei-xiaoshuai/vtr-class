"""P1-2 教研成果：按任务查成果 / 评审（后端没有全局成果列表）。

只测 yaml 形状、路由、执行层参数和回复；不依赖 VTR 服务。
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

TASK = "集体备课"
TASKS = [{"id": 5, "title": TASK, "courseId": 10}]


class ResearchSubmissionsToolsTest(unittest.TestCase):
    def setUp(self):
        from app.tools.registry import load_tools

        self.tools = load_tools()

    def test_submissions_points_at_task_endpoint(self):
        spec = self.tools["research.submissions"]
        self.assertEqual(spec.method, "GET")
        self.assertEqual(spec.path, "/api/research-tasks/{id}/submissions")
        self.assertIn("id", spec.required)

    def test_review_points_at_task_endpoint(self):
        spec = self.tools["research.review_result"]
        self.assertEqual(spec.method, "POST")
        self.assertEqual(
            spec.path, "/api/research-tasks/{id}/submissions/{contributionId}/review"
        )
        self.assertIn("contributionId", spec.required)
        self.assertIn("approved", spec.body)
        self.assertNotIn("decision", spec.body)

    def test_fake_global_tools_removed(self):
        for name in ("research.results", "research.review_list", "research.result_detail"):
            self.assertNotIn(name, self.tools, name)


class ResearchSubmissionsRoutingTest(unittest.TestCase):
    def _route(self, text):
        from app.routing.router import route

        return route(text)

    def test_by_task(self):
        result = self._route(f"看看教研任务《{TASK}》的成果")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "research.submissions")
        self.assertEqual(result["args"]["taskTitle"], TASK)

    def test_missing_task_asks_back(self):
        result = self._route("看看教研成果列表")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("哪个教研任务", result["reply"])

    def test_review_approve(self):
        result = self._route(f"通过教研任务《{TASK}》的成果 12")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "research.review_result")
        self.assertEqual(result["args"]["contributionId"], "12")
        self.assertTrue(result["args"]["approved"])

    def test_review_return_with_comment(self):
        result = self._route(f"退回教研任务《{TASK}》的成果 12：内容不够具体")
        self.assertEqual(result["tool"], "research.review_result")
        self.assertFalse(result["args"]["approved"])
        self.assertEqual(result["args"]["comment"], "内容不够具体")

    def test_review_missing_contribution_asks_back(self):
        result = self._route(f"通过教研任务《{TASK}》的成果")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("成果编号", result["reply"])

    def test_review_missing_task_asks_back(self):
        result = self._route("通过这个成果")
        self.assertEqual(result["kind"], "clarify")

    def test_task_list_still_routes_to_research_list(self):
        result = self._route("查看教研任务列表")
        self.assertEqual(result["tool"], "research.list")


class ResearchSubmissionsPrepareTest(unittest.TestCase):
    def _state(self):
        return {"token": "t0k", "session_id": "s1", "results": []}

    def test_submissions_resolves_task_id(self):
        import app.graph.main_agent as ma

        state = self._state()
        with patch("app.graph.main_agent._fetch_research_tasks", return_value=TASKS), patch(
            "app.graph.main_agent.call_tool", return_value=[{"id": 10, "courseName": "数据结构"}]
        ):
            args = ma._prepare_action(state, "research.submissions", {"taskTitle": TASK})
        self.assertIsNotNone(args, state.get("reply"))
        self.assertEqual(args["id"], 5)
        self.assertIsInstance(args["id"], int)
        self.assertEqual(state["taskTitle"], TASK)

    def test_review_resolves_ids_and_bool(self):
        import app.graph.main_agent as ma

        state = self._state()
        with patch("app.graph.main_agent._fetch_research_tasks", return_value=TASKS), patch(
            "app.graph.main_agent.call_tool", return_value=[{"id": 10, "courseName": "数据结构"}]
        ):
            args = ma._prepare_action(
                state,
                "research.review_result",
                {"taskTitle": TASK, "contributionId": "12", "approved": False},
            )
        self.assertIsNotNone(args, state.get("reply"))
        self.assertEqual(args["id"], 5)
        self.assertEqual(args["contributionId"], 12)
        self.assertIsInstance(args["contributionId"], int)
        self.assertIs(args["approved"], False)

    def test_unknown_task_blocks(self):
        import app.graph.main_agent as ma

        state = self._state()
        with patch("app.graph.main_agent._fetch_research_tasks", return_value=TASKS), patch(
            "app.graph.main_agent.call_tool", return_value=[{"id": 10, "courseName": "数据结构"}]
        ):
            args = ma._prepare_action(state, "research.submissions", {"taskTitle": "不存在"})
        self.assertIsNone(args)
        self.assertEqual(state["status"], "DONE")
        self.assertIn("没有找到", state["reply"])


class ResearchSubmissionsReplyTest(unittest.TestCase):
    def _reply(self, tool, data, args, **extra):
        from app.graph.main_agent import _compose_reply

        state = {
            "action": {"tool": tool, "args": args},
            "result": data,
            "results": [],
            **extra,
        }
        return _compose_reply(state)

    def test_list_reply(self):
        data = [
            {"id": 12, "contributorId": 3, "content": "已上传课件", "status": "SUBMITTED"},
            {"id": 13, "contributorId": 4, "content": "还在整理", "status": "CLAIMED"},
        ]
        text = self._reply(
            "research.submissions", data, {"id": 5, "taskTitle": TASK}, taskTitle=TASK
        )
        self.assertIn("2 条成果记录", text)
        self.assertIn("#12", text)
        self.assertIn("待评审", text)
        self.assertIn("已认领未提交", text)

    def test_empty_reply(self):
        text = self._reply(
            "research.submissions", [], {"id": 5, "taskTitle": TASK}, taskTitle=TASK
        )
        self.assertIn("还没有成果记录", text)

    def test_review_reply(self):
        text = self._reply(
            "research.review_result",
            None,
            {"id": 5, "contributionId": 12, "approved": True, "taskTitle": TASK},
            taskTitle=TASK,
        )
        self.assertIn("已通过", text)
        self.assertIn("#12", text)

    def test_return_reply(self):
        text = self._reply(
            "research.review_result",
            None,
            {"id": 5, "contributionId": 12, "approved": False, "taskTitle": TASK},
            taskTitle=TASK,
        )
        self.assertIn("已退回", text)


if __name__ == "__main__":
    unittest.main()
