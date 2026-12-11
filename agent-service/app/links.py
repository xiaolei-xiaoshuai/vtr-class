"""回复里的「核对入口」：把写操作 / 统计指向前端对应页面。

只产出站内相对路径（前端路由），由前端渲染成可点击的 `<router-link>`。
路径规则和后端业务无关，纯粹是「用户点进去能自己核对」的捷径。
"""
from __future__ import annotations

from typing import Any
from urllib.parse import urlencode


def _with_query(path: str, **params: Any) -> str:
    clean = {k: v for k, v in params.items() if v not in (None, "", [])}
    if not clean:
        return path
    return f"{path}?{urlencode(clean)}"


def _detail_id(data: Any, key: str) -> Any:
    if isinstance(data, dict):
        return data.get(key) or data.get("id")
    return data


def target_for(tool: str, args: dict[str, Any] | None, data: Any) -> tuple[str, str] | None:
    """返回 (链接文案, 站内路径)；没有合适页面就返回 None。"""
    args = args or {}

    if tool == "course.create":
        course_id = _detail_id(data, "courseId")
        if not course_id:
            return None
        name = args.get("courseName") or "新课程"
        return f"打开《{name}》课程页", _with_query("/courseware", courseId=course_id)

    if tool == "chapter.create":
        course_id = (data.get("courseId") if isinstance(data, dict) else None) or args.get("courseId")
        if not course_id:
            return None
        name = args.get("courseName") or "课程"
        return f"在《{name}》课程页查看章节", _with_query("/courseware", courseId=course_id)

    if tool == "courseware.create":
        course_id = (data.get("courseId") if isinstance(data, dict) else None) or args.get("courseId")
        if not course_id:
            return None
        name = args.get("courseName") or "课程"
        return f"在《{name}》课程页查看课件", _with_query("/courseware", courseId=course_id)

    if tool in ("course.archive", "course.restore"):
        course_id = args.get("courseId")
        name = args.get("courseName") or "课程"
        label = f"打开《{name}》的课程页核对"
        if course_id:
            return label, _with_query("/courseware", courseId=course_id)
        return label, "/courseware"

    if tool in (
        "assignment.create",
        "assignment.review",
        "assignment.update",
        "assignment.delete",
        "assignment.batch_review",
        "assignment.remind",
        "student.submit_assignment",
    ):
        course_id = args.get("courseId")
        title = args.get("title") or args.get("assignmentTitle")
        label = f"在作业页查看《{title}》" if title else "打开作业页核对"
        return label, _with_query("/assignments", courseId=course_id)

    if tool in (
        "exam.results",
        "exam.create",
        "exam.publish",
        "exam.archive",
        "exam.questions",
        "exam.update",
        "exam.delete",
        "quiz.create",
        "quiz.update",
        "quiz.publish",
        "quiz.archive",
        "quiz.delete",
        "quiz.review_pending",
        "quiz.review_answer",
        "student.exam_start",
        "student.exam_submit",
    ):
        course_id = args.get("courseId")
        name = args.get("courseName")
        exam = args.get("examTitle") or args.get("examName")
        label = f"在《{name}》课程页核对" if name else "打开课程页核对"
        if exam:
            label = f"在课程页查看考试《{exam}》"
        return label, _with_query("/courseware", courseId=course_id)

    if tool in ("activity.create", "activity.update", "activity.cancel", "activity.archive",
                "activity.review", "activity.pin", "activity.like_discussion", "activity.delete_discussion"):
        # create 的 id 只在回读结果里（args 没有），不取它就退化成列表页
        activity_id = args.get("id") or args.get("activityId") or _detail_id(data, "activityId")
        title = args.get("activityTitle") or args.get("title") or (data.get("activityTitle") if isinstance(data, dict) else None)
        label = f"在教研活动页查看《{title}》" if title else "打开教研活动页核对"
        if activity_id:
            return label, f"/activities/{activity_id}"
        return label, "/activities"

    if tool in (
        "class.create",
        "class.update",
        "class.add_students",
        "class.remove_student",
        "class.archive",
        "class.restore",
    ):
        course_id = args.get("courseId")
        name = args.get("newClassName") or args.get("className") or args.get("courseName")
        label = f"在课程工作台核对教学班《{name}》" if name else "打开课程工作台核对教学班"
        if course_id:
            return label, f"/courses/{course_id}"
        return label, "/courseware"

    if tool in ("research.create", "research.claim", "research.submit", "research.archive"):
        course_id = args.get("courseId")
        task = args.get("taskTitle") or args.get("title")
        label = f"在教研任务页核对《{task}》" if task else "打开教研任务页核对"
        if course_id:
            return label, _with_query("/research-tasks", courseId=course_id)
        return label, "/research-tasks"

    if tool in (
        "question.create",
        "question.update",
        "question.delete",
        "question.review",
        "question.archive",
        "question.review_pending",
        "question.review_attempt",
        "question.parse_document",
        "question.import_document",
    ):
        course_id = args.get("courseId")
        q_title = (
            args.get("questionTitle")
            or ((args.get("_question_resolved") or {}).get("title") if isinstance(args.get("_question_resolved"), dict) else None)
            or (data.get("title") if isinstance(data, dict) else None)
        )
        name = args.get("courseName") or "课程"
        label = f"在《{name}》课程页的题库里核对《{q_title}》" if q_title else f"在《{name}》课程页的题库里核对"
        if course_id:
            return label, f"/courseware?courseId={course_id}"
        return label, "/courseware"

    if tool in (
        "forum.create_post",
        "forum.list_posts",
        "forum.audit",
        "forum.pin",
        "forum.cancel_pin",
        "forum.delete_post",
        "forum.delete_comment",
        "forum.comment",
        "forum.like",
        "forum.post_detail",
    ):
        title = args.get("title") or args.get("postTitle")
        post_id = args.get("postId") or args.get("id") or _detail_id(data, "postId")
        label = f"在论坛核对《{title}》" if title else "打开论坛核对"
        if tool in ("forum.post_detail", "forum.comment", "forum.delete_comment") and post_id:
            return label, f"/forum/post/{post_id}"
        return label, "/forum"

    if tool.startswith("notice.") and tool != "notice.lookup":
        title = args.get("noticeTitle") or args.get("title")
        label = f"在公告中心核对《{title}》" if title else "打开公告中心核对"
        return label, "/notices"

    if tool in ("ai-resource.upload", "ai-resource.list"):
        # 课程资源（AI 知识库文档）在课程页里和课件同页查看：
        # 前端没有独立的 /course-resources 路由，统一指向课程页。
        course_id = args.get("courseId") or _detail_id(data, "courseId")
        name = args.get("courseName") or "课程"
        return f"在《{name}》课程页的「课程资源」里核对", _with_query("/courseware", courseId=course_id)

    if tool.startswith("workbench."):
        # 教师工作台页面已移除，不再给用户一个会跳到 404 的核对入口
        return None

    if tool == "courseware.delete":
        course_id = args.get("courseId")
        return "回到课程页核对", _with_query("/courseware", courseId=course_id)

    return None


def verify_line(tool: str, args: dict[str, Any] | None, data: Any) -> str:
    """拼一行 Markdown 链接；前端会渲染成可点入口。"""
    target = target_for(tool, args, data)
    if not target:
        return ""
    label, path = target
    return f"👉 核对入口：[{label}]({path})"


def verify_line_for_results(results: list[dict[str, Any]]) -> str:
    """批量写：把每一步的入口去重后列出来。"""
    seen: set[str] = set()
    lines: list[str] = []
    for item in results:
        tool = str(item.get("tool") or "")
        target = target_for(tool, item.get("args") or {}, item.get("data"))
        if not target:
            continue
        label, path = target
        if path in seen:
            continue
        seen.add(path)
        lines.append(f"👉 核对入口：[{label}]({path})")
    return "\n".join(lines)
