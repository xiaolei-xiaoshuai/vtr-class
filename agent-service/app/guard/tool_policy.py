"""子 Agent 配置生效：工具白名单、角色、预算。

`app/agents/*.yaml` 原来是"写在文档里给未来看的"。这里让它真的拦住调用：

- `tools.allow` / `tools.deny`：按通配符匹配工具名（deny 优先）；
- `permissions.roles`：从 JWT payload 读 `roles`（不验签，只做早失败；最终权限仍由 VTR 裁决）；
- `policy.max_tool_calls`：单次派发给同一个子 Agent 的任务数上限；
- `validate_configs()`：启动/接口自检：工具声明的 agent 是否有配置、allow 是否为空。

这里只做"提前拒绝"，不替代 VTR 的鉴权。
"""
from __future__ import annotations

import base64
import json
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

import yaml

from app.config import AGENTS_DIR, MAX_TOOL_CALLS
from app.tools.registry import ToolError, load_tools


def load_agent_config(agent_id: str) -> dict[str, Any]:
    """读一份子 Agent 配置；不存在就报错（不静默放行）。"""
    path = Path(AGENTS_DIR) / f"{agent_id}.yaml"
    if not path.exists():
        raise ToolError(f"未知子 Agent：{agent_id}", code=400)
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def _patterns(config: dict[str, Any], key: str) -> list[str]:
    tools = config.get("tools") or {}
    return [str(p) for p in (tools.get(key) or [])]


def tool_allowed(agent_id: str, tool_name: str) -> tuple[bool, str]:
    """工具是否在该子 Agent 的允许范围内。deny 优先于 allow。"""
    if not agent_id:
        return True, ""
    try:
        config = load_agent_config(agent_id)
    except ToolError as exc:
        return False, f"{exc.message}（工具 {tool_name} 没有归属的可用配置）"

    deny = _patterns(config, "deny")
    if any(fnmatchcase(tool_name, pattern) for pattern in deny):
        return False, f"子 Agent {agent_id} 显式拒绝工具 {tool_name}"

    allow = _patterns(config, "allow")
    if allow and not any(fnmatchcase(tool_name, pattern) for pattern in allow):
        return False, f"子 Agent {agent_id} 的工具白名单里没有 {tool_name}"
    return True, ""


def roles_from_token(token: str) -> list[str] | None:
    """从 JWT payload 读角色。只解码、不验签：拿不到就返回 None，不拦。"""
    data = _token_payload(token)
    if data is None:
        return None
    roles = data.get("roles")
    if isinstance(roles, str):
        return [roles]
    if isinstance(roles, list):
        return [str(r) for r in roles]
    return None


def scopes_from_token(token: str) -> list[str] | None:
    """从 JWT payload 读 scopes / scope。当前 VTR 的 JWT 没有声明，读不到就返回 None。"""
    data = _token_payload(token)
    if data is None:
        return None
    raw = data.get("scopes")
    if raw is None:
        raw = data.get("scope")
    if isinstance(raw, str):
        return [part for part in raw.replace(",", " ").split() if part]
    if isinstance(raw, list):
        return [str(part) for part in raw]
    return None


def _token_payload(token: str) -> dict[str, Any] | None:
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload))
    except Exception:  # noqa: BLE001 - token 格式不对交给 VTR 裁决
        return None
    return data if isinstance(data, dict) else None


def roles_allowed(agent_id: str, token: str) -> tuple[bool, str]:
    """角色不在配置里就提前拒绝；读不到角色时放行（由 VTR 兜底）。"""
    try:
        config = load_agent_config(agent_id)
    except ToolError as exc:
        return False, exc.message
    allowed = {str(r).upper() for r in ((config.get("permissions") or {}).get("roles") or [])}
    if not allowed:
        return True, ""
    roles = roles_from_token(token)
    if roles is None:
        return True, ""
    if {r.upper() for r in roles} & allowed:
        return True, ""
    return False, f"子 Agent {agent_id} 不允许角色 {'/'.join(roles) or '（空）'} 调用"


def max_tool_calls(agent_id: str) -> int:
    """单次派发的任务数上限；配置没写就用全局默认。"""
    try:
        config = load_agent_config(agent_id)
    except ToolError:
        return 1
    value = (config.get("policy") or {}).get("max_tool_calls")
    try:
        return max(1, int(value if value is not None else MAX_TOOL_CALLS))
    except (TypeError, ValueError):
        return MAX_TOOL_CALLS


def max_tokens(agent_id: str) -> int:
    """同一个 run + agent 的累计估算 token 上限；配置没写就不限制（0）。"""
    return _policy_int(agent_id, "max_tokens", 0)


def max_iterations(agent_id: str) -> int:
    """单次任务允许的执行步数（graph.max_iterations）；没写按 1 步。"""
    try:
        config = load_agent_config(agent_id)
    except ToolError:
        return 1
    value = (config.get("graph") or {}).get("max_iterations")
    try:
        return max(0, int(value if value is not None else 1))
    except (TypeError, ValueError):
        return 1


def timeout_ms(agent_id: str) -> int | None:
    """单次任务等待超时；没配置就返回 None（只受 DAG 总预算约束）。"""
    value = _policy_int(agent_id, "timeout_ms", 0)
    return value or None


def _policy_int(agent_id: str, key: str, fallback: int) -> int:
    try:
        config = load_agent_config(agent_id)
    except ToolError:
        return fallback
    value = (config.get("policy") or {}).get(key)
    try:
        return max(0, int(value if value is not None else fallback))
    except (TypeError, ValueError):
        return fallback


def scopes_allowed(agent_id: str, token: str) -> tuple[bool, str]:
    """配置声明了 scopes 且 token 能读出 scopes 时，必须至少命中一个。

    VTR 当前 JWT 没有 scopes 声明：读不到就放行，最终由 VTR 裁决（不在这里假装越权拦截）。
    """
    try:
        config = load_agent_config(agent_id)
    except ToolError as exc:
        return False, exc.message
    declared = {str(s) for s in ((config.get("permissions") or {}).get("scopes") or [])}
    if not declared:
        return True, ""
    scopes = scopes_from_token(token)
    if scopes is None:
        return True, ""
    if declared & set(scopes):
        return True, ""
    return False, f"子 Agent {agent_id} 需要 scope {'/'.join(sorted(declared))}，当前 token 没有"


def authorize_tool(agent_id: str, tool_name: str, token: str) -> None:
    """所有工具调用前的统一闸门；不通过就抛不可重试的 403。"""
    ok, reason = tool_allowed(agent_id, tool_name)
    if not ok:
        raise ToolError(reason, code=403, retryable=False)
    ok, reason = roles_allowed(agent_id, token)
    if not ok:
        raise ToolError(reason, code=403, retryable=False)
    ok, reason = scopes_allowed(agent_id, token)
    if not ok:
        raise ToolError(reason, code=403, retryable=False)


def describe_agents() -> list[dict[str, Any]]:
    """给调试接口看：每份配置实际生效的范围。"""
    items: list[dict[str, Any]] = []
    for path in sorted(Path(AGENTS_DIR).glob("*.yaml")):
        try:
            config = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as exc:
            items.append({"id": path.stem, "valid": False, "issues": [f"YAML 解析失败：{exc}"]})
            continue
        agent_id = str(config.get("id") or path.stem)
        issues = _config_issues(agent_id, config)
        items.append(
            {
                "id": agent_id,
                "name": config.get("name") or agent_id,
                "whenToUse": (config.get("when_to_use") or "").strip(),
                "allow": _patterns(config, "allow"),
                "deny": _patterns(config, "deny"),
                "roles": (config.get("permissions") or {}).get("roles") or [],
                "scopes": (config.get("permissions") or {}).get("scopes") or [],
                "maxToolCalls": max_tool_calls(agent_id),
                "maxTokens": max_tokens(agent_id),
                "maxIterations": max_iterations(agent_id),
                "timeoutMs": timeout_ms(agent_id),
                "valid": not issues,
                "issues": issues,
            }
        )
    return items


def _config_issues(agent_id: str, config: dict[str, Any]) -> list[str]:
    issues: list[str] = []
    if str(config.get("id") or agent_id) != agent_id:
        issues.append("id 与文件名不一致")
    if not _patterns(config, "allow"):
        issues.append("tools.allow 为空：这个子 Agent 什么都不能调")
    roles = (config.get("permissions") or {}).get("roles")
    if not roles:
        issues.append("permissions.roles 为空：没有角色限制")
    return issues


def validate_configs() -> dict[str, Any]:
    """检查"工具声明的 agent"是否真有配置，以及每份配置自身是否完整。"""
    issues: list[str] = []
    known = {item["id"] for item in describe_agents()}
    for spec in load_tools().values():
        if spec.agent and spec.agent not in known:
            issues.append(f"工具 {spec.name} 声明的 agent {spec.agent} 没有 YAML 配置")
        ok, reason = tool_allowed(spec.agent, spec.name)
        if not ok:
            issues.append(reason)
    for item in describe_agents():
        for problem in item.get("issues") or []:
            issues.append(f"{item['id']}：{problem}")
    return {"ok": not issues, "agents": len(known), "issues": issues}
