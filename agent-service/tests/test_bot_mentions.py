"""Bot 模式 Phase 3：@mention 解析测试。

覆盖：基础解析 / 中英文 @ / 歧义 / 不存在 / 连续多个 @ / 无 @ / 长名优先 / 去标记文本。
"""

from __future__ import annotations

from app.routing.mentions import parse_mentions, resolve_mentions

BOTS = [
    {"bot_id": "b1", "name": "教学助理", "mention_name": "教学"},
    {"bot_id": "b2", "name": "通知助手", "mention_name": "通知"},
    {"bot_id": "b3", "name": "论坛助手", "mention_name": ""},
]


def test_no_mention():
    r = parse_mentions("今天天气不错", BOTS)
    assert r.mentioned_bot_ids == []
    assert r.text == "今天天气不错"
    assert r.ok


def test_single_mention_by_mention_name():
    r = parse_mentions("@教学 帮我排课", BOTS)
    assert r.mentioned_bot_ids == ["b1"]
    assert r.text.strip() == "帮我排课"
    assert r.ok


def test_single_mention_by_name():
    r = parse_mentions("@论坛助手 看看帖子", BOTS)
    assert r.mentioned_bot_ids == ["b3"]
    assert "看看帖子" in r.text


def test_fullwidth_at():
    r = parse_mentions("＠教学 你好", BOTS)
    assert r.mentioned_bot_ids == ["b1"]


def test_multiple_mentions_in_order():
    r = parse_mentions("@通知 @教学 一起看下", BOTS)
    assert r.mentioned_bot_ids == ["b2", "b1"]


def test_duplicate_mention_dedup():
    r = parse_mentions("@教学 然后 @教学 再来", BOTS)
    assert r.mentioned_bot_ids == ["b1"]


def test_longest_name_wins():
    bots = [
        {"bot_id": "x", "name": "教学", "mention_name": "教学"},
        {"bot_id": "y", "name": "教学助理", "mention_name": "教学助理"},
    ]
    r = parse_mentions("@教学助理 帮我", bots)
    assert r.mentioned_bot_ids == ["y"]


def test_not_found_error():
    r = parse_mentions("@不存在的人 你好", BOTS)
    assert r.mentioned_bot_ids == []
    assert not r.ok
    assert r.errors[0]["reason"] == "not_found"


def test_ambiguous_error():
    bots = [
        {"bot_id": "a", "name": "助手", "mention_name": "助手"},
        {"bot_id": "b", "name": "助手", "mention_name": "助手"},
    ]
    r = parse_mentions("@助手 你好", bots)
    assert not r.ok
    assert r.errors[0]["reason"] == "ambiguous"
    assert set(r.errors[0]["candidates"]) == {"a", "b"}


def test_mention_followed_by_punctuation():
    r = parse_mentions("@教学，帮我排课", BOTS)
    assert r.mentioned_bot_ids == ["b1"]
    assert "，" in r.text or "," in r.text


def test_resolve_returns_dict():
    d = resolve_mentions("@教学 hi", BOTS)
    assert d["ok"] is True
    assert d["mentionedBotIds"] == ["b1"]
    assert "text" in d


def test_empty_bot_list_keeps_text():
    r = parse_mentions("@教学 hi", [])
    assert r.mentioned_bot_ids == []
    assert r.text == "@教学 hi"
    assert r.ok
