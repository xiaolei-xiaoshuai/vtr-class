"""配置即 Agent：工具白名单、角色、预算真的生效。"""
from __future__ import annotations

import base64
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app.graph.contracts import TaskBrief, TaskResult
from app.guard.tool_policy import (
    authorize_tool,
    describe_agents,
    max_tool_calls,
    roles_allowed,
    roles_from_token,
    tool_allowed,
    validate_configs,
)
from app.graph.sub_agent import dispatch, run_sub_agent
from app.tools.registry import ToolError

AGENT = "course-builder"


def _token(payload: dict) -> str:
    def part(data: dict) -> str:
        raw = json.dumps(data).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    return f"{part({'alg': 'none'})}.{part(payload)}.sig"


TEACHER = _token({"roles": ["TEACHER"]})
STUDENT = _token({"roles": ["STUDENT"]})
NO_ROLES = _token({"sub": "x@y.com"})


class ToolWhitelistTest(unittest.TestCase):
    def test_all_own_tools_allowed(self):
        for tool in ("course.list", "courseware.upload", "chapter.create", "school.structure"):
            ok, reason = tool_allowed(AGENT, tool)
            self.assertTrue(ok, f"{tool}: {reason}")

    def test_tool_outside_whitelist_denied(self):
        ok, reason = tool_allowed(AGENT, "user.delete")
        self.assertFalse(ok)
        self.assertIn("拒绝", reason)

    def test_unknown_agent_fails_closed(self):
        ok, reason = tool_allowed("no-such-agent", "course.list")
        self.assertFalse(ok)
        self.assertIn("未知子 Agent", reason)

    def test_authorize_tool_raises_non_retryable_403(self):
        with self.assertRaises(ToolError) as ctx:
            authorize_tool(AGENT, "user.delete", TEACHER)
        self.assertEqual(ctx.exception.code, 403)
        self.assertFalse(ctx.exception.retryable)


class RoleTest(unittest.TestCase):
    def test_roles_from_token(self):
        self.assertEqual(roles_from_token(TEACHER), ["TEACHER"])
        self.assertIsNone(roles_from_token("not-a-jwt"))
        self.assertIsNone(roles_from_token(NO_ROLES))

    def test_teacher_allowed(self):
        self.assertTrue(roles_allowed(AGENT, TEACHER)[0])

    def test_student_allowed(self):
        ok, _ = roles_allowed(AGENT, STUDENT)
        self.assertTrue(ok)

    def test_unknown_role_denied(self):
        # 一个不在白名单里的角色（比如 FROB）仍被拒
        import json, base64
        header = base64.urlsafe_b64encode(json.dumps({"alg": "none"}).encode()).decode().rstrip("=")
        payload = base64.urlsafe_b64encode(json.dumps({"sub": "x", "roles": ["FROB"]}).encode()).decode().rstrip("=")
        token = f"{header}.{payload}.sig"
        ok, reason = roles_allowed(AGENT, token)
        self.assertFalse(ok)
        self.assertIn("FROB", reason)

    def test_unreadable_roles_fall_through_to_vtr(self):
        self.assertTrue(roles_allowed(AGENT, NO_ROLES)[0])
        self.assertTrue(roles_allowed(AGENT, "broken")[0])


class BudgetTest(unittest.TestCase):
    def test_max_tool_calls_from_config(self):
        self.assertEqual(max_tool_calls(AGENT), 30)
        self.assertEqual(max_tool_calls("no-such-agent"), 1)

    def test_dispatch_stops_at_budget(self):
        briefs = [
            TaskBrief(task_id="t1", agent_id=AGENT, goal="a", inputs={"tool": "course.list"}),
            TaskBrief(task_id="t2", agent_id=AGENT, goal="b", inputs={"tool": "course.list"}),
        ]
        done = TaskResult(task_id="t1", status="DONE")
        with patch("app.graph.sub_agent.max_tool_calls", return_value=1), patch(
            "app.graph.sub_agent.run_sub_agent", return_value=done
        ) as runner:
            results = dispatch(briefs, token=TEACHER)

        self.assertEqual(len(results), 2)
        self.assertEqual(results[0].status, "DONE")
        self.assertEqual(results[1].status, "FAILED")
        self.assertIn("max_tool_calls", results[1].summary)
        self.assertEqual(runner.call_count, 1)

    def test_dispatch_keeps_brief_order(self):
        briefs = [
            TaskBrief(task_id=f"t{i}", agent_id=AGENT, goal=f"g{i}", inputs={"tool": "course.list"})
            for i in range(3)
        ]
        with patch(
            "app.graph.sub_agent.run_sub_agent",
            side_effect=lambda brief, *a, **k: TaskResult(task_id=brief.task_id, status="DONE"),
        ):
            results = dispatch(briefs, token=TEACHER)
        self.assertEqual([r.task_id for r in results], ["t0", "t1", "t2"])


class EarlyDenyTest(unittest.TestCase):
    def test_denied_tool_never_reaches_confirmation(self):
        brief = TaskBrief(
            task_id="t1",
            agent_id=AGENT,
            goal="删用户",
            inputs={"tool": "user.delete"},
            risk_ceiling="R3",
            needs_confirmation=True,
        )
        spec = SimpleNamespace(name="user.delete", risk="R3", description="删用户")
        with patch("app.graph.sub_agent.get_tool", return_value=spec), patch(
            "app.graph.sub_agent.tool_allowed", return_value=(False, "白名单没有 user.delete")
        ):
            result = run_sub_agent(brief, token=TEACHER)
        self.assertEqual(result.status, "FAILED")
        self.assertEqual(result.needs_confirmation, [])
        self.assertEqual(result.errors[0]["code"], 403)

    def test_role_denied_before_confirmation(self):
        brief = TaskBrief(
            task_id="t1",
            agent_id=AGENT,
            goal="建课",
            inputs={"tool": "course.create"},
            risk_ceiling="R2",
            needs_confirmation=True,
        )
        spec = SimpleNamespace(name="course.create", risk="R2", description="建课")
        with patch("app.graph.sub_agent.get_tool", return_value=spec), patch(
            "app.graph.sub_agent.tool_allowed", return_value=(True, "")
        ), patch("app.graph.sub_agent.roles_allowed", return_value=(False, "角色不符")):
            result = run_sub_agent(brief, token=STUDENT)
        self.assertEqual(result.status, "FAILED")
        self.assertEqual(result.needs_confirmation, [])


class ConfigValidationTest(unittest.TestCase):
    def test_all_declared_agents_have_config_and_allow_tools(self):
        report = validate_configs()
        self.assertTrue(report["ok"], report["issues"])
        self.assertGreaterEqual(report["agents"], 1)

    def test_describe_agents_exposes_effective_policy(self):
        items = {item["id"]: item for item in describe_agents()}
        self.assertIn(AGENT, items)
        agent = items[AGENT]
        self.assertTrue(agent["valid"], agent["issues"])
        self.assertIn("course.*", agent["allow"])
        self.assertIn("user.*", agent["deny"])
        self.assertEqual(agent["roles"], ["TEACHER", "STUDENT", "ADMIN", "SUPER_ADMIN"])


if __name__ == "__main__":
    unittest.main()
