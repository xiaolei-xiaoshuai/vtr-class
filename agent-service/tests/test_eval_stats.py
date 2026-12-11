"""P5：评测 runner（evals/router_cases.json）与成本统计。"""
from __future__ import annotations

import unittest
import uuid

from app.eval.runner import load_cases, run
from app.memory import store


class EvalRunnerTest(unittest.TestCase):
    def test_corpus_is_not_empty(self):
        self.assertGreaterEqual(len(load_cases()), 20)

    def test_corpus_all_pass(self):
        report = run()
        failed = [c for c in report["cases"] if not c["ok"]]
        self.assertEqual(report["failed"], 0, failed)
        self.assertEqual(report["passed"], report["total"])

    def test_keyword_filter(self):
        report = run("retrieve")
        self.assertGreaterEqual(report["total"], 3)
        self.assertTrue(all("retrieve" in c["id"] for c in report["cases"]))


class AuditStatsTest(unittest.TestCase):
    def test_start_and_finish_counted_once(self):
        run_id = "run_stats_" + uuid.uuid4().hex[:8]
        call_id = "call_stats_" + uuid.uuid4().hex[:8]
        finish_id = "call_stats_" + uuid.uuid4().hex[:8]
        tool = "test.echo." + uuid.uuid4().hex[:6]
        store.record_tool_call(
            call_id=call_id,
            run_id=run_id,
            session_id="stats-test",
            user_id="u1",
            tool=tool,
            agent_id="test-agent",
            risk="R1",
            args={"text": "hi"},
            result=None,
            ok=False,
            message="开始执行",
        )
        store.record_tool_call(
            call_id=finish_id,
            run_id=run_id,
            session_id="stats-test",
            user_id="u1",
            tool=tool,
            agent_id="test-agent",
            risk="R1",
            args={"text": "hi"},
            result={"ok": True},
            ok=True,
            confirmed_by="user",
            message="执行成功",
        )
        stats = store.audit_stats(days=1)
        self.assertEqual(stats["byTool"][tool], {"ok": 1, "failed": 0})
        self.assertGreaterEqual(stats["attempts"], 1)
        self.assertGreaterEqual(stats["runs"], 1)
        self.assertIn("R1", stats["byRisk"])
        self.assertIn("不含模型 token", stats["note"])

    def test_failure_counted(self):
        run_id = "run_stats_fail_" + uuid.uuid4().hex[:8]
        call_id = "call_stats_fail_" + uuid.uuid4().hex[:8]
        tool = "test.fail." + uuid.uuid4().hex[:6]
        store.record_tool_call(
            call_id=call_id,
            run_id=run_id,
            session_id="stats-test",
            user_id="u1",
            tool=tool,
            agent_id="test-agent",
            risk="R2",
            args={},
            result=None,
            ok=False,
            message="VTR 503",
        )
        stats = store.audit_stats(days=1)
        self.assertEqual(stats["byTool"][tool], {"ok": 0, "failed": 1})


if __name__ == "__main__":
    unittest.main()
