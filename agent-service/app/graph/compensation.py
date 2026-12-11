"""失败回滚（补偿）：把已经写成功的动作按逆序撤销。

原则（和"诚实口吻"一致）：
- 只回滚**这一步之前确实写成功**的动作，顺序严格反过来；
- 每一步补偿都真实调用接口，并把结果写审计，不假装成功；
- 没有逆操作的（比如附件上传只有文件、没有删除接口）如实标成"需要手动处理"；
- 补偿失败不回滚其他已补偿的步骤，而是把"没撤掉的"原样告诉用户。

映射：
    course.create      → course.archive（归档）
    chapter.create     → chapter.archive（归档）
    courseware.create  → courseware.delete
    assignment.create  → assignment.delete_rollback（内部工具，不进路由 / 不进确认卡）
    courseware.upload  → 无（VTR 没有删除上传文件的接口）
"""
from __future__ import annotations

from typing import Any

# 每个动作的逆操作；None 表示没有自动补偿，只能人工处理
INVERSE: dict[str, str | None] = {
    "course.create": "course.archive",
    "chapter.create": "chapter.archive",
    "courseware.create": "courseware.delete",
    # 内部工具名带 _rollback 后缀，避免和路由层的 assignment.delete（R3 两次确认）撞车
    "assignment.create": "assignment.delete_rollback",
    "courseware.upload": None,
    "workbench.draft": None,
}

_LABEL = {
    "course.create": "建课程",
    "chapter.create": "加章节",
    "courseware.create": "加课件",
    "assignment.create": "布置作业",
    "assignment.delete_rollback": "删作业",
    "courseware.upload": "上传文件",
    "workbench.draft": "存模板草稿",
}

_MANUAL_HINT = {
    "courseware.upload": "上传的文件没有删除接口，需要到课件管理里手动删除",
    "workbench.draft": "模板草稿没有删除接口，需要到 AI 产物里手动打回",
    "course.create": "课程没有真删除端点，到教学中心把课程归档即可（说「归档课程《X》」）",
    "class.create": "教学班没有删除端点，到《课程》的教学班列表里手动归档（说「归档《X》的 1 班」）",
    "chapter.create": "章节可以先归档（说「归档《课程》里的《章节》」），本轮没有自动逆操作",
    "courseware.create": "课件可删：说「删掉《课程》里的《课件标题》」，本轮没有自动逆操作",
    "assignment.create": "作业可删：说「删掉作业《X》」（R3），本轮没有自动逆操作",
    "question.create": "题目可删：说「删掉《课程》题库里的第 N 题」（R3），本轮没有自动逆操作",
    "exam.create": "考试草稿可删：说「删掉考试《X》」（R3），本轮没有自动逆操作",
    "quiz.create": "章节测验草稿可删：说「删掉章节测验《X》」，本轮没有自动逆操作",
    "forum.create_post": "帖子可删：说「删除论坛帖子《X》」（R3），本轮没有自动逆操作",
    "notice.create": "公告可删：让管理员说「删除公告《X》」，本轮没有自动逆操作",
    "research.create": "教研任务可归档：让课程负责人说「归档教研任务《X》」，本轮没有自动逆操作",
    "activity.create": "活动可取消：说「取消教研活动《X》」（R3），本轮没有自动逆操作",
}


def _first_id(data: Any) -> int | None:
    """写接口的返回值有的直接是 ID，有的是带 id 的对象。"""
    if isinstance(data, bool) or data is None:
        return None
    if isinstance(data, int):
        return data
    if isinstance(data, str) and data.isdigit():
        return int(data)
    if isinstance(data, dict):
        for key in ("id", "courseId", "chapterId", "coursewareId", "assignmentId"):
            value = data.get(key)
            if isinstance(value, int):
                return value
            if isinstance(value, str) and value.isdigit():
                return int(value)
    return None


def plan_compensation(completed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """给"已经成功的动作"生成逆序补偿计划（纯函数，方便测试）。"""
    plan: list[dict[str, Any]] = []
    for item in reversed(completed):
        tool = str(item.get("tool") or "")
        args = item.get("args") or {}
        data = item.get("data")
        inverse = INVERSE.get(tool)
        label = _LABEL.get(tool, tool or "未知动作")

        if inverse is None:
            plan.append(
                {
                    "tool": None,
                    "source": tool,
                    "label": label,
                    "manual": True,
                    "reason": _MANUAL_HINT.get(tool, f"{label}没有自动补偿，需要手动处理"),
                }
            )
            continue

        if tool == "course.create":
            course_id = _first_id(data)
            if course_id is None:
                plan.append({"tool": None, "source": tool, "label": label, "manual": True,
                             "reason": "建课返回里没有课程 ID，无法自动归档"})
                continue
            plan.append(
                {
                    "tool": inverse,
                    "args": {"courseId": course_id},
                    "source": tool,
                    "label": label,
                    "reason": f"撤销{label}《{args.get('courseName') or course_id}》",
                }
            )
        elif tool == "chapter.create":
            course_id = args.get("courseId")
            chapter_id = _first_id(data)
            if course_id is None or chapter_id is None:
                plan.append({"tool": None, "source": tool, "label": label, "manual": True,
                             "reason": "章节返回里缺课程 ID 或章节 ID，无法自动归档"})
                continue
            plan.append(
                {
                    "tool": inverse,
                    "args": {"courseId": course_id, "chapterId": chapter_id},
                    "source": tool,
                    "label": label,
                    "reason": f"撤销{label}《{args.get('title') or chapter_id}》",
                }
            )
        elif tool == "assignment.create":
            assignment_id = _first_id(data)
            if assignment_id is None:
                plan.append({"tool": None, "source": tool, "label": label, "manual": True,
                             "reason": "作业返回里没有作业 ID，无法自动删除"})
                continue
            plan.append(
                {
                    "tool": inverse,
                    "args": {"id": assignment_id},
                    "source": tool,
                    "label": label,
                    "reason": f"撤销{label}《{args.get('title') or assignment_id}》",
                }
            )
        elif tool == "courseware.create":
            courseware_id = _first_id(data)
            if courseware_id is None:
                plan.append({"tool": None, "source": tool, "label": label, "manual": True,
                             "reason": "课件返回里没有课件 ID，无法自动删除"})
                continue
            plan.append(
                {
                    "tool": inverse,
                    "args": {"id": courseware_id},
                    "source": tool,
                    "label": label,
                    "reason": f"撤销{label}《{args.get('title') or courseware_id}》",
                }
            )
        else:
            plan.append({"tool": None, "source": tool, "label": label, "manual": True,
                         "reason": f"{label}没有配置逆操作，需要手动处理"})
    return plan


def summarize_compensation(applied: list[dict[str, Any]]) -> str:
    """把补偿结果写成人话，用于失败回复。"""
    done = [item for item in applied if item.get("ok")]
    failed = [item for item in applied if item.get("ok") is False]
    manual = [item for item in applied if item.get("manual")]

    parts: list[str] = []
    if done:
        parts.append("已回滚：" + "、".join(str(item.get("label")) for item in done))
    if failed:
        parts.append(
            "回滚失败：" + "、".join(f"{item.get('label')}（{item.get('message')}）" for item in failed)
        )
    if manual:
        parts.append(
            "需要手动处理：" + "；".join(f"{item.get('label')}（{item.get('reason')}）" for item in manual)
        )
    return "；".join(parts)
