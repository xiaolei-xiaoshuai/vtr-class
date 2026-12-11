"""任务卡 7：确认卡影响面预览（dry-run）。"""
from __future__ import annotations

import unittest

from app.graph.main_agent import confirm_node


class ConfirmImpactTest(unittest.TestCase):
    def _run_confirm(self, actions):
        events = []
        state = {
            "session_id": "s-impact",
            "user_id": "u-impact",
            "token": "",
            "actions": actions,
            "plan": [],
            "emit": lambda e: events.append(e),
        }
        confirm_node(state)
        return events

    def _interrupt(self, events):
        interruptions = [e for e in events if e.get("event") == "interrupt"]
        return interruptions[-1] if interruptions else None

    def test_batch_review_impact(self):
        """批量给分：interrupt 事件带 impact，且命中验收口径「影响 N 条提交」。"""
        events = self._run_confirm(
            [
                {
                    "tool": "assignment.batch_review",
                    "args": {
                        "assignmentTitle": "P10批改演示作业",
                        "score": 80,
                        "_submissionCount": 2,
                        "_impact": "将影响 2 条提交，每条都会通知学生",
                    },
                    "risk": "R2",
                }
            ]
        )
        event = self._interrupt(events)
        self.assertIsNotNone(event)
        self.assertEqual(
            event["action"]["impact"], "将影响 2 条提交，每条都会通知学生"
        )
        self.assertEqual(
            event["actions"][0]["impact"], "将影响 2 条提交，每条都会通知学生"
        )

    def test_remind_impact(self):
        """催交：interrupt 事件带未交人数影响面。"""
        events = self._run_confirm(
            [
                {
                    "tool": "assignment.remind",
                    "args": {
                        "assignmentTitle": "《实验一》",
                        "_impact": "应交 40 人，已交 35 人，剩余 5 人尚未提交，将只提醒这 5 人",
                    },
                    "risk": "R2",
                }
            ]
        )
        event = self._interrupt(events)
        self.assertIsNotNone(event)
        self.assertIn("剩余 5 人尚未提交", event["action"]["impact"])

    def test_exam_delete_impact(self):
        """删考试：已作答时带「有 N 人作答，删除后无法恢复」。"""
        events = self._run_confirm(
            [
                {
                    "tool": "exam.delete",
                    "args": {
                        "examTitle": "《期中考试》",
                        "_impact": "有 3 人已作答，删除后无法恢复",
                    },
                    "risk": "R3",
                }
            ]
        )
        event = self._interrupt(events)
        self.assertIsNotNone(event)
        self.assertEqual(
            event["action"]["impact"], "有 3 人已作答，删除后无法恢复"
        )

    def test_no_impact_when_not_computed(self):
        """没算出影响面时，action / actions[] 里不得出现 impact 键。"""
        events = self._run_confirm(
            [
                {
                    "tool": "notice.delete",
                    "args": {"noticeTitle": "旧通知"},
                    "risk": "R3",
                }
            ]
        )
        event = self._interrupt(events)
        self.assertIsNotNone(event)
        self.assertNotIn("impact", event["action"])
        self.assertNotIn("impact", event["actions"][0])


if __name__ == "__main__":
    unittest.main()
