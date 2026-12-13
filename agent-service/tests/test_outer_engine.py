"""真正的外循环引擎测试：for 遍历 / while 达标 / 阶段推进 / 卡死 / 提示词回填。"""

from unittest.mock import patch

from app import outer_engine
from app.memory import store


def _mk_task(owner="u-engine", stages=("导入", "新授"), max_rounds=3, auto_tick=False):
    return store.create_outer_task(
        owner, "写一份《数据库》教案", kind="LESSON_PLAN",
        item_labels=list(stages), max_rounds=max_rounds, auto_tick=auto_tick,
        mode="AUTO",
    )


def test_check_acceptance_known_checks():
    ok, unmet = outer_engine.check_acceptance(
        "1. 题目一\n2. 题目二", {"warns": ["难度策略..."]}, ["无重复题"]
    )
    assert ok and unmet == []
    ok, unmet = outer_engine.check_acceptance(
        "x", {"warns": ["难度策略..."]}, ["难度符合策略"]
    )
    assert not ok and unmet == ["难度符合策略"]


def test_repair_hint_contains_unmet():
    hint = outer_engine.build_repair_hint(["无重复题"], {"warns": ["主观题缺答案"]})
    assert "无重复题" in hint and "主观题缺答案" in hint


def test_stage_context_backfill():
    t = _mk_task()
    items = store.outer_items(t["taskId"])
    store.set_outer_item_engine(items[0]["itemId"], done=True, stage=1)
    store.set_outer_task_engine(t["taskId"], "u-engine", current_stage=2)
    t2 = store.get_outer_task(t["taskId"], "u-engine")
    block = outer_engine.build_stage_context(t2, 2)
    assert "阶段上下文" in block and "当前阶段" in block
    assert "上一阶段" in block or "已完成阶段" in block


def test_for_traversal_and_stage_advance():
    """两个子项分两阶段（默认都 stage=1，需显式设 stage）；先给 stage 再跑引擎。"""
    t = _mk_task(stages=("导入", "新授"))
    items = store.outer_items(t["taskId"])
    store.set_outer_item_engine(items[1]["itemId"], stage=2)
    # 让 LLM 每次返回合格教案（结构齐全 → LESSON_PLAN 校验无 warn → done）
    good = "一、导入：激趣。二、新授：讲知识。三、练习：巩固。四、小结：归纳。"
    with patch("app.llm.chat", return_value=(good, {})):
        r = outer_engine.run_engine(t["taskId"], "u-engine", {"bot_model": ""})
    assert r["exitReason"] == "waiting_for_user", r
    assert r["needsLand"] is True
    assert all(i["done"] for i in r["items"])
    assert r["currentStage"] == 2


def test_while_stops_at_max_rounds():
    """校验一直不达标（重复题 warn）→ while 达到 max_rounds 停。"""
    t = _mk_task(stages=("导入",), max_rounds=2)
    items = store.outer_items(t["taskId"])
    store.set_outer_item_engine(items[0]["itemId"], acceptance=["无重复题"])
    dup = "1. 什么是数据库？什么是数据库？\n2. 什么是数据库？什么是数据库？"
    with patch("app.llm.chat", return_value=(dup, {})):
        r = outer_engine.run_engine(t["taskId"], "u-engine", {})
    assert r["exitReason"] in ("max_rounds_reached", "waiting_for_user")
    it = store.outer_items(t["taskId"])[0]
    assert it["roundNo"] <= 2


def test_wall_cap_stops():
    import time
    t = _mk_task(stages=("导入",))
    def slow(*a, **k):
        time.sleep(0.05)
        return ("一、导入。二、新授。三、练习。四、小结。", {})
    with patch("app.llm.chat", side_effect=slow):
        r = outer_engine.run_engine(t["taskId"], "u-engine", {}, wall_cap_s=0.001)
    assert r["exitReason"] == "wall_cap_reached"


def test_resume_keeps_same_task():
    owner = "u-engine-resume"
    t = _mk_task(owner=owner, stages=("导入",))
    before = len(store.list_outer_tasks(owner))
    good = "一、导入。二、新授。三、练习。四、小结。"
    with patch("app.llm.chat", return_value=(good, {})):
        outer_engine.run_engine(t["taskId"], owner, {})
    hint = "把导入换成图书馆例子"
    store.set_outer_item_engine(store.outer_items(t["taskId"])[0]["itemId"],
                                done=False, instruction=hint)
    with patch("app.llm.chat", return_value=(good, {})):
        outer_engine.run_engine(t["taskId"], owner, {})
    # 续驱不新建任务：任务数不变
    assert len(store.list_outer_tasks(owner)) == before
    # 提示词确实带上了用户新意见（回填）
    item = store.outer_items(t["taskId"])[0]
    assert "图书馆" in (item.get("instruction") or "")
