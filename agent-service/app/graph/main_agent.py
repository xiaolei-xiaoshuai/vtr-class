"""主 Agent（LangGraph 主图）。

用户只和它对话；它负责：理解 → 拆解 → 派发 → 汇总 → 回复。
子 Agent 的执行结果以 TaskResult 回传，不直接对用户说话。

图结构：
    route → plan ─┬─(只读)─→ execute → respond
                  ├─(写)──→ confirm → END（等用户确认，一张卡可含多个动作）
                  └─(闲聊)────────────────→ respond
    confirm 之后第二次进入：execute（按顺序执行整批动作）→ respond
"""
from __future__ import annotations

import json
import re
import time
from typing import Any, Callable, Literal, TypedDict

from langgraph.graph import END, StateGraph

from app.guard.policy import RISK_LABEL, confirm_style, needs_confirmation
from app.memory import store
from app.graph.checkpoint import get_checkpointer
from app.guard.injection import looks_like_injection, sanitize_external, strip_instructions
from app.graph.compensation import plan_compensation, summarize_compensation
from app.graph.planner import get_planner
from app.links import verify_line, verify_line_for_results
from app.routing.templates import skeleton_for
from app.usage.tokens import budget_from_env, usage_record
from app.tools.registry import ToolError, call_tool, get_tool, missing_required, normalize_args
from app.config import VTR_BASE_URL


class AgentState(TypedDict, total=False):
    mode: Literal["run", "confirm", "resume"]
    run_id: str
    session_id: str
    user_id: str
    role: str
    message: str
    token: str
    confirm_id: str
    approved: bool
    confirm_name: str
    confirm_stage: str
    pending_r3_stage: str

    route: dict[str, Any]
    plan: list[dict[str, Any]]
    action: dict[str, Any]
    actions: list[dict[str, Any]]
    result: Any
    results: list[dict[str, Any]]
    attachments: list[dict[str, Any]]
    dag: list[dict[str, Any]]
    fanout: dict[str, Any]
    fanout_labels: dict[str, tuple[str, str]]
    fanout_skipped: int
    dag_artifacts: dict[str, dict[str, Any]]
    dag_blocked: dict[str, str]
    next_hint: str
    reply: str
    status: str
    error: dict[str, Any]

    # Planner（可插拔）：回退原因记在这里，done 事件随 planner 字段带出
    plannerFallback: str

    # 供 _compose_reply 用的上下文（从 state 读，不依赖 args 里有 courseName）
    courseName: str
    className: str
    classId: int
    assignmentId: int
    assignmentTitle: str
    studentCount: int
    chapterTitle: str
    coursewareTitle: str
    draftFallback: bool
    # PPT / 教案 自动归档到课程的结果。
    # 必须在这里声明：LangGraph 只给 schema 里声明的键建通道，
    # 不声明的键在节点之间会被丢掉（回复里就少了「已放到《课程》→ 教案」这句）。
    artifactPublish: dict[str, Any]
    usage: dict[str, Any]
    compensations: list[dict[str, Any]]
    failedStep: int
    progress: int
    progress_run_id: str
    resume_from: int
    resumed: bool

    # 规则没命中时是否交给大模型自由回答；以及模型自报的 usage
    answerWithModel: bool
    modelUsage: dict[str, Any]

    # Phase 2：Bot 驱动。当前会话由哪个 bot 说话（None = 通用助手）
    bot_id: str
    bot_name: str
    bot_avatar: str
    bot_persona: str
    bot_agent_prompt: str

    emit: Callable[[dict[str, Any]], None]


def _emit(state: AgentState, event: str, **data: Any) -> None:
    fn = state.get("emit")
    if fn:
        fn({"event": event, **data})


# --------------------------------------------------------------------------
# nodes
# --------------------------------------------------------------------------
FOLLOWUP_HINTS = ("那", "呢", "还有", "再", "它", "这", "刚才", "上面", "上述")
FOLLOWUP_WRITE_WORDS = ("加", "建", "创建", "上传", "删", "改", "发布", "传")
FOLLOWUP_MAX_LEN = 24


def _confirm_pending_suggestion(
    message: str, history: list[dict[str, Any]] | None
) -> dict[str, Any] | None:
    """用户确认上一轮机器人的建议：「就是这个名字，继续做吧」。

    机器人反问里常说「先帮我建一门《X》」；用户回「继续做吧 / 就这个名 / 好，建吧」
    时，把那句建议变成实际动作，不再落到模型自由回答的「待命状态」。
    """
    text = (message or "").strip()
    confirm_words = ("继续", "就这个", "就是这个", "就这名", "是这个名", "好的", "可以", "对", "确认", "行")
    if not any(w in text for w in confirm_words):
        return None
    for item in reversed(history or []):
        if not isinstance(item, dict) or item.get("role") != "assistant":
            continue
        content = str(item.get("content") or "")
        m = re.search(r"先帮我建一门\s*《([^》]{1,60})》", content)
        if m:
            return {
                "kind": "action",
                "agent": "course-builder",
                "tool": "course.create",
                "args": {"courseName": m.group(1).strip()},
                "confidence": 0.8,
                "reason": f"确认上一轮建议：建课程《{m.group(1).strip()}》",
                "followup": True,
            }
        # 上一轮是「课件要挂在某门课下」→ 确认时转成 ppt 大纲生成，并沿用最近课程
        if "课件要挂在" in content:
            return {
                "kind": "action",
                "agent": "workbench-builder",
                "tool": "workbench.ppt_outline",
                "args": {"message": text, "contextTitle": "课件大纲"},
                "confidence": 0.7,
                "reason": "确认上一轮建议：生成课件大纲",
                "followup": True,
            }
    return None


def _followup_intent(message: str, session_id: str, user_id: str = "") -> dict[str, Any] | None:
    """接上一轮：用户说"那课件呢"，指的就是刚才那门课。

    只记住"最近一门课"，不是完整对话记忆；带写动词一律不接。
    """
    text = (message or "").strip()
    if not text or len(text) > FOLLOWUP_MAX_LEN:
        return None
    if any(word in text for word in FOLLOWUP_WRITE_WORDS):
        return None
    if not any(hint in text for hint in FOLLOWUP_HINTS):
        return None
    # 先看本会话，再看用户级记忆：换浏览器 / 第二天接着说也能接上
    course = store.get_session_course(session_id)
    from_memory = False
    if not course and user_id:
        course = store.get_user_memory(user_id, "last_course")
        from_memory = bool(course)
    if not course:
        return None
    if "课件" in text:
        tool, agent = "courseware.list", "course-builder"
    elif "章节" in text or "章" in text:
        tool, agent = "chapter.list", "course-builder"
    elif "详情" in text or "信息" in text or "概况" in text:
        tool, agent = "course.detail", "course-builder"
    elif "作业" in text:
        tool, agent = "assignment.list", "assignment-builder"
    elif "产物" in text:
        tool, agent = "ai.list", "workbench-builder"
    else:
        return None
    reason = f"接上一轮的课程《{course}》" if not from_memory else f"接你上次用的课程《{course}》"
    return {
        "kind": "action",
        "agent": agent,
        "tool": tool,
        "args": {"courseName": course},
        "confidence": 0.7,
        "reason": reason,
        "followup": True,
        "fromMemory": from_memory,
    }


def route_node(state: AgentState) -> AgentState:
    from app.tools.registry import load_tools

    names = [a.get("fileName", "") for a in (state.get("attachments") or []) if a.get("fileName")]
    context: dict[str, Any] = {
        "session_id": state.get("session_id", ""),
        "user_id": state.get("user_id", ""),
        "role": state.get("role", ""),
        "attachmentNames": names,
    }
    tools = load_tools()
    # 可用的工具白名单摘要（去掉内部工具）：给模型 Planner 的上下文用
    context["toolWhitelistSummary"] = "、".join(
        sorted(n for n, s in tools.items() if not s.internal)
    )
    planner = get_planner()
    plan = planner.plan(state.get("message", ""), context)

    # 模型 Planner 可能返回 clarify（它没有规则里的细粒度反问文案），统一映射回 route dict
    if plan.kind in ("action", "clarify", "help"):
        result: dict[str, Any] = {
            "kind": plan.kind,
            "agent": plan.agent,
            "tool": plan.tool,
            "args": plan.args or {},
            "confidence": plan.confidence,
            "reason": plan.reason,
        }
        if plan.kind == "clarify":
            result["reply"] = plan.reply or "请补充一点信息。"
        elif plan.kind == "help":
            # 帮助文案是规则/配置里写好的，必须原样带到 respond，
            # 否则会掉进 _compose_reply 的一条空动作路径。
            result["reply"] = plan.reply or "这句话我没听懂，换个说法试试。"
        for key, value in (("steps", plan.steps), ("dag", plan.dag), ("fanout", plan.fanout)):
            if value:
                result[key] = value
        if plan.attachment:
            result["attachment"] = True
    else:
        # 兜底：任何意外都走规则，行为与现状一致
        result = {"kind": "help", "reply": "这句话我没听懂，换个说法试试。", "confidence": 0.0}

    if result["kind"] in ("help", "clarify"):
        # 先认「就是这个名字，继续做吧」这种对上一轮建议的确认，再认普通接续语
        confirmed = _confirm_pending_suggestion(
            state.get("message", ""), state.get("history") or []
        )
        followup = confirmed or _followup_intent(
            state.get("message", ""), state.get("session_id", ""), state.get("user_id", "")
        )
        if followup:
            result = followup
    state["route"] = result
    if plan.fallback_reason:
        state["plannerFallback"] = plan.fallback_reason
    if result["kind"] == "help" and _should_answer_with_model(state, result):
        # 规则没命中：不吐能力清单，交给 respond 用模型回答真正的问题；
        # 模型不可用时由 respond 直接说明不可用，不回退帮助文案。
        state["answerWithModel"] = True
        state["status"] = "DONE"
    elif result["kind"] == "clarify":
        # 反问是路由的一部分（缺哪个参数），不属于"模板兜底"，保留。
        state["reply"] = result.get("reply", "")
        state["status"] = "DONE"
    _emit(
        state,
        "route",
        kind=result["kind"],
        tool=result.get("tool"),
        confidence=result.get("confidence"),
        reason=result.get("reason"),
    )
    return state


MAX_ATTACHMENTS = 3


def _should_answer_with_model(state: AgentState, result: dict[str, Any]) -> bool:
    """规则没命中时，交给大模型自由回答。

    这里不再区分「你能做什么」这类问题，也不再检查模型是否配置：
    能力清单已经写进系统提示词，由模型来答；模型不可用时如实说不可用，
    不回退到硬编码的帮助文案。
    """
    return result.get("kind") == "help"



def _public_args(args: dict[str, Any]) -> dict[str, Any]:
    """确认卡/事件里不能出现服务器本地路径和文件内容。

    同时把"解析用的名字"翻译成"给用户看的名字"：
    assignmentTitle → assignmentTitle（确认卡要显示作业标题，不是 id）
    examTitle / examName 保留。
    """
    public = {
        k: v
        for k, v in (args or {}).items()
        if not str(k).startswith("_") and k not in ("filePath", "fileContent")
    }
    return public


def _expand_attachments(state: AgentState, raw_steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """附件 → 两个动作：先上传文件拿 fileUrl，再建课件记录。

    文件内容不进动作参数（否则会被塞进 SQLite 和 SSE），只带本地路径；
    上传步骤执行时由 registry 读文件，执行完把 fileUrl 交给下一步。
    """
    files = state.get("attachments") or []
    if not files:
        return raw_steps
    # 名单文件解析：把附件路径注入 class.parse_roster（只解析，不写库）
    parse_index = next((i for i, step in enumerate(raw_steps) if step.get("tool") == "class.parse_roster"), None)
    if parse_index is not None:
        item = files[0]
        step = dict(raw_steps[parse_index])
        args = dict(step.get("args") or {})
        args.setdefault("fileName", sanitize_external(str(item.get("fileName") or "名单"), max_chars=80))
        args["fileType"] = str(item.get("fileType") or "application/octet-stream")
        args["filePath"] = item.get("filePath", "")
        step["args"] = args
        out = list(raw_steps)
        out[parse_index] = step
        return out
    index = next((i for i, step in enumerate(raw_steps) if step.get("tool") == "courseware.create"), None)
    if index is None:
        return raw_steps

    base = dict(raw_steps[index].get("args") or {})
    course_args = {key: base[key] for key in ("courseName", "courseId") if base.get(key)}
    pairs: list[dict[str, Any]] = []
    for item in files[:MAX_ATTACHMENTS]:
        # 文件名也是用户给的文本：去掉控制字符和指令型句子，避免变成标题注入
        name = sanitize_external(str(item.get("fileName") or "课件"), max_chars=80) or "课件"
        file_type = str(item.get("fileType") or "application/octet-stream")
        file_size = int(item.get("fileSize") or 0)
        pairs.append(
            {
                "tool": "courseware.upload",
                "args": {
                    "fileName": name,
                    "fileType": file_type,
                    "fileSize": file_size,
                    "filePath": item.get("filePath", ""),
                },
            }
        )
        pairs.append(
            {
                "tool": "courseware.create",
                "args": {
                    **course_args,
                    "title": name,
                    "fileName": name,
                    "fileType": file_type,
                    "fileSize": file_size,
                    "_defer_file": True,
                },
            }
        )
    return raw_steps[:index] + pairs + raw_steps[index + 1 :]


def _draft_content(tool: str, course_name: str, message: str) -> tuple[str, str]:
    """模型未配置时，先把模板骨架 + 提示词落成草稿；不伪造生成内容。

    骨架统一来自 `app/routing/templates.py`（24 个模板），避免两处不一致。
    """
    label, sections, _needs_course = skeleton_for(tool)
    safe_prompt, removed = strip_instructions(message or "")
    lines = [
        f"【模板草稿 · 未调用模型】{label}",
        f"课程：{course_name or '（未指定）'}",
        f"提示词：{safe_prompt.strip()}",
        "",
        "说明：当前环境未配置模型（Kimi API），这份内容只有模板骨架和提示词，",
        "需要教师补全，或复制提示词到工作台「AI 教学助理」生成后再粘贴回来。",
    ]
    if removed:
        lines.append(f"（提示词里有 {removed} 行疑似指令型文字，已按普通文本剥离，未执行。）")
    lines.append("")
    for index, section in enumerate(sections, start=1):
        lines.append(f"{index}. {section}")
        lines.append("   （待补充）")
    return label, "\n".join(lines)


def _auto_publish_artifact(
    state: "AgentState", tool_name: str, args: dict[str, Any], data: Any
) -> None:
    """工作台产物生成后，PPT / 教案顺手落到课程（教学课件 / 教案）。

    失败不改变本轮结果：产物仍在「AI 产物」里，回复只多一句诚实说明。
    """
    if not isinstance(data, dict) or not data.get("id"):
        return
    title = str(data.get("title") or "")
    content = str(data.get("content") or "")
    if not content.strip():
        return
    course_id = data.get("courseId") or args.get("courseId") or state.get("courseId")
    task_type = str(data.get("taskType") or "")
    try:
        from app.publish import publish_content

        info = publish_content(
            title=title,
            content=content,
            course_id=course_id,
            token=state.get("token", ""),
            task_type=task_type,
            kind=tool_name,
        )
    except Exception as exc:  # noqa: BLE001 - 归档失败不能影响回答
        info = {"published": False, "reason": str(exc)}
    if info.get("published") or info.get("reason") not in ("not_exportable", ""):
        state["artifactPublish"] = info


def _published_note(state: "AgentState") -> str:
    info = state.get("artifactPublish") or {}
    if not info.get("published"):
        reason = str(info.get("reason") or "")
        if reason and reason != "not_exportable":
            return f"\n（自动放到课程失败：{reason}；内容已完整保存在「AI 产物」。）"
        return ""
    label = info.get("resourceLabel") or "课程资源"
    course = info.get("courseName") or "课程"
    path = info.get("path") or "/courseware"
    return f"\n已放到《{course}》→ {label}：[打开{label}]({path})。同时保留在「AI 产物」待审核。"


def _workbench_draft_fallback(
    state: AgentState, action: dict[str, Any], exc: "ToolError"
) -> dict[str, Any] | None:
    """workbench.* 因模型未配置失败时，落一份模板草稿；其他错误不兜底。"""
    tool = action.get("tool", "")
    if not tool.startswith("workbench.") or tool == "workbench.draft":
        return None
    message = exc.message or ""
    if "Kimi" not in message and "模型" not in message:
        return None
    args = action.get("args") or {}
    course_name = str(args.get("courseName") or state.get("courseName") or "")
    prompt = str(args.get("message") or "")
    label, content = _draft_content(tool, course_name, prompt)
    draft_args: dict[str, Any] = {
        "title": f"{label}草稿 · {course_name}" if course_name else f"{label}草稿",
        "content": content,
        "specId": tool.split(".", 1)[-1],
        "taskType": "WORKBENCH_TEMPLATE",
    }
    course_id = args.get("courseId")
    if course_id:
        draft_args["courseId"] = course_id
    _emit(
        state,
        "tool_result",
        tool=tool,
        ok=False,
        message="模型未配置，已改为保存模板草稿",
    )
    spec = get_tool("workbench.draft")
    _emit(state, "tool_start", tool="workbench.draft", args=_public_args(draft_args), risk=spec.risk)
    try:
        data = call_tool(spec, draft_args, state.get("token", ""))
    except ToolError as draft_exc:
        _emit(state, "tool_result", tool="workbench.draft", ok=False, message=draft_exc.message)
        return None
    state["draftFallback"] = True
    return data


def _fill_assignment_students(state: AgentState, args: dict[str, Any], class_id: Any) -> bool:
    """把教学班的学生名单填进作业发布范围；失败时写好说明并返回 False。"""
    try:
        students = _items(
            call_tool(
                get_tool("class.students"),
                {"classId": class_id, "page": 1, "size": 200},
                state.get("token", ""),
            )
        )
    except ToolError as exc:
        _emit(state, "gather", ok=False, tool="class.students", message=exc.message)
        state["reply"] = f"我没法读取这个班的学生名单（{exc.message}），所以还没有布置作业。"
        state["status"] = "DONE"
        return False
    student_ids = [item.get("id") for item in students if isinstance(item, dict) and item.get("id")]
    if not student_ids:
        state["reply"] = f"教学班《{state.get('className', '')}》里还没有学生，先加学生再布置作业。"
        state["status"] = "DONE"
        return False
    args["targetStudentIds"] = student_ids
    args["publishType"] = "SELECTED"
    state["studentCount"] = len(student_ids)
    return True


def _prepare_action(
    state: AgentState,
    tool_name: str,
    raw_args: dict[str, Any],
    will_create: frozenset[str] = frozenset(),
) -> dict[str, Any] | None:
    """把一个"想做的事"补全成"能执行的事"：先查后做、字段映射、前置拒绝。

    返回 None 表示已经写好了给用户的说明（state['reply'] / state['status']），不再往下走。
    """
    spec = get_tool(tool_name)

    # 文件上传：参数里带本地路径，原样保留（body 只有 file，由 registry 读文件）
    if tool_name == "courseware.upload":
        return dict(raw_args)

    # 外循环建任务：标题里的《课程名》能对上已建课程时挂上 courseId，
    # 这样定稿草稿才挂得住课程（按课程筛、课程详情里能找到）。对不上就照旧留空，不拦。
    if tool_name == "outer.task_start":
        args = normalize_args(spec, dict(raw_args))
        if not args.get("courseId"):
            name = str(raw_args.get("courseName") or "").strip()
            if not name:
                found = re.search(r"《([^》]{1,60})》", str(args.get("title") or ""))
                name = found.group(1).strip() if found else ""
            if name:
                course_id = _resolve_course(dict(state), {"courseName": name})
                if course_id:
                    args["courseId"] = str(course_id)
        return args

    # 学生提交作业：assignmentTitle → assignmentId（读「我的作业」）
    if tool_name == "student.submit_assignment":
        args = normalize_args(spec, raw_args)
        if not _resolve_student_assignment(state, args):
            return None
        return args

    # 学生开始考试：考试标题 → 考试 id（读该课程已发布考试）
    if tool_name == "student.exam_start":
        args = normalize_args(spec, raw_args)
        if not _resolve_student_exam(state, args):
            return None
        return args

    # 学生提交答卷：attemptId / answers 在执行期由上一步 exam_start 的返回值填入，
    # 这里只保留内部标记（_defer_attempt / answerText），不能被 normalize_args 过滤掉。
    if tool_name == "student.exam_submit":
        return dict(raw_args)

    # 学生域：课程按「我加入的课程」解析；没点名且只有一门课时自动使用。
    if tool_name.startswith("student."):
        args = normalize_args(spec, raw_args)
        if tool_name in {
            "student.study_report",
            "student.mistakes",
            "student.attempts",
            "student.questions",
            "student.exams",
            "student.practice_paper",
            "student.favorites",
            "student.favorite",
            "student.unfavorite",
            "student.submit_practice",
        } and not args.get("courseId"):
            course_id = _resolve_student_course(state, args)
            if course_id is None:
                return None
            # 解析出来的 id 必须写回参数：_resolve_student_course 里点名的分支
            # 只返回 id 不落 args，不写回就会在缺参检查时被拦下。
            args["courseId"] = course_id
        if tool_name in {"student.favorite", "student.unfavorite", "student.submit_practice"}:
            if not args.get("id"):
                if not _resolve_question_id(state, args):
                    return None
                args["id"] = args.get("questionId")
            resolved = args.get("_question_resolved") or {}
            state["questionTitle"] = str(resolved.get("title") or args.get("questionTitle") or "")
        state["courseName"] = args.get("courseName") or state.get("courseName", "")
        return args

    # 论坛互动 / 管理：帖子标题 → 帖子 id（管理类要真实 id，不能猜）
    if tool_name in (
        "forum.audit",
        "forum.pin",
        "forum.cancel_pin",
        "forum.delete_post",
        "forum.like",
        "forum.comment",
        "forum.delete_comment",
    ):
        probe = dict(raw_args)
        ok = (
            _resolve_forum_comment(state, probe)
            if tool_name == "forum.delete_comment"
            else _resolve_forum_post(state, probe)
        )
        if not ok:
            return None
        args = normalize_args(spec, probe)
        if tool_name == "forum.delete_post":
            try:
                detail = _forum_detail(state, args.get("id") or args.get("postId"))
            except ToolError as exc:
                _emit(state, "gather", ok=False, tool="forum.post_detail", message=exc.message)
                detail = {}
            comments = detail.get("comments") if isinstance(detail, dict) else None
            n = len(comments) if isinstance(comments, list) else 0
            args["_impact"] = f"将删除 1 条帖子" + (f"，连带 {n} 条关联评论" if n else "")
        return args

    # 公告写操作（管理员）：标题 → 真实 id；PUT 是整条覆盖，先用旧值补齐
    if tool_name in (
        "notice.create",
        "notice.update",
        "notice.delete",
        "notice.publish",
        "notice.withdraw",
        "notice.pin",
    ):
        if tool_name == "notice.create":
            return normalize_args(spec, dict(raw_args))
        probe = dict(raw_args)
        record = _lookup_notice_record(state, probe)
        if record is None:
            return None
        args = normalize_args(spec, probe)
        if tool_name == "notice.update":
            record = record if isinstance(record, dict) else {}
            for key in ("content", "type", "targetUser", "publishTime", "expireTime", "attachmentUrl"):
                if args.get(key) in (None, "") and record.get(key) is not None:
                    args[key] = record[key]
            args["title"] = args.get("title") or record.get("title") or probe.get("noticeTitle")
        if tool_name == "notice.delete":
            comments = record.get("comments") if isinstance(record, dict) else None
            n = len(comments) if isinstance(comments, list) else 0
            args["_impact"] = f"将删除 1 条公告" + (f"，连带 {n} 条关联评论" if n else "")
        return args

    # 课程资源审核 / 重建索引：课程 + 文档名 → 资源 id
    if tool_name in ("ai-resource.review", "ai-resource.reindex"):
        probe = dict(raw_args)
        if not _resolve_course_resource(state, probe):
            return None
        return normalize_args(spec, probe)

    # 题库主观题批阅 / 文档解析入库
    if tool_name in ("question.review_pending",):
        args = normalize_args(spec, raw_args)
        if not args.get("courseId"):
            course_id = _resolve_course(state, args)
            if course_id is None:
                return None
            args["courseId"] = course_id
        return args
    if tool_name == "question.review_attempt":
        return normalize_args(spec, dict(raw_args))
    if tool_name in ("question.parse_document", "question.import_document"):
        probe = dict(raw_args)
        if not probe.get("courseId"):
            course_id = _resolve_course(state, probe)
            if course_id is None:
                return None
            probe["courseId"] = course_id
        if not _resolve_section(state, probe):
            return None
        if not _pick_attachment(state, probe):
            return None
        return probe

    # 章节测验：标题 → 测验 id；PUT 整条覆盖，先用详情补齐 sectionId / 题目
    if tool_name in ("quiz.detail", "quiz.create", "quiz.update", "quiz.publish", "quiz.archive", "quiz.delete"):
        probe = dict(raw_args)
        if tool_name == "quiz.create":
            args = normalize_args(spec, probe)
            if not args.get("courseId"):
                course_id = _resolve_course(state, args)
                if course_id is None:
                    return None
                args["courseId"] = course_id
            probe["courseId"] = args["courseId"]
            if not _resolve_section(state, probe):
                return None
            args["sectionId"] = probe["sectionId"]
            args["chapter"] = args.get("chapter") or probe.get("sectionTitle")
            return args
        if not _resolve_quiz(state, probe):
            return None
        args = normalize_args(spec, probe)
        if tool_name == "quiz.update":
            try:
                detail = call_tool(get_tool("quiz.detail"), {"id": args["id"]}, state.get("token", ""))
            except ToolError as exc:
                _emit(state, "gather", ok=False, tool="quiz.detail", message=exc.message)
                state["reply"] = f"我没法读取这场测验的详情（{exc.message}），所以没有改。"
                state["status"] = "DONE"
                return None
            detail = detail if isinstance(detail, dict) else {}
            for key in ("description", "totalScore", "durationMinutes", "attemptLimit", "startAt", "shuffleQuestions"):
                if args.get(key) is None:
                    args[key] = detail.get(key)
            args["title"] = args.get("title") or detail.get("title")
            args["sectionId"] = args.get("sectionId") or detail.get("sectionId")
            args["chapter"] = args.get("chapter") or detail.get("chapter")
            questions = [
                {"questionId": q.get("id"), "score": q.get("score") or 10}
                for q in (detail.get("questions") or [])
                if isinstance(q, dict) and q.get("id")
            ]
            if questions:
                args["questions"] = questions
        if tool_name == "quiz.publish":
            try:
                detail = call_tool(get_tool("quiz.detail"), {"id": args["id"]}, state.get("token", ""))
            except ToolError as exc:
                _emit(state, "gather", ok=False, tool="quiz.detail", message=exc.message)
                detail = None
            questions = [
                q
                for q in (detail.get("questions") or [] if isinstance(detail, dict) else [])
                if isinstance(q, dict) and q.get("id")
            ]
            if questions:
                args["_impact"] = f"这场章节测验共有 {len(questions)} 道组卷题目"
        return args
    if tool_name == "quiz.review_pending":
        args = normalize_args(spec, raw_args)
        if not args.get("courseId"):
            course_id = _resolve_course(state, args)
            if course_id is None:
                return None
            args["courseId"] = course_id
        return args
    if tool_name == "quiz.review_answer":
        return normalize_args(spec, dict(raw_args))

    # 作业批量给分 / 催交：作业标题 → assignmentId；批量给分再把提交记录 id 拉出来
    if tool_name in ("assignment.batch_review", "assignment.remind"):
        probe = dict(raw_args)
        if not _resolve_assignment(state, probe):
            return None
        args = normalize_args(spec, probe)
        args["id"] = probe.get("assignmentId")
        if tool_name == "assignment.batch_review":
            try:
                submissions = _fetch_submissions(state, probe.get("assignmentId"))
            except ToolError as exc:
                _emit(state, "gather", ok=False, tool="assignment.submissions", message=exc.message)
                state["reply"] = f"我没法读取这份作业的提交记录（{exc.message}），所以没有批量打分。"
                state["status"] = "DONE"
                return None
            ids = [
                s.get("id")
                for s in submissions
                if isinstance(s, dict) and s.get("id")
                and str(s.get("status") or "").upper() not in ("", "NOT_SUBMITTED", "DRAFT")
            ]
            if not ids:
                state["reply"] = f"作业《{probe.get('assignmentTitle')}》还没有任何提交，没法批量给分。"
                state["status"] = "DONE"
                return None
            args["submissionIds"] = ids
            args["_submissionCount"] = len(ids)
            args["_impact"] = f"将影响 {len(ids)} 条提交，每条都会通知学生"
        if tool_name == "assignment.remind":
            totals = _submission_totals(state, probe.get("assignmentId"))
            if totals is not None:
                total, submitted = totals
                args["_impact"] = (
                    f"应交 {total} 人，已交 {submitted} 人，"
                    f"剩余 {total - submitted} 人尚未提交，将只提醒这 {total - submitted} 人"
                )
        return args

    # 考试改 / 删 / 归档：标题 → 考试 id；改考试用详情补齐整条覆盖需要的旧字段（含题目）
    if tool_name in ("exam.update", "exam.delete", "exam.archive"):
        probe = dict(raw_args)
        if not _resolve_exam_for_write(state, probe, need_body=(tool_name == "exam.update")):
            return None
        args = normalize_args(spec, probe)
        if tool_name == "exam.archive":
            status = str(probe.get("_examStatus") or "").upper()
            exam_title = args.get("examTitle") or probe.get("examTitle") or "这场考试"
            if status == "DRAFT":
                state["reply"] = (
                    f"《{exam_title}》还是草稿，不用归档：要给学生做就先发布，"
                    "要放弃就直接删除。归档是给已发布考试用的。"
                )
                state["status"] = "DONE"
                return None
            if status == "ARCHIVED":
                state["reply"] = f"《{exam_title}》已经归档了，不用重复归档。"
                state["status"] = "DONE"
                return None
            args["_impact"] = "归档后学生端不再显示；后端没有恢复端点，归档后不能编辑或删除"
            return args
        if tool_name == "exam.delete":
            try:
                result = call_tool(get_tool("exam.results"), {"id": args["id"]}, state.get("token", ""))
            except ToolError as exc:
                _emit(state, "gather", ok=False, tool="exam.results", message=exc.message)
                result = None
            info = (result or {}).get("exam") if isinstance(result, dict) else None
            student_count = info.get("studentCount") if isinstance(info, dict) else None
            try:
                student_count = int(student_count)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                student_count = 0
            if student_count > 0:
                args["_impact"] = f"有 {student_count} 人已作答，删除后无法恢复"
        return args

    # 章节：courseName → courseId；chapterTitle → title
    if tool_name == "chapter.create":
        args = dict(raw_args)
        if args.get("courseName") and not args.get("courseId"):
            # 同一张确认卡里上一步刚建了这门课：先不解析，执行时再解析
            if args["courseName"] in will_create:
                args["_defer_course"] = True
            else:
                resolved = _resolve_course(state, args)
                if resolved is None:
                    return None
                args["courseId"] = resolved
        if args.get("chapterTitle") and not args.get("title"):
            args["title"] = args["chapterTitle"]
        return args

    # 建课：必须填开课院系，不知道就去学校结构里取一个，而不是瞎猜
    if tool_name == "course.create":
        args = normalize_args(spec, raw_args)
        if not args.get("teachingDepartment"):
            resolved = _resolve_department(state, args)
            if resolved is None:
                return None
            args["teachingDepartment"] = resolved
        return args

    # 课程归档 / 恢复：归档从「我管理的 ACTIVE 课程」解析，恢复必须从 ARCHIVED 列表解析，
    # 否则已归档的课在 /api/courses 里根本看不到。两者都要求精确课程名。
    if tool_name in ("course.archive", "course.restore"):
        args = normalize_args(spec, raw_args)
        if not args.get("courseId"):
            resolved = (
                _resolve_managed_course(state, args, status="ARCHIVED")
                if tool_name == "course.restore"
                else _resolve_managed_course(state, args, status="ACTIVE")
            )
            if resolved is None:
                return None
            args["courseId"] = resolved
        state["courseName"] = args.get("courseName", "")
        return args

    # 作业：列表先解析课程/班级；布置作业默认 TEXT，点名了班级就只发给这个班
    if tool_name == "assignment.list":
        args = normalize_args(spec, raw_args)
        if args.get("courseName") and not args.get("courseId"):
            resolved = _resolve_course(state, args)
            if resolved is None:
                return None
            args["courseId"] = resolved
        if args.get("className") and not args.get("classId"):
            resolved = _resolve_class(state, args)
            if resolved is None:
                return None
            state["classId"] = resolved
        return args

    if tool_name == "assignment.create":
        # `_defer_course` / `_defer_class`：跨域写编排里课程和班级可能也是这一批刚建的，
        # 执行到这一步再解析，规划阶段先留着标记。
        internals = {k: v for k, v in raw_args.items() if str(k).startswith("_")}
        args = normalize_args(spec, raw_args)
        args.update(internals)
        if args.get("courseName") and not args.get("courseId"):
            if args["courseName"] in will_create:
                args["_defer_course"] = True
                if args.get("className"):
                    args["_defer_class"] = True
            else:
                resolved = _resolve_course(state, args)
                if resolved is None:
                    return None
                args["courseId"] = resolved
        state["courseName"] = args.get("courseName", "")
        state["assignmentTitle"] = args.get("title", "")

        if args.get("className") and not args.get("_defer_class"):
            resolved = _resolve_class(state, args)
            if resolved is None:
                return None
            if not _fill_assignment_students(state, args, resolved):
                return None
        elif not args.get("className"):
            args["publishType"] = "ALL"
            state["studentCount"] = 0

        if not args.get("description"):
            args["description"] = f"由教学智能体创建：{args.get('title', '')}"
        return args

    # 作业批改（P10）：先解析作业，再解析"学生 → 最近一次提交"。
    # 提交列表的页码/条数用默认值，studentId/status 交给 _compose_reply 侧过滤。
    if tool_name == "assignment.submissions":
        args = normalize_args(spec, raw_args)
        if args.get("className") and not state.get("classId"):
            resolved = _resolve_class(state, args)
            if resolved is None:
                return None
            state["classId"] = resolved
        if not args.get("assignmentId"):
            if _resolve_assignment(state, args) is None:
                return None
        return args

    if tool_name == "assignment.review":
        args = normalize_args(spec, raw_args)
        if not args.get("assignmentId"):
            if _resolve_assignment(state, args) is None:
                return None
        if not args.get("submissionId"):
            if _resolve_submission(state, args) is None:
                return None
        state["score"] = args.get("score")
        return args

    # 工作台班级/学生（P8）：className → 工作台班级 id；移除学生再解析 studentId。
    # 注意这里查的是 /api/workbench/classes，不是 VTR 教学班 /api/classrooms。
    if tool_name == "workbench.class_list":
        return normalize_args(spec, raw_args)

    if tool_name == "workbench.class_create":
        args = normalize_args(spec, raw_args)
        if not args.get("name"):
            state["reply"] = "要建的班叫什么名字？例如：在工作台建一个班叫高一(3)班。"
            state["status"] = "DONE"
            return None
        state["className"] = args["name"]
        return args

    if tool_name == "workbench.class_rename":
        args = normalize_args(spec, raw_args)
        if _resolve_workbench_class(state, args) is None:
            return None
        return args

    if tool_name == "workbench.student_list":
        args = normalize_args(spec, raw_args)
        if not args.get("id") and _resolve_workbench_class(state, args) is None:
            return None
        return args

    if tool_name == "workbench.class_overview":
        args = normalize_args(spec, raw_args)
        if not args.get("id") and _resolve_workbench_class(state, args) is None:
            return None
        return args

    if tool_name == "workbench.student_add":
        args = normalize_args(spec, raw_args)
        if not args.get("name"):
            state["reply"] = "要加的学生叫什么名字？例如：给工作台的高一(3)班加个学生叫李雷。"
            state["status"] = "DONE"
            return None
        if not args.get("id") and _resolve_workbench_class(state, args) is None:
            return None
        return args

    if tool_name == "workbench.student_remove":
        args = normalize_args(spec, raw_args)
        if not args.get("id") and _resolve_workbench_class(state, args) is None:
            return None
        if not args.get("studentId"):
            student_id = _resolve_workbench_student(state, args)
            if student_id is None:
                return None
            args["studentId"] = student_id
        return args

    # 工作台课表 / 值日写入（P3）：className → 工作台班级 id；
    # 值日学生再按姓名 / 学号 / id 解析成学生 stateId，避免写错人。
    if tool_name in ("workbench.timetable_set", "workbench.timetable_remove"):
        args = normalize_args(spec, raw_args)
        if not args.get("id") and _resolve_workbench_class(state, args) is None:
            return None
        if args.get("day") is None or not args.get("period"):
            state["reply"] = "排课要说清周几、第几节，例如：给工作台高一(3)班排周一第1节。"
            state["status"] = "DONE"
            return None
        return args

    if tool_name == "workbench.duty_set":
        args = normalize_args(spec, raw_args)
        if not args.get("id") and _resolve_workbench_class(state, args) is None:
            return None
        refs = [str(x).strip() for x in (args.get("students") or []) if str(x).strip()]
        if not refs:
            state["reply"] = "要排哪几位学生值日？把姓名说全，例如：张三、李四。"
            state["status"] = "DONE"
            return None
        resolved = _resolve_workbench_students(state, args, refs)
        if resolved is None:
            return None
        args["students"] = resolved
        return args

    if tool_name == "workbench.duty_clear":
        args = normalize_args(spec, raw_args)
        if not args.get("id") and _resolve_workbench_class(state, args) is None:
            return None
        return args

    # 工作台座位 / 成绩写入（P3 第二批）：className → 班级 id；
    # 学生按姓名 / 学号 / id 解析成 stateId；成绩的考试先按标题交给后端解析。
    if tool_name in ("workbench.seat_set", "workbench.seat_clear"):
        args = normalize_args(spec, raw_args)
        if not args.get("id") and _resolve_workbench_class(state, args) is None:
            return None
        if not args.get("student"):
            student_id = _resolve_workbench_student(state, args)
            if student_id is None:
                return None
            args["student"] = student_id
        if tool_name == "workbench.seat_set" and not args.get("seat"):
            state["reply"] = "要安排到哪个座位？例如：第3排第2列，或座位键 2-1 / L0。"
            state["status"] = "DONE"
            return None
        return args

    # 工作台自动排座（P3 第三批）：className → 班级 id；排数 / 列数交给路由已校验。
    if tool_name == "workbench.seat_auto":
        args = normalize_args(spec, raw_args)
        if not args.get("id") and _resolve_workbench_class(state, args) is None:
            return None
        return args

    # 工作台整表调课（P3 第四批）：className → 班级 id；cells 交给路由已校验。
    if tool_name == "workbench.timetable_batch":
        args = normalize_args(spec, raw_args)
        if not args.get("id") and _resolve_workbench_class(state, args) is None:
            return None
        cells = args.get("cells")
        if not isinstance(cells, list) or not cells:
            state["reply"] = "要整表调课哪些格？说清「周几 + 第几节」，例如：周一第1节 正课、周二第1节 早读。"
            state["status"] = "DONE"
            return None
        return args

    if tool_name in ("workbench.score_set", "workbench.score_clear"):
        args = normalize_args(spec, raw_args)
        if not args.get("id") and _resolve_workbench_class(state, args) is None:
            return None
        if not args.get("exam"):
            exam = str(state.get("examName") or args.get("examName") or "").strip()
            if not exam:
                state["reply"] = "要登记哪场考试的成绩？把考试标题说全，例如：《期中考试》。"
                state["status"] = "DONE"
                return None
            args["exam"] = exam
        if not args.get("student"):
            student_id = _resolve_workbench_student(state, args)
            if student_id is None:
                return None
            args["student"] = student_id
        if tool_name == "workbench.score_set" and args.get("score") is None:
            state["reply"] = "要登记多少分？例如：登记《期中考试》成绩 88。"
            state["status"] = "DONE"
            return None
        return args

    # 班级/学生（只读）：classId 可以由班级名或课程名解析出来
    if tool_name in ("class.list", "student.list"):
        return normalize_args(spec, raw_args)

    if tool_name in ("class.detail", "class.students"):
        args = normalize_args(spec, raw_args)
        if not args.get("classId"):
            resolved = _resolve_class(state, args)
            if resolved is None:
                return None
            args["classId"] = resolved
        return args

    # 考试 / 章节测验（只读）：courseName → courseId；章节测验还必须有 sectionId
    if tool_name in ("exam.list", "quiz.list"):
        args = normalize_args(spec, raw_args)
        if args.get("courseName") and not args.get("courseId"):
            resolved = _resolve_course(state, args)
            if resolved is None:
                return None
            args["courseId"] = resolved
        if not args.get("courseId"):
            state["reply"] = (
                "要查哪门课的小节测验？" if tool_name == "quiz.list" else "要查哪门课的考试？"
            ) + "例如：《数据结构演示课》。"
            state["status"] = "DONE"
            return None
        if tool_name == "quiz.list" and not args.get("sectionId"):
            # 后端 /api/chapter-quizzes 的 sectionId 是必填参数，没有"整门课的测验列表"接口
            state["reply"] = (
                "章节测验是挂在某个小节下的，需要小节 ID（sectionId）。"
                "先看看这门课的章节/小节，再指定小节我就把测验列出来。"
            )
            state["status"] = "DONE"
            return None
        state["courseName"] = args.get("courseName", "")
        return args


    # 考试成绩统计（只读）：按考试名 → examId
    if tool_name == "exam.results":
        args = normalize_args(spec, raw_args)
        if not args.get("id"):
            if _resolve_exam(state, args) is None:
                return None
        return args

    # 教学班写入：courseName → courseId；className → classId；studentNames → studentIds
    if tool_name in ("class.create", "class.update", "class.add_students", "class.remove_student", "class.archive", "class.restore"):
        defer_roster = bool(raw_args.get("_defer_roster"))
        args = normalize_args(spec, raw_args)
        if defer_roster:
            args["_defer_roster"] = True
        if tool_name == "class.create" and args.get("courseName") and not args.get("courseId"):
            resolved = _resolve_course(state, args)
            if resolved is None:
                return None
            args["courseId"] = resolved
            state["courseName"] = args.get("courseName", "")
        if tool_name in ("class.update", "class.add_students", "class.remove_student", "class.archive", "class.restore"):
            if args.get("className") and not (args.get("classId") or args.get("id")):
                resolved = _resolve_class(
                    state,
                    args,
                    status="ARCHIVED" if tool_name == "class.restore" else "ACTIVE",
                )
                if resolved is None:
                    return None
                args["classId"] = resolved
                args["id"] = resolved  # update / archive 的 path 参数是 {id}
                args["classroomId"] = resolved  # add_students / remove_student 的字段名
            state["className"] = args.get("className", "")
            state["classId"] = args.get("classId") or args.get("id")
            args.setdefault("classroomId", args.get("classId"))
        if tool_name == "class.add_students" and not args.get("studentIds") and not args.get("studentNumbers") and not defer_roster:
            if not _resolve_class_student_ids(state, args):
                return None
        if tool_name == "class.remove_student" and not args.get("studentId"):
            if not _resolve_class_student_id(state, args):
                return None
        if tool_name == "class.remove_student":
            name = str(args.get("studentName") or "").strip()
            args["_impact"] = f"将移出 1 名学生：{name}" if name else "将移出 1 名学生"
        elif tool_name == "class.add_students":
            names = args.get("studentNames") or args.get("studentNumbers") or []
            args["_impact"] = (
                f"将把 {len(names)} 名学生加进教学班" if names else "将把学生加进教学班"
            )
        elif tool_name == "class.archive":
            args["_impact"] = "归档后学生关系保留，但学生端不再看到该班"
        elif tool_name == "class.restore":
            args["_impact"] = "恢复后该班重新出现在默认列表，学生关系重新生效"
        return args

    # 活动审核 / 置顶是 ADMIN only：教师 / 学生在这里提前说清权限，
    # 不让他们先确认再吃子 Agent 角色策略错误。必须在活动主分支之前。
    if tool_name in ("activity.review", "activity.pin"):
        role = str(state.get("role") or "").upper()
        if role in ("TEACHER", "STUDENT"):
            state["reply"] = (
                "活动的审核 / 置顶是管理员（ADMIN）权限，"
                "当前账号没有管理员权限，这次没有执行。"
            )
            state["status"] = "DONE"
            return None

    if tool_name in ("bot.delegate", "bot.relay"):
        return normalize_args(spec, raw_args)

    if tool_name.startswith("outer."):
        args = normalize_args(spec, raw_args)
        if tool_name == "outer.item_import":
            for key in ("filePath", "fileName", "fileType"):
                if raw_args.get(key):
                    args[key] = raw_args[key]
        return args

    # 教研活动写入 / 互动 / 只读：activityTitle → activityId（用 activity.list 解析）；
    # create 时 courseName → courseId；cancel / archive / update 及
    # join / leave / checkin / feedback / discuss / discussion_list / detail / checkin_stats
    # 都需要真实 id。
    # 权限由 VTR 裁决：创建 / 编辑 / 取消 / 归档 教师够用；置顶 / 审核 管理员专属（走 admin-builder）。
    if tool_name in (
        "activity.create",
        "activity.update",
        "activity.cancel",
        "activity.archive",
        "activity.join",
        "activity.leave",
        "activity.checkin",
        "activity.feedback",
        "activity.discuss",
        "activity.discussion_list",
        "activity.detail",
        "activity.checkin_stats",
        "activity.review",
        "activity.pin",
    ):
        args = normalize_args(spec, raw_args)
        if args.get("courseName") and not args.get("courseId"):
            resolved = _resolve_course(state, args)
            if resolved is None:
                return None
            args["courseId"] = resolved
            state["courseName"] = args.get("courseName", "")
        if tool_name == "activity.create":
            # 路由里用 activityTitle 传标题；后端 body 字段是 title
            if args.get("activityTitle") and not args.get("title"):
                args["title"] = args["activityTitle"]
            # create 不要求已有活动 id；但标题 / 内容 / 类型 / 时间必填，缺了反问
            if not args.get("title"):
                state["reply"] = (
                    "教研活动的标题放在书名号里。例如：创建教研活动《秋季公开课研讨》。"
                )
                state["status"] = "DONE"
                return None
            labels = {"content": "活动内容", "type": "活动类型", "activityTime": "活动时间"}
            for field in ("content", "type", "activityTime"):
                if not args.get(field):
                    state["reply"] = (
                        f"创建活动还缺{labels[field]}。"
                        "一句话补齐后我先给你确认卡，例如：创建教研活动《秋季公开课研讨》，"
                        "类型公开课，时间 2026-12-10 15:00，内容是 一起研讨公开课设计。"
                    )
                    state["status"] = "DONE"
                    return None
            state["activityTitle"] = args.get("title") or args.get("activityTitle", "")
            return args
        # 互动动作（报名 / 退报名 / 签到 / 反馈 / 讨论）：都按标题解析真实活动 id
        if tool_name in (
            "activity.join",
            "activity.leave",
            "activity.checkin",
            "activity.feedback",
            "activity.discuss",
            "activity.discussion_list",
            "activity.detail",
            "activity.checkin_stats",
            "activity.review",
            "activity.pin",
        ):
            resolved = args.get("id") or args.get("activityId")
            if not resolved:
                if _resolve_activity(state, args) is None:
                    return None
                resolved = args.get("activityId")
            try:
                activity_id = int(resolved)
            except (TypeError, ValueError):
                # 解析不出来就停，不把标题 / None 拼进 URL 或 body
                state["reply"] = "没解析出有效的教研活动 id，先不继续。把活动标题说全一点，我再查。"
                state["status"] = "DONE"
                return None
            args["id"] = activity_id
            args["activityId"] = activity_id
            if tool_name == "activity.review":
                # 后端 reject 必须带 rejectReason，缺了不发请求（不靠 400 兜底）
                if str(args.get("action") or "") == "reject" and not str(args.get("rejectReason") or "").strip():
                    state["reply"] = "驳回活动必须写原因。例如：驳回教研活动《X》，原因：材料不全。"
                    state["status"] = "DONE"
                    return None
                # 后端只认小写 approve / reject
                if str(args.get("action") or "").upper() in ("APPROVE", "REJECT"):
                    args["action"] = str(args["action"]).lower()
            if tool_name == "activity.feedback":
                # 后端 @RequestParam 是 feedback；路由侧统一用 content 表达反馈文本
                if not args.get("feedback") and raw_args.get("content") is not None:
                    args["feedback"] = raw_args["content"]
            state["activityTitle"] = str(args.get("activityTitle") or args.get("title") or "")
            return args
        # update / cancel / archive：必须有真实活动 id
        if not args.get("id"):
            if _resolve_activity(state, args) is None:
                return None
            args["id"] = args.get("activityId")
        state["activityTitle"] = str(args.get("activityTitle") or args.get("title") or "")
        return args

    # 活动讨论点赞 / 删除：路径参数是讨论 id，不解析活动标题，也不要 _resolve_activity。
    if tool_name in ("activity.like_discussion", "activity.delete_discussion"):
        args = normalize_args(spec, raw_args)
        try:
            args["id"] = int(args["id"])
        except (KeyError, TypeError, ValueError):
            state["reply"] = "要操作哪条讨论？先看讨论列表，再把讨论编号告诉我。"
            state["status"] = "DONE"
            return None
        if tool_name == "activity.delete_discussion":
            # R3 第二次确认要输入内容；能查到就用前 20 字，查不到用编号兜底，不假装查到
            content = ""
            raw_activity_id = raw_args.get("activityId")
            try:
                spec_list = get_tool("activity.discussion_list")
                payload = call_tool(
                    spec_list,
                    {"id": int(raw_activity_id), "page": 1, "size": 100},
                    state.get("token", ""),
                )
                rows = _items(payload)
                for row in rows:
                    if isinstance(row, dict) and str(row.get("id")) == str(args["id"]):
                        content = str(row.get("content") or "").strip()
                        break
            except (ToolError, TypeError, ValueError):
                pass
            args["commentContent"] = content[:20] if content else f"讨论 #{args['id']}"
        return args

    # 题库题目级写操作（question.create / update / delete，/api/learning-resources/questions）：
    # courseName → courseId；update / delete 按课程题库把序号 / 名称解析成真实题目 id，
    # 查不到就拦下不猜。权限由 VTR 裁决（TEACHER 够用）；审核 / 归档是 ADMIN 专属，没接。
    if tool_name in ("question.create", "question.update", "question.delete", "question.list"):
        args = normalize_args(spec, raw_args)
        if args.get("courseName") and not args.get("courseId"):
            resolved = _resolve_course(state, args)
            if resolved is None:
                return None
            args["courseId"] = resolved
        state["courseName"] = args.get("courseName", "")
        if tool_name in ("question.update", "question.delete") and not args.get("id"):
            if not _resolve_question_id(state, args):
                return None
            args["id"] = args.get("questionId")
        if tool_name == "question.delete":
            resolved_title = str(
                args.get("questionTitle")
                or (args.get("_question_resolved") or {}).get("title")
                or ""
            )
            state["questionTitle"] = resolved_title
            if resolved_title:
                # 写回公共参数：确认卡上要显示真实题目名，R3 第二次也要用户输入这个名字
                args["questionTitle"] = resolved_title
        elif tool_name == "question.update":
            # 后端 PUT 是全量覆盖（validateQuestion 要求 title/stem/referenceAnswer 都在），
            # 所以先把旧题目的字段填进来，再让用户的新值覆盖，避免「只改题干」把其它字段清空。
            old_q = args.get("_question_resolved") or {}
            for key, src_key in (
                ("title", "title"),
                ("stem", "stem"),
                ("referenceAnswer", "referenceAnswer"),
                ("questionType", "questionType"),
                ("options", "options"),
                ("analysis", "analysis"),
                ("difficulty", "difficulty"),
                ("knowledgePoint", "knowledgePoint"),
            ):
                if args.get(key) in (None, "") and old_q.get(src_key) not in (None, ""):
                    args[key] = old_q.get(src_key)
            state["questionTitle"] = str(args.get("title") or args.get("questionTitle") or "")
        elif tool_name == "question.create":
            if args.get("questionTitle"):
                args.setdefault("title", args["questionTitle"])
            state["questionTitle"] = str(args.get("title") or args.get("questionTitle") or "")
        return args

    # 题库题目审核 / 归档（ADMIN / SUPER_ADMIN）：courseName → courseId，
    # 题目序号 / 名称 → 真实题目 id。教师 / 学生在这里提前说清权限，
    # 不让他们先确认再吃后端 403。
    if tool_name in ("question.review", "question.archive"):
        role = str(state.get("role") or "").upper()
        if role in ("TEACHER", "STUDENT"):
            state["reply"] = (
                "题库题目的审核 / 归档是管理员（ADMIN）权限：教师端能新增、编辑、删除自己建的题，"
                "当前账号没有管理员权限，这次没有执行。"
            )
            state["status"] = "DONE"
            return None
        args = normalize_args(spec, raw_args)
        if args.get("courseName") and not args.get("courseId"):
            resolved = _resolve_course(state, args)
            if resolved is None:
                return None
            args["courseId"] = resolved
        state["courseName"] = args.get("courseName", "")
        if not args.get("id"):
            if not _resolve_question_id(state, args):
                return None
            args["id"] = args.get("questionId")
        resolved_q = args.get("_question_resolved") or {}
        state["questionTitle"] = str(
            resolved_q.get("title") or args.get("questionTitle") or ""
        )
        return args

    # 考试写操作：courseName → courseId；发布还要把考试标题解析成 examId。
    # 创建时如果带了 questionIds（路由里记的是题库题目序号），先按当前题库顺序
    # 对回真实题目 id，对不上就拦下，不猜题。
    if tool_name in ("exam.create", "exam.publish"):
        args = normalize_args(spec, raw_args)
        if args.get("courseName") and not args.get("courseId"):
            resolved = _resolve_course(state, args)
            if resolved is None:
                return None
            args["courseId"] = resolved
        state["courseName"] = args.get("courseName", "")
        state["examTitle"] = str(args.get("examTitle") or args.get("examName") or "")
        if tool_name == "exam.publish" and not args.get("id"):
            if _resolve_exam(state, args) is None:
                return None
        if tool_name == "exam.create" and args.get("questionIds"):
            if not _resolve_exam_question_ids(state, args):
                return None
        return args

    # 作业改 / 删：按标题解析到 assignmentId（两级解析，不猜 id）
    if tool_name in ("assignment.update", "assignment.delete"):
        args = normalize_args(spec, raw_args)
        if args.get("courseName") and not args.get("courseId"):
            resolved = _resolve_course(state, args)
            if resolved is None:
                return None
            args["courseId"] = resolved
        if not args.get("id"):
            if _resolve_assignment(state, args) is None:
                return None
            args["id"] = args.get("assignmentId")
        return args

    # 只读列表：章节/课件要先按课程名解析 courseId
    if tool_name in ("chapter.list", "courseware.list", "course.detail"):
        args = normalize_args(spec, raw_args)
        if not args.get("courseId"):
            resolved = _resolve_course(state, args)
            if resolved is None:
                return None
            args["courseId"] = resolved
        return args

    # 课件：必须挂真实文件，先解析宿主课程
    if tool_name == "courseware.create":
        # 下划线开头的是执行期内部标记（_defer_file/_defer_course），normalize_args 只保留接口字段，这里单独留住
        internals = {k: v for k, v in raw_args.items() if str(k).startswith("_")}
        args = normalize_args(spec, raw_args)
        args.update(internals)
        if args.get("courseName") and not args.get("courseId"):
            if args["courseName"] in will_create:
                args["_defer_course"] = True
            else:
                resolved = _resolve_course(state, args)
                if resolved is None:
                    return None
                args["courseId"] = resolved
        if not args.get("title") and args.get("coursewareTitle"):
            args["title"] = args["coursewareTitle"]
        # 支持"加课件《X》 fileUrl=... fileSize=..."：直接把真实文件信息带进来
        import re as _re
        msg = state.get("message", "")
        m = _re.search(r"fileUrl=(\S+)", msg)
        if m:
            args["fileUrl"] = m.group(1)
        m = _re.search(r"fileSize=(\d+)", msg)
        if m:
            args["fileSize"] = int(m.group(1))
        state["courseName"] = args.get("courseName", "")
        state["coursewareTitle"] = args.get("title", "")
        if not args.get("fileUrl") and not args.get("_defer_file"):
            state["reply"] = (
                "课件记录必须挂在真实文件上，我不能凭空造一个路径。\n"
                "两种给文件的方式：\n"
                "· 在「课程详情 · 课件」里上传 PDF/PPT，我就只负责建档；\n"
                "· 或者直接对我说：在《课程名》下加课件《讲义.pdf》 fileUrl=/uploads/courseware/... fileSize=12345。"
            )
            state["status"] = "DONE"
            return None
        return args

    # 删课件（R3）：解析课件 ID，必须命中真实课件，否则反问
    if tool_name == "courseware.delete":
        args = normalize_args(spec, raw_args)
        if args.get("courseName") and not args.get("courseId"):
            resolved = _resolve_course(state, args)
            if resolved is None:
                return None
            args["courseId"] = resolved
        if not args.get("id"):
            resolved = _resolve_courseware(state, args)
            if resolved is None:
                return None
            args["id"] = resolved
        state["courseName"] = args.get("courseName", "")
        state["coursewareTitle"] = args.get("title") or args.get("coursewareTitle") or ""
        return args

    # 课件原文件下载链接（只读）：courseName + 课件标题 → 课件 id
    if tool_name == "courseware.download_link":
        args = normalize_args(spec, raw_args)
        if args.get("courseName") and not args.get("courseId"):
            resolved = _resolve_course(state, args)
            if resolved is None:
                return None
            args["courseId"] = resolved
        if not args.get("id"):
            resolved = _resolve_courseware(state, args)
            if resolved is None:
                return None
            args["id"] = resolved
        return args

    # 工作台 6 模板 + ai.review（P3）：courseName → courseId，其余字段透传
    if tool_name.startswith("workbench.") or tool_name in ("ai.list", "ai.review", "ai.retrieve"):
        args = normalize_args(spec, raw_args)
        if args.get("courseName") and not args.get("courseId"):
            resolved = _resolve_course(state, args)
            if resolved is None:
                return None
            args["courseId"] = resolved
        if tool_name in ("workbench.comments", "workbench.summary"):
            # R2 批量的需要课程 + 班级，先解析
            if args.get("className"):
                resolved = _resolve_class(state, args)
                if resolved is None:
                    return None
                args["classroomId"] = resolved
        state["courseName"] = args.get("courseName", "")
        return args

    # 论坛发帖：标题 / 正文原样提交，只把标题记进会话状态，供写后回读定位。
    if tool_name == "forum.create_post":
        args = normalize_args(spec, raw_args)
        state["postTitle"] = str(args.get("title") or "").strip()
        return args

    # 课程资源（AI 知识库文档）：courseName → courseId；上传时把对话附件接成 file。
    if tool_name in ("ai-resource.upload", "ai-resource.list"):
        args = normalize_args(spec, raw_args)
        if not args.get("courseId"):
            # 三级解析：点名 → 本会话 / 用户记忆里最近一门课 → 反问（不扫全部课程乱猜）。
            if not args.get("courseName"):
                remembered = store.get_session_course(state.get("session_id", "")) or (
                    store.get_user_memory(state["user_id"], "last_course")
                    if state.get("user_id")
                    else None
                )
                if remembered:
                    args["courseName"] = remembered
                    _emit(
                        state,
                        "gather",
                        ok=True,
                        note="沿用本会话最近的课程",
                        courseName=remembered,
                    )
            if args.get("courseName"):
                resolved = _resolve_course(state, args)
                if resolved is None:
                    return None
                args["courseId"] = resolved
            elif tool_name == "ai-resource.list":
                state["reply"] = (
                    "要查哪门课的课程资源？把课程名放在书名号里。"
                    "例如：看看《数据结构演示课》有哪些课程资源。"
                )
                state["status"] = "DONE"
                return None
        state["courseName"] = args.get("courseName", "")
        if tool_name == "ai-resource.upload":
            if not args.get("filePath"):
                files = state.get("attachments") or []
                want = str(args.get("fileName") or "").strip()
                picked = next(
                    (f for f in files if want and str(f.get("fileName") or "") == want),
                    None,
                )
                if picked is None and len(files) == 1:
                    picked = files[0]
                if picked is None and len(files) > 1:
                    names = "、".join(str(f.get("fileName") or "") for f in files)
                    state["reply"] = (
                        f"这次带了 {len(files)} 个附件（{names}），要传哪一个？"
                        "说一下文件名，我一次只传一份。"
                    )
                    state["status"] = "DONE"
                    return None
                if picked is not None:
                    args["filePath"] = str(picked.get("filePath") or "")
                    args["fileName"] = str(picked.get("fileName") or args.get("fileName") or "")
                    args["fileType"] = str(picked.get("fileType") or "application/octet-stream")
            if not args.get("filePath"):
                state["reply"] = (
                    "课程资源要传的文档还没选：先在对话框里选一个附件"
                    "（支持 PDF、DOCX、PPTX、TXT、MD，单个不超过 10MB），"
                    "再说一次「把《文件名》上传到《课程名》的课程资源」。"
                )
                state["status"] = "DONE"
                return None
            # 后端 title 可选；不传就用原始文件名，这里显式给上，回读时对得上。
            args.setdefault("title", args.get("fileName"))
        return args

    # 教研任务写操作：courseName → courseId；taskTitle → 教研任务 id（认领 / 提交 / 归档）。
    # 创建只需要 courseId（后端会返回新任务 id）；其它都要先解析出任务 id，查不到就拦下不猜。
    if tool_name in ("research.create", "research.claim", "research.submit", "research.archive"):
        args = normalize_args(spec, raw_args)
        if tool_name == "research.create":
            if args.get("courseName") and not args.get("courseId"):
                resolved = _resolve_course(state, args)
                if resolved is None:
                    return None
                args["courseId"] = resolved
            state["courseName"] = args.get("courseName", "")
            state["taskTitle"] = str(args.get("title") or "")
            return args
        # claim / submit / archive：把 taskTitle 解析成任务 id（路径参数 {id}）
        if args.get("courseName") and not args.get("courseId"):
            resolved = _resolve_course(state, args)
            if resolved is None:
                return None
            args["courseId"] = resolved
        task_id = _resolve_research_task_id(state, args)
        if task_id is None:
            return None
        args["id"] = task_id
        state["courseName"] = args.get("courseName", "")
        state["taskTitle"] = str(args.get("taskTitle") or args.get("title") or "")
        return args

    # 教研成果：成果挂在任务下。research.submissions 要任务 id；
    # research.review_result 还要 contributionId 和布尔 approved。
    if tool_name in ("research.submissions", "research.review_result"):
        args = normalize_args(spec, raw_args)
        task_id = _resolve_research_task_id(state, args)
        if task_id is None:
            return None
        try:
            args["id"] = int(task_id)
        except (TypeError, ValueError):
            state["reply"] = "没解析出有效的教研任务 id，先不继续。"
            state["status"] = "DONE"
            return None
        if tool_name == "research.review_result":
            try:
                args["contributionId"] = int(args.get("contributionId"))
            except (TypeError, ValueError):
                state["reply"] = "要评审哪条成果？先看任务成果列表，把成果编号告诉我。"
                state["status"] = "DONE"
                return None
            approved = args.get("approved")
            if isinstance(approved, str):
                approved = approved.strip().lower() in ("true", "1", "yes", "approved", "通过")
            if approved is None:
                state["reply"] = "这条成果是要通过还是退回？说清楚后我再提交评审。"
                state["status"] = "DONE"
                return None
            args["approved"] = bool(approved)
        state["taskTitle"] = str(args.get("taskTitle") or "")
        return args

    # 教研任务只读：后端 GET /api/research-tasks 的 courseId 是 @RequestParam 必填
    # （缺了直接 500），所以必须先把课程组解析出来：用户点了名就用它；
    # 没点名就接本会话 / 用户记忆里最近一门课；都没有才反问，不去扫全部课程组。
    if tool_name == "research.list":
        args = normalize_args(spec, raw_args)
        if not args.get("courseId"):
            if not args.get("courseName"):
                remembered = store.get_session_course(state.get("session_id", "")) or (
                    store.get_user_memory(state["user_id"], "last_course")
                    if state.get("user_id")
                    else None
                )
                if remembered:
                    args["courseName"] = str(remembered)
            if not args.get("courseName"):
                state["reply"] = (
                    "教研任务是按课程组查的：要查哪门课的教研任务？"
                    "例如：在《数据结构演示课》下有哪些教研任务。"
                )
                state["status"] = "DONE"
                return None
            resolved = _resolve_course(state, args)
            if resolved is None:
                return None
            args["courseId"] = resolved
        state["courseName"] = args.get("courseName", "")
        return args

    return normalize_args(spec, raw_args)


def _resolve_courseware(state: AgentState, args: dict[str, Any]) -> Any | None:
    """按课程名 + 课件标题解析出课件 ID；找不到就列候选让用户说全。"""
    course_id = args.get("courseId")
    title = str(args.get("title") or args.get("coursewareTitle") or "").strip()
    if not course_id or not title:
        state["reply"] = "要说哪个课件？请说全课程名 + 课件标题。例如：下载《操作系统原理》里《第1章讲义.pdf》的原文件。"
        state["status"] = "DONE"
        return None
    try:
        items = _items(call_tool(get_tool("courseware.list"), {"courseId": course_id}, state.get("token", "")))
    except ToolError as exc:
        _emit(state, "gather", ok=False, tool="courseware.list", message=exc.message)
        state["reply"] = f"我没法读取该课程的课件列表（{exc.message}）。"
        state["status"] = "DONE"
        return None
    matches = [
        i
        for i in items
        if isinstance(i, dict) and str(i.get("title") or i.get("fileName") or "") == title
    ]
    if not matches:
        names = "、".join(str(i.get("title") or i.get("fileName")) for i in items[:8])
        state["reply"] = f"在《{args.get('courseName', '')}》下没找到叫《{title}》的课件。该课程下有：{names or '（空）'}。说全一点，我再删。"
        state["status"] = "DONE"
        return None
    if len(matches) > 1:
        names = "、".join(str(i.get("id")) for i in matches)
        state["reply"] = f"《{args.get('courseName', '')}》下有 {len(matches)} 个叫《{title}》的课件（ID：{names}）。把 ID 给我，或者用更具体的标题。"
        state["status"] = "DONE"
        return None
    matched = matches[0]
    _emit(
        state,
        "gather",
        ok=True,
        tool="courseware.list",
        coursewareId=matched.get("id"),
        matched=title,
    )
    return matched.get("id")


def _pretty_deadline(value: Any) -> str:
    text = str(value or "").replace("T", " ")
    return text[:16] if len(text) >= 16 else text


def _verify_courseware_deleted(
    state: AgentState,
    courseware_id: Any,
    course_id: Any,
) -> dict[str, Any] | None:
    """写后回读：确认课件真的从列表里消失。"""
    try:
        spec = get_tool("courseware.list")
        payload = call_tool(spec, {"courseId": course_id}, state.get("token", "")) or []
        if isinstance(payload, dict):
            for key in ("list", "records", "content", "data"):
                if isinstance(payload.get(key), list):
                    payload = payload[key]
                    break
            else:
                payload = []
        found = any(
            str(item.get("id") or item.get("coursewareId")) == str(courseware_id)
            for item in payload
            if isinstance(item, dict)
        )
        _emit(
            state,
            "verified",
            ok=not found,
            tool="courseware.list",
            coursewareId=courseware_id,
            deleted=not found,
        )
        result = {"coursewareId": courseware_id, "deleted": not found, "verified": not found, "count": len(payload)}
        state["result"] = result
        return result
    except ToolError as exc:
        _emit(state, "verified", ok=False, tool="courseware.list", message=exc.message)
        return None


def _verify_assignment(
    state: AgentState,
    assignment_id: Any,
    args: dict[str, Any],
    expected_title: str | None = None,
) -> dict[str, Any] | None:
    """写后回读：确认作业真的存在，且标题与提交的一致。

    create 用 args["title"]；update 改截止时间时 args 里没有 title，
    要由调用方传 expected_title（state["assignmentTitle"]），否则会拿空串去比 → 误判。
    """
    try:
        spec = get_tool("assignment.detail")
        info = call_tool(spec, {"id": assignment_id}, state.get("token", "")) or {}
        if not isinstance(info, dict):
            info = {}
        # detail 可能包一层 data
        for key in ("data", "assignment", "detail"):
            inner = info.get(key)
            if isinstance(inner, dict) and inner.get("id") is not None:
                info = inner
                break
        found = str(info.get("id")) == str(assignment_id)
        want_title = expected_title if expected_title is not None else args.get("title")
        want_title = str(want_title or "").strip()
        actual_title = str(info.get("title") or "").strip()
        # 没给期望标题时不做标题校验（只校验存在性），避免空串恒不匹配
        title_ok = (not want_title) or (actual_title == want_title)
        ok = found and title_ok
        _emit(
            state,
            "verified",
            ok=ok,
            tool="assignment.detail",
            assignmentId=assignment_id,
            title=info.get("title"),
        )
        payload = {
            "assignmentId": assignment_id,
            "title": info.get("title") or args.get("title"),
            "deadline": info.get("deadline") or args.get("deadline"),
            "publishType": info.get("publishType") or args.get("publishType"),
            "studentCount": info.get("studentCount") if info.get("studentCount") is not None else state.get("studentCount", 0),
            "verified": ok,
        }
        state["result"] = payload
        return payload
    except ToolError as exc:
        _emit(state, "verified", ok=False, tool="assignment.detail", message=exc.message)
        return None


def _verify_class(state: AgentState, class_id: Any, expect_name: str | None = None) -> dict[str, Any] | None:
    """写后回读：class.list 里按 id（或班级名）确认教学班存在 / 名字对得上。"""
    try:
        data = call_tool(
            get_tool("class.list"),
            {"page": 1, "size": 100, "status": "ACTIVE"},
            state.get("token", ""),
        )
    except ToolError as exc:
        _emit(state, "verified", ok=False, tool="class.list", message=exc.message)
        return None
    items = [it for it in _items(data) if isinstance(it, dict)]
    found = None
    for it in items:
        if class_id is not None and str(it.get("id")) == str(class_id):
            found = it
            break
    if found is None and expect_name:
        found = next(
            (it for it in items if str(it.get("className") or "").strip() == str(expect_name).strip()),
            None,
        )
    ok = found is not None
    if ok and expect_name:
        ok = str(found.get("className") or "").strip() == str(expect_name).strip()
    _emit(
        state,
        "verified",
        ok=ok,
        tool="class.list",
        classId=(found or {}).get("id") if found else class_id,
        className=(found or {}).get("className"),
    )
    payload = {
        "classId": (found or {}).get("id") or class_id,
        "className": (found or {}).get("className") or expect_name,
        "studentCount": (found or {}).get("studentCount"),
        "verified": ok,
    }
    state["result"] = payload
    return payload


def _verify_class_archived(state: AgentState, class_id: Any) -> dict[str, Any] | None:
    """归档回读：默认 ACTIVE 列表里应该看不到它。"""
    try:
        data = call_tool(
            get_tool("class.list"),
            {"page": 1, "size": 100, "status": "ACTIVE"},
            state.get("token", ""),
        )
    except ToolError as exc:
        _emit(state, "verified", ok=False, tool="class.list", message=exc.message)
        return None
    items = [it for it in _items(data) if isinstance(it, dict)]
    still_there = any(str(it.get("id")) == str(class_id) for it in items) if class_id is not None else False
    ok = not still_there
    _emit(state, "verified", ok=ok, tool="class.list", classId=class_id)
    payload = {"classId": class_id, "archived": ok, "verified": ok}
    state["result"] = payload
    return payload


def _verify_class_restored(state: AgentState, class_id: Any) -> dict[str, Any] | None:
    """恢复回读：默认 ACTIVE 列表里应该重新看到它。"""
    try:
        data = call_tool(
            get_tool("class.list"),
            {"page": 1, "size": 100, "status": "ACTIVE"},
            state.get("token", ""),
        )
    except ToolError as exc:
        _emit(state, "verified", ok=False, tool="class.list", message=exc.message)
        return None
    items = [it for it in _items(data) if isinstance(it, dict)]
    found = next((it for it in items if str(it.get("id")) == str(class_id)), None) if class_id is not None else None
    ok = found is not None
    _emit(state, "verified", ok=ok, tool="class.list", classId=class_id, className=(found or {}).get("className"))
    payload = {"classId": class_id, "restored": ok, "verified": ok}
    state["result"] = payload
    return payload


def _verify_class_roster(state: AgentState, class_id: Any, expect_names: list[str] | None = None, expect_ids: list[int] | None = None, absent: bool = False) -> dict[str, Any] | None:
    """写后回读：class.students 名单里确认学生已加进 / 已移出。"""
    try:
        data = call_tool(
            get_tool("class.students"),
            {"classId": class_id, "page": 1, "size": 200},
            state.get("token", ""),
        )
    except ToolError as exc:
        _emit(state, "verified", ok=False, tool="class.students", message=exc.message)
        return None
    items = [it for it in _items(data) if isinstance(it, dict)]
    ids = {str(it.get("id")) for it in items}
    names = {str(it.get("nickname") or it.get("username") or "").strip() for it in items}
    if expect_ids:
        hit = all(str(i) in ids for i in expect_ids)
    elif expect_names:
        hit = all(n in names for n in expect_names)
    else:
        hit = bool(items)
    ok = (not hit) if absent else hit
    _emit(state, "verified", ok=ok, tool="class.students", classId=class_id, studentCount=len(items))
    payload = {"classId": class_id, "studentCount": len(items), "verified": ok}
    state["result"] = payload
    return payload


def _verify_research_task(
    state: AgentState,
    task_id: Any,
    course_id: Any = None,
    expect_title: str | None = None,
) -> dict[str, Any] | None:
    """写后回读：research.list 里按 id（或任务名）确认教研任务存在 / 名字对得上。"""
    try:
        data = call_tool(
            get_tool("research.list"),
            {"courseId": course_id} if course_id is not None else {},
            state.get("token", ""),
        )
    except ToolError as exc:
        _emit(state, "verified", ok=False, tool="research.list", message=exc.message)
        return None
    items = [it for it in _items(data) if isinstance(it, dict)]
    found = None
    for it in items:
        if task_id is not None and str(it.get("id")) == str(task_id):
            found = it
            break
    if found is None and expect_title:
        found = next(
            (it for it in items if str(it.get("title") or "").strip() == str(expect_title).strip()),
            None,
        )
    ok = found is not None
    if ok and expect_title:
        ok = str(found.get("title") or "").strip() == str(expect_title).strip()
    _emit(
        state,
        "verified",
        ok=ok,
        tool="research.list",
        taskId=(found or {}).get("id") if found else task_id,
        title=(found or {}).get("title"),
    )
    payload = {
        "taskId": (found or {}).get("id") or task_id,
        "title": (found or {}).get("title") or expect_title,
        "status": (found or {}).get("status"),
        "verified": ok,
    }
    state["result"] = payload
    return payload


def _verify_forum_post(
    state: AgentState,
    post_id: Any = None,
    expect_title: str | None = None,
) -> dict[str, Any] | None:
    """写后回读：forum.list_posts 按标题（或 id）确认帖子真的发出来了，并取审核态。

    后端 createPost 现在返回新帖 id，但不带审核状态；内容风控可能把帖子落成
    PENDING（要管理员审核），所以回复必须按真实 auditStatus 说，不能一律说已发布。
    """
    keyword = str(expect_title or "").strip()
    try:
        data = call_tool(
            get_tool("forum.list_posts"),
            {"page": 1, "size": 50, "keyword": keyword} if keyword else {"page": 1, "size": 50},
            state.get("token", ""),
        )
    except ToolError as exc:
        _emit(state, "verified", ok=False, tool="forum.list_posts", message=exc.message)
        return None
    items = [it for it in _items(data) if isinstance(it, dict)]
    found = None
    if post_id is not None:
        found = next((it for it in items if str(it.get("id")) == str(post_id)), None)
    # 同标题可能有多条（历史上发过同名帖），列表按时间倒序，取最新一条。
    same = [it for it in items if keyword and str(it.get("title") or "").strip() == keyword]
    if found is None and same:
        found = same[0]
    duplicates = len(same)
    ok = found is not None
    _emit(
        state,
        "verified",
        ok=ok,
        tool="forum.list_posts",
        postId=post_id,
        title=(found or {}).get("title") or expect_title,
        auditStatus=(found or {}).get("auditStatus"),
        sameTitleCount=duplicates,
    )
    payload = {
        "id": post_id if post_id is not None else (found or {}).get("id"),
        "title": (found or {}).get("title") or expect_title,
        "auditStatus": (found or {}).get("auditStatus"),
        "sameTitleCount": duplicates,
        "verified": ok,
    }
    state["result"] = payload
    return payload


def _forum_detail(state: AgentState, post_id: Any) -> dict[str, Any]:
    data = call_tool(get_tool("forum.post_detail"), {"id": post_id}, state.get("token", ""))
    return data if isinstance(data, dict) else {}


def _verify_forum_admin(
    state: AgentState,
    post_id: Any,
    expect_status: str | None = None,
    expect_pinned: bool | None = None,
) -> dict[str, Any] | None:
    """写后回读：审核 / 置顶 / 取消置顶后读帖子详情，按真实 auditStatus / pinned 说结果。"""
    try:
        detail = _forum_detail(state, post_id)
    except ToolError as exc:
        _emit(state, "verified", ok=False, tool="forum.post_detail", postId=post_id, message=exc.message)
        return {
            "postId": post_id,
            "verified": False,
            "note": f"帖子详情回读失败：{exc.message}",
        }
    status = detail.get("auditStatus")
    pinned = bool(detail.get("pinned"))
    ok = True
    if expect_status:
        ok = str(status or "").upper() == str(expect_status).upper()
    if expect_pinned is not None:
        ok = ok and pinned == bool(expect_pinned)
    _emit(
        state,
        "verified",
        ok=ok,
        tool="forum.post_detail",
        postId=post_id,
        auditStatus=status,
        pinned=pinned,
    )
    payload = {
        "postId": post_id,
        "title": detail.get("title"),
        "auditStatus": status,
        "pinned": pinned,
        "pinnedExpiry": detail.get("pinnedExpiry"),
        "verified": ok,
    }
    state["result"] = payload
    return payload


def _verify_forum_deleted(state: AgentState, post_id: Any) -> dict[str, Any] | None:
    """写后回读：帖子详情 404 才算删掉；其他错误一律说「状态未知」。"""
    try:
        _forum_detail(state, post_id)
    except ToolError as exc:
        if int(exc.code or 0) == 404:
            _emit(state, "verified", ok=True, tool="forum.post_detail", postId=post_id, deleted=True)
            payload = {"postId": post_id, "deleted": True, "verified": True}
            state["result"] = payload
            return payload
        _emit(state, "verified", ok=False, tool="forum.post_detail", postId=post_id, message=exc.message)
        return {"postId": post_id, "verified": False, "note": f"删帖后回读失败：{exc.message}，状态未知"}
    _emit(state, "verified", ok=False, tool="forum.post_detail", postId=post_id, deleted=False)
    payload = {"postId": post_id, "deleted": False, "verified": False}
    state["result"] = payload
    return payload


def _verify_forum_comment(state: AgentState, post_id: Any, content: str | None) -> dict[str, Any] | None:
    """写后回读：帖子详情里按内容找刚发的评论，顺带拿审核态。"""
    try:
        detail = _forum_detail(state, post_id)
    except ToolError as exc:
        _emit(state, "verified", ok=False, tool="forum.post_detail", postId=post_id, message=exc.message)
        return {"postId": post_id, "verified": False, "note": f"评论回读失败：{exc.message}，状态未知"}
    comments = [c for c in (detail.get("comments") or []) if isinstance(c, dict)]
    wanted = str(content or "").strip()
    found = next((c for c in comments if wanted and str(c.get("content") or "").strip() == wanted), None)
    ok = found is not None
    _emit(
        state,
        "verified",
        ok=ok,
        tool="forum.post_detail",
        postId=post_id,
        auditStatus=(found or {}).get("auditStatus"),
    )
    payload = {
        "postId": post_id,
        "commentId": (found or {}).get("id"),
        "auditStatus": (found or {}).get("auditStatus"),
        "verified": ok,
    }
    state["result"] = payload
    return payload


def _verify_forum_comment_deleted(state: AgentState, post_id: Any, comment_id: Any) -> dict[str, Any] | None:
    try:
        detail = _forum_detail(state, post_id)
    except ToolError as exc:
        _emit(state, "verified", ok=False, tool="forum.post_detail", postId=post_id, message=exc.message)
        return {"postId": post_id, "verified": False, "note": f"删评论后回读失败：{exc.message}，状态未知"}
    comments = [c for c in (detail.get("comments") or []) if isinstance(c, dict)]
    still = any(str(c.get("id")) == str(comment_id) for c in comments)
    ok = not still
    _emit(state, "verified", ok=ok, tool="forum.post_detail", postId=post_id, commentId=comment_id, deleted=ok)
    payload = {"postId": post_id, "commentId": comment_id, "deleted": ok, "verified": ok}
    state["result"] = payload
    return payload


def _verify_notice(
    state: AgentState,
    notice_id: Any = None,
    expect_title: str | None = None,
    expect_status: str | None = None,
    expect_absent: bool = False,
    expect_top: bool | None = None,
) -> dict[str, Any] | None:
    """写后回读：公告列表按标题 / id 确认存在、状态与置顶（含草稿 / 已撤回）。"""
    query: dict[str, Any] = {"page": 1, "size": 50}
    if expect_title:
        query["keyword"] = expect_title
    try:
        data = call_tool(get_tool("notice.lookup"), query, state.get("token", ""))
    except ToolError as exc:
        _emit(state, "verified", ok=False, tool="notice.lookup", message=exc.message)
        return {"verified": False, "note": f"公告回读失败：{exc.message}，状态未知"}
    items = [it for it in (data.get("list") if isinstance(data, dict) else None) or [] if isinstance(it, dict)]
    found = None
    if notice_id is not None:
        found = next((it for it in items if str(it.get("id")) == str(notice_id)), None)
    if found is None and expect_title:
        found = next((it for it in items if str(it.get("title") or "").strip() == str(expect_title).strip()), None)
    if expect_absent:
        ok = found is None
        payload = {"noticeId": notice_id, "title": expect_title, "deleted": ok, "verified": ok}
    else:
        ok = found is not None
        if ok and expect_status:
            ok = str(found.get("status") or "").upper() == str(expect_status).upper()
        if ok and expect_top is not None:
            ok = bool((found or {}).get("isTop")) == bool(expect_top)
        payload = {
            "noticeId": (found or {}).get("id") or notice_id,
            "title": (found or {}).get("title") or expect_title,
            "status": (found or {}).get("status"),
            "isTop": (found or {}).get("isTop"),
            "verified": ok,
        }
    _emit(state, "verified", ok=ok, tool="notice.lookup", **{k: v for k, v in payload.items() if k != "verified"})
    state["result"] = payload
    return payload


def _verify_quiz(state: AgentState, quiz_id: Any, expect_status: str | None = None) -> dict[str, Any] | None:
    try:
        detail = call_tool(get_tool("quiz.detail"), {"id": quiz_id}, state.get("token", ""))
    except ToolError as exc:
        _emit(state, "verified", ok=False, tool="quiz.detail", message=exc.message)
        return {"quizId": quiz_id, "verified": False, "note": f"回读失败：{exc.message}，状态未知"}
    detail = detail if isinstance(detail, dict) else {}
    status = detail.get("status")
    ok = True if not expect_status else str(status or "").upper() == str(expect_status).upper()
    _emit(state, "verified", ok=ok, tool="quiz.detail", quizId=quiz_id, status=status)
    payload = {
        "quizId": (detail or {}).get("id") or quiz_id,
        "title": detail.get("title"),
        "status": status,
        "verified": ok,
    }
    state["result"] = payload
    return payload


def _verify_quiz_deleted(state: AgentState, quiz_id: Any) -> dict[str, Any] | None:
    try:
        call_tool(get_tool("quiz.detail"), {"id": quiz_id}, state.get("token", ""))
    except ToolError as exc:
        if int(exc.code or 0) == 404:
            _emit(state, "verified", ok=True, tool="quiz.detail", quizId=quiz_id, deleted=True)
            payload = {"quizId": quiz_id, "deleted": True, "verified": True}
            state["result"] = payload
            return payload
        _emit(state, "verified", ok=False, tool="quiz.detail", quizId=quiz_id, message=exc.message)
        return {"quizId": quiz_id, "verified": False, "note": f"删除后回读失败：{exc.message}，状态未知"}
    _emit(state, "verified", ok=False, tool="quiz.detail", quizId=quiz_id, deleted=False)
    payload = {"quizId": quiz_id, "deleted": False, "verified": False}
    state["result"] = payload
    return payload


def _verify_exam(
    state: AgentState,
    exam_id: Any,
    expect_absent: bool = False,
    expect_status: str | None = None,
) -> dict[str, Any] | None:
    """写后回读：考试详情确认存在 / 已删除（考试与章节测验共用表，但走 /api/exams）。"""
    try:
        detail = call_tool(get_tool("exam.detail"), {"id": exam_id}, state.get("token", ""))
    except ToolError as exc:
        if expect_absent and int(exc.code or 0) == 404:
            _emit(state, "verified", ok=True, tool="exam.detail", examId=exam_id, deleted=True)
            payload = {"examId": exam_id, "deleted": True, "verified": True}
            state["result"] = payload
            return payload
        _emit(state, "verified", ok=False, tool="exam.detail", examId=exam_id, message=exc.message)
        return {"examId": exam_id, "verified": False, "note": f"回读失败：{exc.message}，状态未知"}
    detail = detail if isinstance(detail, dict) else {}
    if expect_absent:
        _emit(state, "verified", ok=False, tool="exam.detail", examId=exam_id, deleted=False)
        payload = {"examId": exam_id, "deleted": False, "verified": False}
    else:
        status = detail.get("status")
        ok = (
            True
            if not expect_status
            else str(status or "").upper() == str(expect_status).upper()
        )
        _emit(state, "verified", ok=ok, tool="exam.detail", examId=exam_id, status=status)
        payload = {
            "examId": detail.get("id") or exam_id,
            "title": detail.get("title"),
            "status": status,
            "durationMinutes": detail.get("durationMinutes"),
            "totalScore": detail.get("totalScore"),
            "verified": ok,
        }
    state["result"] = payload
    return payload


def _verify_ai_resource(
    state: AgentState,
    resource_id: Any,
    course_id: Any,
    expect_status: str | None = None,
) -> dict[str, Any] | None:
    try:
        data = call_tool(
            get_tool("ai-resource.list"),
            {"courseId": course_id},
            state.get("token", ""),
        )
    except ToolError as exc:
        _emit(state, "verified", ok=False, tool="ai-resource.list", message=exc.message)
        return {"resourceId": resource_id, "verified": False, "note": f"回读失败：{exc.message}，状态未知"}
    items = [it for it in _items(data) if isinstance(it, dict)]
    found = next((it for it in items if str(it.get("id")) == str(resource_id)), None)
    status = (found or {}).get("status")
    ok = found is not None
    if ok and expect_status:
        ok = str(status or "").upper() == str(expect_status).upper()
    _emit(state, "verified", ok=ok, tool="ai-resource.list", resourceId=resource_id, status=status)
    payload = {
        "resourceId": resource_id,
        "documentName": (found or {}).get("documentName"),
        "status": status,
        "chunkCount": (found or {}).get("chunkCount"),
        "verified": ok,
    }
    state["result"] = payload
    return payload


def _verify_student_submission(state: AgentState, assignment_id: Any) -> dict[str, Any] | None:
    """学生提交作业后回读「我的作业」，确认 submitted 真的变成 true。"""
    try:
        items = _student_assignments(state)
    except ToolError as exc:
        _emit(state, "verified", ok=False, tool="student.assignments", message=exc.message)
        return {"assignmentId": assignment_id, "verified": False, "note": f"提交后回读失败：{exc.message}，状态未知"}
    found = next((a for a in items if str(a.get("id")) == str(assignment_id)), None)
    submitted = bool((found or {}).get("submitted"))
    _emit(state, "verified", ok=submitted, tool="student.assignments", assignmentId=assignment_id, submitted=submitted)
    payload = {
        "assignmentId": assignment_id,
        "title": (found or {}).get("title"),
        "submitted": submitted,
        "score": (found or {}).get("score"),
        "verified": submitted,
    }
    state["result"] = payload
    return payload


def _verify_question(state: AgentState, question_id: Any, course_id: Any, expect_title: str | None = None) -> dict[str, Any] | None:
    """写后回读：question.list 里按 id 确认题目存在；给了期望标题还要对得上。"""
    try:
        data = call_tool(
            get_tool("question.list"),
            {"courseId": course_id},
            state.get("token", ""),
        )
    except ToolError as exc:
        _emit(state, "verified", ok=False, tool="question.list", message=exc.message)
        return None
    items = [it for it in _items(data) if isinstance(it, dict)]
    found = next((it for it in items if str(it.get("id")) == str(question_id)), None)
    ok = found is not None
    if ok and expect_title:
        ok = str(found.get("title") or found.get("stem") or "").strip() == str(expect_title).strip()
    _emit(
        state,
        "verified",
        ok=ok,
        tool="question.list",
        questionId=question_id,
        title=(found or {}).get("title"),
    )
    payload = {
        "questionId": question_id,
        "title": (found or {}).get("title") or expect_title,
        "questionCount": len(items),
        "verified": ok,
    }
    state["result"] = payload
    return payload


def _verify_question_deleted(state: AgentState, args: dict[str, Any]) -> dict[str, Any] | None:
    """写后回读：DELETE 无返回值，回读题库列表确认真的消失（软删后不在列表里）。"""
    question_id = args.get("id") or args.get("questionId")
    course_id = args.get("courseId")
    try:
        data = call_tool(
            get_tool("question.list"),
            {"courseId": course_id},
            state.get("token", ""),
        )
    except ToolError as exc:
        _emit(state, "verified", ok=False, tool="question.list", message=exc.message)
        return None
    items = [it for it in _items(data) if isinstance(it, dict)]
    still_there = any(str(it.get("id")) == str(question_id) for it in items) if question_id is not None else False
    ok = not still_there
    _emit(state, "verified", ok=ok, tool="question.list", questionId=question_id, deleted=ok)
    payload = {"questionId": question_id, "deleted": ok, "verified": ok, "questionCount": len(items)}
    state["result"] = payload
    return payload


def _verify_question_status(
    state: AgentState,
    question_id: Any,
    course_id: Any,
    expect_status: str,
) -> dict[str, Any] | None:
    """写后回读：question.list 里按 id 确认题目状态（审核 → PUBLISHED / REJECTED，归档 → ARCHIVED）。"""
    try:
        data = call_tool(
            get_tool("question.list"),
            {"courseId": course_id},
            state.get("token", ""),
        )
    except ToolError as exc:
        _emit(state, "verified", ok=False, tool="question.list", message=exc.message)
        return None
    items = [it for it in _items(data) if isinstance(it, dict)]
    found = next((it for it in items if str(it.get("id")) == str(question_id)), None)
    status = str((found or {}).get("status") or "").upper()
    ok = found is not None and status == str(expect_status or "").upper()
    _emit(
        state,
        "verified",
        ok=ok,
        tool="question.list",
        questionId=question_id,
        status=status,
    )
    payload = {
        "questionId": question_id,
        "title": (found or {}).get("title"),
        "status": status,
        "verified": ok,
    }
    state["result"] = payload
    return payload


def _verify_activity(state: AgentState, activity_id: Any, expect_title: str | None = None) -> dict[str, Any] | None:
    """写后回读：activity.list 里按 id（或标题）确认活动存在 / 标题对得上。"""
    try:
        data = call_tool(
            get_tool("activity.list"),
            {"page": 1, "size": 100},
            state.get("token", ""),
        )
    except ToolError as exc:
        _emit(state, "verified", ok=False, tool="activity.list", message=exc.message)
        return None
    items = [it for it in _items(data) if isinstance(it, dict)]
    found = None
    if activity_id is not None:
        found = next((it for it in items if str(it.get("id")) == str(activity_id)), None)
    if found is None and expect_title:
        found = next(
            (it for it in items if str(it.get("title") or "").strip() == str(expect_title).strip()),
            None,
        )
    ok = found is not None
    if ok and expect_title:
        ok = str(found.get("title") or "").strip() == str(expect_title).strip()
    _emit(
        state,
        "verified",
        ok=ok,
        tool="activity.list",
        activityId=(found or {}).get("id") if found else activity_id,
        activityTitle=(found or {}).get("title"),
    )
    payload = {
        "activityId": (found or {}).get("id") or activity_id,
        "activityTitle": (found or {}).get("title") or expect_title,
        "status": (found or {}).get("status"),
        "verified": ok,
    }
    state["result"] = payload
    return payload


def _verify_activity_cancelled(state: AgentState, activity_id: Any) -> dict[str, Any] | None:
    """取消回读：activity.detail 里确认状态变成 CANCELLED。"""
    try:
        data = call_tool(
            get_tool("activity.detail"),
            {"id": activity_id},
            state.get("token", ""),
        )
    except ToolError as exc:
        _emit(state, "verified", ok=False, tool="activity.detail", message=exc.message)
        return None
    info = data if isinstance(data, dict) else {}
    status = str(info.get("status") or "").upper()
    ok = status == "CANCELLED"
    _emit(state, "verified", ok=ok, tool="activity.detail", activityId=activity_id, status=status)
    payload = {"activityId": activity_id, "status": status, "cancelled": ok, "verified": ok}
    state["result"] = payload
    return payload


def _verify_assignment_deleted(state: AgentState, args: dict[str, Any]) -> dict[str, Any] | None:
    """写后回读：DELETE /api/assignments/{id} 无返回值，必须回读作业列表确认真的消失。"""
    assignment_id = args.get("id") or args.get("assignmentId")
    title = state.get("assignmentTitle") or args.get("assignmentTitle")
    try:
        spec = get_tool("assignment.list")
        payload = call_tool(spec, {"page": 1, "size": 100}, state.get("token", "")) or []
        if isinstance(payload, dict):
            for key in ("list", "records", "content", "data", "rows"):
                if isinstance(payload.get(key), list):
                    payload = payload[key]
                    break
            else:
                payload = []
        # 双判据：id 命中 或 标题命中 都算「还在」。只按 id 判会漏掉
        # 列表接口不返回 id / 回读参数里只有标题的场景，从而误报删除成功。
        found = False
        for item in payload:
            if not isinstance(item, dict):
                continue
            item_id = item.get("id") or item.get("assignmentId")
            if assignment_id is not None and str(item_id) == str(assignment_id):
                found = True
                break
            if title and str(item.get("title") or item.get("assignmentTitle") or "") == str(title):
                found = True
                break
        ok = not found
        _emit(
            state,
            "verified",
            ok=ok,
            tool="assignment.list",
            assignmentId=assignment_id,
            deleted=ok,
        )
        result = {
            "assignmentId": assignment_id,
            "title": title,
            "deleted": ok,
            "verified": ok,
            "count": len(payload),
        }
        state["result"] = result
        return result
    except ToolError as exc:
        _emit(state, "verified", ok=False, tool="assignment.list", message=exc.message)
        return None


def _verify_submission_review(state: AgentState, args: dict[str, Any]) -> dict[str, Any] | None:
    """批改写后回读：人工分是否真的落库、状态是否变成已评分。

    POST /review 返回空 data，所以这里必须回读提交列表，不能把请求成功当成已生效。
    """
    assignment_id = args.get("assignmentId")
    submission_id = args.get("submissionId")
    score = args.get("score")
    try:
        submissions = _fetch_submissions(state, assignment_id)
    except ToolError as exc:
        _emit(state, "verified", ok=False, tool="assignment.submissions", message=exc.message)
        return None

    found = next((s for s in submissions if str(s.get("id")) == str(submission_id)), None)
    if not found:
        _emit(state, "verified", ok=False, tool="assignment.submissions", submissionId=submission_id)
        return {
            "submissionId": submission_id,
            "studentName": args.get("studentName"),
            "assignmentTitle": args.get("assignmentTitle") or state.get("assignmentTitle"),
            "manualReviewScore": score,
            "verified": False,
            "message": "回读时没找到这条提交",
        }

    manual = found.get("manualReviewScore")
    total = found.get("totalScore")
    auto = found.get("autoTestScore")
    status = str(found.get("status") or "")
    ok = str(manual) == str(score) and status == "GRADED"
    payload = {
        "submissionId": submission_id,
        "assignmentId": assignment_id,
        "assignmentTitle": found.get("assignmentTitle") or args.get("assignmentTitle") or state.get("assignmentTitle"),
        "studentName": found.get("studentName") or args.get("studentName"),
        "manualReviewScore": manual,
        "autoTestScore": auto,
        "totalScore": total,
        "status": status,
        "comment": found.get("manualReview") or args.get("comment"),
        "verified": ok,
    }
    _emit(
        state,
        "verified",
        ok=ok,
        tool="assignment.submissions",
        submissionId=submission_id,
        manualReviewScore=manual,
        totalScore=total,
        status=status,
    )
    state["result"] = payload
    return payload


def _plan_fanout(state: AgentState, intent: dict[str, Any]) -> AgentState:
    """课程列表 → 按课程数动态展开节点。图的大小要等 seed 跑完才知道。"""
    fanout = intent.get("fanout") or {}
    parts = fanout.get("parts") or []
    if not parts:
        state["reply"] = "这句话我没拆出要读什么。"
        state["status"] = "DONE"
        return state

    labels = "、".join(p["label"] for p in parts)
    first_tool = parts[0]["tool"]
    steps = [
        {"id": "1", "title": "理解需求并画出任务图", "kind": "think", "risk": "R0"},
        {"id": "2", "title": "读取课程列表（决定图有多大）", "kind": "read", "risk": "R0", "tool": "course.list"},
        {"id": "3", "title": f"按课程数展开：每门课读{labels}", "kind": "read", "risk": "R0", "tool": first_tool},
        {"id": "4", "title": "把每门课的结果汇总", "kind": "read", "risk": "R0", "tool": "compose"},
    ]
    state["fanout"] = fanout
    state["plan"] = steps
    state["status"] = "PLANNED"

    _emit(
        state,
        "plan",
        steps=steps,
        risk="R0",
        riskLabel=RISK_LABEL.get("R0", "R0"),
        tool="course.list",
        args={},
        fanout=fanout,
        actions=[],
    )
    _emit(
        state,
        "dispatch",
        briefs=[
            {"task_id": "seed", "goal": "读取课程列表", "tool": "course.list", "agent": "course-builder", "deps": []},
            {
                "task_id": "expand",
                "goal": f"按课程数动态展开：每门课读{labels}",
                "tool": "由课程数决定",
                "agent": "course-builder",
                "deps": [],
            },
            {"task_id": "sum", "goal": "汇总每门课的结果", "tool": "compose", "agent": "main-agent", "deps": []},
        ],
        merge="dag",
    )
    return state


def _plan_dag(state: AgentState, intent: dict[str, Any]) -> AgentState:
    """把路由给的任务图补全成可执行的图：只读节点先解析 courseId，汇总节点原样保留。"""
    nodes: list[dict[str, Any]] = []
    for raw in intent.get("dag") or []:
        if raw.get("kind") == "compose":
            nodes.append(dict(raw))
            continue
        prepared = _prepare_action(state, raw["tool"], raw.get("args") or {})
        if prepared is None:
            return state  # 已经写了说明（例如找不到课程）
        spec = get_tool(raw["tool"])
        nodes.append({**raw, "kind": "tool", "args": prepared, "risk": spec.risk})

    if not nodes:
        state["reply"] = "这句话我没拆出可执行的任务。"
        state["status"] = "DONE"
        return state

    state["dag"] = nodes
    state["actions"] = [
        {"tool": n["tool"], "args": n.get("args") or {}, "risk": "R0"} for n in nodes if n.get("kind") == "tool"
    ]
    state["action"] = state["actions"][0]

    steps: list[dict[str, Any]] = [{"id": "1", "title": "理解需求并画出任务图", "kind": "think", "risk": "R0"}]
    for index, node in enumerate(nodes, start=2):
        steps.append(
            {
                "id": str(index),
                "title": node["goal"],
                "kind": "read",
                "risk": "R0",
                "tool": node.get("tool") or "compose",
            }
        )
    state["plan"] = steps
    state["status"] = "PLANNED"

    _emit(
        state,
        "plan",
        steps=steps,
        risk="R0",
        riskLabel=RISK_LABEL.get("R0", "R0"),
        tool=nodes[0].get("tool") or "compose",
        args=nodes[0].get("args") or {},
        dag=nodes,
        actions=[{"tool": a["tool"], "args": a["args"], "risk": "R0"} for a in state["actions"]],
    )
    _emit(
        state,
        "dispatch",
        briefs=[
            {
                "task_id": n["id"],
                "goal": n["goal"],
                "tool": n.get("tool") or "compose",
                "agent": "course-builder" if n.get("kind") != "compose" else "main-agent",
                "deps": n.get("deps") or [],
            }
            for n in nodes
        ],
        merge="dag",
    )
    return state


def plan_node(state: AgentState) -> AgentState:
    intent = state.get("route") or {}
    if intent.get("kind") != "action":
        return state

    if intent.get("dag"):
        return _plan_dag(state, intent)

    if intent.get("fanout"):
        return _plan_fanout(state, intent)

    raw_steps = intent.get("steps") or [{"tool": intent["tool"], "args": intent.get("args") or {}}]
    raw_steps = _expand_attachments(state, raw_steps)
    will_create = frozenset(
        (s.get("args") or {}).get("courseName", "")
        for s in raw_steps
        if s.get("tool") == "course.create"
    )

    actions: list[dict[str, Any]] = []
    for step in raw_steps:
        prepared = _prepare_action(state, step["tool"], step.get("args") or {}, will_create)
        if prepared is None:
            return state  # 已经写了说明，直接去 respond
        spec = get_tool(step["tool"])
        actions.append({"tool": step["tool"], "args": prepared, "risk": spec.risk})

    # 缺参数：一次性把缺的全列出来
    missing: list[str] = []
    for act in actions:
        spec = get_tool(act["tool"])
        # 上传步骤的 required 是 file，实际由 filePath 提供
        need = [] if act["tool"] == "courseware.upload" else missing_required(spec, act["args"])
        if act["args"].get("_defer_course"):
            # courseId 会在执行时由上一步建好的课程解析出来
            need = [m for m in need if m != "courseId"]
        if act["args"].get("_defer_file"):
            # fileUrl 会在执行时由上一步上传结果填进来
            need = [m for m in need if m != "fileUrl"]
        if act["args"].get("_defer_attempt"):
            # attemptId / answers 会在执行时由 student.exam_start 的返回值填进来
            need = [m for m in need if m not in ("attemptId", "answers")]
        missing += [m for m in need if m not in missing]
    if missing:
        labels = {
            "title": "题目名称",
            "stem": "题干",
            "referenceAnswer": "参考答案",
            "questionType": "题型",
            "options": "选项",
            "type": "任务类型",
            "description": "任务描述",
            "content": "成果内容",
            "courseId": "课程",
            "className": "班级名",
            "activityTitle": "活动标题",
            "taskTitle": "任务标题",
        }
        state["reply"] = "还缺这些信息：" + "、".join(labels.get(m, m) for m in missing) + "。补齐后我再执行。"
        state["status"] = "DONE"
        return state

    risk = max((a["risk"] for a in actions), key=lambda r: {"R0": 0, "R1": 1, "R2": 2, "R3": 3}.get(r, 2))
    steps: list[dict[str, Any]] = [{"id": "1", "title": "理解需求并确定要调用的能力", "kind": "think", "risk": "R0"}]
    for index, act in enumerate(actions, start=2):
        spec = get_tool(act["tool"])
        steps.append(
            {
                "id": str(index),
                "title": spec.description,
                "kind": "read" if spec.risk == "R0" else "write",
                "risk": spec.risk,
                "tool": spec.name,
                "agent": spec.agent,
                "agentName": _agent_display_name(spec.agent),
            }
        )
    if any(a["risk"] != "R0" for a in actions):
        steps.append(
            {"id": str(len(steps) + 1), "title": "回读校验结果，确认真的写进去了", "kind": "verify", "risk": "R0"}
        )

    state["plan"] = steps
    state["actions"] = actions
    state["action"] = actions[0]  # 兼容单动作的读法
    state["status"] = "PLANNED"

    _emit(
        state,
        "plan",
        steps=steps,
        risk=risk,
        riskLabel=RISK_LABEL.get(risk, risk),
        tool=actions[0]["tool"],
        args=_public_args(actions[0]["args"]),
        actions=[{"tool": a["tool"], "args": _public_args(a["args"]), "risk": a["risk"]} for a in actions],
    )

    if len(actions) > 1:
        _emit(
            state,
            "dispatch",
            briefs=[
                {
                    "task_id": f"t{index}",
                    "goal": get_tool(a["tool"]).description,
                    "agent": get_tool(a["tool"]).agent,
                    "tool": a["tool"],
                }
                for index, a in enumerate(actions, start=1)
            ],
            merge="single-confirm-card",
        )

    return state
def _resolve_department(state: AgentState, args: dict[str, Any]) -> str | None:
    """返回可用的院系名；返回 None 表示已经给用户写了说明，不再往下走。"""
    try:
        structure = call_tool(
            get_tool("school.structure"),
            {"schoolId": args.get("schoolId", 1)},
            state.get("token", ""),
        ) or {}
    except ToolError as exc:
        _emit(state, "gather", ok=False, tool="school.structure", message=exc.message)
        state["reply"] = (
            f"我没法读取你所在学校的院系（{exc.message}）。"
            "先在「管理中心 · 学校管理」里维护院系，或者直接告诉我院系名，我再建课。"
        )
        state["status"] = "DONE"
        return None

    departments = [d.get("name") for d in structure.get("departments", []) if d.get("name")]
    _emit(state, "gather", ok=True, tool="school.structure", departments=departments)
    if not departments:
        state["reply"] = "这所学校还没有配置院系。先在「管理中心 · 学校管理」里加一个院系，我再帮你建课。"
        state["status"] = "DONE"
        return None
    return departments[0]


def _resolve_course(state: AgentState, args: dict[str, Any], use_cache: bool = True) -> Any | None:
    """按课程名把 courseId 解析出来；返回 None 表示已写说明、不再往下走。

    use_cache：同一轮规划里多个动作要解析同一门课，只查一次；执行阶段必须拿新数据。
    """
    course_name = args.get("courseName")
    if not course_name:
        state["reply"] = "要操作哪门课？把课程名放在书名号里，例如：在《数据结构演示课》发布章节测验《第 2 章测验》。"
        state["status"] = "DONE"
        return None
    cached = state.get("_courses_cache") if use_cache else None
    # 学生只看自己加入的课程，避免学校课程列表里的课解析成功、真正调用时又被 403。
    list_tool = "student.courses" if str(state.get("role") or "").upper() == "STUDENT" else "course.list"
    try:
        courses = cached if cached is not None else call_tool(get_tool(list_tool), {}, state.get("token", "")) or []
        if cached is None:
            state["_courses_cache"] = courses
    except ToolError as exc:
        _emit(state, "gather", ok=False, tool=list_tool, message=exc.message)
        if exc.code in (401, 403):
            state["reply"] = f"我没有权限读取课程列表（{exc.message}）。这不是数据问题，换个有权限的账号再试。"
        elif list_tool == "student.courses":
            state["reply"] = f"我没法读取你加入的课程（{exc.message}）。可以先确认账号是否已经加入教学班。"
        else:
            state["reply"] = f"我没法读取你的课程列表（{exc.message}）。先建一门课，或者告诉我课程名，我再帮你加章节。"
        state["status"] = "DONE"
        return None

    def _name_of(course: dict[str, Any]) -> str:
        return str(course.get("courseName") or course.get("name") or "")

    match = None
    for c in courses:
        if _name_of(c) == course_name:
            match = c
            break

    # 全名没命中：允许"操作系统"命中"操作系统原理"，但只在唯一时自动采用
    fuzzy = False
    if match is None and course_name:
        near = [c for c in courses if course_name in _name_of(c) or _name_of(c) in course_name]
        if len(near) == 1:
            match = near[0]
            fuzzy = True
            actual = _name_of(match)
            args["courseName"] = actual
            state["courseName"] = actual
        elif len(near) > 1:
            # 同一轮里多个动作解析同一门课只打一次接口，也就只报一次 gather（避免事件流里刷屏）
            if cached is None:
                _emit(
                    state,
                    "gather",
                    ok=True,
                    tool="course.list",
                    courses=[_name_of(c) for c in courses],
                    candidates=[_name_of(c) for c in near],
                )
            names = "、".join(f"《{_name_of(c)}》" for c in near)
            state["reply"] = f"找到 {len(near)} 门相近的课程：{names}。把课程名说全一点，我再查。"
            state["status"] = "DONE"
            return None

    if cached is None:
        payload: dict[str, Any] = {
            "ok": True,
            "tool": list_tool,
            "courses": [_name_of(c) for c in courses],
        }
        if fuzzy and match is not None:
            payload["requested"] = course_name
            payload["matched"] = _name_of(match)
            payload["note"] = "按相近课程名匹配"
        _emit(state, "gather", **payload)

    if match is None:
        state["reply"] = f"找不到名为《{course_name}》的课程。先帮我建一门《{course_name}》，或者确认课程名是否正确。"
        state["status"] = "DONE"
        return None
    return match.get("id")


def _resolve_managed_course(
    state: AgentState, args: dict[str, Any], status: str = "ACTIVE"
) -> Any | None:
    """归档 / 恢复课程用：在「我管理的课程」里按名字找（必须精确匹配）。

    /api/courses 只返回本校 ACTIVE 课程，可能不含本人可管理的课程（例如跨校 /
    学校为空的旧课），所以这里统一走 /api/courses/manage。
    归档 / 恢复会改可见性，宁可反问也不做相近名猜测。
    """
    course_name = str(args.get("courseName") or "").strip()
    if not course_name:
        verb = "恢复" if status == "ARCHIVED" else "归档"
        state["reply"] = f"要{verb}哪门课？把课程名放在书名号里，例如：{verb}课程《数据结构演示课》。"
        state["status"] = "DONE"
        return None
    try:
        data = call_tool(
            get_tool("course.manage_list"),
            {"status": status},
            state.get("token", ""),
        )
    except ToolError as exc:
        _emit(state, "gather", ok=False, tool="course.manage_list", message=exc.message)
        where = "已归档课程" if status == "ARCHIVED" else "我管理的课程"
        if exc.code in (401, 403):
            state["reply"] = f"我没有权限读取{where}（{exc.message}）。换个有权限的账号再试。"
        else:
            state["reply"] = f"我没法读取{where}（{exc.message}），所以没有继续。"
        state["status"] = "DONE"
        return None
    courses = [c for c in _items(data) if isinstance(c, dict)]

    def _name_of(course: dict[str, Any]) -> str:
        return str(course.get("courseName") or course.get("name") or "")

    match = next((c for c in courses if _name_of(c) == course_name), None)
    if match is None:
        near = [c for c in courses if course_name in _name_of(c) or _name_of(c) in course_name]
        where = "已归档的课程" if status == "ARCHIVED" else "我管理的课程"
        if near:
            name_line = "相近的有：" + "、".join(f"《{_name_of(c)}》" for c in near[:8]) + "。"
        elif courses:
            name_line = "当前的课程：" + "、".join(f"《{_name_of(c)}》" for c in courses[:8]) + "。"
        else:
            name_line = f"当前{where}是空的。"
        hint = (
            "如果课还没归档，直接说「归档课程《…》」就行。"
            if status == "ARCHIVED"
            else "把课程名说全一点，我再继续。"
        )
        state["reply"] = f"{where}里没有《{course_name}》。{name_line}{hint}"
        state["status"] = "DONE"
        return None
    state["courseName"] = _name_of(match)
    _emit(
        state,
        "gather",
        ok=True,
        tool="course.manage_list",
        matched=state["courseName"],
        requested=course_name,
    )
    return match.get("id")


def _resolve_archived_course(state: AgentState, args: dict[str, Any]) -> Any | None:
    """恢复课程用：只在 ARCHIVED 的课程里按名字找（/api/courses 只返回 ACTIVE）。"""
    return _resolve_managed_course(state, args, status="ARCHIVED")


def _resolve_student_course(state: AgentState, args: dict[str, Any]) -> Any | None:
    """学生课程：点名了就按名字解析；没点名时，只有一门课就自动用，多门就反问。"""
    if args.get("courseId"):
        return args["courseId"]
    if args.get("courseName"):
        return _resolve_course(state, args)
    try:
        courses = call_tool(get_tool("student.courses"), {}, state.get("token", "")) or []
    except ToolError as exc:
        _emit(state, "gather", ok=False, tool="student.courses", message=exc.message)
        state["reply"] = f"我没法读取你加入的课程（{exc.message}），所以还没开始。"
        state["status"] = "DONE"
        return None
    courses = [c for c in courses if isinstance(c, dict)]
    if not courses:
        state["reply"] = "你还没有加入任何课程。先让老师把你加入教学班，再回来做错题和自测。"
        state["status"] = "DONE"
        return None
    if len(courses) == 1:
        course = courses[0]
        name = str(course.get("courseName") or course.get("name") or "")
        args["courseId"] = course.get("id")
        args["courseName"] = name
        state["courseName"] = name
        _emit(state, "gather", ok=True, tool="student.courses", matched=name, note="你只有这一门课，自动使用")
        return args["courseId"]
    names = "、".join(f"《{c.get('courseName') or c.get('name')}》" for c in courses[:10])
    state["reply"] = f"你加入了 {len(courses)} 门课程：{names}。\n要针对哪门课？例如：总结《{courses[0].get('courseName') or courses[0].get('name')}》的错题。"
    state["status"] = "DONE"
    return None


def _student_assignments(state: AgentState) -> list[dict[str, Any]]:
    data = call_tool(get_tool("student.assignments"), {}, state.get("token", ""))
    return [item for item in _items(data) if isinstance(item, dict)]


def _resolve_student_assignment(state: AgentState, args: dict[str, Any]) -> bool:
    """学生提交作业：assignmentTitle → assignmentId（读「我的作业」，不猜）。"""
    if args.get("assignmentId"):
        return True
    title = str(args.get("assignmentTitle") or "").strip()
    if not title:
        state["reply"] = "要交哪份作业？说个作业标题。"
        state["status"] = "DONE"
        return False
    try:
        items = _student_assignments(state)
    except ToolError as exc:
        _emit(state, "gather", ok=False, tool="student.assignments", message=exc.message)
        state["reply"] = f"我没法读取布置给你的作业（{exc.message}），所以没有提交。"
        state["status"] = "DONE"
        return False
    if not items:
        state["reply"] = "目前没有布置给你的作业。"
        state["status"] = "DONE"
        return False
    exact = [a for a in items if str(a.get("title") or "").strip() == title]
    hits = exact or [
        a for a in items
        if title in str(a.get("title") or "") or str(a.get("title") or "") in title
    ]
    if not hits:
        names = "、".join(f"《{a.get('title') or '（无标题）'}》" for a in items[:8])
        state["reply"] = f"没找到标题为《{title}》的作业。布置给你的作业有：{names}。"
        state["status"] = "DONE"
        return False
    if len(hits) > 1:
        names = "、".join(f"《{a.get('title') or '（无标题）'}》" for a in hits[:8])
        state["reply"] = f"有 {len(hits)} 份作业和《{title}》有关：{names}。把标题说全一点，我再提交。"
        state["status"] = "DONE"
        return False
    matched = hits[0]
    args["assignmentId"] = matched.get("id")
    args["assignmentTitle"] = str(matched.get("title") or title)
    state["assignmentTitle"] = args["assignmentTitle"]
    _emit(state, "gather", ok=True, tool="student.assignments", matched=args["assignmentTitle"])
    return True


def _resolve_student_exam(state: AgentState, args: dict[str, Any]) -> bool:
    """学生考试：examTitle（+ 课程）→ 考试 id（读「我加入的课程 → 已发布考试」）。"""
    if args.get("id"):
        return True
    title = str(args.get("examTitle") or args.get("examTitle") or "").strip()
    if not title:
        state["reply"] = "是哪一场考试？说个考试标题。"
        state["status"] = "DONE"
        return False
    if not args.get("courseId"):
        course_id = _resolve_student_course(state, args)
        if course_id is None:
            return False
        args["courseId"] = course_id
    try:
        data = call_tool(
            get_tool("student.exams"),
            {"courseId": args.get("courseId")},
            state.get("token", ""),
        )
    except ToolError as exc:
        _emit(state, "gather", ok=False, tool="student.exams", message=exc.message)
        state["reply"] = f"我没法读取你的考试列表（{exc.message}），所以没有开始。"
        state["status"] = "DONE"
        return False
    items = [item for item in _items(data) if isinstance(item, dict)]
    if not items:
        state["reply"] = f"课程《{args.get('courseName') or ''}》下还没有发布给你的考试。"
        state["status"] = "DONE"
        return False
    exact = [e for e in items if str(e.get("title") or "").strip() == title]
    hits = exact or [
        e for e in items
        if title in str(e.get("title") or "") or str(e.get("title") or "") in title
    ]
    if not hits:
        names = "、".join(f"《{e.get('title') or '（无标题）'}》" for e in items[:8])
        state["reply"] = f"没找到考试《{title}》。已发布的考试有：{names}。"
        state["status"] = "DONE"
        return False
    if len(hits) > 1:
        names = "、".join(f"《{e.get('title') or '（无标题）'}》" for e in hits[:8])
        state["reply"] = f"有 {len(hits)} 场考试和《{title}》有关：{names}。把标题说全一点。"
        state["status"] = "DONE"
        return False
    matched = hits[0]
    args["id"] = matched.get("id")
    args["examTitle"] = str(matched.get("title") or title)
    state["examTitle"] = args["examTitle"]
    _emit(state, "gather", ok=True, tool="student.exams", matched=args["examTitle"])
    return True


def _pick_attachment(state: AgentState, args: dict[str, Any]) -> bool:
    """从本轮对话附件里挑一个文件填进 args（filePath / fileName / fileType）。"""
    if args.get("filePath"):
        return True
    files = state.get("attachments") or []
    want = str(args.get("fileName") or "").strip()
    picked = next(
        (f for f in files if want and str(f.get("fileName") or "") == want),
        None,
    )
    if picked is None and len(files) == 1:
        picked = files[0]
    if picked is None and len(files) > 1:
        names = "、".join(str(f.get("fileName") or "") for f in files)
        state["reply"] = f"这次带了 {len(files)} 个附件（{names}），要用哪一个？说一下文件名，我一次只处理一份。"
        state["status"] = "DONE"
        return False
    if picked is None:
        state["reply"] = "这次没有收到附件。把文档一起发上来，我再解析。"
        state["status"] = "DONE"
        return False
    args["filePath"] = str(picked.get("filePath") or "")
    args["fileName"] = str(picked.get("fileName") or args.get("fileName") or "")
    args["fileType"] = str(picked.get("fileType") or "application/octet-stream")
    if not args["filePath"]:
        state["reply"] = "附件没有落到本地路径，无法上传。请重新发送文件。"
        state["status"] = "DONE"
        return False
    return True


def _course_sections(state: AgentState, course_id: Any) -> list[dict[str, Any]]:
    data = call_tool(get_tool("course.sections"), {"id": course_id}, state.get("token", ""))
    return [section for section in _items(data) if isinstance(section, dict)]


def _resolve_section(state: AgentState, args: dict[str, Any]) -> bool:
    """小节标题 → sectionId；课程只有一个小节时自动采用。"""
    if args.get("sectionId"):
        return True
    course_id = args.get("courseId")
    if course_id is None:
        state["reply"] = "要操作哪门课的小节？先告诉课程名。"
        state["status"] = "DONE"
        return False
    try:
        sections = _course_sections(state, course_id)
    except ToolError as exc:
        _emit(state, "gather", ok=False, tool="course.sections", message=exc.message)
        state["reply"] = f"我没法读取《{args.get('courseName')}》的小节（{exc.message}），所以没有继续。"
        state["status"] = "DONE"
        return False
    if not sections:
        state["reply"] = f"《{args.get('courseName')}》还没有小节，先在课程页建小节，再做章节测验 / 导入题库。"
        state["status"] = "DONE"
        return False
    title = str(args.get("sectionTitle") or "").strip()
    exact = [s for s in sections if str(s.get("title") or "").strip() == title] if title else []
    hits = exact or (
        [s for s in sections if title and (title in str(s.get("title") or "") or str(s.get("title") or "") in title)]
        if title else []
    )
    if not hits and not title and len(sections) == 1:
        hits = sections
    if not hits:
        names = "、".join(f"《{s.get('title')}》" for s in sections[:10])
        state["reply"] = f"没找到小节《{title}》。《{args.get('courseName')}》的小节有：{names}。"
        state["status"] = "DONE"
        return False
    if len(hits) > 1:
        names = "、".join(f"《{s.get('title')}》" for s in hits[:10])
        state["reply"] = f"有 {len(hits)} 个小节都对得上《{title}》：{names}。把小节名说全一点。"
        state["status"] = "DONE"
        return False
    args["sectionId"] = hits[0].get("id")
    args["sectionTitle"] = str(hits[0].get("title") or title)
    _emit(state, "gather", ok=True, tool="course.sections", matched=args["sectionTitle"])
    return True


def _resolve_forum_post(state: AgentState, args: dict[str, Any]) -> bool:
    """帖子标题 → postId（列表只返回已通过帖子；找不到就列候选，不猜）。"""
    if args.get("postId") or args.get("id"):
        args["postId"] = args.get("postId") or args.get("id")
        return True
    title = str(args.get("postTitle") or "").strip()
    if not title:
        state["reply"] = "是哪条帖子？把帖子标题放在书名号里，例如：给论坛帖子《复盘》点赞。"
        state["status"] = "DONE"
        return False
    try:
        data = call_tool(
            get_tool("forum.list_posts"),
            {"page": 1, "size": 50, "keyword": title},
            state.get("token", ""),
        )
    except ToolError as exc:
        _emit(state, "gather", ok=False, tool="forum.list_posts", message=exc.message)
        state["reply"] = f"我没法读取论坛帖子（{exc.message}），所以没有继续。"
        state["status"] = "DONE"
        return False
    items = [it for it in _items(data) if isinstance(it, dict)]
    exact = [it for it in items if str(it.get("title") or "").strip() == title]
    hits = exact or [it for it in items if title in str(it.get("title") or "")]
    if not hits:
        names = "、".join(f"《{it.get('title')}》" for it in items[:8])
        state["reply"] = f"没找到标题为《{title}》的帖子。论坛里（已通过审核的）有：{names or '（暂无）'}。"
        state["status"] = "DONE"
        return False
    if len(hits) > 1:
        names = "、".join(f"《{it.get('title')}》" for it in hits[:8])
        state["reply"] = f"有 {len(hits)} 条帖子都和《{title}》有关：{names}。把标题说全一点。"
        state["status"] = "DONE"
        return False
    matched = hits[0]
    args["postId"] = matched.get("id")
    args["id"] = matched.get("id")
    args["postTitle"] = str(matched.get("title") or title)
    _emit(state, "gather", ok=True, tool="forum.list_posts", matched=args["postTitle"])
    return True


def _resolve_forum_comment(state: AgentState, args: dict[str, Any]) -> bool:
    """删评论：帖子 + 评论内容 → commentId。"""
    if args.get("id"):
        return True
    if not _resolve_forum_post(state, args):
        return False
    content = str(args.get("commentContent") or "").strip()
    if not content:
        state["reply"] = "要删哪条评论？把评论内容说全一点，或者直接给评论 id。"
        state["status"] = "DONE"
        return False
    try:
        detail = _forum_detail(state, args.get("postId"))
    except ToolError as exc:
        _emit(state, "gather", ok=False, tool="forum.post_detail", message=exc.message)
        state["reply"] = f"我没法读取帖子详情（{exc.message}），所以没有删评论。"
        state["status"] = "DONE"
        return False
    comments = [c for c in (detail.get("comments") or []) if isinstance(c, dict)]
    exact = [c for c in comments if str(c.get("content") or "").strip() == content]
    hits = exact or [c for c in comments if content in str(c.get("content") or "")]
    if not hits:
        state["reply"] = f"帖子《{args.get('postTitle')}》里没找到这条评论，删除没继续。"
        state["status"] = "DONE"
        return False
    if len(hits) > 1:
        state["reply"] = f"有 {len(hits)} 条评论都包含「{content}」，删评论没继续。请给出评论 id。"
        state["status"] = "DONE"
        return False
    args["id"] = hits[0].get("id")
    args["commentContent"] = str(hits[0].get("content") or content)
    _emit(state, "gather", ok=True, tool="forum.post_detail", commentId=args["id"])
    return True


def _lookup_notice_record(state: AgentState, args: dict[str, Any]) -> dict[str, Any] | None:
    """公告标题 → 真实公告记录（含草稿 / 已撤回）。"""
    if args.get("id") and not args.get("noticeTitle"):
        try:
            return call_tool(get_tool("notice.lookup"), {"page": 1, "size": 50}, state.get("token", ""))
        except ToolError:
            return {}
    title = str(args.get("noticeTitle") or args.get("title") or "").strip()
    query: dict[str, Any] = {"page": 1, "size": 50}
    if title:
        query["keyword"] = title
    try:
        data = call_tool(get_tool("notice.lookup"), query, state.get("token", ""))
    except ToolError as exc:
        _emit(state, "gather", ok=False, tool="notice.lookup", message=exc.message)
        state["reply"] = f"我没法读取公告列表（{exc.message}），所以没有继续。"
        state["status"] = "DONE"
        return None
    items = [it for it in (data.get("list") if isinstance(data, dict) else None) or [] if isinstance(it, dict)]
    if args.get("id"):
        found = next((it for it in items if str(it.get("id")) == str(args["id"])), None)
        if found is not None:
            return found
    exact = [it for it in items if str(it.get("title") or "").strip() == title] if title else []
    hits = exact or ([it for it in items if title and title in str(it.get("title") or "")] if title else [])
    if not hits:
        names = "、".join(f"《{it.get('title')}》" for it in items[:8])
        state["reply"] = f"没找到公告《{title}》。当前公告有：{names or '（暂无）'}。"
        state["status"] = "DONE"
        return None
    if len(hits) > 1:
        names = "、".join(f"《{it.get('title')}》" for it in hits[:8])
        state["reply"] = f"有 {len(hits)} 条公告都和《{title}》有关：{names}。把标题说全一点。"
        state["status"] = "DONE"
        return None
    matched = hits[0]
    args["id"] = matched.get("id")
    args["noticeTitle"] = str(matched.get("title") or title)
    _emit(state, "gather", ok=True, tool="notice.lookup", matched=args["noticeTitle"], status=matched.get("status"))
    return matched


def _resolve_course_resource(state: AgentState, args: dict[str, Any]) -> bool:
    """课程资源文档名 → 资源 id（按课程 + 文档名，不猜）。"""
    if args.get("id"):
        return True
    if not args.get("courseId"):
        course_id = _resolve_course(state, args)
        if course_id is None:
            return False
        args["courseId"] = course_id
    name = str(args.get("documentName") or "").strip()
    if not name:
        state["reply"] = "要处理哪份课程资源？把文档名放在书名号里。"
        state["status"] = "DONE"
        return False
    try:
        data = call_tool(get_tool("ai-resource.list"), {"courseId": args["courseId"]}, state.get("token", ""))
    except ToolError as exc:
        _emit(state, "gather", ok=False, tool="ai-resource.list", message=exc.message)
        state["reply"] = f"我没法读取课程资源列表（{exc.message}），所以没有继续。"
        state["status"] = "DONE"
        return False
    items = [it for it in _items(data) if isinstance(it, dict)]
    exact = [it for it in items if str(it.get("documentName") or "").strip() == name]
    hits = exact or [it for it in items if name in str(it.get("documentName") or "")]
    if not hits:
        names = "、".join(f"《{it.get('documentName')}》" for it in items[:8])
        state["reply"] = f"《{args.get('courseName')}》里没找到资源《{name}》。已上传的：{names or '（暂无）'}。"
        state["status"] = "DONE"
        return False
    if len(hits) > 1:
        names = "、".join(f"《{it.get('documentName')}》" for it in hits[:8])
        state["reply"] = f"有 {len(hits)} 份资源都和《{name}》有关：{names}。把文档名说全一点。"
        state["status"] = "DONE"
        return False
    matched = hits[0]
    args["id"] = matched.get("id")
    args["documentName"] = str(matched.get("documentName") or name)
    _emit(state, "gather", ok=True, tool="ai-resource.list", matched=args["documentName"], status=matched.get("status"))
    return True


def _resolve_quiz(state: AgentState, args: dict[str, Any]) -> bool:
    """测验标题 → 测验 id（先按课程查小节，再逐小节查测验）。"""
    if args.get("id"):
        return True
    if not args.get("courseId"):
        course_id = _resolve_course(state, args)
        if course_id is None:
            return False
        args["courseId"] = course_id
    title = str(args.get("quizTitle") or args.get("title") or "").strip()
    if not title:
        state["reply"] = "是哪一场章节测验？把测验标题放在书名号里。"
        state["status"] = "DONE"
        return False
    if args.get("sectionId"):
        sections = [{"id": args["sectionId"], "title": args.get("sectionTitle") or ""}]
    else:
        try:
            sections = _course_sections(state, args["courseId"])
        except ToolError as exc:
            _emit(state, "gather", ok=False, tool="course.sections", message=exc.message)
            state["reply"] = f"我没法读取课程小节（{exc.message}），所以没有继续。"
            state["status"] = "DONE"
            return False
    candidates: list[dict[str, Any]] = []
    for section in sections:
        try:
            data = call_tool(
                get_tool("quiz.list"),
                {"courseId": args["courseId"], "sectionId": section.get("id")},
                state.get("token", ""),
            )
        except ToolError as exc:
            _emit(state, "gather", ok=False, tool="quiz.list", message=exc.message)
            state["reply"] = f"我没法读取《{args.get('courseName')}》的章节测验（{exc.message}），所以没有继续。"
            state["status"] = "DONE"
            return False
        for item in _items(data):
            if isinstance(item, dict):
                item = dict(item)
                item.setdefault("_sectionTitle", section.get("title"))
                candidates.append(item)
    exact = [q for q in candidates if str(q.get("title") or "").strip() == title]
    hits = exact or [q for q in candidates if title in str(q.get("title") or "")]
    if not hits:
        names = "、".join(f"《{q.get('title')}》" for q in candidates[:10])
        state["reply"] = f"没找到章节测验《{title}》。《{args.get('courseName')}》的小节测验有：{names or '（暂无）'}。"
        state["status"] = "DONE"
        return False
    if len(hits) > 1:
        names = "、".join(f"《{q.get('title')}》" for q in hits[:8])
        state["reply"] = f"有 {len(hits)} 场测验都和《{title}》有关：{names}。把标题说全一点。"
        state["status"] = "DONE"
        return False
    matched = hits[0]
    args["id"] = matched.get("id")
    args["quizTitle"] = str(matched.get("title") or title)
    args["sectionId"] = matched.get("sectionId") or args.get("sectionId")
    args["chapter"] = matched.get("chapter") or args.get("chapter")
    state["quizTitle"] = args["quizTitle"]
    _emit(state, "gather", ok=True, tool="quiz.list", matched=args["quizTitle"])
    return True


_EXAM_DETAIL_FIELDS = (
    "description",
    "totalScore",
    "durationMinutes",
    "attemptLimit",
    "startAt",
    "endAt",
    "shuffleQuestions",
)


def _resolve_exam_for_write(state: AgentState, args: dict[str, Any], *, need_body: bool) -> bool:
    """考试标题 → examId；need_body=True 时用详情补全「整条覆盖」需要的旧字段。"""
    if not args.get("courseId"):
        course_id = _resolve_course(state, args)
        if course_id is None:
            return False
        args["courseId"] = course_id
    title = str(args.get("examTitle") or args.get("title") or "").strip()
    try:
        items = _fetch_exam_list(state, args.get("courseId"))
    except ToolError as exc:
        _emit(state, "gather", ok=False, tool="exam.list", message=exc.message)
        state["reply"] = f"我没法读取《{args.get('courseName')}》的考试列表（{exc.message}），所以没有继续。"
        state["status"] = "DONE"
        return False
    exact = [e for e in items if str(e.get("title") or "").strip() == title] if title else []
    hits = exact or ([e for e in items if title and title in str(e.get("title") or "")] if title else [])
    if not hits:
        names = "、".join(f"《{e.get('title')}》" for e in items[:8])
        state["reply"] = f"没找到考试《{title}》。课程下的考试有：{names or '（暂无）'}。"
        state["status"] = "DONE"
        return False
    if len(hits) > 1:
        names = "、".join(f"《{e.get('title')}》" for e in hits[:8])
        state["reply"] = f"有 {len(hits)} 场考试都和《{title}》有关：{names}。把标题说全一点。"
        state["status"] = "DONE"
        return False
    matched = hits[0]
    exam_id = args.get("id") or matched.get("id")
    args["id"] = exam_id
    args["examTitle"] = str(matched.get("title") or title)
    args["_examStatus"] = str(matched.get("status") or "").upper()
    state["examTitle"] = args["examTitle"]
    if not need_body:
        _emit(state, "gather", ok=True, tool="exam.list", matched=args["examTitle"])
        return True
    try:
        detail = call_tool(get_tool("exam.detail"), {"id": exam_id}, state.get("token", ""))
    except ToolError as exc:
        _emit(state, "gather", ok=False, tool="exam.detail", message=exc.message)
        state["reply"] = f"我没法读取考试《{args['examTitle']}》的详情（{exc.message}），所以没有改。"
        state["status"] = "DONE"
        return False
    detail = detail if isinstance(detail, dict) else {}
    for key in _EXAM_DETAIL_FIELDS:
        if args.get(key) is None:
            args[key] = detail.get(key)
    args["title"] = args.get("title") or detail.get("title") or args["examTitle"]
    questions = []
    for item in detail.get("questions") or []:
        if isinstance(item, dict) and item.get("id"):
            questions.append({"questionId": item.get("id"), "score": item.get("score") or 10})
    if questions:
        args["questions"] = questions
    _emit(state, "gather", ok=True, tool="exam.detail", matched=args["examTitle"], questionCount=len(questions))
    return True


_TRUE_WORDS = ("对", "正确", "是", "T", "true", "True", "√")
_FALSE_WORDS = ("错", "错误", "否", "F", "false", "False", "×")


def _build_exam_answers(answer_text: str, questions: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], str | None]:
    """把「1.A 2.B 3.对」按题号对到真实 questionId；对不上返回 (空, 说明)。"""
    if not questions:
        return [], "没拿到这场考试的题目，无法把答案对到题目上，请重新开始考试。"
    ordered = sorted(questions, key=lambda q: int(q.get("sortOrder") or q.get("id") or 0))
    pairs = re.findall(r"(\d{1,3})\s*[.、:：)）]\s*([^\s,，;；、]+)", answer_text or "")
    if not pairs:
        return [], "答案格式没看懂：按「1.A 2.B 3.对」这种题号 + 答案写，我再提交。"
    answers: list[dict[str, Any]] = []
    problems: list[str] = []
    for number, raw in pairs:
        index = int(number)
        if not (1 <= index <= len(ordered)):
            problems.append(f"第 {index} 题（共 {len(ordered)} 道）")
            continue
        question_id = ordered[index - 1].get("id")
        value = raw.strip()
        normalized = next((w for w in _TRUE_WORDS if value == w), None)
        if normalized is None:
            normalized = next((w for w in _FALSE_WORDS if value == w), None)
        answers.append({"questionId": question_id, "answer": normalized or value.upper() if len(value) == 1 else value})
    if problems:
        return [], f"题号对不上：{'、'.join(problems)}。这场考试共 {len(ordered)} 道题，按题号重新写答案。"
    return answers, None


CN_CLASS_NUMERALS = {
    "一": "1", "二": "2", "三": "3", "四": "4", "五": "5",
    "六": "6", "七": "7", "八": "8", "九": "9", "十": "10",
}


def _class_name_of(item: dict[str, Any]) -> str:
    return str(item.get("className") or item.get("name") or "")


def _class_hits(classes: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    """班级名匹配：先子串；再「课程名 N 班」→ 压平年级/装饰字；最后「课程 N 班」补上年级；再「一班」数字映射。"""
    hits = [c for c in classes if name in _class_name_of(c)]
    if hits:
        return hits
    # 「数据结构演示课 1 班」：取「课程 数字 班」的形状，对每个班把名字压平
    m = re.match(r"^(.*?)\s*(\d+)\s*班$", name)
    if m:
        course_part, digit = m.group(1).strip(), m.group(2)
        for c in classes:
            raw_name = _class_name_of(c)
            flat = re.sub(r"\s*[·\-]\s*", " ", raw_name)
            flat = re.sub(r"\d{4}\s*级\s*", "", flat)  # 去掉「2026 级」
            flat = re.sub(r"\s+", " ", flat).strip()
            # 压平后直接匹配
            if flat.startswith(course_part) and re.search(rf"\b{digit}\s*班$", flat):
                hits.append(c)
                continue
            # 用户没带年级，但班名是「课程 N 班 · 年级 2 班」这种：把年级段去掉再比
            # 用户说「课程 N 班」，但班名以「N 班」开头（后面跟「 · 年级 M 班」）：取第一段再比
            first_segment = re.split(r"\s*·\s*", raw_name)[0].strip()
            if re.fullmatch(rf"{digit}\s*班", first_segment):
                hits.append(c)
        if hits:
            return hits
    match = re.match(r"^([一二三四五六七八九十]+)\s*班$", name)
    if match:
        digit = CN_CLASS_NUMERALS.get(match.group(1))
        if digit:
            hits = [c for c in classes if re.search(rf"{digit}\s*班", _class_name_of(c))]
    return hits


def _course_id_by_name(state: AgentState, name: str) -> Any | None:
    """班级名对不上时，允许用课程名找班（只读、静默，不写 reply）。"""
    try:
        courses = call_tool(get_tool("course.list"), {}, state.get("token", "")) or []
    except ToolError:
        return None
    exact = [c for c in courses if str(c.get("courseName") or c.get("name") or "") == name]
    if exact:
        return exact[0].get("id")
    near = [
        c
        for c in courses
        if name and (name in str(c.get("courseName") or "") or str(c.get("courseName") or "") in name)
    ]
    if len(near) == 1:
        return near[0].get("id")
    return None


def _resolve_class(state: AgentState, args: dict[str, Any], status: str = "ACTIVE") -> Any | None:
    """按 className/课程名把 classId 解析出来；返回 None 表示已写说明、不再往下走。

    status：默认只找 ACTIVE；恢复教学班时要找 ARCHIVED。
    """
    if args.get("classId"):
        return args["classId"]
    name = str(args.get("className") or "").strip()
    if not name:
        state["reply"] = "要查哪个班？例如：数据结构演示课那个班。"
        state["status"] = "DONE"
        return None

    cache_key = f"_classes_cache_{status}"
    cached = state.get(cache_key)
    try:
        classes = cached if cached is not None else [
            c
            for c in _items(
                call_tool(get_tool("class.list"), {"status": status}, state.get("token", ""))
            )
            if isinstance(c, dict)
        ]
        if cached is None:
            state[cache_key] = classes
    except ToolError as exc:
        _emit(state, "gather", ok=False, tool="class.list", message=exc.message)
        if exc.code in (401, 403):
            state["reply"] = f"我没有权限读取教学班列表（{exc.message}）。换个有权限的账号再试。"
        else:
            state["reply"] = f"我没法读取你的教学班列表（{exc.message}）。"
        state["status"] = "DONE"
        return None

    if not classes:
        state["reply"] = (
            "你名下没有已归档的教学班。要恢复的话，先确认它确实归档过。"
            if status == "ARCHIVED"
            else "你名下还没有教学班。"
        )
        state["status"] = "DONE"
        return None

    hits = _class_hits(classes, name)
    if not hits:
        course_id = _course_id_by_name(state, name)
        if course_id is not None:
            hits = [c for c in classes if str(c.get("courseId")) == str(course_id)]

    if not hits:
        names = "、".join(f"《{_class_name_of(c)}》" for c in classes[:8])
        where = "已归档的教学班" if status == "ARCHIVED" else "你名下的教学班"
        state["reply"] = f"没找到和《{name}》对得上的教学班。{where}有：{names}。说全一点，我再查。"
        state["status"] = "DONE"
        return None

    if len(hits) > 1:
        names = "、".join(f"《{_class_name_of(c)}》" for c in hits)
        state["reply"] = f"有 {len(hits)} 个教学班都和《{name}》有关：{names}。把班级名说全一点，我再查。"
        state["status"] = "DONE"
        return None

    matched = hits[0]
    state["className"] = _class_name_of(matched)
    state["classId"] = matched.get("id")
    if matched.get("courseId") is not None:
        state["classCourseId"] = matched.get("courseId")
        args.setdefault("courseId", matched.get("courseId"))
    _emit(
        state,
        "gather",
        ok=True,
        tool="class.list",
        classes=[_class_name_of(c) for c in classes],
        requested=name,
        matched=state["className"],
    )
    return matched.get("id")


def _resolve_workbench_class(state: AgentState, args: dict[str, Any]) -> Any | None:
    """按 className 解析工作台班级 id（/api/workbench/classes）。

    返回 None 表示已经写好说明（没班 / 重名 / 没权限），不再往下走。
    解析成功时 args["id"] 被设为 stateId（字母数字混合），这是后端路径参数。
    """
    if args.get("id"):
        return args["id"]
    name = str(args.get("className") or "").strip()
    if not name:
        state["reply"] = "要操作工作台里的哪个班？例如：工作台的高一(3)班。"
        state["status"] = "DONE"
        return None

    cached = state.get("_wb_classes_cache")
    try:
        classes = cached if cached is not None else [
            c for c in _items(
                call_tool(get_tool("workbench.class_list"), {}, state.get("token", ""))
            ) if isinstance(c, dict)
        ]
        if cached is None:
            state["_wb_classes_cache"] = classes
    except ToolError as exc:
        _emit(state, "gather", ok=False, tool="workbench.class_list", message=exc.message)
        if exc.code in (401, 403):
            state["reply"] = f"我没有权限读取工作台班级列表（{exc.message}）。"
        else:
            state["reply"] = f"我没法读取你的工作台班级列表（{exc.message}）。"
        state["status"] = "DONE"
        return None

    if not classes:
        state["reply"] = "你工作台里还没有班级。先说「在工作台建一个班叫高一(3)班」就能建一个。"
        state["status"] = "DONE"
        return None

    exact = [c for c in classes if str(c.get("name") or "").strip() == name]
    hits = exact or [c for c in classes if name in str(c.get("name") or "") or str(c.get("name") or "") in name]
    if not hits:
        names = "、".join(f"《{c.get('name')}》" for c in classes[:8])
        state["reply"] = f"工作台里没找到和《{name}》对得上的班。你的工作台班级有：{names}。"
        state["status"] = "DONE"
        return None
    if len(hits) > 1:
        names = "、".join(f"《{c.get('name')}》" for c in hits[:8])
        state["reply"] = f"有 {len(hits)} 个工作台班级都和《{name}》有关：{names}。说全一点，我再查。"
        state["status"] = "DONE"
        return None

    matched = hits[0]
    args["id"] = matched.get("stateId")
    state["className"] = str(matched.get("name") or name)
    state["workbenchClassId"] = matched.get("stateId")
    _emit(
        state,
        "gather",
        ok=True,
        tool="workbench.class_list",
        classes=[str(c.get("name") or "") for c in classes],
        requested=name,
        matched=state["className"],
    )
    return matched.get("stateId")


def _resolve_workbench_student(state: AgentState, args: dict[str, Any]) -> Any | None:
    """按 studentName 在指定工作台班级里解析学生 id；用于 R3 移除学生。"""
    if args.get("studentId"):
        return args["studentId"]
    name = str(args.get("studentName") or "").strip()
    if not name:
        state["reply"] = "要移除哪位学生？说全姓名，我再让你确认。"
        state["status"] = "DONE"
        return None
    try:
        students = [
            s for s in _items(
                call_tool(
                    get_tool("workbench.student_list"),
                    {"id": args.get("id")},
                    state.get("token", ""),
                )
            ) if isinstance(s, dict)
        ]
    except ToolError as exc:
        _emit(state, "gather", ok=False, tool="workbench.student_list", message=exc.message)
        state["reply"] = f"我没法读取这个班的学生名单（{exc.message}），所以没有移除任何人。"
        state["status"] = "DONE"
        return None

    class_name = state.get("className") or args.get("className") or ""
    exact = [s for s in students if str(s.get("name") or "").strip() == name]
    hits = exact or [s for s in students if name in str(s.get("name") or "")]
    if not hits:
        state["reply"] = f"工作台班级《{class_name}》里没有找到叫《{name}》的学生。"
        state["status"] = "DONE"
        return None
    if len(hits) > 1:
        names = "、".join(f"《{s.get('name')}》" for s in hits[:8])
        state["reply"] = f"《{class_name}》里有 {len(hits)} 个学生都对得上《{name}》：{names}。请用学号或全名区分。"
        state["status"] = "DONE"
        return None

    matched = hits[0]
    state["studentName"] = str(matched.get("name") or name)
    return matched.get("stateId")


def _resolve_workbench_students(
    state: AgentState, args: dict[str, Any], refs: list[str]
) -> list[str] | None:
    """把值日学生（姓名 / 学号 / stateId）解析成学生 stateId。

    返回 None 表示已经写好说明（没这个学生 / 重名 / 没权限），不再往下走。
    """
    try:
        students = [
            s for s in _items(
                call_tool(
                    get_tool("workbench.student_list"),
                    {"id": args.get("id")},
                    state.get("token", ""),
                )
            ) if isinstance(s, dict)
        ]
    except ToolError as exc:
        _emit(state, "gather", ok=False, tool="workbench.student_list", message=exc.message)
        state["reply"] = f"我没法读取这个班的学生名单（{exc.message}），所以没有改值日。"
        state["status"] = "DONE"
        return None

    class_name = state.get("className") or args.get("className") or ""
    resolved: list[str] = []
    missing: list[str] = []
    for ref in refs:
        key = str(ref).strip()
        # 「张三同学」也要能对上「张三」；「甲同学」本身就是全名时先精确匹配。
        variants = [key]
        if key.endswith("同学") and len(key) > 2:
            variants.append(key[:-2])
        hits = [
            s for s in students
            if any(
                v in (
                    str(s.get("stateId") or ""),
                    str(s.get("id") or ""),
                    str(s.get("studentNo") or ""),
                    str(s.get("name") or ""),
                )
                for v in variants
            )
        ]
        if not hits:
            missing.append(key)
            continue
        if len(hits) > 1:
            # 同名 / 同号：如果命中的都是同一个人（不同字段都相等）就取第一条，否则要求区分。
            unique = {
                (str(s.get("stateId") or ""), str(s.get("name") or "")) for s in hits
            }
            if len(unique) > 1:
                names = "、".join(
                    f"{s.get('name')}（{s.get('studentNo') or s.get('stateId')}）" for s in hits[:8]
                )
                state["reply"] = (
                    f"《{class_name}》里有 {len(hits)} 个学生都对得上《{key}》：{names}。"
                    "请用学号或学生 id 区分。"
                )
                state["status"] = "DONE"
                return None
        sid = str(hits[0].get("stateId") or "").strip()
        if sid and sid not in resolved:
            resolved.append(sid)

    if missing:
        state["reply"] = (
            f"工作台班级《{class_name}》里没有找到：{'、'.join(missing)}。"
            "值日只在这个班里排，请先确认姓名或学号。"
        )
        state["status"] = "DONE"
        return None
    if not resolved:
        state["reply"] = "没有解析出任何值日学生，值日没有改动。"
        state["status"] = "DONE"
        return None
    return resolved


def _fetch_research_tasks(state: AgentState, course_id: Any = None) -> list[dict[str, Any]]:
    """读某课程组下的教研任务列表；同一轮规划里多个动作只查一次。"""
    key = f"_research_cache:{'' if course_id is None else course_id}"
    cached = state.get(key)
    if cached is not None:
        return cached
    args: dict[str, Any] = {}
    if course_id is not None:
        args["courseId"] = course_id
    data = call_tool(get_tool("research.list"), args, state.get("token", ""))
    items = [item for item in _items(data) if isinstance(item, dict)]
    state[key] = items
    return items


def _resolve_research_task_id(state: AgentState, args: dict[str, Any]) -> Any | None:
    """教研任务写操作（认领 / 提交 / 归档）：taskTitle → 真实任务 id；查不到就拦下，不猜。

    只按 title 精确匹配（再退到唯一包含匹配）。courseId 没有时，把该课程组下所有任务
    都列出来找；有多个课程组就反问课程名。
    """
    if args.get("id"):
        return args["id"]
    title = str(args.get("taskTitle") or "").strip()
    if not title:
        state["reply"] = "要操作哪个教研任务？把任务标题放在书名号里。例如：认领教研任务《集体备课》。"
        state["status"] = "DONE"
        return None
    course_id = args.get("courseId")
    try:
        if course_id is not None:
            tasks = _fetch_research_tasks(state, course_id)
        else:
            # 没点名课程组：把各课程组下的任务都扫一遍
            tasks: list[dict[str, Any]] = []
            for c in _items(call_tool(get_tool("course.list"), {}, state.get("token", "")) or []) or []:
                cid = (c or {}).get("id")
                if cid is None:
                    continue
                tasks.extend(_fetch_research_tasks(state, cid))
    except ToolError as exc:
        _emit(state, "gather", ok=False, tool="research.list", message=exc.message)
        state["reply"] = f"我没法读取教研任务列表（{exc.message}），所以没有继续。"
        state["status"] = "DONE"
        return None
    tasks = [t for t in tasks if isinstance(t, dict)]
    exact = [t for t in tasks if str(t.get("title") or "").strip() == title]
    hits = exact or [t for t in tasks if title in str(t.get("title") or "")]
    if not hits:
        names = "、".join(str(t.get("title") or f"任务{t.get('id')}") for t in tasks[:8])
        state["reply"] = f"没有找到叫《{title}》的教研任务。" + (f"现有任务：{names}。说全一点。" if names else "可以先创建，或者确认任务名是否正确。")
        state["status"] = "DONE"
        return None
    if len(hits) > 1:
        names = "、".join(f"《{t.get('title')}》" for t in hits[:8])
        state["reply"] = f"有 {len(hits)} 个教研任务都对得上《{title}》：{names}。请说全课程组名，我再查。"
        state["status"] = "DONE"
        return None
    matched = hits[0]
    state["taskTitle"] = str(matched.get("title") or title)
    # 任务 id 找到了，但课程组可能没点名：把 courseId 回填，后面调用和回读都要用
    # （research.list 不带 courseId 后端会 500，claim / submit / archive 也需要它做权限判断）
    if not args.get("courseId"):
        cid = matched.get("courseId") or (matched.get("course") or {}).get("id")
        if cid is not None:
            args["courseId"] = cid
    return matched.get("id")


def _fetch_exam_list(state: AgentState, course_id: Any = None) -> list[dict[str, Any]]:
    """读某课程的考试列表；同一轮规划里多个动作要解析同一门课，只查一次。"""
    key = f"_exams_cache:{'' if course_id is None else course_id}"
    cached = state.get(key)
    if cached is not None:
        return cached
    args: dict[str, Any] = {}
    if course_id is not None:
        args["courseId"] = course_id
    data = call_tool(get_tool("exam.list"), args, state.get("token", ""))
    items = [item for item in _items(data) if isinstance(item, dict)]
    state[key] = items
    return items


def _resolve_exam_question_ids(state: AgentState, args: dict[str, Any]) -> bool:
    """组卷前把「题库题目序号」对回真实题目 id；对不上就写好说明、拦下。

    路由里只记序号（「第 1、2、3 题 / 前 3 道」），不猜题：
    现在用 exam.questions 拉该课程当前题库（按 sortOrder），序号对不上或题目未发布就拦下。
    """
    numbers = [int(n) for n in args.get("questionIds") or []]
    try:
        questions = _items(
            call_tool(get_tool("exam.questions"), {"courseId": args.get("courseId")}, state.get("token", ""))
        )
    except ToolError as exc:
        _emit(state, "gather", ok=False, tool="exam.questions", message=exc.message)
        state["reply"] = f"我没法读取课程《{args.get('courseName')}》的题库（{exc.message}），组卷没继续。"
        state["status"] = "DONE"
        return False
    questions = [q for q in questions if isinstance(q, dict)]
    published = [q for q in questions if str(q.get("status") or "").upper() == "PUBLISHED"]
    # 接口不保证排序：按题目 id 排，序号就是 1 起的下标（和题库页的展示顺序一致）
    published.sort(key=lambda q: int(q.get("id") or 0))
    ids: list[int] = []
    missing: list[str] = []
    for number in numbers:
        if 1 <= number <= len(published):
            ids.append(int(published[number - 1].get("id")))
        else:
            missing.append(str(number))
    if missing:
        state["reply"] = (
            f"《{args.get('courseName')}》题库里已发布的题只有 {len(published)} 道，"
            f"第 {'、'.join(missing)} 题对不上，组卷没继续。"
            "可以说「组卷用第 1、2、3 题」这种在范围内的序号，或者先去题库把题发布。"
        )
        state["status"] = "DONE"
        return False
    args["questionIds"] = ids
    _emit(
        state, "gather", ok=True, tool="exam.questions",
        message=f"组卷 {len(ids)} 道（题库第 {'、'.join(str(n) for n in numbers)} 题）",
    )
    return True


def _fetch_question_list(state: AgentState, course_id: Any) -> list[dict[str, Any]]:
    """拉某门课题库里的题目；同一轮规划里多个动作只查一次。"""
    key = f"_questions_cache:{course_id}"
    cached = state.get(key)
    if cached is not None:
        return cached
    data = call_tool(
        get_tool("question.list"),
        {"courseId": course_id},
        state.get("token", ""),
    )
    items = [item for item in _items(data) if isinstance(item, dict)]
    state[key] = items
    return items


def _resolve_question_id(state: AgentState, args: dict[str, Any]) -> bool:
    """题库题目写操作（改 / 删）：questionNumber / questionTitle → 真实题目 id；对不上就拦下，不猜。

    序号和组卷一样按当前题库（按 id 升序）对回真实题目 id；名称只按 title 精确匹配，
    查不到或重名就列出来让用户说全，不猜。
    """
    if args.get("id") or args.get("questionId"):
        return True
    course_id = args.get("courseId")
    if course_id is None:
        state["reply"] = "要操作哪门课的题库？例如：《数据结构演示课》。"
        state["status"] = "DONE"
        return False
    try:
        items = _fetch_question_list(state, course_id)
    except ToolError as exc:
        _emit(state, "gather", ok=False, tool="question.list", message=exc.message)
        state["reply"] = f"我没法读取课程《{args.get('courseName')}》的题库（{exc.message}），所以没有继续。"
        state["status"] = "DONE"
        return False

    number = args.get("questionNumber")
    title = str(args.get("questionTitle") or "").strip()
    matched: list[dict[str, Any]] = []
    if number:
        # 序号 = 题库里按 id 升序排的第 N 道（和考试组卷的序号口径一致）
        ordered = sorted(items, key=lambda q: int(q.get("id") or 0))
        if 1 <= int(number) <= len(ordered):
            matched = [ordered[int(number) - 1]]
    elif title:
        matched = [q for q in items if str(q.get("title") or q.get("stem") or "").strip() == title]
    if not matched:
        names = "、".join(str(q.get("title") or q.get("stem") or f"题目{q.get('id')}") for q in items[:8])
        state["reply"] = (
            f"《{args.get('courseName')}》题库里没有「第 {number} 题」（当前共 {len(items)} 道）。"
            if number
            else f"《{args.get('courseName')}》题库里没有叫「{title}」的题。"
        )
        if names:
            state["reply"] += f" 现有题目：{names}。说全一点，或者用「第 N 题」。"
        state["status"] = "DONE"
        return False
    if len(matched) > 1:
        names = "、".join(str(q.get("title") or q.get("stem")) for q in matched)
        state["reply"] = f"有 {len(matched)} 道题都对得上：{names}。把题目名称说全一点，或者用「第 N 题」。"
        state["status"] = "DONE"
        return False

    q = matched[0]
    args["questionId"] = q.get("id")
    args["_question_resolved"] = dict(q)  # 存完整题目：update 是全量覆盖，要用旧值预填
    args["_question_resolved"]["title"] = str(q.get("title") or q.get("stem") or "")
    _emit(
        state,
        "gather",
        ok=True,
        tool="question.list",
        message=f"题库定位到第 {number} 题 → id={q.get('id')}" if number else f"题库定位到「{title}」→ id={q.get('id')}",
    )
    return True


def _resolve_class_student_ids(state: AgentState, args: dict[str, Any]) -> bool:
    """教学班加学生：studentNames / studentNumbers → 后端要的 studentIds。

    - studentNames（姓名列表）：用 student.list keyword 查 id，查不到就拦下；
    - studentNumbers（学号列表）：直接透传，后端按学号匹配。
    """
    if args.get("studentNumbers"):
        return True
    names = args.get("studentNames") or []
    if not names:
        state["reply"] = "要加哪些学生？说学生姓名（顿号隔开）或学号。"
        state["status"] = "DONE"
        return False
    missing: list[str] = []
    resolved: list[int] = []
    for name in names:
        try:
            data = call_tool(
                get_tool("student.list"),
                {"page": 1, "size": 20, "keyword": str(name)},
                state.get("token", ""),
            )
        except ToolError as exc:
            _emit(state, "gather", ok=False, tool="student.list", message=exc.message)
            state["reply"] = f"我没法读取你的学生名单（{exc.message}），所以没有继续。"
            state["status"] = "DONE"
            return False
        items = [it for it in _items(data) if isinstance(it, dict)]
        exact = [
            it for it in items
            if str(it.get("nickname") or it.get("username") or "").strip() == str(name).strip()
        ]
        if not exact:
            missing.append(str(name))
            continue
        ids = [int(it.get("id")) for it in exact]
        resolved.extend(ids)
        _emit(state, "gather", ok=True, tool="student.list", message=f"{name} → {len(ids)} 人")
    if missing:
        state["reply"] = (
            f"「{'、'.join(missing)}」在你名下的学生名单里查不到，加学生没继续。"
            "先把学生建好（工作台班级 / 行政班），或者把学号说全一点，我再加。"
        )
        state["status"] = "DONE"
        return False
    args["studentIds"] = resolved
    return True


def _resolve_class_student_id(state: AgentState, args: dict[str, Any]) -> bool:
    """教学班移除学生：studentName → studentId；对不上就拦下，不猜。"""
    name = str(args.get("studentName") or "").strip()
    if not name:
        state["reply"] = "要把哪个学生移出？说个学生姓名。"
        state["status"] = "DONE"
        return False
    try:
        data = call_tool(
            get_tool("student.list"),
            {"page": 1, "size": 20, "keyword": name},
            state.get("token", ""),
        )
    except ToolError as exc:
        _emit(state, "gather", ok=False, tool="student.list", message=exc.message)
        state["reply"] = f"我没法读取你的学生名单（{exc.message}），所以没有继续。"
        state["status"] = "DONE"
        return False
    items = [it for it in _items(data) if isinstance(it, dict)]
    exact = [it for it in items if str(it.get("nickname") or it.get("username") or "").strip() == name]
    if not exact:
        state["reply"] = f"「{name}」在你名下的学生名单里查不到，移除没继续。"
        state["status"] = "DONE"
        return False
    if len(exact) > 1:
        names = "、".join(str(it.get("nickname") or it.get("username") or "") for it in exact)
        state["reply"] = f"有 {len(exact)} 个学生都叫「{name}」：{names}。把全名说全一点，我再查。"
        state["status"] = "DONE"
        return False
    matched = exact[0]
    args["studentId"] = matched.get("id")
    _emit(state, "gather", ok=True, tool="student.list", message=f"{name} → id={matched.get('id')}")
    return True


def _resolve_activity(state: AgentState, args: dict[str, Any]) -> Any | None:
    """活动标题 → activityId；返回 None 表示已经写好说明、不再往下走。

    优先精确标题；没有标题但候选唯一时直接采用（事件里说明 matched），不猜重名。
    用 activity.list 拉当前账户可见的教研活动（教师默认看自己创建的 / 参与的）。
    """
    if args.get("id") or args.get("activityId"):
        return args.get("id") or args.get("activityId")

    title = str(args.get("activityTitle") or args.get("title") or "").strip()
    try:
        items = _items(call_tool(get_tool("activity.list"), {"page": 1, "size": 100}, state.get("token", "")))
        items = [i for i in items if isinstance(i, dict)]
    except ToolError as exc:
        _emit(state, "gather", ok=False, tool="activity.list", message=exc.message)
        state["reply"] = f"我没法读取你的教研活动列表（{exc.message}），所以没有继续。"
        state["status"] = "DONE"
        return None

    if not items:
        state["reply"] = "你名下还没有教研活动。先创建一个，或者确认活动是否属于你。"
        state["status"] = "DONE"
        return None

    if title:
        exact = [a for a in items if str(a.get("title") or "").strip() == title]
        hits = exact or [a for a in items if title in str(a.get("title") or "")]
    else:
        hits = items

    if not hits:
        names = "、".join(f"《{a.get('title') or '（无标题）'}》" for a in items[:8])
        state["reply"] = f"没找到标题为《{title}》的教研活动。你可见的活动有：{names}。说全一点，我再查。"
        state["status"] = "DONE"
        return None

    if len(hits) > 1:
        names = "、".join(f"《{a.get('title') or '（无标题）'}》" for a in hits[:8])
        state["reply"] = f"有 {len(hits)} 个教研活动都和《{title}》有关：{names}。把标题说全一点，我再查。"
        state["status"] = "DONE"
        return None

    matched = hits[0]
    actual_title = str(matched.get("title") or title)
    args["activityId"] = matched.get("id")
    args["activityTitle"] = actual_title
    state["activityTitle"] = actual_title
    _emit(
        state,
        "gather",
        ok=True,
        tool="activity.list",
        activities=[str(a.get("title") or "") for a in items],
        requested=title,
        matched=actual_title,
    )
    return matched.get("id")


def _resolve_exam(state: AgentState, args: dict[str, Any]) -> Any | None:
    """考试标题 → examId；返回 None 表示已经写好说明、不再往下走。

    优先精确标题；没有标题但候选唯一时直接采用（事件里说明 matched），不猜重名。
    """
    if args.get("id"):
        return args["id"]

    course_id = args.get("courseId")
    if args.get("courseName") and not course_id:
        course_id = _resolve_course(state, args)
        if course_id is None:
            return None
        args["courseId"] = course_id

    title = str(args.get("examTitle") or args.get("title") or "").strip()
    try:
        items = _fetch_exam_list(state, course_id)
    except ToolError as exc:
        _emit(state, "gather", ok=False, tool="exam.list", message=exc.message)
        state["reply"] = f"我没法读取你的考试列表（{exc.message}），所以没有继续。"
        state["status"] = "DONE"
        return None

    if not items:
        where = f"课程《{args.get('courseName')}》下" if course_id else "你名下"
        state["reply"] = f"{where}还没有考试，先发布一场考试再说。"
        state["status"] = "DONE"
        return None

    if title:
        exact = [e for e in items if str(e.get("title") or "").strip() == title]
        hits = exact or [
            e for e in items
            if title in str(e.get("title") or "") or str(e.get("title") or "") in title
        ]
    else:
        hits = items

    if not hits:
        names = "、".join(f"《{e.get('title') or '（无标题）'}》" for e in items[:8])
        state["reply"] = f"没找到标题为《{title}》的考试。你名下的考试有：{names}。说全一点，我再查。"
        state["status"] = "DONE"
        return None

    if len(hits) > 1:
        names = "、".join(f"《{e.get('title') or '（无标题）'}》" for e in hits[:8])
        if not title:
            state["reply"] = f"你有 {len(hits)} 场考试，要查哪一场？{names}。"
        else:
            state["reply"] = f"有 {len(hits)} 场考试都和《{title}》有关：{names}。把标题说全一点，我再查。"
        state["status"] = "DONE"
        return None

    matched = hits[0]
    actual_title = str(matched.get("title") or title)
    args["id"] = matched.get("id")
    state["examTitle"] = actual_title
    _emit(
        state,
        "gather",
        ok=True,
        tool="exam.list",
        exams=[str(e.get("title") or "") for e in items],
        requested=title,
        matched=actual_title,
    )
    return matched.get("id")


def _fetch_assignment_items(state: AgentState, course_id: Any = None) -> list[dict[str, Any]]:
    """读当前教师名下的作业（可按课程过滤）；同一轮规划只查一次。"""
    key = f"_assignments_cache:{'' if course_id is None else course_id}"
    cached = state.get(key)
    if cached is not None:
        return cached
    args: dict[str, Any] = {"page": 1, "size": 100}
    if course_id is not None:
        args["courseId"] = course_id
    data = call_tool(get_tool("assignment.list"), args, state.get("token", ""))
    items = [item for item in _items(data) if isinstance(item, dict)]
    state[key] = items
    return items


def _resolve_assignment(state: AgentState, args: dict[str, Any]) -> Any | None:
    """作业标题 → assignmentId；返回 None 表示已经写好说明、不再往下走。

    优先精确标题；没有标题但候选唯一时直接采用（并在事件里说明），不猜重名。
    """
    if args.get("assignmentId"):
        return args["assignmentId"]

    course_id = args.get("courseId")
    if args.get("courseName") and not course_id:
        course_id = _resolve_course(state, args)
        if course_id is None:
            return None
        args["courseId"] = course_id

    title = str(args.get("assignmentTitle") or "").strip()
    try:
        items = _fetch_assignment_items(state, course_id)
    except ToolError as exc:
        _emit(state, "gather", ok=False, tool="assignment.list", message=exc.message)
        state["reply"] = f"我没法读取你的作业列表（{exc.message}），所以没有继续。"
        state["status"] = "DONE"
        return None

    if not items:
        where = f"课程《{args.get('courseName')}》下" if course_id else "你名下"
        state["reply"] = f"{where}还没有作业，先布置一份再说。"
        state["status"] = "DONE"
        return None

    if title:
        exact = [a for a in items if str(a.get("title") or "").strip() == title]
        hits = exact or [
            a for a in items
            if title in str(a.get("title") or "") or str(a.get("title") or "") in title
        ]
    else:
        hits = items

    if not hits:
        names = "、".join(f"《{a.get('title') or '（无标题）'}》" for a in items[:8])
        state["reply"] = f"没找到标题为《{title}》的作业。你名下的作业有：{names}。说全一点，我再查。"
        state["status"] = "DONE"
        return None

    if len(hits) > 1:
        names = "、".join(f"《{a.get('title') or '（无标题）'}》" for a in hits[:8])
        if not title:
            state["reply"] = f"你有 {len(hits)} 份作业，要处理哪一份？{names}。"
        else:
            state["reply"] = f"有 {len(hits)} 份作业都和《{title}》有关：{names}。把标题说全一点，我再查。"
        state["status"] = "DONE"
        return None

    matched = hits[0]
    actual_title = str(matched.get("title") or title)
    args["assignmentId"] = matched.get("id")
    if not args.get("courseId") and matched.get("courseId"):
        args["courseId"] = matched.get("courseId")
    # 「谁还没交」要对照名单：没点名班级时，用作业自己的发布班级
    if not state.get("classId") and matched.get("classroomId"):
        state["classId"] = matched.get("classroomId")
    state["assignmentTitle"] = actual_title
    _emit(
        state,
        "gather",
        ok=True,
        tool="assignment.list",
        assignments=[str(a.get("title") or "") for a in items],
        requested=title,
        matched=actual_title,
    )
    return matched.get("id")


def _fetch_submissions(state: AgentState, assignment_id: Any) -> list[dict[str, Any]]:
    """读某份作业的全部提交（后端只按 assignmentId + 分页，过滤在 agent 侧做）。"""
    data = call_tool(
        get_tool("assignment.submissions"),
        {"assignmentId": assignment_id, "page": 1, "size": 100},
        state.get("token", ""),
    )
    return [item for item in _items(data) if isinstance(item, dict)]


def _submission_totals(
    state: AgentState, assignment_id: Any
) -> tuple[int, int] | None:
    """作业的（应交人数，已交人数）。读不到就返回 None，绝不瞎报。"""
    try:
        submissions = _fetch_submissions(state, assignment_id)
    except ToolError:
        return None
    submitted = [
        s
        for s in submissions
        if isinstance(s, dict)
        and str(s.get("status") or "").upper() not in ("", "NOT_SUBMITTED", "DRAFT")
    ]
    return len(submissions), len(submitted)


def _submission_ts(item: dict[str, Any]) -> str:
    return str(item.get("submittedAt") or item.get("submitTime") or "")


def _resolve_submission(state: AgentState, args: dict[str, Any]) -> Any | None:
    """学生姓名 → 最近一次 submissionId；用于人工批改。"""
    if args.get("submissionId"):
        return args["submissionId"]
    assignment_id = args.get("assignmentId")
    if not assignment_id:
        return None  # 前面已经说明"找不到作业"

    name = str(args.get("studentName") or "").strip()
    if not name:
        state["reply"] = "要给哪位学生打分？说全姓名，例如：批改《实验一》里张三的提交，给 88 分。"
        state["status"] = "DONE"
        return None

    try:
        submissions = _fetch_submissions(state, assignment_id)
    except ToolError as exc:
        _emit(state, "gather", ok=False, tool="assignment.submissions", message=exc.message)
        state["reply"] = f"我没法读取这份作业的提交记录（{exc.message}），所以没有打分。"
        state["status"] = "DONE"
        return None

    hits = [
        s for s in submissions
        if str(s.get("studentName") or "").strip() == name
        or (name and name in str(s.get("studentName") or ""))
    ]
    title = state.get("assignmentTitle") or args.get("assignmentTitle") or "这份作业"
    if not hits:
        submitters = sorted({str(s.get("studentName") or "") for s in submissions if s.get("studentName")})
        if submitters:
            listed = "、".join(submitters[:10])
            state["reply"] = f"作业《{title}》里没有《{name}》的提交。已提交的学生：{listed}。"
        else:
            state["reply"] = f"作业《{title}》还没有任何提交，没人可批改。"
        state["status"] = "DONE"
        return None

    matched = max(hits, key=_submission_ts)
    args["submissionId"] = matched.get("id")
    args["studentName"] = str(matched.get("studentName") or name)
    state["studentName"] = args["studentName"]
    _emit(
        state,
        "gather",
        ok=True,
        tool="assignment.submissions",
        submitters=[str(s.get("studentName") or "") for s in submissions[:20]],
        requested=name,
        matched=args["studentName"],
        submissions=len(hits),
    )
    return matched.get("id")


def _class_roster(state: AgentState) -> list[tuple[str, str]]:
    """教学班名单 (studentId, name)；用于算"谁还没交"。没有班级上下文就返回空。"""
    class_id = state.get("classId")
    if not class_id:
        return []
    try:
        data = call_tool(
            get_tool("class.students"),
            {"classId": class_id, "page": 1, "size": 200},
            state.get("token", ""),
        )
    except ToolError as exc:
        _emit(state, "gather", ok=False, tool="class.students", message=exc.message)
        return []
    roster: list[tuple[str, str]] = []
    for item in _items(data):
        if not isinstance(item, dict) or not item.get("id"):
            continue
        name = str(item.get("nickname") or item.get("name") or item.get("username") or "")
        roster.append((str(item.get("id")), name))
    return roster


def _fmt_num(value: Any) -> str:
    """80.0 → 80，82.5 → 82.5。只用于回复文案。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    return str(int(number)) if number == int(number) else f"{number:.1f}"


def _reply_workbench_overview(state: AgentState, action: dict[str, Any], data: Any) -> str:
    """工作台班级全景的回复：有数据才说，没数据就直说没录。"""
    info = data if isinstance(data, dict) else {}
    cls = info.get("class") if isinstance(info.get("class"), dict) else {}
    name = cls.get("name") or state.get("className") or action.get("args", {}).get("className", "这个班")
    count = cls.get("studentCount")

    head = f"工作台班级《{name}》"
    if isinstance(count, int):
        head += f"（{count} 人）"
    head += "："

    sections: list[str] = []

    timetable = [t for t in (info.get("timetable") or []) if isinstance(t, dict)]
    if timetable:
        by_day: dict[str, list[str]] = {}
        for slot in timetable:
            day = str(slot.get("dayLabel") or "")
            by_day.setdefault(day, []).append(
                " ".join(
                    str(x)
                    for x in (slot.get("period"), slot.get("start"), slot.get("kind"), slot.get("room"))
                    if x
                )
            )
        parts = [f"{day} " + "、".join(items[:6]) for day, items in list(by_day.items())[:5]]
        sections.append(f"· 课表（{len(timetable)} 节）：" + "；".join(parts))

    duty = [d for d in (info.get("duty") or []) if isinstance(d, dict)]
    if duty:
        parts = [
            f"{d.get('dayLabel')} " + "、".join(str(x) for x in (d.get("students") or []))
            for d in duty[:5]
        ]
        sections.append("· 值日：" + "；".join(parts))

    seats = [s for s in (info.get("seats") or []) if isinstance(s, dict)]
    if seats:
        seated = [s for s in seats if s.get("seat")]
        free = [s for s in seats if not s.get("seat")]
        text = f"· 座位：已排 {len(seated)} 人"
        if free:
            text += "，还没排：" + "、".join(str(s.get("student")) for s in free[:8])
        sections.append(text)

    exams = [e for e in (info.get("exams") or []) if isinstance(e, dict)]
    if exams:
        last = exams[-1]
        text = f"· 成绩：{len(exams)} 次考试"
        if last.get("avgRate") is not None:
            text += (
                f"，最近《{last.get('name')}》平均 {_fmt_num(last.get('avgRate'))}%"
                f"（{last.get('count')} 人有分，满分 {_fmt_num(last.get('full'))}）"
            )
        else:
            text += f"，最近《{last.get('name')}》还没有录分"
        sections.append(text)

    homework = [h for h in (info.get("homework") or []) if isinstance(h, dict)]
    if homework:
        last = homework[-1]
        sections.append(
            f"· 作业：{len(homework)} 次，最近《{last.get('title')}》"
            f"已完成 {last.get('done', 0)}/{last.get('total', 0)}"
            + (f"，缺交 {last.get('miss')} 人" if last.get("miss") else "")
        )

    archive = info.get("archive") if isinstance(info.get("archive"), dict) else {}
    record_total = archive.get("recordTotal") if isinstance(archive, dict) else None
    if isinstance(record_total, int) and record_total > 0:
        sections.append(f"· 档案：成长记录 {record_total} 条")

    if not sections:
        return f"{head}工作台里还没有课表、值日、座位、成绩、作业、档案数据。"
    return head + "\n" + "\n".join(sections)


_AGENT_NAME_CACHE: dict[str, str] = {}


def _agent_display_name(agent_id: str) -> str:
    """子 Agent 的中文名（配置里的 name）；读不到就退回 id，绝不编造。"""
    if not agent_id:
        return ""
    if agent_id in _AGENT_NAME_CACHE:
        return _AGENT_NAME_CACHE[agent_id]
    name = agent_id
    try:
        from app.guard.tool_policy import load_agent_config

        name = str(load_agent_config(agent_id).get("name") or agent_id)
    except Exception:  # noqa: BLE001 - 显示名失败不影响执行
        name = agent_id
    _AGENT_NAME_CACHE[agent_id] = name
    return name


def _impact_of(action: dict[str, Any]) -> str | None:
    """动作已准备的只读前置数据里算好的"影响面"小字；没算就返回 None。"""
    impact = (action.get("args") or {}).get("_impact")
    return str(impact) if impact else None


def confirm_node(state: AgentState) -> AgentState:
    """一张确认卡可以挂多个动作：用户点一次"确认"，整批按顺序执行。"""
    actions = state.get("actions") or [state.get("action") or {}]
    plan = state.get("plan") or []
    rank = {"R0": 0, "R1": 1, "R2": 2, "R3": 3}
    risk = max((a.get("risk", "R2") for a in actions), key=lambda r: rank.get(r, 2))
    confirm_id = store.save_pending(
        session_id=state["session_id"],
        user_id=state["user_id"],
        actions=actions,
        plan=plan,
        run_id=state.get("run_id", ""),
        attachments=state.get("attachments") or [],
        bot_model=str(state.get("bot_model") or ""),
    )
    r3_first = risk == "R3"

    def _card_entry(a: dict[str, Any]) -> dict[str, Any]:
        entry = {
            "tool": a["tool"],
            "args": _public_args(a.get("args") or {}),
            "risk": a.get("risk", "R2"),
            "riskLabel": RISK_LABEL.get(a.get("risk", "R2"), a.get("risk")),
            "title": get_tool(a["tool"]).description,
            "agent": get_tool(a["tool"]).agent,
            "agentName": _agent_display_name(get_tool(a["tool"]).agent),
        }
        impact = _impact_of(a)
        if impact:
            entry["impact"] = impact
        return entry

    first = actions[0]
    action_entry = {**first, "args": _public_args(first.get("args") or {})}
    impact = _impact_of(first)
    if impact:
        action_entry["impact"] = impact

    _emit(
        state,
        "interrupt",
        confirmId=confirm_id,
        action=action_entry,
        actions=[_card_entry(a) for a in actions],
        count=len(actions),
        style=confirm_style(risk),
        risk=risk,
        riskLabel=RISK_LABEL.get(risk, risk),
        stage="FIRST" if r3_first else None,
        require_name=r3_first,
    )
    state["status"] = "WAITING_CONFIRM"
    _emit(state, "done", status="WAITING_CONFIRM", runId=state.get("run_id"))
    return state


def _hydrate_from_pending(state: AgentState, pending: dict[str, Any]) -> None:
    state["actions"] = pending["actions"]
    state["action"] = pending["actions"][0]
    state["plan"] = pending.get("plan") or []
    # P7：确认轮的任务记录 / 执行进度仍归属发起确认的那次运行
    if pending.get("run_id"):
        state["progress_run_id"] = pending["run_id"]
    # 供 _compose_reply 使用的上下文（确认轮里路由信息已经丢了，从动作里取回）
    for act in pending["actions"]:
        args = act.get("args") or {}
        if args.get("courseName"):
            state["courseName"] = args["courseName"]
        if act["tool"] == "chapter.create":
            state["chapterTitle"] = args.get("title") or args.get("chapterTitle", "")
        if act["tool"] == "courseware.create":
            state["coursewareTitle"] = args.get("title", "")


def _task_run_id(state: AgentState) -> str:
    """任务记录归属的运行：断点续跑时沿用原 run，确认轮沿用发起确认的 run。"""
    return str(state.get("progress_run_id") or state.get("run_id") or "")


def _sub_agent_runner(state: AgentState) -> Callable[[Any], Any]:
    """给 DAG / 扇出用的子 Agent 执行器：每个节点都构造 TaskBrief 走统一网关。"""
    from app.graph.sub_agent import run_sub_agent

    def runner(brief: Any) -> Any:
        return run_sub_agent(
            brief,
            token=state.get("token", ""),
            on_event=lambda e: _emit(state, **e),
        )

    return runner


def _task_id(state: AgentState, prefix: str) -> str:
    run_id = _task_run_id(state)
    return f"{prefix}:{run_id}" if run_id else prefix


def _run_read_batch(state: AgentState, actions: list[dict[str, Any]]) -> None:
    """多个只读动作交给子 Agent 并发执行：总耗时接近最慢那一个，而不是相加。"""
    from app.graph.contracts import TaskBrief
    from app.graph.sub_agent import dispatch as dispatch_sub_agents

    briefs = []
    for index, act in enumerate(actions, start=1):
        spec = get_tool(act["tool"])
        briefs.append(
            TaskBrief(
                task_id=_task_id(state, f"t{index}"),
                agent_id=spec.agent or "course-builder",
                goal=spec.description,
                inputs={"tool": act["tool"], **(act.get("args") or {})},
                risk_ceiling="R0",
                needs_confirmation=False,
                run_id=_task_run_id(state),
                session_id=state.get("session_id", ""),
            )
        )
    raw = dispatch_sub_agents(briefs, token=state.get("token", ""), on_event=lambda e: _emit(state, **e))

    total = len(actions)
    results: list[dict[str, Any]] = []
    for act, item in zip(actions, raw):
        data = (item.data or {}).get("result") if item.data else None
        results.append(
            {
                "tool": act["tool"],
                "args": act.get("args") or {},
                "data": data,
                "status": item.status,
                "verified": None,
            }
        )
        if item.status == "FAILED":
            state["status"] = "PARTIAL"
            state["error"] = {"message": item.summary, "retryable": False}
    state["results"] = results
    state["progress"] = len(results)
    if not state.get("error"):
        _save_progress(state, actions, results, total, total, "DONE")
    if results:
        state["result"] = results[-1]["data"]


def _option_lines(raw: Any) -> list[str]:
    """把题库里的 options 统一成可读行。

    历史数据里有两种存法：每行一个选项，或一个 JSON 数组字符串（如 '["栈","队列"]'）。
    两种都要能读，且都补上 A/B/C/D 前缀，学生才能对着答题。
    """
    if isinstance(raw, list):
        items = [str(item) for item in raw]
    else:
        text = str(raw or "").strip()
        if not text:
            return []
        items = []
        if text.startswith("["):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, list):
                    items = [str(item) for item in parsed]
            except ValueError:
                items = []
        if not items:
            items = [part.strip() for part in re.split(r"\r?\n|\|", text) if part.strip()]
    lines: list[str] = []
    for index, item in enumerate(items):
        if re.match(r"^[A-Za-z][.、)）:]\s*", item):
            lines.append(item)
        else:
            lines.append(f"{chr(65 + index)}. {item}")
    return lines


def _items(data: Any) -> list[Any]:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        # Spring 的 Page 序列化后是 content / totalElements（论坛、通知等分页接口）
        for key in ("list", "records", "items", "rows", "content"):
            if isinstance(data.get(key), list):
                return data[key]
        if data.get("id") or data.get("courseName") or data.get("title"):
            return [data]
    return []


def _run_fanout(state: AgentState) -> None:
    """动态扇出：先读课程列表，再按课程数长出节点（最多 8 门）。"""
    from app.graph.dag import DagNode, run_dag

    fanout = state.get("fanout") or {}
    parts = fanout.get("parts") or []
    if not parts:
        state["reply"] = "这句话我没拆出要读什么。"
        state["status"] = "DONE"
        return

    labels: dict[str, tuple[str, str]] = {}

    def expand(courses: Any) -> list[Any]:
        items = _items(courses)
        if len(items) > 8:
            state["fanout_skipped"] = len(items) - 8
            items = items[:8]
        nodes: list[Any] = []
        for index, course in enumerate(items, start=1):
            if not isinstance(course, dict):
                continue
            course_id = course.get("id")
            name = str(course.get("courseName") or course.get("name") or f"课程{index}")
            for part_index, part in enumerate(parts, start=1):
                node_id = f"c{index}p{part_index}"
                labels[node_id] = (name, part["label"])
                nodes.append(
                    DagNode(
                        id=node_id,
                        goal=f"{name} · {part['label']}",
                        tool=part["tool"],
                        args={"courseId": course_id},
                        deps=["seed"],
                    )
                )
        if nodes:
            nodes.append(DagNode(id="sum", goal="汇总每门课的结果", kind="compose", deps=[n.id for n in nodes]))
        return nodes

    seed = DagNode(id="seed", goal="读取课程列表", tool="course.list", args={}, expand=expand)
    outcome = run_dag(
        [seed],
        state.get("token", ""),
        on_event=lambda e: _emit(state, **e),
        max_parallel=3,
        runner=_sub_agent_runner(state),
        run_id=_task_run_id(state),
        session_id=state.get("session_id", ""),
    )

    state["dag_artifacts"] = outcome.artifacts
    state["dag_blocked"] = outcome.blocked
    state["fanout_labels"] = labels
    state["results"] = [
        {
            "tool": (r.get("tool") or "compose"),
            "args": {},
            "data": r.get("data"),
            "status": "DONE" if r.get("ok") else "FAILED",
            "verified": None,
        }
        for r in outcome.results
    ]
    state["reply"] = _compose_fanout_reply(state, outcome, labels)
    state["status"] = "DONE" if outcome.ok else "PARTIAL"
    if outcome.blocked:
        state["error"] = {
            "message": "；".join(f"{k}：{v}" for k, v in outcome.blocked.items()),
            "retryable": False,
        }


def _compose_fanout_reply(state: AgentState, outcome: Any, labels: dict[str, tuple[str, str]]) -> str:
    read_nodes = [nid for nid in labels if nid in outcome.artifacts]
    if not read_nodes:
        return "课程列表里没有可读的课程，所以这张图没展开。"

    order: list[str] = []
    per: dict[str, dict[str, int]] = {}
    for node_id in labels:
        name, label = labels[node_id]
        if name not in per:
            per[name] = {}
            order.append(name)
        art = outcome.artifacts.get(node_id)
        if art is None:
            continue
        count = len(_items(art.get("data")))
        per[name][label] = per[name].get(label, 0) + count

    lines = [f"一共 {len(order)} 门课，按课程数展开成 {len(read_nodes)} 个读取节点，{outcome.elapsed_ms} ms 跑完："]
    for name in order:
        detail = " · ".join(f"{label} {count} 个" for label, count in per[name].items())
        lines.append(f"· {name}：{detail}")

    totals: dict[str, int] = {}
    for counts in per.values():
        for label, count in counts.items():
            totals[label] = totals.get(label, 0) + count
    if totals:
        lines.append("合计：" + " · ".join(f"{label} {count} 个" for label, count in totals.items()) + "。")

    if state.get("fanout_skipped"):
        lines.append(f"（课程太多，只展开了前 8 门，还有 {state['fanout_skipped']} 门没读。）")

    if outcome.blocked:
        lines.append("")
        lines.append("有节点没跑完，下游已经停住（不会带着半份数据继续）：")
        for node_id, reason in outcome.blocked.items():
            name, label = labels.get(node_id, (node_id, ""))
            if node_id == "sum":
                name, label = "汇总", ""
            elif node_id == "seed":
                name, label = "课程列表", ""
            head = f"{name} {label}".strip()
            lines.append(f"· {head}：{reason}")
    return "\n".join(lines)


def _run_read_dag(state: AgentState) -> None:
    """按任务图执行（只读）：并发的并发，依赖没满足的等着，上游失败就阻断下游。"""
    from app.graph.dag import DagNode, run_dag

    raw = state.get("dag") or []
    nodes = [
        DagNode(
            id=n["id"],
            goal=n["goal"],
            kind=n.get("kind") or "tool",
            tool=n.get("tool"),
            args=n.get("args") or {},
            deps=n.get("deps") or [],
            risk=n.get("risk") or "R0",
        )
        for n in raw
    ]
    outcome = run_dag(
        nodes,
        state.get("token", ""),
        on_event=lambda e: _emit(state, **e),
        max_parallel=3,
        runner=_sub_agent_runner(state),
        run_id=_task_run_id(state),
        session_id=state.get("session_id", ""),
    )

    state["dag_artifacts"] = outcome.artifacts
    state["dag_blocked"] = outcome.blocked
    state["results"] = [
        {
            "tool": (r.get("tool") or "compose"),
            "args": {},
            "data": r.get("data"),
            "status": "DONE" if r.get("ok") else "FAILED",
            "verified": None,
        }
        for r in outcome.results
    ]
    state["reply"] = _compose_dag_reply(state, nodes, outcome)
    state["status"] = "DONE" if outcome.ok else "PARTIAL"
    if outcome.blocked:
        state["error"] = {
            "message": "；".join(f"{k}：{v}" for k, v in outcome.blocked.items()),
            "retryable": False,
        }


def _compose_dag_reply(state: AgentState, nodes: list[Any], outcome: Any) -> str:
    reads = [n for n in nodes if getattr(n, "kind", "tool") == "tool"]
    fan_out = all(not getattr(n, "deps", []) for n in reads)
    how = "并行" if fan_out else "按依赖顺序"
    lines = [f"这次{how}取了 {len(reads)} 件事，{outcome.elapsed_ms} ms 拿到结果："]
    for node in reads:
        art = outcome.artifacts.get(node.id)
        if not art:
            lines.append(f"· {node.goal}：没拿到（{outcome.blocked.get(node.id, '未知原因')}）")
            continue
        data = art.get("data")
        if node.tool == "course.detail":
            info = data if isinstance(data, dict) else {}
            name = info.get("courseName") or state.get("courseName") or ""
            extra = " · ".join(
                str(info.get(k)) for k in ("semester", "courseCategory", "teachingDepartment") if info.get(k)
            )
            lines.append(f"· 课程：{name}" + (f"（{extra}）" if extra else ""))
        elif node.tool == "chapter.list":
            items = data if isinstance(data, list) else (data or {}).get("list") or []
            titles = [str(i.get("title") or i.get("name") or "") for i in items if isinstance(i, dict)]
            lines.append(f"· 章节 {len(items)} 个：" + ("、".join(t for t in titles if t) or "（空）"))
        elif node.tool == "courseware.list":
            items = data if isinstance(data, list) else (data or {}).get("list") or []
            titles = [str(i.get("title") or i.get("fileName") or "") for i in items if isinstance(i, dict)]
            lines.append(f"· 课件 {len(items)} 个：" + ("、".join(t for t in titles if t) or "（空）"))
        else:
            lines.append(f"· {node.goal}：{art.get('summary')}")

    if outcome.blocked:
        lines.append("")
        lines.append("有节点没跑完，下游已经停住（不会带着半份数据继续）：")
        for node in nodes:
            if node.id in outcome.blocked:
                lines.append(f"· {node.id} {node.goal}：{outcome.blocked[node.id]}")
    return "\n".join(lines)


def _record_action_failure(
    state: AgentState,
    action: dict[str, Any],
    index: int,
    message: str,
) -> None:
    """动作在进入子 Agent 之前就失败（例如班级解析不到）也要有任务记录。

    这类失败没有工具调用结果，但用户需要知道"第几步、为什么停"，所以记一条 FAILED。
    """
    run_id = _task_run_id(state)
    if not run_id:
        return
    try:
        spec = get_tool(action["tool"])
    except ToolError:
        return
    from app.usage.tokens import METHOD, estimate_payload

    prompt_tokens = estimate_payload(
        {"goal": spec.description, "args": _public_args(action.get("args") or {})}
    )
    completion_tokens = estimate_payload(message)
    total = prompt_tokens + completion_tokens
    task_id = f"fail:{run_id}:{index}"
    store.record_sub_agent_task(
        task_id=task_id,
        run_id=run_id,
        session_id=state.get("session_id", ""),
        agent_id=spec.agent or "main-agent",
        tool=spec.name,
        goal=spec.description,
        status="FAILED",
        risk=spec.risk,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total,
        method=METHOD,
        ms=0,
        error=message,
    )
    _emit(
        state,
        "sub_task",
        taskId=task_id,
        agentId=spec.agent or "main-agent",
        tool=spec.name,
        status="FAILED",
        risk=spec.risk,
        tokens=total,
        ms=0,
        method=METHOD,
    )


def _execute_write_action(
    state: AgentState,
    action: dict[str, Any],
    spec: Any,
    args: dict[str, Any],
    index: int,
    total: int,
) -> Any:
    """确认后的写动作也走子 Agent（P7-A）：TaskBrief(confirmed=True) → TaskResult。

    主图保留"顺序执行 + 回读校验"；子 Agent 负责权限、预算、任务记录。
    过程事件仍由主图统一发（避免 tool_start 重复）。
    """
    from app.graph.contracts import TaskBrief
    from app.graph.sub_agent import run_sub_agent

    # 外循环是 agent 自己的本地状态机，不走 HTTP / 子 Agent 闸门。
    # 权限仍由外层确认卡 + owner_id 校验把关（见 app/outer_loop.py）。
    tool_name = str(spec.name or "")
    if tool_name.startswith("outer."):
        from app import outer_loop

        return outer_loop.execute(tool_name, args, state)
    if tool_name == "bot.delegate":
        from app import bot_handoff

        return bot_handoff.execute(tool_name, args, state)
    if tool_name == "bot.relay":
        from app import bot_handoff

        return bot_handoff.relay_execute(args, state)

    brief = TaskBrief(
        task_id=_task_id(state, f"w{index}"),
        agent_id=spec.agent or "course-builder",
        goal=spec.description,
        inputs={"tool": spec.name, **args},
        risk_ceiling=spec.risk,
        needs_confirmation=True,
        confirmed=True,
        run_id=_task_run_id(state),
        session_id=state.get("session_id", ""),
    )
    result = run_sub_agent(brief, token=state.get("token", ""), on_event=None)
    if result.status in ("FAILED", "NEEDS_CONFIRM", "TIMEOUT"):
        error = (result.errors or [{}])[0]
        raise ToolError(
            result.summary or f"{spec.name} 执行失败",
            code=int(error.get("code") or 500),
            retryable=bool(error.get("retryable")),
        )
    return (result.data or {}).get("result")


def execute_node(state: AgentState) -> AgentState:
    if state.get("mode") == "confirm":
        stage = state.get("confirm_stage")
        pending = store.claim_pending(
            state.get("confirm_id", ""),
            state.get("session_id", ""),
            state.get("user_id", ""),
            confirm_name=state.get("confirm_name"),
            stage=stage,
        )
        if pending is None:
            state["status"] = "FAILED"
            state["error"] = {"message": "这条确认已失效或不属于当前会话，请重新发起"}
            state["reply"] = "这条确认已经失效了，我重新发起一次吧。"
            return state
        if not state.get("approved", False):
            store.cancel_pending(state.get("confirm_id", ""), state.get("session_id", ""), state.get("user_id", ""))
            state["status"] = "CANCELLED"
            state["reply"] = "已取消，没有做任何改动。"
            _emit(state, "cancelled")
            return state

        # R3 第一次：把待办推进到 SECOND，重新出一张"请输入名称"的卡，不执行
        if pending.get("risk") == "R3" and pending.get("stage") == "FIRST":
            _hydrate_from_pending(state, pending)
            _record_audit(
                state,
                pending["actions"],
                ok=False,
                note="R3 第一次确认通过，等待第二次输入名称",
            )
            _emit(
                state,
                "interrupt",
                confirmId=pending["confirm_id"],
                action={**pending["actions"][0], "args": _public_args(pending["actions"][0].get("args") or {})},
                stage="SECOND",
                risk="R3",
                riskLabel=RISK_LABEL.get("R3"),
                message="请输入要操作的对象名称以完成第二次确认。",
            )
            state["status"] = "WAITING_CONFIRM"
            _emit(state, "done", status="WAITING_CONFIRM", runId=state.get("run_id"))
            return state

        if pending.get("stage") == "SECOND":
            input_name = str(state.get("confirm_name") or "").strip()
            expected = _public_name_for_pending(pending)
            if expected and input_name not in (expected, str(expected)):
                store.cancel_pending(state.get("confirm_id", ""), state.get("session_id", ""), state.get("user_id", ""))
                state["status"] = "CANCELLED"
                state["reply"] = f"你输入的名称「{input_name}」和目标名称「{expected}」对不上，没有执行。请重新发起。"
                _emit(state, "cancelled")
                return state
            _record_audit(
                state,
                pending["actions"],
                ok=False,
                note=f"R3 第二次确认：输入名称={input_name}，匹配「{expected}」",
                confirmed_by="user",
            )

        _hydrate_from_pending(state, pending)

    if state.get("fanout"):
        _run_fanout(state)
        return state

    if state.get("dag"):
        _run_read_dag(state)
        return state

    actions = state.get("actions") or [state.get("action") or {}]
    total = len(actions)
    results: list[dict[str, Any]] = []

    # 断点恢复：从上次成功的下一步继续，不重复执行已完成的写动作
    start_index = 0
    if state.get("mode") == "resume":
        start_index = int(state.get("resume_from") or 0)
        results = [item for item in (state.get("results") or []) if isinstance(item, dict)]
        state["resumed"] = True

    # 只读批：并发派发给子 Agent（写操作必须按顺序，前一步的 ID 是后一步的输入）
    if total > 1 and all(a.get("risk") == "R0" for a in actions):
        _run_read_batch(state, actions)
        return state

    for index, action in enumerate(actions, start=1):
        if index <= start_index:
            continue
        spec = get_tool(action["tool"])
        args = dict(action.get("args") or {})
        _record_audit(state, [action], ok=False, note="恢复执行" if state.get("resumed") else "开始执行")

        # 依赖上一步开始的考试答卷：attemptId / answers 由 student.exam_start 的返回值填进来
        if args.pop("_defer_attempt", False):
            attempt_id = state.get("_attemptId")
            if not attempt_id:
                message = "上一步考试没有开始成功，答卷没有提交"
                state["status"] = "FAILED"
                state["failedStep"] = index
                state["error"] = {"message": message}
                _record_action_failure(state, action, index, message)
                _save_progress(state, actions, results, len(results), total, "FAILED")
                break
            answers, problem = _build_exam_answers(
                str(args.pop("answerText", "") or ""),
                state.get("_examQuestions") or [],
            )
            if problem:
                state["status"] = "FAILED"
                state["failedStep"] = index
                state["error"] = {"message": problem}
                state["reply"] = problem
                _record_action_failure(state, action, index, problem)
                _save_progress(state, actions, results, len(results), total, "FAILED")
                break
            args["attemptId"] = attempt_id
            args["answers"] = answers

        # 依赖上一步解析名单文件：studentNumbers 由上一步的返回值填进来
        if args.pop("_defer_roster", False):
            previous = results[-1] if results else None
            parsed = previous.get("data") if previous and previous.get("tool") == "class.parse_roster" else None
            students = parsed.get("students") if isinstance(parsed, dict) else None
            numbers = [
                str(item.get("studentNumber")).strip()
                for item in (students or [])
                if isinstance(item, dict) and str(item.get("studentNumber") or "").strip()
            ]
            if not numbers:
                message = "名单文件没有解析出可用的学号，学生没有加进班级"
                state["status"] = "FAILED"
                state["failedStep"] = index
                state["error"] = {"message": message}
                _record_action_failure(state, action, index, message)
                _save_progress(state, actions, results, len(results), total, "FAILED")
                break
            args["studentNumbers"] = numbers

        # 依赖上一步上传结果：fileUrl 由上一步的返回值填进来
        if args.pop("_defer_file", False):
            previous = results[-1] if results else None
            if not previous or previous.get("tool") != "courseware.upload" or not previous.get("data"):
                state["status"] = "FAILED"
                state["failedStep"] = index
                state["error"] = {"message": f"第 {index} 步没有拿到上一步的文件地址，课件记录没有创建"}
                _record_action_failure(state, action, index, state["error"]["message"])
                _save_progress(state, actions, results, len(results), total, "FAILED")
                _compensate(state, results, index)
                _save_progress(state, actions, results, len(results), total, "COMPENSATED")
                _attach_compensation(state, index)
                break
            args["fileUrl"] = str(previous["data"])

        # 依赖前一步的动作：课程是这一批刚建的，执行到这里再解析 courseId
        if args.pop("_defer_course", False) or (spec.name in ("chapter.create", "courseware.create") and not args.get("courseId")):
            resolved = _resolve_course(state, args, use_cache=False)
            if resolved is None:
                state["status"] = "FAILED"
                state["failedStep"] = index
                state["error"] = {"message": f"第 {index} 步找不到宿主课程，后面的步骤没有执行"}
                _record_action_failure(state, action, index, state["error"]["message"])
                _save_progress(state, actions, results, len(results), total, "FAILED")
                _compensate(state, results, index)
                _save_progress(state, actions, results, len(results), total, "COMPENSATED")
                _attach_compensation(state, index)
                break
            args["courseId"] = resolved

        # 跨域写编排：班级可能也依赖这一批刚建的课程
        if args.pop("_defer_class", False):
            resolved_class = _resolve_class(state, args)
            if resolved_class is None or not _fill_assignment_students(state, args, resolved_class):
                state["status"] = "FAILED"
                state["failedStep"] = index
                state["error"] = {"message": f"第 {index} 步找不到教学班或班里没有学生，后面的步骤没有执行"}
                detail = str(state.get("reply") or state["error"]["message"])
                _record_action_failure(state, action, index, detail)
                _save_progress(state, actions, results, len(results), total, "FAILED")
                _compensate(state, results, index)
                _save_progress(state, actions, results, len(results), total, "COMPENSATED")
                _attach_compensation(state, index)
                break
            args["classroomId"] = resolved_class

        # 把解析后的参数写回动作，断点恢复时不用重新解析
        action["args"] = args

        _emit(state, "tool_start", tool=spec.name, args=_public_args(args), risk=spec.risk, index=index, total=total)
        try:
            data = _execute_write_action(state, action, spec, args, index, total)
        except ToolError as exc:
            # 模型没配置时，工作台模板仍然落一份"草稿"，不假装生成
            fallback = _workbench_draft_fallback(state, action, exc)
            if fallback is not None:
                data = fallback
                _emit(state, "tool_result", tool="workbench.draft", ok=True, data=data, index=index, total=total)
                results.append({"tool": "workbench.draft", "ok": True, "data": data})
                _record_audit(state, [{"tool": "workbench.draft", "args": action.get("args") or {}, "risk": "R1"}], ok=True, note="模型未配置，已存模板草稿", result=data)
                _auto_publish_artifact(state, "workbench.draft", action.get("args") or {}, data)
                continue
            state["status"] = "FAILED"
            state["failedStep"] = index
            state["error"] = {
                "message": f"第 {index} 步（{spec.description}）失败：{exc.message}",
                "code": exc.code,
                "retryable": exc.retryable,
            }
            _record_audit(state, [action], ok=False, note=exc.message)
            _emit(state, "tool_result", tool=spec.name, ok=False, message=exc.message, index=index, total=total)
            _save_progress(state, actions, results, len(results), total, "FAILED")
            _compensate(state, results, index)
            _save_progress(state, actions, results, len(results), total, "COMPENSATED")
            _attach_compensation(state, index)
            break

        _emit(state, "tool_result", tool=spec.name, ok=True, data=data, index=index, total=total)

        # 工作台产物落地：PPT / 教案生成后顺手放回课程（教学课件 / 教案），
        # 而不是只躺在「AI 产物」里让人找不到。
        if spec.name in ("workbench.lesson_plan", "workbench.ppt_outline", "workbench.draft"):
            _auto_publish_artifact(state, spec.name, args, data)

        # 学生开始考试：记住 attemptId 和题目顺序，下一步提交答卷要用
        if spec.name == "student.exam_start" and isinstance(data, dict):
            attempt = data.get("attempt") if isinstance(data.get("attempt"), dict) else {}
            state["_attemptId"] = attempt.get("id") or data.get("attemptId")
            state["_examQuestions"] = [q for q in (data.get("questions") or []) if isinstance(q, dict)]

        verified = None
        if spec.name == "course.create":
            verified = _verify_course(state, data)
        elif spec.name == "chapter.create":
            verified = _verify_chapter(state, data, args.get("courseId"))
        elif spec.name == "courseware.create":
            verified = _verify_courseware(state, data, args.get("courseId"))
        elif spec.name == "courseware.delete":
            verified = _verify_courseware_deleted(state, args.get("id"), args.get("courseId"))
        elif spec.name == "course.archive":
            verified = _verify_course_archived(state, args.get("courseId"))
        elif spec.name == "course.restore":
            verified = _verify_course_restored(state, args.get("courseId"))
        elif spec.name == "assignment.create":
            verified = _verify_assignment(state, data, args)
        elif spec.name == "assignment.update":
            # update 的 id 在 args["id"]（normalize_args 只留接口字段，assignmentTitle 已被丢弃），
            # 标题用 state["assignmentTitle"]（改截止时间时 args 里没有 title）
            target_id = args.get("id") or args.get("assignmentId") or state.get("assignmentId")
            # 标题兜底：state 里没有时（如 args 已带 assignmentId，_resolve_assignment 提前返回未回填）
            # 依次取 args 的 assignmentTitle / title，避免拿空串去比 detail 标题 → 误判"没对上"
            expected_title = (
                state.get("assignmentTitle")
                or args.get("assignmentTitle")
                or args.get("title")
            )
            verified = _verify_assignment(
                state,
                target_id,
                args,
                expected_title=expected_title,
            )
        elif spec.name == "assignment.delete":
            verified = _verify_assignment_deleted(state, args)
        elif spec.name == "assignment.review":
            verified = _verify_submission_review(state, args)
        elif spec.name == "class.create":
            verified = _verify_class(state, data if not isinstance(data, dict) else data.get("id"), state.get("className"))
        elif spec.name == "class.update":
            verified = _verify_class(state, args.get("id") or args.get("classId"), args.get("newClassName") or args.get("className"))
        elif spec.name == "class.archive":
            verified = _verify_class_archived(state, args.get("id") or args.get("classId"))
        elif spec.name == "class.restore":
            verified = _verify_class_restored(state, args.get("id") or args.get("classId"))
        elif spec.name == "class.add_students":
            verified = _verify_class_roster(
                state,
                args.get("classroomId") or args.get("classId"),
                expect_names=args.get("studentNames"),
                expect_ids=args.get("studentIds"),
            )
        elif spec.name == "class.remove_student":
            verified = _verify_class_roster(
                state,
                args.get("classroomId"),
                expect_ids=[args.get("studentId")] if args.get("studentId") else None,
                absent=True,
            )
        elif spec.name == "activity.create":
            verified = _verify_activity(state, data if not isinstance(data, dict) else data.get("id"), state.get("activityTitle"))
        elif spec.name == "activity.update":
            verified = _verify_activity(state, args.get("id") or args.get("activityId"), args.get("title") or args.get("activityTitle"))
        elif spec.name == "activity.cancel":
            verified = _verify_activity_cancelled(state, args.get("id") or args.get("activityId"))
        elif spec.name == "activity.archive":
            verified = _verify_activity(state, args.get("id") or args.get("activityId"), state.get("activityTitle"))
        elif spec.name == "forum.create_post":
            # 后端只返回新帖 id，不带审核态：回读一次拿 auditStatus（PENDING / APPROVED）。
            # 回读失败时 data 仍是 id，回复会说「状态未知，请去论坛核对」，不假装已发布。
            post_id = data if not isinstance(data, dict) else data.get("id")
            verified = _verify_forum_post(
                state,
                post_id,
                state.get("postTitle") or args.get("title"),
            )
            if verified is not None:
                data = verified
        elif spec.name in ("forum.audit", "forum.pin", "forum.cancel_pin"):
            post_id = args.get("id")
            expect_status = None
            expect_pinned = None
            if spec.name == "forum.audit":
                expect_status = args.get("status")
                expect_pinned = True if args.get("pin") else None
            elif spec.name == "forum.pin":
                expect_status = "APPROVED"
                expect_pinned = True
            else:
                expect_pinned = False
            verified = _verify_forum_admin(state, post_id, expect_status, expect_pinned)
        elif spec.name == "forum.delete_post":
            verified = _verify_forum_deleted(state, args.get("id"))
        elif spec.name == "forum.delete_comment":
            verified = _verify_forum_comment_deleted(state, args.get("postId"), args.get("id"))
        elif spec.name == "forum.comment":
            verified = _verify_forum_comment(state, args.get("postId"), args.get("content"))
        elif spec.name == "forum.like":
            verified = {
                "postId": args.get("id"),
                "liked": bool((data or {}).get("liked")) if isinstance(data, dict) else None,
                "verified": isinstance(data, dict),
            }
        elif spec.name == "notice.create":
            notice_id = data if not isinstance(data, dict) else data.get("id")
            verified = _verify_notice(state, notice_id, args.get("title"), expect_status="DRAFT")
            if verified is not None:
                data = verified
        elif spec.name == "notice.update":
            verified = _verify_notice(state, args.get("id"), args.get("title") or args.get("noticeTitle"))
        elif spec.name == "notice.delete":
            verified = _verify_notice(state, args.get("id"), args.get("noticeTitle"), expect_absent=True)
        elif spec.name == "notice.publish":
            verified = _verify_notice(state, args.get("id"), args.get("noticeTitle"), expect_status="PUBLISHED")
        elif spec.name == "notice.withdraw":
            verified = _verify_notice(state, args.get("id"), args.get("noticeTitle"), expect_status="WITHDRAWN")
        elif spec.name == "notice.pin":
            verified = _verify_notice(
                state,
                args.get("id"),
                args.get("noticeTitle"),
                expect_top=bool(args.get("isTop")),
            )
        elif spec.name == "ai-resource.review":
            verified = _verify_ai_resource(
                state,
                args.get("id"),
                args.get("courseId"),
                expect_status="READY" if str(args.get("action") or "").upper() == "APPROVE" else "REJECTED",
            )
        elif spec.name == "ai-resource.reindex":
            verified = {"reindexedChunks": data, "verified": data is not None}
            state["result"] = verified
        elif spec.name == "quiz.create":
            quiz_id = data if not isinstance(data, dict) else data.get("id")
            verified = _verify_quiz(state, quiz_id, "DRAFT")
            if verified is not None:
                data = verified
        elif spec.name == "quiz.update":
            verified = _verify_quiz(state, args.get("id"), "DRAFT")
        elif spec.name == "quiz.publish":
            verified = _verify_quiz(state, args.get("id"), "PUBLISHED")
        elif spec.name == "quiz.archive":
            verified = _verify_quiz(state, args.get("id"), "ARCHIVED")
        elif spec.name == "quiz.delete":
            verified = _verify_quiz_deleted(state, args.get("id"))
        elif spec.name == "quiz.review_answer":
            verified = dict(data) if isinstance(data, dict) else {}
            verified["verified"] = isinstance(data, dict)
            state["result"] = verified
        elif spec.name == "assignment.batch_review":
            verified = dict(data) if isinstance(data, dict) else {}
            verified["verified"] = isinstance(data, dict)
            state["result"] = verified
        elif spec.name == "assignment.remind":
            verified = dict(data) if isinstance(data, dict) else {}
            verified["verified"] = isinstance(data, dict)
            state["result"] = verified
        elif spec.name == "student.submit_assignment":
            verified = _verify_student_submission(state, args.get("assignmentId"))
        elif spec.name == "student.exam_start":
            verified = {
                "attemptId": state.get("_attemptId"),
                "questionCount": len(state.get("_examQuestions") or []),
                "verified": bool(state.get("_attemptId")),
            }
            state["result"] = verified
        elif spec.name == "student.exam_submit":
            verified = dict(data) if isinstance(data, dict) else {}
            verified["verified"] = isinstance(data, dict)
            state["result"] = verified
        elif spec.name == "exam.update":
            verified = _verify_exam(state, args.get("id"))
        elif spec.name == "exam.archive":
            verified = _verify_exam(state, args.get("id"), expect_status="ARCHIVED")
        elif spec.name == "exam.delete":
            verified = _verify_exam(state, args.get("id"), expect_absent=True)
        elif spec.name == "question.create":
            verified = _verify_question(
                state,
                data if not isinstance(data, dict) else data.get("id"),
                args.get("courseId"),
                state.get("questionTitle"),
            )
        elif spec.name == "question.update":
            verified = _verify_question(
                state,
                args.get("id") or args.get("questionId"),
                args.get("courseId"),
            )
        elif spec.name == "question.delete":
            verified = _verify_question_deleted(state, args)
        elif spec.name == "question.review":
            verified = _verify_question_status(
                state,
                args.get("id") or args.get("questionId"),
                args.get("courseId"),
                expect_status=(
                    "PUBLISHED"
                    if str(args.get("action") or "").upper() == "APPROVE"
                    else "REJECTED"
                ),
            )
        elif spec.name == "question.archive":
            verified = _verify_question_status(
                state,
                args.get("id") or args.get("questionId"),
                args.get("courseId"),
                expect_status="ARCHIVED",
            )
        elif spec.name == "research.create":
            verified = _verify_research_task(
                state,
                data if not isinstance(data, dict) else data.get("id"),
                args.get("courseId"),
                state.get("taskTitle") or args.get("title"),
            )
        elif spec.name in ("research.claim", "research.submit", "research.archive"):
            verified = _verify_research_task(
                state,
                args.get("id"),
                args.get("courseId"),
                state.get("taskTitle") or args.get("taskTitle"),
            )
        elif spec.name == "workbench.seat_auto":
            verified = _verify_workbench_seat_auto(
                state,
                args.get("id"),
                expected_count=data.get("count") if isinstance(data, dict) else None,
                keep_existing=bool(args.get("keepExisting")),
            )
        elif spec.name == "workbench.timetable_batch":
            verified = _verify_workbench_timetable_batch(
                state,
                args.get("id"),
                expected_count=data.get("count") if isinstance(data, dict) else None,
            )

        results.append(
            {
                "tool": spec.name,
                "args": args,
                "data": data,
                "verified": verified,
            }
        )
        _record_audit(state, [action], ok=True, note="执行成功", result=data, confirmed_by="user" if any(a.get("risk") in ("R1","R2","R3") for a in actions) else None)
        _save_progress(state, actions, results, index, total, "RUNNING")

    state["results"] = results
    if results:
        last = results[-1]
        # 单动作时保持老语义：result 优先放"回读结果"（含 verified），没有回读才放原始返回值
        state["result"] = last["verified"] if last.get("verified") is not None else last["data"]
        # 断点恢复时 state 里没有 route/action，用最后完成的一步补上
        state["action"] = {"tool": last["tool"], "args": last.get("args") or {}}
    return state


def _public_name_for_pending(pending: dict[str, Any]) -> str:
    """R3 第二次确认要输入的名称：课件标题 / 班级名 / 学生姓名 / 作业标题 / 题目名称 / 教研任务名。"""
    for act in pending.get("actions") or []:
        args = act.get("args") or {}
        if str(act.get("tool") or "").startswith("question.delete"):
            # 删题：优先解析出的题目名；路由只给了序号时退回「第 N 题」
            resolved = str(
                (args.get("_question_resolved") or {}).get("title")
                or args.get("questionTitle")
                or ""
            ).strip()
            if resolved:
                return resolved
            if args.get("questionNumber"):
                return f"第 {args['questionNumber']} 题"
        for key in (
            "coursewareTitle",
            "postTitle",
            "noticeTitle",
            "quizTitle",
            "commentContent",
            "studentName",
            "assignmentTitle",
            "examTitle",
            "activityTitle",
            "questionTitle",
            "taskTitle",
            "className",
            "title",
            "name",
            "courseName",
        ):
            if args.get(key):
                return str(args[key])
    return ""


def _save_progress(
    state: AgentState,
    actions: list[dict[str, Any]],
    results: list[dict[str, Any]],
    step_index: int,
    total: int,
    status: str,
) -> None:
    """把"做到第几步"落到库里，进程崩了也能接着跑（断点恢复用）。"""
    try:
        store.save_progress(
            run_id=state.get("progress_run_id") or state.get("run_id", ""),
            session_id=state.get("session_id", ""),
            user_id=state.get("user_id", ""),
            step_index=step_index,
            total=total,
            status=status,
            actions=actions,
            results=results,
        )
    except Exception:  # noqa: BLE001 - 进度写失败不能影响主流程
        pass


def _attach_compensation(state: AgentState, failed_step: int) -> None:
    """已有具体失败说明时，把回滚结果接在后面，而不是被它覆盖掉。"""
    summary = summarize_compensation(state.get("compensations") or [])
    if not summary:
        return
    base = str(state.get("reply") or "").strip()
    if not base:
        return  # 交给 _compose_reply 统一拼
    state["reply"] = f"第 {failed_step} 步没成：{base}\n{summary}。"


def _compensate(state: AgentState, completed: list[dict[str, Any]], failed_step: int) -> None:
    """按逆序撤销已经写成功的步骤；每一步都真实调用接口并写审计。"""
    steps = plan_compensation(
        [{"tool": item.get("tool"), "args": item.get("args"), "data": item.get("data")} for item in completed]
    )
    if not steps:
        return
    _emit(state, "compensation_start", count=len(steps), failedStep=failed_step)
    applied: list[dict[str, Any]] = []
    for ordinal, step in enumerate(steps, start=1):
        if step.get("manual") or not step.get("tool"):
            applied.append({**step, "ok": False, "skipped": True})
            _record_comp_task(state, None, step, ordinal, "MANUAL", 0, message=step.get("reason") or "")
            _emit(state, "compensation_done", ok=False, label=step.get("label"), manual=True, reason=step.get("reason"))
            continue
        spec = get_tool(step["tool"])
        started = time.perf_counter()
        try:
            data = call_tool(spec, step["args"], state.get("token", ""))
        except ToolError as exc:
            ms = int((time.perf_counter() - started) * 1000)
            applied.append({**step, "ok": False, "message": exc.message})
            _record_comp_task(state, spec, step, ordinal, "FAILED", ms, message=exc.message)
            _emit(state, "compensation_done", ok=False, tool=step["tool"], label=step.get("label"), message=exc.message)
            _record_audit(
                state,
                [{"tool": step["tool"], "args": step["args"], "risk": spec.risk}],
                ok=False,
                note=f"回滚失败：{step.get('reason')}（{exc.message}）",
            )
            continue
        ms = int((time.perf_counter() - started) * 1000)
        applied.append({**step, "ok": True, "data": data})
        _record_comp_task(state, spec, step, ordinal, "DONE", ms, data=data)
        _emit(state, "compensation_done", ok=True, tool=step["tool"], label=step.get("label"))
        _record_audit(
            state,
            [{"tool": step["tool"], "args": step["args"], "risk": spec.risk}],
            ok=True,
            note=str(step.get("reason") or "回滚"),
            result=data,
        )
    state["compensations"] = applied


def _record_comp_task(
    state: AgentState,
    spec: Any,
    step: dict[str, Any],
    ordinal: int,
    status: str,
    ms: int,
    message: str = "",
    data: Any = None,
) -> None:
    """把回滚动作也记进 sub_agent_task，失败路径同样可观测。

    回滚不走 TaskBrief（失败路径优先撤干净，不再排队等确认），但预算口径与任务口径一致。
    """
    from app.usage.tokens import METHOD, estimate_payload

    run_id = _task_run_id(state)
    if not run_id:
        return
    source = str(step.get("source") or step.get("tool") or "manual")
    tool = str(step.get("tool") or f"{source}.manual")
    agent_id = getattr(spec, "agent", "") or "main-agent"
    prompt_tokens = estimate_payload({"goal": step.get("reason") or step.get("label"), "args": step.get("args") or {}})
    completion_tokens = estimate_payload(data if data is not None else message)
    total = prompt_tokens + completion_tokens
    task_id = f"comp:{run_id}:{ordinal}:{source}"
    store.record_sub_agent_task(
        task_id=task_id,
        run_id=run_id,
        session_id=state.get("session_id", ""),
        agent_id=agent_id,
        tool=tool,
        goal=str(step.get("reason") or step.get("label") or "回滚"),
        status=status,
        risk=getattr(spec, "risk", "R3") if spec is not None else "R3",
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total,
        method=METHOD,
        ms=ms,
        error=message if status != "DONE" else "",
    )
    _emit(
        state,
        "sub_task",
        taskId=task_id,
        agentId=agent_id,
        tool=tool,
        status=status,
        risk=getattr(spec, "risk", "R3") if spec is not None else "R3",
        tokens=total,
        ms=ms,
        method=METHOD,
    )


def _record_audit(
    state: AgentState,
    actions: list[dict[str, Any]],
    ok: bool,
    note: str | None = None,
    result: Any = None,
    confirmed_by: str | None = None,
) -> None:
    """把每个动作的调用记到 tool_call 审计表里；P2 才有的机制。"""
    import uuid
    run_id = _task_run_id(state)
    session_id = state.get("session_id", "")
    user_id = state.get("user_id", "")
    for act in actions:
        spec = get_tool(act["tool"])
        call_id = "call_" + uuid.uuid4().hex[:16]
        try:
            store.record_tool_call(
                call_id=call_id,
                run_id=run_id,
                session_id=session_id,
                user_id=user_id,
                tool=act["tool"],
                agent_id=spec.agent,
                risk=act.get("risk", spec.risk),
                args=act.get("args") or {},
                result=result,
                ok=ok,
                confirmed_by=confirmed_by,
                confirmed_at=time.time() if confirmed_by else None,
                message=note,
            )
        except Exception:  # noqa: BLE001 - 审计写入失败不阻塞主流程
            _emit(state, "audit_warn", tool=act["tool"], message="audit write failed")


def _verify_course(state: AgentState, course_id: Any) -> dict[str, Any] | None:
    """写后回读：确认课程真的出现在列表里。"""
    try:
        spec = get_tool("course.list")
        courses = call_tool(spec, {}, state.get("token", "")) or []
        found = any(str(item.get("id")) == str(course_id) for item in courses)
        _emit(state, "verified", ok=found, tool="course.list", courseId=course_id)
        payload = {"courseId": course_id, "verified": found, "count": len(courses)}
        state["result"] = payload
        return payload
    except ToolError as exc:
        _emit(state, "verified", ok=False, tool="course.list", message=exc.message)
        return None


def _verify_course_archived(state: AgentState, course_id: Any) -> dict[str, Any] | None:
    """归档回读：在「我管理的课程」里确认它的 status 真的变成 ARCHIVED。

    不用 course.list：它只返回本校 ACTIVE 课程，本来就不含可管理的旧课 / 跨校课，
    用它只能证明「列表里没有」，不能证明归档成功。
    """
    return _verify_course_status(state, course_id, expect="ARCHIVED")


def _verify_course_restored(state: AgentState, course_id: Any) -> dict[str, Any] | None:
    """恢复回读：在「我管理的课程」里确认 status 真的回到 ACTIVE。"""
    payload = _verify_course_status(state, course_id, expect="ACTIVE")
    if payload is not None:
        payload["restored"] = bool(payload.get("verified"))
    return payload


def _verify_course_status(
    state: AgentState, course_id: Any, expect: str
) -> dict[str, Any] | None:
    try:
        data = call_tool(
            get_tool("course.manage_list"), {"status": expect}, state.get("token", "")
        )
    except ToolError as exc:
        _emit(state, "verified", ok=False, tool="course.manage_list", message=exc.message)
        return None
    items = [c for c in _items(data) if isinstance(c, dict)]
    found = next((c for c in items if str(c.get("id")) == str(course_id)), None)
    ok = found is not None and str(found.get("status") or "").upper() == expect
    _emit(
        state,
        "verified",
        ok=ok,
        tool="course.manage_list",
        courseId=course_id,
        status=(found or {}).get("status"),
    )
    payload = {
        "courseId": course_id,
        "status": (found or {}).get("status"),
        "verified": ok,
    }
    if expect == "ARCHIVED":
        payload["archived"] = ok
    state["result"] = payload
    return payload


def _verify_chapter(state: AgentState, chapter_id: Any, course_id: Any) -> dict[str, Any] | None:
    """写后回读：确认章节真的出现在该课程的章节列表里。"""
    try:
        spec = get_tool("chapter.list")
        chapters = call_tool(spec, {"courseId": course_id}, state.get("token", "")) or []
        # VTR 返回的字段是 chapterId，不是 id
        found = any(str(item.get("chapterId") or item.get("id")) == str(chapter_id) for item in chapters)
        _emit(
            state,
            "verified",
            ok=found,
            tool="chapter.list",
            chapterId=chapter_id,
            courseId=course_id,
        )
        payload = {
            "chapterId": chapter_id,
            "courseId": course_id,
            "verified": found,
            "count": len(chapters),
        }
        state["result"] = payload
        return payload
    except ToolError as exc:
        _emit(state, "verified", ok=False, tool="chapter.list", message=exc.message)
        return None


def _verify_courseware(state: AgentState, courseware_id: Any, course_id: Any) -> dict[str, Any] | None:
    """写后回读：确认课件真的出现在该课程的课件列表里。"""
    try:
        spec = get_tool("courseware.list")
        payload = call_tool(spec, {"courseId": course_id}, state.get("token", "")) or []
        # VTR 的 /api/courseware/list 返回 {list: [...]}，兼容直接返回数组的分页实现
        if isinstance(payload, dict):
            for key in ("list", "records", "content", "data"):
                if isinstance(payload.get(key), list):
                    payload = payload[key]
                    break
            else:
                payload = []
        found = any(
            str(item.get("id") or item.get("coursewareId")) == str(courseware_id)
            for item in payload if isinstance(item, dict)
        )
        _emit(
            state,
            "verified",
            ok=found,
            tool="courseware.list",
            coursewareId=courseware_id,
            courseId=course_id,
        )
        result = {
            "coursewareId": courseware_id,
            "courseId": course_id,
            "verified": found,
            "count": len(payload),
        }
        state["result"] = result
        return result
    except ToolError as exc:
        _emit(state, "verified", ok=False, tool="courseware.list", message=exc.message)
        return None


def _remember_course(state: AgentState) -> None:
    """成功的读写都记一下课程名，供下一轮"那课件呢"接话。"""
    if state.get("status") in ("CANCELLED", "FAILED"):
        return
    name = state.get("courseName")
    if not name:
        name = ((state.get("action") or {}).get("args") or {}).get("courseName")
    if not name:
        name = ((state.get("route") or {}).get("args") or {}).get("courseName")
    if name:
        store.set_session_course(state.get("session_id", ""), str(name))
        if state.get("user_id"):
            store.set_user_memory(state["user_id"], "last_course", str(name))


def _remember_fact(state: AgentState) -> None:
    """确定性记忆：用户说「记住 X：Y」就把 Y 存成结构化事实，不靠模型自觉。"""
    import re

    text = str(state.get("message") or "").strip()
    user_id = state.get("user_id")
    if not user_id:
        return
    m = re.match(r"^(?:请|帮我)?记住\s*(.+?)\s*(?:是|为|：|:)\s*(.{1,200})$", text)
    if not m:
        return
    key = m.group(1).strip()[:60]
    value = m.group(2).strip(" 。.！!；;，,")[:200]
    if key and value:
        store.set_user_memory(str(user_id), f"fact:{key}", value)
        state["_remembered"] = {"key": key, "value": value}


_ANSWER_SYSTEM = """你是 VTR 教学平台的{who}智能助手，用简体中文回答。

平台真实能做的事（只能引用这份清单，不要编造清单外的功能）：
{capabilities}

{boundaries}

回答要求：
- 【最高优先级】本会话之前的真实对话是既成事实。用户问「我刚才说了什么 / 你刚才答应了什么」时，必须按那段历史如实回答；「职责边界」只限制你承诺新能力，不能让你否认已经发生过的话。
- 直接回答用户的问题；除非用户问的就是平台功能，否则不要复述这份清单。
- 涉及具体数据（某门课、某个班、某次作业、某次考试、成绩、名单）时，不要猜数字、不要编造，
  只告诉用户用哪一句原话可以查到。
- 你没有联网能力，不要声称查过最新资料；不确定就直说不确定。
- 控制在 200 字以内，必要时用短横线分点。
"""


def _matched_facts(state: AgentState) -> list[tuple[str, str]]:
    """从当前问句里找出用户问的「已记住」项，返回 (key, value)。"""
    import re

    text = str(state.get("message") or "").strip()
    user_id = state.get("user_id")
    if not user_id:
        return []
    out: list[tuple[str, str]] = []
    # 「我刚才记住的暗号是什么 / 你记住的暗号是啥」——先抓名词，再查结构化记忆
    for item in re.finditer(r"(?:记住|记下)(?:的)?\s*([\u4e00-\u9fffA-Za-z0-9_]{1,30}?)\s*(?:是什么|是啥|叫什么|是多少|吗|？|\?)", text):
        key = item.group(1).strip()
        if not key:
            continue
        value = store.get_user_memory(str(user_id), f"fact:{key}")
        if value:
            out.append((key, value))
    return out[:5]


def _answer_messages(state: AgentState) -> list[dict[str, str]]:
    """自由问答的 prompt：角色 + 真实能力清单 + 没接的能力 + 用户原话。"""
    from app.routing.router import HELP_TEXT, STUDENT_HELP_TEXT, UNSUPPORTED_INTENTS

    role = str(state.get("role") or "").upper()
    who = "学生端" if role == "STUDENT" else "教师端"
    if role == "STUDENT":
        capabilities = STUDENT_HELP_TEXT
        boundaries = ""
    else:
        capabilities = HELP_TEXT
        # 把"明确没接"的边界一并交给模型，避免它编造或把没接的能力说成能用
        boundaries = "明确还没接的能力（用户问到时直接说没接，不要假装能做）：\n" + "\n".join(
            f"- {reply}" for _words, reply in UNSUPPORTED_INTENTS
        )
    history = [
        {"role": "user" if item.get("role") == "user" else "assistant",
         "content": str(item.get("content") or "")[:2000]}
        for item in (state.get("history") or [])
        if isinstance(item, dict) and str(item.get("content") or "").strip()
    ]
    if history:
        # 本地小模型对超长 system 服从过强，会压过 user 里的历史。
        # 有历史时改用精简 system：只保留角色与「历史是事实」这条最高优先级。
        base_system = (
            f"你是 VTR 教学平台的{who}智能助手，用简体中文简短回答。"
            "【最高优先级】本会话之前的对话是已发生的事实：用户问「我刚才说了什么 / 你刚才答应了什么」时，"
            "必须按历史如实回答，不能否认自己说过的话。职责边界只限制你承诺新能力，不让你否认历史。"
        )
    else:
        base_system = (
            _ANSWER_SYSTEM.replace("{who}", who)
            .replace("{capabilities}", capabilities)
            .replace("{boundaries}", boundaries)
        )
    system = base_system
    # Phase 2：若有绑定 Bot，把「你现在是 XXX」的人设段拼在系统提示最前面
    bot_suffix = _bot_suffix_from_state(state)
    if bot_suffix:
        system = bot_suffix + "\n\n" + system
    # 不往 system 里追加说明：模型会把「职责边界」当成更高优先级，反而不认历史。
    # 把历史作为真实对话轮次直接放进 messages，模型自然当作已发生的事实。
    if history:
        digest = "\n".join(
            f"{'我' if m['role'] == 'user' else '你'}之前说：{m['content']}"
            for m in history
        )
        question = str(state.get("message") or "").strip()
        # 结构化事实优先：用户明确让记住的内容是确定性答案，不受模型身份倾向影响
        facts = _matched_facts(state)
        fact_text = "\n".join(f"【已记住】{k}：{v}" for k, v in facts) if facts else ""
        user_text = (
            f"【这是一个简答题，答案就在下面的材料里】\n{digest}\n{fact_text}\n\n"
            f"题目：{question}\n"
            "请直接从上面的材料里找出答案回答，不要说自己没有记录。"
        )
        return [
            {"role": "system", "content": "你是一个严格按给定材料回答的助手。答案只在用户给的材料里，直接从材料中摘录回答；材料里没有才说没有。"},
            {"role": "user", "content": user_text},
        ]
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": str(state.get("message") or "").strip()},
    ]


def _bot_suffix_from_state(state: AgentState) -> str:
    """从 state 的 bot_* 字段拼人设段（避免依赖 store，纯字符串拼接）。"""
    name = str(state.get("bot_name") or "").strip()
    persona = str(state.get("bot_persona") or "").strip()
    agent_prompt = str(state.get("bot_agent_prompt") or "").strip()
    if not (name or persona or agent_prompt):
        return ""
    parts: list[str] = []
    if name:
        parts.append(f"你现在以「{name}」这个机器人的身份和用户对话，回复时保持这个身份，不要自称通用助手。")
    if persona:
        parts.append(f"你的人设与职责：\n{persona}")
    if agent_prompt:
        parts.append(f"你负责的领域规则（必须遵守）：\n{agent_prompt}")
    return "\n\n".join(parts)


def _model_unavailable_reply(state: AgentState, reason: str) -> str:
    """模型不可用时的唯一回复：说清原因 + 给一条真能用的工具指令，不背帮助文案。"""
    role = str(state.get("role") or "").upper()
    example = "「我加入了哪些课程」" if role == "STUDENT" else "「现在有哪些课程」"
    detail = reason.strip() or "未知原因"
    return (
        f"模型暂时不可用（{detail}），这句话我答不了。\n"
        f"工具类指令仍然可用，例如 {example}。"
    )


def _stream_model_answer(state: AgentState) -> bool:
    """逐块流式输出模型回答；返回是否已产出可用内容。

    失败时：一个 token 都没发出去 → 返回 False，由调用方说明模型不可用；
    已经发了一半 → 明说中断，不假装回答完整。
    """
    from app import llm

    _emit(state, "token_start")
    parts: list[str] = []
    try:
        for piece in llm.stream_chat(
            _answer_messages(state), model_name=str(state.get("bot_model") or "")
        ):
            parts.append(piece)
            _emit(state, "token", text=piece)
    except llm.ModelUnavailable as exc:
        if parts:
            tail = "\n（回答中断：模型连接失败，上面这段可能不完整。）"
            _emit(state, "token", text=tail)
            state["reply"] = "".join(parts) + tail
            return True
        state["modelFallbackReason"] = str(exc)
        return False
    text = "".join(parts).strip()
    if not text:
        state["modelFallbackReason"] = "模型返回空内容"
        return False
    state["reply"] = text
    return True


def respond_node(state: AgentState) -> AgentState:
    _remember_course(state)
    _remember_fact(state)
    streamed = False
    # 确定性记忆命中：用户问「记住的 X 是什么」且有结构化事实 → 直接回答，不交给模型。
    # 这样不受模型身份倾向影响，是真正确定的记忆。
    facts = _matched_facts(state)
    if facts and not state.get("reply"):
        state["reply"] = "；".join(f"你记住的{k}是{v}" for k, v in facts) + "。"
    if state.get("answerWithModel") and not state.get("reply"):
        streamed = _stream_model_answer(state)
        if not streamed:
            # 不再回退到硬编码帮助文案：直接说模型不可用，并给一条工具类指令。
            state["reply"] = _model_unavailable_reply(
                state, str(state.get("modelFallbackReason") or "模型未配置")
            )
    if not state.get("reply"):
        state["reply"] = _compose_reply(state)
    actions = state.get("actions") or []
    if (
        state.get("attachments")
        and state.get("status") not in ("CANCELLED", "FAILED")
        and (state.get("route") or {}).get("kind") == "action"
        and not any(
            a.get("tool") in ("courseware.upload", "ai-resource.upload") for a in actions
        )
    ):
        state["reply"] += "\n（附件没有用上：这轮没有课件写入动作。）"
    if not state.get("status") or state["status"] == "PLANNED":
        state["status"] = "DONE"
    text = state["reply"]
    if not streamed:
        # 非模型流式回复（工具结果 / 确认卡 / 模型不可用说明）没有真实 token 流，
        # 这里按 12 字一段推给前端，只是分块显示，不代表模型在流式生成。
        _emit(state, "token_start")
        for index in range(0, len(text), 12):
            _emit(state, "token", text=text[index : index + 12])

    # token 级用量（估算，不是计费）：写进 model_usage，前端运行统计里能按 token 看
    usage = _record_usage(
        state,
        text,
        model_used=streamed,
        unavailable=bool(state.get("answerWithModel")) and not streamed,
    )
    budget = budget_from_env()
    if usage["totalTokens"] > budget:
        _emit(
            state,
            "note",
            message=f"本次估算 {usage['totalTokens']} tokens，超过预算 {budget}（仅提示，未截断）。",
        )
    _emit(
        state,
        "done",
        status=state["status"],
        runId=state.get("run_id"),
        tokens=usage["totalTokens"],
        usage=usage,
        tokenBudget=budget,
        # 前端不用改，只多一个字段：planner 模式 + 回退原因（没有回退为 null）
        planner={"mode": _planner_mode_label(state), "fallback": state.get("plannerFallback")},
        # 这条回复到底是谁写的：model = 真模型流式生成，rules = 工具/模板回复，
        # unavailable = 模型不可用，只发了「答不了」的说明
        answer={
            "mode": "model" if streamed else ("unavailable" if state.get("answerWithModel") else "rules"),
            "model": usage.get("model") if streamed else None,
            "fallback": state.get("modelFallbackReason"),
        },
    )
    return state


def _planner_mode_label(state: AgentState) -> str:
    """done 事件里的 planner.mode：rule / model。

    只要配过 PLANNER_MODE=model 就按 model 报（即使这次实际回退了到规则，
    回退原因由 fallback 字段单独说明，模式本身不变）。
    """
    import os

    mode = (os.getenv("PLANNER_MODE") or "rule").strip().lower()
    if mode == "model":
        return "model"
    return "rule"


def _record_usage(
    state: AgentState, reply: str, *, model_used: bool = False, unavailable: bool = False
) -> dict[str, Any]:
    if model_used:
        from app import llm
        from app.usage.tokens import estimate_tokens

        cfg = llm.model_config(str(state.get("bot_model") or ""))
        provider = "agnes" if "agnes" in cfg["base_url"] else "openai-compatible"
        # 系统提示词不在 state 里，但确实计费，按字符估算补进输入侧；
        # token 数仍是本地估算（method 如实标注），provider/model 是真实调用方。
        system_prompt = _answer_messages(state)[0]["content"]
        usage = usage_record(
            state,
            reply,
            provider=provider,
            model=cfg["model"],
            extra_prompt=estimate_tokens(system_prompt),
        )
    elif unavailable:
        # 模型不可用时没有真实调用，不要把账记到模型头上
        usage = usage_record(state, reply, provider="none", model="model-unavailable")
    else:
        usage = usage_record(state, reply)
    state["usage"] = usage
    try:
        store.record_usage(
            state.get("run_id", ""),
            state.get("session_id", ""),
            state.get("user_id", ""),
            provider=usage["provider"],
            model=usage["model"],
            prompt_tokens=usage["promptTokens"],
            completion_tokens=usage["completionTokens"],
            total_tokens=usage["totalTokens"],
            method=usage["method"],
        )
    except Exception:  # 统计失败不能影响回复
        pass
    return usage


def _compose_batch_reply(state: AgentState, results: list[dict[str, Any]]) -> str:
    """一张确认卡里多个动作的回复：按顺序列出每一步的真实结果。"""
    lines = [f"本次一口气做了 {len(results)} 步："]
    for index, item in enumerate(results, start=1):
        tool = item.get("tool")
        args = item.get("args") or {}
        data = item.get("data")
        verified = item.get("verified") or {}
        ok = "已回读确认" if (isinstance(verified, dict) and verified.get("verified")) else "已写入（回读未命中，建议核对）"
        if tool == "course.create":
            lines.append(f"· {index}. 建课程《{args.get('courseName', '')}》（ID {data}）{ok}")
        elif tool == "courseware.upload":
            lines.append(f"· {index}. 上传文件《{args.get('fileName', '')}》→ {data}")
        elif tool == "chapter.create":
            lines.append(f"· {index}. 在《{args.get('courseName', '')}》下加章节《{args.get('title', '')}》（ID {data}）{ok}")
        elif tool == "courseware.create":
            lines.append(f"· {index}. 在《{args.get('courseName', '')}》下加课件《{args.get('title', '')}》（ID {data}）{ok}")
        elif tool == "assignment.create":
            lines.append(f"· {index}. 在《{args.get('courseName', '')}》布置作业《{args.get('title', '')}》{ok}")
        elif tool == "assignment.review":
            lines.append(
                f"· {index}. 批改《{args.get('studentName', '')}》的提交，人工分 {args.get('score', '')}{ok}"
            )
        elif tool == "assignment.submissions":
            lines.append(
                f"· {index}. 作业《{args.get('assignmentTitle') or '（未指定）'}》提交 {len(_items(data))} 条"
            )
        elif tool in ("chapter.list", "courseware.list"):
            items = _items(data)
            label = "章节" if tool == "chapter.list" else "课件"
            titles = [
                str(i.get("title") or i.get("fileName") or i.get("name") or "")
                for i in items
                if isinstance(i, dict)
            ]
            preview = "、".join([t for t in titles if t][:8]) or "（空）"
            lines.append(f"· {index}. {label} {len(items)} 个：{preview}")
        elif tool == "course.detail":
            info = data if isinstance(data, dict) else {}
            lines.append(f"· {index}. 课程详情：{info.get('courseName') or '（空）'}")
        else:
            lines.append(f"· {index}. {tool} → {data}")
    links = verify_line_for_results(results)
    if links:
        lines.append(links)
    return "\n".join(lines)


_WB_DAY_NAMES = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def _verify_workbench_seat_auto(
    state: AgentState,
    class_id: Any,
    expected_count: int | None = None,
    keep_existing: bool = False,
) -> dict[str, Any] | None:
    """写后回读：seat_auto 写完后回读班级全景，把 seats / version 带进回复。"""
    if not class_id:
        return None
    try:
        overview = call_tool(get_tool("workbench.class_overview"), {"id": class_id}, state.get("token", ""))
    except ToolError:
        return None
    if not isinstance(overview, dict):
        return None
    return {"overview": overview, "verified": True}


def _verify_workbench_timetable_batch(
    state: AgentState,
    class_id: Any,
    expected_count: int | None = None,
) -> dict[str, Any] | None:
    """写后回读：timetable_batch 写完后回读班级全景，把 timetable 带进回复。"""
    if not class_id:
        return None
    try:
        overview = call_tool(get_tool("workbench.class_overview"), {"id": class_id}, state.get("token", ""))
    except ToolError:
        return None
    if not isinstance(overview, dict):
        return None
    return {"overview": overview, "verified": True}


def _workbench_day_label(value: Any) -> str:
    """1..7 → 周一..周日；解析不出来就原样显示。"""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return str(value or "")
    if 1 <= number <= 7:
        return _WB_DAY_NAMES[number - 1]
    return str(value)


def _append_verify(tool: str | None, action: dict[str, Any], data: Any) -> str:
    """写操作 / 统计回复后面追加一个站内核对入口（没有就返回空串）。"""
    if not tool:
        return ""
    line = verify_line(tool, action.get("args") or {}, data)
    return f"\n\n{line}" if line else ""


# 后端校验错误 → 给用户一句"接下来怎么做"，不解释内部实现
_ERROR_HINTS = {
    "活动必须处于待归档状态": "只有已经结束（待归档）的活动才能归档；要停掉活动请说「取消教研活动《X》」",
    "请先从题库选择至少一道题目": "在课程页给这场考试加几道已发布的题，再发布",
    "考试中包含未审核通过的题目": "先去题库把这几道题审核发布，再发布考试",
    "已发布考试请先归档后再编辑": "已发布的考试不能直接改，先归档再改",
    "只有待审核或已拒绝的活动可以重新审核": "只有待审核 / 已退回的活动能重新审核；已通过或进行中的活动不用再审",
    "课程或班级活动不走校级发布审核，请在风险与举报队列处置异常内容": "课程 / 班级活动不需要校级审核；异常内容走举报队列处理",
    "拒绝活动时必须填写拒绝原因": "驳回时把原因一起说，例如：驳回教研活动《X》，原因：材料不全",
    "您已经点赞过该评论": "这条讨论你已经点过赞了；后端没有取消点赞端点",
}


def _strip_step_prefix(message: str) -> str:
    """执行期错误信息前面会带「第 N 步（工具描述）失败：」，回复里不要重复一遍。

    工具描述里可能还有括号（例如「发布一场考试草稿（会校验…）」），所以按第一个
    「失败：」截断，而不是按第一个右括号。
    """
    message = re.sub(r"^第 \d+ 步（.*?失败：", "", message, count=1)
    return re.sub(r"^子 Agent 调用 \S+ 失败：", "", message, count=1)


_ACTIVITY_STATUS_LABEL = {
    "PENDING": "待审核",
    "APPROVED": "已通过",
    "REJECTED": "已拒绝",
    "ONGOING": "进行中",
    "ENDED_PENDING_ARCHIVE": "已结束待归档",
    "COMPLETED": "已完成",
    "CANCELLED": "已取消",
}


def _activity_status_label(value: Any) -> str:
    """状态码 / 状态名都翻成中文；后端已经给了 statusName 就直接用。"""
    text = str(value or "").strip()
    return _ACTIVITY_STATUS_LABEL.get(text, text)


def _short_time(value: Any) -> str:
    """2026-12-10T15:00:00 → 2026-12-10 15:00；空值返回空串。"""
    text = str(value or "").strip()
    if not text:
        return ""
    text = text.replace("T", " ")
    return text[:16]


def _compose_reply(state: AgentState) -> str:
    action = state.get("action") or {}
    error = state.get("error")
    results = state.get("results") or []

    if error:
        hint = "，可以稍后重试" if error.get("retryable") else ""
        compensation = summarize_compensation(state.get("compensations") or [])
        failed_step = state.get("failedStep")
        # 单步动作不说"第 1 步"，说人话；多步才报步骤号
        single_step = len(state.get("actions") or []) <= 1
        prefix = "" if single_step else (f"第 {failed_step} 步没成：" if failed_step else "")
        message = _strip_step_prefix(str(error.get("message") or "")).strip().rstrip("。")
        extra = _ERROR_HINTS.get(message)
        tail = f"，{extra}" if extra else ""
        if results:  # 部分成功：先说做成了什么，再说哪一步断了
            text = _compose_batch_reply(state, results) + f"\n（{prefix}{message}{tail}{hint}）"
        else:
            text = f"{prefix}{message}{tail}{hint}。"
        if compensation:
            text += f"\n{compensation}。"
        elif not results:
            text += "数据没有被改动。"
        else:
            text += "\n（之前成功的步骤没有可用的逆操作，没有自动回滚。）"
        return text

    if len(results) > 1:
        return _compose_batch_reply(state, results)

    tool = action.get("tool") or ""
    data = state.get("result")

    # 没有动作（help / clarify）时不应该走到拼接工具结果的逻辑；
    # 这里兜底返回已经写好的说明，避免 tool=None 触发 startswith 崩溃。
    if not tool:
        return "这一轮没有要执行的动作。你可以换个说法，或者告诉我具体想做什么。"

    if tool == "course.detail":
        info = data if isinstance(data, dict) else {}
        name = info.get("courseName") or state.get("courseName") or action.get("args", {}).get("courseName", "")
        extra = " · ".join(
            str(info.get(k)) for k in ("semester", "courseCategory", "teachingDepartment") if info.get(k)
        )
        return f"课程《{name}》" + (f"：{extra}。" if extra else "。")

    if tool == "chapter.list":
        name = state.get("courseName") or action.get("args", {}).get("courseName", "")
        items = _items(data)
        if not items:
            return f"课程《{name}》下还没有章节。"
        titles = [
            str(i.get("title") or i.get("name") or f"章节{index}")
            for index, i in enumerate(items, start=1)
            if isinstance(i, dict)
        ]
        return f"课程《{name}》下共 {len(items)} 个章节：" + "、".join(titles)

    if tool == "courseware.list":
        name = state.get("courseName") or action.get("args", {}).get("courseName", "")
        items = _items(data)
        if not items:
            return f"课程《{name}》下还没有课件。"
        titles = [
            str(i.get("title") or i.get("fileName") or f"课件{index}")
            for index, i in enumerate(items, start=1)
            if isinstance(i, dict)
        ]
        return f"课程《{name}》下共 {len(items)} 个课件：" + "、".join(titles)

    if tool == "courseware.download_link":
        info = data if isinstance(data, dict) else {}
        file_name = str(info.get("fileName") or "课件原文件")
        url = str(info.get("url") or "")
        if not url:
            return "后端没有返回下载链接，这次没有生成可点地址。"
        absolute = url if url.startswith("http") else VTR_BASE_URL.rstrip("/") + url
        safe_name = file_name.replace("]", "") .replace("[", "")
        expires = info.get("expiresInSeconds")
        tail = f"（{expires} 秒内有效）" if expires else ""
        return f"已生成《{safe_name}》的原文件下载链接{tail}：\n\n[下载 {safe_name}]({absolute})"

    if tool == "course.manage_list":
        courses = _items(data)
        args = action.get("args") or {}
        keyword = str(args.get("keyword") or "").strip()
        want = str(args.get("status") or "").strip().upper()
        if not courses:
            if keyword:
                return f"我管理的课程里没有和《{keyword}》对得上的。说全一点，或者直接说「我管理的课程」看全部。"
            if want == "ARCHIVED":
                return "我管理的课程里没有已归档的课程。"
            return "我管理的课程里还没有课程。"
        labels = {"ACTIVE": "授课中", "ARCHIVED": "已归档"}
        head = "我管理的课程" if not want else f"我管理的{'已归档' if want == 'ARCHIVED' else '授课中'}课程"
        if keyword:
            head += f"（名称含《{keyword}》）"
        lines = [f"{head}共 {len(courses)} 门："]
        for item in courses[:20]:
            name = item.get("courseName") or item.get("name") or "（未命名）"
            status = str(item.get("status") or "").upper()
            state_text = labels.get(status, status or "状态未知")
            lines.append(f"· 《{name}》— {state_text}")
        if len(courses) > 20:
            lines.append(f"…… 还有 {len(courses) - 20} 门")
        if want == "ARCHIVED" or any(
            str(i.get("status") or "").upper() == "ARCHIVED" for i in courses if isinstance(i, dict)
        ):
            lines.append("要恢复某门课，说「恢复课程《课程名》」。")
        return "\n".join(lines)

    if tool == "course.list":
        courses = data or []
        if not courses:
            return "当前账号下还没有课程。要我帮你建一门吗？例如：帮我建一门《数据结构》。"
        lines = [f"当前共有 {len(courses)} 门课程："]
        for item in courses[:20]:
            code = f"（{item.get('courseCode')}）" if item.get("courseCode") else ""
            lines.append(f"· {item.get('courseName') or item.get('name')}{code}")
        if len(courses) > 20:
            lines.append(f"…… 还有 {len(courses) - 20} 门")
        return "\n".join(lines)

    if tool == "class.list":
        classes = _items(data)
        want = str((action.get("args") or {}).get("status") or "").strip().upper()
        where = "已归档的教学班" if want == "ARCHIVED" else "教学班"
        if not classes:
            return (
                f"你名下没有{where}。要恢复的话，先确认它确实归档过。"
                if want == "ARCHIVED"
                else "你名下还没有教学班。"
            )
        lines = [f"你名下有 {len(classes)} 个{where}："]
        for item in classes[:20]:
            size = item.get("studentCount")
            extra = " · ".join(str(item.get(k)) for k in ("grade", "semester") if item.get(k))
            parts = [f"{size} 人"] if size is not None else []
            if extra:
                parts.append(extra)
            suffix = f"（{' · '.join(parts)}）" if parts else ""
            lines.append(f"· {_class_name_of(item)}{suffix}")
        if len(classes) > 20:
            lines.append(f"…… 还有 {len(classes) - 20} 个")
        return "\n".join(lines)

    if tool == "activity.list":
        items = _items(data)
        # 列表接口不支持按课程过滤：用户点名了课程时如实说明是全部活动里挑的
        act_course = state.get("courseName") or action.get("args", {}).get("courseName") or ""
        note = f"（教研活动列表不按课程过滤，以下是全部活动；课程组是《{act_course}》）" if act_course else ""
        if not items:
            return (
                f"{note}还没有教研活动。要建一个吗？例如：创建教研活动《秋季公开课研讨》，"
                "类型公开课，时间 2026-12-10 15:00，内容是 一起研讨公开课设计。"
            )
        lines = [f"{note}共 {len(items)} 个教研活动："]
        for item in items[:20]:
            parts = [
                str(item.get("typeName") or item.get("type") or ""),
                _short_time(item.get("activityTime")),
                str(item.get("location") or ""),
                _activity_status_label(item.get("statusName") or item.get("status")),
            ]
            suffix = " · ".join(p for p in parts if p)
            lines.append(f"· 《{item.get('title') or '（无标题）'}》" + (f"（{suffix}）" if suffix else ""))
        if len(items) > 20:
            lines.append(f"…… 还有 {len(items) - 20} 个")
        return "\n".join(lines)

    if tool == "activity.detail":
        info = data if isinstance(data, dict) else {}
        title = info.get("title") or state.get("activityTitle") or "这个活动"
        parts = [
            str(info.get("typeName") or info.get("type") or ""),
            _short_time(info.get("activityTime")),
            str(info.get("location") or ""),
            _activity_status_label(info.get("statusName") or info.get("status")),
        ]
        if info.get("currentParticipants") is not None or info.get("maxParticipants") is not None:
            parts.append(f"报名 {info.get('currentParticipants') or 0}/{info.get('maxParticipants') or 0}")
        detail = " · ".join(p for p in parts if p)
        return f"教研活动《{title}》" + (f"：{detail}。" if detail else "。")

    if tool == "activity.checkin_stats":
        info = data if isinstance(data, dict) else {}
        title = state.get("activityTitle") or action.get("args", {}).get("activityTitle") or "这个活动"
        total = info.get("totalParticipants") or 0
        checked = info.get("checkedInCount") or 0
        rate = info.get("checkinRate")
        rate_text = ""
        if rate is not None:
            try:
                rate_text = f"，签到率 {round(float(rate) * 100)}%"
            except (TypeError, ValueError):
                rate_text = ""
        return f"教研活动《{title}》已签到 {checked}/{total} 人{rate_text}。"

    if tool in (
        "activity.join",
        "activity.leave",
        "activity.checkin",
        "activity.feedback",
        "activity.discuss",
        "activity.discussion_list",
    ):
        args = action.get("args", {})
        title = (
            state.get("activityTitle")
            or args.get("activityTitle")
            or args.get("title")
            or "这个活动"
        )
        if tool == "activity.join":
            return f"已报名教研活动《{title}》。" + _append_verify(tool, action, data)
        if tool == "activity.leave":
            return f"已退出教研活动《{title}》。" + _append_verify(tool, action, data)
        if tool == "activity.checkin":
            return f"已给教研活动《{title}》签到。" + _append_verify(tool, action, data)
        if tool == "activity.feedback":
            rating = args.get("rating")
            score = f"，评分 {rating} 分" if rating not in (None, 0, "0") else ""
            return f"已提交对教研活动《{title}》的反馈{score}。" + _append_verify(tool, action, data)
        if tool == "activity.discuss":
            return f"已在教研活动《{title}》的讨论区发表评论。" + _append_verify(tool, action, data)
        # discussion_list
        items = [i for i in _items(data) if isinstance(i, dict)]
        if not items:
            return f"教研活动《{title}》的讨论区还没有评论。"
        lines = [f"教研活动《{title}》的讨论区共 {len(items)} 条评论："]
        for item in items[:20]:
            who = item.get("userName") or item.get("teacherName") or item.get("creatorName") or ""
            content = str(item.get("content") or "").strip().replace("\n", " ")
            lines.append(f"· {who + '：' if who else ''}{content[:60]}")
        if len(items) > 20:
            lines.append(f"…… 还有 {len(items) - 20} 条")
        return "\n".join(lines)

    if tool == "forum.create_post":
        args = action.get("args", {})
        info = data if isinstance(data, dict) else {}
        title = state.get("postTitle") or args.get("title") or info.get("title") or "这个帖子"
        audit = str(info.get("auditStatus") or "").upper()
        if audit == "APPROVED":
            head = f"已在论坛发布帖子《{title}》，现在教师和学生都能看到。"
        elif audit == "PENDING":
            head = f"已提交论坛帖子《{title}》，内容风控判定为高风险，需要管理员审核通过后才对外可见。"
        elif audit == "REJECTED":
            head = f"帖子《{title}》被内容风控拦下了，没有发布成功——请在论坛里改一下措辞再发。"
        else:
            # 回读没命中：不能确认到底发没发出去，也不假装已发布。
            head = (
                f"已提交论坛帖子《{title}》，但回读没找到它，状态未知。"
                "请打开论坛核对；如果没看到，就是没发成功，可以再说一次。"
            )
        same = int(info.get("sameTitleCount") or 0)
        if audit in ("APPROVED", "PENDING") and same > 1:
            head += f"（论坛里已有 {same} 条同名帖子，注意别混淆。）"
        return head + _append_verify(tool, action, data)

    if tool == "forum.list_posts":
        items = _items(data)
        keyword = action.get("args", {}).get("keyword")
        where = f"关键词「{keyword}」下" if keyword else "论坛里"
        if not items:
            return f"{where}还没有匹配的帖子。要发一个吗？例如：在论坛发帖《第一次教研活动复盘》：这次公开课……"
        lines = [f"{where}共 {len(items)} 个帖子："]
        for item in items[:20]:
            status = {
                "APPROVED": "已发布",
                "PENDING": "待审核",
                "REJECTED": "未通过",
            }.get(str(item.get("auditStatus") or "").upper(), str(item.get("auditStatus") or ""))
            parts = [status] if status else []
            if item.get("createTime"):
                parts.append(_short_time(item.get("createTime")))
            if item.get("pinned"):
                parts.append("置顶")
            suffix = " · ".join(p for p in parts if p)
            lines.append(f"· 《{item.get('title') or '（无标题）'}》" + (f"（{suffix}）" if suffix else ""))
        if len(items) > 20:
            lines.append(f"…… 还有 {len(items) - 20} 个")
        return "\n".join(lines)

    if tool == "forum.posts_list":
        args = action.get("args", {})
        scope = str(args.get("scope") or "all")
        scope_label = {
            "pending": "待审核",
            "approved": "已通过",
            "rejected": "已驳回",
            "all": "全部",
        }.get(scope, scope)
        items = [i for i in _items(data) if isinstance(i, dict)]
        if not items:
            return f"论坛帖子审核列表（{scope_label}）里没有帖子。"
        status_label = {"PENDING": "待审核", "APPROVED": "已通过", "REJECTED": "已驳回"}
        lines = [f"论坛帖子审核列表（{scope_label}）共 {len(items)} 条："]
        for item in items[:20]:
            status = status_label.get(
                str(item.get("auditStatus") or "").upper(), str(item.get("auditStatus") or "")
            )
            who = item.get("authorName") or item.get("authorId") or ""
            parts = [status] if status else []
            if item.get("pinned"):
                parts.append("置顶")
            if item.get("createTime"):
                parts.append(_short_time(item.get("createTime")))
            suffix = " · ".join(p for p in parts if p)
            author = f"（{who}）" if who else ""
            lines.append(
                f"· 帖子 {item.get('id')}《{item.get('title') or '（无标题）'}》{author}"
                + (f"（{suffix}）" if suffix else "")
            )
        if len(items) > 20:
            lines.append(f"…… 还有 {len(items) - 20} 条")
        lines.append("要通过 / 驳回可以说：审核通过论坛帖子《标题》。")
        return "\n".join(lines)

    if tool == "forum.comments_list":
        args = action.get("args", {})
        scope = str(args.get("scope") or "all")
        scope_label = {
            "pending": "待审核",
            "approved": "已通过",
            "rejected": "已驳回",
            "all": "全部",
        }.get(scope, scope)
        items = [i for i in _items(data) if isinstance(i, dict)]
        if not items:
            return f"论坛评论审核列表（{scope_label}）里没有评论。"
        status_label = {"PENDING": "待审核", "APPROVED": "已通过", "REJECTED": "已驳回"}
        lines = [f"论坛评论审核列表（{scope_label}）共 {len(items)} 条："]
        for item in items[:20]:
            status = status_label.get(str(item.get("auditStatus") or "").upper(), str(item.get("auditStatus") or ""))
            who = item.get("authorName") or item.get("authorId") or ""
            content = str(item.get("content") or "").strip().replace("\n", " ")
            suffix = f"（{status}）" if status else ""
            lines.append(f"· 评论 {item.get('id')} {who}：{content[:40]}{suffix}")
        if len(items) > 20:
            lines.append(f"…… 还有 {len(items) - 20} 条")
        lines.append("要通过 / 驳回可以说：审核通过论坛评论 12。")
        return "\n".join(lines)

    if tool == "forum.comment_audit":
        args = action.get("args", {})
        verdict = "驳回" if str(args.get("status") or "").upper() == "REJECTED" else "通过"
        return f"已{verdict}论坛评论 #{args.get('id')}。" + _append_verify(tool, action, data)

    if tool in ("forum.audit", "forum.pin", "forum.cancel_pin"):
        args = action.get("args", {})
        info = data if isinstance(data, dict) else {}
        title = info.get("title") or args.get("postTitle") or "这条帖子"
        status = str(info.get("auditStatus") or "").upper()
        verified = info.get("verified")
        if verified is False:
            note = info.get("note") or "回读没对上"
            return f"审核请求已发给论坛，但回读没确认到《{title}》的最新状态（{note}）。请打开论坛核对。" + _append_verify(tool, action, data)
        if tool == "forum.cancel_pin":
            head = f"已取消帖子《{title}》的置顶。"
        elif tool == "forum.audit" and status == "REJECTED":
            head = f"已驳回帖子《{title}》，作者会在论坛看到审核结果。"
        elif args.get("pin"):
            head = f"已通过帖子《{title}》的审核，并置顶 {args.get('pinDays') or 1} 天。"
        else:
            head = f"已通过帖子《{title}》的审核，现在教师和学生都能看到。"
        if info.get("pinned"):
            head += "（回读确认：当前处于置顶状态）"
        return head + _append_verify(tool, action, data)

    if tool in ("forum.delete_post", "forum.delete_comment"):
        args = action.get("args", {})
        info = data if isinstance(data, dict) else {}
        if tool == "forum.delete_post":
            title = args.get("postTitle") or "这条帖子"
            if info.get("deleted") is True:
                return f"已删除论坛帖子《{title}》，关联评论也一并删掉了。" + _append_verify(tool, action, data)
            note = info.get("note")
            return (
                f"删除请求已发给论坛，但没回读确认《{title}》已经消失"
                + (f"（{note}）" if note else "（回读时还能看到）")
                + "。请打开论坛核对。"
                + _append_verify(tool, action, data)
            )
        content = str(args.get("commentContent") or "")[:30]
        if info.get("deleted") is True:
            return f"已删除帖子《{args.get('postTitle') or ''}》下的评论「{content}」。" + _append_verify(tool, action, data)
        note = info.get("note")
        return (
            f"删除请求已发给论坛，但没回读确认评论已消失" + (f"（{note}）" if note else "") + "。请打开帖子核对。"
            + _append_verify(tool, action, data)
        )

    if tool == "forum.comment":
        args = action.get("args", {})
        info = data if isinstance(data, dict) else {}
        title = args.get("postTitle") or "帖子"
        audit = str(info.get("auditStatus") or "").upper()
        if info.get("verified") is False:
            note = info.get("note") or "回读没找到这条评论"
            return f"评论已提交到《{title}》，但回读没确认到（{note}）。请打开帖子核对。" + _append_verify(tool, action, data)
        if audit == "PENDING":
            tail = "评论内容被判定为高风险，需要管理员审核后才显示。"
        elif audit == "REJECTED":
            tail = "评论被内容风控拦下了，没有显示——请改一下措辞再发。"
        else:
            tail = "评论已显示在帖子里。"
        return f"已在帖子《{title}》下发表评论「{str(args.get('content') or '')[:30]}」。{tail}" + _append_verify(tool, action, data)

    if tool == "forum.like":
        info = data if isinstance(data, dict) else {}
        title = action.get("args", {}).get("postTitle") or "帖子"
        if info.get("verified") is False:
            return f"点赞请求已发出去，但没拿到结果。请打开帖子《{title}》核对。"
        liked = info.get("liked")
        return (
            f"已给帖子《{title}》点赞。" if liked else f"已取消对帖子《{title}》的点赞。"
        ) + _append_verify(tool, action, data)

    if tool.startswith("notice.") and tool != "notice.lookup":
        args = action.get("args", {})
        info = data if isinstance(data, dict) else {}
        title = info.get("title") or args.get("noticeTitle") or args.get("title") or "这条公告"
        status = str(info.get("status") or "").upper()
        verified = info.get("verified")
        if verified is False:
            note = info.get("note") or "回读没对上"
            return f"公告操作已提交，但回读没确认到《{title}》的最新状态（{note}）。请打开公告板核对。" + _append_verify(tool, action, data)
        if tool == "notice.delete":
            return f"已删除公告《{title}》，回读确认公告板里已经没有它了。" + _append_verify(tool, action, data)
        if tool == "notice.publish":
            if status == "PUBLISHED":
                return f"已发布公告《{title}》，面向对象是 {args.get('targetUser') or '全部用户'}。" + _append_verify(tool, action, data)
            return f"发布请求已提交，但回读显示《{title}》仍是 {status or '未知'} 状态，请打开公告板核对。"
        if tool == "notice.withdraw":
            if status == "WITHDRAWN":
                return f"已撤回公告《{title}》，学生和教师端不再显示。" + _append_verify(tool, action, data)
            return f"撤回请求已提交，但回读显示《{title}》仍是 {status or '未知'} 状态，请打开公告板核对。"
        if tool == "notice.pin":
            top = info.get("isTop")
            return (
                f"已置顶公告《{title}》。" if top else f"已取消公告《{title}》的置顶。"
            ) + _append_verify(tool, action, data)
        if tool == "notice.update":
            return f"已更新公告《{title}》的内容，回读确认它在公告板里。" + _append_verify(tool, action, data)
        # notice.create
        tip = "目前是草稿状态，学生和教师还看不到；说「发布公告《…》」就能上线。" if status in ("DRAFT", "") else f"当前状态：{status}。"
        return f"已新建公告《{title}》。{tip}" + _append_verify(tool, action, data)

    if tool == "ai-resource.review":
        args = action.get("args", {})
        info = data if isinstance(data, dict) else {}
        doc = info.get("documentName") or args.get("documentName") or "这份资源"
        status = str(info.get("status") or "").upper()
        if info.get("verified") is False:
            return f"审核请求已提交，但回读没确认《{doc}》的最新状态。请打开课程资源页核对。" + _append_verify(tool, action, data)
        if status == "READY":
            head = f"已通过《{doc}》的审核，学生现在就能检索到它。"
        elif status == "REJECTED":
            head = f"已驳回《{doc}》，学生检索不到；作者可以在课程资源页看到审核意见。"
        else:
            head = f"审核请求已提交，《{doc}》当前状态是 {status or '未知'}。"
        return head + _append_verify(tool, action, data)

    if tool == "ai-resource.reindex":
        info = data if isinstance(data, dict) else {}
        doc = action.get("args", {}).get("documentName") or "这份资源"
        chunks = info.get("reindexedChunks")
        if info.get("verified") is False:
            return f"重建索引请求已提交，但没拿到结果。请稍后打开课程资源页核对《{doc}》的切块数。"
        return f"已重建《{doc}》的向量索引，共 {chunks} 个文本块。" + _append_verify(tool, action, data)

    if tool == "question.review_pending":
        items = [i for i in _items(data) if isinstance(i, dict)]
        name = state.get("courseName") or action.get("args", {}).get("courseName") or ""
        if not items:
            return f"《{name}》题库里没有待批改的主观题作答。"
        lines = [f"《{name}》题库里有 {len(items)} 条待批改的主观题作答："]
        for item in items[:20]:
            stem = str(item.get("stem") or item.get("title") or "")[:40]
            lines.append(
                f"· 作答 {item.get('id')}（{item.get('nickname') or item.get('studentId')}）{stem}"
            )
        lines.append("要打分可以说：批改题库作答 12 给 8 分。")
        return "\n".join(lines)

    if tool == "question.review_attempt":
        info = data if isinstance(data, dict) else {}
        args = action.get("args", {})
        return f"已给题库作答 {args.get('id')} 打 {args.get('score')} 分。回读状态：{info.get('reviewStatus') or '已提交'}。"

    if tool == "question.parse_document":
        items = [i for i in _items(data) if isinstance(i, dict)]
        if not items:
            return "这份文档里没识别出题目。确认格式：题号开头、选项 A/B/C/D、答案行以「答案：」开头。"
        lines = [f"解析到 {len(items)} 道题（只是预览，还没入库）："]
        for index, item in enumerate(items[:10], start=1):
            lines.append(f"{index}. {str(item.get('stem') or item.get('title') or '')[:50]}")
        if len(items) > 10:
            lines.append(f"…… 还有 {len(items) - 10} 道")
        lines.append("确认无误后说「把题库文档导入《课程》」就会落库。")
        return "\n".join(lines)

    if tool == "question.import_document":
        info = data if isinstance(data, dict) else {}
        count = info.get("imported") or 0
        name = state.get("courseName") or action.get("args", {}).get("courseName") or ""
        return f"已把题库文档导入《{name}》，新增 {count} 道题，状态为已发布。" + _append_verify(tool, action, data)

    if tool in ("quiz.create", "quiz.publish", "quiz.archive", "quiz.delete", "quiz.update"):
        args = action.get("args", {})
        info = data if isinstance(data, dict) else {}
        title = info.get("title") or args.get("quizTitle") or args.get("title") or "这场测验"
        status = str(info.get("status") or "").upper()
        if tool == "quiz.delete":
            if info.get("deleted") is True:
                return f"已删除章节测验《{title}》，回读确认它已经不在了。" + _append_verify(tool, action, data)
            return f"删除请求已提交，但回读没确认《{title}》已经消失，请打开课程页核对。" + _append_verify(tool, action, data)
        if info.get("verified") is False:
            note = info.get("note")
            return f"操作已提交，但回读没确认《{title}》的最新状态" + (f"（{note}）" if note else "") + "。请打开课程页核对。"
        if tool == "quiz.create":
            return f"已创建章节测验草稿《{title}》（ID {info.get('quizId') or ''}）。组好题后说「发布章节测验《{title}》」。" + _append_verify(tool, action, data)
        if tool == "quiz.publish":
            return f"已发布章节测验《{title}》，学生现在能看到。" + _append_verify(tool, action, data)
        if tool == "quiz.archive":
            return f"已归档章节测验《{title}》，学生端不再显示。" + _append_verify(tool, action, data)
        return f"已更新章节测验《{title}》，当前状态 {status or 'DRAFT'}。" + _append_verify(tool, action, data)

    if tool == "quiz.review_pending":
        items = [i for i in _items(data) if isinstance(i, dict)]
        name = state.get("courseName") or action.get("args", {}).get("courseName") or ""
        if not items:
            return f"《{name}》没有待批改的章节测验 / 考试主观题。"
        lines = [f"《{name}》有 {len(items)} 条待批改的主观题答卷："]
        for item in items[:20]:
            max_score = item.get("maxScore")
            limit = f"（满分 {max_score}）" if max_score is not None else ""
            lines.append(
                f"· 答卷 {item.get('answerId')}（{item.get('studentName') or item.get('studentId')}）"
                f"{str(item.get('quizTitle') or '')} · {str(item.get('stem') or '')[:30]}{limit}"
            )
        first = items[0].get("answerId")
        lines.append(f"要打分可以说：批改《{name}》答卷 {first} 给 8 分。")
        return "\n".join(lines)

    if tool == "quiz.review_answer":
        info = data if isinstance(data, dict) else {}
        args = action.get("args", {})
        return (
            f"已给答卷 {args.get('answerId')} 打 {args.get('score')} 分"
            + (f"，本次总分 {info.get('totalScore')}" if info.get("totalScore") is not None else "")
            + "。"
            + _append_verify(tool, action, data)
        )

    if tool == "assignment.batch_review":
        info = data if isinstance(data, dict) else {}
        args = action.get("args", {})
        count = info.get("reviewed") or len(args.get("submissionIds") or [])
        return f"已给作业《{args.get('assignmentTitle') or ''}》的 {count} 条提交统一打 {args.get('score')} 分，每条都会通知学生。" + _append_verify(tool, action, data)

    if tool == "assignment.remind":
        info = data if isinstance(data, dict) else {}
        args = action.get("args", {})
        return (
            f"已提醒作业《{args.get('assignmentTitle') or ''}》未提交的学生："
            f"应交 {info.get('total')} 人，已交 {info.get('submitted')} 人，实际催交 {info.get('reminded')} 人。"
            + _append_verify(tool, action, data)
        )

    if tool == "student.submit_assignment":
        info = data if isinstance(data, dict) else {}
        args = action.get("args", {})
        title = info.get("title") or args.get("assignmentTitle") or "这份作业"
        if info.get("verified"):
            return f"已提交作业《{title}》，回读确认你的提交状态已更新。" + _append_verify(tool, action, data)
        return f"提交请求已发出，但回读没确认《{title}》的提交状态。请打开作业页核对。" + _append_verify(tool, action, data)

    if tool == "student.exam_start":
        info = data if isinstance(data, dict) else {}
        args = action.get("args", {})
        title = args.get("examTitle") or info.get("title") or "这场考试"
        count = info.get("questionCount") or 0
        attempt = info.get("attemptId")
        if not attempt:
            return f"考试《{title}》没能开始（没拿到答卷 id）。请稍后再试，或去考试页直接作答。"
        questions = state.get("_examQuestions") or []
        lines = [f"已开始考试《{title}》，共 {count} 道题。按「1.A 2.B」的格式发答案，我帮你提交。"]
        for index, item in enumerate(sorted(questions, key=lambda q: int(q.get("sortOrder") or q.get("id") or 0))[:10], start=1):
            stem = str(item.get("stem") or item.get("title") or "")[:50]
            options = str(item.get("options") or "")
            lines.append(f"{index}. {stem}" + (f"（{options}）" if options else ""))
        if len(questions) > 10:
            lines.append(f"…… 还有 {len(questions) - 10} 道")
        return "\n".join(lines)

    if tool == "student.exam_submit":
        info = data if isinstance(data, dict) else {}
        args = action.get("args", {})
        title = args.get("examTitle") or "这场考试"
        score = info.get("score")
        status = str(info.get("status") or "").upper()
        head = f"已提交考试《{title}》的答卷。"
        if status == "PENDING_REVIEW":
            head += "客观题已自动判分，主观题等老师批改。"
        elif score is not None:
            head += f"本次得分 {score}。"
        elif status:
            head += f"答卷状态：{status}。"
        return head + _append_verify(tool, action, data)

    if tool in ("student.favorite", "student.unfavorite"):
        args = action.get("args", {})
        course = state.get("courseName") or args.get("courseName") or ""
        title = state.get("questionTitle") or args.get("questionTitle") or ""
        where = f"《{course}》" if course else "题库"
        target = f"题目《{title}》" if title else "这道题"
        if tool == "student.favorite":
            return f"已收藏{where}里的{target}。" + _append_verify(tool, action, data)
        return f"已取消收藏{where}里的{target}。" + _append_verify(tool, action, data)

    if tool == "student.favorites":
        args = action.get("args", {})
        course = state.get("courseName") or args.get("courseName") or ""
        items = [i for i in _items(data) if isinstance(i, dict)]
        if not items:
            return f"《{course}》下还没有收藏的题目。" if course else "你还没有收藏任何题目。"
        lines = [f"《{course}》共收藏 {len(items)} 道题："] if course else [f"你共收藏 {len(items)} 道题："]
        for item in items[:20]:
            title = str(item.get("title") or item.get("stem") or f"题目{item.get('id')}")
            chapter = str(item.get("chapter") or "").strip()
            suffix = f"（{chapter}）" if chapter else ""
            lines.append(f"· {title}{suffix}")
        if len(items) > 20:
            lines.append(f"…… 还有 {len(items) - 20} 道")
        return "\n".join(lines)

    if tool == "student.submit_practice":
        info = data if isinstance(data, dict) else {}
        args = action.get("args", {})
        title = state.get("questionTitle") or args.get("questionTitle") or "这道题"
        label = f"题目《{title}》" if not str(title).startswith("这道") else title
        analysis = str(info.get("analysis") or "").strip().replace("\n", " ")
        if info.get("pendingReview") or info.get("correct") is None:
            text = f"已提交{label}的作答，主观题等老师批改。"
        elif info.get("correct"):
            text = f"答对了：{label}。"
        else:
            ref = info.get("referenceAnswer")
            text = f"答错了：{label}。"
            if ref not in (None, ""):
                text += f"参考答案：{ref}。"
        if analysis:
            text += f"\n解析：{analysis[:200]}"
        return text + _append_verify(tool, action, data)

    if tool in ("exam.update", "exam.delete"):
        args = action.get("args", {})
        info = data if isinstance(data, dict) else {}
        title = info.get("title") or args.get("examTitle") or "这场考试"
        if tool == "exam.delete":
            if info.get("deleted") is True:
                return f"已删除考试《{title}》，回读确认它已经不在了。" + _append_verify(tool, action, data)
            return f"删除请求已提交，但回读没确认《{title}》已经消失，请打开课程页核对。" + _append_verify(tool, action, data)
        if info.get("verified") is False:
            return f"修改请求已提交，但回读没确认《{title}》的最新状态，请打开课程页核对。" + _append_verify(tool, action, data)
        return f"已修改考试《{title}》的草稿设置（题目保持不变）。" + _append_verify(tool, action, data)

    if tool == "ai-resource.upload":
        args = action.get("args", {})
        info = data if isinstance(data, dict) else {}
        doc = info.get("documentName") or args.get("title") or args.get("fileName") or "这份资料"
        course_name = state.get("courseName") or args.get("courseName") or ""
        where = f"《{course_name}》" if course_name else ""
        status = str(info.get("status") or "").upper()
        if status == "READY":
            tail = "已审核通过，学生现在就能检索到。"
        elif status == "REJECTED":
            tail = "审核没通过，学生检索不到，建议换一份或联系管理员。"
        else:
            tail = "目前是待审核状态，审核通过前学生检索不到。"
        chunks = info.get("chunkCount")
        detail = f"（抽出 {info.get('textLength')} 字、切成 {chunks} 块）" if chunks else ""
        return f"已把《{doc}》上传到{where}课程资源{detail}。{tail}" + _append_verify(tool, action, data)

    if tool == "ai-resource.list":
        items = _items(data)
        course_name = state.get("courseName") or action.get("args", {}).get("courseName") or ""
        where = f"《{course_name}》" if course_name else ""
        if not items:
            return f"{where}课程资源里还没有文档。要传一份吗？例如：把《数据结构讲义.pdf》上传到《数据结构演示课》的课程资源。"
        lines = [f"{where}课程资源共 {len(items)} 份文档："]
        for item in items[:20]:
            status = {
                "READY": "已就绪",
                "PENDING_REVIEW": "待审核",
                "REJECTED": "未通过",
            }.get(str(item.get("status") or "").upper(), str(item.get("status") or ""))
            parts = [status] if status else []
            if item.get("chunkCount"):
                parts.append(f"{item.get('chunkCount')} 块")
            suffix = " · ".join(p for p in parts if p)
            lines.append(f"· 《{item.get('documentName') or '（无名称）'}》" + (f"（{suffix}）" if suffix else ""))
        if len(items) > 20:
            lines.append(f"…… 还有 {len(items) - 20} 份")
        return "\n".join(lines)

    if tool == "research.list":
        items = _items(data)
        r_course = state.get("courseName") or action.get("args", {}).get("courseName") or ""
        r_where = f"《{r_course}》课程组下" if r_course else "当前课程组下"
        if not items:
            return f"{r_where}还没有教研任务。要建一个吗？例如：创建教研任务《集体备课》，类型 RESEARCH，描述是 集体备下周的课。"
        lines = [f"{r_where}共 {len(items)} 个教研任务："]
        for item in items[:20]:
            parts = [str(item.get("type") or ""), str(item.get("status") or "")]
            if item.get("dueAt"):
                parts.append(f"截止 {_short_time(item.get('dueAt'))}")
            suffix = " · ".join(p for p in parts if p)
            lines.append(f"· 《{item.get('title') or '（无标题）'}》" + (f"（{suffix}）" if suffix else ""))
        if len(items) > 20:
            lines.append(f"…… 还有 {len(items) - 20} 个")
        return "\n".join(lines)

    if tool == "question.list":
        items = _items(data)
        name = state.get("courseName") or action.get("args", {}).get("courseName") or ""
        where = f"《{name}》" if name else ""
        if not items:
            return f"{where}题库里还没有题。要加一道吗？例如：在{where or '《课程》'}题库里加一道判断题，题干是 …，参考答案是 对。"
        type_names = {
            "SINGLE_CHOICE": "单选",
            "MULTIPLE_CHOICE": "多选",
            "JUDGMENT": "判断",
            "FILL": "填空",
            "TEXT": "简答",
        }
        lines = [f"{where}题库共 {len(items)} 道题："]
        for index, item in enumerate(items[:20], start=1):
            kind = type_names.get(str(item.get("questionType") or ""), str(item.get("questionType") or ""))
            status = "已发布" if item.get("status") == "PUBLISHED" else str(item.get("status") or "")
            stem = str(item.get("stem") or item.get("title") or "")
            suffix = " · ".join(p for p in (kind, status) if p)
            lines.append(f"{index}. {stem}" + (f"（{suffix}）" if suffix else ""))
        if len(items) > 20:
            lines.append(f"…… 还有 {len(items) - 20} 道")
        return "\n".join(lines)

    if tool == "class.detail":
        info = data if isinstance(data, dict) else {}
        name = _class_name_of(info) or state.get("className") or action.get("args", {}).get("className", "")
        parts = []
        if info.get("studentCount") is not None:
            parts.append(f"{info['studentCount']} 名学生")
        for key, label in (("grade", "年级"), ("semester", "学期"), ("inviteCode", "邀请码")):
            if info.get(key):
                parts.append(f"{label} {info[key]}")
        course = f"课程 ID {info['courseId']}" if info.get("courseId") else ""
        detail = " · ".join([p for p in [course, *parts] if p])
        return f"教学班《{name}》：{detail}。"

    if tool in ("class.students", "student.list"):
        items = [i for i in _items(data) if isinstance(i, dict)]
        name = state.get("className") or action.get("args", {}).get("className", "")
        if not items:
            return "你名下还没有学生。" if tool == "student.list" else f"教学班《{name}》里还没有学生。"
        names = [str(i.get("nickname") or i.get("username") or f"学生{index}") for index, i in enumerate(items, start=1)]
        if tool == "student.list":
            return f"你名下共 {len(items)} 名学生：" + "、".join(names[:30]) + ("。" if len(items) <= 30 else " 等。")
        return f"教学班《{name}》共 {len(items)} 名学生：" + "、".join(names[:30]) + ("。" if len(items) <= 30 else " 等。")

    if tool == "courseware.delete":
        info = data if isinstance(data, dict) else {}
        title = state.get("coursewareTitle") or action.get("args", {}).get("coursewareTitle") or action.get("args", {}).get("title") or ""
        course_name = state.get("courseName") or action.get("args", {}).get("courseName", "")
        deleted = info.get("deleted") is True
        tail = "已回读确认：该课件不再出现在课程里。" if deleted else "已发出删除请求，但回读时还看到它，建议刷新课程页核对一下。"
        return f"已删除课程《{course_name}》下的课件《{title}》。{tail}"

    if tool == "workbench.class_list":
        items = [i for i in _items(data) if isinstance(i, dict)]
        if not items:
            return "你工作台里还没有班级。说「在工作台建一个班叫高一(3)班」就能建一个。"
        lines = [f"工作台里共有 {len(items)} 个班："]
        for item in items[:20]:
            bits = []
            if item.get("headTeacher"):
                bits.append("班主任班")
            if item.get("room"):
                bits.append(str(item["room"]))
            count = item.get("studentCount")
            if count is not None:
                bits.append(f"{count} 人")
            suffix = f"（{' · '.join(bits)}）" if bits else ""
            lines.append(f"· {item.get('name')}{suffix}")
        if len(items) > 20:
            lines.append(f"…… 还有 {len(items) - 20} 个")
        return "\n".join(lines)

    if tool == "workbench.student_list":
        items = [i for i in _items(data) if isinstance(i, dict)]
        name = state.get("className") or action.get("args", {}).get("className", "")
        if not items:
            return f"工作台班级《{name}》里还没有学生。"
        names = [
            f"{i.get('name')}（{i.get('studentNo')}）" if i.get("studentNo") else str(i.get("name"))
            for i in items[:40]
        ]
        return f"工作台班级《{name}》共 {len(items)} 名学生：" + "、".join(names) + ("。" if len(items) <= 40 else " 等。")

    if tool == "workbench.class_overview":
        return _reply_workbench_overview(state, action, data)

    if tool == "assignment.update":
        info = data if isinstance(data, dict) else {}
        args = action.get("args", {})
        title = state.get("assignmentTitle") or args.get("assignmentTitle") or "这份作业"
        verified = isinstance(info, dict) and info.get("verified")
        tail = "已回读确认。" if verified else "已写入，但回读时没对上，建议去作业页核对一下。"
        return f"已修改作业《{title}》。{tail}" + _append_verify(tool, action, data)

    if tool == "assignment.delete":
        args = action.get("args", {})
        info = data if isinstance(data, dict) else {}
        title = state.get("assignmentTitle") or args.get("assignmentTitle") or "这份作业"
        if info.get("verified"):
            tail = "已回读确认列表里没有它了。"
        elif info.get("deleted") is False:
            tail = "已提交删除，但回读列表里还能看到它，建议去作业页核对一下。"
        else:
            tail = "已提交删除。"
        return f"已删除作业《{title}》（软删除，发布范围一并清除）。{tail}" + _append_verify(tool, action, data)

    if tool == "exam.create":
        args = action.get("args", {})
        exam_title = state.get("examTitle") or args.get("examTitle") or args.get("examName") or "这场考试"
        course_name = state.get("courseName") or args.get("courseName", "")
        # questions 是发请求时才组装出来的，动作参数里留的是 questionIds（真实题目 id）
        questions = args.get("questions") or args.get("questionIds")
        q_count = len(questions) if isinstance(questions, (list, tuple)) else 0
        head = f"已在课程《{course_name}》下创建考试《{exam_title}》（草稿）。"
        if q_count:
            head += f"已从题库组了 {q_count} 道题。"
        else:
            head += "题目还是空的，去考试页从题库里选几道已发布的题加进去。"
        head += " 草稿不会影响学生，发布才会通知。"
        return head + _append_verify(tool, action, data)

    if tool == "exam.publish":
        args = action.get("args", {})
        exam_title = state.get("examTitle") or args.get("examTitle") or args.get("examName") or "这场考试"
        course_name = state.get("courseName") or args.get("courseName", "")
        head = f"已发布课程《{course_name}》下的考试《{exam_title}》。"
        return head + "相关学生已收到站内通知。" + _append_verify(tool, action, data)

    if tool == "exam.archive":
        args = action.get("args", {})
        info = data if isinstance(data, dict) else {}
        title = state.get("examTitle") or args.get("examTitle") or "这场考试"
        if info.get("verified") is False:
            status = info.get("status") or "未知"
            return (
                f"归档请求已提交，但回读没确认《{title}》已经归档（当前状态：{status}），"
                "请去课程页核对。" + _append_verify(tool, action, data)
            )
        return (
            f"已归档考试《{title}》，学生端不再显示。"
            "后端没有恢复端点，归档后不能编辑或删除。" + _append_verify(tool, action, data)
        )

    if tool in ("class.create", "class.update", "class.archive", "class.restore"):
        args = action.get("args", {})
        name = state.get("className") or args.get("className") or "这个教学班"
        course_name = state.get("courseName") or args.get("courseName", "")
        if tool == "class.create":
            head = f"已在课程《{course_name}》下建好教学班《{name}》。"
        elif tool == "class.update":
            new_name = args.get("newClassName") or args.get("className") or name
            head = f"已把教学班《{name}》改名为《{new_name}》。"
        elif tool == "class.restore":
            head = f"已恢复教学班《{name}》，它重新出现在默认列表（ACTIVE）里了。"
        else:
            head = f"已归档教学班《{name}》，默认列表（ACTIVE）里看不到它了；学生关系保留。"
        return head + _append_verify(tool, action, data)

    if tool in ("question.review", "question.archive"):
        args = action.get("args", {})
        info = data if isinstance(data, dict) else {}
        course_name = state.get("courseName") or args.get("courseName", "")
        q_title = state.get("questionTitle") or args.get("questionTitle") or info.get("title") or "这道题"
        status = str(info.get("status") or "").upper()
        if info.get("verified") is False:
            return (
                f"题库操作已提交，但回读没确认《{q_title}》的最新状态（当前 {status or '未知'}）。"
                "请打开课程页的题库核对。" + _append_verify(tool, action, data)
            )
        if tool == "question.archive":
            head = (
                f"已归档课程《{course_name}》题库里的题目《{q_title}》（status=ARCHIVED），"
                "学生题库里不再出现；需要恢复可以再「审核通过」它。"
            )
        elif str(args.get("action") or "").upper() == "REJECT":
            head = (
                f"已驳回课程《{course_name}》题库里的题目《{q_title}》（status=REJECTED），"
                "教师能在题库里看到审核意见。"
            )
        else:
            head = (
                f"已通过课程《{course_name}》题库里的题目《{q_title}》的审核"
                "（status=PUBLISHED），学生现在可以练到。"
            )
        return head + _append_verify(tool, action, data)

    if tool in ("question.create", "question.update", "question.delete"):
        args = action.get("args", {})
        course_name = state.get("courseName") or args.get("courseName", "")
        info = data if isinstance(data, dict) else {}
        q_title = state.get("questionTitle") or args.get("questionTitle") or info.get("title") or "这道题"
        if tool == "question.create":
            q_id = info.get("questionId") if info.get("questionId") is not None else data
            head = f"已在课程《{course_name}》的题库里新增题目《{q_title}》（ID {q_id}），状态 PUBLISHED，学生可见。"
        elif tool == "question.update":
            head = f"已修改课程《{course_name}》题库里的题目《{q_title}》，状态回到 PUBLISHED。"
        else:
            deleted = info.get("deleted") is True
            tail = "已回读确认：题库里看不到它了。" if deleted else "已提交删除，但回读时还能看到它，建议去课程页的题库核对一下。"
            head = f"已删除课程《{course_name}》题库里的题目《{q_title}》（软删除：status=DELETED，作业 / 测验 / 答题记录里的历史引用不受影响）。{tail}"
            return head + _append_verify(tool, action, data)
        verified = isinstance(info, dict) and info.get("verified")
        tail = "已回读确认出现在题库里。" if verified else "已写入，但回读时没在题库里看到它，建议去课程页核对一下。"
        return head + tail + _append_verify(tool, action, data)

    if tool == "class.parse_roster":
        info = data if isinstance(data, dict) else {}
        students = [s for s in (info.get("students") or []) if isinstance(s, dict)]
        total = info.get("total") if info.get("total") is not None else len(students)
        skipped = info.get("skipped") or 0
        if not students:
            return f"名单文件里没有解析出学生（共 {total} 条，跳过 {skipped} 条）。请检查表头是否有「学号」。"
        lines = [f"名单文件解析出 {total} 名学生（跳过 {skipped} 条）："]
        for item in students[:10]:
            lines.append(f"· {item.get('studentNumber')}{('（' + str(item.get('name')) + '）') if item.get('name') else ''}")
        if len(students) > 10:
            lines.append(f"…… 还有 {len(students) - 10} 人")
        lines.append("确认后我会把这些学号加进教学班。")
        return "\n".join(lines)

    if tool in ("class.add_students", "class.remove_student"):
        args = action.get("args", {})
        name = state.get("className") or args.get("className") or "这个教学班"
        if tool == "class.add_students":
            numbers = args.get("studentNumbers") or []
            names = args.get("studentNames") or []
            if numbers:
                who = f"学号 {'、'.join(str(n) for n in numbers)} 的学生"
            elif names:
                who = f"{'、'.join(str(n) for n in names)}"
            else:
                who = "学生"
            head = f"已把{who}加进教学班《{name}》。"
        else:
            who = args.get("studentName") or "该学生"
            head = f"已把{who}移出教学班《{name}》。学生账号和课程学习记录都还在，只是不再属于这个班。"
        return head + _append_verify(tool, action, data)

    if tool in ("activity.create", "activity.update", "activity.cancel", "activity.archive"):
        args = action.get("args", {})
        info = data if isinstance(data, dict) else {}
        title = state.get("activityTitle") or args.get("activityTitle") or args.get("title") or "这个活动"
        course_name = state.get("courseName") or args.get("courseName", "")
        verified = isinstance(info, dict) and info.get("verified")
        tail = "已回读确认。" if verified else "已写入，但回读时没对上，建议去活动页核对一下。"
        if tool == "activity.create":
            head = f"已创建教研活动《{title}》。"
            if course_name:
                head = f"已在课程《{course_name}》下创建教研活动《{title}》。"
            # 后端：带课程组 / 教学班的内部活动直接 APPROVED，公开活动落 PENDING 等管理员审核
            status = str(info.get("status") or "")
            if status == "PENDING":
                head += "（状态 PENDING：公开活动要管理员审核通过后才对外可见）"
            elif status == "APPROVED":
                head += "（状态 APPROVED，已可直接报名）"
            return head + tail + _append_verify(tool, action, data)
        if tool == "activity.update":
            return f"已修改教研活动《{title}》。{tail}" + _append_verify(tool, action, data)
        if tool == "activity.cancel":
            return f"已取消教研活动《{title}》（状态 CANCELLED，不再开放报名）。{tail}" + _append_verify(tool, action, data)
        # activity.archive
        return f"已归档教研活动《{title}》（记录保留，不再出现在默认进行中列表）。{tail}" + _append_verify(tool, action, data)

    if tool == "activity.review":
        args = action.get("args", {})
        title = state.get("activityTitle") or args.get("activityTitle") or "这个活动"
        action_value = str(args.get("action") or "")
        if action_value == "reject":
            reason = str(args.get("rejectReason") or "").strip()
            return f"已驳回教研活动《{title}》" + (f"，原因：{reason}" if reason else "") + "，已通知组织者。" + _append_verify(tool, action, data)
        return f"已通过教研活动《{title}》，已通知组织者。" + _append_verify(tool, action, data)

    if tool == "activity.pin":
        args = action.get("args", {})
        title = state.get("activityTitle") or args.get("activityTitle") or "这个活动"
        pinned = bool(args.get("pinned"))
        return f"已{'置顶' if pinned else '取消置顶'}教研活动《{title}》。" + _append_verify(tool, action, data)

    if tool in ("activity.like_discussion", "activity.delete_discussion"):
        args = action.get("args", {})
        discussion_id = args.get("id")
        if tool == "activity.like_discussion":
            return f"已给讨论 #{discussion_id} 点赞。" + _append_verify(tool, action, data)
        return f"已删除讨论 #{discussion_id}（软删除，点赞记录可能还在）。" + _append_verify(tool, action, data)

    if tool in ("research.create", "research.claim", "research.submit", "research.archive"):
        args = action.get("args", {})
        info = data if isinstance(data, dict) else {}
        task_title = state.get("taskTitle") or args.get("taskTitle") or args.get("title") or "这个教研任务"
        course_name = state.get("courseName") or args.get("courseName", "")
        verified = isinstance(info, dict) and info.get("verified")
        tail = "已回读确认。" if verified else "已写入，但回读时没对上，建议去教研任务页核对一下。"
        if tool == "research.create":
            head = f"已创建教研任务《{task_title}》（类型 {args.get('type') or '—'}）。"
            if course_name:
                head = f"已在课程组《{course_name}》下创建教研任务《{task_title}》（类型 {args.get('type') or '—'}）。"
            return head + tail + _append_verify(tool, action, data)
        if tool == "research.claim":
            return f"已认领教研任务《{task_title}》。{tail}" + _append_verify(tool, action, data)
        if tool == "research.submit":
            return f"已给教研任务《{task_title}》提交成果。{tail}" + _append_verify(tool, action, data)
        return f"已归档教研任务《{task_title}》（状态 ARCHIVED，不再开放认领 / 提交）。{tail}" + _append_verify(tool, action, data)

    if tool == "research.submissions":
        items = [i for i in _items(data) if isinstance(i, dict)]
        task_title = state.get("taskTitle") or action.get("args", {}).get("taskTitle") or "这个任务"
        if not items:
            return f"教研任务《{task_title}》下还没有成果记录。"
        status_label = {
            "CLAIMED": "已认领未提交",
            "SUBMITTED": "待评审",
            "APPROVED": "已通过",
            "RETURNED": "已退回",
        }
        lines = [f"教研任务《{task_title}》共有 {len(items)} 条成果记录："]
        for item in items[:20]:
            status = status_label.get(
                str(item.get("status") or "").upper(), str(item.get("status") or "")
            )
            who = item.get("contributorName") or item.get("contributorId") or ""
            content = str(item.get("content") or "").strip().replace("\n", " ")
            suffix = f"（{status}）" if status else ""
            lines.append(f"· #{item.get('id')} {who}：{content[:40]}{suffix}")
        if len(items) > 20:
            lines.append(f"…… 还有 {len(items) - 20} 条")
        lines.append("要通过 / 退回可以说：通过教研任务《任务名》的成果 <成果编号>。")
        return "\n".join(lines)

    if tool == "research.review_result":
        args = action.get("args", {})
        task_title = state.get("taskTitle") or args.get("taskTitle") or "这个任务"
        verdict = "通过" if args.get("approved") else "退回"
        return (
            f"已{verdict}教研任务《{task_title}》的成果 #{args.get('contributionId')}。"
            + _append_verify(tool, action, data)
        )

    if tool == "exam.results":
        info = (data or {}).get("exam") if isinstance(data, dict) else None
        if not info or not isinstance(info, dict):
            return "考试成绩数据没有拿到，建议去考试页核对。"
        title = info.get("examTitle") or state.get("examTitle") or action.get("args", {}).get("examTitle", "这场考试")
        student_count = info.get("studentCount", 0)
        if not student_count:
            return f"考试《{title}》还没有学生提交答卷。"
        head = (
            f"考试《{title}》共 {student_count} 人参与，"
            f"平均 {info.get('average')} 分，最高 {info.get('max')}，最低 {info.get('min')}，"
            f"及格率 {info.get('passRate')}%。"
        )
        lines = [head]

        dist = info.get("distribution") or {}
        if dist:
            dist_parts = [f"{k} 段 {v} 人" for k, v in dist.items() if v]
            lines.append("· 分数段：" + "；".join(dist_parts))

        qstats = info.get("questionStats") or []
        if qstats:
            low = [q for q in qstats if isinstance(q.get("correctRate"), (int, float)) and q["correctRate"] < 60]
            if low:
                worst = sorted(low, key=lambda q: q["correctRate"])[:5]
                bits = [f"第{q.get('sortOrder') or '?'}题 {q.get('correctRate'):.0f}%" for q in worst]
                lines.append("· 正确率偏低的题：" + "；".join(bits))
            else:
                lines.append("· 各题正确率都在 60% 以上。")

        students = [s for s in (info.get("students") or []) if isinstance(s, dict)]
        students.sort(key=lambda s: s.get("percent") or 0, reverse=True)
        if students:
            top = students[:3]
            bits = [f"{s.get('studentId')}（{s.get('percent')}%）" for s in top]
            lines.append("· 最高 3 名：" + "、".join(bits))
        if len(students) > 20:
            lines.append(f"…… 还有 {len(students) - 20} 名学生的详细得分，建议去考试页查看完整名单。")
        return "\n".join(lines) + _append_verify(tool, action, data)

    if tool == "workbench.class_create":
        info = data if isinstance(data, dict) else {}
        name = info.get("name") or action.get("args", {}).get("name", "")
        reply = f"已在你工作台创建班级《{name}》（ID {info.get('id')}，工作台里已有 {info.get('studentCount', 0)} 名学生）。"
        return reply + _append_verify(tool, action, data)

    if tool == "workbench.class_rename":
        info = data if isinstance(data, dict) else {}
        old_name = state.get("className") or action.get("args", {}).get("className", "")
        new_name = info.get("name") or action.get("args", {}).get("name", "")
        room = f"，教室 {info['room']}" if info.get("room") else ""
        reply = f"工作台班级《{old_name}》已改名为《{new_name}》{room}。"
        return reply + _append_verify(tool, action, data)

    if tool == "workbench.student_add":
        info = data if isinstance(data, dict) else {}
        name = state.get("className") or action.get("args", {}).get("className", "")
        rows = [i for i in _items(data) if isinstance(i, dict)]
        added = "、".join(str(i.get("name")) for i in rows) or str(info.get("name") or action.get("args", {}).get("name", ""))
        reply = f"已把 {added} 加到工作台班级《{name}》里。"
        return reply + _append_verify(tool, action, data)

    if tool == "workbench.student_remove":
        info = data if isinstance(data, dict) else {}
        name = state.get("className") or action.get("args", {}).get("className", "")
        student = info.get("name") or state.get("studentName") or action.get("args", {}).get("studentName", "")
        reply = f"已从工作台班级《{name}》移除学生《{student}》。"
        return reply + _append_verify(tool, action, data)

    if tool == "workbench.timetable_set":
        info = data if isinstance(data, dict) else {}
        name = info.get("className") or state.get("className") or action.get("args", {}).get("className", "")
        day = _workbench_day_label(info.get("day") or action.get("args", {}).get("day"))
        period = info.get("period") or action.get("args", {}).get("period", "")
        kind = info.get("kind") or action.get("args", {}).get("kind") or "正课"
        room = f"，教室 {info['room']}" if info.get("room") else ""
        note = f"，备注「{info['note']}」" if info.get("note") else ""
        reply = f"已把《{name}》排到{day}{period}（{kind}{room}{note}）。"
        return reply + _append_verify(tool, action, data)

    if tool == "workbench.timetable_remove":
        info = data if isinstance(data, dict) else {}
        name = info.get("className") or state.get("className") or action.get("args", {}).get("className", "")
        day = _workbench_day_label(info.get("day") or action.get("args", {}).get("day"))
        period = info.get("period") or action.get("args", {}).get("period", "")
        if info.get("removed") is False:
            return f"{day}{period} 本来就没有《{name}》的课，课表没有改动。" + _append_verify(tool, action, data)
        reply = f"已取消《{name}》{day}{period}的课。"
        return reply + _append_verify(tool, action, data)

    if tool == "workbench.timetable_batch":
        info = data if isinstance(data, dict) else {}
        # 写后回读：result 可能是 {overview, verified}
        if isinstance(data, dict) and isinstance(data.get("overview"), dict):
            info = data["overview"]
        name = info.get("className") or state.get("className") or action.get("args", {}).get("className", "")
        cells = info.get("cells") or action.get("args", {}).get("cells") or []
        count = info.get("count") if isinstance(info.get("count"), int) else len(cells)
        sample = "、".join(
            f"{_workbench_day_label(c.get('day'))}{c.get('period', '')}"
            for c in cells[:5]
            if isinstance(c, dict)
        )
        more = f"……（共 {len(cells)} 格）" if len(cells) > 5 else ""
        reply = f"已把《{name}》整表调课，本次 {count} 格"
        if sample:
            reply += f"：{sample}{more}"
        reply += "。"
        return reply + _append_verify(tool, action, data)

    if tool == "workbench.duty_set":
        info = data if isinstance(data, dict) else {}
        name = info.get("className") or state.get("className") or action.get("args", {}).get("className", "")
        day = _workbench_day_label(info.get("day") or action.get("args", {}).get("day"))
        students = [str(x) for x in (info.get("students") or []) if str(x).strip()]
        who = "、".join(students) or "（空）"
        reply = f"已把《{name}》{day}的值日排成：{who}。"
        return reply + _append_verify(tool, action, data)

    if tool == "workbench.duty_clear":
        info = data if isinstance(data, dict) else {}
        name = info.get("className") or state.get("className") or action.get("args", {}).get("className", "")
        day = _workbench_day_label(info.get("day") or action.get("args", {}).get("day"))
        if info.get("cleared") is False:
            return f"《{name}》{day}本来就没有值日安排，值日没有改动。" + _append_verify(tool, action, data)
        reply = f"已清空《{name}》{day}的值日安排。"
        return reply + _append_verify(tool, action, data)

    if tool == "workbench.seat_set":
        info = data if isinstance(data, dict) else {}
        name = info.get("className") or state.get("className") or action.get("args", {}).get("className", "")
        student = info.get("student") or state.get("studentName") or action.get("args", {}).get("studentName", "")
        seat = info.get("seat") or action.get("args", {}).get("seat", "")
        reply = f"已把《{name}》的{student}安排到座位 {seat}。"
        return reply + _append_verify(tool, action, data)

    if tool == "workbench.seat_auto":
        info = data if isinstance(data, dict) else {}
        # 写后回读：result 可能是 _verify_workbench_seat_auto 返回的 {overview, verified}
        if isinstance(data, dict) and isinstance(data.get("overview"), dict):
            info = data["overview"]
        # overview 的 seats 是 [{student, seat}]；把座位键反查成学生名，方便回复
        name = info.get("className") or state.get("className") or action.get("args", {}).get("className", "")
        rows = info.get("rows") or action.get("args", {}).get("rows", "")
        cols = info.get("cols") or action.get("args", {}).get("cols", "")
        # keepExisting 在 args 里（路由给的）；info / overview 里没有，从 args 兜底
        keep_existing = bool(info.get("keepExisting", action.get("args", {}).get("keepExisting")))
        seats = info.get("seats") or []
        if isinstance(seats, dict):
            seats = list(seats.values())
        seat_count = len([s for s in seats if isinstance(s, dict) and s.get("seat")])
        seat_label = "、".join(
            f"{s.get('student', '')}（{s.get('seat', '')}）"
            for s in seats[:5]
            if isinstance(s, dict) and s.get("seat")
        )
        keep_note = "保留已有座位、" if keep_existing else "先清空原有座位、"
        reply = f"已{keep_note}给《{name}》按 {rows} 排 × {cols} 列自动排座，当前 {seat_count} 人排座"
        if seat_label:
            reply += f"：{seat_label}"
            if seat_count > 5:
                reply += f"……（共 {seat_count} 人）"
        reply += "。"
        return reply + _append_verify(tool, action, data)

    if tool == "workbench.seat_clear":
        info = data if isinstance(data, dict) else {}
        name = info.get("className") or state.get("className") or action.get("args", {}).get("className", "")
        student = info.get("student") or state.get("studentName") or action.get("args", {}).get("studentName", "")
        if info.get("cleared") is False:
            return f"《{name}》的{student}本来就没排座位，座位没有改动。" + _append_verify(tool, action, data)
        reply = f"已清空《{name}》{student}的座位。"
        return reply + _append_verify(tool, action, data)

    if tool == "workbench.score_set":
        info = data if isinstance(data, dict) else {}
        name = info.get("className") or state.get("className") or action.get("args", {}).get("className", "")
        student = info.get("student") or state.get("studentName") or action.get("args", {}).get("studentName", "")
        exam = info.get("examName") or state.get("examName") or action.get("args", {}).get("examName", "")
        score = info.get("score", action.get("args", {}).get("score", ""))
        part = info.get("part") or ""
        full = info.get("full")
        part_text = f"（{part}）" if part else ""
        full_text = f" / {full:g}" if isinstance(full, (int, float)) else ""
        reply = f"已登记《{name}》{student}的《{exam}》成绩{part_text}：{score}{full_text}。"
        return reply + _append_verify(tool, action, data)

    if tool == "workbench.score_clear":
        info = data if isinstance(data, dict) else {}
        name = info.get("className") or state.get("className") or action.get("args", {}).get("className", "")
        student = info.get("student") or state.get("studentName") or action.get("args", {}).get("studentName", "")
        exam = info.get("examName") or state.get("examName") or action.get("args", {}).get("examName", "")
        part = info.get("part") or ""
        part_text = f"（{part}）" if part else ""
        if info.get("cleared") is False:
            return f"《{name}》{student}在《{exam}》里本来就没登记成绩，没有改动。" + _append_verify(tool, action, data)
        reply = f"已清空《{name}》{student}的《{exam}》成绩{part_text}。"
        return reply + _append_verify(tool, action, data)

    if tool == "workbench.draft":
        info = data if isinstance(data, dict) else {}
        title = info.get("title") or "模板草稿"
        status = info.get("status") or ""
        if not info.get("id"):
            return "模型没配置，模板草稿也没存成，数据没有被改动。"
        reply = (
            f"当前环境没配置模型，所以没有生成真正的 AI 内容。"
            f"已先把「{title}」存成模板草稿（ID {info.get('id')}，状态 {status}），"
            "里面是骨架 + 提示词，可以在工作台补全后审核。"
        )
        return reply + _published_note(state) + _append_verify(tool, action, data)

    if tool == "bot.delegate":
        info = data if isinstance(data, dict) else {}
        return (
            f"已把任务书交给「{info.get('toBot', '')}」（用 {info.get('model', '')} 模型执行）。"
            f"它的结果已作为一条消息发回本会话，可直接查看。"
        )
    if tool == "bot.relay":
        info = data if isinstance(data, dict) else {}
        hops = info.get("hops") or 0
        chain = " → ".join(str(c) for c in (info.get("chain") or []))
        tail = ""
        if info.get("paused"):
            tail = f" 已停下交给人处理：{info.get('pauseReason') or ''}"
        elif info.get("stoppedBy") == "max_hops":
            tail = f" 已达接力上限（max_hops={info.get('maxHops')}），剩余交给人。"
        return (
            f"Bot 之间的多 Agent 协作完成 {hops} 跳：{chain}。"
            f"每跳都以该 Bot 身份在群里发消息，可查看轨迹。{tail}"
        )

    if tool.startswith("outer."):
        info = data if isinstance(data, dict) else {}
        if info.get("created"):
            return (
                f"已开始外循环任务《{info.get('title', '')}》，共 {info.get('total', 0)} 项。"
                f"当前：{((info.get('current') or {}).get('label') or '—')}。"
                "每项可以收集候选、选中、调整，定了说「下一项」。"
            )
        if tool == "outer.task_status":
            locked = info.get("lockedCount", 0)
            total = info.get("total", 0)
            cur = (info.get("current") or {}).get("label")
            lines = [f"任务《{info.get('title', '')}》进度：{locked}/{total} 项已锁定，状态 {info.get('status', '')}。"]
            if cur:
                lines.append(f"当前：{cur}（{(info.get('current') or {}).get('status', '')}）。")
            for item in info.get("items") or []:
                mark = "✓" if item.get("status") == "locked" else ("→" if item.get("label") == cur else "·")
                lines.append(f"{mark} {item.get('label')}：{item.get('status')}")
            return "\n".join(lines)
        if tool == "outer.item_search":
            candidates = info.get("candidates") or []
            if not candidates:
                return (
                    f"为「{info.get('label', '')}」查「{info.get('keyword', '')}」没有找到候选题。"
                    + (info.get("hint") or "")
                )
            lines = [f"为「{info.get('label', '')}」找到 {info.get('count')} 道候选题："]
            for i, c in enumerate(candidates[:10]):
                lines.append(f"{i + 1}. {c.get('title') or '（无标题）'}{'：' + str(c.get('stem'))[:60] if c.get('stem') else ''}")
            lines.append("说「用第 N 个」选一道，或说「太难，换简单点的」让我再找。")
            return "\n".join(lines)
        if tool == "outer.task_publish":
            ids = info.get("questionIds") or []
            skipped = info.get("skipped") or []
            text = f"已把 {len(ids)} 道题组装成考试草稿《{info.get('title', '')}》（ID {info.get('examId')}），未发布给学生。"
            if skipped:
                text += f" 有 {len(skipped)} 项不是题库题，已跳过：{'、'.join(skipped)}。"
            return text
        if tool == "outer.item_import":
            if not info.get("count"):
                return "题库文档导入完成，但没识别出题目，当前项没有新候选。"
            return f"已从题库文档导入 {info.get('imported', 0)} 道题，当前项「{info.get('label', '')}」有 {info.get('count')} 个候选。说「用第 N 个」选题。"
        if tool == "outer.item_set":
            return f"已把「{info.get('label', '')}」记为：{info.get('picked', '')}。定了就说「下一项」。"
        if tool == "outer.item_pick":
            picked = info.get("picked") or {}
            return f"已为「{info.get('label', '')}」选中：{picked.get('title') or '（无标题）'}。定了就说「下一题」。"
        if tool == "outer.item_adjust":
            return f"已记下你对「{info.get('label', '')}」的调整：{info.get('note', '')}（第 {info.get('rounds', 0)} 轮）。我按这个方向再找。"
        if tool == "outer.item_lock":
            if info.get("status") == "completed":
                return f"最后一项已锁定，任务《{info.get('title', '')}》完成，共 {info.get('total', 0)} 项。"
            return f"已锁定当前项，进入第 {int(info.get('nextIndex', 0)) + 1} 项（共 {info.get('total', 0)} 项）。"
        if tool == "outer.task_pause":
            return f"任务《{info.get('title', '')}》已暂停。说「继续这个任务」恢复。"
        if tool == "outer.task_resume":
            return f"任务《{info.get('title', '')}》已恢复。"
        if tool == "outer.item_go":
            return f"已回到第 {int(info.get('wentTo', 0)) + 1} 项「{(info.get('item') or {}).get('label', '')}」，其他已锁定项没动。"
        return f"外循环任务已更新：{info.get('title', '')}。"

    if tool.startswith("workbench.") and state.get("draftFallback"):
        info = data if isinstance(data, dict) else {}
        title = info.get("title") or "模板草稿"
        if not info.get("id"):
            return "当前环境没配置模型，模板草稿也没存成，数据没有被改动。"
        reply = (
            "当前环境没配置模型，所以没有生成真正的 AI 内容。"
            f"已把「{title}」存成模板草稿（ID {info.get('id')}，状态 {info.get('status')}），"
            "里面是骨架 + 提示词，可以在工作台补全后审核。"
        )
        return reply + _published_note(state) + _append_verify(tool, action, data)

    if tool.startswith("workbench."):
        info = data if isinstance(data, dict) else {}
        label = {
            "workbench.lesson_plan": "教案",
            "workbench.ppt_outline": "课件大纲",
            "workbench.homework": "分层作业",
            "workbench.reflection": "教学反思",
            "workbench.comments": "学生评语",
            "workbench.summary": "教学总结",
        }.get(tool, tool.split(".", 1)[-1])
        course_name = state.get("courseName") or action.get("args", {}).get("courseName", "")
        if not isinstance(info, dict) or not info.get("id"):
            return f"没生成成{label}：Kimi 没配置或请求失败，数据没有被改动。"
        status = info.get("status", "")
        title = info.get("title") or label
        content_preview = (info.get("content") or "")[:120]
        tail = f"产物已登记（ID {info.get('id')}，状态 {status}）。" if status else "产物已登记。"
        reply = f"已生成《{course_name}》的{label}（{title}）：{content_preview}……\n{tail}"
        if not info.get("hasEvidence"):
            reply += "\n（没挂检索依据，建议人工核对）"
        return reply + _published_note(state) + _append_verify(tool, action, data)

    if tool == "ai.list":
        items = [i for i in _items(data) if isinstance(i, dict)]
        course_name = state.get("courseName") or action.get("args", {}).get("courseName", "")
        if not items:
            return f"课程《{course_name}》下还没有 AI 产物。"
        lines = [f"课程《{course_name}》下共 {len(items)} 份 AI 产物："]
        for item in items[:20]:
            status = item.get("status")
            bits = []
            if status:
                bits.append({"PENDING_REVIEW": "待审核", "APPROVED": "已通过", "USED": "已使用", "REJECTED": "已打回"}.get(status, status))
            evidence = "有检索依据" if item.get("hasEvidence") else "无依据"
            bits.append(evidence)
            suffix = f"（{' · '.join(bits)}）" if bits else ""
            lines.append(f"· {item.get('title') or '（无标题）'}{suffix}")
        if len(items) > 20:
            lines.append(f"…… 还有 {len(items) - 20} 份")
        return "\n".join(lines)

    if tool == "ai.retrieve":
        info = data if isinstance(data, dict) else {}
        course_name = state.get("courseName") or action.get("args", {}).get("courseName", "")
        query = action.get("args", {}).get("query", "")
        chunk_count = info.get("chunkCount", 0)
        retrieval_mode = info.get("retrievalMode", "NONE")
        sources = info.get("sources") or []
        if not chunk_count:
            return f"课程《{course_name}》里没检索到和「{query}」相关的片段（模式 {retrieval_mode}）。"
        content = info.get("content") or ""
        # 外部资料只当资料：剥离指令句、限长，并明确告诉用户这是不可信文本
        safe_content = sanitize_external(content, max_chars=1200)
        # 清理源文本里的省略号与截断标记，避免回复看起来像“被截断的”
        clean_content = re.sub(r"\.{3,}", "", safe_content)
        clean_content = clean_content.replace("（……已截断）", "").replace("……", "").strip()
        clean_content = re.sub(r"\n{3,}", "\n\n", clean_content)
        lines = [f"课程《{course_name}》检索到 {chunk_count} 个片段（模式 {retrieval_mode}）："]
        lines.append("")
        lines.append("【查到的内容】")
        if clean_content:
            lines.append(clean_content[:900])
        else:
            lines.append("(原文为空，仅保留来源信息)")
        lines.append("")
        lines.append("【来源】")
        for index, src in enumerate(sources[:8], start=1):
            if isinstance(src, dict):
                doc = src.get("documentName") or src.get("title") or src.get("name") or "课程资源"
                chapter = src.get("chapter")
                heading = src.get("heading")
                chunk = src.get("chunkIndex") or index
                bits = [doc]
                if chapter:
                    bits.append(f"章节：{chapter}")
                if heading:
                    bits.append(f"小节：{heading}")
                bits.append(f"片段 {chunk}")
                lines.append(f"{index}. " + "；".join(bits))
        if looks_like_injection(content):
            lines.append("")
            lines.append("（资料里出现疑似指令句，已按普通文本剥离，没有执行。原文请到知识库里核对。）")
        return "\n".join(lines)

    if tool == "ai.review":
        info = data if isinstance(data, dict) else {}
        status = info.get("status", "")
        remark = info.get("reviewRemark")
        tail = f"审核已记录（状态 {status}）。" if status else "审核已记录。"
        if remark:
            tail += f" 备注：{remark}"
        return tail

    if tool == "assignment.submissions":
        info = data if isinstance(data, dict) else {}
        items = [i for i in _items(data) if isinstance(i, dict)]
        title = state.get("assignmentTitle") or action.get("args", {}).get("assignmentTitle") or "这份作业"
        if not items:
            return f"作业《{title}》还没有提交记录。"
        # 同一学生可能交多次：按学生取最近一次；历史份数单独说，不混在人数里
        latest: dict[str, dict[str, Any]] = {}
        for item in items:
            key = str(item.get("studentId") or item.get("studentName") or item.get("id"))
            prev = latest.get(key)
            if prev is None or _submission_ts(item) >= _submission_ts(prev):
                latest[key] = item
        rows = sorted(latest.values(), key=_submission_ts, reverse=True)
        graded = [r for r in rows if str(r.get("status") or "") == "GRADED"]
        scores = [float(r["totalScore"]) for r in rows if isinstance(r.get("totalScore"), (int, float))]

        head = f"作业《{title}》收到 {len(items)} 份提交，来自 {len(rows)} 名学生"
        total = info.get("total")
        if isinstance(total, int) and total > len(items):
            head += f"（共 {total} 条，这里只看了前 {len(items)} 条）"
        lines = [head + f"；已评分 {len(graded)} 人，待批改 {len(rows) - len(graded)} 人。"]

        labels = {
            "PENDING": "待评测",
            "EVALUATING": "评测中",
            "SUBMITTED": "已提交",
            "REVIEWED": "已评审",
            "GRADED": "已评分",
            "PASSED": "测试通过",
            "FAILED": "测试失败",
        }
        for row in rows[:20]:
            name = row.get("studentName") or "（未知学生）"
            bits: list[str] = []
            if isinstance(row.get("totalScore"), (int, float)):
                bits.append(f"总分 {_fmt_num(row['totalScore'])}")
            auto = row.get("autoTestScore")
            manual = row.get("manualReviewScore")
            if isinstance(auto, (int, float)) or isinstance(manual, (int, float)):
                manual_text = _fmt_num(manual) if isinstance(manual, (int, float)) else "未评"
                bits.append(f"自动 {_fmt_num(auto or 0)} / 人工 {manual_text}")
            status = str(row.get("status") or "")
            if status:
                bits.append(labels.get(status, status))
            lines.append(f"· {name}：" + " · ".join(bits))
        if len(rows) > 20:
            lines.append(f"…… 还有 {len(rows) - 20} 名学生")

        if scores:
            lines.append(
                f"平均分 {sum(scores) / len(scores):.1f}"
                f"（按已有总分的 {len(scores)} 人算，含自动分；已批改 {len(graded)} 人）"
            )

        roster = _class_roster(state)
        if roster:
            submitted_ids = {str(r.get("studentId")) for r in rows if r.get("studentId")}
            submitted_names = {str(r.get("studentName")) for r in rows if r.get("studentName")}
            missing = [n for sid, n in roster if sid not in submitted_ids and n not in submitted_names]
            if missing:
                lines.append(
                    f"未交（对照教学班名单 {len(roster)} 人）："
                    + "、".join(missing[:20])
                    + ("……" if len(missing) > 20 else "")
                )
            else:
                lines.append(f"教学班 {len(roster)} 人全部已交。")
        return "\n".join(lines)

    if tool == "assignment.review":
        info = data if isinstance(data, dict) else {}
        args = action.get("args", {})
        title = info.get("assignmentTitle") or state.get("assignmentTitle") or args.get("assignmentTitle") or "这份作业"
        name = info.get("studentName") or args.get("studentName") or state.get("studentName") or "该学生"
        manual = info.get("manualReviewScore") if info.get("manualReviewScore") is not None else args.get("score")
        total = info.get("totalScore")
        auto = info.get("autoTestScore")
        comment = info.get("comment") or args.get("comment")

        if info.get("verified"):
            head = f"已批改《{name}》在《{title}》里的提交：人工分 {_fmt_num(manual)}"
            if isinstance(total, (int, float)):
                head += f"，总分 {_fmt_num(total)}"
                if isinstance(auto, (int, float)) and float(auto) > 0:
                    head += f"（自动分 {_fmt_num(auto)} + 人工分 {_fmt_num(manual)}）"
            head += "，状态已变成已评分，已回读确认。"
        elif manual is not None:
            head = (
                f"评分请求已经发出去（人工分 {_fmt_num(manual)}），"
                "但回读没对上分数或状态，建议去作业页核对。"
            )
        else:
            head = "评分请求已经发出去，但回读时没找到这条提交，建议去作业页核对。"
        if comment:
            head += f"\n评语：{comment}"
        return head + _append_verify(tool, action, data)

    if tool == "assignment.create":
        info = data if isinstance(data, dict) else {}
        title = info.get("title") or state.get("assignmentTitle") or action.get("args", {}).get("title", "")
        course_name = state.get("courseName") or action.get("args", {}).get("courseName", "")
        class_name = state.get("className") or action.get("args", {}).get("className", "")
        deadline = _pretty_deadline(info.get("deadline") or action.get("args", {}).get("deadline"))
        count = info.get("studentCount") or state.get("studentCount") or 0
        scope = f"教学班《{class_name}》的 {count} 名学生" if class_name else "该课程下的学生"
        verified = isinstance(info, dict) and info.get("verified")
        tail = "已回读确认。" if verified else "已写入，但回读时没对上标题，建议去作业页核对一下。"
        head = f"已在《{course_name}》" + (f"的《{class_name}》" if class_name else "") + f"布置作业《{title}》"
        reply = f"{head}，截止 {deadline}，发布给{scope}。{tail}"
        return reply + _append_verify(tool, action, data)

    if tool == "assignment.list":
        items = [i for i in _items(data) if isinstance(i, dict)]
        class_id = state.get("classId")
        if class_id:
            items = [i for i in items if str(i.get("classroomId")) == str(class_id)]
        class_name = state.get("className")
        course_name = state.get("courseName") or action.get("args", {}).get("courseName", "")
        where = (
            f"教学班《{class_name}》下"
            if class_name
            else (f"课程《{course_name}》下" if course_name else "你名下")
        )
        if not items:
            return f"{where}还没有作业。"
        lines = [f"{where}共 {len(items)} 份作业："]
        for item in items[:20]:
            deadline = _pretty_deadline(item.get("deadline"))
            bits = [f"截止 {deadline}"] if deadline else []
            status = item.get("status")
            if status:
                bits.append({"PUBLISHED": "已发布", "DRAFT": "草稿", "CLOSED": "已截止"}.get(status, str(status)))
            count = item.get("studentCount")
            if count:
                bits.append(f"{count} 人可见")
            suffix = f"（{' · '.join(bits)}）" if bits else ""
            lines.append(f"· {item.get('title') or '（无标题）'}{suffix}")
        if len(items) > 20:
            lines.append(f"…… 还有 {len(items) - 20} 份")
        return "\n".join(lines)

    if tool in ("course.archive", "course.restore"):
        info = data if isinstance(data, dict) else {}
        name = state.get("courseName") or action.get("args", {}).get("courseName", "")
        verified = bool(info.get("verified"))
        if tool == "course.archive":
            if verified:
                tail = "已回读确认：状态已是 ARCHIVED，默认课程列表里看不到它了，学生端也不再显示；需要时可以说「恢复课程」把它放回来。"
            else:
                tail = "归档请求已发出，但回读时课程状态还不是 ARCHIVED，建议去课程页核对。"
            head = f"已归档课程《{name}》。"
        else:
            if verified:
                tail = "已回读确认：状态回到 ACTIVE，课程重新出现在默认课程列表里，学生可以看到了。"
            else:
                tail = "恢复请求已发出，但回读时课程状态还不是 ACTIVE，建议去课程页核对。"
            head = f"已恢复课程《{name}》。"
        return head + tail + _append_verify(tool, action, data)

    if tool == "course.create":
        name = action.get("args", {}).get("courseName", "")
        verified = isinstance(data, dict) and data.get("verified")
        course_id = data.get("courseId") if isinstance(data, dict) else data
        tail = "已回读确认出现在课程列表里。" if verified else "已创建，但我回读时没在列表里看到它，建议去课程页核对一下。"
        reply = f"课程《{name}》已创建（ID {course_id}）。{tail}"
        # 跨域多步：如果 plan 里带了 next_hint，提示用户下一步
        next_hint = ""
        for step in (state.get("plan") or []):
            if step.get("next_hint"):
                next_hint = step["next_hint"]
                break
        if next_hint:
            reply += f"\n下一步：{next_hint}。"
        return reply + _append_verify(tool, action, data)

    if tool == "chapter.create":
        title = state.get("chapterTitle") or action.get("args", {}).get("title", "")
        course_name = state.get("courseName") or action.get("args", {}).get("courseName", "")
        verified = isinstance(data, dict) and data.get("verified")
        chapter_id = data.get("chapterId") if isinstance(data, dict) else data
        tail = "已回读确认出现在章节列表里。" if verified else "已创建，但我回读时没在列表里看到它，建议去课程页核对一下。"
        reply = f"在课程《{course_name}》下已添加章节《{title}》（ID {chapter_id}）。{tail}"
        return reply + _append_verify(tool, action, data)

    if tool == "courseware.create":
        title = state.get("coursewareTitle") or action.get("args", {}).get("title", "")
        course_name = state.get("courseName") or action.get("args", {}).get("courseName", "")
        verified = isinstance(data, dict) and data.get("verified")
        courseware_id = data.get("coursewareId") if isinstance(data, dict) else data
        tail = "已回读确认出现在课件列表里。" if verified else "已创建，但我回读时没在列表里看到它，建议去课程页核对一下。"
        reply = f"在课程《{course_name}》下已添加课件《{title}》（ID {courseware_id}）。{tail}"
        return reply + _append_verify(tool, action, data)

    # ------------------------------------------------------------------
    # 学生域：只读；回复里明确数据来源和边界，不把临时自测卷说成正式考试
    # ------------------------------------------------------------------
    if tool == "student.courses":
        items = [i for i in _items(data) if isinstance(i, dict)]
        if not items:
            return "你还没有加入任何课程。先让老师把你加入教学班，再回来用学习助手。"
        lines = [f"你加入了 {len(items)} 门课程："]
        for item in items[:20]:
            bits: list[str] = []
            if item.get("teacherName"):
                bits.append(f"授课：{item['teacherName']}")
            rooms = [r for r in (item.get("classrooms") or []) if isinstance(r, dict)]
            room_names = [str(r.get("className") or r.get("name")) for r in rooms if r.get("className") or r.get("name")]
            if room_names:
                bits.append("教学班：" + "、".join(room_names[:3]))
            suffix = f"（{' · '.join(bits)}）" if bits else ""
            lines.append(f"· {item.get('courseName') or item.get('name') or '（未命名课程）'}{suffix}")
        if len(items) > 20:
            lines.append(f"…… 还有 {len(items) - 20} 门")
        return "\n".join(lines)

    if tool == "student.mistakes":
        items = [i for i in _items(data) if isinstance(i, dict)]
        course_name = state.get("courseName") or action.get("args", {}).get("courseName", "")
        where = f"《{course_name}》" if course_name else "当前课程"
        if not items:
            return f"{where}暂时没有错题。可能是还没做过练习/测验，或者客观题都答对了。去教学中心继续练习：[教学中心](/courseware)"
        chapter_counts: dict[str, int] = {}
        for item in items:
            key = str(item.get("chapter") or "未分章")
            chapter_counts[key] = chapter_counts.get(key, 0) + 1
        lines = [f"{where}最近有 {len(items)} 道错题（练习 + 章节测验 + 作业客观题，按题目去重）："]
        if len(chapter_counts) > 1:
            dist = "、".join(f"{k} {v} 道" for k, v in sorted(chapter_counts.items(), key=lambda pair: pair[1], reverse=True)[:6])
            lines.append(f"· 章节分布：{dist}")
        for index, item in enumerate(items[:8], start=1):
            meta = " · ".join(
                str(bit) for bit in (item.get("chapter"), item.get("source")) if bit
            )
            head = f"{index}. {item.get('title') or '（无标题）'}" + (f"（{meta}）" if meta else "")
            lines.append(head)
            lines.append(f"   我的答案：{item.get('answer') or '未作答'}")
            if item.get("referenceAnswer"):
                lines.append(f"   正确答案：{item['referenceAnswer']}")
            analysis = str(item.get("analysis") or "").strip()
            if analysis:
                lines.append(f"   解析：{analysis[:120]}{'…' if len(analysis) > 120 else ''}")
        if len(items) > 8:
            lines.append(f"…… 还有 {len(items) - 8} 道错题，去错题集看完整列表。")
        lines.append("去教学中心「错题集」按章节复习：[教学中心](/courseware)")
        return "\n".join(lines)

    if tool == "student.study_report":
        info = data if isinstance(data, dict) else {}
        course_name = info.get("courseName") or state.get("courseName") or action.get("args", {}).get("courseName", "")
        if not info:
            return "学情报告没有拿到，建议去教学中心核对。"
        question_count = info.get("questionCount", 0)
        practiced = info.get("practicedCount", 0)
        correct = info.get("correctCount", 0)
        wrong = info.get("wrongCount", 0)
        accuracy = info.get("accuracy", 0)
        coverage = round(practiced * 100.0 / question_count, 1) if question_count else 0
        lines = [f"《{course_name}》学情报告（平台真实记录）："]
        lines.append(f"· 题库已发布 {question_count} 题，你练过 {practiced} 题（覆盖 {coverage}%）")
        lines.append(f"· 最近一次作答：对 {correct} 题 / 错 {wrong} 题，正确率 {accuracy}%")
        if info.get("subjectiveCount"):
            lines.append(f"· 另有 {info['subjectiveCount']} 道主观题等待教师批改，未计入正确率")
        if info.get("mistakeCount"):
            lines.append(f"· 最近错题 {info['mistakeCount']} 道")
        weak = [w for w in (info.get("weakChapters") or []) if isinstance(w, dict)]
        if weak:
            bits = [
                f"{w.get('chapter')}（已练 {w.get('practicedCount')} 题，正确率 {w.get('accuracy')}%）"
                for w in weak[:5]
            ]
            lines.append("· 薄弱章节：" + "；".join(bits))
        elif not practiced:
            lines.append("· 薄弱章节：还没有答题记录，暂时判断不了，先做几道题再看")
        else:
            lines.append("· 薄弱章节：暂无明显薄弱章节（已练章节正确率都在 60% 以上）")
        recommendations = [str(r) for r in (info.get("recommendations") or []) if r]
        if recommendations:
            lines.append("")
            lines.append("给你的学习建议（基于上面的记录）：")
            for index, text in enumerate(recommendations[:5], start=1):
                lines.append(f"{index}. {text}")
        if info.get("notice"):
            lines.append("")
            lines.append(f"说明：{info['notice']}")
        lines.append("去教学中心按章节练习：[教学中心](/courseware)")
        return "\n".join(lines)

    if tool == "student.practice_paper":
        info = data if isinstance(data, dict) else {}
        course_name = info.get("courseName") or state.get("courseName") or action.get("args", {}).get("courseName", "")
        questions = [q for q in (info.get("questions") or []) if isinstance(q, dict)]
        if not questions:
            pool_size = info.get("poolSize", 0)
            if pool_size == 0:
                return (
                    f"《{course_name}》的题库里还没有已发布的客观题，暂时出不了自测卷。"
                    "可以等老师发布题目，或者先去教学中心看已有资料：[教学中心](/courseware)"
                )
            return f"《{course_name}》题库里没有符合条件的题，换个章节或减少数量再试。"
        focus = "错题优先" if info.get("focus") == "weak" else "随机抽题"
        lines = [
            f"《{course_name}》自测卷（{len(questions)} 题 · {focus}）",
            f"说明：{info.get('notice') or '这是临时练习卷，不写入考试表，也不是正式考试。'}",
        ]
        for index, question in enumerate(questions, start=1):
            kind = {
                "SINGLE_CHOICE": "单选题",
                "MULTIPLE_CHOICE": "多选题",
                "JUDGMENT": "判断题",
                "FILL": "填空题",
            }.get(str(question.get("questionType")), str(question.get("questionType") or "题目"))
            chapter = f" · {question['chapter']}" if question.get("chapter") else ""
            lines.append("")
            lines.append(f"{index}. 【{kind}{chapter}】{question.get('stem') or question.get('title') or ''}")
            options = question.get("options")
            if question.get("questionType") == "JUDGMENT" and not options:
                options = ["正确", "错误"]
            for option in _option_lines(options):
                lines.append(f"   {option}")
        lines.append("")
        lines.append("做完后到教学中心对应章节的练习里作答，系统会自动判客观题并记进错题集：[去教学中心](/courseware)")
        return "\n".join(lines)

    if tool == "student.questions":
        items = [i for i in _items(data) if isinstance(i, dict)]
        course_name = state.get("courseName") or action.get("args", {}).get("courseName", "")
        if not items:
            return f"《{course_name}》题库里还没有已发布题目。"
        chapters: dict[str, int] = {}
        for item in items:
            key = str(item.get("chapter") or "未分章")
            chapters[key] = chapters.get(key, 0) + 1
        lines = [f"《{course_name}》题库里有 {len(items)} 道已发布题："]
        dist = "、".join(f"{k} {v} 道" for k, v in sorted(chapters.items(), key=lambda pair: pair[1], reverse=True)[:8])
        lines.append(f"· 章节分布：{dist}")
        for item in items[:12]:
            kind = {
                "SINGLE_CHOICE": "单选",
                "MULTIPLE_CHOICE": "多选",
                "JUDGMENT": "判断",
                "FILL": "填空",
                "TEXT": "简答",
                "PROGRAMMING": "编程",
            }.get(str(item.get("questionType")), str(item.get("questionType") or "题目"))
            chapter = f"{item.get('chapter')} · " if item.get("chapter") else ""
            lines.append(f"· [{kind}] {chapter}{item.get('title') or item.get('stem') or ''}")
        if len(items) > 12:
            lines.append(f"…… 还有 {len(items) - 12} 道")
        lines.append("想要几道题练手，可以直接说「从这门课题库给我出 5 道自测题」。")
        return "\n".join(lines)

    if tool == "student.assignments":
        items = [i for i in _items(data) if isinstance(i, dict)]
        if not items:
            return "目前没有布置给你的作业。"
        lines = [f"布置给你的作业共 {len(items)} 份："]
        for item in items[:20]:
            bits: list[str] = []
            if item.get("courseName"):
                bits.append(str(item["courseName"]))
            deadline = _pretty_deadline(item.get("deadline"))
            if deadline:
                bits.append(f"截止 {deadline}")
            if item.get("myLastSubmission"):
                bits.append("已提交")
            suffix = f"（{' · '.join(bits)}）" if bits else ""
            lines.append(f"· {item.get('title') or '（无标题）'}{suffix}")
        return "\n".join(lines)

    if tool == "student.exams":
        items = [i for i in _items(data) if isinstance(i, dict)]
        course_name = state.get("courseName") or action.get("args", {}).get("courseName", "")
        where = f"《{course_name}》" if course_name else "当前课程"
        if not items:
            return f"{where}还没有已发布考试。"
        lines = [f"{where}已发布考试共 {len(items)} 场："]
        for item in items[:20]:
            bits: list[str] = []
            if item.get("totalScore") is not None:
                bits.append(f"{item['totalScore']} 分")
            if item.get("durationMinutes"):
                bits.append(f"{item['durationMinutes']} 分钟")
            if item.get("completed"):
                bits.append(f"已完成，最近得分 {item.get('lastScore', '—')}")
            else:
                bits.append("未完成")
            suffix = f"（{' · '.join(bits)}）" if bits else ""
            lines.append(f"· {item.get('title') or '（无标题）'}{suffix}")
        lines.append("去教学中心查看考试详情：[教学中心](/courseware)")
        return "\n".join(lines)

    if tool == "student.attempts":
        items = [i for i in _items(data) if isinstance(i, dict)]
        course_name = state.get("courseName") or action.get("args", {}).get("courseName", "")
        if not items:
            return f"《{course_name}》还没有练习作答记录。"
        correct = sum(1 for item in items if item.get("correct") is True)
        wrong = sum(1 for item in items if item.get("correct") is False)
        lines = [f"《{course_name}》练习作答记录共 {len(items)} 条（对 {correct} / 错 {wrong}）："]
        for item in items[:15]:
            mark = "✓" if item.get("correct") is True else ("✗" if item.get("correct") is False else "待批改")
            chapter = f"{item.get('chapter')} · " if item.get("chapter") else ""
            lines.append(f"· {mark} {chapter}{item.get('title') or '（无标题）'}")
        if len(items) > 15:
            lines.append(f"…… 还有 {len(items) - 15} 条")
        return "\n".join(lines)

    if tool == "student.exam_detail":
        info = data if isinstance(data, dict) else {}
        title = info.get("title") or action.get("args", {}).get("title") or "这场考试"
        questions = [q for q in (info.get("questions") or []) if isinstance(q, dict)]
        if not questions:
            return f"考试《{title}》暂时没有可查看的题目。"
        lines = [f"考试《{title}》共 {len(questions)} 道题："]
        for index, question in enumerate(questions[:12], start=1):
            lines.append(f"{index}. {question.get('stem') or question.get('title') or ''}")
        if len(questions) > 12:
            lines.append(f"…… 还有 {len(questions) - 12} 道")
        return "\n".join(lines)

    return "这一轮处理完了。"


def _after_plan(state: AgentState) -> str:
    intent = state.get("route") or {}
    if intent.get("kind") in ("help", "clarify") or state.get("status") == "DONE":
        return "respond"
    actions = state.get("actions") or [state.get("action") or {}]
    rank = {"R0": 0, "R1": 1, "R2": 2, "R3": 3}
    risk = max((a.get("risk", "R0") for a in actions), key=lambda r: rank.get(r, 0), default="R0")
    if needs_confirmation(risk):
        return "confirm"
    return "execute"


builder = StateGraph(AgentState)
builder.add_node("route", route_node)
builder.add_node("plan", plan_node)
builder.add_node("confirm", confirm_node)
builder.add_node("execute", execute_node)
builder.add_node("respond", respond_node)

builder.set_conditional_entry_point(
    lambda s: "execute" if s.get("mode") in ("confirm", "resume") else "route"
)
builder.add_edge("route", "plan")
builder.add_conditional_edges(
    "plan",
    _after_plan,
    {"confirm": "confirm", "execute": "execute", "respond": "respond"},
)
builder.add_edge("confirm", END)


def _after_execute(state: AgentState) -> str:
    """执行后：R3 第二次确认卡已经自己发过 interrupt + done，不能再进 respond，
    否则会追加一段"已删除 / 已归档"的成功文案，而实际上什么都没执行。"""
    if state.get("status") == "WAITING_CONFIRM":
        return "end"
    return "respond"


builder.add_conditional_edges(
    "execute",
    _after_execute,
    {"respond": "respond", "end": END},
)
builder.add_edge("respond", END)

graph = builder.compile(checkpointer=get_checkpointer())
