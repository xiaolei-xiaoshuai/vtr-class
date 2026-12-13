"""Bot 间交接（coordinate_bots）：A 把自包含任务书派给 B，B 用自己的身份执行，结果定向回流。

与群 @ 的区别（见 docs/bot-mode/ADR-001-bot-mode-decisions.md D3/D4）：
- 群 @ 只在 B 已经在群里时有效，且一个用户回合最多一轮回复（防循环）。
- 本模块是**显式派活**：B 不必在群里，A 写一份自包含任务书（目标 + 约束 + 输入），
  B 用自己的身份（名字 / persona / soul / 绑定 agent 的领域规则 / per-Bot 模型 / 记忆开关）
  生成结果，落库到 A 的会话并以 B 的身份广播，结果定向回流给发起会话。

诚实边界：
- B 的执行是「本地模型按 B 人设生成一段回答」，不是另一个进程 / 独立 Agent CLI；
- B 的工具权限由它绑定的 agentId 决定（tool_policy），派活本身不绕开权限；
- 不接受链式接力：B 的结果不会再触发 C，防止烧钱与死循环（除非调用方显式再次派活）。
"""

from __future__ import annotations

import re
import uuid
from typing import Any

from app import bus
from app.memory import store
from app.tools.registry import ToolError


def _owner(state: dict[str, Any]) -> str:
    return str(state.get("user_id") or "")


def _resolve_bot(owner: str, target: str) -> dict[str, Any]:
    """按 botId 或名字解析目标 Bot（精确优先，名字其次）。"""
    target = str(target or "").strip()
    if not target:
        raise ToolError("请告诉我要把任务派给哪个机器人（botId 或名字）。", code=400)
    all_bots = store.list_bots(owner)
    for b in all_bots:
        if str(b.get("botId") or "") == target:
            return b
    for b in all_bots:
        if str(b.get("name") or "") == target:
            return b
    names = ", ".join(str(b.get("name") or b.get("botId") or "") for b in all_bots)
    raise ToolError(f"没有找到机器人「{target}」。可用的有：{names or '（暂无）'}。", code=404)


def _system_prompt(bot: dict[str, Any]) -> str:
    """按 B 的身份拼 system：名字 + persona + soul + 绑定 agent 的领域规则。"""
    from app.graph.bot_persona import load_agent_prompt

    name = str(bot.get("name") or "机器人")
    persona = str(bot.get("persona") or "").strip()
    soul = str(bot.get("soul") or "").strip()
    agent_prompt = load_agent_prompt(str(bot.get("agentId") or ""))
    parts = [
        f"你现在以「{name}」这个机器人的身份执行一项由另一个机器人交接来的任务。"
        "这是任务书，不是用户直接对你说话：请按任务书完成，结果要自包含、可直接交给发起方。",
    ]
    if soul:
        parts.append(f"你的长期人设（soul）：\n{soul}")
    if persona:
        parts.append(f"你的人设与职责：\n{persona}")
    if agent_prompt:
        parts.append(f"你负责的领域规则（必须遵守）：\n{agent_prompt}")
    return "\n\n".join(parts)


def _model_name(bot: dict[str, Any]) -> str:
    return str(bot.get("model") or "")


def relay_execute(args: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    """Bot 之间的多 Agent 协作：串行接力 + 防失控 + 人工接管点。

    - chain：Bot 名字/botId 的有序列表（≥2 才是接力）。
    - 每跳用 bot_handoff.execute 以该 Bot 身份执行并广播，结果作为下一跳的任务书输入。
    - max_hops（最多接力跳数）、max_rounds（最多总轮次）防失控；到顶停下交人。
    - 人工接管点：结果里出现明确「需人确认/歧义/高风险」信号就暂停，交给人（不自动继续）。
    - 绝不无人值守无限循环：到顶或需人处理即停。
    """
    chain = args.get("chain") or []
    if isinstance(chain, str):
        chain = [c.strip() for c in chain.split(",") if c.strip()]
    if not isinstance(chain, list) or len(chain) < 2:
        raise ToolError("接力需要至少两个 Bot：chain 例如「调研机器人,写作机器人」。", code=400)
    try:
        max_hops = int(args.get("maxHops") or 3)
        max_rounds = int(args.get("maxRounds") or 5)
    except (ValueError, TypeError):
        raise ToolError("maxHops / maxRounds 要是数字。", code=400)
    max_hops = max(2, min(max_hops, 10))
    max_rounds = max(1, min(max_rounds, 20))

    task = str(args.get("task") or "").strip()
    if len(task) < 4:
        raise ToolError("任务书太短，写清目标、约束和输入。", code=400)

    relays: list[dict[str, Any]] = []
    current_input = task
    paused = False
    pause_reason = ""
    stopped_by = "complete"
    seen: set[str] = set()

    for idx, target in enumerate(chain[:max_hops]):
        key = str(target).strip().lower()
        if key in seen:
            paused = True
            pause_reason = f"接力链里「{target}」重复出现，已停下交给人确认是否继续。"
            stopped_by = "human"
            break
        seen.add(key)

        hop_task = (
            f"{current_input}\n\n【接力上下文】这是第 {idx + 1} 跳；前序结果：\n"
            f"{relays[-1]['result'][:1200] if relays else '（无，你是第一跳）'}"
        ) if idx > 0 else current_input

        try:
            step = execute(
                "bot.delegate",
                {"targetBot": target, "task": hop_task,
                 "sessionId": args.get("sessionId"), "threadId": args.get("threadId")},
                state,
            )
        except ToolError as exc:
            paused = True
            pause_reason = f"第 {idx + 1} 跳「{target}」执行失败：{exc.message}；已停下交给人。"
            stopped_by = "human"
            break
        relays.append({
            "hop": idx + 1, "fromBot": step.get("fromBot"), "toBot": step.get("toBot"),
            "toBotId": step.get("toBotId"), "result": step.get("result"),
            "messageId": step.get("messageId"),
        })
        current_input = step.get("result") or ""

        # 人工接管点：结果明确要求人决策/确认就暂停，不自动继续
        if re.search(r"需要(人|您|教师)(确认|决定|决策|审批)|请(人|您|教师)(确认|决定)|歧义|高风险", str(current_input)):
            paused = True
            pause_reason = f"第 {idx + 1} 跳「{target}」的结果需要人处理，已暂停交给人。"
            stopped_by = "human"
            break
        if idx + 1 >= max_rounds:
            paused = True
            pause_reason = f"已达 max_rounds={max_rounds}，停下交给人。"
            stopped_by = "max_rounds"
            break

    if len(chain) > max_hops and not paused:
        paused = True
        pause_reason = f"接力链长度 {len(chain)} 超过 max_hops={max_hops}，其余 Bot 未执行，已停下交给人。"
        stopped_by = "max_hops"

    return {
        "relayId": f"rl_{uuid.uuid4().hex[:12]}",
        "chain": chain, "maxHops": max_hops, "maxRounds": max_rounds,
        "relays": relays, "hops": len(relays),
        "paused": paused, "pauseReason": pause_reason, "stoppedBy": stopped_by,
        "sessionId": str(args.get("sessionId") or state.get("session_id") or ""),
    }


def execute(tool_name: str, args: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    """由主图在遇到 bot.delegate 时调用；返回结构化结果供主图组织回复。"""
    from app import llm

    owner = _owner(state)
    target = str(args.get("targetBot") or args.get("targetBotId") or "").strip()
    task = str(args.get("task") or args.get("brief") or "").strip()
    if len(task) < 4:
        raise ToolError("任务书太短。请写清楚目标、约束和需要的输入（自包含，B 看不到 A 的对话）。", code=400)

    bot = _resolve_bot(owner, target)
    if bot.get("active") is False:
        raise ToolError(f"机器人「{bot.get('name')}」当前未启用。", code=400)

    system = _system_prompt(bot)
    user_text = (
        f"【任务书】\n{task}\n\n"
        f"请直接给出完成结果（不要复述任务书，不要说「我无法访问」），"
        f"结果需自包含，便于发起方直接使用。"
    )
    model_name = _model_name(bot)
    try:
        text, _ = llm.chat(
            [{"role": "system", "content": system}, {"role": "user", "content": user_text}],
            max_tokens=900,
            model_name=model_name,
        )
    except llm.ModelUnavailable as exc:
        raise ToolError(f"机器人「{bot.get('name')}」执行失败（模型不可用）：{exc}", code=503, retryable=True) from exc

    session_id = str(args.get("sessionId") or state.get("session_id") or "")
    thread_id = str(args.get("threadId") or state.get("thread_id") or "")
    run_id = str(state.get("run_id") or f"handoff_{uuid.uuid4().hex[:12]}")
    bot_id = str(bot.get("botId") or "")

    # 结果落库到发起会话，以 B 的身份；前端据此渲染 B 的头像/名字
    message = store.save_message(
        session_id, owner, "assistant", text, run_id,
        sender_id=bot_id,
        sender_name=str(bot.get("name") or "机器人"),
        sender_type="bot",
        thread_id=thread_id,
    )
    bus.publish_message(session_id, owner, {"event": "message", **message})

    return {
        "handoffId": f"hd_{uuid.uuid4().hex[:12]}",
        "fromBot": str(state.get("bot_name") or "主智能体"),
        "toBot": str(bot.get("name") or bot_id),
        "toBotId": bot_id,
        "model": model_name or "default",
        "task": task,
        "result": text,
        "sessionId": session_id,
        "messageId": message.get("messageId") or "",
    }
