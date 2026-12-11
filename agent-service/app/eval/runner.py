"""P5：路由评测 runner。

用法：
    .venv/bin/python -m app.eval.runner            # 人读输出
    .venv/bin/python -m app.eval.runner --json     # 机器读
    .venv/bin/python -m app.eval.runner -k retrieve  # 只跑 id 命中的用例

语料在 `evals/router_cases.json`，只校验 kind / tool / 少量 args 关键字段。
它不依赖 VTR 服务，也不调用模型，因此可以进 CI。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from app.routing.router import route

CASES_PATH = Path(__file__).resolve().parents[2] / "evals" / "router_cases.json"


def load_cases() -> list[dict[str, Any]]:
    payload = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    return list(payload.get("cases") or [])


def _mismatches(case: dict[str, Any], result: dict[str, Any]) -> list[str]:
    expect = case.get("expect") or {}
    problems: list[str] = []
    for key in ("kind", "tool"):
        if key in expect and result.get(key) != expect[key]:
            problems.append(f"{key}: 期望 {expect[key]!r}，实际 {result.get(key)!r}")
    if "not_tool" in expect and result.get("tool") == expect["not_tool"]:
        problems.append(f"tool: 不应该命中 {expect['not_tool']!r}")
    for key, value in (expect.get("args") or {}).items():
        actual = (result.get("args") or {}).get(key)
        if actual != value:
            problems.append(f"args.{key}: 期望 {value!r}，实际 {actual!r}")
    return problems


def run(keyword: str | None = None) -> dict[str, Any]:
    cases = load_cases()
    if keyword:
        cases = [c for c in cases if keyword in c.get("id", "")]
    rows: list[dict[str, Any]] = []
    failed = 0
    for case in cases:
        result = route(
            case.get("input", ""),
            case.get("attachments") or [],
            role=case.get("role"),
        )
        problems = _mismatches(case, result)
        # clarify / help 等没有 tool 的结果，把回复摘要带上，方便人读
        reply = result.get("reply")
        if reply:
            problems = [p if not p.startswith("tool:") else p for p in problems]
        ok = not problems
        if not ok:
            failed += 1
        rows.append(
            {
                "id": case.get("id"),
                "input": case.get("input"),
                "expect": case.get("expect"),
                "actual": {"kind": result.get("kind"), "tool": result.get("tool"), "args": result.get("args")},
                "ok": ok,
                "problems": problems,
            }
        )
    return {"total": len(rows), "passed": len(rows) - failed, "failed": failed, "cases": rows}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="路由评测 runner")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("-k", "--keyword", default=None, help="只跑 id 含该关键词的用例")
    args = parser.parse_args(argv)
    report = run(args.keyword)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"路由评测：{report['passed']}/{report['total']} 通过，{report['failed']} 失败")
        for case in report["cases"]:
            if case["ok"]:
                continue
            print(f"\n❌ {case['id']}：{case['input']}")
            for problem in case["problems"]:
                print(f"   · {problem}")
    return 0 if report["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
