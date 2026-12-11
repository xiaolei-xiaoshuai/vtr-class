"""任务图（DAG）调度器：主 Agent 派发的最小内核。

这里只做一件事：把"一批有依赖的只读任务"按图跑完。

规则（刻意写死，宁可简单）：
  1. 只发"依赖全部完成"的节点；
  2. 一批最多 max_parallel 个，线程池并发；
  3. 任一节点失败 → 它和它的所有下游标 BLOCKED，不再执行；
  4. 产物按节点 id 注册，下游通过 deps 引用；
  5. 写操作（risk != R0）不允许进图：写必须单发 + 用户确认。

阶段一不做：模型拆图、文件解析节点、写节点编排。
阶段一点五（本节）：单个节点失败可重试一次（仅限 retryable），节点可"跑完再长出新节点"（动态扇出）。
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any, Callable

from app.tools.registry import ToolError, call_tool, get_tool

# 一张只读任务图的总预算：用完就封车，不再往池子里塞新节点。
# 为什么不设单节点超时：线程池里的 httpx 调用没法从外面掐断，硬设"超时"只会让节点假装结束、
# 线程还在跑。总预算至少能保证"图不会无限期挡住 SSE"。
DEFAULT_BUDGET_MS = 60_000


@dataclass
class DagNode:
    """图里的一个节点：要么调一个工具，要么只做汇总（compose）。"""

    id: str
    goal: str
    kind: str = "tool"  # tool | compose
    tool: str | None = None
    args: dict[str, Any] = field(default_factory=dict)
    deps: list[str] = field(default_factory=list)
    risk: str = "R0"
    # 动态扇出：节点跑完后用产物生成新节点（例如"课程列表 → 每门课一个读取节点"）
    expand: Callable[[Any], list["DagNode"]] | None = None


@dataclass
class DagOutcome:
    ok: bool
    artifacts: dict[str, dict[str, Any]]
    results: list[dict[str, Any]]
    blocked: dict[str, str]
    elapsed_ms: int


def _children(nodes: list[DagNode]) -> dict[str, list[str]]:
    kids: dict[str, list[str]] = {n.id: [] for n in nodes}
    for n in nodes:
        for dep in n.deps:
            kids.setdefault(dep, []).append(n.id)
    return kids


def _assert_acyclic(nodes: list[DagNode]) -> None:
    state: dict[str, int] = {}  # 0=未访问 1=访问中 2=完成
    by_id = {n.id: n for n in nodes}

    def visit(node_id: str) -> None:
        mark = state.get(node_id, 0)
        if mark == 1:
            raise ValueError(f"任务图有环：{node_id}")
        if mark == 2:
            return
        state[node_id] = 1
        for dep in by_id[node_id].deps:
            visit(dep)
        state[node_id] = 2

    for n in nodes:
        visit(n.id)


def node_desc(n: DagNode) -> dict[str, Any]:
    return {
        "id": n.id,
        "goal": n.goal,
        "tool": n.tool or "compose",
        "kind": n.kind,
        "deps": n.deps,
        "risk": n.risk,
    }


def _summarize(data: Any) -> str:
    """给产物一句人能看懂的摘要（只用于日志/回复，不参与判断）。"""
    if isinstance(data, list):
        return f"{len(data)} 条"
    if isinstance(data, dict):
        for key in ("list", "records", "items", "rows"):
            if isinstance(data.get(key), list):
                return f"{len(data[key])} 条"
        title = data.get("courseName") or data.get("title") or data.get("name")
        if title:
            return str(title)
        return f"{len(data)} 个字段"
    return "已返回"


def _exec_node(
    node: DagNode,
    artifacts: dict[str, dict[str, Any]],
    token: str,
    runner: Callable[[Any], Any] | None = None,
    run_id: str = "",
    session_id: str = "",
    attempt: int = 1,
) -> dict[str, Any]:
    """执行一个节点。返回统一结构，失败也返回（不抛），由调度器决定阻断。

    `runner` 存在时，节点不再直接 call_tool，而是构造 TaskBrief 交给子 Agent 执行；
    这样 DAG / 动态扇出与主图走同一条协作协议，白名单、角色、预算、任务记录都生效。
    """
    started = time.perf_counter()

    if node.kind == "compose":
        sources = {dep: (artifacts.get(dep) or {}).get("data") for dep in node.deps}
        return {
            "ok": True,
            "nodeId": node.id,
            "kind": "compose",
            "tool": "compose",
            "data": sources,
            "summary": "汇总 " + "、".join(node.deps),
            "ms": int((time.perf_counter() - started) * 1000),
        }

    if not node.tool:
        return {"ok": False, "nodeId": node.id, "error": "节点缺少 tool", "ms": 0}

    if runner is not None:
        from app.graph.contracts import TaskBrief

        try:
            spec = get_tool(node.tool)
            task_id = f"dag:{node.id}" if not run_id else f"dag:{run_id}:{node.id}"
            if attempt > 1:
                task_id += f"#r{attempt}"
            result = runner(
                TaskBrief(
                    task_id=task_id,
                    agent_id=spec.agent or "course-builder",
                    goal=node.goal,
                    inputs={"tool": node.tool, **(node.args or {})},
                    risk_ceiling="R0",
                    needs_confirmation=False,
                    run_id=run_id,
                    session_id=session_id,
                )
            )
        except Exception as exc:  # noqa: BLE001 - 单个节点的意外不能拖垮整张图
            return {
                "ok": False,
                "nodeId": node.id,
                "tool": node.tool,
                "error": f"{type(exc).__name__}: {exc}",
                "ms": int((time.perf_counter() - started) * 1000),
            }

        if result.status == "DONE":
            data = (result.data or {}).get("result")
            return {
                "ok": True,
                "nodeId": node.id,
                "kind": "tool",
                "tool": node.tool,
                "data": data,
                "summary": _summarize(data),
                "ms": int((time.perf_counter() - started) * 1000),
            }
        error = (result.errors or [{}])[0]
        return {
            "ok": False,
            "nodeId": node.id,
            "tool": node.tool,
            "error": error.get("message") or result.summary,
            "retryable": bool(error.get("retryable")),
            "status": result.status,
            "ms": int((time.perf_counter() - started) * 1000),
        }

    try:
        spec = get_tool(node.tool)
        data = call_tool(spec, node.args, token)
    except ToolError as exc:
        return {
            "ok": False,
            "nodeId": node.id,
            "tool": node.tool,
            "error": exc.message,
            "retryable": exc.retryable,
            "ms": int((time.perf_counter() - started) * 1000),
        }
    except Exception as exc:  # noqa: BLE001 - 单个节点的意外不能拖垮整张图
        return {
            "ok": False,
            "nodeId": node.id,
            "tool": node.tool,
            "error": f"{type(exc).__name__}: {exc}",
            "ms": int((time.perf_counter() - started) * 1000),
        }

    return {
        "ok": True,
        "nodeId": node.id,
        "kind": "tool",
        "tool": node.tool,
        "data": data,
        "summary": _summarize(data),
        "ms": int((time.perf_counter() - started) * 1000),
    }


def run_dag(
    nodes: list[DagNode],
    token: str,
    on_event: Callable[[dict[str, Any]], None] | None = None,
    max_parallel: int = 3,
    budget_ms: int | None = DEFAULT_BUDGET_MS,
    runner: Callable[[Any], Any] | None = None,
    run_id: str = "",
    session_id: str = "",
) -> DagOutcome:
    """按依赖图执行；返回产物、结果和阻断原因。

    `budget_ms`：整张图的时间预算。超了不再发新节点，剩余节点标 BLOCKED（已经在跑的那一批照常收尾）。
    `runner`：子 Agent 执行器；传了以后每个 tool 节点都走 TaskBrief → TaskResult。
    """
    emit = on_event or (lambda _e: None)
    by_id = {n.id: n for n in nodes}

    for node in nodes:
        for dep in node.deps:
            if dep not in by_id:
                raise ValueError(f"节点 {node.id} 依赖了不存在的节点 {dep}")
    _assert_acyclic(nodes)

    kids = _children(nodes)
    started = time.perf_counter()
    artifacts: dict[str, dict[str, Any]] = {}
    results: list[dict[str, Any]] = []
    blocked: dict[str, str] = {}
    pending: dict[str, DagNode] = dict(by_id)
    attempts: dict[str, int] = {}

    emit(
        {
            "event": "dag_start",
            "nodes": [node_desc(n) for n in nodes],
            "edges": [[d, n.id] for n in nodes for d in n.deps],
            "maxParallel": max_parallel,
            "budgetMs": budget_ms,
        }
    )

    def expand_node(node: DagNode, res: dict[str, Any]) -> None:
        """动态扇出：用已完成节点的产物生成新节点，插进待执行队列。"""
        try:
            extra = node.expand(res.get("data")) if node.expand else []
            extra = extra or []
        except Exception as exc:  # noqa: BLE001 - 展开失败不能拖垮已完成的节点
            emit(
                {
                    "event": "dag_expand",
                    "nodeId": node.id,
                    "nodes": [],
                    "edges": [],
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
            return
        fresh = [n for n in extra if n.id not in by_id]
        for n in fresh:
            for dep in n.deps:
                if dep not in by_id:
                    raise ValueError(f"节点 {n.id} 依赖了不存在的节点 {dep}")
            by_id[n.id] = n
            nodes.append(n)
            pending[n.id] = n
            kids.setdefault(n.id, [])
        for n in fresh:
            for dep in n.deps:
                kids.setdefault(dep, []).append(n.id)
        if not fresh:
            return
        _assert_acyclic(nodes)
        emit(
            {
                "event": "dag_expand",
                "nodeId": node.id,
                "nodes": [node_desc(n) for n in fresh],
                "edges": [[d, n.id] for n in fresh for d in n.deps],
            }
        )

    def block_subtree(node_id: str, reason: str) -> None:
        """把某个节点的整棵下游标成 BLOCKED（下游不再执行）。"""
        queue = list(kids.get(node_id, []))
        while queue:
            cur = queue.pop(0)
            if cur in pending:
                pending.pop(cur, None)
                blocked[cur] = f"上游 {node_id} 失败"
                emit({"event": "node_blocked", "nodeId": cur, "reason": blocked[cur]})
                queue.extend(kids.get(cur, []))

    with ThreadPoolExecutor(max_workers=max(1, max_parallel), thread_name_prefix="dag") as pool:
        while pending:
            if budget_ms is not None:
                spent = int((time.perf_counter() - started) * 1000)
                if spent > budget_ms:
                    reason = f"任务图超出总预算（{budget_ms / 1000:.0f}s），未执行"
                    for node in list(pending.values()):
                        blocked[node.id] = reason
                        emit({"event": "node_blocked", "nodeId": node.id, "reason": reason})
                        pending.pop(node.id, None)
                    break

            ready = [n for n in nodes if n.id in pending and all(d in artifacts for d in n.deps)]
            if not ready:
                for node in list(pending.values()):
                    blocked[node.id] = "依赖未完成"
                    emit({"event": "node_blocked", "nodeId": node.id, "reason": blocked[node.id]})
                    pending.pop(node.id, None)
                break

            writes = [n for n in ready if n.risk != "R0"]
            if writes:
                # 阶段一不把写操作放进图：写必须单独走确认链路。
                node = writes[0]
                pending.pop(node.id, None)
                blocked[node.id] = "写操作不能进并发图（需要单独确认）"
                emit({"event": "node_blocked", "nodeId": node.id, "reason": blocked[node.id]})
                block_subtree(node.id, blocked[node.id])
                continue

            batch = ready[:max_parallel]
            snapshot = dict(artifacts)
            for node in batch:
                pending.pop(node.id, None)
                emit(
                    {
                        "event": "node_start",
                        "nodeId": node.id,
                        "tool": node.tool or "compose",
                        "goal": node.goal,
                        "deps": node.deps,
                    }
                )

            futures = {
                pool.submit(
                    _exec_node, node, snapshot, token, runner, run_id, session_id, 1
                ): node
                for node in batch
            }
            # 按"真正完成的顺序"报事件：谁先回来谁先 node_done，不按提交顺序假装。
            for future in as_completed(futures):
                node = futures[future]
                res = future.result()
                results.append(res)
                if res.get("ok"):
                    artifacts[node.id] = res
                    emit(
                        {
                            "event": "node_done",
                            "nodeId": node.id,
                            "tool": res.get("tool"),
                            "ok": True,
                            "ms": res.get("ms"),
                            "summary": res.get("summary"),
                        }
                    )
                    emit(
                        {
                            "event": "artifact",
                            "nodeId": node.id,
                            "tool": res.get("tool"),
                            "summary": res.get("summary"),
                            "bytes": len(repr(res.get("data"))),
                        }
                    )
                    # 先报完成，再长出下游节点：事件顺序 = 真实发生顺序。
                    if node.expand:
                        expand_node(node, res)
                else:
                    used = attempts.get(node.id, 1)
                    if res.get("retryable") and used < 2:
                        attempts[node.id] = used + 1
                        emit(
                            {
                                "event": "node_retry",
                                "nodeId": node.id,
                                "tool": res.get("tool"),
                                "attempt": used + 1,
                                "reason": str(res.get("error")),
                            }
                        )
                        retried = _exec_node(
                            node, snapshot, token, runner, run_id, session_id, attempts[node.id]
                        )
                        results.append(retried)
                        if retried.get("ok"):
                            artifacts[node.id] = retried
                            emit(
                                {
                                    "event": "node_done",
                                    "nodeId": node.id,
                                    "tool": retried.get("tool"),
                                    "ok": True,
                                    "ms": retried.get("ms"),
                                    "summary": retried.get("summary"),
                                    "retried": True,
                                }
                            )
                            continue
                        res = retried

                    blocked[node.id] = str(res.get("error"))
                    emit(
                        {
                            "event": "node_blocked",
                            "nodeId": node.id,
                            "reason": blocked[node.id],
                            "tool": res.get("tool"),
                        }
                    )
                    block_subtree(node.id, blocked[node.id])

    elapsed = int((time.perf_counter() - started) * 1000)
    ok = not blocked
    emit(
        {
            "event": "dag_done",
            "ok": ok,
            "done": len(artifacts),
            "blocked": list(blocked.keys()),
            "ms": elapsed,
            "budgetMs": budget_ms,
        }
    )
    return DagOutcome(ok=ok, artifacts=artifacts, results=results, blocked=blocked, elapsed_ms=elapsed)
