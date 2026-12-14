"""外循环框架的业务注入点（LoopProfile）。

设计原则（owner 2026-12-13「把框架修干净」）：
  引擎（outer_engine.py）只负责通用的 for / while / 中断 / 落地调度；
  业务差异全部通过 LoopProfile 的六个注入点提供，换业务不改引擎。

六个注入点 = A 级 Loop 的完整定义：
  ① loop_type   ：for / while / nested —— 任务性质判定（可注入，默认从任务推断）
  ② stages      ：stage 清单（for 型分阶段）
  ③ carry_over  ：进入下一 stage 前，把「前面所有 stage 状态 + 用户反馈」注入上下文
  ④ handoff     ：内循环中断点 —— 模型做到一半判断需要人（方案 / 权限）
  ⑤ validate    ：实时校验（不设独立质检阶段）
  ⑥ land        ：产物落地到业务实体

默认 profile 保持当前行为（GENERIC：文本产物 + workbench 草稿落地），
业务 profile（教案 / 试卷 / 学生任务）后续各自实现，不写死进引擎。
"""

from __future__ import annotations

import json
import re
from typing import Any

from app.memory import store


DEFAULT_SYSTEM_PROMPT = (
    "你是 VTR 教学平台的产物生成助手。\n"
    "【硬性输出格式】只输出产物正文：教案就是教案正文，试卷就是题目，PPT 就是逐页内容。\n"
    "禁止输出：任务执行记录、当前状态、修改说明、我要改什么、「已更新」「根据用户意见」等过程性文字。"
    "产物必须自包含、可直接使用；不编造不存在的课程 / 数据 / questionId。\n"
    "如果你在执行中需要人做决定（例如方案有多种、涉及权限或不可逆操作），"
    "请单独输出一行：NEED_HUMAN: <你要问的具体问题>，不要把问题写进产物正文。"
)

# 验收条件启发式判定（判不了放行，不误杀）
_KNOWN_CHECKS = {
    "无重复题": lambda v, t: not any("重复题" in w for w in v.get("warns", [])),
    "主观题带答案": lambda v, t: not any("参考答案" in w or "解析" in w for w in v.get("warns", [])),
    "难度符合策略": lambda v, t: not any("难度策略" in w for w in v.get("warns", [])),
    "有完整结构": lambda v, t: not any("未见" in w for w in v.get("warns", [])),
    "非空": lambda v, t: bool(str(t or "").strip()),
}

# 内循环中断标记：模型输出里出现这行 → 引擎停下来问人
NEED_HUMAN_RE = re.compile(r"^\s*NEED_HUMAN\s*[:：]\s*(.+?)\s*$", re.M)

# 任务类型的人话名称（写进提示词的「任务环境」，避免模型看到内部 code）
KIND_LABELS = {
    "LESSON_PLAN": "教案",
    "EXAM_PAPER": "试卷",
    "PPT": "课件",
    "HOMEWORK": "作业",
    "GENERIC": "通用产物",
}


class LoopProfile:
    """默认 / 通用 profile。业务可继承覆盖任一注入点。"""

    kind = "GENERIC"

    # ① 循环类型判定：默认按任务推断——有固定子项清单 → for；单目标状态达成 → while
    def loop_type(self, task: dict[str, Any]) -> str:
        items = store.outer_items(str(task["taskId"]))
        return "for" if len(items) > 1 else "while"

    # ② stage 清单
    def stages(self, task: dict[str, Any]) -> list[int]:
        return sorted({int(i.get("stage") or 1) for i in store.outer_items(str(task["taskId"]))})

    # ②b stage 名称：默认取该阶段子项的标签（一个阶段一个产物时，阶段名就是产物名）
    def stage_name(self, task: dict[str, Any], stage: int) -> str:
        labels = [
            str(i.get("label") or "") for i in store.outer_items(str(task["taskId"]))
            if int(i.get("stage") or 1) == int(stage)
        ]
        return "、".join(x for x in labels if x)[:40]

    # ③a 环境：任务所处的现实条件（类型/课程/策略/进度）。
    # 业务 profile 可覆盖它，返回业务实体快照（题库候选 / 已选 id / 发布状态等）。
    def environment(self, task: dict[str, Any]) -> str:
        kind = str(task.get("kind") or "")
        parts = [f"任务类型：{KIND_LABELS.get(kind, kind or '通用')}"]
        if task.get("courseId"):
            parts.append(f"课程ID：{task['courseId']}")
        strategy = str(task.get("strategy") or "").strip()
        if strategy:
            parts.append(f"全局策略：{strategy[:200]}")
        items = store.outer_items(str(task["taskId"]))
        if items:
            done = sum(1 for i in items if i.get("done"))
            parts.append(f"进度：{done}/{len(items)} 项已完成")
        return "【任务环境】" + "；".join(parts)

    # ③b carry_over：任务环境 + 前面所有 stage 状态 + 上一阶段产出 + 用户反馈 → 注入下一阶段提示词
    def carry_over(self, task: dict[str, Any], stage: int) -> str:
        cur = int(task.get("currentStage") or 1)
        items = store.outer_items(str(task["taskId"]))
        done_by_stage: dict[int, list[dict[str, Any]]] = {}
        for it in items:
            if it.get("done"):
                done_by_stage.setdefault(int(it.get("stage") or 1), []).append(it)
        reply = str(task.get("latestUserReply") or "").strip()
        env = self.environment(task)

        lines = ["【阶段上下文（系统提示词回填）】", f"当前阶段：{cur}"]
        if env:
            lines.append(env)
        # 所有已完成阶段的状态（不只上一阶段）
        if done_by_stage:
            lines.append("已完成阶段状态：" + ", ".join(
                f"阶段{s}「{self.stage_name(task, s)}」({len(v)}项达标)"
                for s, v in sorted(done_by_stage.items())))
        prev = stage - 1
        if prev >= 1 and prev in done_by_stage:
            name = self.stage_name(task, prev)
            lines.append(f"\n上一阶段（第 {prev} 阶段「{name}」）产出摘要：")
            for it in done_by_stage[prev][-6:]:
                snippet = re.sub(r"\s+", " ", str(it.get("generated") or ""))[:220]
                lines.append(f"  - {it.get('label')}: {snippet}")
        # 用户反馈注入（有则注入，无则空）——小雷版 _reply_block 的做法
        if reply:
            lines.append("\n【用户最新回复】" + reply[:4000])
            lines.append("（这是用户对你上一轮所提问题／所提意见的答复——直接按回复结论行动，不要重复追问。）")
        return "\n".join(lines) + "\n\n"

    # ④ 内循环中断检测：模型说 NEED_HUMAN → 返回问题文本，引擎停人
    def handoff(self, text: str, task: dict[str, Any]) -> str | None:
        m = NEED_HUMAN_RE.search(text or "")
        return m.group(1).strip() if m else None

    # ⑤ 实时校验（默认走 outer_validate）
    def validate(self, text: str, task: dict[str, Any]) -> dict[str, Any]:
        from app import outer_validate
        return outer_validate.validate_artifact(
            text, str(task.get("kind") or ""), str(task.get("strategy") or ""))

    # 验收条件判定
    def check_acceptance(self, text: str, validation: dict[str, Any], acceptance: list[str]) -> tuple[bool, list[str]]:
        unmet: list[str] = []
        for cond in acceptance or []:
            cond_s = str(cond).strip()
            if not cond_s:
                continue
            checker = _KNOWN_CHECKS.get(cond_s)
            if checker is not None:
                ok = checker(validation, text)
            else:
                key = cond_s.strip("：: 。")
                ok = (key in text) if 2 <= len(key) <= 12 else True
            if not ok:
                unmet.append(cond_s)
        return (not unmet), unmet

    # 修复提示：未满足条件 + 校验 warn → 下一轮提示词
    def repair_hint(self, unmet: list[str], validation: dict[str, Any]) -> str:
        lines = [f"- {c}" for c in unmet]
        for w in validation.get("warns", [])[:5]:
            lines.append(f"- {w}")
        return ("\n\n【上一轮未达标，请针对下面问题修改产物；满意的保留，只改被指出的问题】\n"
                + "\n".join(lines))

    # ⑥ 落地：默认走 outer_loop 的 _land_artifact（不发布）
    def land(self, task: dict[str, Any], items: list[dict[str, Any]], state: dict[str, Any]) -> dict[str, Any]:
        from app.outer_loop import _land_artifact
        return _land_artifact(task, items, state)

    @property
    def system_prompt(self) -> str:
        return DEFAULT_SYSTEM_PROMPT


DEFAULT_PROFILE = LoopProfile()

# 业务 profile 注册表（后续：教案 / 试卷 / 学生任务各自实现）
_PROFILES: dict[str, LoopProfile] = {"GENERIC": DEFAULT_PROFILE}


def profile_for(kind: str) -> LoopProfile:
    """按任务 kind 取 profile；未注册的业务回退默认（先保证框架通用、不破坏现有行为）。"""
    return _PROFILES.get(str(kind or "").upper(), DEFAULT_PROFILE)


def register(kind: str, profile: LoopProfile) -> None:
    _PROFILES[str(kind).upper()] = profile
