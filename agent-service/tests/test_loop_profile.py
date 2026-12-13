"""外循环框架层测试：LoopProfile 六注入点 / 内循环中断（问人）/ 回复续跑。"""

from unittest.mock import patch

from app import outer_engine
from app.loop_profile import DEFAULT_PROFILE, LoopProfile, profile_for
from app.memory import store


def _mk_task(owner="u-profile", stages=("导入", "新授"), max_rounds=3):
    return store.create_outer_task(
        owner, "写一份《数据库》教案", kind="LESSON_PLAN",
        item_labels=list(stages), max_rounds=max_rounds, mode="AUTO",
    )


def test_profile_for_falls_back_to_default():
    assert profile_for("LESSON_PLAN") is DEFAULT_PROFILE
    assert profile_for("") is DEFAULT_PROFILE
    assert isinstance(profile_for("exam"), LoopProfile)


def test_loop_type_for_vs_while():
    t_for = _mk_task(owner="u-lt-for", stages=("A", "B"))
    t_while = _mk_task(owner="u-lt-while", stages=("A",))
    assert DEFAULT_PROFILE.loop_type(t_for) == "for"
    assert DEFAULT_PROFILE.loop_type(t_while) == "while"


def test_carry_over_includes_all_done_stages_and_user_reply():
    owner = "u-carry"
    t = _mk_task(owner=owner, stages=("导入", "新授", "练习"))
    items = store.outer_items(t["taskId"])
    store.set_outer_item_engine(items[0]["itemId"], done=True, stage=1)
    store.set_outer_item_engine(items[1]["itemId"], done=True, stage=2)
    store.set_outer_generated(items[0]["itemId"], "第一阶段的导入内容")
    store.set_outer_task_engine(t["taskId"], owner, current_stage=3,
                                latest_user_reply="这个班基础差，例子要更简单")
    t2 = store.get_outer_task(t["taskId"], owner)
    block = DEFAULT_PROFILE.carry_over(t2, 3)
    # 前面所有已完成阶段都被带上（不只上一阶段）
    assert "阶段1" in block and "阶段2" in block
    # 用户反馈注入
    assert "这个班基础差" in block and "用户最新回复" in block


def test_handoff_detects_need_human():
    q = DEFAULT_PROFILE.handoff("题目写好了\nNEED_HUMAN: 用简单版还是进阶版？", {})
    assert q == "用简单版还是进阶版？"
    assert DEFAULT_PROFILE.handoff("正常产物正文，没有疑问", {}) is None


def test_engine_stops_on_need_human_and_stores_question():
    owner = "u-needhuman"
    t = _mk_task(owner=owner, stages=("导入", "新授"))
    with patch("app.llm.chat", return_value=("NEED_HUMAN: 用简单版还是进阶版？", {})):
        r = outer_engine.run_engine(t["taskId"], owner, {})
    assert r["exitReason"] == "need_human"
    assert "简单版还是进阶版" in r["pendingQuestion"]
    # 问题不能当产物写入，且整轮立即停（第二个子项不生成）
    items = store.outer_items(t["taskId"])
    assert not any(i["done"] for i in items)
    assert not any(i.get("generated") for i in items)
    assert not any(i.get("roundNo") for i in items)
    saved = store.get_outer_task(t["taskId"], owner)
    assert saved["status"] == "active"


def test_reply_to_human_injects_reply_and_resumes():
    owner = "u-reply"
    t = _mk_task(owner=owner, stages=("导入",))
    with patch("app.llm.chat", return_value=("NEED_HUMAN: 用简单版还是进阶版？", {})):
        outer_engine.run_engine(t["taskId"], owner, {})
    res = outer_engine.reply_to_human(t["taskId"], owner, "用简单版")
    assert res["replied"] is True
    saved = store.get_outer_task(t["taskId"], owner)
    assert saved["pendingQuestion"] == ""
    assert saved["latestUserReply"] == "用简单版"

    seen: list[str] = []

    def fake_chat(messages, **kwargs):
        seen.append("\n".join(str(m.get("content") or "") for m in messages))
        return ("一、导入。二、新授。三、练习。四、小结。", {})

    with patch("app.llm.chat", side_effect=fake_chat):
        r = outer_engine.run_engine(t["taskId"], owner, {}, max_iterations=1)
    assert seen and "用简单版" in seen[0]
    assert r["exitReason"] == "waiting_for_user"


def test_reply_to_human_requires_content():
    import pytest
    from app.tools.registry import ToolError
    owner = "u-reply-empty"
    t = _mk_task(owner=owner, stages=("导入",))
    with pytest.raises(ToolError):
        outer_engine.reply_to_human(t["taskId"], owner, "   ")


def test_router_reply_command():
    from app.routing.router import route
    r = route("/reply 用简单版，发布前我再确认")
    assert r["tool"] == "outer.reply_to_human"
    assert "简单版" in r["args"]["reply"]
    r2 = route("/reply")
    assert r2["kind"] == "clarify"
