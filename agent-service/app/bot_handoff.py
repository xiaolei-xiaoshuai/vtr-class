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
