"""OpenAI 兼容大模型客户端（默认关闭：不配置就完全不走网络）。

只用在"规则兜不住"的地方：

1. 自由问答 —— 规则路由返回 `help`（没有命中任何工具）时，用模型生成一段
   真正针对用户问题的回答；工具结果、名单、成绩这类事实仍然只来自接口。
2. 模型 Planner —— 见 `app/graph/planner.py`，走独立的 `PLANNER_*` 配置，
   和这里的 `AGENT_MODEL_*` 互不影响。

环境变量：
    AGENT_MODEL_API_BASE   例：https://apihub.agnes-ai.com/v1
    AGENT_MODEL_API_KEY
    AGENT_MODEL_NAME       例：agnes-2.5-flash
    AGENT_MODEL_TIMEOUT_MS 默认 30000
    AGENT_MODEL_MAX_TOKENS 默认 900

设计约定：
- 没配置 = 关闭，`is_configured()` 为 False，调用方必须走原规则文案；
- 任何失败（超时 / 429 / 5xx / 解析错）抛 `ModelUnavailable`，由调用方回退；
- 只把 `content` 交给用户，`reasoning_content` 是模型的思考过程，不外发。
"""
from __future__ import annotations

import json
import os
import time
from typing import Any, Iterator

import httpx

DEFAULT_TIMEOUT_MS = 30000
DEFAULT_MAX_TOKENS = 900
# 429 是供应商限流（Agnes 连续请求会触发），只做有限次退避重试
RETRY_DELAYS = (4.0, 9.0)


class ModelUnavailable(Exception):
    """模型未配置或调用失败：调用方必须回退到规则文案。"""


def model_config(model_name: str = "") -> dict[str, Any]:
    """模型配置；model_name 非空时覆盖默认模型（per-Bot 选模型）。"""
    timeout_ms = os.getenv("AGENT_MODEL_TIMEOUT_MS", str(DEFAULT_TIMEOUT_MS))
    try:
        timeout = max(3.0, int(timeout_ms) / 1000.0)
    except ValueError:
        timeout = DEFAULT_TIMEOUT_MS / 1000.0
    max_tokens = os.getenv("AGENT_MODEL_MAX_TOKENS", str(DEFAULT_MAX_TOKENS))
    try:
        max_tokens_value = max(128, int(max_tokens))
    except ValueError:
        max_tokens_value = DEFAULT_MAX_TOKENS
    return {
        "base_url": (os.getenv("AGENT_MODEL_API_BASE") or "").strip().rstrip("/"),
        "api_key": (os.getenv("AGENT_MODEL_API_KEY") or "").strip(),
        "model": (model_name or "").strip() or (os.getenv("AGENT_MODEL_NAME") or "").strip(),
        "timeout": timeout,
        "max_tokens": max_tokens_value,
    }


def is_configured(model_name: str = "") -> bool:
    cfg = model_config(model_name)
    return bool(cfg["base_url"] and cfg["api_key"] and cfg["model"])


def _headers(cfg: dict[str, Any]) -> dict[str, str]:
    return {"Authorization": f"Bearer {cfg['api_key']}", "Content-Type": "application/json"}


def _payload(cfg: dict[str, Any], messages: list[dict[str, str]], stream: bool, max_tokens: int | None) -> dict[str, Any]:
    return {
        "model": cfg["model"],
        "messages": messages,
        "stream": stream,
        # 教学问答要稳定复现，不要天马行空
        "temperature": 0.3,
        # Agnes 等供应商把 reasoning 计入 max_tokens，留足空间
        "max_tokens": max_tokens or cfg["max_tokens"],
    }


def _is_rate_limited(status: int) -> bool:
    return status == 429


def chat(
    messages: list[dict[str, str]], *, max_tokens: int | None = None, model_name: str = ""
) -> tuple[str, dict[str, Any] | None]:
    """一次性拿完整回答；返回 (文本, 供应商 usage 或 None)。"""
    cfg = model_config(model_name)
    if not is_configured(model_name):
        raise ModelUnavailable("模型未配置")
    last_error: str = "unknown"
    for attempt in range(len(RETRY_DELAYS) + 1):
        try:
            response = httpx.post(
                cfg["base_url"] + "/chat/completions",
                headers=_headers(cfg),
                json=_payload(cfg, messages, False, max_tokens),
                timeout=cfg["timeout"],
            )
        except httpx.HTTPError as exc:
            last_error = f"{type(exc).__name__}"
            if attempt < len(RETRY_DELAYS):
                time.sleep(RETRY_DELAYS[attempt])
                continue
            raise ModelUnavailable(last_error) from exc
        if response.status_code >= 400:
            last_error = f"HTTP {response.status_code}"
            if _is_rate_limited(response.status_code) and attempt < len(RETRY_DELAYS):
                time.sleep(RETRY_DELAYS[attempt])
                continue
            raise ModelUnavailable(last_error)
        try:
            body = response.json()
            content = body["choices"][0]["message"].get("content") or ""
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ModelUnavailable("响应解析失败") from exc
        text = str(content).strip()
        if not text:
            raise ModelUnavailable("模型返回空内容")
        usage = body.get("usage") if isinstance(body, dict) else None
        return text, usage if isinstance(usage, dict) else None
    raise ModelUnavailable(last_error)


def stream_chat(
    messages: list[dict[str, str]], *, max_tokens: int | None = None, model_name: str = ""
) -> Iterator[str]:
    """流式产出 `content` 片段；`reasoning_content` 直接丢弃，不外发。"""
    cfg = model_config(model_name)
    if not is_configured(model_name):
        raise ModelUnavailable("模型未配置")
    last_error: str = "unknown"
    for attempt in range(len(RETRY_DELAYS) + 1):
        emitted = False
        try:
            with httpx.stream(
                "POST",
                cfg["base_url"] + "/chat/completions",
                headers=_headers(cfg),
                json=_payload(cfg, messages, True, max_tokens),
                timeout=cfg["timeout"],
            ) as response:
                if response.status_code >= 400:
                    response.read()
                    last_error = f"HTTP {response.status_code}"
                    if _is_rate_limited(response.status_code) and attempt < len(RETRY_DELAYS):
                        break
                    raise ModelUnavailable(last_error)
                for raw in response.iter_lines():
                    line = raw.strip()
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        return
                    try:
                        delta = json.loads(data)["choices"][0].get("delta") or {}
                    except (ValueError, KeyError, IndexError, TypeError):
                        continue
                    piece = delta.get("content")
                    if piece:
                        emitted = True
                        yield str(piece)
                return
        except httpx.HTTPError as exc:
            last_error = f"{type(exc).__name__}"
            if emitted:
                # 已经吐给用户一半了，重试会导致内容重复，直接结束
                raise ModelUnavailable(last_error) from exc
        if attempt < len(RETRY_DELAYS):
            time.sleep(RETRY_DELAYS[attempt])
            continue
        break
    raise ModelUnavailable(last_error)
