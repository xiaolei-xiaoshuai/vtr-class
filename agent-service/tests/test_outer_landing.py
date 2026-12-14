"""W1：外循环定稿产物落地测试。"""

from unittest.mock import patch

from app import outer_loop


def _task(kind="EXAM_PAPER", title="出一套《数据库》期中卷", course_id="10"):
    return {"taskId": "ot1", "kind": kind, "title": title, "courseId": course_id}


def _items():
    return [{"label": "第1项", "seq": 0, "generated": "1. 什么是数据库？\n2. 什么是事务？"}]


def test_exam_lands_as_empty_draft_with_text_in_description():
    captured = {}

    def fake_call(spec, args, token):
        captured.update(args)
        return {"id": 42}

    with patch.object(outer_loop, "call_tool", side_effect=fake_call), \
         patch.object(outer_loop, "get_tool", return_value=object()):
        r = outer_loop._land_artifact(
            _task(), _items(), {"token": "t"}
        )
    assert r["landed"] is True
    assert r["landingType"] == "EXAM_DRAFT"
    assert r["landingRef"] == "42"
    assert "已建考试草稿" in r["landingNote"]
    assert captured["courseId"] == 10
    assert "什么是数据库" in captured["description"]
    assert len(captured["description"]) <= 250  # 不超过 description 列长度
    assert "questionIds" not in captured  # 不伪造题库 id


def test_lesson_lands_as_ai_draft():
    captured = {}

    def fake_call(spec, args, token):
        captured.update(args)
        return {"id": "art1"}

    with patch.object(outer_loop, "call_tool", side_effect=fake_call), \
         patch.object(outer_loop, "get_tool", return_value=object()):
        r = outer_loop._land_artifact(
            _task(kind="LESSON_PLAN", title="写一份数据库教案", course_id=""),
            _items(), {"token": "t"}
        )
    assert r["landed"] is True
    assert r["landingType"] == "AI_ARTIFACT_DRAFT"
    assert r["landingRef"] == "art1"
    assert "待审核" in r["landingNote"]
    assert "什么是数据库" in captured["content"]


def test_exam_without_course_only_trace():
    with patch.object(outer_loop, "call_tool", side_effect=AssertionError("不应调用")), \
         patch.object(outer_loop, "get_tool", return_value=object()):
        r = outer_loop._land_artifact(
            _task(course_id=""), _items(), {"token": "t"}
        )
    assert r["landed"] is False
    assert "未关联课程" in r["landingNote"]


def test_land_failure_degrades_to_trace():
    with patch.object(outer_loop, "call_tool", side_effect=RuntimeError("后端 500")), \
         patch.object(outer_loop, "get_tool", return_value=object()):
        r = outer_loop._land_artifact(_task(), _items(), {"token": "t"})
    assert r["landed"] is False
    assert "RuntimeError" in r["landingNote"]


def test_lesson_landing_is_not_truncated():
    """以前 joined[:6000] 把长产物尾部切掉，用户看到的草稿是断的。"""
    captured = {}

    def fake_call(spec, args, token):
        captured.update(args)
        return {"id": "art2"}

    long_items = [{"label": "第1项", "seq": 0, "generated": "长" * 9000}]
    with patch.object(outer_loop, "call_tool", side_effect=fake_call), \
         patch.object(outer_loop, "get_tool", return_value=object()):
        outer_loop._land_artifact(
            _task(kind="LESSON_PLAN", title="写一份数据库教案", course_id=""),
            long_items, {"token": "t"})
    assert len(captured["content"]) > 9000
    assert captured["content"].endswith("长")


def test_lesson_landing_returns_card_fields_and_course():
    """定稿后要在对话里摆产物卡：回传 id/标题/正文，并挂上课程。"""
    captured = {}

    def fake_call(spec, args, token):
        captured.update(args)
        return {"id": 15}

    with patch.object(outer_loop, "call_tool", side_effect=fake_call), \
         patch.object(outer_loop, "get_tool", return_value=object()):
        r = outer_loop._land_artifact(
            _task(kind="LESSON_PLAN", title="写一份数据库教案", course_id="10"),
            _items(), {"token": "t"}
        )
    assert captured["courseId"] == 10
    assert r["artifactId"] == "15"
    assert r["artifactTitle"] == "写一份数据库教案"
    assert r["artifactStatus"] == "PENDING_REVIEW"
    assert "什么是数据库" in r["content"]


def test_generic_without_course_omits_course_id_but_still_lands():
    captured = {}

    def fake_call(spec, args, token):
        captured.update(args)
        return {"id": 16}

    with patch.object(outer_loop, "call_tool", side_effect=fake_call), \
         patch.object(outer_loop, "get_tool", return_value=object()):
        r = outer_loop._land_artifact(
            _task(kind="GENERIC", title="课堂小结", course_id=""), _items(), {"token": "t"}
        )
    assert "courseId" not in captured
    assert r["landed"] is True
    assert r["artifactId"] == "16"
