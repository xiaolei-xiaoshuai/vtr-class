"""可插拔 Planner：默认规则，配置模型端点后才启用 LLM 拆解。

- `RulePlanner`：包 `app/routing/router.route()`，行为与现状完全一致；
- `ModelPlanner`：OpenAI 兼容 `/chat/completions`，只输出 JSON 的严格校验；
  任何失败（未配置端点 / 超时 / 网络 / 非法工具名 / 未知 agent / JSON 解析错）
  一律**静默回退到规则**，并把原因写进 `Plan.fallback_reason`；
- `HybridPlanner`：两段式路由。先走规则（快、确定、可回归），规则 miss（`kind=help`）
  才调 `ModelPlanner` 做意图分类；模型也拿不准 / 未配置 / 异常时保留规则的 help，
  绝不编造动作；
- `get_planner()`：读 `PLANNER_MODE`（默认 `rule`；`model` 时返回 `ModelPlanner`，
  `hybrid` 时返回 `HybridPlanner`，两者内部都保留 `RulePlanner` 兜底）。

模型调用参数全部走环境变量（本机开发，单测里 mock）：
  PLANNER_BASE_URL / PLANNER_API_KEY / PLANNER_MODEL / PLANNER_TIMEOUT_MS（默认 15000）
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import httpx

from app.config import AGENTS_DIR
from app.routing.router import route as route_rule
from app.tools.registry import load_tools


@dataclass
class Plan:
    """Planner 的拆解结果。

    kind：action（去执行）/ clarify（反问）/ help（能力说明）。
    fallback_reason：模型路径回退到规则时记录的原因；规则路径恒为 None。
    """

    kind: str
    agent: str | None = None
    tool: str | None = None
    args: dict[str, Any] = field(default_factory=dict)
    confidence: float = 1.0
    reason: str = ""
    planner: str = "rule"
    fallback_reason: str | None = None
    # route() 的额外结构，主图只读分支用（规则路径原样透传；模型路径不使用）
    steps: list[dict[str, Any]] | None = None
    dag: list[dict[str, Any]] | None = None
    fanout: dict[str, Any] | None = None
    reply: str | None = None
    attachment: bool = False


class Planner(Protocol):
    def plan(self, text: str, context: dict[str, Any]) -> Plan: ...


def _route_to_plan(result: dict[str, Any], planner: str = "rule") -> Plan:
    """把 `route()` 的 dict 映射成 `Plan`，行为一个字不变。"""
    return Plan(
        kind=str(result.get("kind") or "help"),
        agent=result.get("agent"),
        tool=result.get("tool"),
        args=dict(result.get("args") or {}),
        confidence=float(result.get("confidence") or 0.0),
        reason=str(result.get("reason") or ""),
        planner=planner,
        fallback_reason=None,
        steps=result.get("steps"),
        dag=result.get("dag"),
        fanout=result.get("fanout"),
        reply=result.get("reply"),
        attachment=bool(result.get("attachment")),
    )


class RulePlanner:
    """默认 Planner：纯规则路由，不调模型、不打网络。"""

    name = "rule"

    def plan(self, text: str, context: dict[str, Any]) -> Plan:
        attachment_names = [n for n in (context or {}).get("attachmentNames") or [] if n]
        role = str((context or {}).get("role") or "")
        result = route_rule(text or "", attachment_names or None, role=role or None)
        return _route_to_plan(result, planner="rule")


def _load_agent_ids() -> set[str]:
    """子 Agent 白名单：`app/agents/*.yaml` 里声明的 id。"""
    ids: set[str] = set()
    for path in sorted(Path(AGENTS_DIR).glob("*.yaml")):
        try:
            doc = None
            import yaml

            doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except Exception:  # noqa: BLE001 - 配置损坏时宁可回退规则
            doc = None
        agent_id = str((doc or {}).get("id") or path.stem).strip()
        if agent_id:
            ids.add(agent_id)
    return ids


_SYSTEM_PROMPT = """你是教学平台的意图拆解器。用户的话只拆成一次工具调用，或一次反问。
严格只输出一个 JSON 对象，不要任何解释、不要 markdown 代码块：
{"kind":"action","agent":"<agent_id>","tool":"<tool>","args":{...},"confidence":0.0,"reason":"..."}

规则：
- kind 只能是 "action" 或 "clarify"。clarify 时输出 {"kind":"clarify","reply":"..."}。
- tool 必须来自下面这份工具清单，不允许编造：
{tool_list}
- agent 必须来自下面这份 Agent 清单，且要和 tool 的归属一致：
{agent_list}
- args 里只放该工具的参数（参数名以课程名/班级名等口语字段为主）。
- 拿不准就 kind=clarify，不要猜参数。"""


class ModelPlanner:
    """LLM Planner：OpenAI 兼容端点；校验失败 / 异常一律回退 RulePlanner，不重试。"""

    name = "model"
    DEFAULT_TIMEOUT_MS = 15000

    def __init__(self, fallback: Planner | None = None, *, client_factory=None) -> None:
        self._fallback = fallback if fallback is not None else RulePlanner()
        # client_factory：单测注入点（返回带 mock 的 httpx 客户端）；生产走 httpx.Client
        self._client_factory = client_factory

    # ------------------------------------------------------------------ 配置
    @staticmethod
    def _env_config() -> dict[str, Any]:
        timeout_ms = os.getenv("PLANNER_TIMEOUT_MS", str(ModelPlanner.DEFAULT_TIMEOUT_MS))
        try:
            timeout = int(timeout_ms) / 1000.0
        except ValueError:
            timeout = ModelPlanner.DEFAULT_TIMEOUT_MS / 1000.0
        return {
            "base_url": os.getenv("PLANNER_BASE_URL", "").rstrip("/"),
            "api_key": os.getenv("PLANNER_API_KEY", ""),
            "model": os.getenv("PLANNER_MODEL", ""),
            "timeout": timeout,
        }

    @staticmethod
    def _tool_whitelist_summary(tools: dict[str, Any], limit: int = 60) -> str:
        """给模型看的工具白名单摘要：只带名字 + 一句话描述，控制 prompt 体积。"""
        lines = []
        for name, spec in sorted(tools.items()):
            if getattr(spec, "internal", False):
                continue
            desc = str(getattr(spec, "description", "") or "").splitlines()[0][:60]
            lines.append(f"- {name}（{spec.risk}，{spec.agent}）：{desc}" if desc else f"- {name}（{spec.risk}，{spec.agent}）")
            if len(lines) >= limit:
                break
        return "\n".join(lines)

    @staticmethod
    def _agent_summary(agent_ids: set[str]) -> str:
        return "\n".join(f"- {a}" for a in sorted(agent_ids))

    # ------------------------------------------------------------------ 主体
    @staticmethod
    def _post(client: Any, cfg: dict[str, Any], system: str, user_prompt: str) -> Any:
        return client.post(
            cfg["base_url"] + "/chat/completions",
            headers={"Authorization": f"Bearer {cfg['api_key']}", "Content-Type": "application/json"},
            json={
                "model": cfg["model"],
                "temperature": 0,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user_prompt},
                ],
            },
        )

    def plan(self, text: str, context: dict[str, Any]) -> Plan:
        cfg = self._env_config()
        if not cfg["base_url"] or not cfg["model"]:
            # 未配置模型端点：不抛异常，直接走规则兜底
            fallback = self._fallback.plan(text, context)
            fallback.planner = "model"
            fallback.fallback_reason = "planner not configured (PLANNER_BASE_URL/PLANNER_MODEL missing)"
            return fallback

        tools = load_tools()
        agent_ids = _load_agent_ids()
        # 用 replace 而不是 str.format：系统 prompt 里带字面 JSON 花括号，format 会撞键
        system = (
            _SYSTEM_PROMPT.replace("{tool_list}", self._tool_whitelist_summary(tools))
            .replace("{agent_list}", self._agent_summary(agent_ids))
        )
        user_prompt = f"用户原话：{text or ''}"
        ctx_summary = (context or {}).get("toolWhitelistSummary")
        if ctx_summary:
            user_prompt += f"\n（当前可用工具白名单摘要：{ctx_summary}）"

        started = time.perf_counter()
        use_context = self._client_factory is None
        client = self._client_factory() if self._client_factory else httpx.Client(timeout=cfg["timeout"])
        try:
            if use_context:
                with client:
                    resp = self._post(client, cfg, system, user_prompt)
            else:
                resp = self._post(client, cfg, system, user_prompt)
        except (httpx.TimeoutException, httpx.HTTPError) as exc:
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            fallback = self._fallback.plan(text, context)
            fallback.planner = "model"
            fallback.fallback_reason = f"{type(exc).__name__} after {elapsed_ms}ms"
            return fallback
        except Exception as exc:  # noqa: BLE001 - 任何非预期错误都回退，不打断主流程
            fallback = self._fallback.plan(text, context)
            fallback.planner = "model"
            fallback.fallback_reason = f"{type(exc).__name__}"
            return fallback

        # ---- 解析模型输出（取第一个 JSON 对象，容忍代码块包裹）----
        try:
            content = resp.json()["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            fallback = self._fallback.plan(text, context)
            fallback.planner = "model"
            fallback.fallback_reason = f"JSONDecodeError: {type(exc).__name__}"
            return fallback

        try:
            text_payload = str(content or "").strip()
            if text_payload.startswith("```"):
                text_payload = text_payload.strip("`")
                if text_payload.lower().startswith("json"):
                    text_payload = text_payload[4:]
            payload = json.loads(text_payload)
        except (ValueError, TypeError) as exc:
            fallback = self._fallback.plan(text, context)
            fallback.planner = "model"
            fallback.fallback_reason = f"JSONDecodeError: {type(exc).__name__}"
            return fallback

        if not isinstance(payload, dict):
            fallback = self._fallback.plan(text, context)
            fallback.planner = "model"
            fallback.fallback_reason = "JSONDecodeError: response is not an object"
            return fallback

        kind = str(payload.get("kind") or "")
        if kind == "clarify":
            reply = str(payload.get("reply") or payload.get("reason") or "请补充一点信息。")
            return Plan(
                kind="clarify",
                reply=reply,
                confidence=self._confidence(payload),
                reason=str(payload.get("reason") or ""),
                planner="model",
                fallback_reason=None,
            )

        if kind != "action":
            # 非法 kind 一律当解析失败处理，回退规则
            fallback = self._fallback.plan(text, context)
            fallback.planner = "model"
            fallback.fallback_reason = f"JSONDecodeError: unknown kind {kind!r}"
            return fallback

        # ---- 严格校验：tool 必须在注册表、agent 必须在 app/agents/*.yaml ----
        tool_name = str(payload.get("tool") or "")
        if tool_name not in tools:
            fallback = self._fallback.plan(text, context)
            fallback.planner = "model"
            fallback.fallback_reason = f"unknown tool: {tool_name!r}"
            return fallback
        agent_name = str(payload.get("agent") or tools[tool_name].agent)
        if agent_name not in agent_ids:
            fallback = self._fallback.plan(text, context)
            fallback.planner = "model"
            fallback.fallback_reason = f"unknown agent: {agent_name!r}"
            return fallback

        raw_args = payload.get("args")
        args = dict(raw_args) if isinstance(raw_args, dict) else {}
        return Plan(
            kind="action",
            agent=agent_name,
            tool=tool_name,
            args=args,
            confidence=self._confidence(payload),
            reason=str(payload.get("reason") or ""),
            planner="model",
            fallback_reason=None,
        )

    @staticmethod
    def _confidence(payload: dict[str, Any]) -> float:
        value = payload.get("confidence")
        try:
            confidence = float(value)
        except (TypeError, ValueError):
            confidence = 0.7
        return min(max(confidence, 0.0), 1.0)


class HybridPlanner:
    """两段式路由：先规则（快、确定），规则 miss 才让模型做意图分类。

    设计要点：
    - 规则命中（`action` / `clarify`）直接用，不调模型，保证已有 108/108 路由回归；
    - 规则 miss（`kind=help`）才调模型，模型只负责「选工具 + 填参数名」；
    - 模型未配置 / 超时 / 回退 / 给出 help 时，保留规则的 help（诚实说没接），
      不把回退结果当成模型命中，也不编造动作。
    """

    name = "hybrid"

    def __init__(self, rule: Planner | None = None, model: Planner | None = None) -> None:
        self._rule = rule if rule is not None else RulePlanner()
        self._model = model if model is not None else ModelPlanner(fallback=RulePlanner())

    def plan(self, text: str, context: dict[str, Any]) -> Plan:
        first = self._rule.plan(text, context)
        if first.kind != "help":
            return first

        second = self._model.plan(text, context)
        # ModelPlanner 成功时 fallback_reason=None；回退时它会把原因写进 fallback_reason。
        # 只有「模型真的给出了动作 / 反问」才采纳，回退结果一律不用。
        if second.fallback_reason is None and second.kind in ("action", "clarify"):
            if not second.reason:
                second.reason = "两段式路由·第二段模型分类"
            return second
        return first


def get_planner() -> Planner:
    """按 `PLANNER_MODE` 选 Planner（默认 rule，行为与现状完全一致）。

    - `rule`（默认）：纯规则，不调模型；
    - `model`：模型优先，失败静默回退规则；
    - `hybrid`：两段式，先规则，规则 miss 再让模型做意图分类。

    后两者内部都保留 RulePlanner 兜底，任何失败都不打断主流程。
    """
    mode = (os.getenv("PLANNER_MODE") or "rule").strip().lower()
    if mode == "model":
        return ModelPlanner(fallback=RulePlanner())
    if mode in ("hybrid", "two_stage", "two-stage"):
        return HybridPlanner(rule=RulePlanner(), model=ModelPlanner(fallback=RulePlanner()))
    return RulePlanner()
