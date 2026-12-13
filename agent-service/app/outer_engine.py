"""真正的外循环执行引擎（True Outer Loop，P2）。

把「一次性生成」升级为嵌套循环：
  - for  ：按 stage 顺序遍历子项（outer_item）；
  - while：同一子项反复「生成 → 校验 → 改」，直到完成度达标或到 max_rounds。

半自动（owner 已确认）：
  - 产出 / 校验 / 完成度判定 / stage 推进 —— 自动；
  - 写操作 / 发布 / 需人决策 —— 停（exit_reason=waiting_for_user / stuck），交人。

参考小雷版 LoopManager（core/multi_agent_v2/agents/loop_manager.py）：
  tasks/conditions、stage、iteration、_build_stage_context_block 提示词回填、
  条件未满足时把未满足条件写进下一轮提示词（修复机制）、waiting_for_user 软停。

本模块只负责「迭代引擎」，落地仍走 outer_loop._land_artifact（写操作由确认卡把关）。
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

from app.memory import store
from app.tools.registry import ToolError

SYSTEM_PROMPT = (
    "你是 VTR 教学平台的产物生成助手。\n"
    "【硬性输出格式】只输出产物正文：教案就是教案正文，试卷就是题目，PPT 就是逐页内容。\n"
    "禁止输出：任务执行记录、当前状态、修改说明、我要改什么、「已更新」「根据用户意见」等过程性文字。"
    "这些文字不属于产物，不要写在回答里。\n"
    "结果自包含、可直接使用；不编造不存在的课程/数据。"
)

# 验收条件的启发式判定（宁缺勿误杀：判不了就当满足，不误伤）
_KNOWN_CHECKS = {
    "无重复题": lambda v, t: not any("重复题" in w for w in v.get("warns", [])),
    "主观题带答案": lambda v, t: not any("参考答案" in w or "解析" in w for w in v.get("warns", [])),
    "难度符合策略": lambda v, t: not any("难度策略" in w for w in v.get("warns", [])),
    "有完整结构": lambda v, t: not any("未见" in w for w in v.get("warns", [])),
    "非空": lambda v, t: bool(str(t or "").strip()),
}


def check_acceptance(text: str, validation: dict[str, Any], acceptance: list[str]) -> tuple[bool, list[str]]:
    """返回 (是否全部满足, 未满足条件列表)。判不了的条件按满足处理（不误杀）。"""
    unmet: list[str] = []
    for cond in acceptance or []:
        cond_s = str(cond).strip()
        if not cond_s:
            continue
        checker = _KNOWN_CHECKS.get(cond_s)
        if checker is not None:
            ok = checker(validation, text)
        else:
            # 自定义条件：文本里出现关键词即满足；不含关键词的抽象描述判不了 → 放行
            key = cond_s.strip("：: 。")
            ok = (key in text) if len(key) >= 2 and len(key) <= 12 else True
        if not ok:
            unmet.append(cond_s)
    return (not unmet), unmet


def build_repair_hint(unmet: list[str], validation: dict[str, Any]) -> str:
    """未达标时把未满足条件 + 校验 warn 写进下一轮提示词（小雷版修复机制）。"""
    lines = [f"- {c}" for c in unmet]
    for w in validation.get("warns", [])[:5]:
        lines.append(f"- {w}")
    return (
        "\n\n【上一轮未达标，请针对下面问题修改产物；满意的保留，只改被指出的问题】\n"
        + "\n".join(lines)
    )


def build_stage_context(task: dict[str, Any], stage: int) -> str:
    """构造阶段上下文回填块：已完成阶段 + 上一阶段产出（供本阶段提示词消费）。"""
    cur = int(task.get("currentStage") or 1)
    if cur <= 1 and stage <= 1:
        return ""
    lines: list[str] = ["【阶段上下文（系统提示词回填）】", f"当前阶段：{cur}"]
    items = store.outer_items(str(task["taskId"]))
    done_by_stage: dict[int, list[dict[str, Any]]] = {}
    for it in items:
        if it.get("done"):
            done_by_stage.setdefault(int(it.get("stage") or 1), []).append(it)
    if done_by_stage:
        lines.append("已完成阶段产出：" + ", ".join(f"阶段{s}" for s in sorted(done_by_stage)))
    prev = stage - 1
    prev_items = done_by_stage.get(prev, [])
    if prev_items:
        lines.append(f"\n上一阶段（第 {prev} 阶段）产出摘要：")
        for it in prev_items[-6:]:
            snippet = re.sub(r"\s+", " ", str(it.get("generated") or ""))[:220]
            lines.append(f"  - {it.get('label')}: {snippet}")
    return "\n".join(lines) + "\n\n"


def _stage_runnable(item: dict[str, Any], task: dict[str, Any]) -> bool:
    """只执行当前阶段的任务；阶段依赖未完成则留给后续轮次。"""
    return int(item.get("stage") or 1) <= int(task.get("currentStage") or 1)


def _advance_stage_if_ready(task: dict[str, Any]) -> bool:
    """当前阶段全部子项 done → 推进到下一阶段（越过空阶段）。返回是否推进。"""
    items = store.outer_items(str(task["taskId"]))
    cur = int(task.get("currentStage") or 1)
    stages = sorted({int(i.get("stage") or 1) for i in items})
    in_stage = [i for i in items if int(i.get("stage") or 1) == cur]
    if in_stage and all(i.get("done") for i in in_stage):
        nxt = [s for s in stages if s > cur]
        if nxt:
            store.set_outer_task_engine(str(task["taskId"]), str(task.get("ownerId") or ""), current_stage=nxt[0])
            return True
    return False


def run_engine(
    task_id: str, owner: str, state: dict[str, Any], *,
    wall_cap_s: float = 0.0, max_iterations: int = 0,
) -> dict[str, Any]:
    """运行外循环引擎（一轮可跨多个 stage，受 max_rounds / 墙钟 / 迭代预算约束）。

    返回 {exit_reason, current_stage, total_stages, items:[...], stage_backfills:[...], needs_land}。
    needs_land=True 表示全部子项达标，停在写操作前等人确认（提交）。
    """
    from app import llm, outer_validate

    task = store.get_outer_task(task_id, owner)
    if task is None:
        raise ToolError("任务不存在。", code=404)
    strategy = str(task.get("strategy") or "")
    max_rounds = int(task.get("maxRounds") or 5)
    wall_start = time.monotonic() if wall_cap_s > 0 else None
    iterations = 0
    stage_backfills: list[dict[str, Any]] = []
    exit_reason = ""
    needs_land = False

    while not exit_reason:
        if max_iterations > 0 and iterations >= max_iterations:
            exit_reason = "max_iterations_reached"
            break
        if wall_start is not None and (time.monotonic() - wall_start) > wall_cap_s:
            exit_reason = "wall_cap_reached"
            break
        iterations += 1

        _advance_stage_if_ready(task)
        task = store.get_outer_task(task_id, owner) or task
        items = store.outer_items(task_id)
        stages = sorted({int(i.get("stage") or 1) for i in items})
        cur_stage = int(task.get("currentStage") or 1)

        # ── for：按 stage 顺序遍历 pending 子项 ──
        progressed = False
        for item in items:  # items 已按 seq 排序；stage 升序由遍历顺序 + _stage_runnable 保证
            if item.get("done"):
                continue
            if not _stage_runnable(item, task):
                continue
            progressed = True
            stage = int(item.get("stage") or 1)
            backfill = build_stage_context(task, stage)
            if backfill and not any(b.get("stage") == stage for b in stage_backfills):
                stage_backfills.append({"stage": stage, "text": backfill})

            # 基础指令：用户意见 / 修复提示 + 阶段上下文 + 上一轮产物
            instr_parts = [backfill] if backfill else []
            instr_parts.append(str(item.get("instruction") or ""))
            if item.get("generated"):
                instr_parts.append(f"当前产物（唯一要改的对象）：\n{item['generated']}")
            if not instr_parts or not str(instr_parts[-1]).strip():
                instr_parts.append(
                    f"任务目标：{task['title']}\n全局策略：{strategy or '按目标合理安排'}\n"
                    f"当前子项：{item['label']}\n请针对这一项给出完整、自包含、可直接使用的正文。"
                )
            instruction = "\n\n".join(p for p in instr_parts if p and str(p).strip())

            # ── while：反复生成 → 校验 → 改，直到达标或到 max_rounds ──
            while not item.get("done") and int(item.get("roundNo") or 0) < max_rounds:
                try:
                    text, _ = llm.chat(
                        [{"role": "system", "content": SYSTEM_PROMPT},
                         {"role": "user", "content": instruction}],
                        max_tokens=900,
                        model_name=str(state.get("bot_model") or ""),
                    )
                except llm.ModelUnavailable as exc:
                    raise ToolError(f"生成失败（模型不可用）：{exc}", code=503, retryable=True) from exc

                validation = outer_validate.validate_artifact(text, str(task.get("kind") or ""), strategy)
                store.set_outer_generated(
                    item["itemId"], text, version=int(task.get("currentVersion") or 0),
                    snapshot=text, validation=json.dumps(validation, ensure_ascii=False),
                )
                store.set_outer_item_engine(item["itemId"], round_no=int(item.get("roundNo") or 0) + 1)
                store.add_outer_round(
                    item["itemId"], "system", "engine_generate",
                    json.dumps({"stage": stage, "round": item.get("roundNo"),
                                "validation": validation, "text": text[:600]}, ensure_ascii=False),
                )
                passed, unmet = check_acceptance(text, validation, item.get("acceptance") or [])
                item = store.get_outer_item(item["itemId"]) or item
                if passed:
                    store.set_outer_item_engine(item["itemId"], done=True)
                    store.add_outer_round(item["itemId"], "system", "item_done",
                                          f"阶段{stage} 达标（第 {item.get('roundNo')} 轮）")
                    item["done"] = True
                    break
                # 未达标：把未满足条件写进下一轮提示词（自动修复）
                if unmet or validation.get("warns"):
                    instruction += build_repair_hint(unmet, validation)
                    store.set_outer_item_engine(item["itemId"], instruction=instruction)
            else:
                if not item.get("done"):
                    store.set_outer_task_engine(task_id, owner, exit_reason="max_rounds_reached")
                    exit_reason = "max_rounds_reached"

        if exit_reason:
            break
        if not progressed:
            # 本轮没有可执行子项：检查是否全部完成
            all_done = all(i.get("done") for i in store.outer_items(task_id))
            if all_done:
                if not task.get("exitReason"):
                    store.set_outer_task_engine(task_id, owner, exit_reason="waiting_for_user")
                needs_land = True
                exit_reason = "waiting_for_user"
            else:
                # 阶段未推进但仍有 pending（依赖未满足）→ 停止，避免空转
                store.set_outer_task_engine(task_id, owner, exit_reason="stuck")
                exit_reason = "stuck"
            break

    final = store.get_outer_task(task_id, owner) or task
    final_items = store.outer_items(task_id)
    return {
        "taskId": task_id,
        "exitReason": str(final.get("exitReason") or exit_reason),
        "currentStage": int(final.get("currentStage") or 1),
        "totalStages": len({int(i.get("stage") or 1) for i in final_items}) or 1,
        "items": [
            {"seq": i["seq"], "label": i["label"], "stage": int(i.get("stage") or 1),
             "done": bool(i.get("done")), "roundNo": int(i.get("roundNo") or 0),
             "content": i.get("generated") or "（空）"}
            for i in final_items
        ],
        "stageBackfills": stage_backfills,
        "needsLand": needs_land,
        "iterations": iterations,
    }
