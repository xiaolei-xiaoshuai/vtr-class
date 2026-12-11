"""Phase 4：群聊多 Bot 协作调度单测。

覆盖方案决策 3（@ 路由顺序 / 无 @ 默认 Bot）、决策 4（默认不链式）、
决策 6（确认卡归属发起人）。
"""

from __future__ import annotations

from app.graph.bot_group import (
    ReplyPlan,
    can_confirm,
    plan_bot_replies,
    should_chain,
)
from app.routing.mentions import parse_mentions


BOTS = [
    {"bot_id": "bot_teacher", "name": "小教", "mention_name": "小教", "active": True},
    {"bot_id": "bot_ta", "name": "助教", "mention_name": "助教", "active": True},
    {"bot_id": "bot_off", "name": "停用", "mention_name": "停用", "active": False},
]


def _mentions(text: str):
    return parse_mentions(text, BOTS)


# ---------------- 决策 3：@ 路由 ----------------

def test_no_mention_defaults_to_first_active_bot():
    plan = plan_bot_replies(_mentions("大家好"), BOTS)
    assert plan.bot_ids == ["bot_teacher"]
    assert plan.empty is False


def test_no_mention_respects_explicit_default():
    plan = plan_bot_replies(_mentions("大家好"), BOTS, default_bot_id="bot_ta")
    assert plan.bot_ids == ["bot_ta"]


def test_single_mention_routes_to_that_bot():
    plan = plan_bot_replies(_mentions("@助教 帮我看看"), BOTS)
    assert plan.bot_ids == ["bot_ta"]


def test_multi_mention_keeps_order():
    plan = plan_bot_replies(_mentions("@小教 先说 @助教 补充"), BOTS)
    assert plan.bot_ids == ["bot_teacher", "bot_ta"]


def test_multi_mention_dedup():
    plan = plan_bot_replies(_mentions("@小教 @小教 @助教"), BOTS)
    assert plan.bot_ids == ["bot_teacher", "bot_ta"]


def test_mention_of_inactive_bot_ignored():
    # 停用 Bot 不在 active 列表里，@ 它不产生回复
    plan = plan_bot_replies(_mentions("@停用 你好"), BOTS)
    # 没有有效 @ → 回落到默认 Bot
    assert plan.bot_ids == ["bot_teacher"]


def test_unknown_mention_reports_error_not_guess():
    plan = plan_bot_replies(_mentions("@路人甲 你好"), BOTS)
    assert any(e.get("reason") == "not_found" for e in plan.errors)
    # 不猜，回落到默认 Bot
    assert plan.bot_ids == ["bot_teacher"]


def test_empty_bot_list_yields_empty_plan():
    plan = plan_bot_replies(_mentions("@小教 你好"), [])
    assert plan.empty is True


# ---------------- 决策 4：防循环 ----------------

def test_chain_disabled_by_default():
    assert should_chain("@助教 你也说两句", BOTS, allow_chain=False) is False


def test_chain_allowed_only_when_enabled():
    assert should_chain("@助教 你也说两句", BOTS, allow_chain=True, depth=0) is True


def test_chain_stops_at_max_depth():
    # 默认最大深度 1：depth=0 可链一次；depth=1 已到顶，不再链
    assert should_chain("@助教 说两句", BOTS, allow_chain=True, depth=0) is True
    assert should_chain("@助教 说两句", BOTS, allow_chain=True, depth=1) is False


def test_non_first_round_without_chain_returns_empty():
    plan = plan_bot_replies(_mentions("@助教 继续"), BOTS, allow_chain=False, depth=1)
    assert plan.empty is True
    assert plan.chained is True


def test_reply_plan_to_dict_shape():
    plan = plan_bot_replies(_mentions("@助教 你好"), BOTS)
    d = plan.to_dict()
    assert d["botIds"] == ["bot_ta"]
    assert d["empty"] is False
    assert isinstance(d["errors"], list)


# ---------------- 决策 6：确认卡归属 ----------------

def test_confirmer_must_be_initiator():
    assert can_confirm("u1", "u1") is True


def test_other_member_cannot_confirm():
    assert can_confirm("u2", "u1") is False


def test_owner_cannot_confirm_on_behalf():
    # 群主也不能代发起人确认
    assert can_confirm("owner", "u1", group_owner_id="owner") is False


def test_empty_ids_rejected():
    assert can_confirm("", "u1") is False
    assert can_confirm("u1", "") is False
