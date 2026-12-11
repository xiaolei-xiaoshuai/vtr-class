"""Bot 主动发话：调用方给文本 / 按人设用模型生成 两种模式。"""

from __future__ import annotations

import importlib
import os
import sys
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class _Resp:
    def __init__(self, data, code=200):
        self._data = data
        self.status_code = code

    def json(self):
        return self._data


class BotProactiveTest(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {
            "AGENT_MODEL_API_BASE": "http://127.0.0.1:8199/v1",
            "AGENT_MODEL_API_KEY": "omlx-local",
            "AGENT_MODEL_NAME": "gemma-4-26B-A4B-it-QAT-MLX-4bit",
        })
        self.env.start()
        import app.main as main
        importlib.reload(main)
        self.main = main
        self.owner = "uproc_owner"
        self.app = TestClient(main.app)
        self.auth_patch = patch.object(main, "_require_token", return_value="t")
        self.auth_patch.start()
        self.key_patch = patch.object(main, "_user_key", return_value=self.owner)
        self.key_patch.start()

    def tearDown(self):
        self.auth_patch.stop()
        self.key_patch.stop()
        self.env.stop()

    def _auth(self):
        return {"Authorization": "Bearer t"}

    def test_llm_mode_generates_by_persona(self):
        from app.memory import store

        gid = "grp_bp_" + str(abs(hash("bp")))[:8]
        store.create_group(self.owner, "测试群", kind="group", with_notify=False)
        bot = store.get_bot("bot-teaching", self.owner) or {}

        with patch.object(self.main.store, "get_group", return_value={"groupId": gid, "members": [
            {"id": self.owner, "type": "owner"}
        ]}), patch.object(self.main.store, "get_bot", return_value={
            "botId": "bot-teaching", "name": "教学机器人", "persona": "你是简洁的教学助手", "agentId": "course-builder"
        }), patch.object(self.main.store, "bot_proactive_message", return_value={
            "messageId": "m1", "content": "各位记得交作业", "role": "assistant"
        }), patch("app.llm.httpx.post", return_value=_Resp({
            "choices": [{"message": {"content": "各位记得交作业"}}]
        })), patch.object(self.main.bus, "publish_group_message"):
            r = self.app.post(
                "/api/agent/bots/bot-teaching/proactive",
                json={
                    "botId": "bot-teaching", "sessionId": gid,
                    "message": "提醒", "prompt": "提醒交作业",
                },
                headers=self._auth(),
            )
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["generatedByModel"])
        self.assertEqual(r.json()["message"]["content"], "各位记得交作业")

    def test_plain_mode_keeps_caller_text(self):
        gid = "grp_bp_plain"
        with patch.object(self.main.store, "get_group", return_value={"groupId": gid, "members": [
            {"id": self.owner, "type": "owner"}
        ]}), patch.object(self.main.store, "bot_proactive_message", return_value={
            "messageId": "m2", "content": "调用方原文", "role": "assistant"
        }), patch.object(self.main.bus, "publish_group_message"):
            r = self.app.post(
                "/api/agent/bots/bot-teaching/proactive",
                json={
                    "botId": "bot-teaching", "sessionId": gid, "message": "调用方原文"
                },
                headers=self._auth(),
            )
        self.assertEqual(r.status_code, 200, r.text)
        self.assertFalse(r.json()["generatedByModel"])
        self.assertEqual(r.json()["message"]["content"], "调用方原文")


if __name__ == "__main__":
    unittest.main()
