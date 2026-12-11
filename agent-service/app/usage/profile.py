"""A4：把「教师使用画像」渲染成可读报告。

只做展示，不写业务数据；数据全部来自 `store.teacher_profile()` 的审计聚合。
"""
from __future__ import annotations

from typing import Any

_DOMAIN_LABEL = {
    "course": "课程",
    "chapter": "章节",
    "courseware": "课件",
    "class": "教学班",
    "student": "学生",
    "assignment": "作业",
    "exam": "考试",
    "quiz": "章节测验",
    "question": "题库",
    "activity": "教研活动",
    "research": "教研任务",
    "forum": "论坛",
    "notice": "通知",
    "notification": "通知收件箱",
    "ai-resource": "课程资源",
    "ai": "知识检索",
    "workbench": "工作台",
    "school": "学校",
}


def build_teacher_report(profile: dict[str, Any]) -> str:
    days = int(profile.get("days") or 0)
    runs = int(profile.get("runs") or 0)
    calls = int(profile.get("calls") or 0)
    if calls == 0:
        return f"# 教师使用报告（近 {days} 天）\n\n近 {days} 天没有工具调用记录。"

    ok = int(profile.get("ok") or 0)
    failed = int(profile.get("failed") or 0)
    active_days = int(profile.get("activeDays") or 0)
    write_calls = int(profile.get("writeCalls") or 0)
    confirmed = int(profile.get("confirmed") or 0)
    rate = profile.get("confirmRate")
    rate_text = "暂无写操作" if rate is None else f"{round(float(rate) * 100)}%"

    lines = [
        f"# 教师使用报告（近 {days} 天）",
        "",
        f"- 运行次数：{runs}",
        f"- 工具调用：{calls} 次（成功 {ok} / 失败 {failed}）",
        f"- 活跃天数：{active_days} 天",
        f"- 写操作：{write_calls} 次，确认通过率 {rate_text}",
    ]

    by_domain = profile.get("byDomain") or {}
    if by_domain:
        ranked = sorted(by_domain.items(), key=lambda kv: kv[1], reverse=True)[:6]
        text = "、".join(
            f"{_DOMAIN_LABEL.get(name, name)}（{count} 次）" for name, count in ranked
        )
        lines.append(f"- 常用能力：{text}")

    by_tool = profile.get("byTool") or {}
    if by_tool:
        ranked_tools = sorted(
            by_tool.items(), key=lambda kv: kv[1].get("ok", 0) + kv[1].get("failed", 0), reverse=True
        )[:5]
        text = "、".join(
            f"`{name}`（{item.get('ok', 0)}/{item.get('ok', 0) + item.get('failed', 0)}）"
            for name, item in ranked_tools
        )
        lines.append(f"- 高频工具：{text}")

    by_risk = profile.get("byRisk") or {}
    if by_risk:
        text = "、".join(f"{risk} {by_risk[risk]}" for risk in sorted(by_risk))
        lines.append(f"- 风险分布：{text}")

    lines += [
        "",
        "> 数据来源：agent `tool_call` 审计表。token 成本见 `/api/agent/stats`，"
        "为字符估算，不是供应商计费。",
    ]
    return "\n".join(lines)
