"""checkpointer + 断点恢复：检查点落 SQLite、JWT 脱敏、只续跑剩下的步骤。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from langgraph.checkpoint.base import empty_checkpoint

from app.graph import main_agent
from app.graph.checkpoint import SqliteCheckpointSaver
from app.memory import store


def _config(thread_id: str) -> dict:
    return {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}


class SqliteCheckpointTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.saver = SqliteCheckpointSaver(Path(self.tmp.name) / "cp.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_roundtrip_and_step(self):
        checkpoint = empty_checkpoint()
        checkpoint["channel_values"] = {"message": "你好", "token": "secret-jwt", "status": "RUNNING"}
        checkpoint["channel_versions"] = {"message": 1, "token": 1, "status": 1}
        self.saver.put(_config("t1"), checkpoint, {"step": 1, "source": "loop"}, {"message": 1, "token": 1, "status": 1})

        item = self.saver.get_tuple(_config("t1"))
        self.assertIsNotNone(item)
        values = item.checkpoint["channel_values"]
        self.assertEqual(values["message"], "你好")
        self.assertEqual(values["status"], "RUNNING")
        # JWT 不能落盘，也不能从检查点读回来
        self.assertNotIn("token", values)
        self.assertNotIn("secret-jwt", str(self.saver.history("t1")))

    def test_emit_callable_is_dropped(self):
        checkpoint = empty_checkpoint()
        checkpoint["channel_values"] = {"message": "x", "emit": lambda event: None}
        checkpoint["channel_versions"] = {"message": 1, "emit": 1}
        self.saver.put(_config("t2"), checkpoint, {"step": 1, "source": "loop"}, {"message": 1, "emit": 1})
        values = self.saver.get_tuple(_config("t2")).checkpoint["channel_values"]
        self.assertNotIn("emit", values)

    def test_history_and_delete(self):
        checkpoint = empty_checkpoint()
        checkpoint["channel_values"] = {"status": "DONE"}
        checkpoint["channel_versions"] = {"status": 1}
        self.saver.put(_config("t3"), checkpoint, {"step": 2, "source": "loop"}, {"status": 1})
        history = self.saver.history("t3")
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["status"], "DONE")

        self.saver.delete_thread("t3")
        self.assertIsNone(self.saver.get_tuple(_config("t3")))
        self.assertEqual(self.saver.history("t3"), [])


class ResumeProgressTest(unittest.TestCase):
    def test_progress_roundtrip(self):
        actions = [{"tool": "course.create", "args": {"courseName": "X"}}]
        store.save_progress(
            run_id="run_progress_1",
            session_id="s1",
            user_id="u1",
            step_index=1,
            total=3,
            status="FAILED",
            actions=actions,
            results=[{"tool": "course.create", "data": 10}],
        )
        loaded = store.load_progress("run_progress_1")
        self.assertEqual(loaded["stepIndex"], 1)
        self.assertEqual(loaded["status"], "FAILED")
        self.assertEqual(loaded["actions"], actions)
        self.assertEqual(store.resumable_runs()[0]["runId"], "run_progress_1")

        store.save_progress(
            run_id="run_progress_1",
            session_id="s1",
            user_id="u1",
            step_index=3,
            total=3,
            status="DONE",
            actions=actions,
            results=[],
        )
        self.assertNotIn("run_progress_1", [item["runId"] for item in store.resumable_runs()])

    def test_compensated_run_not_resumable(self):
        store.save_progress(
            run_id="run_compensated",
            session_id="s1",
            user_id="u1",
            step_index=3,
            total=4,
            status="COMPENSATED",
            actions=[{"tool": "course.create", "args": {}}],
            results=[],
        )
        self.assertNotIn("run_compensated", [item["runId"] for item in store.resumable_runs()])

    def test_execute_skips_completed_steps(self):
        calls: list[str] = []

        def fake_call(spec, args, token):
            calls.append(spec.name)
            return {"id": 100 + len(calls)}

        actions = [
            {"tool": "course.create", "args": {"courseName": "X"}},
            {"tool": "chapter.create", "args": {"courseId": 1, "title": "A"}},
            {"tool": "assignment.create", "args": {"courseId": 1, "title": "B", "description": "B 的说明", "deadline": "2026-12-01T23:59:00", "publishType": "ALL"}},
        ]
        state = {
            "mode": "resume",
            "run_id": "run_resume_test",
            "session_id": "s",
            "user_id": "u",
            "token": "",
            "actions": actions,
            "results": [{"tool": "course.create", "args": actions[0]["args"], "data": 1}],
            "resume_from": 1,
        }
        with mock.patch("app.graph.sub_agent.call_tool", side_effect=fake_call), \
             mock.patch.object(main_agent, "_verify_chapter", return_value={"verified": True}), \
             mock.patch.object(main_agent, "_verify_assignment", return_value={"verified": True}):
            result = main_agent.execute_node(state)

        self.assertNotIn("course.create", calls)
        self.assertIn("chapter.create", calls)
        self.assertIn("assignment.create", calls)
        self.assertTrue(result["resumed"])
        self.assertEqual(len(result["results"]), 3)


if __name__ == "__main__":
    unittest.main()
