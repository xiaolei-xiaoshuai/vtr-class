"""P7：统一执行网关、scopes、token 预算、任务记录、超时。"""
from __future__ import annotations

import base64
import json
import time
import unittest
from unittest.mock import patch

from app.graph.contracts import TaskBrief, TaskResult
from app.graph.dag import DagNode, run_dag
from app.guard.tool_policy import max_iterations, max_tokens, scopes_allowed
from app.memory import store
from app.tools.registry import get_tool, normalize_args

UNKNOWN_AGENT = "course-builder"


def _token(payload: dict) -> str:
    def part(data: dict) -> str:
        raw = json.dumps(data).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    return f"{part({'alg': 'none'})}.{part(payload)}.sig"


TEACHER = _token({"roles": ["TEACHER"]})


class WriteThroughSubAgentTest(unittest.TestCase):
    def setUp(self):
        self.run_id = f"run_p7_write_{time.time_ns()}"

    def test_confirmed_write_runs_and_records_task(self):
        from app.graph import main_agent

        state = {
            "run_id": self.run_id,
            "session_id": "s",
            "token": TEACHER,
        }
        spec = get_tool("course.create")
        with patch("app.graph.sub_agent.call_tool", return_value=123) as call:
            data = main_agent._execute_write_action(
                state,
                {"tool": "course.create", "args": {"courseName": "P7 演示课"}},
                spec,
                {"courseName": "P7 演示课"},
                1,
                1,
            )

        self.assertEqual(data, 123)
        self.assertEqual(call.call_count, 1)
        tasks = store.tasks_for_run(self.run_id)
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["agentId"], UNKNOWN_AGENT)
        self.assertEqual(tasks[0]["tool"], "course.create")
        self.assertEqual(tasks[0]["status"], "DONE")
        self.assertGreater(tasks[0]["totalTokens"], 0)
        self.assertEqual(tasks[0]["method"], "estimate:char")

    def test_unconfirmed_write_does_not_call_vtr(self):
        from app.graph.sub_agent import run_sub_agent

        task_id = f"t-unconfirmed-{time.time_ns()}"
        brief = TaskBrief(
            task_id=task_id,
            agent_id=UNKNOWN_AGENT,
            goal="建课",
            inputs={"tool": "course.create", "courseName": "不该写入"},
            risk_ceiling="R2",
            needs_confirmation=True,
            run_id=self.run_id,
        )
        with patch("app.graph.sub_agent.call_tool") as call:
            result = run_sub_agent(brief, token=TEACHER)
        self.assertEqual(result.status, "NEEDS_CONFIRM")
        call.assert_not_called()
        self.assertEqual(store.tasks_for_run(self.run_id)[0]["status"], "NEEDS_CONFIRM")


class ScopeTest(unittest.TestCase):
    def test_scope_mismatch_is_denied(self):
        from app.graph.sub_agent import run_sub_agent

        token = _token({"roles": ["TEACHER"], "scopes": ["class:read"]})
        brief = TaskBrief(
            task_id="t-scope-deny",
            agent_id=UNKNOWN_AGENT,
            goal="建课",
            inputs={"tool": "course.create", "courseName": "X"},
            risk_ceiling="R2",
            needs_confirmation=True,
            confirmed=True,
        )
        ok, reason = scopes_allowed(UNKNOWN_AGENT, token)
        self.assertFalse(ok)
        self.assertIn("scope", reason)
        with patch("app.graph.sub_agent.call_tool") as call:
            result = run_sub_agent(brief, token=token)
        self.assertEqual(result.status, "FAILED")
        self.assertEqual(result.errors[0]["code"], 403)
        call.assert_not_called()

    def test_matching_scope_allowed(self):
        token = _token({"roles": ["TEACHER"], "scopes": ["course:write"]})
        ok, _ = scopes_allowed(UNKNOWN_AGENT, token)
        self.assertTrue(ok)

    def test_missing_scopes_claim_falls_through_to_vtr(self):
        ok, _ = scopes_allowed(UNKNOWN_AGENT, TEACHER)
        self.assertTrue(ok)


class BudgetTest(unittest.TestCase):
    def test_tokens_over_budget_are_rejected(self):
        from app.graph.sub_agent import run_sub_agent

        run_id = f"run_p7_budget_{time.time_ns()}"
        seed_id = f"seed-{time.time_ns()}"
        store.record_sub_agent_task(
            task_id=seed_id,
            run_id=run_id,
            session_id="s",
            agent_id=UNKNOWN_AGENT,
            tool="course.list",
            goal="seed",
            status="DONE",
            risk="R0",
            prompt_tokens=40,
            completion_tokens=60,
            total_tokens=100,
            method="estimate:char",
            ms=1,
        )
        brief = TaskBrief(
            task_id=f"t-over-budget-{time.time_ns()}",
            agent_id=UNKNOWN_AGENT,
            goal="读课程",
            inputs={"tool": "course.list"},
            risk_ceiling="R0",
            needs_confirmation=False,
            run_id=run_id,
        )
        with patch("app.graph.sub_agent.max_tokens", return_value=50), patch(
            "app.graph.sub_agent.call_tool"
        ) as call:
            result = run_sub_agent(brief, token=TEACHER)
        self.assertEqual(result.status, "FAILED")
        self.assertEqual(result.errors[0]["code"], 429)
        call.assert_not_called()

    def test_config_budget_values(self):
        self.assertEqual(max_tokens(UNKNOWN_AGENT), 80000)
        self.assertEqual(max_iterations(UNKNOWN_AGENT), 6)


class DagRunnerTest(unittest.TestCase):
    def test_dag_nodes_go_through_runner(self):
        seen: list[TaskBrief] = []

        def runner(brief: TaskBrief) -> TaskResult:
            seen.append(brief)
            return TaskResult(
                task_id=brief.task_id,
                status="DONE",
                summary="ok",
                data={"tool": "course.list", "result": [{"id": 1}, {"id": 2}]},
            )

        nodes = [
            DagNode(id="a", goal="读课程", tool="course.list"),
            DagNode(id="sum", goal="汇总", kind="compose", deps=["a"]),
        ]
        out = run_dag(
            nodes,
            TEACHER,
            runner=runner,
            run_id="run_p7_dag",
            session_id="s",
            max_parallel=2,
        )
        self.assertTrue(out.ok)
        self.assertEqual([b.task_id for b in seen], ["dag:run_p7_dag:a"])
        self.assertEqual(seen[0].run_id, "run_p7_dag")
        self.assertEqual(seen[0].agent_id, UNKNOWN_AGENT)
        self.assertEqual(len(out.artifacts["a"]["data"]), 2)

    def test_dag_blocks_downstream_when_runner_fails(self):
        def runner(brief: TaskBrief) -> TaskResult:
            return TaskResult(
                task_id=brief.task_id,
                status="FAILED",
                summary="读失败",
                errors=[{"message": "读失败", "retryable": False}],
            )

        nodes = [
            DagNode(id="a", goal="读课程", tool="course.list"),
            DagNode(id="b", goal="读章节", tool="chapter.list", deps=["a"]),
        ]
        out = run_dag(nodes, TEACHER, runner=runner, run_id="run_p7_dag_fail")
        self.assertFalse(out.ok)
        self.assertIn("b", out.blocked)


class TimeoutTest(unittest.TestCase):
    def test_slow_task_is_marked_timeout(self):
        from app.graph.sub_agent import dispatch

        def slow(brief: TaskBrief, inputs=None, token="", on_event=None) -> TaskResult:
            time.sleep(0.3)
            return TaskResult(task_id=brief.task_id, status="DONE")

        briefs = [
            TaskBrief(
                task_id=f"slow-{index}",
                agent_id=UNKNOWN_AGENT,
                goal="慢查询",
                inputs={"tool": "course.list"},
                needs_confirmation=False,
                risk_ceiling="R0",
                run_id=f"run_p7_timeout_{time.time_ns()}",
            )
            for index in range(2)
        ]
        with patch("app.graph.sub_agent.run_sub_agent", side_effect=slow), patch(
            "app.graph.sub_agent.timeout_ms", return_value=50
        ):
            results = dispatch(briefs, token=TEACHER)
        self.assertEqual([r.status for r in results], ["TIMEOUT", "TIMEOUT"])
        self.assertIn("停止等待", results[0].summary)


class ReadBatchTest(unittest.TestCase):
    def test_multi_read_batch_does_not_raise(self):
        from app.graph import main_agent
        from app.graph.sub_agent import dispatch as real_dispatch

        actions = [
            {"tool": "course.list", "args": {}, "risk": "R0"},
            {"tool": "class.list", "args": {}, "risk": "R0"},
        ]
        state = {
            "run_id": f"run_p7_read_{time.time_ns()}",
            "session_id": "s",
            "token": TEACHER,
            "actions": actions,
        }

        def fake_dispatch(briefs, token, on_event=None):
            return [
                TaskResult(
                    task_id=b.task_id,
                    status="DONE",
                    data={"tool": b.inputs["tool"], "result": []},
                )
                for b in briefs
            ]

        with patch("app.graph.sub_agent.dispatch", side_effect=fake_dispatch) as dispatch:
            out = main_agent.execute_node(state)
        self.assertEqual(dispatch.call_count, 1)
        self.assertEqual(len(out["results"]), 2)
        self.assertEqual(out["results"][0]["status"], "DONE")


class CompensationObservationTest(unittest.TestCase):
    def test_rollback_steps_are_recorded(self):
        from app.graph import main_agent

        run_id = f"run_p7_comp_{time.time_ns()}"
        state = {"run_id": run_id, "session_id": "s", "token": TEACHER, "emit": lambda event: None}
        with patch("app.graph.main_agent.call_tool", return_value=True):
            main_agent._compensate(
                state,
                [{"tool": "course.create", "args": {"courseName": "回滚观测课"}, "data": 77}],
                2,
            )
        tasks = store.tasks_for_run(run_id)
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["tool"], "course.archive")
        self.assertEqual(tasks[0]["status"], "DONE")
        self.assertTrue(tasks[0]["taskId"].startswith("comp:"))

    def test_manual_rollback_is_recorded(self):
        from app.graph import main_agent

        run_id = f"run_p7_comp_manual_{time.time_ns()}"
        state = {"run_id": run_id, "session_id": "s", "token": TEACHER, "emit": lambda event: None}
        main_agent._compensate(
            state,
            [{"tool": "courseware.upload", "args": {"fileName": "a.pdf"}, "data": "/uploads/a.pdf"}],
            2,
        )
        tasks = store.tasks_for_run(run_id)
        self.assertEqual(tasks[0]["status"], "MANUAL")
        self.assertIn("手动", tasks[0]["error"])

    def test_sub_task_stats_groups_by_agent(self):
        agent = f"stats-agent-{time.time_ns()}"
        for index, status in enumerate(("DONE", "FAILED")):
            store.record_sub_agent_task(
                task_id=f"{agent}:{index}",
                run_id=f"{agent}:run",
                session_id="s",
                agent_id=agent,
                tool="course.list",
                goal="统计",
                status=status,
                risk="R0",
                prompt_tokens=10,
                completion_tokens=20,
                total_tokens=30,
                method="estimate:char",
                ms=5,
            )
        stats = store.sub_task_stats(days=1)
        self.assertGreaterEqual(stats["total"], 2)
        self.assertEqual(stats["byAgent"][agent]["count"], 2)
        self.assertEqual(stats["byAgent"][agent]["failed"], 1)
        self.assertEqual(stats["byAgent"][agent]["tokens"], 60)
        self.assertEqual(stats["byTool"]["course.list"]["failed"] >= 1, True)


class PreDispatchFailureTest(unittest.TestCase):
    def test_failure_before_sub_agent_is_recorded(self):
        from app.graph import main_agent

        run_id = f"run_p7_prefail_{time.time_ns()}"
        state = {"run_id": run_id, "session_id": "s", "token": TEACHER, "emit": lambda event: None}
        main_agent._record_action_failure(
            state,
            {"tool": "assignment.create", "args": {"title": "实验一", "className": "量子力学班"}},
            4,
            "没找到和《量子力学班》对得上的教学班",
        )
        tasks = store.tasks_for_run(run_id)
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["status"], "FAILED")
        self.assertEqual(tasks[0]["tool"], "assignment.create")
        self.assertEqual(tasks[0]["agentId"], "assignment-builder")
        self.assertIn("量子力学班", tasks[0]["error"])


class UploadArgsTest(unittest.TestCase):
    def test_normalize_args_keeps_file_metadata(self):
        args = {
            "filePath": "/tmp/a.pdf",
            "fileName": "a.pdf",
            "fileType": "application/pdf",
            "fileSize": 10,
            "fileContent": "secret",
        }
        out = normalize_args(get_tool("courseware.upload"), args)
        self.assertEqual(out["filePath"], "/tmp/a.pdf")
        self.assertEqual(out["fileName"], "a.pdf")
        self.assertNotIn("fileContent", out)


if __name__ == "__main__":
    unittest.main()
