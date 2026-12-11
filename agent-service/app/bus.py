"""轻量消息总线：把「一条消息写进库」再「广播给所有在线端」。

诚实说明本机边界：

- 这是**进程内**的 SSE 广播（publish/subscribe），不是 Redis / RabbitMQ / RocketMQ；
- 消息本身**持久化在 SQLite**（`agent_message` 表），所以 agent-service 重启不丢历史；
- 广播只负责「在线端实时收到」，掉线的端重连后靠 REST 历史接口补齐；
- 多进程部署时各自内存独立，需要换成真正的中间件——这一点在文档里也写明。

topic 约定：
- `user:<userId>`：该用户所有会话的新消息 / 会话变化（会话列表实时刷新用）；
- `session:<sessionId>`：单个会话的新消息（会话窗实时刷新用）。
"""
from __future__ import annotations

import queue
import threading
from typing import Any

_lock = threading.Lock()
_subscribers: dict[str, list["queue.Queue[dict[str, Any]]"]] = {}

MAX_QUEUE = 200


def subscribe(topic: str) -> "queue.Queue[dict[str, Any]]":
    q: "queue.Queue[dict[str, Any]]" = queue.Queue(maxsize=MAX_QUEUE)
    with _lock:
        _subscribers.setdefault(topic, []).append(q)
    return q


def unsubscribe(topic: str, q: "queue.Queue[dict[str, Any]]") -> None:
    with _lock:
        items = _subscribers.get(topic)
        if not items:
            return
        try:
            items.remove(q)
        except ValueError:
            pass
        if not items:
            _subscribers.pop(topic, None)


def publish(topic: str, event: dict[str, Any]) -> None:
    """投递给该 topic 的所有在线订阅者；队列满时丢最旧的，实时性优先于完整性。"""
    with _lock:
        queues = list(_subscribers.get(topic) or [])
    for q in queues:
        try:
            q.put_nowait(event)
        except queue.Full:
            try:
                q.get_nowait()
                q.put_nowait(event)
            except (queue.Empty, queue.Full):
                pass


def publish_message(session_id: str, user_id: str, event: dict[str, Any]) -> None:
    publish(f"session:{session_id}", event)
    publish(f"user:{user_id}", {**event, "sessionId": session_id})


def publish_group_message(
    session_id: str,
    sender_user_id: str,
    group_member_user_ids: list[str],
    event: dict[str, Any],
) -> None:
    """群聊消息广播：session 频道 + 群成员各自的 user 频道（去重）。"""
    publish(f"session:{session_id}", event)
    seen: set[str] = set()
    for uid in [sender_user_id] + list(group_member_user_ids):
        uid = str(uid or "")
        if not uid or uid in seen:
            continue
        seen.add(uid)
        publish(f"user:{uid}", {**event, "sessionId": session_id})


def stats() -> dict[str, Any]:
    with _lock:
        return {
            "topics": {topic: len(items) for topic, items in _subscribers.items()},
            "topicCount": len(_subscribers),
        }
