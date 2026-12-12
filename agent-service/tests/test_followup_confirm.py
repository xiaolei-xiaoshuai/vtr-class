"""多轮接续：「就是这个名字，继续做吧」要承接上一轮反问，不再回「待命状态」。"""

from __future__ import annotations

import unittest

from app.graph.main_agent import _confirm_pending_suggestion


class ConfirmPendingSuggestionTest(unittest.TestCase):
    def test_confirm_creates_course_from_previous_suggestion(self):
        history = [
            {"role": "user", "content": "做一个安全与消防的课件"},
            {"role": "assistant", "content": "找不到名为《安全与消防》的课程。先帮我建一门《安全与消防》，或者确认课程名是否正确。"},
        ]
        r = _confirm_pending_suggestion("就是这个名字，继续做吧", history)
        self.assertIsNotNone(r)
        self.assertEqual(r["tool"], "course.create")
        self.assertEqual(r["args"]["courseName"], "安全与消防")

    def test_confirm_without_suggestion_returns_none(self):
        r = _confirm_pending_suggestion("继续做吧", [{"role": "assistant", "content": "好的"}])
        self.assertIsNone(r)

    def test_non_confirm_returns_none(self):
        history = [{"role": "assistant", "content": "先帮我建一门《安全与消防》"}]
        self.assertIsNone(_confirm_pending_suggestion("今天天气怎么样", history))


if __name__ == "__main__":
    unittest.main()
