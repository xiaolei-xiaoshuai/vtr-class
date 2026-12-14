"""外循环（Outer Loop）本地执行模块。

不通过 HTTP：外循环状态是 agent 自己的记忆（SQLite），不属于 VTR 业务数据。
主图 execute_node 遇到 ``outer.*`` 工具时调用本模块，不调用 call_tool。

设计原则（见桌面《外循环设计讨论稿 v2》）：
- 一个任务 = 一个长期目标（一套卷子 / 一份教案），包含多个有序子项。
- 每个子项内：search → propose → adjust → lock；lock 后才进下一项。
- 不定时、不爬虫、不自动发布；写操作由主图确认卡把关。
"""

from __future__ import annotations

import json
import re
from typing import Any

from app.memory import store
from app.tools.registry import ToolError, call_tool, get_tool


def _owner(state: dict[str, Any]) -> str:
    return str(state.get("user_id") or "")


def _session(state: dict[str, Any]) -> str:
    return str(state.get("session_id") or "")


def _task(state: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    task_id = str(args.get("taskId") or "").strip()
    task = store.get_outer_task(task_id, _owner(state)) if task_id else None
    if task is None:
        task = store.active_outer_task(_owner(state), _session(state))
    if task is None:
        raise ToolError("当前没有进行中的外循环任务。先说「开始出一套《课程》的卷子」。", code=404)
    return task


def _item(task: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    task_id = str(task["taskId"])
    seq = args.get("seq")
    if seq is not None:
        items = store.outer_items(task_id)
        try:
            idx = int(seq)
        except (TypeError, ValueError):
            raise ToolError("题号要用数字，例如「第 3 题」。", code=400)
        if 0 <= idx < len(items):
            return items[idx]
        raise ToolError(f"这个任务没有第 {idx + 1} 项。", code=404)
    item = store.current_outer_item(task_id)
    if item is None:
        raise ToolError("这个任务的所有 item 都已完成。", code=404)
    return item


def _task_summary(task: dict[str, Any]) -> dict[str, Any]:
    items = store.outer_items(str(task["taskId"]))
    locked = [i for i in items if i["status"] == "locked"]
    current = None
    idx = int(task.get("currentIndex") or 0)
    if 0 <= idx < len(items):
        current = items[idx]
    return {
        "taskId": task["taskId"],
        "title": task["title"],
        "kind": task["kind"],
        "courseId": task.get("courseId") or "",
        "status": task["status"],
        "total": len(items),
        "lockedCount": len(locked),
        "currentIndex": idx,
        "current": current,
        "maxRounds": int(task.get("maxRounds") or 5),
        "exitReason": str(task.get("exitReason") or ""),
        "autoTick": bool(task.get("autoTick")),
        "currentStage": int(task.get("currentStage") or 1),
        "items": [
            {
                "seq": i["seq"],
                "label": i["label"],
                "status": i["status"],
                "picked": i["picked"],
                "rounds": i["rounds"],
            }
            for i in items
        ],
        "locked": [{"label": i["label"], "picked": i["picked"]} for i in locked],
    }


def _land_artifact(
    task: dict[str, Any], items: list[dict[str, Any]], state: dict[str, Any]
) -> dict[str, Any]:
    """定稿后的产物落地（W1）：把模型生成的文本写到 VTR 业务草稿，不发布。

    出题类 → exam.create 空草稿（文本写进 description，不伪造题库 questionId）；
    教案/课件类 → workbench.draft 待审草稿；通用任务或没关联课程 → 只留痕。
    任何失败都降级为「只留痕 + 诚实说明」，绝不让定稿本身失败。
    """
    title = str(task.get("title") or "")
    kind = str(task.get("kind") or "")
    course_id = str(task.get("courseId") or "")
    joined = "\n\n".join(
        f"【{i.get('label') or '第' + str(i.get('seq', 0) + 1) + '项'}】\n"
        f"{i.get('generated') or i.get('picked') or ''}"
        for i in items
        if (i.get("generated") or i.get("picked"))
    ).strip()
    token = str(state.get("token") or "")
    is_exam = kind == "EXAM_PAPER" or any(w in title for w in ("卷", "试题", "小测", "考试"))

    try:
        if is_exam and course_id.isdigit():
            # 模型生成的题目没有可靠题库 id → 落空卷草稿。
            # description 列有长度限制，只放简短摘要，完整产物仍保留在 outer_item 里供核对。
            summary = re.sub(r"\s+", " ", joined).strip()[:180]
            result = call_tool(
                get_tool("exam.create"),
                {
                    "courseId": int(course_id),
                    "title": (title or "外循环生成试卷（待核对）")[:60],
                    "description": f"外循环生成的试卷草稿（待核对补题）。产物摘要：{summary}",
                },
                token,
            )
            exam_id = result.get("id") if isinstance(result, dict) else result
            return {
                "landed": True,
                "landingType": "EXAM_DRAFT",
                "landingRef": str(exam_id or ""),
                "landingNote": (
                    f"已建考试草稿（ID {exam_id}，空卷）。模型生成的题目未自动转成题库题，"
                    "完整内容仍在外循环任务里，请人工核对补题后再发布。"
                ),
            }
        if not is_exam:
            task_type = "LESSON_PLAN" if kind == "LESSON_PLAN" else "GENERIC"
            draft_args: dict[str, Any] = {
                "title": title or "外循环生成产物（待审核）",
                # 全文落地：以前截到 6000 字，长产物（多阶段教案）尾部被切掉且无人察觉。
                "content": joined,
                "taskType": task_type,
            }
            if course_id.isdigit():
                # 关联了课程时挂上课程，草稿才能在课程详情/按课程筛选里被找到。
                draft_args["courseId"] = int(course_id)
            result = call_tool(get_tool("workbench.draft"), draft_args, token)
            artifact_id = result.get("id") if isinstance(result, dict) else result
            base = {
                "landed": True,
                "landingType": "AI_ARTIFACT_DRAFT",
                "landingRef": str(artifact_id or ""),
                "landingNote": "已存为 AI 产物草稿待审核，请到「AI 产物」核对后再使用。",
                # 回传草稿本体，让对话里能直接摆一张可打开的产物卡（不然用户只能看到一句 toast）
                "artifactId": str(artifact_id or ""),
                "artifactTitle": str(draft_args["title"]),
                "artifactStatus": "PENDING_REVIEW",
                "content": joined,
            }
            # PPT / 教案不只留在 AI 产物里：生成真实文件并落到课程
            # （教学课件 / 教案），用户才能在它该在的位置找到。
            try:
                from app.publish import publish_content

                published = publish_content(
                    title=title or draft_args["title"],
                    content=joined,
                    course_id=course_id,
                    token=token,
                    task_type=task_type,
                    kind=kind,
                )
            except Exception as exc:  # noqa: BLE001 - 归档失败仍保留 AI 产物
                published = {"published": False, "reason": str(exc)}
            if published.get("published"):
                base.update(
                    {
                        "landingType": "COURSEWARE",
                        "landingRef": published.get("coursewareId") or "",
                        "businessPath": published.get("path") or "",
                        "businessLabel": published.get("resourceLabel") or "",
                        "businessCourse": published.get("courseName") or "",
                        "fileName": published.get("fileName") or "",
                        "landingNote": (
                            f"已放到《{published.get('courseName') or '课程'}》→ "
                            f"{published.get('resourceLabel')}（{published.get('fileName')}），"
                            "可直接在课程里打开；同时保留在「AI 产物」待审核。"
                        ),
                    }
                )
            elif published.get("reason") not in ("not_exportable", ""):
                base["landingNote"] += (
                    f"（自动归档到课程失败：{published.get('reason')}；"
                    "内容仍完整保留在 AI 产物里。）"
                )
            return base
    except Exception as exc:  # noqa: BLE001 - 落地失败不应让定稿失败
        return {
            "landed": False,
            "landingType": "",
            "landingRef": "",
            "landingNote": f"业务草稿写入失败（{type(exc).__name__}），产物已保留在任务里，请手动核对。",
        }
    return {
        "landed": False,
        "landingType": "",
        "landingRef": "",
        "landingNote": (
            "出题任务未关联课程，未自动建草稿；产物已保留在任务里，请关联课程或手动处理。"
            if is_exam else "产物已保留在任务里，暂无可自动写入的业务草稿。"
        ),
    }


def _parse_validation(raw: Any) -> dict[str, Any]:
    """把 item 里的 validation JSON 解析成 dict；老数据/坏数据给空结构。"""
    if not raw:
        return {}
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
        return parsed if isinstance(parsed, dict) else {}
    except (ValueError, TypeError):
        return {}


def _review_task(task: dict[str, Any]) -> dict[str, Any]:
    """给人看的工作台快照（只读）：子项内容 / 校验 / 阶段 / 迭代。"""
    task_id = str(task["taskId"])
    items = store.outer_items(task_id)
    if not items:
        raise ToolError("这个任务还没有子项。", code=400)
    return {
        **_task_summary(task),
        "taskId": task_id,
        "title": task["title"],
        "mode": str(task.get("mode") or "STEP"),
        "version": int(task.get("currentVersion") or 0),
        "landing": store.outer_landing(task_id),
        "items": [
            {
                "seq": i["seq"],
                "label": i["label"],
                "content": i.get("generated") or i.get("picked") or "（还没生成）",
                "status": i["status"],
                "feedbackCount": int(i.get("feedbackCount") or 0),
                "validation": _parse_validation(i.get("validation")),
                "stage": int(i.get("stage") or 1),
                "done": bool(i.get("done")),
                "roundNo": int(i.get("roundNo") or 0),
                "acceptance": i.get("acceptance") or [],
            }
            for i in items
        ],
    }


def _engine_task(tool: str, task: dict[str, Any], args: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    """生成 / 按意见改 → 统一走外循环引擎（for + while + 校验 + 回填）。

    以前这里是一次性直出：一次 LLM 调用、不重试、不校验到达标、意见套到全部子项，
    且改完不清 done（引擎再跑会直接跳过）。现在只做三件事：
      1) 把目标子项重置为「未达标 + 轮次归零」；
      2) 把意见写进 instruction 和 latest_user_reply（由 carry_over 注入）；
      3) 交给引擎迭代，直到达标 / 触顶 / 需要人。
    """
    from app import outer_engine

    owner = _owner(state)
    task_id = str(task["taskId"])
    items = store.outer_items(task_id)
    if not items:
        raise ToolError("这个任务还没有子项。", code=400)

    strategy = str(args.get("strategy") or task.get("strategy") or "").strip()
    if strategy and strategy != str(task.get("strategy") or ""):
        store.set_outer_task_strategy(task_id, strategy)

    feedback = str(args.get("feedback") or "").strip() if tool == "outer.task_revise" else ""
    if tool == "outer.task_revise" and not feedback:
        raise ToolError("请告诉我要怎么改（例如「第 3 题换简单点，其余保留」）。", code=400)

    seq_filter = args.get("seq")
    if seq_filter is None and feedback:
        # 意见里点名了「第 N 题 / 第 N 项」→ 只改那一项，别把满意的项一起重写
        m = re.search(r"第\s*(\d+)\s*(?:题|项)", feedback)
        if m:
            seq_filter = int(m.group(1)) - 1
    targets = items
    if seq_filter is not None and str(seq_filter).isdigit():
        idx = int(seq_filter)
        if 0 <= idx < len(items):
            targets = [items[idx]]

    for item in targets:
        store.set_outer_item_engine(
            item["itemId"], done=False, round_no=0,
            instruction=feedback,
            add_feedback=1 if tool == "outer.task_revise" else 0,
        )
        if feedback:
            store.add_outer_round(item["itemId"], "user", "revise", feedback[:500])

    # 意见/环境注入口：清掉上一轮的中断状态，让引擎从头接着跑
    store.set_outer_task_engine(
        task_id, owner, latest_user_reply=feedback, pending_question="",
        exit_reason="", status="active",
    )

    result = outer_engine.run_engine(task_id, owner, state)
    updated = store.get_outer_task(task_id, owner) or task
    fresh = {str(i["itemId"]): i for i in store.outer_items(task_id)}
    return {
        "taskId": task_id,
        "version": int(updated.get("currentVersion") or 0),
        "revised": tool == "outer.task_revise",
        "generated": [
            {
                "seq": i["seq"], "label": i["label"],
                "content": (fresh.get(str(i["itemId"])) or {}).get("generated") or "",
            }
            for i in targets
        ],
        **_task_summary(updated),
        **result,
    }


def execute(tool: str, args: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    """执行一个 outer.* 工具，返回可回读的结果 dict。"""
    owner = _owner(state)

    if tool == "outer.task_start":
        title = str(args.get("title") or "").strip()
        if not title:
            raise ToolError(
                "先说清楚目标，例如：开始一个任务：调研、整理、结论。"
                "也可以说出卷 / 教案，我会套用对应模板。",
                code=400,
            )
        # kind 是自由标签：外循环是通用框架，不绑死在出卷 / 教案上。
        # EXAM_PAPER / LESSON_PLAN 只是「没给自定义子项」时的快捷模板。
        kind = str(args.get("kind") or "GENERIC").strip().upper() or "GENERIC"
        raw_items = args.get("items")
        if isinstance(raw_items, str):
            import re as _re
            labels = [x.strip() for x in _re.split(r"[,，、;；]", raw_items) if x.strip()]
        elif isinstance(raw_items, (list, tuple)):
            labels = [str(x).strip() for x in raw_items if str(x).strip()]
        else:
            labels = []
        if not labels:
            if kind == "LESSON_PLAN":
                labels = ["导入", "新授", "练习", "小结", "作业"]
            elif kind == "EXAM_PAPER":
                try:
                    count = max(1, min(30, int(args.get("count") or 1)))
                except (TypeError, ValueError):
                    raise ToolError("题数要用数字。", code=400)
                labels = [f"第 {i + 1} 题" for i in range(count)]
            else:
                try:
                    count = max(1, min(50, int(args.get("count") or 1)))
                except (TypeError, ValueError):
                    raise ToolError("子项数量要用数字。", code=400)
                labels = [f"第 {i + 1} 项" for i in range(count)]
        labels = labels[:50]
        task = store.create_outer_task(
            owner,
            title,
            kind=kind,
            session_id=_session(state),
            course_id=str(args.get("courseId") or ""),
            item_labels=labels,
            mode=str(args.get("mode") or "STEP"),
            strategy=str(args.get("strategy") or ""),
        )
        return {"created": True, **_task_summary(task)}

    if tool == "outer.task_status":
        return _task_summary(_task(state, args))

    if tool == "outer.task_config":
        t = _task(state, args)
        tid, owner = str(t["taskId"]), _owner(state)
        changed: dict[str, Any] = {}
        task_kwargs: dict[str, Any] = {}
        for key, field in (("maxRounds", "max_rounds"), ("autoTick", "auto_tick"),
                           ("exitReason", "exit_reason"), ("currentStage", "current_stage")):
            if key in args and args[key] is not None:
                val = args[key]
                if key == "autoTick":
                    val = str(val).lower() in ("1", "true", "yes", "on")
                task_kwargs[field] = val
                changed[key] = val
        if task_kwargs:
            store.set_outer_task_engine(tid, owner, **task_kwargs)
        item_id = str(args.get("itemId") or "")
        if item_id:
            item_kwargs: dict[str, Any] = {}
            if "stage" in args and args["stage"] is not None:
                item_kwargs["stage"] = int(args["stage"])
            if "acceptance" in args and args["acceptance"] is not None:
                acc = args["acceptance"]
                if isinstance(acc, str):
                    acc = [s.strip() for s in re.split(r"[,，、]", acc) if s.strip()]
                item_kwargs["acceptance"] = list(acc)
            if "instruction" in args and args["instruction"] is not None:
                item_kwargs["instruction"] = str(args["instruction"])
            if item_kwargs:
                store.set_outer_item_engine(item_id, **item_kwargs)
                changed.update(item_kwargs)
        return {"configured": True, "changes": changed, **_task_summary(store.get_outer_task(tid, owner) or t)}

    if tool == "outer.task_run":
        from app import outer_engine
        t = _task(state, args)
        wall_cap = float(args.get("wallCapS") or 0)
        max_iters = int(args.get("maxIterations") or 0)
        result = outer_engine.run_engine(
            str(t["taskId"]), _owner(state), state,
            wall_cap_s=wall_cap, max_iterations=max_iters,
        )
        return {"ran": True, **result}

    if tool == "outer.reply_to_human":
        from app import outer_engine
        t = _task(state, args)
        reply = str(args.get("reply") or "").strip()
        if not reply:
            raise ToolError("请告诉模型你对它那个问题的回答。", code=400)
        res = outer_engine.reply_to_human(str(t["taskId"]), _owner(state), reply)
        # 回答后带着回复继续跑到收敛（遇到下一次问人 / 达标 / 触顶再停）
        result = outer_engine.run_engine(str(t["taskId"]), _owner(state), state)
        return {"replied": True, **res, "after": result}

    if tool == "outer.task_review":
        return _review_task(_task(state, args))

    if tool in ("outer.task_generate", "outer.task_revise"):
        return _engine_task(tool, _task(state, args), args, state)

    if tool == "outer.task_submit":
        t = _task(state, args)
        items = store.outer_items(str(t["taskId"]))
        if not any((i.get("generated") or i.get("picked")) for i in items):
            raise ToolError("还没有产物内容，先生成再定稿。", code=400)
        ok = store.set_outer_task_status(str(t["taskId"]), owner, "completed")
        # 真正的外循环：定稿后完成度归位，退出原因改为完成（之前停在 waiting_for_user）
        store.set_outer_task_engine(str(t["taskId"]), owner, exit_reason="all_done")
        final = store.get_outer_task(str(t["taskId"]), owner) or t
        # ⑥ 落地注入点：业务 profile 决定产物落到什么业务实体（默认 workbench 草稿）
        from app.loop_profile import profile_for
        landing = profile_for(str(final.get("kind") or "")).land(final, items, state)
        store.add_outer_round(
            str(items[0]["itemId"]), "user", "submit",
            f"定稿于第 {final.get('currentVersion') or 0} 版；落地：{landing['landingType'] or '留痕'} "
            f"- {landing['landingNote']}",
        )
        store.add_outer_round(
            str(items[0]["itemId"]), "system", "land",
            json.dumps({k: v for k, v in landing.items() if k != "content"}, ensure_ascii=False),
        )
        return {
            "submitted": bool(ok),
            "status": "completed" if ok else str(final.get("status") or ""),
            "version": int(final.get("currentVersion") or 0),
            "landing": landing,
            **_task_summary(final),
        }

    if tool == "outer.task_pause":
        task = _task(state, args)
        ok = store.set_outer_task_status(str(task["taskId"]), owner, "paused")
        return {"paused": ok, **_task_summary(store.get_outer_task(str(task["taskId"]), owner) or task)}

    if tool == "outer.task_resume":
        task = _task(state, args)
        ok = store.set_outer_task_status(str(task["taskId"]), owner, "active")
        return {"resumed": ok, **_task_summary(store.get_outer_task(str(task["taskId"]), owner) or task)}

    if tool == "outer.item_search":
        task = _task(state, args)
        item = _item(task, args)
        keyword = str(args.get("keyword") or item["label"]).strip()
        course_id = str(task.get("courseId") or args.get("courseId") or "").strip()
        if course_id and course_id != str(task.get("courseId") or ""):
            store.set_outer_task_course(str(task["taskId"]), owner, course_id)
        # 「关联课程《X》」：用 course.list 把课程名解析成真实 id 并写回任务
        course_name = str(args.get("courseName") or "").strip()
        if course_name and not course_id:
            try:
                rows = call_tool(get_tool("course.list"), {}, state.get("token", "")) or []
            except ToolError:
                rows = []
            for row in rows if isinstance(rows, list) else []:
                if isinstance(row, dict) and str(row.get("courseName") or "") == course_name:
                    course_id = str(row.get("id") or "")
                    store.set_outer_task_course(str(task["taskId"]), owner, course_id)
                    break
        candidates: list[dict[str, Any]] = []
        if course_id:
            try:
                rows = call_tool(get_tool("question.list"), {"courseId": int(course_id)}, state.get("token", "")) or []
            except (ToolError, ValueError, TypeError):
                rows = []
            if isinstance(rows, dict):
                rows = rows.get("list") or rows.get("records") or []
            for row in rows if isinstance(rows, list) else []:
                if not isinstance(row, dict):
                    continue
                haystack = f"{row.get('title') or ''} {row.get('stem') or ''} {row.get('chapter') or ''}"
                if not keyword or keyword in ("*", "当前题") or keyword in haystack:
                    candidates.append(
                        {
                            "questionId": row.get("id"),
                            "title": row.get("title") or "",
                            "stem": str(row.get("stem") or "")[:200],
                        }
                    )
        candidates = candidates[:20]
        store.update_outer_item(str(item["itemId"]), status="searching", candidates=candidates)
        store.add_outer_round(str(item["itemId"]), "agent", "search", keyword)
        return {
            "taskId": task["taskId"],
            "itemId": item["itemId"],
            "label": item["label"],
            "keyword": keyword,
            "candidates": candidates,
            "count": len(candidates),
            "hint": "没有题源：先给任务关联课程（说「关联课程《X》」），或用文档导入题库。"
            if not candidates
            else "",
            **_task_summary(task),
        }

    if tool == "outer.item_set":
        task = _task(state, args)
        item = _item(task, args)
        content = str(args.get("content") or "").strip()
        if not content:
            raise ToolError("要给这一项写点内容，例如「这一项：查到三条资料」。", code=400)
        store.update_outer_item(str(item["itemId"]), status="proposed", picked=content)
        store.add_outer_round(str(item["itemId"]), "user", "set", content)
        return {
            "taskId": task["taskId"],
            "itemId": item["itemId"],
            "label": item["label"],
            "picked": content,
            **_task_summary(task),
        }

    if tool == "outer.item_import":
        task = _task(state, args)
        item = _item(task, args)
        course_id = str(task.get("courseId") or "").strip()
        if not course_id:
            raise ToolError("这个任务还没关联课程，先说「关联课程 10」。", code=400)
        section_id = str(args.get("sectionId") or "").strip()
        if not section_id.isdigit():
            raise ToolError("题库导入需要小节 id，例如「导入到小节 2」。", code=400)
        file_path = str(args.get("filePath") or "").strip()
        if not file_path:
            raise ToolError("没有收到文件：先上传一份题库文档附件（PDF / DOCX / TXT / MD）。", code=400)
        from pathlib import Path as _Path

        if not _Path(file_path).is_file():
            raise ToolError("附件文件不存在，请重新上传。", code=400)
        file_name = str(args.get("fileName") or _Path(file_path).name)
        file_type = str(args.get("fileType") or "application/octet-stream")
        with open(file_path, "rb") as fh:
            content = fh.read()
        import httpx as _httpx
        from app.config import VTR_BASE_URL

        try:
            with _httpx.Client(timeout=120) as client:
                resp = client.post(
                    f"{VTR_BASE_URL}/api/learning-resources/questions/import-document",
                    data={"courseId": course_id, "sectionId": section_id},
                    files={"file": (file_name, content, file_type)},
                    headers={"Authorization": str(state.get("token") or "")},
                )
        except _httpx.HTTPError as exc:
            raise ToolError(f"导入请求失败：{exc}", code=502, retryable=True)
        if resp.status_code >= 400:
            raise ToolError(f"题库导入失败（HTTP {resp.status_code}）", code=resp.status_code)
        body = resp.json()
        if body.get("code") != 200:
            raise ToolError(body.get("message") or "题库导入失败", code=int(body.get("code") or 500))
        data = body.get("data") or {}
        questions = data.get("questions") or []
        candidates = [
            {
                "questionId": q.get("id"),
                "title": q.get("title") or "",
                "stem": str(q.get("stem") or "")[:200],
            }
            for q in questions
            if isinstance(q, dict) and q.get("id")
        ]
        store.update_outer_item(str(item["itemId"]), status="searching", candidates=candidates)
        store.add_outer_round(str(item["itemId"]), "agent", "import", f"imported={len(candidates)}")
        return {
            "imported": int(data.get("imported") or len(candidates)),
            "label": item["label"],
            "candidates": candidates,
            "count": len(candidates),
            **_task_summary(task),
        }

    if tool == "outer.item_pick":
        task = _task(state, args)
        item = _item(task, args)
        candidates = item["candidates"]
        try:
            idx = int(args.get("index"))
        except (TypeError, ValueError):
            raise ToolError("要说选第几个候选，例如「用第 2 个」。", code=400)
        if not (0 <= idx < len(candidates)):
            raise ToolError(f"候选只有 {len(candidates)} 个，没有第 {idx + 1} 个。", code=400)
        picked = json.dumps(candidates[idx], ensure_ascii=False)
        store.update_outer_item(str(item["itemId"]), status="proposed", picked=picked)
        store.add_outer_round(str(item["itemId"]), "user", "pick", picked)
        return {
            "taskId": task["taskId"],
            "itemId": item["itemId"],
            "label": item["label"],
            "picked": candidates[idx],
            **_task_summary(task),
        }

    if tool == "outer.item_adjust":
        task = _task(state, args)
        item = _item(task, args)
        note = str(args.get("note") or "").strip()
        if not note:
            raise ToolError("要说清怎么调整，例如「这题太难，换简单点的」。", code=400)
        store.update_outer_item(
            str(item["itemId"]), status="adjusting", note=note, bump_round=True
        )
        store.add_outer_round(str(item["itemId"]), "user", "adjust", note)
        return {
            "taskId": task["taskId"],
            "itemId": item["itemId"],
            "label": item["label"],
            "note": note,
            "rounds": int(item["rounds"]) + 1,
            **_task_summary(task),
        }

    if tool == "outer.item_lock":
        task = _task(state, args)
        item = _item(task, args)
        picked = str(args.get("picked") or item["picked"] or "").strip()
        if not picked:
            raise ToolError("这一项还没选定内容，先选一个候选再锁定。", code=400)
        updated = store.lock_outer_item(str(item["itemId"]), picked)
        return {"locked": True, "picked": picked, **(updated or {})}

    if tool == "outer.task_publish":
        task = _task(state, args)
        if str(task.get("status") or "") != "completed":
            raise ToolError("任务还没完成（还有未锁定的项），先把每一项定了再说发布。", code=409)
        course_id = str(task.get("courseId") or args.get("courseId") or "").strip()
        if not course_id:
            raise ToolError("这个任务还没关联课程，先说「关联课程 10」或书名号课程名。", code=400)
        question_ids: list[int] = []
        skipped: list[str] = []
        for item in store.outer_items(str(task["taskId"])):
            if item["status"] != "locked":
                continue
            raw = str(item.get("picked") or "").strip()
            qid = ""
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    qid = str(parsed.get("questionId") or "")
            except (ValueError, TypeError):
                qid = ""
            if qid.isdigit():
                question_ids.append(int(qid))
            else:
                skipped.append(str(item["label"]))
        if not question_ids:
            raise ToolError("锁定的项里没有可用的题库题目（questionId），无法组卷。", code=400)
        title = str(args.get("title") or task["title"]).strip()
        exam = call_tool(
            get_tool("exam.create"),
            {"courseId": int(course_id), "title": title, "questionIds": question_ids},
            state.get("token", ""),
        )
        return {
            "published": True,
            "examId": exam.get("id") if isinstance(exam, dict) else exam,
            "title": title,
            "questionIds": question_ids,
            "skipped": skipped,
            **_task_summary(task),
        }

    if tool == "outer.item_go":
        task = _task(state, args)
        try:
            seq = int(args.get("seq"))
        except (TypeError, ValueError):
            raise ToolError("要说回到第几项，例如「回头改第 3 题」。", code=400)
        items = store.outer_items(str(task["taskId"]))
        if not (0 <= seq < len(items)):
            raise ToolError(f"这个任务只有 {len(items)} 项。", code=400)
        target = items[seq]
        store.update_outer_item(str(target["itemId"]), status="adjusting")
        with store._lock, store._conn() as conn:
            conn.execute(
                "UPDATE outer_task SET current_index=?, status='active', updated_at=? WHERE task_id=?",
                (seq, __import__("time").time(), task["taskId"]),
            )
        store.add_outer_round(str(target["itemId"]), "user", "go_back", str(seq))
        return {"wentTo": seq, "item": target, **_task_summary(store.get_outer_task(str(task["taskId"]), owner) or task)}

    raise ToolError(f"未知的外循环工具：{tool}", code=400)
