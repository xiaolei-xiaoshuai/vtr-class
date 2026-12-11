"""Phase 4：群聊多 Bot 协作调度。

职责边界（纯函数、零副作用，便于单测）：

1. 决定「这一条用户消息，本轮该由哪几个 Bot、按什么顺序回复」——对应方案决策 3：
   - 群里有 @：只有被 @ 的 Bot 回复，按 @ 在消息里出现的顺序（``@A @B`` → A 再 B）。
   - 群里没有 @：由群默认 Bot 回复（第一个 active Bot）。
   - @ 到了不存在的名字 / 有歧义：不猜，把错误交给前端反问（决策 2）。

2. 防循环——对应方案决策 4：
   - 默认**不链式**：一个用户回合最多一轮 Bot 回复；Bot 回复里即使又 @ 了别的 Bot，
     也不再继续触发，避免烧钱与死循环。
   - 需要链式时必须显式 ``allow_chain=True``（单独开关），且由调用方限制最大轮数。

3. 确认卡归属——对应方案决策 6：
   - Bot 的写操作确认卡归属「发起 @ 的那个用户」；群聊里其他成员不能代确认。
   - 本模块只提供判定工具 ``can_confirm``，真正的确认闸门在 store / API 层。

设计原则：本模块不 import store / bus，也不做任何 IO；输入是已经查好的
bot 列表与 mention 解析结果，输出是纯数据结构，方便在任何层复用与测试。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

# 一个用户回合里，Bot 之间允许的最大链式深度（含首轮）。默认 1 = 不链式。
DEFAULT_MAX_CHAIN_DEPTH = 1


@dataclass
class ReplyPlan:
    """本轮回复计划。

    Attributes:
        bot_ids: 按顺序要回复的 Bot id 列表（已去重）。
        bots: 与 ``bot_ids`` 一一对应的 bot dict。
        errors: mention 解析错误（不存在 / 歧义），供前端反问，不影响主流程。
        chained: 是否由「Bot 回复里 @ 别的 Bot」触发（True 表示链式轮次）。
        depth: 当前链式深度（用户首轮为 0）。
    """

    bot_ids: list[str] = field(default_factory=list)
    bots: list[dict[str, Any]] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)
    chained: bool = False
    depth: int = 0

    @property
    def empty(self) -> bool:
        return not self.bot_ids

    def to_dict(self) -> dict[str, Any]:
        return {
            "botIds": list(self.bot_ids),
            "bots": list(self.bots),
            "errors": list(self.errors),
            "chained": self.chained,
            "depth": self.depth,
            "empty": self.empty,
        }


def _active(bots: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """过滤出 active 的 Bot，保持输入顺序（顺序即默认回复优先级）。"""
    out: list[dict[str, Any]] = []
    for b in bots or []:
        if not isinstance(b, dict):
            continue
        if b.get("active", True) is False:
            continue
        out.append(b)
    return out


def _bot_id(bot: dict[str, Any]) -> str:
    return str(bot.get("bot_id") or bot.get("botId") or "")


def plan_bot_replies(
    mention_result: Any,
    bots: Iterable[dict[str, Any]],
    default_bot_id: str | None = None,
    allow_chain: bool = False,
    depth: int = 0,
) -> ReplyPlan:
    """规划本轮该由哪些 Bot 按什么顺序回复。

    Args:
        mention_result: ``app.routing.mentions.MentionResult``（或带同名属性的对象）。
            需要 ``mentioned_bot_ids``（按出现顺序、已去重）与 ``errors``。
        bots: 本群可用的 Bot 列表（含 ``bot_id`` / ``active``）。
        default_bot_id: 无 @ 时指定默认回复 Bot；不传则取第一个 active Bot。
        allow_chain: 是否允许链式（Bot 回复里 @ 别的 Bot 继续）。默认 False。
        depth: 当前链式深度；用户首轮为 0。超过允许深度直接返回空计划。

    Returns:
        ReplyPlan。``empty=True`` 表示本轮不该有 Bot 回复（例如链式被禁止）。
    """
    active = _active(bots)
    by_id = {_bot_id(b): b for b in active if _bot_id(b)}
    errors = list(getattr(mention_result, "errors", None) or [])

    mentioned_ids = [str(x) for x in (getattr(mention_result, "mentioned_bot_ids", None) or [])]

    # 防循环：非首轮（depth>0）且未显式允许链式 → 不回复。
    if depth > 0 and not allow_chain:
        return ReplyPlan(errors=errors, chained=True, depth=depth)
    # 链式深度到顶即停（首轮 depth=0 不受影响）。
    if depth > 0 and depth >= DEFAULT_MAX_CHAIN_DEPTH:
        return ReplyPlan(errors=errors, chained=True, depth=depth)

    # 有 @：按 @ 出现顺序，只让被 @ 且确实在群里的 Bot 回复。
    if mentioned_ids:
        ordered: list[str] = []
        seen: set[str] = set()
        for bid in mentioned_ids:
            if bid in seen:
                continue
            if bid in by_id:
                seen.add(bid)
                ordered.append(bid)
        # @ 到的 Bot 全都不在群 / 已停用 → 视为「无有效 @」，回落默认 Bot。
        if ordered:
            return ReplyPlan(
                bot_ids=ordered,
                bots=[by_id[b] for b in ordered],
                errors=errors,
                chained=depth > 0,
                depth=depth,
            )

    # 没有 @：群默认 Bot 回复。
    if not active:
        return ReplyPlan(errors=errors, chained=depth > 0, depth=depth)
    if default_bot_id and default_bot_id in by_id:
        chosen = by_id[default_bot_id]
    else:
        chosen = active[0]
    cid = _bot_id(chosen)
    return ReplyPlan(
        bot_ids=[cid] if cid else [],
        bots=[chosen] if cid else [],
        errors=errors,
        chained=depth > 0,
        depth=depth,
    )


def should_chain(
    bot_reply_text: str,
    bots: Iterable[dict[str, Any]],
    allow_chain: bool,
    depth: int = 0,
) -> bool:
    """Bot 回复里又 @ 了别的 Bot 时，是否继续触发下一轮。

    默认（``allow_chain=False``）永远返回 False —— 一个用户回合最多一轮 Bot 回复。
    开启链式时，还要求尚未超过最大深度。
    """
    if not allow_chain:
        return False
    # 已经链到最大深度就不再继续（首轮 depth=0 时仍可链一次）。
    if depth >= DEFAULT_MAX_CHAIN_DEPTH:
        return False
    # 延迟 import，避免与 mentions 形成循环依赖
    from app.routing.mentions import parse_mentions

    parsed = parse_mentions(bot_reply_text or "", bots)
    return bool(parsed.mentioned_bot_ids)


def can_confirm(confirmer_id: str, initiator_id: str, group_owner_id: str = "") -> bool:
    """确认卡归属判定（决策 6）。

    Bot 的写操作确认卡只能由「发起该 @ 的用户」确认；群主不代确认，
    其他成员更不能。这里保持最严格语义：只有发起人本人可确认。
    """
    if not confirmer_id or not initiator_id:
        return False
    return str(confirmer_id) == str(initiator_id)


__all__ = [
    "ReplyPlan",
    "plan_bot_replies",
    "should_chain",
    "can_confirm",
    "DEFAULT_MAX_CHAIN_DEPTH",
]
