"""主 Agent 与子 Agent 之间的契约。

两边只交换这两个结构，不靠自然语言传话。
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class TaskBrief(BaseModel):
    """主 Agent → 子 Agent。"""

    task_id: str
    agent_id: str
    goal: str
    inputs: dict[str, Any] = Field(default_factory=dict)
    constraints: dict[str, Any] = Field(default_factory=dict)
    context_refs: list[str] = Field(default_factory=list)
    risk_ceiling: Literal["R0", "R1", "R2", "R3"] = "R2"
    needs_confirmation: bool = True
    # P7：主图确认后，写任务以 confirmed=True 派发；未确认仍然返回 NEEDS_CONFIRM
    confirmed: bool = False
    # P7：任务记录与 token 预算按 run 归属；为空时只在内存里执行、不记账
    run_id: str = ""
    session_id: str = ""
    # P7：子任务超时（毫秒）。只对并发派发生效；底层 HTTP 可能仍在收尾，不假装取消成功
    timeout_ms: int | None = None


class TaskResult(BaseModel):
    """子 Agent → 主 Agent。"""

    task_id: str
    status: Literal["DONE", "PARTIAL", "NEEDS_CONFIRM", "FAILED", "TIMEOUT"]
    summary: str = ""
    data: dict[str, Any] = Field(default_factory=dict)
    artifacts: list[dict[str, Any]] = Field(default_factory=list)
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    errors: list[dict[str, Any]] = Field(default_factory=list)
    needs_confirmation: list[dict[str, Any]] = Field(default_factory=list)
    # P7：这次子任务的估算用量与耗时（method=estimate:char，不冒充供应商计费）
    usage: dict[str, Any] = Field(default_factory=dict)
