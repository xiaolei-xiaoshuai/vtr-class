"""Planner 级评测 runner（agent_eval）。

仿 `app/eval/runner.py` 的写法，但校验的是**可插拔 Planner** 的拆解结果：

    .venv/bin/python -m app.eval.agent_eval              # 人读输出
    .venv/bin/python -m app.eval.agent_eval --json       # 机器读
    .venv/bin/python -m app.eval.agent_eval -k workbench # 只跑 id 命中的用例

语料在 `evals/agent_cases.json`，期望值以规则 Planner 的当前行为为准。
默认（未配置 PLANNER_MODE/PLANNER_BASE_URL）走规则 Planner，不调模型、不打网络、
不依赖 VTR，因此可以进 CI。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

from app.graph.planner import get_planner
from app.tools.registry import load_tools

CASES_PATH = Path(__file__).resolve().parents[2] / "evals" / "agent_cases.json"


class _FrozenClock(datetime):
    """评测用的固定时钟。

    语料里有绝对日期（如 `2026-12-01 23:59`）；如果不冻结 now，这类用例过了那天就会
    变成「截止时间已过」而失败（时间炸弹）。冻结在语料写作时点附近，让评测结果可复现。
    """

    @classmethod
    def now(cls, tz: Any = None) -> "_FrozenClock":  # noqa: D401 - datetime 的签名
        return cls(2026, 11, 30, 10, 0, 0)


def load_cases() -> list[dict[str, Any]]:
    payload = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    return list(payload.get("cases") or [])


def _first_tool(plan: Any) -> str | None:
    """Plan 的首选工具：模型路径是 plan.tool；规则路径若带 steps（多写/只读批）取第一个。"""
    if plan.tool:
        return plan.tool
    if plan.steps:
        return plan.steps[0].get("tool")
    return None


def _tools_sequence(plan: Any) -> list[str]:
    """规则路径里"一张卡顺序执行"的工具序列；模型路径只有单工具。"""
    if plan.steps:
        return [s.get("tool") for s in plan.steps if s.get("tool")]
    return [plan.tool] if plan.tool else []


def _mismatches(case: dict[str, Any], plan: Any) -> list[str]:
    """只校验 expect 里出现的字段；expect 没写的字段不参与判定。"""
    expect = case.get("expect") or {}
    problems: list[str] = []

    if "kind" in expect and plan.kind != expect["kind"]:
        problems.append(f"kind: 期望 {expect['kind']!r}，实际 {plan.kind!r}")

    if "firstTool" in expect:
        actual = _first_tool(plan)
        if actual != expect["firstTool"]:
            problems.append(f"firstTool: 期望 {expect['firstTool']!r}，实际 {actual!r}")

    if "agent" in expect and plan.agent != expect["agent"]:
        problems.append(f"agent: 期望 {expect['agent']!r}，实际 {plan.agent!r}")

    if "toolsSequence" in expect:
        actual = _tools_sequence(plan)
        if actual != expect["toolsSequence"]:
            problems.append(f"toolsSequence: 期望 {expect['toolsSequence']!r}，实际 {actual!r}")

    if "clarifyContains" in expect:
        reply = plan.reply or ""
        if expect["clarifyContains"] not in reply:
            problems.append(
                f"clarifyContains: 期望回复包含 {expect['clarifyContains']!r}，实际 {reply[:60]!r}"
            )

    return problems


def run(keyword: str | None = None, context: dict[str, Any] | None = None) -> dict[str, Any]:
    """跑一遍 Planner 级评测。

    默认规则模式（不打网络）。`context` 里可带 `toolWhitelistSummary`；
    不传则自动取当前注册表（非内部工具）摘要。
    """
    planner = get_planner()
    ctx = dict(context or {})
    if "toolWhitelistSummary" not in ctx:
        tools = load_tools()
        ctx["toolWhitelistSummary"] = "、".join(
            sorted(n for n, s in tools.items() if not s.internal)
        )

    cases = load_cases()
    if keyword:
        cases = [c for c in cases if keyword in c.get("id", "")]

    rows: list[dict[str, Any]] = []
    failed = 0
    # 冻结时钟：让含绝对日期的语料可复现（见 _FrozenClock 注释）。
    with patch("app.routing.router.datetime", _FrozenClock):
        for case in cases:
            plan = planner.plan(case.get("input", ""), ctx)
            problems = _mismatches(case, plan)
            ok = not problems
            if not ok:
                failed += 1
            rows.append(
                {
                    "id": case.get("id"),
                    "input": case.get("input"),
                    "expect": case.get("expect"),
                    "actual": {
                        "kind": plan.kind,
                        "firstTool": _first_tool(plan),
                        "agent": plan.agent,
                        "toolsSequence": _tools_sequence(plan),
                        "planner": plan.planner,
                        "fallback_reason": plan.fallback_reason,
                    },
                    "ok": ok,
                    "problems": problems,
                }
            )
    return {"total": len(rows), "passed": len(rows) - failed, "failed": failed, "rows": rows}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Planner 级评测 runner")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("-k", "--keyword", default=None, help="只跑 id 含该关键词的用例")
    args = parser.parse_args(argv)
    report = run(args.keyword)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"Planner 评测：{report['passed']}/{report['total']} 通过，{report['failed']} 失败")
        for row in report["rows"]:
            if row["ok"]:
                continue
            print(f"\n❌ {row['id']}：{row['input']}")
            for problem in row["problems"]:
                print(f"   · {problem}")
    return 0 if report["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
