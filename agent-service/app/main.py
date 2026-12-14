"""Agent 服务入口：FastAPI + SSE。

只做两件事：
  1. 把用户消息交给主 Agent，并把过程用 SSE 流式吐出来；
  2. 接收"确认/取消"，继续执行被挂起的写动作。
"""
from __future__ import annotations

import base64
import json
import queue
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app import autospeak, bus, config
from app.graph.main_agent import graph
from app.graph.bot_persona import load_agent_prompt, resolve_session_bot
from app.graph.bot_group import plan_bot_replies
from app.memory import store
from app.routing.mentions import parse_mentions
from app.usage.tokens import budget_from_env

app = FastAPI(title="VTR Agent Service", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
def _start_report_scheduler() -> None:
    """A4：启动教师使用报告的定时生成（可用 AGENT_REPORT_ENABLED=0 关闭）。"""
    from app.usage.report_scheduler import start as start_report_scheduler

    start_report_scheduler()


@app.on_event("startup")
def _start_outer_auto_tick() -> None:
    """真正的外循环：可选自动触发调度（默认关，VTR_OUTER_AUTO_TICK=1 开）。"""
    from app.outer_auto_tick import start as start_outer_auto_tick

    start_outer_auto_tick()


class GroupCreateRequest(BaseModel):
    title: str = Field(default="", max_length=40)
    kind: str = Field(default="group", max_length=20)
    withNotifyBot: bool = True


class GroupUpdateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=40)


class GroupNotifyRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)


class Attachment(BaseModel):
    fileName: str = Field(min_length=1, max_length=200)
    fileType: str = Field(default="application/octet-stream", max_length=100)
    contentBase64: str = Field(min_length=1)


class RunRequest(BaseModel):
    sessionId: str = Field(default="default", max_length=80)
    message: str = Field(min_length=1, max_length=4000)
    context: dict[str, Any] = Field(default_factory=dict)
    attachments: list[Attachment] = Field(default_factory=list, max_length=3)
    # /agent 智能体页显式选中的 Bot（不走 /chat 的群聊 mention 解析）
    botId: str = Field(default="", max_length=120)
    # Thread 隔离：非空时消息与历史都归属该线程
    threadId: str = Field(default="", max_length=100)


class ConfirmRequest(BaseModel):
    sessionId: str = Field(max_length=80)
    confirmId: str = Field(min_length=1, max_length=80)
    approved: bool = True
    # R3 两次确认：第一次 approved=true 不带 confirmName；第二次带 confirmName
    confirmName: str | None = Field(default=None, max_length=120)
    # 第一次调用可以显式传 stage="FIRST"；第二次传 "SECOND"
    stage: str | None = Field(default=None, pattern="^(FIRST|SECOND)$")
    # Thread 隔离：确认轮沿用发起确认所在的线程
    threadId: str = Field(default="", max_length=100)


ALLOWED_ATTACHMENT_TYPES = {
    "pdf", "ppt", "pptx", "doc", "docx", "jpg", "jpeg", "png", "gif",
    "mp4", "webm", "ogg", "mov", "m4v", "zip", "rar", "txt", "md",
    "csv", "xls", "xlsx",  # 教学班名单文件解析
}
MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024


def _save_attachments(items: list[Attachment]) -> list[dict[str, Any]]:
    """把对话里的附件落盘，动作参数里只留路径和元信息。

    - 大小以解码后的真实字节数为准（VTR 会拿它和文件比对）；
    - 只保留文件名，不接受客户端传路径；
    - 扩展名与 VTR 的上传白名单保持一致。
    """
    if not items:
        return []
    folder = Path(config.DATA_DIR) / "attachments"
    folder.mkdir(parents=True, exist_ok=True)
    saved: list[dict[str, Any]] = []
    for item in items:
        try:
            raw = base64.b64decode((item.contentBase64 or "").strip(), validate=False)
        except Exception as exc:  # noqa: BLE001 - 转换失败就是坏请求
            raise HTTPException(status_code=400, detail=f"附件不是合法的 base64：{exc}") from exc
        if not raw:
            raise HTTPException(status_code=400, detail="附件内容为空")
        if len(raw) > MAX_ATTACHMENT_BYTES:
            raise HTTPException(status_code=413, detail="单个附件不能超过 10MB")
        name = Path(item.fileName).name
        ext = Path(name).suffix.lower().lstrip(".")
        if ext not in ALLOWED_ATTACHMENT_TYPES:
            raise HTTPException(status_code=400, detail=f"不支持的文件类型：{ext or '无扩展名'}")
        path = folder / f"{uuid.uuid4().hex}.{ext}"
        path.write_bytes(raw)
        saved.append(
            {
                "fileName": name,
                "fileType": item.fileType or "application/octet-stream",
                "fileSize": len(raw),
                "filePath": str(path),
            }
        )
    return saved


def _require_token(authorization: str | None) -> str:
    """要求携带非空 Bearer token，并把原始 JWT 透传给 VTR 侧做权限裁决。

    这里的“非空/格式”校验是本地最小防线；真正的签名、过期、角色/数据范围校验
    仍由 VTR 后端完成，避免 Agent 侧维护密钥或复制权限逻辑。
    """
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="缺少 Authorization: Bearer <VTR JWT>")
    token = authorization.split(" ", 1)[1].strip()
    if not token:
        raise HTTPException(status_code=401, detail="登录状态为空")
    if token.count(".") != 2:
        raise HTTPException(status_code=401, detail="登录状态无效，请重新登录")
    return token


def _user_key(token: str) -> str:
    """从 JWT 的 sub 取稳定的用户键，换 token（重新登录）后聊天记录仍然对得上。

    只用于本机数据分区，不做签名校验；权限仍由 VTR 裁决。
    """
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload.encode("utf-8")))
        sub = data.get("sub") or data.get("userId") or data.get("id")
        if sub:
            return f"u{sub}"
    except Exception:  # noqa: BLE001 - 解不出来就退回 token 前缀
        pass
    return token[:24]


_PROFILE_CACHE: dict[str, tuple[float, dict[str, str]]] = {}


def _role(token: str) -> str:
    """从 JWT 读主角色（不做签名校验，只用于路由到对应子 Agent）。

    读取顺序：roles[0] → role → 空。真正的数据权限仍由 VTR 裁决。
    """
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload.encode("utf-8")))
        roles = data.get("roles")
        if isinstance(roles, list) and roles:
            return str(roles[0]).upper()
        if isinstance(roles, str) and roles:
            return roles.upper()
        if data.get("role"):
            return str(data["role"]).upper()
    except Exception:  # noqa: BLE001 - 解不出来后交给 _profile / VTR
        pass
    return ""


def _profile(token: str) -> dict[str, str]:
    """当前登录人的昵称 / 角色 / 头像（聊天里显示真人名字用）。

    拿不到就退回「我」，不让聊天因为 VTR 临时不可用而挂掉。
    """
    now = time.time()
    cached = _PROFILE_CACHE.get(token)
    if cached and now - cached[0] < 300:
        return cached[1]
    info = {"name": "我", "role": "", "avatar": ""}
    try:
        import httpx

        base = config.VTR_BASE_URL.rstrip("/")
        with httpx.Client(timeout=8) as client:
            data = client.get(
                f"{base}/api/users/me", headers={"Authorization": f"Bearer {token}"}
            ).json()
        user = data.get("data") or {}
        info = {
            "name": user.get("nickname") or user.get("username") or "我",
            "role": user.get("role") or "",
            "avatar": user.get("avatar") or "",
        }
    except Exception:  # noqa: BLE001
        pass
    _PROFILE_CACHE[token] = (now, info)
    return info


def _bot_key(bot: dict[str, Any] | None) -> str:
    """取 Bot 主键，兼容 store 返回的驼峰 ``botId`` 与内部下划线 ``bot_id``。

    store._bot_row 统一返回驼峰（botId），而部分调用方按内部约定写下划线；
    这里做一次收敛，避免「有 Bot 但 id 取空」导致 meta.botId 为空、前端无法
    区分是哪个 Bot 在说话。
    """
    if not isinstance(bot, dict):
        return ""
    return str(bot.get("botId") or bot.get("bot_id") or "")


def _sse(event: dict[str, Any]) -> str:
    data = dict(event)
    name = data.pop("event", "message")
    return f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


def _action_label(act: dict[str, Any]) -> str:
    args = act.get("args") or {}
    for key in ("className", "title", "courseName", "coursewareTitle", "name", "studentName"):
        value = args.get(key)
        if value:
            return str(value)
    return str(act.get("tool") or "写操作")


def _save_message(
    session_id: str,
    user_id: str,
    role: str,
    content: str,
    run_id: str = "",
    sender_id: str = "",
    sender_name: str = "",
    sender_type: str = "",
    group_broadcast: bool = False,
    mention_ids: list[str] | None = None,
    thread_id: str = "",
) -> dict[str, Any]:
    """落库 + 广播：群聊里所有在线成员都能实时收到。"""
    message = store.save_message(
        session_id,
        user_id,
        role,
        content,
        run_id,
        sender_id=sender_id,
        sender_name=sender_name,
        sender_type=sender_type,
        mention_ids=mention_ids,
        thread_id=thread_id,
    )
    if group_broadcast:
        group = store.get_group(session_id, user_id)
        if group:
            member_ids = [
                m.get("id") or m.get("userId")
                for m in group["members"]
                if m.get("type") in ("owner", "member")
            ]
            bus.publish_group_message(session_id, user_id, member_ids, {"event": "message", **message})
        else:
            bus.publish_message(session_id, user_id, {"event": "message", **message})
    else:
        bus.publish_message(session_id, user_id, {"event": "message", **message})
    return message


def _stream(
    state: dict[str, Any],
    thread_id: str | None = None,
    reuse_run_id: str | None = None,
    save_user_message: bool = True,
) -> Any:
    """跑一次主图，把过程 SSE 出去。

    reuse_run_id：确认轮沿用发起确认的那次运行（一次用户回合 = 一条运行记录），
    否则子 Agent 任务会记在旧 run 上，而前端拿到的却是新 runId，任务列表永远为空。
    检查点线程仍旧独立，避免确认轮把上一轮的图状态续起来。
    """
    q: "queue.Queue[dict[str, Any] | None]" = queue.Queue()

    def emit(event: dict[str, Any]) -> None:
        q.put(event)

    state["emit"] = emit
    if reuse_run_id:
        run_id = reuse_run_id
        thread_id = thread_id or f"confirm_{uuid.uuid4().hex[:16]}"
    else:
        run_id = store.start_run(
            session_id=state.get("session_id", "default"),
            user_id=state.get("user_id", "unknown"),
            message=state.get("message", ""),
        )
    state["run_id"] = run_id
    session_id = state.get("session_id", "default")
    user_id = state.get("user_id", "unknown")
    # 保存用户消息：确认轮的 message 为空，由 confirm_stream 先写好「确认执行/取消」
    # 多 Bot 顺序回复时只有第一个 Bot 负责落库用户消息，避免重复。
    if state.get("message") and save_user_message:
        _save_message(
            session_id, user_id, "user", state.get("message", ""), run_id,
            group_broadcast=True, mention_ids=state.get("mention_ids") or None,
            thread_id=str(state.get("thread_id") or ""),
        )

    def work() -> None:
        try:
            graph.invoke(
                state,
                {
                    "recursion_limit": 25,
                    "configurable": {"thread_id": thread_id or run_id, "checkpoint_ns": ""},
                },
            )
        except Exception as exc:  # noqa: BLE001 - 任何节点异常都要变成可读事件
            q.put({"event": "error", "message": f"Agent 执行失败：{exc}", "retryable": True})
            q.put({"event": "done", "status": "FAILED", "runId": run_id})
        finally:
            q.put(None)

    threading.Thread(target=work, daemon=True, name=f"agent-{run_id}").start()

    yield _sse({
        "event": "meta",
        "runId": run_id,
        "sessionId": state.get("session_id"),
        # Phase 4：群聊多 Bot 顺序回复时，前端/探针靠 botId 区分「这条回复是哪个 Bot 说的」
        "botId": state.get("bot_id") or "",
        "botName": state.get("bot_name") or "",
    })
    assistant_text_parts: list[str] = []
    while True:
        item = q.get()
        if item is None:
            break
        if item.get("event") == "done":
            # 保存 Agent 回复
            assistant_text = "".join(assistant_text_parts).strip()
            if assistant_text:
                # Phase 2：有绑定 Bot 时，回复以 Bot 身份落库（前端据此渲染头像/名字）
                bot_id = str(state.get("bot_id") or "")
                if bot_id:
                    _save_message(
                        session_id, user_id, "assistant", assistant_text, run_id,
                        sender_id=bot_id,
                        sender_name=str(state.get("bot_name") or ""),
                        sender_type="bot",
                        group_broadcast=True,
                        thread_id=str(state.get("thread_id") or ""),
                    )
                else:
                    _save_message(
                        session_id, user_id, "assistant", assistant_text, run_id,
                        group_broadcast=True, thread_id=str(state.get("thread_id") or ""),
                    )
            store.finish_run(run_id, str(item.get("status", "DONE")))
        if item.get("event") == "token":
            assistant_text_parts.append(item.get("text", ""))
        yield _sse(item)


@app.get("/api/agent/checkpoints/{run_id}")
def agent_checkpoints(run_id: str, authorization: str | None = Header(default=None)):
    """这次运行留下的检查点（已脱敏：不含 JWT / 流式回调）。"""
    _require_token(authorization)
    from app.graph.checkpoint import get_checkpointer

    saver = get_checkpointer()
    return {"runId": run_id, "checkpoints": saver.history(run_id, limit=20)}


@app.get("/api/agent/runs/resumable")
def resumable_runs(authorization: str | None = Header(default=None)):
    """没跑完的多步写操作。真实断点：只续跑剩下的步骤，不重放已完成的写操作。"""
    token = _require_token(authorization)
    return {"runs": store.resumable_runs(), "userId": _user_key(token)}


@app.post("/api/agent/resume/{run_id}/stream")
def resume_stream(run_id: str, authorization: str | None = Header(default=None)):
    token = _require_token(authorization)
    progress = store.load_progress(run_id)
    if progress is None:
        raise HTTPException(status_code=404, detail="没有找到这次运行的执行记录")
    if progress["userId"] != _user_key(token):
        raise HTTPException(status_code=403, detail="只能恢复自己发起的运行")
    if progress["status"] == "COMPENSATED":
        raise HTTPException(status_code=409, detail="这次运行已经回滚，没有可续跑的内容")
    if progress["status"] == "DONE" or progress["stepIndex"] >= progress["total"]:
        raise HTTPException(status_code=409, detail="这次运行已经完成，没有可恢复的断点")
    state: dict[str, Any] = {
        "mode": "resume",
        "session_id": progress["sessionId"],
        "user_id": _user_key(token),
        "role": _role(token),
        "message": "",
        "token": token,
        "actions": progress["actions"],
        "results": progress["results"],
        "resume_from": progress["stepIndex"],
        "progress_run_id": run_id,
    }
    return StreamingResponse(
        _stream(state, thread_id=run_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/health")
def health() -> dict[str, Any]:
    from app import llm

    cfg = llm.model_config()
    configured = llm.is_configured()
    return {
        "status": "ok",
        "vtr": config.VTR_BASE_URL,
        # 自由问答只有模型一条路：没配模型时如实报 unavailable，不再假装有规则回复
        "model": cfg["model"] if configured else "none",
        "modelConfigured": configured,
        "modelBaseUrl": cfg["base_url"] if configured else "",
        "answerMode": "model+tools" if configured else "unavailable",
        "bus": bus.stats(),
    }


@app.get("/api/agent/tools")
def tools() -> dict[str, Any]:
    from app.tools.registry import load_tools

    return {
        "tools": [
            {"name": s.name, "description": s.description, "risk": s.risk, "agent": s.agent}
            for s in load_tools().values()
            if not s.internal
        ]
    }


@app.get("/api/agent/agents")
def agents() -> dict[str, Any]:
    """子 Agent 配置自检：白名单、角色、预算，以及工具归属是否有配置。"""
    from app.guard.tool_policy import describe_agents, validate_configs

    return {"agents": describe_agents(), "validation": validate_configs()}


@app.get("/api/agent/groups")
def agent_groups(authorization: str | None = Header(default=None), limit: int = 50):
    """群聊 / 单聊列表：最近活跃在前，带最后一条消息和成员。"""
    token = _require_token(authorization)
    return {"groups": store.list_groups(_user_key(token), limit=limit)}


def _with_mention_errors(gen: Any, payload: dict[str, Any] | None) -> Any:
    """Phase 3：把 @mention 解析的结构化错误作为首个 SSE 事件发给前端。

    解析失败不炸 run（主流程照常跑），但前端需要知道「你 @ 的人不存在 / 有歧义」，
    否则用户看到的是「没人回我」而不是「你 @ 错了」。单聊无 mention 时 payload 为 None，直接透传。
    """
    if payload and payload.get("errors"):
        yield _sse({
            "event": "mentionErrors",
            "errors": payload.get("errors") or [],
            "mentionedBotIds": payload.get("mentionedBotIds") or [],
            "ok": bool(payload.get("ok", False)),
        })
    yield from gen


def _multi_bot_stream(
    base_state: dict[str, Any],
    plan: Any,
) -> Any:
    """Phase 4：群聊多 Bot 顺序回复。

    依次对 plan 里的每个 Bot 跑一次 _stream，各自以 Bot 身份落库回复；
    用户消息只由第一个 Bot 落库一次（save_user_message=False 给后续 Bot）。
    每个 Bot 用独立的 run 记录，前端可据 meta.runId 区分。
    """
    for idx, bot in enumerate(getattr(plan, "bots", []) or []):
        st = dict(base_state)
        # 每个 Bot 独立的历史预算：长群里多 Bot 回复不会让各自上下文无限变大
        st["history"] = _recent_history(
            str(base_state.get("session_id") or ""),
            str(base_state.get("user_id") or ""),
            thread_id=str(base_state.get("thread_id") or ""),
            max_tokens=1500,
        )
        st.update(
            {
                "bot_id": _bot_key(bot),
                "bot_name": str(bot.get("name") or ""),
                "bot_avatar": str(bot.get("avatar") or ""),
                "bot_persona": str(bot.get("persona") or ""),
                "bot_agent_prompt": load_agent_prompt(str(bot.get("agentId") or bot.get("agent_id") or "")),
                "bot_model": str(bot.get("model") or ""),
            }
        )
        yield from _stream(st, save_user_message=(idx == 0))


@app.post("/api/agent/groups")
def create_agent_group(body: GroupCreateRequest, authorization: str | None = Header(default=None)):
    """建群：默认成员是「我 + 教学机器人」，可选再加「通知机器人」。"""
    token = _require_token(authorization)
    group = store.create_group(
        _user_key(token),
        body.title,
        kind="group" if body.kind != "direct" else "direct",
        with_notify=body.withNotifyBot,
    )
    return {"group": group}


@app.patch("/api/agent/groups/{group_id}")
def rename_agent_group(group_id: str, body: GroupUpdateRequest, authorization: str | None = Header(default=None)):
    token = _require_token(authorization)
    if not store.rename_group(group_id, _user_key(token), body.title):
        raise HTTPException(status_code=404, detail="群聊不存在，或者不是你的群")
    return {"group": store.get_group(group_id, _user_key(token))}


@app.delete("/api/agent/groups/{group_id}")
def delete_agent_group(group_id: str, authorization: str | None = Header(default=None)):
    token = _require_token(authorization)
    if not store.delete_group(group_id, _user_key(token)):
        raise HTTPException(status_code=404, detail="群聊不存在，或者不是你的群")
    return {"ok": True, "groupId": group_id}


@app.post("/api/agent/groups/{group_id}/notify")
def notify_agent_group(
    group_id: str,
    body: GroupNotifyRequest,
    authorization: str | None = Header(default=None),
):
    """通知机器人往群里发一条消息（落库 + 实时广播）。

    诚实说明：这是站内群消息，不是微信 / 短信 / App 推送。
    群成员都能在自己的端上看到这条消息。
    """
    token = _require_token(authorization)
    user_id = _user_key(token)
    group = store.get_group(group_id, user_id)
    if group is None:
        raise HTTPException(status_code=404, detail="群不存在，或你不是成员")
    message = store.notify_group(group_id, user_id, body.message.strip())
    if message is None:
        raise HTTPException(status_code=404, detail="群不存在，或你不是成员")
    member_ids = [
        m.get("id") or m.get("userId")
        for m in group["members"]
        if m.get("type") in ("owner", "member")
    ]
    bus.publish_group_message(group_id, user_id, member_ids, {"event": "message", **message})
    return {"ok": True, "message": message}


@app.get("/api/agent/groups/{group_id}/messages")
def group_messages(group_id: str, authorization: str | None = Header(default=None), limit: int = 100, threadId: str = ""):
    token = _require_token(authorization)
    return {"messages": store.list_messages(
        group_id, user_id=_user_key(token), limit=limit, thread_id=threadId
    )}


@app.get("/api/agent/groups/{group_id}/pending")
def group_pending(group_id: str, authorization: str | None = Header(default=None)):
    token = _require_token(authorization)
    return {"confirmations": store.list_pending(group_id, _user_key(token))}


class GroupMembersAddRequest(BaseModel):
    members: list[dict[str, Any]] = Field(min_length=1, max_length=20)


class BotCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=20)
    avatar: str = Field(default="", max_length=4)
    desc: str = Field(default="", max_length=120)
    persona: str = Field(default="", max_length=500)
    agentId: str = Field(default="course-builder", max_length=60)
    model: str = Field(default="", max_length=80)
    toolsAllow: list[str] = Field(default_factory=list)
    toolsDeny: list[str] = Field(default_factory=list)
    mentionName: str = Field(default="", max_length=20)
    # OpenMausBot 对齐字段：创建时即可设置身份/状态/记忆
    soul: str = Field(default="", max_length=2000)
    color: str = Field(default="", max_length=40)
    activity: str = Field(default="", max_length=40)
    pinned: bool = False
    peers: list[str] = Field(default_factory=list)
    memoryEnabled: bool = False
    mainThreadId: str = Field(default="", max_length=100)


class BotUpdateRequest(BaseModel):
    name: str | None = Field(default=None, max_length=20)
    avatar: str | None = Field(default=None, max_length=4)
    desc: str | None = Field(default=None, max_length=120)
    persona: str | None = Field(default=None, max_length=500)
    active: bool | None = None
    agentId: str | None = Field(default=None, max_length=60)
    model: str | None = Field(default=None, max_length=80)
    toolsAllow: list[str] | None = None
    toolsDeny: list[str] | None = None
    mentionName: str | None = Field(default=None, max_length=20)
    # OpenMausBot 对齐字段
    soul: str | None = Field(default=None, max_length=2000)
    color: str | None = Field(default=None, max_length=40)
    activity: str | None = Field(default=None, max_length=40)
    pinned: bool | None = None
    peers: list[str] | None = None
    memoryEnabled: bool | None = None
    mainThreadId: str | None = Field(default=None, max_length=100)


class ThreadCreateRequest(BaseModel):
    sessionId: str = Field(min_length=1, max_length=80)
    title: str = Field(default="", max_length=120)
    botId: str = Field(default="", max_length=100)


class ThreadUpdateRequest(BaseModel):
    status: str | None = Field(default=None, max_length=40)
    pinned: bool | None = None


class MarkReadRequest(BaseModel):
    sessionId: str = Field(min_length=1, max_length=80)


class BotProactiveRequest(BaseModel):
    botId: str = Field(min_length=1, max_length=60)
    sessionId: str = Field(min_length=1, max_length=80)
    message: str = Field(min_length=1, max_length=2000)
    # 给了 prompt 就按 Bot 身份用本地模型生成发话内容；不给则用 message（兼容旧调用）
    prompt: str = Field(default="", max_length=2000)


class FriendCreateRequest(BaseModel):
    botId: str = Field(min_length=1, max_length=60)


class FriendRequestCreate(BaseModel):
    userId: str = Field(min_length=1, max_length=120)
    nickname: str = Field(default="", max_length=40)
    role: str = Field(default="", max_length=20)
    avatar: str = Field(default="", max_length=300)


class FriendChatCreate(BaseModel):
    peerId: str = Field(min_length=1, max_length=120)


class HumanMessageRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)


class GroupBotAddRequest(BaseModel):
    botId: str = Field(min_length=1, max_length=60)


class AutoSpeakUpdateRequest(BaseModel):
    enabled: bool = True
    botId: str = Field(default="bot-teaching", min_length=1, max_length=60)
    intervalSeconds: int = Field(default=600, ge=60, le=86400)


@app.get("/api/agent/bots")
def list_agent_bots(authorization: str | None = Header(default=None)):
    """机器人 roster：教学/通知默认有，可再自定义几个。"""
    token = _require_token(authorization)
    return {"bots": store.list_bots(_user_key(token))}


@app.post("/api/agent/bots")
def create_agent_bot(body: BotCreateRequest, authorization: str | None = Header(default=None)):
    token = _require_token(authorization)
    return {"bot": store.create_bot(
        _user_key(token), body.name, body.avatar, body.desc, body.persona,
        agent_id=body.agentId, model=body.model,
        tools_allow=body.toolsAllow, tools_deny=body.toolsDeny,
        mention_name=body.mentionName,
        soul=body.soul, color=body.color, activity=body.activity,
        pinned=body.pinned, peers=body.peers,
        memory_enabled=body.memoryEnabled, main_thread_id=body.mainThreadId,
    )}


@app.patch("/api/agent/bots/{bot_id}")
def update_agent_bot(bot_id: str, body: BotUpdateRequest, authorization: str | None = Header(default=None)):
    token = _require_token(authorization)
    raw = body.model_dump(exclude_none=True)
    mapped: dict[str, Any] = {}
    for camel, snake in (
        ("agentId", "agent_id"),
        ("toolsAllow", "tools_allow"),
        ("toolsDeny", "tools_deny"),
        ("mentionName", "mention_name"),
        ("soul", "soul"),
        ("color", "color"),
        ("activity", "activity"),
        ("pinned", "pinned"),
        ("peers", "peers"),
        ("memoryEnabled", "memory_enabled"),
        ("mainThreadId", "main_thread_id"),
    ):
        if camel in raw:
            value = raw.pop(camel)
            if camel == "peers" and isinstance(value, list):
                value = ",".join(str(x) for x in value)
            mapped[snake] = value
    mapped.update(raw)
    result = store.update_bot(bot_id, _user_key(token), **mapped)
    if result is None:
        raise HTTPException(status_code=404, detail="机器人不存在，或不是你的")
    return {"bot": result}


@app.get("/api/agent/threads")
def list_threads(sessionId: str = "", authorization: str | None = Header(default=None)):
    token = _require_token(authorization)
    owner = _user_key(token)
    # 不传 sessionId 时列出该用户全部线程，避免刷新页面换 sessionId 后线程“消失”
    threads = store.list_threads(sessionId, owner) if sessionId else store.list_all_threads(owner)
    return {"threads": threads}


@app.post("/api/agent/threads")
def create_thread(body: ThreadCreateRequest, authorization: str | None = Header(default=None)):
    token = _require_token(authorization)
    return {"thread": store.create_thread(
        body.sessionId, _user_key(token), title=body.title, bot_id=body.botId
    )}


@app.post("/api/agent/threads/{thread_id}/status")
def update_thread(thread_id: str, body: ThreadUpdateRequest, authorization: str | None = Header(default=None)):
    token = _require_token(authorization)
    ok = store.set_thread_status(thread_id, _user_key(token), body.status or "active", body.pinned)
    if not ok:
        raise HTTPException(status_code=404, detail="线程不存在，或不是你的")
    return {"ok": True, "thread": store.get_thread(thread_id, _user_key(token))}


@app.post("/api/agent/mark-read")
def mark_read(body: MarkReadRequest, authorization: str | None = Header(default=None)):
    token = _require_token(authorization)
    store.mark_read(body.sessionId, _user_key(token))
    return {"ok": True, "unread": 0}


@app.post("/api/agent/groups/{group_id}/pin")
def pin_group(group_id: str, pinned: bool = True, authorization: str | None = Header(default=None)):
    token = _require_token(authorization)
    result = store.set_group_pinned(group_id, _user_key(token), pinned)
    if result is None:
        raise HTTPException(status_code=404, detail="群不存在，或不是你的")
    return {"ok": True, "group": result}


@app.delete("/api/agent/bots/{bot_id}")
def delete_agent_bot(bot_id: str, authorization: str | None = Header(default=None)):
    token = _require_token(authorization)
    user_id = _user_key(token)
    # 先判归属：不存在 / 非本人 → 404（不泄露存在性）；默认 Bot → 409（不可删）
    if bot_id in store.DEFAULT_BOT_IDS:
        raise HTTPException(status_code=409, detail="默认机器人不能删")
    if store.get_bot(bot_id, user_id) is None:
        raise HTTPException(status_code=404, detail="机器人不存在，或不是你的")
    if not store.delete_bot(bot_id, user_id):
        raise HTTPException(status_code=409, detail="删除失败")
    return {"ok": True, "botId": bot_id}


@app.post("/api/agent/bots/{bot_id}/proactive")
def bot_proactive(bot_id: str, body: BotProactiveRequest, authorization: str | None = Header(default=None)):
    """机器人主动发一条消息到指定会话（好友 / 群）。

    - 不给 prompt：内容由调用方给（兼容旧行为，站内消息、非外部推送）
    - 给了 prompt：按该 Bot 的人设 + 绑定子 Agent 的规则，用本地模型生成内容；
      模型未配置时返回 503，不回模板、不假装自主生成
    """
    token = _require_token(authorization)
    user_id = _user_key(token)
    content = body.message.strip()
    generated = False
    if body.prompt.strip():
        bot = store.get_bot(bot_id, user_id)
        if bot is None:
            raise HTTPException(status_code=404, detail="机器人不存在，或不是你的")
        from app.llm import ModelUnavailable, chat

        persona = str(bot.get("persona") or "").strip()
        # 主动发话是消息层行为，不是工具执行；只注入人设，不注入子 Agent 的领域规则，
        # 否则模型会把「我是课程域助手」误读成「我不能发消息」。
        system = f"你是「{bot.get('name') or '机器人'}」，正在群里主动说一句话。" + (
            f"\n你的人设与语气：{persona}" if persona else ""
        ) + "\n就说一句话，一两短句，像真人发言，不要拒绝、不要解释你能做什么。"
        try:
            content, _ = chat([
                {"role": "system", "content": system},
                {"role": "user", "content": body.prompt.strip()},
            ], max_tokens=300, model_name=str(bot.get("model") or ""))
            generated = True
        except ModelUnavailable as exc:
            raise HTTPException(status_code=503, detail=f"模型不可用，没有生成主动消息：{exc}") from exc
    message = store.bot_proactive_message(bot_id, user_id, body.sessionId, content)
    if message is None:
        raise HTTPException(status_code=404, detail="会话不存在，或该机器人不在里面")
    group = store.get_group(body.sessionId, user_id)
    member_ids = [
        m.get("id") or m.get("userId")
        for m in (group["members"] if group else [])
        if m.get("type") in ("owner", "member")
    ]
    bus.publish_group_message(body.sessionId, user_id, member_ids, {"event": "message", **message})
    return {"ok": True, "message": message, "generatedByModel": generated}


@app.post("/api/agent/friends")
def create_friend(body: FriendCreateRequest, authorization: str | None = Header(default=None)):
    """和某个机器人建立 1:1 好友会话。"""
    token = _require_token(authorization)
    user_id = _user_key(token)
    group = store.create_friend_group(user_id, body.botId)
    return {"group": group}


# ---------------- 真人好友：搜索 / 申请 / 通过 / 开聊 ----------------

@app.get("/api/agent/directory")
def agent_directory(keyword: str = "", authorization: str | None = Header(default=None)):
    """按昵称 / 邮箱 / 账号搜人（加好友用），代理 VTR 的用户目录。"""
    token = _require_token(authorization)
    import httpx

    base = config.VTR_BASE_URL.rstrip("/")
    try:
        with httpx.Client(timeout=10) as client:
            resp = client.get(
                f"{base}/api/users/directory",
                params={"keyword": keyword.strip()},
                headers={"Authorization": f"Bearer {token}"},
            )
        data = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"用户目录暂时不可用：{exc}")
    if resp.status_code >= 400 or data.get("code") not in (200, None):
        raise HTTPException(status_code=502, detail=data.get("message") or "用户目录搜索失败")
    return {"users": data.get("data") or []}


@app.get("/api/agent/friends")
def list_agent_friends(authorization: str | None = Header(default=None)):
    """真人好友：已通过 / 别人申请我 / 我申请别人。"""
    token = _require_token(authorization)
    user_id = _user_key(token)
    return {
        "friends": store.list_friends(user_id, "accepted"),
        "incoming": store.list_friends(user_id, "pending_in"),
        "outgoing": store.list_friends(user_id, "pending_out"),
    }


@app.post("/api/agent/friends/request")
def request_agent_friend(body: FriendRequestCreate, authorization: str | None = Header(default=None)):
    """发起好友申请。对方之前申请过我的话，这次点击直接互相通过。"""
    token = _require_token(authorization)
    me = _profile(token)
    result = store.send_friend_request(
        _user_key(token), me["name"], me["role"], me["avatar"],
        body.userId, body.nickname or body.userId, body.role, body.avatar,
    )
    if result.get("status") == "invalid":
        raise HTTPException(status_code=400, detail=result.get("message") or "不能加自己为好友")
    if result.get("status") == "accepted":
        bus.publish(f"user:{body.userId}", {"event": "friend_accepted", "peerId": _user_key(token)})
    else:
        bus.publish(f"user:{body.userId}", {"event": "friend_request", "peerId": _user_key(token)})
    return {"friend": result}


@app.post("/api/agent/friends/requests/{peer_id}/accept")
def accept_agent_friend(peer_id: str, authorization: str | None = Header(default=None)):
    token = _require_token(authorization)
    me = _profile(token)
    user_id = _user_key(token)
    result = store.respond_friend_request(user_id, peer_id, True, me["name"], me["role"])
    if result is None:
        raise HTTPException(status_code=404, detail="没有找到这条好友申请")
    bus.publish(f"user:{peer_id}", {"event": "friend_accepted", "peerId": user_id})
    return {"friend": result}


@app.post("/api/agent/friends/requests/{peer_id}/reject")
def reject_agent_friend(peer_id: str, authorization: str | None = Header(default=None)):
    token = _require_token(authorization)
    result = store.respond_friend_request(_user_key(token), peer_id, False)
    if result is None:
        raise HTTPException(status_code=404, detail="没有找到这条好友申请")
    return {"friend": result}


@app.post("/api/agent/friends/{peer_id}/chat")
def open_agent_friend_chat(peer_id: str, authorization: str | None = Header(default=None)):
    """点好友开聊：返回（必要时补建）两个人的 1:1 会话。"""
    token = _require_token(authorization)
    me = _profile(token)
    group = store.open_friend_chat(_user_key(token), peer_id, me["name"])
    if group is None:
        raise HTTPException(status_code=404, detail="还不是好友，先加好友再聊")
    return {"group": group}


@app.delete("/api/agent/friends/{peer_id}")
def delete_agent_friend(peer_id: str, authorization: str | None = Header(default=None)):
    """删好友：关系 + 1:1 会话和消息一起删。"""
    token = _require_token(authorization)
    if not store.remove_friend(_user_key(token), peer_id):
        raise HTTPException(status_code=404, detail="好友关系不存在")
    return {"ok": True, "peerId": peer_id}


@app.post("/api/agent/groups/{group_id}/messages")
def post_human_message(group_id: str, body: HumanMessageRequest, authorization: str | None = Header(default=None)):
    """纯真人会话发消息：只落库 + 广播，不触发教学机器人。

    有机器人的会话仍走 /api/agent/run/stream，这里直接拒绝，避免两个入口打架。
    """
    token = _require_token(authorization)
    user_id = _user_key(token)
    group = store.get_group(group_id, user_id)
    if group is None:
        raise HTTPException(status_code=404, detail="会话不存在，或你不是成员")
    if any(m.get("type") == "bot" for m in group["members"]):
        raise HTTPException(status_code=409, detail="这个会话里有机器人，请用 /api/agent/run/stream 发送")
    me = _profile(token)
    message = _save_message(
        group_id, user_id, "user", body.message.strip(),
        sender_id=user_id, sender_name=me["name"], sender_type="user",
        group_broadcast=True,
    )
    return {"message": message}


@app.post("/api/agent/groups/{group_id}/members")
def add_group_members(group_id: str, body: GroupMembersAddRequest, authorization: str | None = Header(default=None)):
    """owner 往群里拉人。body.members: [{userId, name, role?}, ...]"""
    token = _require_token(authorization)
    result = store.add_group_members(group_id, _user_key(token), body.members)
    if result is None:
        raise HTTPException(status_code=404, detail="群不存在，或你不是群主")
    return {"group": result}


@app.delete("/api/agent/groups/{group_id}/members/{user_key}")
def remove_group_member(group_id: str, user_key: str, authorization: str | None = Header(default=None)):
    """owner 把某个成员移出群。bot 和群主自己不能移。"""
    token = _require_token(authorization)
    result = store.remove_group_member(group_id, _user_key(token), user_key)
    if result is None:
        raise HTTPException(status_code=404, detail="群不存在，或你不是群主")
    return {"group": result}


@app.get("/api/agent/groups/{group_id}/candidates")
def group_candidates(group_id: str, authorization: str | None = Header(default=None)):
    """拉人时的候选列表：当前用户（教师）名下所有教学班的学生。
    只读，不写 VTR 任何数据。"""
    import httpx as _httpx
    token = _require_token(authorization)
    user_id = _user_key(token)
    group = store.get_group(group_id, user_id)
    if group is None:
        raise HTTPException(status_code=404, detail="群不存在，或你不是成员")
    if group["ownerId"] != user_id:
        raise HTTPException(status_code=403, detail="只有群主可以拉人")
    base = config.VTR_BASE_URL.rstrip("/")
    headers = {"Authorization": f"Bearer {token}"}
    seen: dict[str, dict[str, Any]] = {}
    try:
        with _httpx.Client(timeout=15) as client:
            classrooms = client.get(f"{base}/api/classrooms/my-classrooms", headers=headers).json()
            for room in ((classrooms.get("data") or {}).get("list") or []):
                room_id = room.get("id")
                if not room_id:
                    continue
                stu_resp = client.get(f"{base}/api/classrooms/{room_id}/students", headers=headers).json()
                for stu in ((stu_resp.get("data") or {}).get("list") or []):
                    uid = str(stu.get("id") or "")
                    if not uid or uid in seen:
                        continue
                    seen[uid] = {
                        "userId": uid,
                        "username": stu.get("username") or "",
                        "name": stu.get("nickname") or stu.get("username") or f"学生{uid}",
                        "role": "STUDENT",
                        "classroomId": room_id,
                        "classroomName": room.get("className") or "",
                    }
    except Exception:  # noqa: BLE001
        pass
    # 已经在群里的不返回；把 VTR userId 映射成 agent-service 的 user key（JWT sub = email）
    existing_ids = {m.get("id") or m.get("userId") for m in group["members"]}
    candidates = []
    for k, v in seen.items():
        email = v.get("username") or ""
        user_key = f"u{email}" if email else f"u{k}"
        if user_key in existing_ids:
            continue
        candidates.append({**v, "userId": user_key})
    return {"candidates": candidates, "group": group}


# ---------------- 群里的机器人 + 自动发言（模板） ----------------

@app.get("/api/agent/groups/{group_id}/bots")
def group_bots(group_id: str, authorization: str | None = Header(default=None)):
    """群里的机器人 / 还能拉进群的机器人（只读）。"""
    token = _require_token(authorization)
    user_id = _user_key(token)
    group = store.get_group(group_id, user_id)
    if group is None:
        raise HTTPException(status_code=404, detail="群不存在，或你不是成员")
    in_ids = {
        m.get("id") or m.get("userId")
        for m in group["members"]
        if m.get("type") == "bot"
    }
    roster = store.list_bots(user_id)
    return {
        "inGroup": [b for b in roster if b["botId"] in in_ids],
        "available": [b for b in roster if b["botId"] not in in_ids],
    }


@app.post("/api/agent/groups/{group_id}/bots")
def add_group_bot(group_id: str, body: GroupBotAddRequest, authorization: str | None = Header(default=None)):
    """群主把自己的机器人拉进群。"""
    token = _require_token(authorization)
    user_id = _user_key(token)
    group = store.get_group(group_id, user_id)
    if group is None or group["ownerId"] != user_id:
        raise HTTPException(status_code=403, detail="只有群主可以往群里加机器人")
    result = store.add_group_bot(group_id, user_id, body.botId)
    if result is None:
        raise HTTPException(status_code=404, detail="机器人不存在，或者不是你的机器人")
    return {"group": result}


@app.delete("/api/agent/groups/{group_id}/bots/{bot_id}")
def remove_group_bot(group_id: str, bot_id: str, authorization: str | None = Header(default=None)):
    """群主把机器人移出群；教学机器人是群问答入口，不能移。"""
    token = _require_token(authorization)
    user_id = _user_key(token)
    group = store.get_group(group_id, user_id)
    if group is None or group["ownerId"] != user_id:
        raise HTTPException(status_code=403, detail="只有群主可以移出机器人")
    if bot_id == "bot-teaching":
        raise HTTPException(status_code=409, detail="教学机器人是群问答入口，不能移出")
    result = store.remove_group_bot(group_id, user_id, bot_id)
    if result is None:
        raise HTTPException(status_code=404, detail="机器人不在这个群里")
    return {"group": result}


@app.get("/api/agent/groups/{group_id}/auto-speak")
def read_auto_speak(group_id: str, authorization: str | None = Header(default=None)):
    """读群的自动发言设置（默认关闭）。"""
    token = _require_token(authorization)
    result = store.get_auto_speak(group_id, _user_key(token))
    if result is None:
        raise HTTPException(status_code=404, detail="群不存在，或你不是成员")
    return {"autoSpeak": result, "scheduler": autospeak.status()}


@app.put("/api/agent/groups/{group_id}/auto-speak")
def write_auto_speak(group_id: str, body: AutoSpeakUpdateRequest, authorization: str | None = Header(default=None)):
    """群主开启 / 关闭某个机器人的自动发言。

    诚实边界：内容是模板轮换，不接大模型；发的是站内群消息。
    """
    token = _require_token(authorization)
    user_id = _user_key(token)
    group = store.get_group(group_id, user_id)
    if group is None or group["ownerId"] != user_id:
        raise HTTPException(status_code=403, detail="只有群主可以配置自动发言")
    result = store.set_auto_speak(
        group_id, user_id, body.botId,
        interval_seconds=body.intervalSeconds, enabled=body.enabled,
    )
    if result is None:
        raise HTTPException(status_code=400, detail="这个机器人不在群里，先把它拉进群")
    return {"autoSpeak": result, "scheduler": autospeak.status()}


@app.post("/api/agent/auto-speak/tick")
def auto_speak_tick(authorization: str | None = Header(default=None)):
    """手动触发一次到期检查（异步：本地模型生成慢，不阻塞 HTTP）。"""
    _require_token(authorization)
    return autospeak.tick_async()


@app.get("/api/agent/auto-speak/tick-result")
def auto_speak_tick_result(authorization: str | None = Header(default=None)):
    """读取最近一次手动 tick 的结果。"""
    _require_token(authorization)
    return autospeak.tick_result()


@app.post("/api/agent/artifacts/publish")
def publish_artifact_to_course(body: dict, authorization: str | None = Header(default=None)):
    """把一份 AI 产物（PPT / 教案）生成真实文件并放进课程对应位置。

    前端「AI 产物」页的「放到课程」按钮调用；也支持给没有课程的老产物补选课程。
    """
    token = _require_token(authorization)
    artifact_id = body.get("artifactId")
    if not artifact_id:
        raise HTTPException(status_code=400, detail="缺少 artifactId")
    from app.publish import fetch_artifact, publish_content

    try:
        artifact = fetch_artifact(artifact_id, token)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"读取 AI 产物失败：{exc}") from exc
    course_id = body.get("courseId") or artifact.get("courseId")
    info = publish_content(
        title=str(artifact.get("title") or ""),
        content=str(artifact.get("content") or ""),
        course_id=course_id,
        token=token,
        task_type=str(artifact.get("taskType") or ""),
        kind="",
    )
    if not info.get("published"):
        reason = info.get("reason") or ""
        detail = (
            "这份产物不是 PPT / 教案，暂不支持自动归档到课程。"
            if reason == "not_exportable"
            else "请先选择要放进的课程。" if reason == "no_course"
            else f"归档失败：{reason}" if reason else "归档失败"
        )
        raise HTTPException(status_code=400, detail=detail)
    # 重发同一份产物 → 工作台里定稿时记的落地链接要跟着换到新文件，
    # 否则点开的是已经删掉的历史版本。
    owner = _user_key(token)
    store.update_outer_landing(
        owner,
        str(artifact_id),
        {
            "landed": True,
            "landingType": "COURSEWARE",
            "landingRef": str(info.get("coursewareId") or ""),
            "businessPath": info.get("path") or "",
            "businessLabel": info.get("resourceLabel") or "",
            "businessCourse": info.get("courseName") or "",
            "fileName": info.get("fileName") or "",
            "landingNote": (
                f"已放到《{info.get('courseName') or '课程'}》→ "
                f"{info.get('resourceLabel')}（{info.get('fileName')}），"
                "可直接在课程里打开；同时保留在「AI 产物」待审核。"
            ),
        },
    )
    return info


@app.get("/api/agent/outer/recent")
def outer_recent(authorization: str | None = Header(default=None)):
    """最近一次动过的任务（含已定稿）+ 最近任务列表，供工作台切换。

    以前只取 active：任务一旦定稿就再也打不开，教师点「外循环工作台」看到的
    是很久以前没跑完的空任务，误以为「写的东西没了」。
    """
    token = _require_token(authorization)
    owner = _user_key(token)
    task = store.recent_outer_task(owner)
    if task is None:
        return {"board": None, "recent": []}
    from app import outer_loop

    board = outer_loop.execute(
        "outer.task_review", {"taskId": str(task["taskId"])},
        {"user_id": owner, "session_id": str(task.get("sessionId") or "")},
    )
    recent = [
        {
            "taskId": t["taskId"],
            "title": t["title"],
            "status": t["status"],
            "updatedAt": t["updatedAt"],
        }
        for t in store.list_outer_tasks(owner, 8)
        if t.get("status") != "archived"
    ]
    return {"board": board, "recent": recent}


@app.get("/api/agent/outer/board")
def outer_board(taskId: str, authorization: str | None = Header(default=None)):
    """外循环工作台：返回任务面板快照（子项 + 生成结果 + 版本）。"""
    token = _require_token(authorization)
    owner = _user_key(token)
    task = store.get_outer_task(taskId, owner)
    if task is None:
        raise HTTPException(status_code=404, detail="外循环任务不存在，或不是你的")
    from app import outer_loop

    board = outer_loop.execute(
        "outer.task_review", {"taskId": taskId},
        {"user_id": owner, "session_id": task.get("sessionId", "")},
    )
    return {"board": board}


@app.post("/api/agent/outer/action")
def outer_action(body: dict[str, Any], authorization: str | None = Header(default=None)):
    """外循环工作台动作：generate / revise。"""
    token = _require_token(authorization)
    owner = _user_key(token)
    from app import outer_loop

    action = str(body.get("action") or "")
    tool = (
        "outer.task_generate" if action == "generate"
        else "outer.task_revise" if action == "revise"
        else "outer.task_submit" if action == "submit"
        else "outer.task_config" if action == "config"
        else "outer.task_run" if action == "run"
        else "outer.reply_to_human" if action == "reply"
        else ""
    )
    if not tool:
        raise HTTPException(status_code=400, detail="未知的外循环动作")
    state = {"user_id": owner, "session_id": str(body.get("sessionId") or ""), "token": token}
    if tool == "outer.task_config":
        result = outer_loop.execute(tool, {k: v for k, v in body.items() if k != "action"}, state)
        board = outer_loop.execute("outer.task_review", {"taskId": str(body.get("taskId") or "")}, state)
        return {"result": result, "board": board}
    if tool == "outer.task_submit":
        from app import outer_loop as _ol
        result = _ol.execute(tool, {k: v for k, v in body.items() if k != "action"},
                             state)
        board = _ol.execute("outer.task_review", {"taskId": str(body.get("taskId") or "")},
                            {"user_id": owner, "session_id": str(body.get("sessionId") or "")})
        return {"result": result, "board": board}
    # 本地模型生成较慢：后台执行，立即返回；前端轮询 board 看结果
    import threading

    args = {k: v for k, v in body.items() if k != "action"}

    def work() -> None:
        try:
            outer_loop.execute(tool, args, state)
        except Exception as exc:  # noqa: BLE001
            import logging
            logging.getLogger("app.outer").exception("外循环后台动作失败: %s", exc)

    threading.Thread(target=work, daemon=True, name="outer-action").start()
    return {"started": True, "taskId": str(body.get("taskId") or "")}


@app.get("/api/agent/outer/engine")
def outer_engine_status(taskId: str = "", authorization: str | None = Header(default=None)):
    """真正的外循环引擎状态：完成度 / 阶段 / 退出原因 / 各轮次回填摘要。"""
    token = _require_token(authorization)
    owner = _user_key(token)
    from app.memory import store
    task = None
    if taskId:
        task = store.get_outer_task(taskId, owner)
    if task is None:
        task = store.active_outer_task(owner)
    if task is None:
        raise HTTPException(status_code=404, detail="没有外循环任务")
    items = store.outer_items(str(task["taskId"]))
    backfills = []
    for it in items:
        raw = it.get("instruction") or ""
        if "【阶段上下文" in raw or "【上一轮未达标" in raw:
            backfills.append({"seq": it["seq"], "label": it["label"], "snippet": raw[:600]})
    return {
        "taskId": task["taskId"], "title": task["title"], "status": task["status"],
        "exitReason": task.get("exitReason") or "", "currentStage": int(task.get("currentStage") or 1),
        "pendingQuestion": task.get("pendingQuestion") or "",
        "running": bool(task.get("engineRunning")),
        "totalStages": len({int(it.get("stage") or 1) for it in items}) or 1,
        "maxRounds": int(task.get("maxRounds") or 5), "autoTick": bool(task.get("autoTick")),
        "items": [
            {"seq": it["seq"], "label": it["label"], "stage": int(it.get("stage") or 1),
             "done": bool(it.get("done")), "roundNo": int(it.get("roundNo") or 0),
             "acceptance": it.get("acceptance") or [], "content": it.get("generated") or ""}
            for it in items
        ],
        "backfills": backfills,
    }


@app.get("/api/agent/sessions")
def agent_sessions(authorization: str | None = Header(default=None), limit: int = 50):
    """老接口兼容：会话列表（sessionId 与 groupId 同值）。"""
    _require_token(authorization)
    user_id = _user_key(authorization.split(" ", 1)[1].strip()) if authorization else "unknown"
    return {"sessions": store.list_sessions(user_id, limit=limit)}


@app.get("/api/agent/sessions/{session_id}/messages")
def agent_messages(session_id: str, authorization: str | None = Header(default=None), limit: int = 100):
    """会话消息历史：按时间正序返回。"""
    token = _require_token(authorization)
    return {"messages": store.list_messages(session_id, user_id=_user_key(token), limit=limit)}


@app.get("/api/agent/sessions/{session_id}/pending")
def agent_pending(session_id: str, authorization: str | None = Header(default=None)):
    """重进聊天页时还原还没处理的确认卡。"""
    token = _require_token(authorization)
    return {"confirmations": store.list_pending(session_id, _user_key(token))}


@app.get("/api/agent/channel/stream")
def agent_channel_stream(authorization: str | None = Header(default=None)):
    """用户级消息频道（SSE）：新消息 / 新会话实时推给所有在线端。

    这是本机的轻量广播（app/bus.py），不是 Redis；消息本身已持久化在 SQLite，
    所以离线端重连后仍能用 REST 历史接口补齐。
    """
    token = _require_token(authorization)
    user_id = _user_key(token)

    def gen() -> Any:
        q = bus.subscribe(f"user:{user_id}")
        try:
            yield _sse({"event": "ready", "bus": "in-process", "topic": f"user:{user_id}"})
            while True:
                try:
                    event = q.get(timeout=15)
                except queue.Empty:
                    yield ": keep-alive\n\n"
                    continue
                yield _sse(event)
        finally:
            bus.unsubscribe(f"user:{user_id}", q)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )


def _recent_history(
    session_id: str, user_id: str, max_tokens: int | None = None, thread_id: str = ""
) -> list[dict[str, Any]]:
    """取同一会话的最近消息，从新往旧收集到 token 预算为止，再按时间正序返回。

    工具结果 / 名单 / 成绩这类事实永远只来自接口，不靠历史内容断言；
    历史只用于自由问答的上下文，且按预算截断，防止长群烧 token。
    """
    from app.usage.tokens import budget_from_env, estimate_tokens

    if max_tokens is None:
        max_tokens = min(budget_from_env(), 2000)  # 历史最多占预算的 1/4
    try:
        rows = store.list_messages(session_id, user_id=user_id, limit=100, thread_id=thread_id)
    except Exception:  # noqa: BLE001 - 历史读取失败降级为无历史
        return []
    picked: list[dict[str, Any]] = []
    used = 0
    for item in reversed(rows):
        content = str(item.get("content") or "").strip()
        if not content:
            continue
        cost = estimate_tokens(content) + 4
        if used + cost > max_tokens:
            break
        picked.append({"role": item.get("role"), "content": content[:2000]})
        used += cost
        if len(picked) >= 20:
            break
    picked.reverse()
    return picked


@app.post("/api/agent/run/stream")
def run_stream(body: RunRequest, authorization: str | None = Header(default=None)):
    token = _require_token(authorization)
    user_id = _user_key(token)  # 只用于隔离会话，不解析身份；权限仍由 VTR 裁决
    # 没指定会话时走该用户固定的主会话，不再每次生成 sess_<随机> 把侧栏堆满
    session_id = body.sessionId or f"chat_{user_id}"

    # 多轮接续：「就是这个名字，继续做吧」是对上一轮反问的确认。
    # 直接从库里取最近一条 assistant 消息里的建议，把模糊回复改写成明确指令，
    # 避免落到模型自由回答的「待命状态」。
    raw_message = body.message
    confirm_words = ("继续做", "继续吧", "就这个名", "就是这个名字", "就这名", "好的，建", "确认建")
    if any(w in raw_message for w in confirm_words):
        recent = store.list_messages(session_id, user_id=user_id, limit=8)
        for item in reversed(recent):
            if item.get("role") != "assistant":
                continue
            content = str(item.get("content") or "")
            import re as _re

            m = _re.search(r"先帮我建一门\s*《([^》]{1,60})》", content)
            if m:
                body.message = f"帮我建一门《{m.group(1).strip()}》"
                break
            if "课件要挂在某门课程下" in content:
                body.message = "生成一份课件大纲"
                break

    # Phase 3：@mention 解析。只在「群聊」里解析（单聊没有可 @ 的 Bot）。
    # 解析是纯函数，失败不影响主流程（错误以 mentionErrors 事件回给前端，不炸 run）。
    mention_ids: list[str] = []
    mention_payload: dict[str, Any] | None = None
    parsed = None
    bots: list[dict[str, Any]] = []
    group: dict[str, Any] | None = None
    try:
        group = store.get_group(session_id, user_id) if body.sessionId else None
        # @ 解析不依赖 group 是否预先存在：/agent 单聊第一次发消息时 group 还没落库，
        # 但用户已经 @ 了目标 Bot，此时也必须解析到。
        bots = [b for b in store.list_bots(user_id) if b.get("active", True)]
        parsed = parse_mentions(body.message, bots)
        mention_ids = parsed.mentioned_bot_ids
        mention_payload = {
            "mentionedBotIds": parsed.mentioned_bot_ids,
            "mentioned": parsed.mentioned,
            "text": parsed.text,
            "errors": parsed.errors,
            "ok": parsed.ok,
        }
    except Exception:  # noqa: BLE001 - 解析失败降级为「无 mention」，不阻断对话
        mention_ids = []
        mention_payload = None
        parsed = None
        bots = []

    base_state: dict[str, Any] = {
        "mode": "run",
        "session_id": session_id,
        "user_id": user_id,
        "role": _role(token),
        # 群聊里用去掉 @ 标记的纯文本做意图识别（mention 本身已进 mention_payload，
        # Bot 仍知道自己被 @；但路由正则不该被「@教学 」前缀干扰）
        "message": (parsed.text if parsed is not None else body.message),
        "token": token,
        "attachments": _save_attachments(body.attachments),
        "mention_ids": mention_ids,
        "mention_payload": mention_payload,
        # per-Bot 模型：Bot 配了 model 就用它，否则回落到全局 AGENT_MODEL_NAME
        "bot_model": "",
        # Thread 隔离：非空时消息与历史都归属该线程
        "thread_id": body.threadId,
        # 完整对话记忆：取同一会话最近若干条消息，按字符预算截断，供自由问答注入
        "history": _recent_history(session_id, user_id, thread_id=body.threadId, max_tokens=2000),
    }

    # Phase 4：多 Bot 协作调度。@ 到多个 Bot → 按 @ 出现顺序依次回复。
    # 不再要求 group 已存在：/agent 单聊第一次发消息也能 @A @B 顺序回复。
    if parsed is not None and bots:
        plan = plan_bot_replies(parsed, bots)
        if len(plan.bot_ids) > 1:
            return StreamingResponse(
                _with_mention_errors(_multi_bot_stream(base_state, plan), mention_payload),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

    # Phase 2：单 Bot 场景（单聊 / 群聊只 @ 一个或走默认 Bot）
    if body.botId and group is None:
        # /agent 单聊：用户在消息里 @ 了别的 Bot 时，以被 @ 的 Bot 身份回复；
        # 没 @ 才按页面选中的 botId 说话。
        mentioned_id = str(mention_ids[0]) if mention_ids else ""
        target_id = mentioned_id or body.botId
        chosen = store.get_bot(target_id, user_id)
        resolved_bot = (
            {"bot": chosen, "agentPrompt": load_agent_prompt(str(chosen.get("agentId") or ""))}
            if chosen is not None
            else None
        )
    else:
        resolved_bot = resolve_session_bot(session_id, user_id, mention_ids)
    bot = (resolved_bot or {}).get("bot") or {}
    state = dict(base_state)
    state.update(
        {
            "bot_id": _bot_key(bot),
            "bot_name": str(bot.get("name") or ""),
            "bot_avatar": str(bot.get("avatar") or ""),
            "bot_persona": str(bot.get("persona") or ""),
            "bot_agent_prompt": str((resolved_bot or {}).get("agentPrompt") or ""),
            "bot_model": str(bot.get("model") or ""),
        }
    )
    return StreamingResponse(
        _with_mention_errors(_stream(state), mention_payload),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/agent/confirm/stream")
def confirm_stream(body: ConfirmRequest, authorization: str | None = Header(default=None)):
    token = _require_token(authorization)
    user_id = _user_key(token)
    pending = store.peek_pending(body.confirmId, user_id)
    state: dict[str, Any] = {
        "mode": "confirm",
        "session_id": body.sessionId,
        "user_id": user_id,
        "role": _role(token),
        "confirm_id": body.confirmId,
        "approved": body.approved,
        "confirm_name": body.confirmName,
        "confirm_stage": body.stage,
        "message": "",
        "token": token,
        # Thread 隔离：确认轮沿用发起确认所在的线程
        "thread_id": body.threadId,
        # per-Bot 模型：确认轮沿用发起轮的 Bot 模型
        "bot_model": str((pending or {}).get("bot_model") or ""),
        # 附件跨轮持久化：确认轮从 pending 恢复上一轮的附件元信息
        "attachments": (pending or {}).get("attachments") or [],
    }
    # 确认轮沿用原 run：任务记录 / 用量都归到用户看到的那条消息上
    reuse_run_id = (pending or {}).get("run_id") or None
    # 把「确认执行 / 取消」也作为一条用户消息落库，聊天记录才完整
    if body.sessionId:
        labels = [_action_label(act) for act in (pending or {}).get("actions") or []]
        label = "、".join(labels[:3]) + ("…" if len(labels) > 3 else "")
        text = ("确认执行：" if body.approved else "取消：") + (label or "待确认动作")
        _save_message(
            body.sessionId, user_id, "user", text, reuse_run_id or "",
            thread_id=body.threadId,
        )
    return StreamingResponse(
        _stream(state, reuse_run_id=reuse_run_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/agent/audit/{run_id}")
def audit_run(run_id: str, authorization: str | None = Header(default=None)):
    """P2：工具调用级审计。只返回当前会话自己的 run 记录（不跨会话）。"""
    _require_token(authorization)
    return {"runId": run_id, "calls": store.audit_by_run(run_id)}


@app.get("/api/agent/dry-run/{confirm_id}")
def dry_run(confirm_id: str, authorization: str | None = Header(default=None)):
    """P2：写操作影响面预览。不发请求，只根据参数算出“会动到谁”。

    返回形如：
      {
        "confirmId": "...",
        "impacts": [
          {"tool": "assignment.create", "scope": "教学班《...》的 4 名学生",
            "studentIds": [53,54,55,56], "publishType": "SELECTED"},
          {"tool": "courseware.delete", "targetTitle": "第1章讲义.pdf"}
        ]
      }
    """
    token = _require_token(authorization)
    pending = store.peek_pending(confirm_id, _user_key(token))
    if pending is None:
        return {"confirmId": confirm_id, "impacts": [], "note": "pending not found or expired"}
    impacts: list[dict[str, Any]] = []
    for act in pending.get("actions") or []:
        tool = act.get("tool", "")
        args = act.get("args") or {}
        impact: dict[str, Any] = {"tool": tool, "risk": act.get("risk")}
        if tool == "assignment.create":
            impact["title"] = args.get("title")
            impact["deadline"] = args.get("deadline")
            impact["publishType"] = args.get("publishType")
            if args.get("targetStudentIds"):
                impact["studentCount"] = len(args["targetStudentIds"])
                impact["studentIds"] = args["targetStudentIds"]
            if args.get("courseId"):
                impact["courseId"] = args["courseId"]
        elif tool == "courseware.delete":
            impact["coursewareTitle"] = args.get("coursewareTitle") or args.get("title")
            impact["id"] = args.get("id")
            impact["courseId"] = args.get("courseId")
        elif tool == "course.create":
            impact["courseName"] = args.get("courseName")
            impact["schoolId"] = args.get("schoolId")
        elif tool == "chapter.create":
            impact["courseName"] = args.get("courseName")
            impact["title"] = args.get("title")
        elif tool == "courseware.create":
            impact["courseName"] = args.get("courseName")
            impact["title"] = args.get("title")
        impacts.append(impact)
    return {"confirmId": confirm_id, "impacts": impacts}


@app.get("/api/agent/stats")
def agent_stats(days: int = 7, authorization: str | None = Header(default=None)):
    """P5/P6：成本 / 运行统计。

    - `actions` / `byTool`：工具调用次数（审计表真实写入）；
    - `tokens`：token 级**估算**（`method=estimate:char`），不是供应商计费。
    """
    _require_token(authorization)
    window = max(1, min(days, 365))
    payload = store.audit_stats(days=window)
    payload["tokens"] = store.usage_summary(days=window)
    payload["subTasks"] = store.sub_task_stats(days=window)
    payload["tokenBudget"] = budget_from_env()
    return payload


@app.get("/api/agent/usage/{run_id}")
def agent_usage(run_id: str, authorization: str | None = Header(default=None)):
    """单次运行的 token 用量（估算），用于在回复下方显示。"""
    _require_token(authorization)
    return store.usage_for_run(run_id)


@app.get("/api/agent/profile")
def agent_profile(days: int = 30, authorization: str | None = Header(default=None)):
    """A4：当前登录用户近 N 天的使用画像（审计聚合，只读）。

    数据来自 `tool_call` 审计表；`report` 字段是同一份数据的可读版本。
    """
    token = _require_token(authorization)
    window = max(1, min(days, 365))
    from app.usage.profile import build_teacher_report

    profile = store.teacher_profile(_user_key(token), window)
    profile["report"] = build_teacher_report(profile)
    return profile


@app.post("/api/agent/profile/report")
def agent_profile_report(days: int = 7, authorization: str | None = Header(default=None)):
    """A4：立即生成一份当前用户的使用报告并落库。"""
    token = _require_token(authorization)
    window = max(1, min(days, 365))
    from app.usage.profile import build_teacher_report

    user_id = _user_key(token)
    profile = store.teacher_profile(user_id, window)
    content = build_teacher_report(profile)
    return store.save_teacher_report(user_id, window, content)


@app.get("/api/agent/profile/reports")
def agent_profile_reports(limit: int = 10, authorization: str | None = Header(default=None)):
    """A4：当前用户的历史使用报告（定时任务与手动生成的都在这里）。"""
    token = _require_token(authorization)
    return {"reports": store.list_teacher_reports(_user_key(token), limit)}


@app.get("/api/agent/tasks/{run_id}")
def agent_tasks(run_id: str, authorization: str | None = Header(default=None)):
    """P7：一次运行里的子 Agent 任务记录。

    看得到：派给哪个子 Agent、调了什么工具、成功 / 失败 / 超时、耗时、估算 token。
    只读批、DAG、动态扇出、确认后的写操作都会落在这里。
    """
    _require_token(authorization)
    tasks = store.tasks_for_run(run_id)
    prompt = sum(int(t["promptTokens"]) for t in tasks)
    completion = sum(int(t["completionTokens"]) for t in tasks)
    return {
        "runId": run_id,
        "count": len(tasks),
        "tokens": {
            "promptTokens": prompt,
            "completionTokens": completion,
            "totalTokens": prompt + completion,
            "method": "estimate:char",
            "estimated": True,
        },
        "tasks": tasks,
    }


@app.get("/api/agent/eval")
def agent_eval(keyword: str | None = None, authorization: str | None = Header(default=None)):
    """P5：路由评测回归。跑 `evals/router_cases.json`，返回通过/失败与明细。"""
    _require_token(authorization)
    from app.eval.runner import run

    return run(keyword)


@app.get("/api/agent/eval/plan")
def agent_eval_plan(keyword: str | None = None, authorization: str | None = Header(default=None)):
    """Planner 级评测。跑 `evals/agent_cases.json` 过 `get_planner().plan()`。

    默认走规则 Planner（不打网络、不依赖 VTR，可进 CI）。返回
    `{"total": N, "passed": M, "rows": [...]}`；每条带 mismatch 明细。
    模型配置好 PLANNER_MODE/PLANNER_BASE_URL 后自动切到 LLM 拆解，失败静默回退规则。
    """
    _require_token(authorization)
    from app.eval.agent_eval import run as run_plan_eval

    return run_plan_eval(keyword)


store.init()
autospeak.start_scheduler()
