"""Planner 可插拔路由测试。

覆盖：
- `PLANNER_MODE=rule`（默认）时 `get_planner()` 返回 RulePlanner，plan() 与 route() 一致；
- `ModelPlanner` 在 PLANNER_BASE_URL 未配置时不抛异常，直接回退规则且 fallback_reason 有值；
- mock httpx：非法工具名 / 未知 agent / JSON 解析失败 / 超时 → 各自回退并记原因；
- RulePlanner 对 clarify / help 用例的映射正确；
- `/api/agent/eval/plan` 在 rule 模式下跑通 agent_cases.json。

全部不打网络、不调模型；模型路径用 mock client 注入，单测里零副作用。
"""
from __future__ import annotations

import json
import os
import types
import unittest
from unittest import mock

import httpx

from app.graph.planner import (
    ModelPlanner,
    Plan,
    RulePlanner,
    get_planner,
)
from app.routing.router import route
from app.tools.registry import load_tools, get_tool


def _known_tool_and_agent() -> tuple[str, str]:
    """挑一个真实注册的工具 + 它的归属 agent，喂给合法模型响应。"""
    for name, spec in load_tools().items():
        if spec.agent and not spec.internal:
            return name, spec.agent
    raise AssertionError("no usable tool found")


def _valid_model_response(tool: str, agent: str, extra_args: dict | None = None) -> str:
    args = {"courseName": "数据结构"} if tool.endswith("create") else {}
    if extra_args:
        args.update(extra_args)
    return json.dumps(
        {
            "kind": "action",
            "agent": agent,
            "tool": tool,
            "args": args,
            "confidence": 0.8,
            "reason": "model planned",
        },
        ensure_ascii=False,
    )


def _mock_client(content: str | Exception, status_code: int = 200) -> object:
    """构造一个 httpx.Client 替身：__enter__ 自身，post 返回给定 content 或抛异常。"""

    def post(self_, *a, **kw):
        if isinstance(content, Exception):
            raise content
        return types.SimpleNamespace(json=lambda: {"choices": [{"message": {"content": content}}]})

    client = types.SimpleNamespace(post=post)
    return client


def _clear_planner_env() -> None:
    for key in ("PLANNER_MODE", "PLANNER_BASE_URL", "PLANNER_API_KEY", "PLANNER_MODEL", "PLANNER_TIMEOUT_MS"):
        os.environ.pop(key, None)


class GetPlannerDefaultTest(unittest.TestCase):
    def setUp(self):
        _clear_planner_env()

    def test_default_rule_mode_returns_rule_planner(self):
        self.assertIsInstance(get_planner(), RulePlanner)

    def test_explicit_rule_mode(self):
        os.environ["PLANNER_MODE"] = "rule"
        try:
            self.assertIsInstance(get_planner(), RulePlanner)
        finally:
            _clear_planner_env()

    def test_model_mode_returns_model_planner_with_rule_fallback(self):
        os.environ["PLANNER_MODE"] = "model"
        try:
            planner = get_planner()
            self.assertIsInstance(planner, ModelPlanner)
            # 内部保留 RulePlanner 兜底
            self.assertIsInstance(planner._fallback, RulePlanner)
        finally:
            _clear_planner_env()


class RulePlannerParityTest(unittest.TestCase):
    """RulePlanner.plan() 与 route() 行为一致（拿 5 个已有路由用例做 parity 检查）。"""

    PARITY = [
        "现在有哪些课程",
        "在《数据结构》下面加一章：二叉树",
        "看看《操作系统原理》的章节和课件",
        "把所有课程的章节都数一下，汇总给我",
        "我有哪些没读的通知",
    ]

    def test_parity_with_route(self):
        planner = RulePlanner()
        for text in self.PARITY:
            expected = route(text)
            plan = planner.plan(text, {})
            self.assertEqual(plan.kind, expected.get("kind"), text)
            self.assertEqual(plan.tool, expected.get("tool"), text)
            self.assertEqual(plan.args, expected.get("args") or {}, text)
            self.assertEqual(plan.planner, "rule")
            self.assertIsNone(plan.fallback_reason)
            if expected.get("steps"):
                self.assertEqual(plan.steps, expected["steps"], text)

    def test_clarify_mapping(self):
        plan = RulePlanner().plan("把章节的详情和课件都看一下", {})
        self.assertEqual(plan.kind, "clarify")
        self.assertIn("要查哪门课", plan.reply or "")
        self.assertEqual(plan.planner, "rule")

    def test_help_mapping_empty(self):
        plan = RulePlanner().plan("", {})
        self.assertEqual(plan.kind, "help")
        self.assertIn("课程", plan.reply or "")

    def test_help_mapping_offdomain(self):
        plan = RulePlanner().plan("今天天气怎么样", {})
        self.assertEqual(plan.kind, "help")


class ModelPlannerUnconfiguredTest(unittest.TestCase):
    """未配置模型端点：不抛异常，直接回退规则，fallback_reason 有值。"""

    def test_no_base_url_falls_back_silently(self):
        _clear_planner_env()
        planner = ModelPlanner(fallback=RulePlanner())
        plan = planner.plan("现在有哪些课程", {})
        # 回退到规则结果，但标记为 model planner 且带回退原因
        self.assertEqual(plan.planner, "model")
        self.assertIsNotNone(plan.fallback_reason)
        self.assertIn("not configured", plan.fallback_reason)
        # 内容与规则一致
        expected = route("现在有哪些课程")
        self.assertEqual(plan.kind, expected.get("kind"))
        self.assertEqual(plan.tool, expected.get("tool"))

    def test_only_model_configured_but_no_base_url(self):
        os.environ["PLANNER_MODEL"] = "deepseek-v4"
        try:
            plan = ModelPlanner(fallback=RulePlanner()).plan("我有哪些教学班", {})
            self.assertEqual(plan.planner, "model")
            self.assertIsNotNone(plan.fallback_reason)
        finally:
            _clear_planner_env()


class ModelPlannerValidationTest(unittest.TestCase):
    """配置齐全 + mock httpx：合法/非法响应的回退路径。"""

    def _cfg(self) -> dict:
        return {"PLANNER_BASE_URL": "http://127.0.0.1:9", "PLANNER_API_KEY": "k", "PLANNER_MODEL": "m"}

    def test_unknown_tool_falls_back(self):
        _clear_planner_env()
        os.environ.update(self._cfg())
        try:
            tool, agent = _known_tool_and_agent()
            bad_content = json.dumps(
                {"kind": "action", "agent": agent, "tool": "not.a.real.tool", "args": {}, "confidence": 0.5, "reason": "x"},
                ensure_ascii=False,
            )
            planner = ModelPlanner(fallback=RulePlanner(), client_factory=lambda: _mock_client(bad_content))
            plan = planner.plan("帮我建一门《数据结构》", {})
            self.assertEqual(plan.planner, "model")
            self.assertIn("unknown tool", plan.fallback_reason)
        finally:
            _clear_planner_env()

    def test_unknown_agent_falls_back(self):
        _clear_planner_env()
        os.environ.update(self._cfg())
        try:
            tool, _ = _known_tool_and_agent()
            bad_content = json.dumps(
                {"kind": "action", "agent": "no-such-agent", "tool": tool, "args": {}, "confidence": 0.5, "reason": "x"},
                ensure_ascii=False,
            )
            planner = ModelPlanner(fallback=RulePlanner(), client_factory=lambda: _mock_client(bad_content))
            plan = planner.plan("帮我建一门《数据结构》", {})
            self.assertEqual(plan.planner, "model")
            self.assertIn("unknown agent", plan.fallback_reason)
        finally:
            _clear_planner_env()

    def test_json_parse_failure_falls_back(self):
        _clear_planner_env()
        os.environ.update(self._cfg())
        try:
            planner = ModelPlanner(fallback=RulePlanner(), client_factory=lambda: _mock_client("这不是 JSON {"))
            plan = planner.plan("帮我建一门《数据结构》", {})
            self.assertEqual(plan.planner, "model")
            self.assertIn("JSONDecodeError", plan.fallback_reason)
        finally:
            _clear_planner_env()

    def test_timeout_falls_back(self):
        _clear_planner_env()
        os.environ.update(self._cfg())
        try:
            planner = ModelPlanner(
                fallback=RulePlanner(),
                client_factory=lambda: _mock_client(httpx.TimeoutException("boom")),
            )
            plan = planner.plan("帮我建一门《数据结构》", {})
            self.assertEqual(plan.planner, "model")
            self.assertIn("TimeoutException", plan.fallback_reason)
        finally:
            _clear_planner_env()

    def test_http_error_falls_back(self):
        _clear_planner_env()
        os.environ.update(self._cfg())
        try:
            planner = ModelPlanner(
                fallback=RulePlanner(),
                client_factory=lambda: _mock_client(httpx.ConnectError("refused")),
            )
            plan = planner.plan("帮我建一门《数据结构》", {})
            self.assertEqual(plan.planner, "model")
            self.assertIn("ConnectError", plan.fallback_reason)
        finally:
            _clear_planner_env()

    def test_valid_action_returns_model_plan(self):
        _clear_planner_env()
        os.environ.update(self._cfg())
        try:
            tool, agent = _known_tool_and_agent()
            planner = ModelPlanner(fallback=RulePlanner(), client_factory=lambda: _mock_client(_valid_model_response(tool, agent)))
            plan = planner.plan("帮我建一门《数据结构》", {})
            self.assertEqual(plan.planner, "model")
            self.assertIsNone(plan.fallback_reason)
            self.assertEqual(plan.kind, "action")
            self.assertEqual(plan.tool, tool)
            self.assertEqual(plan.agent, agent)
        finally:
            _clear_planner_env()

    def test_valid_clarify_returns_model_clarify(self):
        _clear_planner_env()
        os.environ.update(self._cfg())
        try:
            content = json.dumps({"kind": "clarify", "reply": "要查哪门课的考试？", "confidence": 0.4, "reason": "缺课程名"})
            planner = ModelPlanner(fallback=RulePlanner(), client_factory=lambda: _mock_client(content))
            plan = planner.plan("有哪些考试", {})
            self.assertEqual(plan.kind, "clarify")
            self.assertIn("哪门课", plan.reply)
            self.assertEqual(plan.planner, "model")
        finally:
            _clear_planner_env()


class AgentEvalEndpointTest(unittest.TestCase):
    """/api/agent/eval/plan 在 rule 模式下跑通 agent_cases.json。"""

    def test_rule_mode_all_pass(self):
        _clear_planner_env()
        from app.eval.agent_eval import run as run_plan_eval

        report = run_plan_eval()
        self.assertGreaterEqual(report["total"], 20)
        self.assertEqual(report["failed"], 0, "rule 模式下 agent_cases 应全绿")
        self.assertEqual(report["passed"], report["total"])

    def test_keyword_filter(self):
        _clear_planner_env()
        from app.eval.agent_eval import run as run_plan_eval

        report = run_plan_eval("workbench")
        self.assertGreater(report["total"], 0)
        for row in report["rows"]:
            self.assertIn("workbench", row["id"])
        self.assertEqual(report["failed"], 0)

    def test_endpoint_registered(self):
        _clear_planner_env()
        from app.main import app as fastapi_app

        paths = {getattr(r, "path", "") for r in fastapi_app.routes}
        self.assertIn("/api/agent/eval/plan", paths)


class _FakePlanner:
    """可编排的 Planner 替身：记录调用次数，返回预设 Plan。"""

    name = "fake"

    def __init__(self, result: Plan):
        self.result = result
        self.calls: list[str] = []

    def plan(self, text: str, context: dict) -> Plan:
        self.calls.append(text)
        return self.result


class HybridPlannerTest(unittest.TestCase):
    """两段式路由：规则命中不调模型；规则 miss 才调模型；模型回退保留规则 help。"""

    def setUp(self):
        _clear_planner_env()

    def test_rule_hit_does_not_call_model(self):
        from app.graph.planner import HybridPlanner

        rule = _FakePlanner(Plan(kind="action", tool="course.list", agent="course-builder", args={}))
        model = _FakePlanner(Plan(kind="action", tool="x", agent="y", args={}))
        plan = HybridPlanner(rule=rule, model=model).plan("现在有哪些课程", {})
        self.assertEqual(plan.tool, "course.list")
        self.assertEqual(model.calls, [])

    def test_rule_miss_adopts_model_action(self):
        from app.graph.planner import HybridPlanner

        rule = _FakePlanner(Plan(kind="help", reply="没听懂"))
        model = _FakePlanner(
            Plan(kind="action", tool="course.list", agent="course-builder", args={}, confidence=0.8)
        )
        plan = HybridPlanner(rule=rule, model=model).plan("随便说点什么", {})
        self.assertEqual(plan.kind, "action")
        self.assertEqual(plan.tool, "course.list")
        self.assertEqual(plan.reason, "两段式路由·第二段模型分类")
        self.assertEqual(model.calls, ["随便说点什么"])

    def test_rule_miss_model_fallback_keeps_rule_help(self):
        from app.graph.planner import HybridPlanner

        rule = _FakePlanner(Plan(kind="help", reply="没听懂"))
        model = _FakePlanner(
            Plan(kind="help", reply="没听懂", fallback_reason="planner not configured")
        )
        plan = HybridPlanner(rule=rule, model=model).plan("随便说点什么", {})
        self.assertEqual(plan.kind, "help")
        self.assertEqual(plan.reply, "没听懂")

    def test_rule_miss_model_help_without_fallback_keeps_rule_help(self):
        from app.graph.planner import HybridPlanner

        rule = _FakePlanner(Plan(kind="help", reply="规则没接"))
        model = _FakePlanner(Plan(kind="help", reply="模型也不知道"))
        plan = HybridPlanner(rule=rule, model=model).plan("随便说点什么", {})
        self.assertEqual(plan.reply, "规则没接")

    def test_hybrid_mode_returns_hybrid_planner(self):
        os.environ["PLANNER_MODE"] = "hybrid"
        try:
            from app.graph.planner import HybridPlanner

            self.assertIsInstance(get_planner(), HybridPlanner)
        finally:
            _clear_planner_env()


if __name__ == "__main__":
    unittest.main()
