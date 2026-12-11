"""模板草稿兜底：模型未配置时保存骨架草稿，不伪造生成内容。"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from app.graph.main_agent import _draft_content, _workbench_draft_fallback
from app.tools.registry import ToolError


def make_state():
    events = []
    return {
        "emit": events.append,
        "token": "t",
        "user_id": "u1",
        "session_id": "s1",
        "run_id": "r1",
        "courseName": "数据结构演示课",
        "events": events,
    }


class DraftContentTest(unittest.TestCase):
    def test_known_template_has_sections(self):
        label, content = _draft_content("workbench.lesson_plan", "数据结构演示课", "按课程生成教案")
        self.assertEqual(label, "备课教案")
        self.assertIn("未调用模型", content)
        self.assertIn("提示词：按课程生成教案", content)
        self.assertIn("二、教学目标", content)
        self.assertIn("（待补充）", content)

    def test_unknown_template_falls_back(self):
        label, content = _draft_content("workbench.unknown", "", "")
        self.assertEqual(label, "模板草稿")
        self.assertIn("待补充", content)


class DraftFallbackTest(unittest.TestCase):
    def test_non_workbench_returns_none(self):
        state = make_state()
        action = {"tool": "assignment.create", "args": {}}
        self.assertIsNone(_workbench_draft_fallback(state, action, ToolError("Kimi API 尚未配置", code=503)))

    def test_draft_tool_does_not_recurse(self):
        state = make_state()
        action = {"tool": "workbench.draft", "args": {}}
        self.assertIsNone(_workbench_draft_fallback(state, action, ToolError("Kimi API 尚未配置", code=503)))

    def test_other_error_returns_none(self):
        state = make_state()
        action = {"tool": "workbench.lesson_plan", "args": {}}
        self.assertIsNone(_workbench_draft_fallback(state, action, ToolError("网络超时", code=500)))

    def test_model_error_saves_draft(self):
        state = make_state()
        action = {
            "tool": "workbench.lesson_plan",
            "args": {"courseId": 10, "message": "按课程《数据结构演示课》生成一份教案"},
        }
        created = {"id": 99, "title": "教案草稿 · 数据结构演示课", "status": "PENDING_REVIEW", "content": "x"}
        with patch("app.graph.main_agent.call_tool", return_value=created) as call:
            result = _workbench_draft_fallback(state, action, ToolError("Kimi API 尚未配置", code=503))
        self.assertEqual(result, created)
        sent = call.call_args[0][1]
        self.assertEqual(sent["courseId"], 10)
        self.assertEqual(sent["taskType"], "WORKBENCH_TEMPLATE")
        self.assertEqual(sent["specId"], "lesson_plan")
        self.assertIn("未调用模型", sent["content"])
        self.assertTrue(state["draftFallback"])
        events = [e["event"] for e in state["events"]]
        self.assertIn("tool_start", events)

    def test_draft_call_failure_returns_none(self):
        state = make_state()
        action = {"tool": "workbench.summary", "args": {"courseId": 10}}
        with patch("app.graph.main_agent.call_tool", side_effect=ToolError("boom", code=500)):
            result = _workbench_draft_fallback(state, action, ToolError("Kimi API 尚未配置", code=503))
        self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main()
