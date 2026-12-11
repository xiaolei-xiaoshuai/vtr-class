"""自动发言：有模型时按人设生成，失败/未配置回模板。"""

from __future__ import annotations

import os
import unittest
from unittest import mock

from app.memory import store


class _Resp:
    def __init__(self, data, code=200):
        self._data = data
        self.status_code = code

    def json(self):
        return self._data


class AutoSpeakLlmTest(unittest.TestCase):
    def test_generate_uses_llm_and_marks_llm_mode(self):
        import app.autospeak as a

        bot = {"botId": "bot-teaching", "name": "教学机器人", "persona": "你是简洁的助教"}
        item = {"botId": "bot-teaching", "groupTitle": "教研组"}
        with mock.patch("app.llm.is_configured", return_value=True), \
             mock.patch("app.llm.chat", return_value=("同学们记得交作业", None)) as chat:
            content, mode = a._generate_content(bot, item, 3)
        self.assertEqual(mode, "llm")
        self.assertEqual(content, "同学们记得交作业")
        system = chat.call_args.args[0][0]["content"]
        self.assertIn("教学机器人", system)
        self.assertIn("简洁的助教", system)

    def test_fallback_to_template_when_model_fails(self):
        import app.autospeak as a
        from app.llm import ModelUnavailable

        bot = {"botId": "bot-teaching", "name": "教学机器人", "persona": ""}
        item = {"botId": "bot-teaching", "groupTitle": ""}
        with mock.patch("app.llm.is_configured", return_value=True), \
             mock.patch("app.llm.chat", side_effect=ModelUnavailable("429")):
            content, mode = a._generate_content(bot, item, 0)
        self.assertEqual(mode, "template")
        self.assertTrue(content)

    def test_status_reports_mode(self):
        import app.autospeak as a

        with mock.patch("app.llm.is_configured", return_value=True):
            self.assertEqual(a.status()["mode"], "llm")
        with mock.patch("app.llm.is_configured", return_value=False):
            self.assertEqual(a.status()["mode"], "template")


if __name__ == "__main__":
    unittest.main()
