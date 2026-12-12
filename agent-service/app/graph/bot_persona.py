"""Phase 2：Bot 驱动 LLM —— 把「当前会话该由哪个 Bot 说话」解析出来，并把
Bot 的人设（persona）+ 其挂载 agent 的 system prompt 注入到模型 system prompt 里。

设计要点：
- 解析是纯读操作，任何异常都降级为「没有 bot」（保持原有单助手行为，不炸对话）。
- 单聊（会话里只有一个 bot）：该 bot 说话。
- 群聊（会话里有多个 bot）：优先被 @ 的 bot；没有 @ 时取第一个 active bot。
- persona 与 agent prompt 都为空时，返回空串，调用方不注入（零副作用）。
"""

from __future__ import annotations

import functools
from pathlib import Path
from typing import Any

from app.memory import store

_AGENTS_DIR = Path(__file__).resolve().parent.parent / "agents"


@functools.lru_cache(maxsize=64)
def load_agent_prompt(agent_id: str) -> str:
    """读 app/agents/{agent_id}.yaml 里的 prompt.system；读不到返回空串。

    只做最小 YAML 解析（取 prompt: -> system: | 的块），避免为一段文本引入依赖。
    文件缺失 / 格式异常一律返回空串，由调用方决定不注入。
    """
    if not agent_id:
        return ""
    path = _AGENTS_DIR / f"{agent_id}.yaml"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ""

    lines = text.splitlines()
    in_prompt = False
    in_system = False
    block_indent: int | None = None
    collected: list[str] = []

    for raw in lines:
        if not in_prompt:
            if raw.strip() == "prompt:":
                in_prompt = True
            continue
        if not in_system:
            stripped = raw.strip()
            if stripped == "system: |" or stripped == "system:|" or stripped.startswith("system: |"):
                in_system = True
                block_indent = None
                continue
            # prompt 段里出现新的顶层键（缩进 <= 0）说明 prompt 段结束
            if raw and not raw.startswith((" ", "\t")):
                break
            continue
        # 已在 system 块内：按缩进收集，遇到缩进回退到 prompt 层则结束
        if not raw.strip():
            collected.append("")
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if block_indent is None:
            block_indent = indent
        if indent < block_indent:
            break
        collected.append(raw[block_indent:])

    return "\n".join(collected).strip()


def resolve_session_bot(
    session_id: str,
    user_id: str,
    mention_ids: list[str] | None = None,
) -> dict[str, Any] | None:
    """解析当前会话该由哪个 Bot 说话；没有 bot 返回 None。

    返回结构：{"bot": <bot dict>, "agentPrompt": <str>}，bot dict 含
    bot_id / name / avatar / persona / agent_id / mention_name。
    """
    if not session_id:
        return None
    try:
        group = store.get_group(session_id, user_id)
    except Exception:  # noqa: BLE001 - 解析失败降级为无 bot
        return None
    if not group:
        # 首次发消息时 group 还没落库：@ 了 Bot 就直接按用户自己的 Bot 列表选，
        # 不再因为「没有群记录」而丢弃 mention。
        if not mention_ids:
            return None
        extra = store.get_bot(str(mention_ids[0]), user_id)
        if not extra or extra.get("active", True) is False:
            return None
        return {"bot": extra, "agentPrompt": load_agent_prompt(str(extra.get("agentId") or ""))}

    owner_id = group.get("ownerId") or user_id
    member_bot_ids: list[str] = []
    for m in group.get("members") or []:
        if isinstance(m, dict) and m.get("type") == "bot":
            bid = m.get("id") or m.get("botId")
            if bid:
                member_bot_ids.append(str(bid))
    # 注意：成员里没有 bot 不代表没有可说话的 Bot——单聊 @ 的 Bot 可能不在成员里，
    # 下面的「@ 补进候选」会把它们加进来，所以这里不再提前 return。

    # 拉取这些 bot 的完整记录（含 persona / agent_id），过滤掉已停用的
    bots: list[dict[str, Any]] = []
    for bid in member_bot_ids:
        try:
            bot = store.get_bot(bid, owner_id)
        except Exception:  # noqa: BLE001
            bot = None
        if bot and bot.get("active", True):
            bots.append(bot)

    # 1:1 会话（direct/friend）里 @ 了不在成员中的 Bot 时，允许按用户名解析并加入候选：
    # 单聊里没有「把谁拉进群」的动作，@ 就是明确的“让这个 Bot 说话”。
    for mid in mention_ids or []:
        if any(str(b.get("botId") or b.get("bot_id") or "") == str(mid) for b in bots):
            continue
        try:
            extra = store.get_bot(str(mid), owner_id)
        except Exception:  # noqa: BLE001
            extra = None
        if extra and extra.get("active", True):
            bots.append(extra)

    if not bots:
        return None

    chosen: dict[str, Any] | None = None
    # 群聊：优先被 @ 的 bot（store 返回驼峰 botId，兼容内部下划线 bot_id）
    for mid in mention_ids or []:
        for bot in bots:
            if str(bot.get("botId") or bot.get("bot_id") or "") == str(mid):
                chosen = bot
                break
        if chosen:
            break
    if chosen is None:
        chosen = bots[0]

    agent_prompt = load_agent_prompt(str(chosen.get("agentId") or chosen.get("agent_id") or ""))
    return {"bot": chosen, "agentPrompt": agent_prompt}


def bot_system_suffix(resolved: dict[str, Any] | None) -> str:
    """拼「你现在是 XXX」的人设段；无 bot 或无内容时返回空串。"""
    if not resolved:
        return ""
    bot = resolved.get("bot") or {}
    name = str(bot.get("name") or "").strip()
    persona = str(bot.get("persona") or "").strip()
    agent_prompt = str(resolved.get("agentPrompt") or "").strip()
    if not (name or persona or agent_prompt):
        return ""

    parts: list[str] = []
    if name:
        parts.append(f"你现在以「{name}」这个机器人的身份和用户对话，回复时保持这个身份，不要自称通用助手。")
    if persona:
        parts.append(f"你的人设与职责：\n{persona}")
    if agent_prompt:
        parts.append(f"你负责的领域规则（必须遵守）：\n{agent_prompt}")
    return "\n\n".join(parts)
