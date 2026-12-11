"""对话附件：上传文件 → 建课件记录，两步一张确认卡。"""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app.graph.main_agent import (
    _expand_attachments,
    _prepare_action,
    _public_args,
    execute_node,
    plan_node,
)
from app.tools.registry import ToolError

FILES = [
    {
        "fileName": "第5章.pdf",
        "fileType": "application/pdf",
        "fileSize": 81,
        "filePath": "/tmp/agent/attachments/x.pdf",
    }
]


class ExpandTest(unittest.TestCase):
    def test_upload_then_create(self):
        steps = [{"tool": "courseware.create", "args": {"courseName": "操作系统原理", "title": "第5章.pdf"}}]
        out = _expand_attachments({"attachments": FILES}, steps)

        self.assertEqual([s["tool"] for s in out], ["courseware.upload", "courseware.create"])
        upload, create = out
        self.assertEqual(upload["args"]["filePath"], "/tmp/agent/attachments/x.pdf")
        self.assertEqual(upload["args"]["fileSize"], 81)
        self.assertEqual(create["args"]["courseName"], "操作系统原理")
        self.assertEqual(create["args"]["title"], "第5章.pdf")
        self.assertTrue(create["args"]["_defer_file"])
        self.assertNotIn("fileUrl", create["args"])

    def test_no_attachment_keeps_steps(self):
        steps = [{"tool": "course.list", "args": {}}]
        self.assertEqual(_expand_attachments({}, steps), steps)

    def test_public_args_hides_path_and_internals(self):
        args = _public_args({"fileName": "a.pdf", "filePath": "/secret/a.pdf", "_defer_file": True})
        self.assertEqual(args, {"fileName": "a.pdf"})


class AttachmentRouteTest(unittest.TestCase):
    """带附件的一句话：课程名不能认成文件名。"""

    def _route(self, text, names):
        from app.routing.router import route

        return route(text, names)

    def test_course_after_file(self):
        r = self._route("上传课件《第1章.pdf》到《数据结构演示课》", ["第1章.pdf"])
        self.assertEqual(r["tool"], "courseware.create")
        self.assertEqual(r["args"]["courseName"], "数据结构演示课")
        self.assertEqual(r["args"]["title"], "第1章.pdf")

    def test_course_before_file(self):
        r = self._route("在《数据结构演示课》下上传课件《第1章.pdf》", ["第1章.pdf"])
        self.assertEqual(r["args"]["courseName"], "数据结构演示课")

    def test_course_resources_not_courseware(self):
        """「课程资源」是 ai-resource 域，不能被附件规则当成课件。"""
        r = self._route(
            "把《第四次教研复盘.txt》上传到《数据结构演示课》的课程资源",
            ["第四次教研复盘.txt"],
        )
        self.assertEqual(r["tool"], "ai-resource.upload")
        self.assertEqual(r["args"]["courseName"], "数据结构演示课")

    def test_missing_course_asks_back(self):
        r = self._route("上传课件", ["第1章.pdf"])
        self.assertEqual(r["kind"], "clarify")
        self.assertIn("哪门课", r["reply"])


class PlanTest(unittest.TestCase):
    def test_plan_has_two_actions_and_no_missing_file_url(self):
        state = {
            "attachments": FILES,
            "route": {
                "kind": "action",
                "tool": "courseware.create",
                "args": {"courseName": "操作系统原理", "title": "第5章.pdf"},
            },
            "token": "t",
            "emit": lambda event: None,
        }
        def fake_prepare(state, tool, args, will_create=frozenset()):
            prepared = dict(args)
            if prepared.get("courseName"):
                prepared["courseId"] = 11
            return prepared

        with patch("app.graph.main_agent._prepare_action", side_effect=fake_prepare):
            out = plan_node(state)

        self.assertEqual(out["status"], "PLANNED")
        self.assertEqual([a["tool"] for a in out["actions"]], ["courseware.upload", "courseware.create"])


class PrepareTest(unittest.TestCase):
    def test_defer_file_survives_normalize(self):
        # 附件场景：create 不带 fileUrl，但带 _defer_file，normalize_args 不能把内部标记吃掉
        out = _prepare_action(
            {"message": "", "token": "t"},
            "courseware.create",
            {
                "courseId": 11,
                "title": "第5章.pdf",
                "fileName": "第5章.pdf",
                "fileType": "application/pdf",
                "fileSize": 81,
                "_defer_file": True,
            },
        )
        self.assertIsNotNone(out)
        self.assertFalse(out.get("_defer_file") is False)
        self.assertTrue(out["_defer_file"])
        self.assertEqual(out["courseId"], 11)

    def test_create_without_file_is_rejected(self):
        state = {"message": "", "token": "t"}
        out = _prepare_action(state, "courseware.create", {"courseId": 11, "title": "x", "fileName": "x.pdf"})
        self.assertIsNone(out)
        self.assertIn("真实文件", state["reply"])


class ExecuteTest(unittest.TestCase):
    def _state(self, actions):
        return {
            "mode": "run",
            "actions": actions,
            "action": actions[0],
            "token": "t",
            "session_id": "s1",
            "courseName": "操作系统原理",
            "emit": lambda event: None,
        }

    def test_upload_result_feeds_create(self):
        events: list[dict] = []
        actions = [
            {"tool": "courseware.upload", "args": FILES[0], "risk": "R2"},
            {
                "tool": "courseware.create",
                "args": {
                    "courseId": 11,
                    "title": "第5章.pdf",
                    "fileName": "第5章.pdf",
                    "fileType": "application/pdf",
                    "fileSize": 81,
                    "_defer_file": True,
                },
                "risk": "R2",
            },
        ]
        calls: list[tuple[str, dict]] = []

        def fake_call(spec, args, token):
            calls.append((spec.name, dict(args)))
            if spec.name == "courseware.upload":
                return "/uploads/courseware/x.pdf"
            return 99

        specs = {
            "courseware.upload": SimpleNamespace(name="courseware.upload", description="上传", risk="R2", agent="course-builder"),
            "courseware.create": SimpleNamespace(name="courseware.create", description="建档", risk="R2", agent="course-builder"),
        }
        with patch("app.graph.main_agent.get_tool", side_effect=lambda name: specs[name]), patch(
            "app.graph.sub_agent.call_tool", side_effect=fake_call
        ), patch("app.graph.main_agent._verify_courseware", return_value={"verified": True}):
            state = self._state(actions)
            state["emit"] = events.append
            out = execute_node(state)

        self.assertEqual([name for name, _ in calls], ["courseware.upload", "courseware.create"])
        starts = [e for e in events if e.get("event") == "tool_start"]
        self.assertTrue(starts)
        for event in starts:
            self.assertNotIn("filePath", event["args"])
            self.assertNotIn("fileContent", event["args"])
        self.assertEqual(calls[1][1]["fileUrl"], "/uploads/courseware/x.pdf")
        self.assertNotIn("_defer_file", calls[1][1])
        self.assertEqual(len(out["results"]), 2)
        self.assertNotIn("status", out)  # execute 本身不改状态，respond 负责收尾

    def test_upload_failure_skips_create(self):
        actions = [
            {"tool": "courseware.upload", "args": FILES[0], "risk": "R2"},
            {
                "tool": "courseware.create",
                "args": {"courseId": 11, "title": "x", "_defer_file": True},
                "risk": "R2",
            },
        ]
        calls: list[str] = []

        def fake_call(spec, args, token):
            calls.append(spec.name)
            raise ToolError("文件内容无效", code=400)

        specs = {
            "courseware.upload": SimpleNamespace(name="courseware.upload", description="上传", risk="R2", agent="course-builder"),
            "courseware.create": SimpleNamespace(name="courseware.create", description="建档", risk="R2", agent="course-builder"),
        }
        with patch("app.graph.main_agent.get_tool", side_effect=lambda name: specs[name]), patch(
            "app.graph.sub_agent.call_tool", side_effect=fake_call
        ):
            out = execute_node(self._state(actions))

        self.assertEqual(calls, ["courseware.upload"])
        self.assertEqual(out["status"], "FAILED")
        self.assertEqual(out["results"], [])


if __name__ == "__main__":
    unittest.main()
