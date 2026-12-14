"""工具注册表：YAML → VTR HTTP，JWT 原样透传。

工具是"任务级能力"，不是 312 个接口的 1:1 包装。
"""
from __future__ import annotations

import base64
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import yaml

from app.config import MAX_TOOL_CALLS, TOOLS_DIR, VTR_BASE_URL

_PATH_PARAM = re.compile(r"\{(\w+)\}")

# multipart 上传时只在本地用、不能当表单字段发出去的键（文件内容 / 元信息）
_MULTIPART_LOCAL_KEYS = {
    "file",
    "filePath",
    "fileContent",
    "fileEncoding",
    "fileName",
    "fileType",
    "fileSize",
}


class ToolError(Exception):
    def __init__(self, message: str, code: int = 500, retryable: bool = False):
        super().__init__(message)
        self.message = message
        self.code = code
        self.retryable = retryable


@dataclass
class ToolSpec:
    name: str
    description: str
    risk: str
    method: str
    path: str
    agent: str = "course-builder"
    body: list[str] = field(default_factory=list)
    query: list[str] = field(default_factory=list)
    required: list[str] = field(default_factory=list)
    defaults: dict[str, Any] = field(default_factory=dict)
    multipart: bool = False
    # 单次调用超时（秒）。默认 30s 够用于普通 CRUD；调大模型的工具
    # （workbench.* 走 /api/ai/teaching-agent）要几十秒到几分钟，必须单独放宽。
    timeout: float = 30.0
    # 内部工具：只给回滚/补偿用，不进路由、不出现在工具清单里
    internal: bool = False


_cache: dict[str, ToolSpec] | None = None


def load_tools(force: bool = False) -> dict[str, ToolSpec]:
    global _cache
    if _cache is not None and not force:
        return _cache
    tools: dict[str, ToolSpec] = {}
    for path in sorted(TOOLS_DIR.glob("*.yaml")):
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        agent = doc.get("agent", path.stem)
        for item in doc.get("tools", []):
            spec = ToolSpec(
                name=item["name"],
                description=item.get("description", ""),
                risk=item.get("risk", "R2"),
                method=item.get("method", "GET").upper(),
                path=item["path"],
                # 单条工具可以覆盖文件级 agent（例如通知写入走管理员助手，
                # 而通知只读仍走班级助手）。
                agent=item.get("agent") or agent,
                body=list(item.get("body") or []),
                query=list(item.get("query") or []),
                required=list(item.get("required") or []),
                defaults=dict(item.get("defaults") or {}),
                multipart=bool(item.get("multipart") or False),
                timeout=float(item.get("timeout") or 30.0),
                internal=bool(item.get("internal") or False),
            )
            tools[spec.name] = spec
    _cache = tools
    return tools


def get_tool(name: str) -> ToolSpec:
    tools = load_tools()
    if name not in tools:
        raise ToolError(f"未知工具：{name}", code=400)
    return tools[name]


def missing_required(spec: ToolSpec, args: dict[str, Any]) -> list[str]:
    merged = {**spec.defaults, **args}
    # multipart 上传的 required 写的是 file，实际由落盘附件 filePath / 直接内容 fileContent 提供
    if "file" in spec.required and (merged.get("filePath") or merged.get("fileContent")):
        merged["file"] = merged.get("filePath") or "inline"
    # 组卷 / 考试写操作：确认卡里的标题字段（examTitle / assignmentTitle）就是后端要的 title
    if "title" in spec.required and merged.get("title") in (None, "") and (
        merged.get("examTitle") or merged.get("assignmentTitle")
    ):
        merged["title"] = merged.get("examTitle") or merged.get("assignmentTitle")
    # 教学班写入：确认卡 / 路由里的 className / courseName / studentNames / studentNumbers
    # 是 agent 侧的别名，执行前由 _prepare_action 解析成 id；这里把别名也当 required 满足，
    # 避免 missing_required 把「还没解析的」当缺参反问。
    alias_map = {
        "courseId": ("courseName",),
        "classroomId": ("className",),
        "id": ("className", "activityTitle", "questionTitle", "questionNumber", "taskTitle"),
        "studentId": ("studentName",),
        "studentIds": ("studentNames", "studentNumbers"),
        "studentNumbers": ("studentNumbers",),
        # 教研活动写操作：确认卡 / 路由里的 activityTitle 是 agent 侧别名，
        # 执行前由 main_agent._prepare_action 解析成真实活动 id；这里当 required 满足占位。
        "activityId": ("activityTitle",),
        # 题库题目写操作：questionTitle / questionNumber 是 agent 侧别名，
        # 执行前由 main_agent._prepare_action 按课程题库解析成真实题目 id。
        # 教研任务写操作：taskTitle 是 agent 侧别名，执行前由
        # main_agent._prepare_action 解析成真实教研任务 id；这里当 required 满足占位。
        # （taskTitle 已并入上方 "id" 的别名列表，claim / submit / archive 的 path 参数
        #   是 {id}，所以按 "id" 匹配。）
    }
    for key, aliases in alias_map.items():
        if key in spec.required and merged.get(key) in (None, ""):
            for alias in aliases:
                if merged.get(alias) not in (None, ""):
                    merged[key] = alias  # 占位：真正解析在 main_agent._prepare_action
                    break
    return [key for key in spec.required if merged.get(key) in (None, "")]


def normalize_args(spec: ToolSpec, args: dict[str, Any]) -> dict[str, Any]:
    merged = {**spec.defaults, **{k: v for k, v in args.items() if v is not None}}
    allowed = (
        set(spec.body)
        | set(spec.query)
        | set(_PATH_PARAM.findall(spec.path))
        | {
            "courseName",
            "className",
            "chapterTitle",
            "coursewareTitle",
            # 作业批改：确认卡/回复要显示作业标题，而不是只给 assignmentId
            "assignmentTitle",
            # 考试成绩统计：确认卡/回复要显示考试标题，而不是只给 examId
            "examTitle",
            "examName",
            # 组卷：题库题目 id 列表（执行前对回真实题目 id，再转成后端 questions 结构）
            "questionIds",
            # 题库题目级写操作：确认卡/回复要显示题目名称与序号（执行前解析成真实 id）
            "questionTitle",
            "questionNumber",
            "id",
            # 工作台班级：学生姓名要保留到 R3 第二次确认（输入姓名）
            "studentName",
            # 教学班写入：确认卡 / 回复要显示班级名、学生名 / 学号
            "classId",
            "newClassName",
            "studentNames",
            "studentNumbers",
            # 教研活动写入：确认卡 / 回复要显示活动标题（解析用别名，执行前换成真实 id）
            "activityTitle",
            # 教研任务写入：确认卡 / 回复要显示任务标题（解析用别名，执行前换成真实 id）
            "taskTitle",
            # 论坛写入：确认卡 / R3 第二次确认要显示帖子标题；评论要显示评论内容。
            # 不加这几项会被 normalize_args 过滤，导致「输入名称」校验拿不到期望值，
            # 回复也只能说「这条帖子」。
            "postTitle",
            "postId",
            "commentContent",
            # P7：上传走子 Agent 时，附件元信息不能被参数归一化过滤掉
            "filePath",
            "fileName",
            "fileType",
            "fileSize",
            "fileEncoding",
        }
    )
    return {k: v for k, v in merged.items() if k in allowed}


def _map_question_ids(spec: ToolSpec, args: dict[str, Any]) -> None:
    """组卷：questionIds（题库题目的真实 id 列表）→ 后端认识的 questions 结构。

    只有 yaml 里 body 同时声明了 questions 和 questionIds 的工具才会走这段转换。
    用户不点名题目时（缺 questionIds）就不发 questions，落空卷，由页面上再补题。
    """
    if "questions" not in spec.body or "questionIds" not in spec.body:
        return
    ids = args.get("questionIds")
    if not ids:
        args.pop("questions", None)
        return
    args["questions"] = [
        {"questionId": int(qid), "score": 10} if not isinstance(qid, dict) else qid
        for qid in ids
    ]
    args.pop("questionIds", None)


def _map_title_alias(spec: ToolSpec, args: dict[str, Any]) -> None:
    """后端 body 字段叫 title，agent 侧用 examTitle / assignmentTitle 传标题：发请求前补上。"""
    if "title" not in spec.body:
        return
    if args.get("title") in (None, ""):
        title = args.get("examTitle") or args.get("assignmentTitle")
        if title:
            args["title"] = title


def _map_question_aliases(spec: ToolSpec, args: dict[str, Any]) -> None:
    """题库题目写操作：把 agent 侧别名映射成后端 body 字段。

    只在 question.* 工具上生效；id / courseId 的真正解析在 main_agent._prepare_action，
    这里只做「字段名对得上」的转换，不查数据库。
    - questionTitle → title（后端 body 字段叫 title）
    - questionNumber 保留：执行前由 _resolve_question_id 对回真实题目 id，不发请求体
    """
    if not spec.name.startswith("question."):
        return
    if spec.name in ("question.update", "question.create") and args.get("questionTitle"):
        if not args.get("title"):
            args["title"] = args["questionTitle"]


def _map_class_aliases(spec: ToolSpec, args: dict[str, Any]) -> None:
    """教学班写入：把 agent 侧别名（className / newClassName / studentNames / studentNumbers）
    映射成后端 body 字段（className / studentIds / studentNumbers）。

    只在 spec 是 class.* 工具时生效；id / courseId / classId 的真正解析在 main_agent._prepare_action，
    这里只做「字段名对得上」的转换，不查数据库。
    """
    if not spec.name.startswith("class."):
        return
    # class.update：body 里的 className 是「新名字」，而 agent 侧 className 是用来查 id 的旧名字。
    # 不覆盖的话后端会把班名改成旧名字（看起来像没改）。
    if spec.name == "class.update" and args.get("newClassName"):
        args["className"] = args["newClassName"]


def _map_activity_aliases(spec: ToolSpec, args: dict[str, Any]) -> None:
    """教研活动写入：把 agent 侧别名（activityTitle）保留给后端 body 的 title 字段。

    只在 spec 是 activity.* 工具时生效；真实活动 id 的解析在 main_agent._prepare_action，
    这里只做「字段名对得上」的转换，不查数据库。
    """
    if not spec.name.startswith("activity."):
        return
    # activity.update：agent 侧用 activityTitle 指「要改哪个活动」（用来查 id），
    # 后端 body 的 title 才是「新标题」。若只传了 activityTitle 当旧名查 id，
    # 别把它当成新标题写进 body。
    if spec.name == "activity.update" and not args.get("title") and args.get("activityTitle"):
        # 仅当调用方没有显式给 title 时，才用 activityTitle 兜底；
        # 部分更新里「改标题」会显式传 title，这里不动。
        pass


def _map_research_aliases(spec: ToolSpec, args: dict[str, Any]) -> None:
    """教研任务写入：把 agent 侧别名映射成后端 body / path 字段。

    只在 research.* 工具上生效；taskTitle / courseId 的真正解析在 main_agent._prepare_action，
    这里只做「字段名对得上」的转换，不查数据库。
    - research.create：agent 侧 title → 后端 body 的 title（字段同名，无需转换），
      courseName 由 _prepare_action 解析成 courseId；
    - research.claim / submit / archive：path 参数是 {id}，由 _prepare_action 把 taskTitle 解析成真实 id。
    """
    if not spec.name.startswith("research."):
        return
    # 后端 body 字段名与 agent 侧一致（title / content / type / description / dueAt / resourceId），
    # 唯一需要留意的是 courseName 必须已被解析成 courseId，否则 call_tool 缺 courseId。
    # 真正的 id 解析在 main_agent._prepare_action，这里不做数据库查询。


def call_tool(spec: ToolSpec, args: dict[str, Any], token: str) -> Any:
    # 统一闸门：工具只能由配置允许的子 Agent、以允许的角色调用（最终权限仍由 VTR 裁决）
    from app.guard.tool_policy import authorize_tool

    authorize_tool(spec.agent, spec.name, token)
    _map_question_ids(spec, args)
    _map_title_alias(spec, args)
    _map_class_aliases(spec, args)
    _map_question_aliases(spec, args)
    _map_activity_aliases(spec, args)
    _map_research_aliases(spec, args)

    url_path = spec.path
    for key in _PATH_PARAM.findall(spec.path):
        value = args.get(key)
        if value in (None, ""):
            raise ToolError(f"缺少参数 {key}", code=400)
        url_path = url_path.replace("{" + key + "}", str(value))

    body = {k: args[k] for k in spec.body if k in args and args[k] is not None}
    query = {k: args[k] for k in spec.query if k in args and args[k] is not None}
    # path 参数已经替换进 URL 了，不再需要补进 query；
    # 但如果 yaml 里没声明该参数进 body 或 query，且调用方确实传了它（比如 id 既是路径又需要作 body），
    # Spring 会忽略多余 query，不影响功能。

    try:
        with httpx.Client(timeout=spec.timeout) as client:
            if spec.multipart:
                # multipart 上传：文件内容有两种来源——
                #   1) filePath：agent-service 落盘的附件（对话里上传的文件）；
                #   2) fileContent：直接给的内容（fileEncoding=base64 时先解码）。
                file_name = str(args.get("fileName") or "file")
                file_type = str(args.get("fileType") or "application/octet-stream")
                if args.get("filePath"):
                    content = Path(str(args["filePath"])).read_bytes()
                elif args.get("fileContent"):
                    raw = str(args["fileContent"])
                    content = base64.b64decode(raw) if args.get("fileEncoding") == "base64" else raw.encode()
                else:
                    raise ToolError("文件内容为空：没有 filePath，也没有 fileContent", code=400)
                files = {"file": (file_name, content, file_type or "application/octet-stream")}
                # 其它 body 字段（courseId / title / chapter / sourceType）要作为
                # multipart 的表单字段一起发，否则 Spring 的 @RequestParam 收不到
                # （只发 files 会 400「Required request parameter 'courseId' is not present」）。
                form = {
                    key: str(value)
                    for key, value in body.items()
                    if key not in _MULTIPART_LOCAL_KEYS and value not in (None, "")
                }
                resp = client.request(
                    spec.method,
                    VTR_BASE_URL + url_path,
                    files=files or None,
                    data=form or None,
                    headers={"Authorization": f"Bearer {token}"},
                )
            else:
                resp = client.request(
                    spec.method,
                    VTR_BASE_URL + url_path,
                    params=query or None,
                    json=body or None,
                    headers={"Authorization": f"Bearer {token}"},
                )
    except httpx.HTTPError as exc:
        raise ToolError(f"连接 VTR 失败：{exc}", code=502, retryable=True) from exc

    if resp.status_code in (401, 403):
        raise ToolError("登录已失效或没有执行该操作的权限", code=resp.status_code)
    if resp.status_code >= 500:
        raise ToolError(f"VTR 返回 {resp.status_code}", code=resp.status_code, retryable=True)

    try:
        payload = resp.json()
    except ValueError as exc:
        raise ToolError("VTR 返回了非 JSON 响应", code=502, retryable=True) from exc

    if payload.get("code") != 200:
        raise ToolError(
            payload.get("message") or f"VTR 返回 {payload.get('code')}",
            code=int(payload.get("code") or 500),
        )
    return payload.get("data")
