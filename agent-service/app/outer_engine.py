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
from app.loop_profile import LoopProfile, profile_for
from app.tools.registry import ToolError

# 向后兼容：保留旧的函数名（委托默认 profile），避免既有调用/测试断裂
def check_acceptance(text: str, validation: dict[str, Any], acceptance: list[str]) -> tuple[bool, list[str]]:
    return profile_for("GENERIC").check_acceptance(text, validation, acceptance)


def build_repair_hint(unmet: list[str], validation: dict[str, Any]) -> str:
    return profile_for("GENERIC").repair_hint(unmet, validation)


def build_stage_context(task: dict[str, Any], stage: int) -> str:
    return profile_for("GENERIC").carry_over(task, stage)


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
    profile: LoopProfile | None = None,
) -> dict[str, Any]:
    """运行外循环引擎（通用骨架，业务差异由 LoopProfile 注入）。

    返回 {exit_reason, current_stage, total_stages, items, stage_backfills, needs_land,
          pending_question, loop_type}。
    - needs_land=True：全部子项达标，停在写操作前等人确认（提交）。
    - exit_reason=need_human：内循环中断——模型做到一半问人（方案/权限），
      问题写入 pending_question，人回答后由 reply_to_human 注入并续跑。
    """
    from app import llm

    task = store.get_outer_task(task_id, owner)
    if task is None:
        raise ToolError("任务不存在。", code=404)
    prof = profile or profile_for(str(task.get("kind") or ""))
    loop_type = prof.loop_type(task)
    strategy = str(task.get("strategy") or "")
    max_rounds = int(task.get("maxRounds") or 5)
    wall_start = time.monotonic() if wall_cap_s > 0 else None
    iterations = 0
    stage_backfills: list[dict[str, Any]] = []
    exit_reason = ""
    needs_land = False
    generated_any = False

    store.set_outer_task_engine(task_id, owner, engine_running=True)
    try:
        while not exit_reason:
            if wall_start is not None and (time.monotonic() - wall_start) > wall_cap_s:
                exit_reason = "wall_cap_reached"
                break
            # 已全部达标：先于迭代预算判断，避免 max_iterations=1（如「回答后续跑一轮」）误报触顶
            if all(i.get("done") for i in store.outer_items(task_id)):
                if not task.get("exitReason"):
                    store.set_outer_task_engine(task_id, owner, exit_reason="waiting_for_user")
                needs_land = True
                exit_reason = "waiting_for_user"
                break
            if max_iterations > 0 and iterations >= max_iterations:
                exit_reason = "max_iterations_reached"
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
                # ③ carry_over：前面所有 stage 状态 + 用户反馈（由 profile 决定怎么拼）
                backfill = prof.carry_over(task, stage)
                if backfill and not any(b.get("stage") == stage for b in stage_backfills):
                    stage_backfills.append({"stage": stage, "text": backfill})

                # 基础指令：阶段回填(含用户反馈) + 用户意见 / 修复提示 + 上一轮产物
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
                            [{"role": "system", "content": prof.system_prompt},
                             {"role": "user", "content": instruction}],
                            max_tokens=900,
                            model_name=str(state.get("bot_model") or ""),
                        )
                    except llm.ModelUnavailable as exc:
                        raise ToolError(f"生成失败（模型不可用）：{exc}", code=503, retryable=True) from exc

                    # ④ 内循环中断：模型说 NEED_HUMAN → 停人，不把问题当产物写入
                    question = prof.handoff(text, task)
                    if question:
                        store.set_outer_task_engine(
                            task_id, owner, exit_reason="need_human", pending_question=question)
                        store.add_outer_round(
                            item["itemId"], "system", "need_human",
                            json.dumps({"stage": stage, "question": question}, ensure_ascii=False))
                        exit_reason = "need_human"
                        break

                    validation = prof.validate(text, task)
                    store.set_outer_generated(
                        item["itemId"], text, version=int(task.get("currentVersion") or 0),
                        snapshot=text, validation=json.dumps(validation, ensure_ascii=False),
                    )
                    generated_any = True
                    store.set_outer_item_engine(item["itemId"], round_no=int(item.get("roundNo") or 0) + 1)
                    store.add_outer_round(
                        item["itemId"], "system", "engine_generate",
                        json.dumps({"stage": stage, "round": item.get("roundNo"),
                                    "validation": validation, "text": text[:600]}, ensure_ascii=False),
                    )
                    passed, unmet = prof.check_acceptance(text, validation, item.get("acceptance") or [])
                    item = store.get_outer_item(item["itemId"]) or item
                    if passed:
                        store.set_outer_item_engine(item["itemId"], done=True)
                        store.add_outer_round(item["itemId"], "system", "item_done",
                                              f"阶段{stage} 达标（第 {item.get('roundNo')} 轮）")
                        item["done"] = True
                        break
                    # 未达标：把未满足条件写进下一轮提示词（自动修复）
                    if unmet or validation.get("warns"):
                        instruction += prof.repair_hint(unmet, validation)
                        store.set_outer_item_engine(item["itemId"], instruction=instruction)
                else:
                    if not item.get("done"):
                        store.set_outer_task_engine(task_id, owner, exit_reason="max_rounds_reached")
                        exit_reason = "max_rounds_reached"

                # 内循环中断 / 触顶：立即停止整轮，不再往下生成别的子项
                if exit_reason:
                    break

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
    finally:
        # 无论正常结束还是抛异常都要熄灯，否则前端会一直显示「正在工作」
        store.set_outer_task_engine(task_id, owner, engine_running=False)

    # 本轮生成过内容 → 升一个版本（前端靠版本变化判断「产物已就绪」，不再永远第 0 版）
    if generated_any:
        store.bump_outer_version(task_id, owner)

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
        "loopType": loop_type,
        "pendingQuestion": str(final.get("pendingQuestion") or ""),
    }


def reply_to_human(task_id: str, owner: str, reply: str) -> dict[str, Any]:
    """人对「内循环中断」的回答：写入 latest_user_reply（由 ③ carry_over 注入下一轮），
    清空 pending_question，任务恢复 active 可续跑。暂停 ≠ 结束。
    """
    reply = str(reply or "").strip()
    if not reply:
        raise ToolError("请写下你要回答的内容。", code=400)
    task = store.get_outer_task(task_id, owner)
    if task is None:
        raise ToolError("任务不存在。", code=404)
    store.set_outer_task_engine(
        task_id, owner, latest_user_reply=reply, pending_question="",
        exit_reason="", status="active",
    )
    # 给当前 item 记一条回复回执，便于审计
    items = store.outer_items(task_id)
    if items:
        store.add_outer_round(
            items[0]["itemId"], "user", "human_reply",
            json.dumps({"reply": reply[:2000]}, ensure_ascii=False))
    updated = store.get_outer_task(task_id, owner) or task
    return {"replied": True, "taskId": task_id, "status": updated.get("status"),
            "exitReason": updated.get("exitReason") or ""}
