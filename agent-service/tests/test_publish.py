"""产物落到课程：类型识别 / 真文件导出 / 外循环落地联动。"""

from unittest.mock import patch

from app import office_export, outer_loop
from app.publish import detect_export_kind, publish_content


def _task(**over):
    task = {"taskId": "ot1", "kind": "GENERIC", "title": "二叉树的遍历 PPT", "courseId": "20"}
    task.update(over)
    return task


def _items():
    return [{"label": "导入", "seq": 0, "generated": "先序遍历：根 → 左 → 右"}]


def test_detect_export_kind():
    assert detect_export_kind("二叉树的演讲PPT", "", "") == "pptx"
    assert detect_export_kind("课程课件大纲", "", "") == "pptx"
    assert detect_export_kind("操作系统教案", "", "") == "docx"
    assert detect_export_kind("课堂小结", "LESSON_PLAN", "") == "docx"
    assert detect_export_kind("写一份课堂小结", "GENERIC", "GENERIC") == ""


def test_export_pptx_and_docx_have_content(tmp_path, monkeypatch):
    monkeypatch.setattr(office_export, "EXPORT_DIR", tmp_path)
    content = "# 一、核心概念\n- 分页：固定大小\n\n## 二、练习\n1. 地址转换\n"
    pptx = office_export.export_pptx("内存管理课件", content, "操作系统原理")
    docx = office_export.export_docx("内存管理教案", content, "操作系统原理")
    assert pptx.exists() and pptx.stat().st_size > 5000
    assert docx.exists() and docx.stat().st_size > 5000
    from pptx import Presentation
    from docx import Document

    assert len(Presentation(str(pptx)).slides) >= 3
    text = "\n".join(p.text for p in Document(str(docx)).paragraphs)
    assert "核心概念" in text and "地址转换" in text


def test_land_publishes_ppt_to_course_and_keeps_artifact_card():
    published = {
        "published": True,
        "courseName": "数据结构",
        "resourceLabel": "教学课件",
        "coursewareId": "9",
        "fileName": "二叉树.pptx",
        "path": "/courseware/teaching-courseware?courseId=20&resourceId=9",
    }
    with patch.object(outer_loop, "call_tool", return_value={"id": "art9"}), \
         patch.object(outer_loop, "get_tool", return_value=object()), \
         patch("app.publish.publish_content", return_value=published):
        r = outer_loop._land_artifact(_task(), _items(), {"token": "a.b.c"})
    assert r["landed"] is True
    assert r["landingType"] == "COURSEWARE"
    assert r["landingRef"] == "9"
    assert r["businessPath"].startswith("/courseware/teaching-courseware")
    assert r["businessLabel"] == "教学课件"
    assert "已放到《数据结构》" in r["landingNote"]
    # AI 产物仍然保留，对话里还能打开
    assert r["artifactId"] == "art9"
    assert r["artifactStatus"] == "PENDING_REVIEW"


def test_land_publish_failure_keeps_artifact_with_honest_note():
    with patch.object(outer_loop, "call_tool", return_value={"id": "art10"}), \
         patch.object(outer_loop, "get_tool", return_value=object()), \
         patch("app.publish.publish_content", return_value={"published": False, "reason": "上传失败"}):
        r = outer_loop._land_artifact(_task(), _items(), {"token": "a.b.c"})
    assert r["landed"] is True
    assert r["landingType"] == "AI_ARTIFACT_DRAFT"
    assert "自动归档到课程失败" in r["landingNote"]
    assert "上传失败" in r["landingNote"]
    assert r["artifactId"] == "art10"


def test_publish_skips_fake_token_and_missing_course():
    assert publish_content(title="教案", content="x", course_id=10, token="t")["reason"] == "no_token"
    fake_jwt = "a.b.c"
    assert publish_content(title="教案", content="x", course_id="", token=fake_jwt)["reason"] == "no_course"
    assert publish_content(title="课堂小结", content="x", course_id=10, token=fake_jwt)["reason"] == "not_exportable"


def test_agent_state_declares_artifact_publish_channel():
    """LangGraph 只保留 schema 里声明的键：漏声明会让「已放到课程」这句凭空消失。"""
    from app.graph.main_agent import AgentState

    assert "artifactPublish" in AgentState.__annotations__


def test_auto_publish_sets_state_and_reply_note():
    from app.graph import main_agent

    state = {"token": "a.b.c", "courseId": 20}
    data = {
        "id": 19,
        "title": "备课教案",
        "taskType": "LESSON_PLAN",
        "content": "# 教案正文",
        "courseId": 20,
    }
    published = {
        "published": True,
        "courseName": "数据结构",
        "resourceLabel": "教案",
        "coursewareId": "17",
        "path": "/courseware/lesson-plan?courseId=20&resourceId=17",
    }
    with patch("app.publish.publish_content", return_value=published):
        main_agent._auto_publish_artifact(state, "workbench.lesson_plan", {"courseId": 20}, data)
    assert state["artifactPublish"]["published"] is True
    note = main_agent._published_note(state)
    assert "已放到《数据结构》" in note
    assert "打开教案" in note


def test_published_note_silent_for_non_exportable():
    from app.graph import main_agent

    assert main_agent._published_note({"artifactPublish": {"published": False, "reason": "not_exportable"}}) == ""
    assert main_agent._published_note({}) == ""


def test_outline_json_becomes_speakable_slides():
    """工作台「课件大纲」是节点树：不能把裸 JSON 倒进 PPT。"""
    import json

    from app.office_export import normalize_content

    nodes = {
        "version": 1,
        "nodes": [
            {"id": "root", "parentId": None, "name": "数据结构·二叉树 课件大纲", "type": "core"},
            {"id": "goal", "parentId": "root", "name": "课程目标：掌握定义与遍历", "type": "goal"},
            {"id": "c1", "parentId": "root", "name": "第1章 树的引入", "type": "chapter"},
            {"id": "s1", "parentId": "c1", "name": "1.1 线性结构的局限", "type": "section"},
        ],
    }
    title, markdown = normalize_content(json.dumps(nodes, ensure_ascii=False))
    assert title == "数据结构·二叉树 课件大纲"
    assert markdown.startswith("# 数据结构·二叉树 课件大纲")
    assert "## 第1章 树的引入" in markdown
    assert "- 1.1 线性结构的局限" in markdown
    assert "{" not in markdown
    # 普通正文原样返回
    assert normalize_content("# 教案正文") == ("", "# 教案正文")
