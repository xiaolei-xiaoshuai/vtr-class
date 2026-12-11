"""P2：R3 两次确认 + 工具调用审计。"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from app.memory import store
from app.routing.router import route


class R3RouteTest(unittest.TestCase):
    def test_delete_full_name(self):
        for text in (
            "删掉《数据结构演示课》里的《第1章讲义.pdf》",
            "把《第1章讲义.pdf》从《数据结构演示课》里删了",
            "帮我删掉《数据结构演示课》下的课件《第1章讲义.pdf》",
        ):
            result = route(text)
            self.assertEqual(result["kind"], "action", text)
            self.assertEqual(result["tool"], "courseware.delete", text)
            self.assertEqual(result["args"]["courseName"], "数据结构演示课", text)
            self.assertEqual(result["args"]["coursewareTitle"], "第1章讲义.pdf", text)

    def test_missing_course_clarifies(self):
        for text in ("删掉《第1章讲义》", "删掉课件《第2章.pdf》", "删掉课件"):
            result = route(text)
            self.assertEqual(result["kind"], "clarify", text)

    def test_no_delete_word(self):
        self.assertEqual(route("在《数据结构演示课》下加课件《第1章讲义.pdf》")["tool"], "courseware.create")
        self.assertEqual(route("把《操作系统原理》的章节都看一下")["tool"], "chapter.list")


class R3AuditTest(unittest.TestCase):
    def setUp(self):
        self.session = "audit-test"
        self.user = "u1"

    def test_r3_first_and_second_stage(self):
        actions = [
            {
                "tool": "courseware.delete",
                "args": {"coursewareTitle": "第1章讲义.pdf", "id": 3},
                "risk": "R3",
            }
        ]
        confirm_id = store.save_pending(self.session, self.user, actions, [])
        pending = store.claim_pending(confirm_id, self.session, self.user, stage="FIRST")
        self.assertIsNotNone(pending)
        self.assertEqual(pending["stage"], "FIRST")
        # 再取一次 → 应该是 SECOND 阶段（因为第一次把 confirm_stage 推进到 SECOND）
        pending2 = store.claim_pending(confirm_id, self.session, self.user, stage="SECOND", confirm_name="第1章讲义.pdf")
        self.assertIsNotNone(pending2)
        self.assertEqual(pending2["stage"], "SECOND")
        # 取第三次 → 已 TAKEN，应拿不到
        pending3 = store.claim_pending(confirm_id, self.session, self.user, stage="SECOND", confirm_name="第1章讲义.pdf")
        self.assertIsNone(pending3)

    def test_r3_second_requires_name(self):
        actions = [
            {
                "tool": "courseware.delete",
                "args": {"coursewareTitle": "第1章讲义.pdf", "id": 3},
                "risk": "R3",
            }
        ]
        confirm_id = store.save_pending(self.session, self.user, actions, [])
        store.claim_pending(confirm_id, self.session, self.user, stage="FIRST")
        pending = store.claim_pending(confirm_id, self.session, self.user, stage="SECOND")
        self.assertIsNone(pending)

    def test_second_stage_card_does_not_fabricate_success(self):
        """R3 第一次确认后只出第二张卡，不能再追加「已删除」这种成功文案。"""
        from app.graph.main_agent import _after_execute

        self.assertEqual(_after_execute({"status": "WAITING_CONFIRM"}), "end")
        self.assertEqual(_after_execute({"status": "DONE"}), "respond")
        self.assertEqual(_after_execute({"status": "CANCELLED"}), "respond")

    def test_audit_rows_written(self):
        import time
        import uuid
        actions = [
            {
                "tool": "courseware.delete",
                "args": {"coursewareTitle": "第1章讲义.pdf", "id": 3},
                "risk": "R3",
            }
        ]
        store.save_pending(self.session, self.user, actions, [])
        run_id = "run_audit_" + uuid.uuid4().hex[:8]
        call_id = "call_" + uuid.uuid4().hex[:12]
        store.record_tool_call(
            call_id=call_id,
            run_id=run_id,
            session_id=self.session,
            user_id=self.user,
            tool="courseware.delete",
            agent_id="course-builder",
            risk="R3",
            args={"id": 3, "coursewareTitle": "第1章讲义.pdf"},
            result={"coursewareId": 3, "deleted": True},
            ok=True,
            confirmed_by="user",
            message="R3 第二次确认通过",
        )
        rows = store.audit_by_run(run_id)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["tool"], "courseware.delete")
        self.assertTrue(rows[0]["ok"])
        self.assertEqual(rows[0]["confirmed_by"], "user")
        self.assertEqual(rows[0]["args"]["coursewareTitle"], "第1章讲义.pdf")


if __name__ == "__main__":
    unittest.main()
