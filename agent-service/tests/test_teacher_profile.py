"""A4：教师使用画像 / 报告 / 定时任务测试。

用临时 SQLite 文件替换 `store.DB_PATH`，不碰真实库；全部不打网络。
"""
from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from app.memory import store
from app.usage import report_scheduler
from app.usage.profile import build_teacher_report


class TeacherProfileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.object(store, "DB_PATH", Path(self.tmp.name) / "agent-test.db")
        patcher.start()
        self.addCleanup(patcher.stop)
        store.init()

    def _seed(self):
        # 开始行（ok=0 + message='开始执行'）不应计入调用次数
        store.record_tool_call(
            call_id="c1", run_id="run1", session_id="s1", user_id="u1",
            tool="assignment.batch_review", agent_id="assignment-builder", risk="R2",
            args={}, result=None, ok=False, message="开始执行",
        )
        # 成功结束行（已确认）
        store.record_tool_call(
            call_id="c2", run_id="run1", session_id="s1", user_id="u1",
            tool="assignment.batch_review", agent_id="assignment-builder", risk="R2",
            args={}, result={"ok": True}, ok=True, confirmed_by="user",
            confirmed_at=time.time(), message="执行成功",
        )
        # 失败结束行（未确认）
        store.record_tool_call(
            call_id="c3", run_id="run1", session_id="s1", user_id="u1",
            tool="exam.delete", agent_id="course-builder", risk="R3",
            args={}, result=None, ok=False, message="后端拒绝",
        )

    def test_empty_profile(self):
        profile = store.teacher_profile("nobody", 7)
        self.assertEqual(profile["calls"], 0)
        self.assertEqual(profile["runs"], 0)
        self.assertIsNone(profile["confirmRate"])
        self.assertIn("没有工具调用记录", build_teacher_report(profile))

    def test_profile_aggregation(self):
        self._seed()
        profile = store.teacher_profile("u1", 7)
        self.assertEqual(profile["runs"], 1)
        self.assertEqual(profile["calls"], 2)  # 开始行被排除
        self.assertEqual(profile["ok"], 1)
        self.assertEqual(profile["failed"], 1)
        self.assertEqual(profile["writeCalls"], 2)
        self.assertEqual(profile["confirmed"], 1)
        self.assertEqual(profile["confirmRate"], 0.5)
        self.assertEqual(profile["activeDays"], 1)
        self.assertEqual(profile["byDomain"], {"assignment": 1, "exam": 1})
        self.assertEqual(profile["byRisk"], {"R2": 1, "R3": 1})

    def test_report_contains_real_numbers(self):
        self._seed()
        text = build_teacher_report(store.teacher_profile("u1", 7))
        self.assertIn("工具调用：2 次", text)
        self.assertIn("成功 1 / 失败 1", text)
        self.assertIn("确认通过率 50%", text)
        self.assertIn("作业", text)
        self.assertIn("字符估算", text)

    def test_save_and_list_report(self):
        saved = store.save_teacher_report("u1", 7, "# 报告\n内容")
        self.assertTrue(saved["reportId"].startswith("rpt_"))
        rows = store.list_teacher_reports("u1")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["content"], "# 报告\n内容")

    def test_scheduler_generates_for_active_users(self):
        self._seed()
        ids = report_scheduler.generate_due_reports(7)
        self.assertEqual(len(ids), 1)
        self.assertEqual(len(store.list_teacher_reports("u1")), 1)

    def test_scheduler_disabled_by_env(self):
        with mock.patch.dict(os.environ, {"AGENT_REPORT_ENABLED": "0"}):
            self.assertFalse(report_scheduler.start())


if __name__ == "__main__":
    unittest.main()
