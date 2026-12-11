"""DAG 调度器的边界测试：环、缺依赖、并发、失败阻断、写节点拒绝。

不依赖 VTR：工具层用 mock 换掉，只验证调度逻辑。
"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from app.graph.dag import DagNode, run_dag
from app.tools.registry import ToolError


class DagSchedulerTest(unittest.TestCase):
    def test_cycle_rejected(self):
        nodes = [
            DagNode(id="a", goal="a", tool="t", deps=["b"]),
            DagNode(id="b", goal="b", tool="t", deps=["a"]),
        ]
        with self.assertRaises(ValueError):
            run_dag(nodes, "token")

    def test_missing_dependency_rejected(self):
        nodes = [DagNode(id="a", goal="a", tool="t", deps=["nope"])]
        with self.assertRaises(ValueError):
            run_dag(nodes, "token")

    def test_parallel_batch_then_compose(self):
        events: list[dict] = []
        calls: list[str] = []

        def fake_call(spec, args, token):
            calls.append(args["name"])
            return {"name": args["name"]}

        nodes = [
            DagNode(id="n1", goal="一", tool="t", args={"name": "n1"}),
            DagNode(id="n2", goal="二", tool="t", args={"name": "n2"}),
            DagNode(id="n3", goal="三", tool="t", args={"name": "n3"}),
            DagNode(id="n4", goal="汇总", kind="compose", deps=["n1", "n2", "n3"]),
        ]
        with patch("app.graph.dag.get_tool", return_value=object()), patch(
            "app.graph.dag.call_tool", side_effect=fake_call
        ):
            out = run_dag(nodes, "token", on_event=events.append, max_parallel=3)

        self.assertTrue(out.ok)
        self.assertEqual(set(out.artifacts), {"n1", "n2", "n3", "n4"})
        self.assertEqual(out.blocked, {})

        first = [e["event"] for e in events[:4]]
        self.assertEqual(first, ["dag_start", "node_start", "node_start", "node_start"])
        # 汇总节点必须在三个读取之后
        starts = [e["nodeId"] for e in events if e["event"] == "node_start"]
        self.assertGreater(starts.index("n4"), starts.index("n1"))
        self.assertEqual(sorted(calls), ["n1", "n2", "n3"])

    def test_failure_blocks_downstream(self):
        events: list[dict] = []

        def fake_call(spec, args, token):
            if args["name"] == "bad":
                raise ToolError("炸了", code=500)
            return {"name": args["name"]}

        nodes = [
            DagNode(id="bad", goal="会失败", tool="t", args={"name": "bad"}),
            DagNode(id="down", goal="下游", tool="t", args={"name": "down"}, deps=["bad"]),
            DagNode(id="other", goal="无关", tool="t", args={"name": "other"}),
            DagNode(id="sum", goal="汇总", kind="compose", deps=["down"]),
        ]
        with patch("app.graph.dag.get_tool", return_value=object()), patch(
            "app.graph.dag.call_tool", side_effect=fake_call
        ):
            out = run_dag(nodes, "token", on_event=events.append)

        self.assertFalse(out.ok)
        self.assertIn("bad", out.blocked)
        self.assertIn("down", out.blocked)
        self.assertIn("sum", out.blocked)
        self.assertNotIn("down", out.artifacts)
        self.assertNotIn("sum", out.artifacts)
        # 下游节点一次都不许发车
        started = [e.get("nodeId") for e in events if e["event"] == "node_start"]
        self.assertNotIn("down", started)
        self.assertNotIn("sum", started)

    def test_write_node_rejected(self):
        events: list[dict] = []
        nodes = [DagNode(id="w", goal="写", tool="t", args={}, risk="R2")]
        with patch("app.graph.dag.get_tool", return_value=object()), patch(
            "app.graph.dag.call_tool", side_effect=AssertionError("写操作不应该被调用")
        ):
            out = run_dag(nodes, "token", on_event=events.append)

        self.assertFalse(out.ok)
        self.assertIn("w", out.blocked)
        self.assertIn("写操作", out.blocked["w"])
        self.assertEqual([e["event"] for e in events if e["event"] == "node_start"], [])

    def test_budget_stops_new_nodes(self):
        import time as _time

        events: list[dict] = []

        def slow_call(spec, args, token):
            _time.sleep(0.15)
            return {"name": args["name"]}

        nodes = [
            DagNode(id="n1", goal="慢查询", tool="t", args={"name": "n1"}),
            DagNode(id="n2", goal="下游查询", tool="t", args={"name": "n2"}, deps=["n1"]),
        ]
        with patch("app.graph.dag.get_tool", return_value=object()), patch(
            "app.graph.dag.call_tool", side_effect=slow_call
        ):
            out = run_dag(nodes, "token", on_event=events.append, budget_ms=100)

        # 已经在跑的 n1 照常收尾；还没发车的 n2 被预算挡住，明确写出原因
        self.assertIn("n1", out.artifacts)
        self.assertNotIn("n2", out.artifacts)
        self.assertFalse(out.ok)
        self.assertIn("预算", out.blocked["n2"])
        self.assertNotIn("n2", [e.get("nodeId") for e in events if e["event"] == "node_start"])
        done = [e for e in events if e["event"] == "dag_done"][-1]
        self.assertEqual(done["budgetMs"], 100)

    def test_expand_adds_nodes_at_runtime(self):
        events: list[dict] = []

        def fake_call(spec, args, token):
            if args.get("kind") == "seed":
                return [{"id": 1, "courseName": "A"}, {"id": 2, "courseName": "B"}]
            return [{"title": "x"}]

        def expand(data):
            return [
                DagNode(id=f"c{i}", goal=f"读 {c['courseName']}", tool="t", args={"courseId": c["id"]}, deps=["seed"])
                for i, c in enumerate(data, start=1)
            ] + [DagNode(id="sum", goal="汇总", kind="compose", deps=["c1", "c2"])]

        nodes = [DagNode(id="seed", goal="读列表", tool="t", args={"kind": "seed"}, expand=expand)]
        with patch("app.graph.dag.get_tool", return_value=object()), patch(
            "app.graph.dag.call_tool", side_effect=fake_call
        ):
            out = run_dag(nodes, "token", on_event=events.append)

        self.assertTrue(out.ok)
        self.assertEqual(set(out.artifacts), {"seed", "c1", "c2", "sum"})
        expands = [e for e in events if e["event"] == "dag_expand"]
        self.assertEqual(len(expands), 1)
        self.assertEqual([n["id"] for n in expands[0]["nodes"]], ["c1", "c2", "sum"])
        started = [e["nodeId"] for e in events if e["event"] == "node_start"]
        self.assertLess(started.index("seed"), started.index("c1"))
        self.assertLess(started.index("c1"), started.index("sum"))

    def test_expand_failure_does_not_kill_graph(self):
        events: list[dict] = []

        def expand(_data):
            raise RuntimeError("数据格式不对")

        nodes = [DagNode(id="seed", goal="读列表", tool="t", args={}, expand=expand)]
        with patch("app.graph.dag.get_tool", return_value=object()), patch(
            "app.graph.dag.call_tool", return_value=[]
        ):
            out = run_dag(nodes, "token", on_event=events.append)

        self.assertTrue(out.ok)
        expand_events = [e for e in events if e["event"] == "dag_expand"]
        self.assertEqual(len(expand_events), 1)
        self.assertIn("RuntimeError", expand_events[0]["error"])

    def test_retryable_failure_retries_once(self):
        events: list[dict] = []
        calls = {"n": 0}

        def fake_call(spec, args, token):
            calls["n"] += 1
            if calls["n"] == 1:
                raise ToolError("连接抖动", code=502, retryable=True)
            return {"ok": True}

        nodes = [DagNode(id="a", goal="读", tool="t")]
        with patch("app.graph.dag.get_tool", return_value=object()), patch(
            "app.graph.dag.call_tool", side_effect=fake_call
        ):
            out = run_dag(nodes, "token", on_event=events.append)

        self.assertTrue(out.ok)
        self.assertEqual(calls["n"], 2)
        self.assertEqual([e["event"] for e in events if e["event"] == "node_retry"], ["node_retry"])
        self.assertIn("a", out.artifacts)

    def test_non_retryable_failure_not_retried(self):
        events: list[dict] = []
        calls = {"n": 0}

        def fake_call(spec, args, token):
            calls["n"] += 1
            raise ToolError("没权限", code=403, retryable=False)

        nodes = [DagNode(id="a", goal="读", tool="t")]
        with patch("app.graph.dag.get_tool", return_value=object()), patch(
            "app.graph.dag.call_tool", side_effect=fake_call
        ):
            out = run_dag(nodes, "token", on_event=events.append)

        self.assertFalse(out.ok)
        self.assertEqual(calls["n"], 1)
        self.assertNotIn("node_retry", [e["event"] for e in events])


if __name__ == "__main__":
    unittest.main()
