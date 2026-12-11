"""机器人自动发言（模板，不接 LLM）。

诚实边界：
- 内容是**固定模板**轮换，不是大模型生成；消息里会带「自动发言（模板）」标记；
- 只在本机 agent-service 进程内跑一个 15 秒轮询线程，不是消息队列；
- 每个群默认关闭，只有群主显式开启、且机器人已在群里才会发；
- 发出来的仍然是站内群消息，不是微信 / 短信 / App 推送。

调度线程由 `main.py` 在启动时拉起（`AUTO_SPEAK_SCHEDULER=0` 可关闭）。
"""
from __future__ import annotations

import os
import threading
from typing import Any

from app import bus
from app.memory import store

# 每个内置机器人一组模板，按 cursor 顺序轮换，保证可测试、可预期。
TEMPLATES: dict[str, list[str]] = {
    "bot-teaching": [
        "自动提醒：本周课程资料已经在工作台更新，可以随时去看。",
        "自动提醒：作业截止前记得提交，需要我帮忙拆解任务可以直接在群里问。",
        "自动提醒：最近讲的知识点如果没听懂，把问题发到群里，我来拆给对应的子 Agent。",
    ],
    "bot-notify": [
        "自动通知：请留意最近的作业截止时间和考试安排。",
        "自动通知：课程资料更新后会同步到这里，注意查看。",
        "自动通知：这是定时站内提醒，不是短信、微信或 App 推送。",
    ],
}
DEFAULT_TEMPLATES = [
    "自动发言（模板）：我是{name}，按设定的间隔在群里说一句。",
    "自动发言（模板）：当前内容没有接大模型，只是固定文案轮换。",
    "自动发言（模板）：需要我做什么，可以直接在群里说。",
]

POLL_SECONDS = max(5, int(os.getenv("AUTO_SPEAK_POLL_SECONDS", "15") or 15))

_stop = threading.Event()
_thread: threading.Thread | None = None
_tick_lock = threading.Lock()


def _bot_template(bot_id: str, bot_name: str, cursor: int, group_title: str) -> str:
    pool = TEMPLATES.get(bot_id)
    if not pool:
        pool = DEFAULT_TEMPLATES
        pool = [t.format(name=bot_name or "机器人") for t in pool]
    text = pool[cursor % len(pool)]
    if group_title and bot_id not in TEMPLATES:
        text = f"{text}（{group_title}）"
    return text


def _generate_content(bot: dict[str, Any], item: dict[str, Any], cursor: int) -> tuple[str, str]:
    """返回 (内容, 模式 LLM/template)。模型不可用就回模板，不假装生成。"""
    from app.llm import ModelUnavailable, chat, is_configured

    bot_model = str(bot.get("model") or "")
    if not is_configured(bot_model):
        return _bot_template(
            item["botId"], bot.get("name") or "", cursor, item.get("groupTitle") or ""
        ), "template"
    persona = str(bot.get("persona") or "").strip()
    name = str(bot.get("name") or "机器人")
    system = f"你是「{name}」，正在一个教学群里主动发言。" + (
        f"\n你的人设与语气：{persona}" if persona else ""
    ) + "\n就说一句自然的话，一两短句，不要自称通用助手、不要解释能力。"
    prompt = (
        f"群名：{item.get('groupTitle') or '教学群'}。"
        f"这是第 {cursor + 1} 次自动发言，结合你的人设说一句贴合教学场景的话。"
    )
    try:
        text, _ = chat(
            [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            max_tokens=200, model_name=bot_model,
        )
        return text, "llm"
    except ModelUnavailable:
        return _bot_template(
            item["botId"], name, cursor, item.get("groupTitle") or ""
        ), "template"


def tick(now: float | None = None, limit: int = 20) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []
    with _tick_lock:
        for item in store.due_auto_speak(now=now, limit=limit):
            bot = store.get_bot(item["botId"], item["ownerId"])
            if bot is None:
                # 机器人被删了：关掉自动发言，别一直空转
                store.set_auto_speak(
                    item["groupId"], item["ownerId"], item["botId"],
                    interval_seconds=item["intervalSeconds"], enabled=False,
                )
                continue
            cursor = int(item.get("cursor") or 0)
            content, mode = _generate_content(bot, item, cursor)
            if mode == "llm":
                content = f"自动发言：{content}"
            message = store.bot_proactive_message(
                item["botId"], item["ownerId"], item["groupId"], content,
                sender_type="auto",
            )
            if message is None:
                continue
            member_ids = [
                m.get("id") or m.get("userId")
                for m in item.get("members") or []
                if m.get("type") in ("owner", "member")
            ]
            bus.publish_group_message(
                item["groupId"], item["ownerId"], member_ids,
                {"event": "message", **message},
            )
            store.mark_auto_speak_sent(item["groupId"], cursor + 1, now=now)
            sent.append({
                "groupId": item["groupId"], "botId": item["botId"],
                "message": message, "mode": mode,
            })
    return sent


_last_tick: dict[str, Any] = {"running": False, "sent": [], "error": ""}
_tick_thread: threading.Thread | None = None


def tick_async() -> dict[str, Any]:
    """后台触发一次到期检查，立即返回；结果用 tick_result() 查。"""
    global _tick_thread
    if _tick_thread is not None and _tick_thread.is_alive():
        return {"started": False, "reason": "already running"}
    _last_tick.update({"running": True, "sent": [], "error": ""})

    def run() -> None:
        try:
            _last_tick["sent"] = tick()
        except Exception as exc:  # noqa: BLE001 - 后台线程不能退出
            _last_tick["error"] = str(exc)
        finally:
            _last_tick["running"] = False

    _tick_thread = threading.Thread(target=run, name="agent-auto-speak-tick", daemon=True)
    _tick_thread.start()
    return {"started": True}


def tick_result() -> dict[str, Any]:
    """读取最近一次手动 tick 的结果。"""
    return dict(_last_tick)


def _loop() -> None:
    while not _stop.is_set():
        try:
            tick()
        except Exception:  # noqa: BLE001
            # 调度线程不能因为一次失败就退出；错误留给日志和下一次轮询
            pass
        _stop.wait(POLL_SECONDS)


def start_scheduler() -> bool:
    """启动轮询线程（幂等）。返回是否真的启动了。"""
    global _thread
    if os.getenv("AUTO_SPEAK_SCHEDULER", "1") in ("0", "false", "False"):
        return False
    if _thread is not None and _thread.is_alive():
        return False
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="agent-auto-speak", daemon=True)
    _thread.start()
    return True


def stop_scheduler() -> None:
    _stop.set()


def status() -> dict[str, Any]:
    from app.llm import is_configured

    return {
        "running": bool(_thread is not None and _thread.is_alive()),
        "pollSeconds": POLL_SECONDS,
        "mode": "llm" if is_configured() else "template",
        "llm": is_configured(),
    }
