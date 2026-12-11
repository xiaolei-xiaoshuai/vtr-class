"""课程域子图：plan → gather → act → verify → finish。

当前 A2 实现：
  - 子图本身不独立运行，而是被主 Agent 通过 run_sub_agent 复用
  - 写操作在 act 前挂起，等主 Agent 统一确认（见 sub_agent.run_sub_agent）
  - 接 LLM 后，gather / verify 段可升级为模型决策

接 LLM 前的约定：
  - plan：规则生成（见 sub_agent.build_plan）
  - gather：调用 school.structure / course.list 等只读工具
  - act：调用写工具（必须经主 Agent 确认）
  - verify：写后回读（见 main_agent._verify_course / _verify_chapter）
  - finish：汇总成 TaskResult
"""
from __future__ import annotations

from typing import Any, Callable

from app.graph.contracts import TaskBrief, TaskResult
from app.graph.sub_agent import run_sub_agent, build_plan


def course_domain_subgraph(
    brief: TaskBrief,
    token: str,
    on_event: Callable[[dict[str, Any]], None] | None = None,
) -> TaskResult:
    """课程域子图入口。

    当前简化：把 brief 直接交给 run_sub_agent（它已经实现了 plan/gather/act/verify 的
    最小闭环）。接 LLM 后，这里升级为"模型决策 + 多工具调用"的完整子图。
    """
    inputs = dict(brief.inputs or {})
    # 课程域特化：把 goal 里的关键参数提取到 inputs
    if "courseName" in brief.goal and "courseName" not in inputs:
        # 从 goal 文本里抽课程名（简化：按书名号）
        import re
        m = re.search(r"《([^》]+)》", brief.goal)
        if m:
            inputs["courseName"] = m.group(1)
    return run_sub_agent(brief, inputs=inputs, token=token, on_event=on_event)
