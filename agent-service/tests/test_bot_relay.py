"""W3：Bot 之间的多 Agent 协作 —— 接力链 / 防失控 / 人工接管点。"""

from unittest.mock import patch

import pytest

from app import bot_handoff
from app.tools.registry import ToolError


def _fake_step(result_prefix):
    def fake(tool_name, args, state):
        return {
            "fromBot": "主智能体",
            "toBot": args.get("targetBot"),
            "toBotId": "b1",
            "result": f"{result_prefix}（{args.get('targetBot')} 完成）",
            "messageId": "m1",
        }
    return fake


def test_relay_two_hops():
    with patch.object(bot_handoff, "execute", side_effect=_fake_step("结果")):
        r = bot_handoff.relay_execute(
            {"chain": ["调研机器人", "写作机器人"], "task": "调研并写一篇数据库教案"},
            {"user_id": "u1", "session_id": "s1"},
        )
    assert r["hops"] == 2
    assert r["stoppedBy"] == "complete"
    assert r["paused"] is False
    assert [x["toBot"] for x in r["relays"]] == ["调研机器人", "写作机器人"]


def test_max_hops_stops_and_hands_to_human():
    with patch.object(bot_handoff, "execute", side_effect=_fake_step("结果")):
        r = bot_handoff.relay_execute(
            {"chain": ["a", "b", "c", "d"], "task": "做一个完整调研报告", "maxHops": 2},
            {"user_id": "u1"},
        )
    assert r["hops"] == 2
    assert r["stoppedBy"] == "max_hops"
    assert r["paused"] is True


def test_max_rounds_stops():
    with patch.object(bot_handoff, "execute", side_effect=_fake_step("结果")):
        r = bot_handoff.relay_execute(
            {"chain": ["a", "b", "c"], "task": "做一个完整调研报告", "maxRounds": 1},
            {"user_id": "u1"},
        )
    assert r["hops"] == 1
    assert r["stoppedBy"] == "max_rounds"
    assert r["paused"] is True


def test_human_takeover_on_needs_confirm():
    with patch.object(bot_handoff, "execute", side_effect=_fake_step("此处需要教师确认后才能继续")):
        r = bot_handoff.relay_execute(
            {"chain": ["a", "b"], "task": "请处理这个有歧义的任务"},
            {"user_id": "u1"},
        )
    assert r["paused"] is True
    assert r["stoppedBy"] == "human"
    assert "需要人" in r["pauseReason"] or "人处理" in r["pauseReason"]


def test_duplicate_bot_stops():
    with patch.object(bot_handoff, "execute", side_effect=_fake_step("结果")):
        r = bot_handoff.relay_execute(
            {"chain": ["a", "b", "a"], "task": "调研并写一篇报告"},
            {"user_id": "u1"},
        )
    assert r["paused"] is True
    assert r["stoppedBy"] == "human"


def test_relay_requires_two_bots():
    with pytest.raises(ToolError):
        bot_handoff.relay_execute(
            {"chain": ["only-one"], "task": "写一个报告"}, {"user_id": "u1"}
        )
