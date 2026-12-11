"""自由问答模型分支：未配置时零网络、配置后真流式、失败回退规则。

模型调用本身全部 mock，不依赖外网。
"""
from __future__ import annotations

import os
import unittest
from unittest import mock

from app import llm
from app.graph import main_agent

MODEL_ENV = {
    "AGENT_MODEL_API_BASE": "https://apihub.agnes-ai.com/v1",
    "AGENT_MODEL_API_KEY": "sk-test",
    "AGENT_MODEL_NAME": "agnes-2.5-flash",
}


def _clear_model_env():
    patcher = mock.patch.dict(os.environ, {}, clear=False)
    patcher.start()
    for key in MODEL_ENV:
        os.environ.pop(key, None)
    return patcher


class ModelConfigTest(unittest.TestCase):
    def test_disabled_by_default(self):
        patcher = _clear_model_env()
        try:
            self.assertFalse(llm.is_configured())
            self.assertEqual(llm.model_config()["model"], "")
        finally:
            patcher.stop()

    def test_requires_all_three_values(self):
        for missing in MODEL_ENV:
            env = {k: v for k, v in MODEL_ENV.items() if k != missing}
            with mock.patch.dict(os.environ, env, clear=False):
                for key in MODEL_ENV:
                    if key not in env:
                        os.environ.pop(key, None)
                self.assertFalse(llm.is_configured(), missing)
        with mock.patch.dict(os.environ, MODEL_ENV, clear=False):
            self.assertTrue(llm.is_configured())


class AnswerWithModelTest(unittest.TestCase):
    def test_help_without_model_still_goes_to_model(self):
        """没配模型也走模型分支：由 respond 如实说不可用，不再退回帮助文案。"""
        patcher = _clear_model_env()
        try:
            state = {"message": "什么是死锁", "role": "TEACHER"}
            self.assertTrue(main_agent._should_answer_with_model(state, {"kind": "help"}))
        finally:
            patcher.stop()

    def test_help_with_model_uses_model(self):
        with mock.patch.dict(os.environ, MODEL_ENV, clear=False):
            state = {"message": "什么是死锁", "role": "TEACHER"}
            self.assertTrue(main_agent._should_answer_with_model(state, {"kind": "help"}))

    def test_action_never_uses_model(self):
        with mock.patch.dict(os.environ, MODEL_ENV, clear=False):
            state = {"message": "现在有哪些课程", "role": "TEACHER"}
            self.assertFalse(main_agent._should_answer_with_model(state, {"kind": "action"}))

    def test_capability_question_also_uses_model(self):
        """能力清单写进系统提示词，问题本身交给模型答，不再硬编码回复。"""
        with mock.patch.dict(os.environ, MODEL_ENV, clear=False):
            for text in ("你能做什么", "帮助", "这个平台怎么用"):
                state = {"message": text, "role": "TEACHER"}
                self.assertTrue(
                    main_agent._should_answer_with_model(state, {"kind": "help"}), text
                )

    def test_capability_question_routes_to_model_path(self):
        """能力咨询不能被第二段模板猜成"你是想生成…"，要落到 help 交给模型。"""
        from app.routing.router import route

        for text in ("你能做什么", "这个平台怎么用", "帮助", "有哪些功能"):
            result = route(text)
            self.assertEqual(result["kind"], "help", text)
            self.assertNotIn("你是想生成", result.get("reply", ""), text)
        # 带具体动作的不能误判成能力咨询
        self.assertNotEqual(route("帮我布置作业")["kind"], "help")

    def test_prompt_is_role_isolated(self):
        teacher = main_agent._answer_messages({"message": "什么是死锁", "role": "TEACHER"})
        student = main_agent._answer_messages({"message": "什么是死锁", "role": "STUDENT"})
        self.assertIn("教师端", teacher[0]["content"])
        self.assertIn("确认卡", teacher[0]["content"])
        self.assertIn("还没接", teacher[0]["content"])
        self.assertIn("学生端", student[0]["content"])
        self.assertIn("学习助手", student[0]["content"])
        self.assertNotIn("建课程", student[0]["content"])
        self.assertEqual(student[1]["content"], "什么是死锁")


class StreamAnswerTest(unittest.TestCase):
    def test_streams_chunks_and_sets_reply(self):
        events: list[dict] = []
        state = {"message": "什么是死锁", "role": "TEACHER", "emit": events.append}

        def fake_stream(_messages, **kwargs):
            yield "死锁是"
            yield "互相等待。"

        with mock.patch.object(llm, "stream_chat", fake_stream):
            ok = main_agent._stream_model_answer(state)

        self.assertTrue(ok)
        self.assertEqual(state["reply"], "死锁是互相等待。")
        kinds = [e["event"] for e in events]
        self.assertEqual(kinds[0], "token_start")
        self.assertEqual(kinds.count("token"), 2)

    def test_failure_before_first_token_falls_back(self):
        def fake_stream(_messages, **kwargs):
            raise llm.ModelUnavailable("HTTP 429")
            yield ""  # pragma: no cover

        state = {"message": "什么是死锁", "role": "TEACHER", "emit": lambda e: None}
        with mock.patch.object(llm, "stream_chat", fake_stream):
            ok = main_agent._stream_model_answer(state)

        self.assertFalse(ok)
        self.assertNotIn("reply", state)
        self.assertIn("429", state["modelFallbackReason"])

    def test_failure_after_partial_output_is_admitted(self):
        def fake_stream(_messages, **kwargs):
            yield "死锁是"
            raise llm.ModelUnavailable("HTTP 500")

        state = {"message": "什么是死锁", "role": "TEACHER", "emit": lambda e: None}
        with mock.patch.object(llm, "stream_chat", fake_stream):
            ok = main_agent._stream_model_answer(state)

        self.assertTrue(ok)
        self.assertIn("死锁是", state["reply"])
        self.assertIn("回答中断", state["reply"])


class RespondNodeFallbackTest(unittest.TestCase):
    """模型不可用时，respond 只说不可用，不回退任何帮助/模板文案。"""

    def test_says_model_unavailable_without_help_text(self):
        events: list[dict] = []

        def fake_stream(_messages, **kwargs):
            raise llm.ModelUnavailable("HTTP 503")
            yield ""  # pragma: no cover

        state = {
            "message": "什么是死锁",
            "role": "TEACHER",
            "session_id": "test-llm-unavailable",
            "run_id": "",
            "answerWithModel": True,
            "route": {"kind": "help", "reply": "我是教学智能体，能做这些……"},
            "emit": events.append,
        }
        with mock.patch.object(llm, "stream_chat", fake_stream):
            main_agent.respond_node(state)

        self.assertIn("模型暂时不可用", state["reply"])
        self.assertIn("HTTP 503", state["reply"])
        self.assertNotIn("我是教学智能体", state["reply"])
        self.assertFalse([e for e in events if e.get("event") == "note"])
        done = [e for e in events if e.get("event") == "done"][-1]
        self.assertEqual(done["answer"]["mode"], "unavailable")
        self.assertEqual(done["answer"]["fallback"], "HTTP 503")
        self.assertEqual(done["usage"]["provider"], "none")
        self.assertEqual(done["usage"]["model"], "model-unavailable")

    def test_student_unavailable_suggests_student_tool(self):
        events: list[dict] = []

        def fake_stream(_messages, **kwargs):
            raise llm.ModelUnavailable("未配置模型")
            yield ""  # pragma: no cover

        state = {
            "message": "什么是死锁",
            "role": "STUDENT",
            "session_id": "test-llm-unavailable-student",
            "run_id": "",
            "answerWithModel": True,
            "route": {"kind": "help", "reply": "我是你的学习助手……"},
            "emit": events.append,
        }
        with mock.patch.object(llm, "stream_chat", fake_stream):
            main_agent.respond_node(state)

        self.assertIn("模型暂时不可用", state["reply"])
        self.assertIn("我加入了哪些课程", state["reply"])
        self.assertNotIn("学习助手", state["reply"])

    def test_model_answer_is_labelled_model(self):
        events: list[dict] = []

        def fake_stream(_messages, **kwargs):
            yield "死锁是"
            yield "互相等待。"

        state = {
            "message": "什么是死锁",
            "role": "TEACHER",
            "session_id": "test-llm-ok",
            "run_id": "",
            "answerWithModel": True,
            "route": {"kind": "help", "reply": "我是教学智能体……"},
            "emit": events.append,
        }
        with mock.patch.dict(os.environ, MODEL_ENV, clear=False):
            with mock.patch.object(llm, "stream_chat", fake_stream):
                main_agent.respond_node(state)

        self.assertEqual(state["reply"], "死锁是互相等待。")
        done = [e for e in events if e.get("event") == "done"][-1]
        self.assertEqual(done["answer"]["mode"], "model")
        self.assertEqual(done["answer"]["model"], "agnes-2.5-flash")
        self.assertEqual(done["usage"]["provider"], "agnes")

    def test_tool_reply_stays_rules(self):
        events: list[dict] = []
        state = {
            "message": "现在有哪些课程",
            "role": "TEACHER",
            "session_id": "test-rules",
            "run_id": "",
            "route": {"kind": "action", "tool": "course.list", "args": {}},
            "toolResults": [
                {"tool": "course.list", "ok": True, "data": [{"id": 10, "name": "数据结构演示课"}]}
            ],
            "emit": events.append,
        }
        main_agent.respond_node(state)

        done = [e for e in events if e.get("event") == "done"][-1]
        self.assertEqual(done["answer"]["mode"], "rules")
        self.assertEqual(done["usage"]["provider"], "rules")


if __name__ == "__main__":
    unittest.main()
