"""外循环三处修复的回归测试：

1) stage 真的有语义：默认每个子项自成阶段，阶段有名字、有产物；
2) 生成 / 按意见改 统一走引擎（不再是"一次性直出"），意见会重置 done 并注入提示词；
3) 任务环境（类型/课程/策略/进度）进入提示词。
"""

from unittest.mock import patch

from app import outer_engine, outer_loop
from app.loop_profile import DEFAULT_PROFILE
from app.memory import store

GOOD = "一、导入：用图书馆例子。二、新授：讲知识。三、练习：巩固。四、小结：归纳。"


def _mk(owner, labels=("导入", "新授"), kind="LESSON_PLAN", max_rounds=2):
    return store.create_outer_task(
        owner, "写一份《数据库》教案", kind=kind,
        item_labels=list(labels), max_rounds=max_rounds, mode="AUTO",
    )


def _state(owner):
    return {"user_id": owner, "session_id": "s"}


def _run(task_id, owner, **kw):
    with patch("app.llm.chat", return_value=(GOOD, {})):
        return outer_engine.run_engine(task_id, owner, {}, **kw)


def test_stage_defaults_one_per_item():
    """默认每个子项就是一个阶段（阶段 = 真实推进状态），不再全是 stage=1。"""
    t = _mk("u-stage-default", labels=("导入", "新授", "练习"))
    stages = [i["stage"] for i in store.outer_items(t["taskId"])]
    assert stages == [1, 2, 3]
    assert DEFAULT_PROFILE.stages(t) == [1, 2, 3]
    assert DEFAULT_PROFILE.stage_name(t, 2) == "新授"


def test_stage_grouping_still_possible():
    """需要多个子项归到同一阶段时，显式传 item_stages。"""
    t = store.create_outer_task(
        "u-stage-group", "出一套卷", kind="EXAM_PAPER",
        item_labels=["第1题", "第2题", "第3题"], item_stages=[1, 1, 2],
    )
    assert [i["stage"] for i in store.outer_items(t["taskId"])] == [1, 1, 2]


def test_carry_over_names_previous_stage():
    owner = "u-stage-name"
    t = _mk(owner, labels=("导入", "新授"))
    _run(t["taskId"], owner)
    block = DEFAULT_PROFILE.carry_over(store.get_outer_task(t["taskId"], owner), 2)
    assert "上一阶段（第 1 阶段「导入」）" in block
    assert "阶段1「导入」" in block


def test_environment_block_injected_into_prompt():
    owner = "u-env"
    t = _mk(owner, labels=("导入",))
    seen: list[str] = []

    def fake(messages, **kwargs):
        seen.append("\n".join(str(m.get("content") or "") for m in messages))
        return (GOOD, {})

    store.set_outer_task_strategy(t["taskId"], "难度 6:4")
    with patch("app.llm.chat", side_effect=fake):
        outer_engine.run_engine(t["taskId"], owner, {})
    assert "【任务环境】" in seen[0]
    assert "任务类型：教案" in seen[0]
    assert "难度 6:4" in seen[0]


def test_engine_bumps_version_so_board_is_not_stuck_at_zero():
    owner = "u-version"
    t = _mk(owner, labels=("导入",))
    assert int(t["currentVersion"] or 0) == 0
    r = _run(t["taskId"], owner)
    assert r["exitReason"] == "waiting_for_user"
    assert int(store.get_outer_task(t["taskId"], owner)["currentVersion"]) >= 1


def test_revise_resets_done_and_reenters_engine():
    owner = "u-revise-engine"
    t = _mk(owner, labels=("导入", "新授"))
    _run(t["taskId"], owner)
    items = store.outer_items(t["taskId"])
    assert all(i["done"] for i in items)

    seen: list[str] = []

    def fake(messages, **kwargs):
        seen.append("\n".join(str(m.get("content") or "") for m in messages))
        return (GOOD, {})

    with patch("app.llm.chat", side_effect=fake):
        r = outer_loop.execute(
            "outer.task_revise",
            {"taskId": t["taskId"], "feedback": "导入换成图书馆的例子"},
            _state(owner),
        )
    # 真的重进了引擎：意见进了提示词、目标项重新达标、版本上升
    assert seen and "图书馆" in seen[0]
    assert r["exitReason"] == "waiting_for_user"
    assert r["revised"] is True
    revised = store.outer_items(t["taskId"])
    assert all(i["done"] for i in revised)
    assert all(int(i["roundNo"]) >= 1 for i in revised)
    assert all(int(i["feedbackCount"]) == 1 for i in revised)
    assert int(store.get_outer_task(t["taskId"], owner)["currentVersion"]) >= 2


def test_revise_seq_only_touches_that_item():
    owner = "u-revise-seq"
    t = _mk(owner, labels=("导入", "新授"))
    _run(t["taskId"], owner)
    before = store.outer_items(t["taskId"])
    with patch("app.llm.chat", return_value=(GOOD, {})):
        outer_loop.execute(
            "outer.task_revise",
            {"taskId": t["taskId"], "feedback": "第 1 项换成图书馆例子", "seq": 0},
            _state(owner),
        )
    after = store.outer_items(t["taskId"])
    assert int(after[0]["feedbackCount"]) == 1
    assert int(after[1]["feedbackCount"]) == 0
    # 未被点名的项不重跑：内容与轮次保持原样
    assert after[1]["generated"] == before[1]["generated"]
    assert after[1]["roundNo"] == before[1]["roundNo"]


def test_revise_parses_seq_from_feedback_text():
    """工作台传的意见里带「第 2 项」也应只改那一项（不靠前端/路由）。"""
    owner = "u-revise-parse"
    t = _mk(owner, labels=("导入", "新授"))
    _run(t["taskId"], owner)
    before = store.outer_items(t["taskId"])
    with patch("app.llm.chat", return_value=(GOOD, {})):
        outer_loop.execute(
            "outer.task_revise",
            {"taskId": t["taskId"], "feedback": "第 2 项写得太浅，补充一个例子"},
            _state(owner),
        )
    after = store.outer_items(t["taskId"])
    assert int(after[0]["feedbackCount"]) == 0
    assert int(after[1]["feedbackCount"]) == 1
    assert after[0]["generated"] == before[0]["generated"]


def test_revise_helpful_message_when_no_feedback():
    import pytest
    from app.tools.registry import ToolError
    owner = "u-revise-empty"
    t = _mk(owner, labels=("导入",))
    with pytest.raises(ToolError):
        outer_loop.execute("outer.task_revise", {"taskId": t["taskId"]},
                           _state(owner))


def test_generate_uses_engine_too():
    owner = "u-generate"
    t = _mk(owner, labels=("导入", "新授"))
    with patch("app.llm.chat", return_value=(GOOD, {})):
        r = outer_loop.execute("outer.task_generate", {"taskId": t["taskId"]}, _state(owner))
    assert r["exitReason"] == "waiting_for_user"
    assert r["version"] >= 1
    assert all(g["content"] for g in r["generated"])
    assert all(i["done"] for i in store.outer_items(t["taskId"]))


def test_engine_lights_running_flag_while_generating():
    """引擎跑的时候要能被外部看到「正在工作」，跑完熄灯。"""
    owner = "u-running"
    t = _mk(owner, labels=("导入",))
    seen: list[bool] = []

    def fake(messages, **kwargs):
        seen.append(bool(store.get_outer_task(t["taskId"], owner).get("engineRunning")))
        return (GOOD, {})

    with patch("app.llm.chat", side_effect=fake):
        outer_engine.run_engine(t["taskId"], owner, {})
    assert seen == [True]
    assert store.get_outer_task(t["taskId"], owner)["engineRunning"] is False


def test_engine_clears_running_flag_even_when_model_raises():
    """模型异常也要熄灯，否则前端永远停在「正在工作」。"""
    import pytest
    owner = "u-running-crash"
    t = _mk(owner, labels=("导入",))
    with patch("app.llm.chat", side_effect=RuntimeError("boom")):
        with pytest.raises(RuntimeError):
            outer_engine.run_engine(t["taskId"], owner, {})
    assert store.get_outer_task(t["taskId"], owner)["engineRunning"] is False
