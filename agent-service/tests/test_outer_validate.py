"""W2：外循环产物自动校验测试。"""

from app.outer_validate import (
    validate_artifact,
    validate_exam_text,
    validate_generic_text,
    validate_lesson_text,
)


def test_duplicate_questions_detected():
    text = (
        "1. 数据库事务的 ACID 特性是什么？请说明每个特性的含义。\n"
        "2. 数据库事务的 ACID 特性是什么？请说明每个特性的含义。\n"
        "3. 简述 B+ 树索引的原理。"
    )
    r = validate_exam_text(text, "简单30%难70%，共3题")
    assert any("重复题" in w for w in r["warns"]), r
    assert r["questions"] == 3


def test_difficulty_deviation_warn():
    text = (
        "1. 【简单】什么是数据库？\n"
        "2. 【简单】什么是表？\n"
        "3. 【简单】什么是主键？"
    )
    r = validate_exam_text(text, "简单30%难70%，共3题")
    assert any("难度策略" in w for w in r["warns"]), r


def test_subjective_missing_answer_warn():
    text = (
        "1. 简述数据库事务的隔离级别。\n"
        "2. 论述索引设计原则。"
    )
    r = validate_exam_text(text, "")
    assert any("参考答案" in w or "解析" in w for w in r["warns"]), r


def test_subjective_with_answer_no_warn():
    text = (
        "1. 简述事务隔离级别。\n"
        "2. 论述索引原则。\n"
        "参考答案：1. 四级隔离；2. 最左前缀。"
    )
    r = validate_exam_text(text, "")
    assert not any("参考答案" in w for w in r["warns"]), r


def test_lesson_structure_warn():
    r = validate_lesson_text("今天我们讲数据库。")
    assert len(r["warns"]) >= 3


def test_generic_no_checks():
    r = validate_generic_text("随便一段文字")
    assert r["ok"] and r["warns"] == []


def test_artifact_dispatch_exam():
    r = validate_artifact("1. 什么是数据库？\n2. 什么是表？", "EXAM_PAPER", "")
    assert r["kind"] == "EXAM_PAPER"


def test_artifact_dispatch_lesson():
    r = validate_artifact("教案：数据库导入、新授、练习、小结", "LESSON_PLAN", "")
    assert r["kind"] == "LESSON_PLAN"


def test_bad_input_never_crashes():
    r = validate_exam_text("", "简单abc难，共x题")
    assert isinstance(r, dict) and "warns" in r
