"""风险分级与确认策略。

R0 只读：直接执行。
R1 草稿：确认一次。
R2 写入：确认一次。
R3 破坏性：确认两次 + 输入名称。
"""
from __future__ import annotations

RISK_LEVELS = ("R0", "R1", "R2", "R3")

RISK_LABEL = {
    "R0": "只读",
    "R1": "草稿",
    "R2": "写入",
    "R3": "破坏性",
}


def needs_confirmation(risk: str) -> bool:
    return risk != "R0"


def confirm_style(risk: str) -> dict:
    if risk == "R3":
        return {"times": 2, "require_name": True, "tone": "danger"}
    if risk == "R1":
        return {"times": 1, "require_name": False, "tone": "draft"}
    if risk == "R2":
        return {"times": 1, "require_name": False, "tone": "write"}
    return {"times": 0, "require_name": False, "tone": "read"}


def clamp_risk(risk: str, ceiling: str) -> str:
    try:
        return risk if RISK_LEVELS.index(risk) <= RISK_LEVELS.index(ceiling) else ceiling
    except ValueError:
        return "R2"
