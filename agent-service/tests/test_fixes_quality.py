"""真机验收报告里 6 个问题的回归测试。"""

from __future__ import annotations

import os
import unittest
from unittest import mock

from app import llm


class PerBotModelTest(unittest.TestCase):
    def test_override_and_fallback(self):
        env = {
            "AGENT_MODEL_API_BASE": "http://localhost:8199/v1",
            "AGENT_MODEL_API_KEY": "k",
            "AGENT_MODEL_NAME": "default-model",
        }
        with mock.patch.dict(os.environ, env, clear=False):
            for key in ("AGENT_MODEL_NAME",):
                os.environ[key] = env[key]
            self.assertEqual(llm.model_config()["model"], "default-model")
            self.assertEqual(llm.model_config("bot-special")["model"], "bot-special")

    def test_stream_passes_bot_model(self):
        from app.graph import main_agent

        seen: dict[str, str] = {}

        def fake_stream(messages, model_name=""):
            seen["model_name"] = model_name
            yield "你好"

        with mock.patch.object(llm, "stream_chat", fake_stream):
            state = {"message": "hi", "role": "TEACHER", "emit": lambda e: None,
                     "bot_model": "gemma-4-26B-A4B-it-QAT-MLX-4bit"}
            ok = main_agent._stream_model_answer(state)
        self.assertTrue(ok)
        self.assertEqual(seen["model_name"], "gemma-4-26B-A4B-it-QAT-MLX-4bit")


class AutoSpeakModelTest(unittest.TestCase):
    def test_uses_bot_model_and_llm_mode(self):
        from app import autospeak

        bot = {"botId": "bot-teaching", "name": "教学机器人", "persona": "简洁",
               "model": "special-model"}
        item = {"botId": "bot-teaching", "groupTitle": "教研组"}
        seen: dict[str, str] = {}

        def fake_chat(messages, **kwargs):
            seen.update(kwargs)
            return "记得交作业", None

        with mock.patch.object(llm, "is_configured", return_value=True), \
             mock.patch.object(llm, "chat", fake_chat):
            content, mode = autospeak._generate_content(bot, item, 0)
        self.assertEqual(mode, "llm")
        self.assertEqual(content, "记得交作业")
        self.assertEqual(seen.get("model_name"), "special-model")


class ThreadListTest(unittest.TestCase):
    def test_all_threads_by_owner(self):
        from app.memory import store

        owner = "u-" + __import__("uuid").uuid4().hex[:8]
        store.init()
        sid = "sess_test_all_threads"
        t = store.create_thread(sid, owner, "全局线程测试", bot_id="bot-teaching")
        got = {x["threadId"] for x in store.list_all_threads(owner)}
        self.assertIn(t["threadId"], got)


if __name__ == "__main__":
    unittest.main()
