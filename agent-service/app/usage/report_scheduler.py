"""A4：定时生成教师使用报告（轻量后台线程，不引第三方调度依赖）。

环境变量：
- `AGENT_REPORT_ENABLED`：默认 `1`，设 `0` 关闭；
- `AGENT_REPORT_INTERVAL_HOURS`：默认 24 小时一轮；
- `AGENT_REPORT_PERIOD_DAYS`：每份报告覆盖的天数，默认等于 interval；
- `AGENT_REPORT_INITIAL_DELAY_SECONDS`：启动后首次生成前的等待，默认 60 秒
  （避免和启动时的数据库初始化抢锁，也让测试不受影响）。

每轮只为「近 period 天有工具调用」的用户生成报告并落库；只读审计数据，
不触发任何业务写操作。
"""
from __future__ import annotations

import os
import threading
import time

from app.memory import store
from app.usage.profile import build_teacher_report

_started = False
_lock = threading.Lock()
_thread: threading.Thread | None = None


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def generate_due_reports(period_days: int) -> list[str]:
    """为近 period_days 天活跃的用户各生成一份报告，返回 reportId 列表。"""
    report_ids: list[str] = []
    for user_id in store.active_users(period_days):
        profile = store.teacher_profile(user_id, period_days)
        content = build_teacher_report(profile)
        saved = store.save_teacher_report(user_id, period_days, content)
        report_ids.append(saved["reportId"])
    return report_ids


def _loop(interval_hours: int, period_days: int, initial_delay: int) -> None:
    if initial_delay > 0:
        time.sleep(initial_delay)
    while True:
        try:
            generate_due_reports(period_days)
        except Exception:  # noqa: BLE001 - 定时任务失败不能拖垮服务
            pass
        time.sleep(max(60, interval_hours * 3600))


def start() -> bool:
    """启动后台线程；已启动或显式关闭时返回 False。"""
    global _started, _thread
    if os.getenv("AGENT_REPORT_ENABLED", "1").strip().lower() in ("0", "false", "no", "off"):
        return False
    with _lock:
        if _started:
            return False
        interval = max(1, _env_int("AGENT_REPORT_INTERVAL_HOURS", 24))
        period = max(1, _env_int("AGENT_REPORT_PERIOD_DAYS", interval))
        delay = max(0, _env_int("AGENT_REPORT_INITIAL_DELAY_SECONDS", 60))
        _thread = threading.Thread(
            target=_loop,
            args=(interval, period, delay),
            daemon=True,
            name="teacher-report-scheduler",
        )
        _thread.start()
        _started = True
        return True


def is_running() -> bool:
    return _started and _thread is not None and _thread.is_alive()
