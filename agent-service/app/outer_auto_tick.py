"""真正的外循环：可选自动触发调度器（P5，默认关）。

对齐小雷版 cli/loop_trigger.py：
  - env VTR_OUTER_AUTO_TICK=1 才开（全局默认关）；
  - 扫描 auto_tick=1 且未结束的任务，每轮只跑一次引擎迭代（run_engine 内部 while 仍受 max_rounds 约束）；
  - waiting_for_user 的任务跳过（不烧模型、不撞同一堵墙）；
  - 单任务运行锁：正在跑的跳过，避免并发重复推进。

红线：不做常驻无人值守循环——每次 tick 只推进一轮，写操作仍停确认卡。
"""

from __future__ import annotations

import logging
import os
import threading
import time

logger = logging.getLogger("app.outer_auto_tick")

_started = False
_running: set[str] = set()
_lock = threading.Lock()
DEFAULT_INTERVAL_S = 30.0


def _enabled() -> bool:
    raw = (os.environ.get("VTR_OUTER_AUTO_TICK") or "").strip().lower()
    return raw in ("1", "true", "yes", "on")


def _interval() -> float:
    try:
        return max(5.0, float(os.environ.get("VTR_OUTER_TICK_INTERVAL_S") or DEFAULT_INTERVAL_S))
    except ValueError:
        return DEFAULT_INTERVAL_S


def tick_once() -> dict:
    """跑一轮扫描：对每个可自动触发的任务执行一次引擎迭代。"""
    from app.memory import store
    from app import outer_engine

    summary = {"scanned": 0, "ran": [], "skipped": []}
    for task in store.list_auto_tick_tasks():
        tid = str(task["taskId"])
        summary["scanned"] += 1
        if str(task.get("exitReason") or "") == "waiting_for_user":
            summary["skipped"].append({"taskId": tid, "reason": "waiting_for_user"})
            continue
        with _lock:
            if tid in _running:
                summary["skipped"].append({"taskId": tid, "reason": "already_running"})
                continue
            _running.add(tid)
        try:
            result = outer_engine.run_engine(
                tid, str(task.get("ownerId") or ""),
                {"user_id": task.get("ownerId") or "", "session_id": task.get("sessionId") or ""},
                max_iterations=1,
            )
            summary["ran"].append({"taskId": tid, "exitReason": result.get("exitReason")})
        except Exception as exc:  # noqa: BLE001
            logger.warning("outer auto tick 失败 task=%s: %s", tid, exc)
            summary["skipped"].append({"taskId": tid, "reason": f"error: {exc}"})
        finally:
            with _lock:
                _running.discard(tid)
    return summary


def _loop() -> None:
    interval = _interval()
    while True:
        time.sleep(interval)
        try:
            if _enabled():
                tick_once()
        except Exception as exc:  # noqa: BLE001
            logger.warning("outer auto tick 循环异常: %s", exc)


def start() -> bool:
    global _started
    if not _enabled() or _started:
        return False
    _started = True
    threading.Thread(target=_loop, daemon=True, name="outer-auto-tick").start()
    logger.info("外循环自动触发调度已启动（间隔 %.0fs）", _interval())
    return True
