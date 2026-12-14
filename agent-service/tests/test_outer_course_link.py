"""D 修复：外循环任务挂课程。

以前 outer.task_start 只从参数里取 courseId，路由从不给 → 所有任务 course_id 为空，
定稿草稿也就挂不住课程（按课程筛不到、课程详情里看不到）。
现在：标题里的《课程名》能对上已建课程就自动补 courseId；对不上不拦，照旧留空。
"""

from unittest.mock import patch

from app.graph import main_agent


def _prepare(raw_args, courses):
    state = {"token": "t0k", "user_id": 52, "session_id": "s1"}
    with patch.object(main_agent, "call_tool", lambda *a, **k: courses), \
         patch.object(main_agent.store, "get_session_course", lambda *a, **k: None), \
         patch.object(main_agent.store, "get_user_memory", lambda *a, **k: None):
        args = main_agent._prepare_action(state, "outer.task_start", raw_args)
    return args, state


def test_course_name_in_title_fills_course_id():
    args, _ = _prepare(
        {"title": "写一份《操作系统原理》内存管理课堂小结", "kind": "GENERIC"},
        [{"id": 7, "courseName": "操作系统原理"}, {"id": 9, "courseName": "数据结构演示课"}],
    )
    assert args is not None
    assert str(args["courseId"]) == "7"


def test_fuzzy_unique_match_fills_course_id():
    args, _ = _prepare(
        {"title": "写一份《操作系统》内存管理课堂小结", "kind": "GENERIC"},
        [{"id": 7, "courseName": "操作系统原理"}, {"id": 9, "courseName": "数据结构演示课"}],
    )
    assert str(args["courseId"]) == "7"


def test_unknown_course_keeps_task_creatable_without_course_id():
    """课程对不上时不能拦（外循环本来就能跑通用任务），只是不挂课程。"""
    args, state = _prepare(
        {"title": "写一份《不存在的课》课堂小结", "kind": "GENERIC"},
        [{"id": 7, "courseName": "操作系统原理"}],
    )
    assert args is not None
    assert not args.get("courseId")
    assert state.get("status") != "DONE"
