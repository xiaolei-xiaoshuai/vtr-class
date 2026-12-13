"""真正的外循环：自动触发调度测试（默认关 / waiting 跳过 / 单任务锁）。"""

from unittest.mock import patch

from app import outer_auto_tick
from app.memory import store


def test_disabled_by_default(monkeypatch):
    monkeypatch.delenv("VTR_OUTER_AUTO_TICK", raising=False)
    assert outer_auto_tick._enabled() is False


def test_enabled_by_flag(monkeypatch):
    monkeypatch.setenv("VTR_OUTER_AUTO_TICK", "1")
    assert outer_auto_tick._enabled() is True


def test_tick_skips_waiting(monkeypatch):
    monkeypatch.setenv("VTR_OUTER_AUTO_TICK", "1")
    owner = "u-autotick-waiting"
    t = store.create_outer_task(owner, "等待确认任务", auto_tick=True)
    store.set_outer_task_engine(t["taskId"], owner, exit_reason="waiting_for_user")
    with patch("app.outer_engine.run_engine") as mocked:
        s = outer_auto_tick.tick_once()
    assert any(x.get("reason") == "waiting_for_user" for x in s["skipped"])
    mocked.assert_not_called()


def test_tick_runs_one_iteration(monkeypatch):
    monkeypatch.setenv("VTR_OUTER_AUTO_TICK", "1")
    owner = "u-autotick-run"
    t = store.create_outer_task(owner, "自动任务", auto_tick=True)
    with patch("app.outer_engine.run_engine", return_value={"exitReason": "waiting_for_user"}) as mocked:
        s = outer_auto_tick.tick_once()
    assert any(x.get("taskId") == t["taskId"] for x in s["ran"])
    # 每次 tick 只跑一轮（max_iterations=1）
    assert mocked.call_args.kwargs.get("max_iterations") == 1
