"""子 Agent 通用装配器。

读 YAML 配置 → 构建一个"可执行任务"的 callable。
子 Agent 只执行、只回结构化 TaskResult，不对话、禁止互相调用。

主 Agent 通过 `run_sub_agent(brief)` 派发；
brief 是 TaskBrief（含 task_id / goal / inputs / risk_ceiling / needs_confirmation / confirmed），
返回 TaskResult（含 status / data / tool_calls / errors / needs_confirmation / usage）。

P7 起所有工具调用（只读批、DAG 节点、动态扇出、确认后的写操作）都走这里，
所以白名单、角色、scopes、max_tokens、max_iterations 对每一条路径都生效。

接 LLM 后，这里加"模型决策"段；当前用规则 + 工具调用。
"""
from __future__ import annotations

import time
from typing import Any, Callable

from app.graph.contracts import TaskBrief, TaskResult
from app.guard.policy import clamp_risk, needs_confirmation
from app.guard.tool_policy import (
    load_agent_config,
    max_iterations,
    max_tokens,
    max_tool_calls,
    roles_allowed,
    scopes_allowed,
    timeout_ms,
    tool_allowed,
)
from app.memory import store
from app.tools.registry import ToolError, call_tool, get_tool, missing_required, normalize_args
from app.usage.tokens import METHOD, estimate_payload

# 这些字段可能是本地路径 / 文件内容，不参与 token 估算，也不进任务记录
_OPAQUE_KEYS = ("filePath", "fileContent")


def build_plan(brief: TaskBrief, inputs: dict[str, Any]) -> list[dict[str, Any]]:
    """根据 goal + inputs 生成执行计划（不超过 graph.max_iterations）。"""
    risk = brief.risk_ceiling
    steps: list[dict[str, Any]] = []
    if brief.needs_confirmation and risk != "R0":
        steps.append({"id": "1", "title": "理解需求并确定要调用的能力", "kind": "think", "risk": "R0"})
        steps.append({"id": "2", "title": brief.goal, "kind": "write", "risk": risk, "tool": "act"})
        steps.append({"id": "3", "title": "回读校验结果", "kind": "verify", "risk": "R0"})
    else:
        steps.append({"id": "1", "title": brief.goal, "kind": "read", "risk": "R0", "tool": "act"})
    return steps[: max_iterations(brief.agent_id)]


def run_sub_agent(
    brief: TaskBrief,
    inputs: dict[str, Any] | None = None,
    token: str = "",
    on_event: Callable[[dict[str, Any]], None] | None = None,
) -> TaskResult:
    """执行一个子 Agent 任务，返回结构化 TaskResult。

    子 Agent 不对话：on_event 仅用于把过程事件透传给主 Agent（供 SSE 转发）。
    """
    started = time.perf_counter()
    inputs = inputs or brief.inputs or {}
    prompt_tokens = _prompt_tokens(brief, inputs)

    def finish(result: TaskResult, spec: Any = None, risk: str = "R0") -> TaskResult:
        return _record(brief, spec, risk, result, started, prompt_tokens, on_event)

    tool_name = inputs.get("tool")
    if not tool_name:
        return finish(
            TaskResult(
                task_id=brief.task_id,
                status="FAILED",
                summary="缺少 tool 字段",
                errors=[{"message": "inputs.tool 必填"}],
            )
        )

    try:
        spec = get_tool(tool_name)
    except ToolError as exc:
        return finish(
            TaskResult(
                task_id=brief.task_id,
                status="FAILED",
                summary=exc.message,
                errors=[{"message": exc.message, "code": exc.code, "retryable": exc.retryable}],
            )
        )

    # 配置生效：白名单 → 角色 → scopes。写操作也要先拦，不能先弹确认卡再失败。
    ok, reason = tool_allowed(brief.agent_id, spec.name)
    if ok:
        ok, reason = roles_allowed(brief.agent_id, token)
    if ok:
        ok, reason = scopes_allowed(brief.agent_id, token)
    if not ok:
        return finish(
            TaskResult(
                task_id=brief.task_id,
                status="FAILED",
                summary=reason,
                errors=[{"message": reason, "code": 403, "retryable": False}],
            ),
            spec,
        )

    risk = clamp_risk(spec.risk, brief.risk_ceiling)
    if needs_confirmation(risk) and not brief.confirmed:
        # 写操作：需要主 Agent 统一确认；未确认不碰 VTR
        return finish(
            TaskResult(
                task_id=brief.task_id,
                status="NEEDS_CONFIRM",
                summary=f"子 Agent {brief.agent_id} 准备执行 {tool_name}（{brief.goal}）",
                data={"tool": tool_name, "args": _public_inputs(inputs)},
                needs_confirmation=[
                    {
                        "tool": tool_name,
                        "args": _public_inputs(inputs),
                        "risk": risk,
                        "goal": brief.goal,
                    }
                ],
            ),
            spec,
            risk,
        )

    # graph.max_iterations：当前一次任务只执行一次工具调用；配置非法时直接拒绝，防止未来加循环后失控
    iterations = max_iterations(brief.agent_id)
    if iterations < 1:
        reason = f"子 Agent {brief.agent_id} 的 graph.max_iterations 小于 1，无法执行"
        return finish(
            TaskResult(
                task_id=brief.task_id,
                status="FAILED",
                summary=reason,
                errors=[{"message": reason, "code": 400, "retryable": False}],
            ),
            spec,
            risk,
        )

    # policy.max_tokens：同一个 run + agent 的累计估算预算（没有模型，按字符估算）
    limit = max_tokens(brief.agent_id)
    used = store.tokens_for_agent(brief.run_id, brief.agent_id)
    if limit and used >= limit:
        reason = (
            f"子 Agent {brief.agent_id} 本轮已用约 {used} tokens，"
            f"超过配置上限 {limit}（估算，不是供应商计费）"
        )
        return finish(
            TaskResult(
                task_id=brief.task_id,
                status="FAILED",
                summary=reason,
                errors=[{"message": reason, "code": 429, "retryable": False}],
            ),
            spec,
            risk,
        )

    result = _execute(brief, spec, inputs, token, on_event)
    return finish(result, spec, risk)


def _execute(
    brief: TaskBrief,
    spec: Any,
    args: dict[str, Any],
    token: str,
    on_event: Callable[[dict[str, Any]], None] | None,
) -> TaskResult:
    args = normalize_args(spec, args)
    missing = missing_required(spec, args)
    if missing:
        return TaskResult(
            task_id=brief.task_id,
            status="FAILED",
            summary=f"缺少参数：{'、'.join(missing)}",
            errors=[{"message": f"缺少参数 {'、'.join(missing)}"}],
        )

    if on_event:
        on_event({"event": "tool_start", "tool": spec.name, "args": _public_inputs(args), "risk": spec.risk})

    try:
        data = call_tool(spec, args, token)
    except ToolError as exc:
        if on_event:
            on_event({"event": "tool_result", "tool": spec.name, "ok": False, "message": exc.message})
        return TaskResult(
            task_id=brief.task_id,
            status="FAILED",
            summary=f"子 Agent 调用 {spec.name} 失败：{exc.message}",
            errors=[{"message": exc.message, "code": exc.code, "retryable": exc.retryable}],
        )

    if on_event:
        on_event({"event": "tool_result", "tool": spec.name, "ok": True, "data": data})

    return TaskResult(
        task_id=brief.task_id,
        status="DONE",
        summary=f"子 Agent {brief.agent_id} 已完成 {brief.goal}",
        data={"tool": spec.name, "result": data},
        tool_calls=[{"tool": spec.name, "args": _public_inputs(args), "result": data}],
    )


def _public_inputs(args: dict[str, Any]) -> dict[str, Any]:
    """任务记录 / 事件里不出现服务器本地路径和文件内容。"""
    return {k: v for k, v in (args or {}).items() if not str(k).startswith("_") and k not in _OPAQUE_KEYS}


def _prompt_tokens(brief: TaskBrief, inputs: dict[str, Any]) -> int:
    return estimate_payload({"goal": brief.goal, "inputs": _public_inputs(inputs)})


def _record(
    brief: TaskBrief,
    spec: Any,
    risk: str,
    result: TaskResult,
    started: float,
    prompt_tokens: int,
    on_event: Callable[[dict[str, Any]], None] | None,
) -> TaskResult:
    """给任务补上估算用量，并写入 sub_agent_task（有 run_id 才落库）。"""
    completion_tokens = estimate_payload(result.data)
    total = prompt_tokens + completion_tokens
    ms = int((time.perf_counter() - started) * 1000)
    result.usage = {
        "promptTokens": prompt_tokens,
        "completionTokens": completion_tokens,
        "totalTokens": total,
        "method": METHOD,
        "estimated": True,
        "ms": ms,
    }
    if spec is not None and brief.run_id:
        store.record_sub_agent_task(
            task_id=brief.task_id,
            run_id=brief.run_id,
            session_id=brief.session_id,
            agent_id=brief.agent_id,
            tool=spec.name,
            goal=brief.goal,
            status=result.status,
            risk=risk,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total,
            method=METHOD,
            ms=ms,
            error="；".join(str(e.get("message") or "") for e in result.errors),
        )
    if on_event:
        on_event(
            {
                "event": "sub_task",
                "taskId": brief.task_id,
                "agentId": brief.agent_id,
                "tool": getattr(spec, "name", "") if spec is not None else "",
                "status": result.status,
                "risk": risk,
                "tokens": total,
                "ms": ms,
                "method": METHOD,
            }
        )
    return result


def dispatch(
    briefs: list[TaskBrief],
    token: str,
    on_event: Callable[[dict[str, Any]], None] | None = None,
) -> list[TaskResult]:
    """主 Agent 并发派发多个子任务。

    只读任务彼此独立，可以真并发（几路 VTR 查询并行拿到结果，总耗时取最慢那个）；
    需要确认的写任务只是"登记意图"，不碰 VTR，也可以并发登记。
    返回顺序与 briefs 一致，主 Agent 汇总时不依赖完成顺序。

    policy.timeout_ms：超时任务标记 TIMEOUT 并返回。底层 HTTP 线程没法安全掐断，
    这里只停止等待、不假装取消成功；记录会保留 TIMEOUT，后到的完成结果不会覆盖它。
    """
    if not briefs:
        return []

    # policy.max_tool_calls：同一个子 Agent 一次最多接这么多任务
    remaining: dict[str, int] = {}
    runnable: list[TaskBrief] = []
    results: list[TaskResult | None] = [None] * len(briefs)
    for index, brief in enumerate(briefs):
        if brief.agent_id not in remaining:
            remaining[brief.agent_id] = max_tool_calls(brief.agent_id)
        if remaining[brief.agent_id] <= 0:
            results[index] = TaskResult(
                task_id=brief.task_id,
                status="FAILED",
                summary=f"子 Agent {brief.agent_id} 超过单次任务上限（max_tool_calls）",
                errors=[{"message": "超出 max_tool_calls", "code": 429, "retryable": False}],
            )
            continue
        remaining[brief.agent_id] -= 1
        runnable.append(brief)

    if not runnable:
        return [r for r in results if r is not None]
    if len(runnable) == 1 and len(briefs) == 1:
        return [run_sub_agent(runnable[0], token=token, on_event=on_event)]

    from concurrent.futures import ThreadPoolExecutor, wait

    positions = [i for i, r in enumerate(results) if r is None]
    pool = ThreadPoolExecutor(max_workers=min(4, len(runnable)), thread_name_prefix="subagent")
    futures = {
        pool.submit(run_sub_agent, brief, None, token, on_event): positions[offset]
        for offset, brief in enumerate(runnable)
    }
    # 每个任务各自的超时；没有配置就不设截止时间
    deadlines = {
        future: (time.monotonic() + timeout_ms(briefs[index].agent_id) / 1000.0)
        if timeout_ms(briefs[index].agent_id)
        else None
        for future, index in futures.items()
    }
    pending = set(futures)
    abandoned = False
    while pending:
        now = time.monotonic()
        limits = [deadlines[f] for f in pending if deadlines[f] is not None]
        timeout = max(0.0, min(limits) - now) if limits else None
        done, _ = wait(pending, timeout=timeout)
        if not done:
            for future in list(pending):
                deadline = deadlines[future]
                if deadline is None or deadline > time.monotonic():
                    continue
                index = futures[future]
                brief = briefs[index]
                ms = int(timeout_ms(brief.agent_id) or 0)
                results[index] = TaskResult(
                    task_id=brief.task_id,
                    status="TIMEOUT",
                    summary=f"子 Agent {brief.agent_id} 超时（{round(ms / 1000, 1)}s），已停止等待",
                    errors=[
                        {
                            "message": "已停止等待，底层请求可能仍在收尾（不能假装取消成功）",
                            "code": 504,
                            "retryable": True,
                        }
                    ],
                    usage={"totalTokens": 0, "method": METHOD, "estimated": True, "ms": ms},
                )
                _record_timeout(brief, results[index], ms)
                pending.discard(future)
                abandoned = True
            continue
        for future in done:
            pending.discard(future)
            index = futures[future]
            try:
                results[index] = future.result()
            except Exception as exc:  # noqa: BLE001 - 单个子任务崩了不能拖垮整批
                results[index] = TaskResult(
                    task_id=briefs[index].task_id,
                    status="FAILED",
                    summary=f"子 Agent 执行异常：{exc}",
                    errors=[{"message": str(exc)}],
                )
    # 有超时就不等遗留线程收尾；没有超时正常关闭
    pool.shutdown(wait=not abandoned)
    return [r for r in results if r is not None]


def _record_timeout(brief: TaskBrief, result: TaskResult, ms: int) -> None:
    if not brief.run_id:
        return
    store.record_sub_agent_task(
        task_id=brief.task_id,
        run_id=brief.run_id,
        session_id=brief.session_id,
        agent_id=brief.agent_id,
        tool=str((brief.inputs or {}).get("tool") or ""),
        goal=brief.goal,
        status="TIMEOUT",
        risk=brief.risk_ceiling,
        prompt_tokens=0,
        completion_tokens=0,
        total_tokens=0,
        method=METHOD,
        ms=ms,
        error=result.summary,
    )
