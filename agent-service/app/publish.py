"""把智能体产物落到它该在的业务位置（课程 → 教学课件 / 教案）。

背景：AI 产物表只是「生成记录 + 审核索引」，不是终点。教师找 PPT 会去
「教学中心 → 课程 → 教学课件」，找教案会去课程里的「教案」。这里负责：

1. 识别产物类型（PPT / 教案）；
2. 用 app.office_export 生成真实 .pptx / .docx；
3. 上传到 VTR（/api/upload/courseware）并在课程下建资源记录
   （/api/courseware/ai-publish，AI 产物专用入口，管理员也可归档）。

任何一步失败都返回结构化原因，由调用方降级成「只留 AI 产物 + 诚实说明」，
绝不让定稿或对话本身失败。
"""

from __future__ import annotations

import re
from typing import Any

import httpx

from app.config import VTR_BASE_URL
from app.office_export import export_file, normalize_content

_PPT_WORDS = ("PPT", "课件", "幻灯片", "演示文稿", "讲稿")
_LESSON_WORDS = ("教案", "备课", "教学设计", "LESSON_PLAN")
_TASK_PPT = ("TEACHING_OUTLINE", "COURSEWARE")
_TASK_LESSON = ("LESSON_PLAN",)


def detect_export_kind(title: str = "", task_type: str = "", kind: str = "") -> str:
    """返回 'pptx' / 'docx' / ''。先看任务类型，再看标题关键词。"""
    task = str(task_type or "").upper()
    tag = str(kind or "").upper()
    text = str(title or "").upper()
    if task in _TASK_PPT or tag in _TASK_PPT or any(word.upper() in text for word in _PPT_WORDS):
        return "pptx"
    if task in _TASK_LESSON or tag in _TASK_LESSON or any(word.upper() in text for word in _LESSON_WORDS):
        return "docx"
    return ""


def _request(method: str, path: str, token: str, **kwargs: Any) -> Any:
    headers = {"Authorization": f"Bearer {token}"}
    with httpx.Client(timeout=60) as client:
        response = client.request(method, VTR_BASE_URL + path, headers=headers, **kwargs)
    try:
        payload = response.json()
    except ValueError:
        raise RuntimeError(f"VTR 返回了非 JSON 响应（{response.status_code}）")
    if payload.get("code") != 200:
        raise RuntimeError(str(payload.get("message") or f"VTR 返回 {payload.get('code')}"))
    return payload.get("data")


def _course_info(course_id: int, token: str) -> tuple[str, str, int | None]:
    """返回（课程名, chapter, sectionId）。AI 产物不绑定小节，落在课程第一节，
    否则课程页按小节筛资源时会看不到它。"""
    course_name = ""
    chapter = ""
    section_id: int | None = None
    try:
        detail = _request("GET", f"/api/courses/{course_id}", token) or {}
        if isinstance(detail, dict):
            course_name = str(detail.get("courseName") or detail.get("name") or "")
    except Exception:  # noqa: BLE001 - 课程名只用于提示，失败不影响落地
        pass
    try:
        sections = _request("GET", f"/api/courses/{course_id}/sections", token) or []
    except Exception:  # noqa: BLE001
        sections = []
    if isinstance(sections, dict):
        sections = sections.get("list") or sections.get("records") or []
    for section in sections if isinstance(sections, list) else []:
        if not isinstance(section, dict) or not section.get("id"):
            continue
        section_id = int(section["id"])
        chapter = str(section.get("chapterId") or "")
        break
    return course_name, chapter, section_id


def _upload(path, token: str) -> str:
    mime = (
        "application/vnd.openxmlformats-officedocument.presentationml.presentation"
        if path.suffix == ".pptx"
        else "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    with httpx.Client(timeout=120) as client:
        response = client.post(
            VTR_BASE_URL + "/api/upload/courseware",
            headers={"Authorization": f"Bearer {token}"},
            files={"file": (path.name, path.read_bytes(), mime)},
        )
    try:
        payload = response.json()
    except ValueError:
        raise RuntimeError(f"上传返回了非 JSON 响应（{response.status_code}）")
    if payload.get("code") != 200 or not payload.get("data"):
        raise RuntimeError(str(payload.get("message") or "文件上传失败"))
    return str(payload["data"])


def fetch_artifact(artifact_id: Any, token: str) -> dict[str, Any]:
    """读取一份 AI 产物（创建人 / 管理员可读）。"""
    data = _request("GET", f"/api/ai/teaching-agent/artifacts/{int(str(artifact_id))}", token)
    return data if isinstance(data, dict) else {}


def publish_content(
    *,
    title: str,
    content: str,
    course_id: Any,
    token: str,
    task_type: str = "",
    kind: str = "",
) -> dict[str, Any]:
    """识别类型 → 生成文件 → 上传 → 在课程下建资源。返回落地信息 dict。"""
    export_kind = detect_export_kind(title, task_type, kind)
    if not export_kind:
        return {"published": False, "reason": "not_exportable"}
    # 测试 / 未登录场景会给一个假 token：直接降级，避免真的写文件、打后端。
    if str(token or "").count(".") != 2:
        return {"published": False, "reason": "no_token"}
    if not str(course_id or "").strip().isdigit():
        return {"published": False, "reason": "no_course"}
    if not str(content or "").strip():
        return {"published": False, "reason": "empty_content"}

    course_id_int = int(str(course_id).strip())
    # 工作台「课件大纲」给的是思维导图 JSON：先转成能讲的页面结构，
    # 否则 PPT 里就是一屏裸 JSON；标题也顺手换成大纲根节点名。
    suggested_title, normalized = normalize_content(content)
    if suggested_title:
        title = suggested_title
        content = normalized
    course_name, chapter, section_id = _course_info(course_id_int, token)
    resource_type = "teaching-courseware" if export_kind == "pptx" else "lesson-plan"
    label = "教学课件" if export_kind == "pptx" else "教案"
    subtitle = "VTR 智能体生成 · 待教师核对"

    try:
        path = export_file(export_kind, title, content, course_name, subtitle)
        file_url = _upload(path, token)
        file_name = path.name
        file_size = path.stat().st_size
        payload = {
            "courseId": course_id_int,
            "title": re.sub(r"\s+", " ", str(title or ""))[:80] or file_name,
            "description": re.sub(r"\s+", " ", str(content or ""))[:600],
            "fileUrl": file_url,
            "fileName": file_name,
            "fileType": export_kind,
            "fileSize": file_size,
            "resourceType": resource_type,
            "visibility": "PRIVATE",
            "targetAudience": "TEACHER",
        }
        if chapter:
            payload["chapter"] = chapter
        if section_id:
            payload["sectionId"] = section_id
        courseware_id = _request("POST", "/api/courseware/ai-publish", token, json=payload)
        query = [f"courseId={course_id_int}"]
        if chapter:
            query.append(f"chapter={chapter}")
        if section_id:
            query.append(f"sectionId={section_id}")
        query.append(f"resourceId={courseware_id}")
        return {
            "published": True,
            "courseId": course_id_int,
            "courseName": course_name,
            "resourceType": resource_type,
            "resourceLabel": label,
            "coursewareId": str(courseware_id or ""),
            "fileName": file_name,
            "fileUrl": file_url,
            "exportKind": export_kind,
            "path": f"/courseware/{resource_type}?{'&'.join(query)}",
            "localPath": str(path),
        }
    except Exception as exc:  # noqa: BLE001 - 落地失败不能影响主流程
        return {"published": False, "reason": str(exc), "exportKind": export_kind}
