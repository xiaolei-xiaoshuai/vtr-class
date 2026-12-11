"""token 级用量估算（不是计费）。

当前模型未配置，路由是规则 + 模糊匹配，没有真实的 token 账单。
但"成本面板"不能只有一个调用次数，所以这里提供一个**可替换的估算器**：

- 中日韩字符按 1 字 ≈ 1 token；ASCII 按 4 字符 ≈ 1 token；
- 数字 / 标点按 1 字符 ≈ 1 token 的 1/2；
- `method` 字段如实标注 `estimate:char`，将来接入真实模型时换成供应商返回的 usage。

一旦接入模型，只要在调用处把 `usage_from_response()` 填进同一张表，
统计口径不变，`method` 会变成 `provider:xxx`。
"""
from __future__ import annotations

import json
import re
from typing import Any

METHOD = "estimate:char"

_CJK = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")
_ASCII_WORD = re.compile(r"[A-Za-z0-9_]+")
_DIGIT_PUNCT = re.compile(r"[0-9]|[^\w\s\u4e00-\u9fff]")


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    cjk = len(_CJK.findall(text))
    ascii_tokens = sum(max(1, round(len(word) / 4)) for word in _ASCII_WORD.findall(text))
    punct = len(_DIGIT_PUNCT.findall(_ASCII_WORD.sub("", text)))
    return int(cjk + ascii_tokens + punct * 0.5)


def estimate_payload(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, str):
        return estimate_tokens(value)
    try:
        return estimate_tokens(json.dumps(value, ensure_ascii=False))
    except (TypeError, ValueError):
        return estimate_tokens(str(value))


def estimate_prompt(state: dict[str, Any]) -> int:
    """一次运行的输入侧估算：用户话 + 附件名 + 计划里的参数 + 检索片段。"""
    total = estimate_tokens(state.get("message", ""))
    for attachment in state.get("attachments") or []:
        total += estimate_tokens(str(attachment.get("fileName", "")))
    for action in state.get("actions") or []:
        total += estimate_payload(action.get("args"))
    for item in state.get("results") or []:
        data = item.get("data")
        # 检索结果会把片段塞进 prompt，是输入侧最大的一块
        if isinstance(data, dict) and data.get("content"):
            total += estimate_tokens(str(data["content"]))
    return total


def usage_record(
    state: dict[str, Any],
    reply: str,
    *,
    provider: str = "rules",
    model: str = "rule-router",
    method: str = METHOD,
    extra_prompt: int = 0,
) -> dict[str, Any]:
    """extra_prompt：不在 state 里的输入（例如发给模型的系统提示词）。"""
    prompt = estimate_prompt(state) + max(0, extra_prompt)
    completion = estimate_tokens(reply or "")
    return {
        "provider": provider,
        "model": model,
        "promptTokens": prompt,
        "completionTokens": completion,
        "totalTokens": prompt + completion,
        "method": method,
    }


def budget_from_env(default: int = 8000) -> int:
    import os

    try:
        return max(200, int(os.getenv("AGENT_TOKEN_BUDGET", str(default))))
    except ValueError:
        return default
