"""@mention 解析与路由（Bot 模式 Phase 3）。

职责边界（硬约束）：
- 只做「文本 → 被 @ 的 Bot 列表 + 去标记纯文本」的纯函数解析。
- **不进 `app/routing/router.py` 的两段式路由**，不动 225 条路由语料。
- 同名 / 不存在一律返回结构化错误，**不猜**（不静默丢弃、不模糊匹配）。

匹配规则：
- 支持中英文 @：全角 `＠` 与半角 `@` 等价。
- 支持 `@名字` 与 `@名字 ` 后接空格/标点/文本结束。
- 名字优先按 `mention_name` 匹配，其次按 `name`（两者都算「可被 @ 的名字」）。
- 长名优先（避免 `@教学` 抢先匹配掉 `@教学助理`）。
- 连续多个 @ 逐个解析；重复 @ 同一 Bot 只保留一次（保序）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable

# 全角 @ (U+FF20) 与半角 @ 等价
_AT = "@＠"
# 出现 @ 之后的「名字候选」：连续的、非空白、非 @ 的字符
_NAME_RE = re.compile(r"[%s]([^\s%s，,。！!？?、;；:：()（）\[\]【】]+)" % (_AT, _AT))


@dataclass
class MentionResult:
    """解析结果。

    Attributes:
        mentioned_bot_ids: 被 @ 的 Bot id，按出现顺序去重。
        mentioned: 被 @ 的 Bot 原始记录（同序，便于前端显示头像/名字）。
        text: 去掉 @标记 后的纯文本（保留其余内容，空白不额外压缩）。
        errors: 结构化错误列表，每项 ``{"mention": ..., "reason": ..., "candidates": [...]}``。
    """

    mentioned_bot_ids: list[str] = field(default_factory=list)
    mentioned: list[dict[str, Any]] = field(default_factory=list)
    text: str = ""
    errors: list[dict[str, Any]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict[str, Any]:
        return {
            "mentionedBotIds": self.mentioned_bot_ids,
            "mentioned": self.mentioned,
            "text": self.text,
            "errors": self.errors,
            "ok": self.ok,
        }


def _bot_names(bot: dict[str, Any]) -> list[str]:
    """一个 Bot 可被 @ 的所有名字（mention_name + name），去空去重。"""
    names: list[str] = []
    for key in ("mention_name", "mentionName", "name"):
        v = bot.get(key)
        if isinstance(v, str) and v.strip():
            n = v.strip()
            if n not in names:
                names.append(n)
    return names


def _build_name_index(bots: Iterable[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """名字 → Bot 列表（同名可能多个 → 歧义）。"""
    index: dict[str, list[dict[str, Any]]] = {}
    for bot in bots:
        for n in _bot_names(bot):
            index.setdefault(n, []).append(bot)
    return index


def parse_mentions(text: str, bots: Iterable[dict[str, Any]]) -> MentionResult:
    """解析消息文本里的 @mention。

    Args:
        text: 原始消息文本。
        bots: 本群可被 @ 的 Bot 列表（``bot_id`` / ``name`` / ``mention_name``）。

    Returns:
        MentionResult。无 @ 时 ``mentioned_bot_ids`` 为空、``text`` 原样返回。
    """
    raw = text or ""
    bot_list = list(bots or [])
    index = _build_name_index(bot_list)
    # 长名优先，避免短名抢匹配
    candidate_names = sorted(index.keys(), key=len, reverse=True)

    result = MentionResult(text=raw)
    if not candidate_names:
        # 没有可 @ 的 Bot：@ 标记原样保留，不报错（普通文本里的 @ 不应炸）
        return result

    seen: set[str] = set()
    spans: list[tuple[int, int]] = []  # 需要从 text 中剔除的区间

    for m in _NAME_RE.finditer(raw):
        token = m.group(1)
        matched_name = None
        for name in candidate_names:
            if token.startswith(name):
                matched_name = name
                break
        if matched_name is None:
            # 不是任何 Bot 的名字 → 结构化「不存在」错误，不猜
            result.errors.append(
                {"mention": token, "reason": "not_found", "candidates": []}
            )
            continue

        owners = index[matched_name]
        if len(owners) > 1:
            result.errors.append(
                {
                    "mention": matched_name,
                    "reason": "ambiguous",
                    "candidates": [b.get("botId") or b.get("bot_id") for b in owners],
                }
            )
            continue

        bot = owners[0]
        bot_id = bot.get("bot_id") or bot.get("botId")
        if bot_id and bot_id not in seen:
            seen.add(bot_id)
            result.mentioned_bot_ids.append(bot_id)
            result.mentioned.append(bot)
        # 只剔除 @ + 名字本体，后面紧跟的字符（如标点）保留
        spans.append((m.start(), m.start() + 1 + len(matched_name)))

    if spans:
        out = []
        cursor = 0
        for start, end in spans:
            out.append(raw[cursor:start])
            cursor = end
        out.append(raw[cursor:])
        result.text = "".join(out)
    return result


def resolve_mentions(text: str, bots: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """便捷入口：返回可直接落库/回传的 dict。"""
    return parse_mentions(text, bots).to_dict()


__all__ = ["MentionResult", "parse_mentions", "resolve_mentions"]
