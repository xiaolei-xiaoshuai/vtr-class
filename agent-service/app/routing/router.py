"""意图路由（A0：规则版）。

先保证确定性入口可跑通：斜杠命令、明确动词、课程域关键词。
接模型后在这里加第二段分类，路由结果结构不变。
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any

from app.routing.templates import fuzzy_candidates, match_keyword
from app.tools.registry import load_tools

CREATE_COURSE_WORDS = ("建", "新建", "创建", "开")
LIST_COURSE_WORDS = ("哪些", "列表", "查", "看", "列", "我的")
# 出现这些词就说明不是课程域，避免把"布置作业"误判成建课。
NON_COURSE_HINTS = ("作业", "通知", "成绩", "学生", "班级", "考试", "活动", "论坛", "教案", "评语")

NAME_PATTERNS = (
    re.compile(r"《([^》]{1,60})》"),
    re.compile(r"「([^」]{1,60})」"),
    re.compile(r"“([^”]{1,60})”"),
    re.compile(r"\"([^\"]{1,60})\""),
    re.compile(r"(?:叫|名为|叫做)\s*([^\s，。！？]{1,60})"),
)

# 没有书名号时，"把 X 的详情/章节/课件…"、"X 这门课" 也要认出课程名。
# 用户口语里很少加书名号，认不出就会掉进"章节要挂在某门课程下"的错误引导。
EXTRA_NAME_PATTERNS = (
    re.compile(r"(?:把|看看?|查一下|查询|打开)\s*([^\s，。！？的]{2,30})\s*(?:这门课|课程|课)?\s*的\s*(?:课程)?(?:详情|章节|课件|信息|情况)"),
    re.compile(r"([^\s，。！？的]{2,30})\s*这门课"),
    # 没有动词开头、也不带书名号：「操作系统的课件有哪些」
    re.compile(r"(?:^|[，。！？；\s])([^\s，。！？的]{2,30})\s*的\s*(?:课程)?(?:详情|章节|课件|信息|情况)"),
)

# 这些词只是"域名词"，不是课程名；别把"把章节的详情…"解析成课程"章节"。
NOT_COURSE_NAMES = frozenset(
    {
        "章节", "课件", "详情", "课程", "信息", "情况", "所有", "全部", "这些", "那些", "列表", "内容", "一下", "本章",
        "这门", "那门", "该门", "本门", "这门课", "那门课", "它", "上面", "刚才", "上述", "我", "你",
        "那", "这", "该", "本", "所有", "全部", "每门", "各门", "几门",
        # 动词残片：`看看这门课` 的 `看看` 不是课程名
        "看看", "看一下", "看看下", "查查", "查一下", "查询", "打开", "说说", "讲讲", "列一下",
        # 领域名词单独出现在书名号里的是作业 / 考试 / 课件，不是课程名
        "作业", "考试", "章节", "课件", "公告", "通知",
    }
)

HELP_TEXT = (
    "我现在开通了课程域、班级/学生域（VTR 教学班只读 + 工作台班级可写）、作业域（查 / 布置 / 改 / 删）"
    "和考试域（查 / 建草稿 / 组卷 / 发布 / 成绩统计），可以帮你：\n"
    "· 查课程：例如「现在有哪些课程」\n"
    "· 建课程：例如「帮我建一门《数据结构》」\n"
    "· 加章节：例如「在《数据结构》下面加一章：二叉树」\n"
    "· 加课件：例如「在《数据结构》下加课件《第1章讲义.pdf》」\n"
    "· 查 VTR 教学班：例如「我有哪些教学班」\n"
    "· 查教学班名单：例如「数据结构演示课那个班的学生名单」\n"
    "· 工作台班级（可写）：例如「我在工作台有哪些班」「在工作台建一个班叫高一(3)班」\n"
    "· 工作台学生（可写）：例如「给工作台的高一(3)班加个学生叫李雷」\n"
    "· 查作业：例如「我布置了哪些作业」\n"
    "· 查提交情况：例如「作业《实验一》交了多少人」「谁还没交」\n"
    "· 批改作业：例如「批改作业《实验一》里张三的提交，给 88 分，评语：思路清晰」\n"
    "· 查公告 / 消息：例如「看看学校的公告」「我有哪些没读的通知」\n"
    "· 查考试：例如「《数据结构演示课》有哪些考试」\n"
    "· 创建考试草稿：例如「在《数据结构演示课》创建考试《期中考试》」（题目在考试页从题库选）\n"
    "· 组卷建考试：例如「在《数据结构演示课》创建考试《期中考试》，用题库第 1、2、3 题」\n"
    "· 发布考试：例如「发布《数据结构演示课》的考试《期中考试》」（会通知学生）\n"
    "· 查考试成绩统计：例如「《数据结构演示课》的及格率 / 平均分 / 谁考得最好」\n"
    "· 布置作业：例如「在《数据结构演示课》的 1 班布置作业《实验一》，下周五截止」\n"
    "· 工作台 6 模板：例如「帮我写《数据结构演示课》的教案」「帮我写试卷分析报告」\n"
    "· 改作业：例如「把作业《实验一》的截止时间改成下周五」\n"
    "· 删作业：例如「删掉作业《实验一》」（两次确认 + 输入标题）\n"
    "· 题库加题 / 改题 / 删题：例如「在《数据结构演示课》的题库里加一道题」「把《数据结构演示课》题库里的第 2 题改一下」「删掉《数据结构演示课》题库里的第 3 题」（删除两次确认 + 输入题目名）\n"
    "· 题库文档导入：例如「把题库文档导入《数据结构演示课》」（先上传文档附件）\n"
    "· 课程归档 / 恢复：例如「归档课程《数据结构演示课》」「恢复课程《数据结构演示课》」\n"
    "（题目审核 / 归档是管理员（ADMIN）权限，教师端没开通；管理员说「审核通过《X》题库第 2 题」即可。"
    "按题逐题给分还没接，"
    "现有「给作业《X》所有提交都打 N 分」的批量给分。学生交作业 / 交考试请学生登录学生端。）\n"
    "注意：工作台班级（/api/workbench）能建班、加/移除学生；VTR 教学班（/api/classrooms）能建班 / 改名 / 加学生 / 移除学生 / 归档 / 恢复。\n"
    "所有写操作都会先给你一张确认卡，确认后才会真的写进平台。"
)

# 学生端只读助手：和教师共用主 Agent 机制，但子 Agent 与工具是独立的一套。
STUDENT_HELP_TEXT = (
    "我是你的学习助手，只服务你本人，能帮你：\n"
    "· 总结错题：例如「总结我最近的错题」「《数据结构演示课》的错题」\n"
    "· 看学情：例如「我哪些章节比较薄弱」「给我一份学情报告」\n"
    "· 做学习规划：例如「根据我的错题做个复习计划」\n"
    "· 题库自测：例如「从《数据结构演示课》题库给我出 5 道自测题」「根据错题给我出一套练习卷」\n"
    "· 看我的课程 / 作业 / 考试：例如「我加入了哪些课程」「我有哪些作业」「我有哪些考试」\n"
    "· 看练习记录 / 题库：例如「我的练习记录」「《数据结构演示课》题库里有哪些题」\n"
    "说明：\n"
    "· 自测卷是从已发布题库临时抽题，不写入考试表，也不是正式考试；\n"
    "· 学情和错题只统计客观题的自动判分记录，主观题要等教师批改；\n"
    "· 我不能建课、布置作业、批改成绩或替老师改题库。\n"
    "要开始的话，直接说一句就行。"
)


# 明确没接的能力：先给具体说法，再交给第二段模糊匹配去猜，避免"你是在问分层作业吗？"
UNSUPPORTED_INTENTS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("提交作业", "交作业", "上传作业", "补交", "交一下作业"),
     "教师端不能代学生提交作业：学生登录后说「提交作业《实验一》：正文」就能交。"
     "教师这边可以查提交情况、批改和催交（说「催交作业《实验一》」）。"),
    (("建班", "新建班级", "创建班级", "建一个教学班", "加学生", "导入名单", "移除学生", "拉学生"),
     "这里要分清两套班级（两边都已接）：\n"
     "· 班级工作台已经能建班：说「建班级工作台高一(3)班」或「在工作台建一个班叫高一(3)班」；\n"
     "· VTR 教学班（/api/classrooms）能建班 / 加学生 / 移除学生 / 归档 / 恢复：说「在《数据结构演示课》下建一个《1 班》」「把张三、李四加进《数据结构演示课》的 1 班」「把张三从 1 班移出」「归档《数据结构演示课》的 1 班」；\n"
     "· 教学班名单文件（CSV / Excel）也能导入：附上文件说「把这份名单导入《1 班》」即可。"),
    (("调课", "调座位", "整表调课", "值日表"),
     "成篇的「调课方案 / 调座位方案」文档还没接。\n"
     "· 工作台课表可以按「给高一(3)班排周一第1节」排，说「取消高一(3)班周一第1节的课」删；整表调课说「给高一(3)班整表调课，周一第1节 正课、周二第1节 早读」；\n"
     "· 工作台值日可以按天排，说「给高一(3)班排周三值日：张三、李四」；\n"
     "· 座位可以自动排：说「给工作台高一(3)班自动排座，5 排 6 列」；单个学生的座位也可以调，说「把高一(3)班的张三安排到 2-1 座位」；成绩也能登记；\n"
     "· 成篇的方案文档还要去工作台页面操作。"),
    (("发通知", "发个通知", "发一条通知", "发公告", "发个公告", "发布公告", "撤回公告", "置顶公告", "群发"),
     "发通知 / 发公告 / 撤回 / 置顶是管理员（ADMIN）权限，管理员账号已经能直接做"
     "（说「发布公告《期末考试安排》：正文」「把公告《X》撤回」「置顶公告《X》」）；"
     "当前教师账号没有这个权限。教师这边可以查公告（notice）和我的系统消息（notification）。"),
    (("审核题", "题目审核", "题目发布", "发布题目", "题库发布", "题目归档"),
     "题库题目的审核 / 归档是管理员（ADMIN）权限，管理员账号已经能直接做：说「审核通过《课程》题库第 2 题」"
     "「归档《课程》题库第 2 题」；教师端能新增、编辑、删除自己建的题"
     "（说「题库加题 / 题库改题 / 题库删题」）。"),
)


def _class_import_context(text: str) -> str:
    """「花名册 / 名单 / 导入」是 class.import 的触发词，不能把这些话里的「学生名单」当成 class.students。"""
    if "花名册" in text or "名单" in text or "导入" in text:
        return "class.import"
    return ""


def unsupported_intent(text: str) -> str | None:
    for words, reply in UNSUPPORTED_INTENTS:
        if any(word in text for word in words):
            return reply
    return None



# 问"你能做什么 / 怎么用"这类元问题：交给模型回答（能力清单在系统提示词里），
# 不参与第二段模板猜测——否则会被模糊匹配成"你是想生成「家长沟通」吗"。
CAPABILITY_MARKERS = (
    "你能做什么", "你能干什么", "你能帮我做什么", "你能帮我干什么",
    "你都能做什么", "你还会什么", "你还会做什么",
    "能做什么", "能干什么", "会做什么", "会干什么",
    "有什么功能", "有哪些功能", "有什么能力", "有哪些能力",
    "使用说明", "使用帮助", "怎么用", "怎么使用", "如何用", "如何使用",
    "你是谁", "自我介绍", "介绍一下你", "介绍下你",
)
_ACTION_HINTS = (
    "建", "创建", "新建", "布置", "批改", "删除", "上传", "发布",
    "生成", "导出", "统计", "拉", "添加", "加个", "修改", "改一下",
)


def is_capability_question(text: str) -> bool:
    """是否在问"你能做什么 / 怎么用"；带具体动作的不算。"""
    if text.strip().lower() in ("帮助", "help", "?", "？", "在吗"):
        return True
    if len(text) > 24:
        return False
    if any(word in text for word in _ACTION_HINTS):
        return False
    return any(marker in text for marker in CAPABILITY_MARKERS)


def looks_like_course(text: str) -> bool:
    if any(hint in text for hint in NON_COURSE_HINTS):
        return False
    if "课程" in text or "《" in text:
        return True
    # "建一门课" / "开个课" / "我开的课" 这类省略了"程"的说法
    return re.search(
        r"(建|开|新建|创建|有哪些|哪几门|几门|哪些|列表|查|看|列)\s*(一门|一个|门|个)?\s*课|^我\s*[开建传设]\s*(了|的)?\s*课",
        text,
    ) is not None


def _clean_course_name(name: str) -> str:
    """去掉口语前缀/后缀："在操作系统原理这门课" → "操作系统原理"。"""
    name = re.sub(r"^(?:我想知道|想知道|我想看看|我想看|我想查|想看看|想看|想查|想问|麻烦你|麻烦|请问|帮我|请帮我|帮忙)+", "", name.strip())
    # 「做一个/生成一份/写一份/创建一个/继续做」等是动作，不是课程名的一部分
    name = re.sub(
        r"^(?:那|就|你|先|然后|接着|继续)?(?:帮我|请帮我)?(?:做|创建|生成|写|建|弄|搞)(?:一个|一份|一门|一套|个|份|门|套)?(?:有关)?",
        "", name.strip(),
    )
    name = re.sub(r"^(?:在|把|给|帮|请|对|从|为|将|拿|用|我)+", "", name.strip())
    name = re.sub(r"(?:这门课程|这门课|课程|课|这门|门)$", "", name.strip())
    return name.strip()


_DOMAIN_NOUNS = ("作业", "考试", "课件", "章节", "公告", "通知")
# 领域名词后面的动词残片：「P10批改演示作业」剥掉「作业」后剩下的「P10批改演示」不是课程名
_DOMAIN_VERB_TAILS = (
    "批改", "演示", "统计", "生成", "编辑", "创建", "布置", "修改", "查看", "提交", "分析",
    # 「做一个安全与消防」「生成一份安全与消防」这类动作+主题不是课程名
    "做一个", "做一份", "创建", "生成一份", "生成一个", "写一个", "写一份", "继续做", "继续",
)


def _strip_domain_noun(name: str) -> str:
    """「P10批改演示作业」这类以领域名词结尾的书名号不是课程名，剥掉。"""
    for word in _DOMAIN_NOUNS:
        while name.endswith(word) and len(name) > len(word):
            name = name[: -len(word)].strip()
    return name


def _looks_like_course_name(name: str) -> bool:
    if not name or name in NOT_COURSE_NAMES:
        return False
    for tail in _DOMAIN_VERB_TAILS:
        if name.endswith(tail):
            return False
    return True


def extract_course_name(message: str) -> str | None:
    for pattern in NAME_PATTERNS:
        match = pattern.search(message)
        if match:
            name = _strip_domain_noun(match.group(1).strip())
            if _looks_like_course_name(name):
                return name
            # 剥完不像课程名（整个书名号就是「作业 / 考试」这类领域词，或带「批改 / 演示」
            # 等动词残片）：不是课程名，继续找下一个书名号；都没有才算没有课程名。
    for pattern in EXTRA_NAME_PATTERNS:
        match = pattern.search(message)
        if match:
            raw = match.group(1).strip()
            name = _clean_course_name(raw)
            if raw in NOT_COURSE_NAMES:
                continue
            if name and name not in NOT_COURSE_NAMES:
                return name
    return None


def extract_courseware(message: str) -> dict[str, str | None] | None:
    """返回 {courseName, coursewareTitle, fileName, fileType}；缺任何一项返回 None。"""
    # 课程名
    course = extract_course_name(message)
    if not course:
        m = re.search(r"在\s*([\u4e00-\u9fff\w]{1,30}?)\s*(?:课程|课)\s*(下|下面)", message)
        if m:
            course = _clean_course_name(m.group(1))
    # 课件标题：取书名号里的第二个内容，或"加课件《X》"里的 X
    title = None
    marks = [m.group(1).strip() for p in NAME_PATTERNS[:4] for m in [p.search(message)] if m]
    if len(marks) >= 2:
        title = marks[1]
    else:
        m = re.search(r"加课件\s*《([^》]+)》", message)
        if m:
            title = m.group(1)
        else:
            # 兜底："加课件 算法导论.pptx" 模式
            m = re.search(r"加课件\s+(\S+)", message)
            if m:
                title = m.group(1)
    if not course or not title:
        return None
    # 文件类型：从标题里推断（.pdf / .pptx / .docx / .mp4）
    m = re.search(r"\.(\w{2,5})\s*$", title)
    file_type = m.group(1).upper() if m else "PDF"
    file_name = f"{title}.{file_type.lower()}" if not title.endswith(f".{file_type.lower()}") else title
    return {"courseName": course, "coursewareTitle": title, "fileName": file_name, "fileType": file_type}


def extract_chapter(message: str) -> dict[str, str | None] | None:
    """返回 {courseName, chapterTitle}；缺任何一项返回 None。"""
    # 按出现顺序收集所有引号内容：第一个是宿主课程，第二个是章节名
    marks: list[tuple[int, str]] = []
    for pattern in NAME_PATTERNS[:5]:
        for match in pattern.finditer(message):
            text = match.group(1).strip()
            if text:
                marks.append((match.start(), text))
    marks.sort(key=lambda item: item[0])
    texts = [text for _, text in marks]
    course = texts[0] if texts else None
    title = texts[1] if len(texts) >= 2 else None
    if title:
        title = re.sub(r"的章节$", "", title).strip()
    # "新建章节《X》到《Y》" 模式：第二个书名号是课程，第一个是章节
    m = re.search(r"新建章节\s*《([^》]+)》\s*(?:到|至|入)\s*《([^》]+)》", message)
    if m:
        course, title = m.group(2), m.group(1)

    # 没有书名号：从"课程"前的文本中提取课程名（允许空格）
    if not course:
        m = re.search(r"在\s*([\u4e00-\u9fff\w]{1,30}?)\s*(?:课程|课)\s*(下|下面)", message)
        if m:
            course = _clean_course_name(m.group(1))
        else:
            return None

    # 章节名兜底：去掉课程名和前后缀后剩下的就是章节名
    if not title:
        for prefix in ("加一章", "新建章节", "章：", "章:", "：", ":"):
            idx = message.rfind(prefix)
            if idx != -1:
                tail = message[idx + len(prefix):].strip().strip("。，、；：下")
                if tail:
                    title = tail
                break
    if not title and course:
        rest = message.replace(course, "", 1).strip()
        rest = re.sub(r"^(在|到|下|下面|课程下|下面加一章|加一章|新建章节|加一?章|下)\s*", "", rest)
        rest = rest.strip("。，、；：下")
        if rest and len(rest) <= 40:
            title = rest
    if not course or not title:
        return None
    return {"courseName": course, "chapterTitle": title}


def extract_chapters(message: str) -> list[str]:
    """一次说多章：返回章标题列表（可能为空）。

    支持：并加两章：栈、队列 / 并加章节：栈、队列、树 / 并加两章 栈 和 队列
    """
    m = re.search(
        r"加\s*(?:一|两|二|三|四|五|六|\d+)?\s*章节?\s*[:：]?\s*(.+)$",
        message,
    )
    if not m:
        return []
    tail = m.group(1).strip().strip("。；;")
    if not tail:
        return []
    parts = [p.strip(" 。，,、；;") for p in re.split(r"[、,，;；/]|和|与|及|\s{2,}", tail)]
    parts = [p for p in parts if p and len(p) <= 40]
    if not parts:
        return []
    single = extract_chapter(message)
    # 只有一个候选且与单章解析一致时，仍然返回它（保证"并加一章：X"可用）
    if len(parts) == 1 and single and single.get("chapterTitle"):
        return [single["chapterTitle"]]
    return parts



DAG_TRIGGER_WORDS = ("汇总", "一起", "都", "全", "整体", "概览", "拉一遍", "一次性", "分别", "同时", "顺便")
DAG_PARTS = (("详情", "course.detail", "读取课程详情"), ("章节", "chapter.list", "读取章节"), ("课件", "courseware.list", "读取课件"))
WRITE_WORDS = ("加", "建", "创建", "上传", "删", "改", "发布")
READ_WORDS = ("看", "查", "列", "有哪些", "多少", "汇总", "详情", "概览", "给我")


SINGLE_READ_PARTS = (("详情", "course.detail", "读取课程详情"), ("章节", "chapter.list", "读取章节"), ("课件", "courseware.list", "读取课件"))


def extract_single_read(text: str) -> dict[str, Any] | None:
    """只要一件只读结果：明明说了课程和"章节/课件/详情"，别再回成"课程列表"。"""
    if any(w in text for w in WRITE_WORDS):
        return None
    hit = next(((tool, goal) for key, tool, goal in SINGLE_READ_PARTS if key in text), None)
    if not hit:
        return None
    course = extract_course_name(text)
    if not course:
        m = re.search(r"在?\s*([\u4e00-\u9fff\w]{1,30}?)\s*(?:课程|课)\s*(下|下面|的)", text)
        if m:
            course = _clean_course_name(m.group(1))
    if not course or course in NOT_COURSE_NAMES:
        return None
    tool, goal = hit
    return {"tool": tool, "goal": goal, "courseName": course}


FANOUT_SOURCE_WORDS = ("所有课程", "全部课程", "每门课", "每门课程", "各门课", "各门课程", "这些课程")
FANOUT_PARTS = (("章节", "chapter.list", "章节"), ("课件", "courseware.list", "课件"))
FANOUT_TRIGGER_WORDS = (
    "汇总", "统计", "数一下", "数数", "都", "全", "列", "盘点", "概览",
    "有哪些", "有多少", "多少", "几个", "几门", "情况",
)


def extract_fanout_request(text: str) -> dict[str, Any] | None:
    """一句"每门课都…" → 先读课程列表，再按课程数动态展开节点。

    例：「把所有课程的章节都数一下，汇总给我」
    """
    if any(w in text for w in WRITE_WORDS):
        return None
    if not any(w in text for w in FANOUT_SOURCE_WORDS):
        return None
    implied_all = any(w in text for w in ("所有课程", "全部课程", "每门课", "每门课程", "各门课", "各门课程"))
    if not implied_all and not any(w in text for w in FANOUT_TRIGGER_WORDS):
        return None
    parts = [{"tool": tool, "label": label} for key, tool, label in FANOUT_PARTS if key in text]
    if not parts:
        return None
    return {"source": "course.list", "parts": parts}


def extract_dag_request(text: str) -> dict[str, Any] | None:
    """一句话要好几件只读结果 → 编成一张小任务图（扇出 + 汇总）。"""
    if any(w in text for w in WRITE_WORDS):
        return None
    if not any(w in text for w in DAG_TRIGGER_WORDS):
        return None
    hits = [(key, tool, goal) for key, tool, goal in DAG_PARTS if key in text]
    if len(hits) < 2:
        return None
    course = extract_course_name(text)
    if not course:
        m = re.search(r"在?\s*([\u4e00-\u9fff\w]{1,30}?)\s*(?:课程|课)\s*(下|下面|的)", text)
        if m:
            course = _clean_course_name(m.group(1))
    if not course:
        return None

    nodes: list[dict[str, Any]] = []
    for index, (_key, tool, goal) in enumerate(hits, start=1):
        nodes.append(
            {
                "id": f"n{index}",
                "goal": goal,
                "kind": "tool",
                "tool": tool,
                "args": {"courseName": course},
                "deps": [],
                "risk": "R0",
            }
        )
    nodes.append(
        {
            "id": f"n{len(nodes) + 1}",
            "goal": "把上面几步合并成一份概览",
            "kind": "compose",
            "tool": None,
            "args": {},
            "deps": [n["id"] for n in nodes],
            "risk": "R0",
        }
    )
    return {"courseName": course, "dag": nodes}


ASSIGNMENT_WRITE_WORDS = ("布置", "发布", "新建", "创建", "留作业", "加作业")
ASSIGNMENT_UPDATE_WORDS = ("修改作业", "改作业", "改一下作业", "调整作业", "改成", "截止时间", "截止")
ASSIGNMENT_DELETE_WORDS = ("删作业", "删除作业", "删掉作业", "移除作业")
ASSIGNMENT_OTHER_DOMAINS = ("提交", "交作业", "批改", "评分", "得分", "成绩", "催交", "提交情况", "抄袭")
ASSIGNMENT_LIST_WORDS = ("哪些", "列表", "多少", "几份", "看看", "查", "列", "我的作业", "我布置", "布置的作业", "布置过")
CN_WEEKDAYS = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}


def _fmt_deadline(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:00")


def _time_of(text: str) -> tuple[int, int]:
    match = re.search(r"(?:截止|时间|到)?\s*(\d{1,2})\s*[:：]\s*(\d{2})", text)
    if not match:
        return 23, 59
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        return 23, 59
    return hour, minute


def parse_deadline(text: str, now: datetime | None = None) -> str | None:
    """把“下周五 / 12月1日 / 2026-12-01 18:00”解析成 VTR 接受的 ISO 时间。

    only 支持明确可算的口语时间；算不出来就返回 None，让调用方反问，不默认“七天后”。
    """
    now = now or datetime.now()
    hour, minute = _time_of(text)

    match = re.search(
        r"(20\d{2})\s*[-/年]\s*(\d{1,2})\s*[-/月]\s*(\d{1,2})\s*日?"
        r"(?:[T\s]*(\d{1,2})\s*[:：]\s*(\d{2}))?",
        text,
    )
    if match:
        year, month, day = int(match.group(1)), int(match.group(2)), int(match.group(3))
        hour = int(match.group(4)) if match.group(4) else 23
        minute = int(match.group(5)) if match.group(5) else 59
        try:
            value = datetime(year, month, day, min(hour, 23), min(minute, 59))
        except ValueError:
            return None
        return _fmt_deadline(value) if value >= now else None

    match = re.search(r"(?<!\d)(\d{1,2})\s*月\s*(\d{1,2})\s*日?", text)
    if match:
        month, day = int(match.group(1)), int(match.group(2))
        year = now.year
        try:
            value = datetime(year, month, day, hour, minute)
        except ValueError:
            return None
        if value < now:
            try:
                value = datetime(year + 1, month, day, hour, minute)
            except ValueError:
                return None
        return _fmt_deadline(value)

    relative = {"今天": 0, "明天": 1, "后天": 2}
    for word, offset in relative.items():
        if word in text:
            value = (now + timedelta(days=offset)).replace(hour=hour, minute=minute, second=0, microsecond=0)
            return _fmt_deadline(value) if value >= now else None

    match = re.search(r"(?:(本周|这周|下周)|周|星期)([一二三四五六日天])", text)
    if match:
        prefix = match.group(1) or ""
        target = CN_WEEKDAYS[match.group(2)]
        if prefix == "下周":
            next_monday = now + timedelta(days=7 - now.weekday())
            value = next_monday + timedelta(days=target)
        else:
            value = now + timedelta(days=(target - now.weekday()) % 7)
        value = value.replace(hour=hour, minute=minute, second=0, microsecond=0)
        return _fmt_deadline(value) if value >= now else None

    return None


def extract_assignment_class(text: str) -> str | None:
    patterns = (
        re.compile(r"的\s*([\u4e00-\u9fff\d]{1,20}?班)(?!级)"),
        re.compile(r"(?<![\u4e00-\u9fff\d])([一二三四五六七八九十\d]{1,3}\s*班)(?!级)"),
        re.compile(r"(?:给|在)\s*([\u4e00-\u9fff\w·\- ]{2,24}?班)(?!级)"),
    )
    for pattern in patterns:
        match = pattern.search(text)
        if not match:
            continue
        name = _clean_class_name(match.group(1))
        if name and name not in NOT_CLASS_NAMES and len(name) >= 2:
            return name
    return None


def extract_assignment_title(text: str, course: str | None = None) -> str | None:
    match = re.search(r"作业\s*《([^》]{1,40})》", text)
    if match:
        return match.group(1).strip()
    # 「删除作业《X》」这种动词+领域词+书名号：第一个书名号就是作业标题
    if any(w in text for w in ASSIGNMENT_DELETE_WORDS) and re.search(r"(?:删|删除|移除|撤掉)\s*(?:掉)?\s*作业\s*《", text):
        for pattern in NAME_PATTERNS[:4]:
            m = pattern.search(text)
            if m and m.group(1).strip():
                return m.group(1).strip()
    marks = [m.group(1).strip() for pattern in NAME_PATTERNS[:4] for m in [pattern.search(text)] if m]
    for mark in marks:
        if mark != course and mark not in NOT_COURSE_NAMES:
            return mark
    match = re.search(r"作业\s*(?:标题是|标题为|叫|名为)\s*([^\s，。；;]{1,40})", text)
    if match:
        return match.group(1).strip()
    match = re.search(r"(?:布置|发布|新建|创建)(?:一个|一份|个|份)?\s*作业\s*[：:]\s*([^\s，。；;]{1,40})", text)
    if match:
        return match.group(1).strip()
    return None


def extract_assignment_request(text: str) -> dict[str, Any] | None:
    """作业域：查作业 / 布置 TEXT 作业 / 改作业 / 删作业。提交、成绩统计一律不接（批改已在 P10 单独接）。"""
    if "作业" not in text:
        return None
    # 删 / 改作业：标题本身可以带「批改 / 演示」等词（例如作业《P10批改演示作业》），
    # 不能被 OTHER_DOMAINS 挡掉；其他写词（提交 / 交 / 催交）仍然一律不接。
    is_delete = any(word in text for word in ASSIGNMENT_DELETE_WORDS)
    is_update = any(word in text for word in ASSIGNMENT_UPDATE_WORDS)
    if not (is_delete or is_update):
        if any(word in text for word in ASSIGNMENT_OTHER_DOMAINS):
            return None

    course = extract_course_name(text)
    title = extract_assignment_title(text, course)
    if title and course == title:
        course = None

    # 布置（新建）优先：「在《X》的 1 班布置作业《Y》，下周五截止」里的「截止」
    # 是截止时间，不是改作业信号。
    asks_list = any(word in text for word in ("哪些", "多少", "几份", "列表", "布置的作业", "布置过的作业"))
    is_write = any(word in text for word in ASSIGNMENT_WRITE_WORDS) and not asks_list

    # 改 / 删作业：按标题解析到作业 id（在 _prepare_action 里做两级解析，不猜）
    if not is_write and any(word in text for word in ASSIGNMENT_UPDATE_WORDS):
        if not title:
            return {
                "kind": "clarify",
                "reply": "要改哪份作业？把标题放在书名号里。例如：把作业《实验一》的截止时间改成下周五。",
                "confidence": 1.0,
                "reason": "改作业：缺标题",
            }
        args: dict[str, Any] = {"assignmentTitle": title}
        if course:
            args["courseName"] = course
        deadline = parse_deadline(text)
        if deadline:
            args["deadline"] = deadline
        return {
            "kind": "action",
            "agent": "assignment-builder",
            "tool": "assignment.update",
            "args": args,
            "confidence": 0.88,
            "reason": f"作业域：修改《{title}》" + ("（截止时间）" if deadline else ""),
        }
    if any(word in text for word in ASSIGNMENT_DELETE_WORDS):
        if not title:
            return {
                "kind": "clarify",
                "reply": "要删哪份作业？把标题放在书名号里。例如：删掉作业《实验一》。",
                "confidence": 1.0,
                "reason": "删作业：缺标题",
            }
        args = {"assignmentTitle": title}
        if course:
            args["courseName"] = course
        return {
            "kind": "action",
            "agent": "assignment-builder",
            "tool": "assignment.delete",
            "args": args,
            "confidence": 0.88,
            "reason": f"作业域：删除《{title}》（R3 两次确认 + 输入标题）",
        }

    classroom = extract_assignment_class(text)

    if is_write:
        deadline = parse_deadline(text)
        missing = []
        if not course:
            missing.append("课程名")
        if not title:
            missing.append("作业标题")
        if not deadline:
            missing.append("截止时间（例如：下周五 23:59）")
        if missing:
            return {
                "kind": "clarify",
                "reply": "布置作业还缺：" + "、".join(missing) + "。补齐后我先给你确认卡。",
                "confidence": 1.0,
            }
        args: dict[str, Any] = {
            "courseName": course,
            "title": title,
            "description": f"由教学智能体创建：{title}",
            "deadline": deadline,
        }
        if classroom:
            args["className"] = classroom
        return {
            "kind": "action",
            "agent": "assignment-builder",
            "tool": "assignment.create",
            "args": args,
            "confidence": 0.9,
            "reason": f"作业域：在《{course}》布置《{title}》",
        }

    if classroom or course or any(word in text for word in ASSIGNMENT_LIST_WORDS):
        args = {}
        if course:
            args["courseName"] = course
        if classroom:
            args["className"] = classroom
        return {
            "kind": "action",
            "agent": "assignment-builder",
            "tool": "assignment.list",
            "args": args,
            "confidence": 0.86,
            "reason": "作业域：查看我布置的作业",
        }
    return None


# ---------------------------------------------------------------------------
# 作业批改（P10）：提交情况（R0）+ 人工评分（R2）
# ---------------------------------------------------------------------------
# 只接"作业"语境：批改 / 打分 / 判分，以及"交了没 / 谁没交"。裸的「评语」仍然归
# workbench 模板（学科评语 / 期末评语），不要在这里抢。
SUBMISSION_READ_WORDS = (
    "提交情况",
    "提交记录",
    "提交列表",
    "交了多少",
    "交了几个人",
    "多少人交",
    "谁没交",
    "谁交了",
    "没交",
    "未交",
    "已交",
    "交了没",
    "还没交",
    "没人交",
    "得了多少分",
    "作业成绩",
    "成绩",
    "分数",
    "作业提交",
    "得分",
    "平均分",
    "提交正确率",
)
REVIEW_WRITE_WORDS = ("批改", "评分", "打分", "判分", "给分", "人工评审", "改作业", "阅卷")
_REVIEW_NAME_NOISE = (
    "作业", "提交", "同学", "学生", "这次", "本次", "最新", "全部", "所有",
    "这个", "那个", "每份", "分数", "评分", "批改", "打分", "判分",
    "进度", "记录", "情况", "统计", "结果", "列表", "名单", "成绩", "内容", "详情",
)


def _review_student_name(text: str) -> str | None:
    """从「给张三的提交打分」「批改作业里李四的作业」这类话里取学生姓名。"""
    patterns = (
        re.compile(r"(?:学生|同学)\s*(?:叫|是|为)?\s*([\u4e00-\u9fff·]{2,6})"),
        re.compile(r"([\u4e00-\u9fff·]{2,6})\s*(?:同学)?\s*的\s*(?:这次|本次|最新)?\s*(?:作业|提交|答卷|代码)"),
        re.compile(
            r"(?:给|帮|替|把)\s*([\u4e00-\u9fff·]{2,6})\s*(?:同学)?\s*"
            r"(?:打分|评分|批改|判分|写评语|打|评|判)"
        ),
        re.compile(r"(?:给|帮|替|把)\s*([\u4e00-\u9fff·]{2,6})\s*(?:同学)?\s*\d{1,3}\s*分"),
        re.compile(r"(?:批改|评分|打分|判分|阅卷)\s*([\u4e00-\u9fff·]{2,6})\s*(?:同学)?\s*(?:的|$|[，。,\s])"),
        re.compile(r"(?:作业|提交)\s*(?:里|中|下)\s*([\u4e00-\u9fff·]{2,6})"),
    )
    for pattern in patterns:
        match = pattern.search(text)
        if not match:
            continue
        name = match.group(1).strip()
        name = re.sub(r"^(?:里|中|下|内|给|帮|替|把|对)", "", name)
        # 贪婪匹配可能把「的作业」一起吃进来，按「的」截断
        name = name.split("的")[0].strip()
        if name.endswith("同学") and len(name) >= 4:
            name = name[:-2]
        if len(name) < 2 or any(word in name for word in _REVIEW_NAME_NOISE):
            continue
        return name
    return None


def _review_score(text: str) -> int | None:
    for match in re.finditer(r"(?<![\d.])(\d{1,3})\s*分", text):
        value = int(match.group(1))
        if 0 <= value <= 100:
            return value
    return None


def _review_comment(text: str) -> str | None:
    match = re.search(
        r"(?:评语|点评|批注|备注)\s*(?:是|为|：|:)?\s*[「“\"']?([^」”\"'。；;\n]{1,200})",
        text,
    )
    if not match:
        return None
    comment = match.group(1).strip(" ，,：:")
    return comment or None


def extract_assignment_review_request(text: str) -> dict[str, Any] | None:
    """作业批改：有学生姓名 → assignment.review；只问提交情况 → assignment.submissions。

    工作台（/api/workbench）有自己的班级全景，不在这里抢。
    """
    if "工作台" in text:
        return None
    # 「评分标准 / 怎么评分」是问规则，不是要批改
    if any(word in text for word in ("评分标准", "评分规则", "评分方式", "怎么评分", "如何评分")):
        return None

    # 先把书名号里的标题摘掉再判关键词：作业标题本身可能就叫「批改演示作业」，
    # 不摘会把「查成绩」误判成「要批改」。
    marks = [m.group(1).strip() for p in NAME_PATTERNS[:4] for m in [p.search(text)] if m]
    scan = text
    for mark in marks:
        scan = scan.replace(mark, "")

    review = any(word in scan for word in REVIEW_WRITE_WORDS) or bool(
        re.search(r"(?:打|评|判|给)\s*\d{1,3}\s*分", scan)
    )
    submissions = any(word in scan for word in SUBMISSION_READ_WORDS)
    if not (review or submissions):
        return None
    if "作业" not in scan and "提交" not in scan:
        if not any(word in scan for word in ("批改记录", "批改进度", "批改情况")):
            return None

    # 作业标题 vs 课程名：这个域里书名号大多指作业（「批改《实验一》里…」），
    # 只有明确说「课程」或出现两个书名号时，第一个才当课程。
    course: str | None = None
    title: str | None = None
    if "课程" in text or "这门课" in text:
        course = extract_course_name(text)
        title = extract_assignment_title(text, course)
        if title and course == title:
            title = None
    elif len(marks) >= 2:
        course = marks[0]
        title = extract_assignment_title(text, course) or marks[1]
    elif marks:
        titled = re.search(r"作业\s*《[^》]+》", text)
        only_course = re.match(r"^《|^批改\s*《", text) and not titled and bool(
            re.search(r"》\s*(?:的)?\s*作业", text)
        )
        if only_course:
            course = marks[0]
        else:
            title = extract_assignment_title(text, None)

    args: dict[str, Any] = {}
    if title:
        args["assignmentTitle"] = title
    if course:
        args["courseName"] = course
    classroom = extract_assignment_class(text)
    if classroom:
        args["className"] = classroom

    asks_list = any(
        word in scan
        for word in (
            "哪些", "多少", "几份", "待批改", "没批改", "未批改", "待评审", "没评审",
            "批改记录", "批改情况", "批改进度",
        )
    )
    student = _review_student_name(scan)
    if review and not student and not asks_list:
        return {
            "kind": "clarify",
            "reply": (
                "要批改哪位学生的提交？说全姓名和分数，例如："
                "批改作业《实验一》里张三的提交，给 88 分。"
            ),
            "confidence": 1.0,
        }

    if review and student:
        score = _review_score(text)
        args["studentName"] = student
        if score is None:
            return {
                "kind": "clarify",
                "reply": f"要给《{student}》打多少分（0–100）？例如：给{student}的提交打 88 分。",
                "confidence": 1.0,
            }
        args["score"] = score
        comment = _review_comment(text)
        if comment:
            args["comment"] = comment
        where = f"作业《{title}》" if title else "作业"
        return {
            "kind": "action",
            "agent": "assignment-builder",
            "tool": "assignment.review",
            "args": args,
            "confidence": 0.9,
            "reason": f"作业批改：{where}里《{student}》的人工分 {score}",
        }

    return {
        "kind": "action",
        "agent": "assignment-builder",
        "tool": "assignment.submissions",
        "args": args,
        "confidence": 0.88,
        "reason": "作业域：查看提交情况",
    }


WORKBENCH_READ_WORDS = ("产物", "ai 产物", "ai 结果", "生成过", "AI 产物")
# 模板触发词统一放在 app/routing/templates.py（24 个），这里不再维护第二份。


def _wants_new_course(text: str) -> bool:
    """跨域写编排里必须真的在"建课"，不能把「在《X》里布置作业」当成建新课。"""
    if re.search(r"(建|新建|创建)\s*(一门|一个|门|个)?\s*《[^》]+》", text):
        return True
    return re.search(r"(建|新建|创建|开)\s*(一门|一个|门|个)?\s*(?:课程|课)", text) is not None


def extract_multi_write(text: str) -> dict[str, Any] | None:
    """跨域写编排：一句话里建课 + 加章节 + 布置作业，合并成一张确认卡，顺序执行。

    只在**多个域都有写动作**时生效；单独的建课 / 加章 / 布置作业仍走各自规则。
    规划阶段只做参数抽取，真正的 courseId / classId 在执行时按顺序解析。
    """
    if not _wants_new_course(text):
        return None
    has_assignment = "作业" in text and any(word in text for word in ASSIGNMENT_WRITE_WORDS)
    has_chapters = any(word in text for word in ("章节", "加一章", "加两章", "加三章", "加章"))
    if not has_assignment and not has_chapters:
        return None

    # 新建课：课程名是第一个书名号；作业标题等其它书名号不算。
    # （extract_course_name 现在只认"像课程"的书名号，所以要先从全部书名号里取第一个。）
    marks = [m.group(1).strip() for p in NAME_PATTERNS[:4] for m in [p.search(text)] if m]
    course = next((m for m in marks if m and m not in NOT_COURSE_NAMES), None)
    if not course:
        return None

    chapters: list[str] = []
    if has_chapters:
        # 只把"章节那一段"交给 extract_chapters，避免把后面的作业标题 / 截止时间当成章节名。
        # 允许「再给量子力学班布置作业」这种班级出现在动词前的说法，否则整段会被当成章节列表。
        chapter_source = re.split(
            r"[，,；;]\s*(?:然后|再|并|同时|顺便|另外)?\s*"
            r"(?:帮我|给我|请|麻烦)?\s*(?:给[^，,；;]{0,16})?\s*"
            r"(?:布置|发布|创建|留)",
            text,
        )[0]
        chapter_source = re.split(r"[，,；;][^，,；;]{0,20}作业", chapter_source)[0]
        chapters = extract_chapters(chapter_source)
    if has_chapters and not chapters:
        return {
            "kind": "clarify",
            "reply": "这次要连着做几件事，但没看出要加哪些章。例如：帮我建《数据结构实验》并加两章：绪论、线性表。",
            "confidence": 0.9,
        }

    assignment_title: str | None = None
    assignment_deadline: str | None = None
    if has_assignment:
        asks_list = any(word in text for word in ("哪些", "多少", "几份", "列表", "布置过的作业"))
        if asks_list:
            has_assignment = False
        else:
            assignment_title = extract_assignment_title(text, course)
            assignment_deadline = parse_deadline(text)

    if has_assignment:
        missing = []
        if not assignment_title:
            missing.append("作业标题（放在书名号里，例如《实验一》）")
        if not assignment_deadline:
            missing.append("截止时间（例如 下周五 23:59）")
        if missing:
            return {
                "kind": "clarify",
                "reply": "这次要连着做几件事，但布置作业还缺：" + "、".join(missing) + "。补齐后我出一张确认卡，一次做完。",
                "confidence": 0.9,
            }

    steps: list[dict[str, Any]] = [{"tool": "course.create", "args": {"courseName": course}}]
    for title in chapters:
        steps.append({"tool": "chapter.create", "args": {"courseName": course, "chapterTitle": title}})
    if has_assignment:
        args: dict[str, Any] = {
            "courseName": course,
            "title": assignment_title,
            "deadline": assignment_deadline,
            "description": f"由教学智能体创建：{assignment_title}",
        }
        classroom = extract_assignment_class(text)
        if classroom:
            args["className"] = classroom
        steps.append({"tool": "assignment.create", "args": args})

    labels = ["建课"] + ([f"{len(chapters)} 个章节"] if chapters else []) + (["布置作业"] if has_assignment else [])
    return {
        "kind": "action",
        "agent": "course-builder",
        "tool": "course.create",
        "args": {"courseName": course},
        "steps": steps,
        "confidence": 0.87,
        "reason": f"跨域写编排：{' + '.join(labels)}，一张确认卡顺序执行",
    }


def extract_workbench_request(text: str) -> dict[str, Any] | None:
    """工作台 6 模板（P3）：写 prompt 调 /api/ai/teaching-agent。

    - 读：「查产物 / 看产物 / 有哪些 AI 产物」→ ai.list（R0）
    - 写：模板名 + 课程名 → workbench.*（R1/R2）
    """
    # 读：知识检索（P4）
    if any(w in text for w in ("检索", "查资料", "查教材", "找片段", "找依据", "RAG", "知识检索")):
        course = extract_course_name(text)
        if course:
            # 查询词：去掉课程名 / 触发词 / 动词
            import re as _re
            query = text
            query = _re.sub("《" + _re.escape(course) + "》", "", query, count=1)
            for word in ("检索", "查资料", "查教材", "找片段", "找依据", "RAG", "知识检索"):
                query = _re.sub(word, "", query, count=1)
            query = _re.sub(r"^(?:帮我|给我|请|麻烦|你|检索一下|查一下|找一下)\s*", "", query)
            # 去掉方位词 + 关于：「里关于二叉树的讲解」→「二叉树」
            query = _re.sub(r"^(?:里|中|下|内|上面)\s*(?:关于|有关|对|涉及)?\s*", "", query)
            query = _re.sub(r"^(?:关于|有关|对|涉及)\s*", "", query)
            # 去掉结尾的「的讲解 / 的内容 / 的片段」
            query = _re.sub(r"\s*(?:的|相关)?\s*(?:讲解|内容|片段|资料|说明|依据|部分|章节)\s*$", "", query)
            query = query.strip("。 ，,的、：:")
            if query:
                return {
                    "kind": "action",
                    "agent": "workbench-builder",
                    "tool": "ai.retrieve",
                    "args": {"courseName": course, "query": query},
                    "confidence": 0.8,
                    "reason": "知识检索（RAG）",
                }
            return {
                "kind": "clarify",
                "reply": f"要检索什么内容？例如：检索《{course}》里关于“二叉树”的讲解。",
                "confidence": 1.0,
            }
        return {
            "kind": "clarify",
            "reply": "要检索哪门课的教材？例如：检索《数据结构演示课》里关于“二叉树”的讲解。",
            "confidence": 1.0,
        }

    # 读：AI 产物列表
    if any(w in text for w in ("查产物", "看产物", "AI 产物", "ai 产物", "ai 结果", "生成过")):
        course = extract_course_name(text)
        if course:
            return {
                "kind": "action",
                "agent": "workbench-builder",
                "tool": "ai.list",
                "args": {"courseName": course},
                "confidence": 0.85,
                "reason": "AI 产物列表（只读）",
            }
        return {
            "kind": "clarify",
            "reply": "要查哪门课的 AI 产物？例如：《数据结构演示课》下有哪些 AI 产物。",
            "confidence": 1.0,
        }

    tpl = match_keyword(text)
    if tpl is None:
        return None
    course = extract_course_name(text)
    if tpl.needs_course and not course:
        return {
            "kind": "clarify",
            "reply": f"要生成「{tpl.title}」给哪门课？例如：{tpl.example}",
            "confidence": 1.0,
        }

    # 命中的触发词（长词优先）：从话里去掉它，剩下的当课题 / 要求
    hit = next((kw for kw in sorted(tpl.all_keywords(), key=len, reverse=True) if kw in text), tpl.title)
    prompt = text
    if course:
        prompt = re.sub("《" + re.escape(course) + "》", "", prompt, count=1)
    prompt = prompt.replace(hit, "", 1)
    # 去掉动词前缀（帮我写 / 出一份 / 给 / 请 / 麻烦 / 生成 / 的）
    prompt = re.sub(r"^(?:帮我|给我|请|麻烦|你)\s*", "", prompt)
    prompt = re.sub(r"^(?:写|出|生成|做|给|设计|准备)\s*(?:一\s*份|一\s*篇|一\s*组|一\s*个|一\s*节)?\s*", "", prompt)
    # 去掉"的" / "教学" / "学生" / "同学" 这类前缀
    prompt = re.sub(r"^(?:的|教学|学生|同学)(?:\s*写)?\s*", "", prompt)
    prompt = re.sub(r"^教学\s*[:：]?\s*", "", prompt)
    prompt = re.sub(r"^(?:学生|同学)\s*写\s*", "", prompt)
    prompt = prompt.strip("。 ，,的、：:")
    prompt = re.sub(r"^[：:]+\s*", "", prompt)
    prompt = prompt.strip("。 ，,的、：:")

    if prompt:
        final_prompt = f"课程《{course}》，{hit}：{prompt}" if course else f"{hit}：{prompt}"
    else:
        final_prompt = f"按课程《{course}》生成一份{tpl.title}" if course else f"按模板生成一份{tpl.title}"
    args: dict[str, Any] = {"message": final_prompt, "contextTitle": tpl.title}
    if course:
        args["courseName"] = course
    return {
        "kind": "action",
        "agent": "workbench-builder",
        "tool": tpl.tool,
        "args": args,
        "confidence": 0.8,
        "reason": f"工作台模板：{tpl.title}",
    }


_WB_OVERVIEW_WORDS = (
    "课表",
    "课程表",
    "值日",
    "座位",
    "成绩",
    "作业",
    "档案",
    "全景",
    "一周的课",
)


_WB_WEEKDAYS = {
    "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "日": 7, "天": 7,
    "1": 1, "2": 2, "3": 3, "4": 4, "5": 5, "6": 6, "7": 7,
}
_WB_WRITE_VERBS = (
    "排课", "排到", "排进", "排上", "加课", "加到课表", "设置", "改成", "改为",
    "换到", "调到", "调整",
)
_WB_DELETE_VERBS = ("取消", "删掉", "删除", "去掉", "移除", "撤掉", "清空")
_WB_READ_MARKERS = (
    "什么", "哪节", "有没有", "查", "看看", "是啥", "空的吗", "有课吗",
    "是谁", "有谁", "谁值日", "哪些人", "哪些同学", "名单", "值日表",
    "怎么", "如何", "怎样", "咋",
)


def _workbench_duty_write_intent(text: str) -> bool:
    """「排 / 安排 / 设置 … 值日」这种动作；「值日怎么排」是问句，不算。"""
    return bool(
        re.search(r"(?:排|安排|设置|改成|改为|换|调)[^，。！？]{0,8}值日", text)
        or re.search(r"值日[^，。！？]{0,8}(?:排成|安排成|设成|改成|改为)", text)
    )


def _workbench_timetable_write_intent(text: str) -> bool:
    """「排 / 安排 / 调到 … 周一第1节」这种动作；「周一第1节是什么课」是问句，不算。"""
    slot = r"(?:第?\s*[0-9一二三四五六七八九十]+\s*节(?:课)?|早读|晚自习|课后服务)"
    return bool(
        re.search(r"(?:排课|排到|排进|排上|加课|安排|设置|改成|改为|换到|调到|调整)"
                  r"[^，。！？]{0,10}" + slot, text)
        or re.search(r"排(?![座位名序版队])[^，。！？]{0,10}" + slot, text)
        or re.search(slot + r"[^，。！？]{0,10}(?:排|安排|调|换|上|改成|改为)", text)
    )


def _workbench_weekday(text: str) -> int | None:
    match = re.search(r"(?:周|星期|礼拜)\s*([一二三四五六日天1-7])", text)
    return _WB_WEEKDAYS.get(match.group(1)) if match else None


def _workbench_day_cn(day: int | None) -> str:
    names = "一二三四五六日"
    return f"周{names[day - 1]}" if isinstance(day, int) and 1 <= day <= 7 else f"周{day}"


def _workbench_period(text: str) -> str | None:
    match = re.search(r"(第\s*[0-9一二三四五六七八九十]+\s*节(?:课)?)", text)
    if match:
        return re.sub(r"\s+", "", match.group(1))
    for name in ("早读", "课后服务", "晚自习", "午休"):
        if name in text:
            return name
    return None


def _workbench_schedule_class_name(text: str, names: list[str] | None = None) -> str | None:
    name = _workbench_class_name(text)
    if name:
        # 「把P9全景演示班的…」会把动词粘进班名，去掉后再用。
        cleaned = re.sub(
            r"^(?:给|把|将|帮|请|麻烦|在|工作台|里|中|的|清空|取消|删除|删掉|去掉|"
            r"移除|排到|排进|排课|安排|设置|改成|改为|换到|调到|和|及|与)+",
            "",
            name,
        ).strip("《》「」 ：:，,")
        if cleaned:
            name = cleaned
        return name
    match = re.search(r"([\u4e00-\u9fffA-Za-z\d()（）·\-]{2,30}?班)", text)
    if not match:
        return None
    candidate = match.group(1)
    for student in names or []:
        candidate = candidate.replace(student, "")
    candidate = re.sub(
        r"^(?:给|把|将|帮|请|麻烦|在|工作台|里|中|的|清空|取消|删除|删掉|去掉|移除|"
        r"排到|排进|排课|安排|设置|改成|改为|换到|调到|和|及|与)+",
        "",
        candidate,
    )
    candidate = candidate.strip("《》「」 ：:，,")
    if candidate in ("这个班", "那个班", "哪个班", "几个班", "哪些班", "班级", "班里"):
        return None
    return candidate or None


def _workbench_duty_names(text: str) -> list[str]:
    """从值日话术里取学生姓名；只保留 2-4 个汉字，剔除日期 / 节次 / 指令词。"""
    cleaned = re.sub(r"(?:周|星期|礼拜)\s*[一二三四五六日天1-7]", " ", text)
    cleaned = re.sub(r"第\s*[0-9一二三四五六七八九十]+\s*节(?:课)?", " ", cleaned)
    cleaned = re.sub(r"早读|课后服务|晚自习|午休", " ", cleaned)
    cleaned = re.sub(r"值日(?:表|安排)?", " ", cleaned)
    cleaned = re.sub(r"是谁|有谁|谁值日|哪些人|哪些同学|名单", " ", cleaned)
    cleaned = re.sub(
        r"工作台|班级|学生|帮我|请|麻烦|安排|排课|排到|排进|设置|改成|改为|"
        r"换到|调到|取消|清空|删除|删掉|去掉|移除|把|将|给|让|在|到|的|一下|吧",
        " ",
        cleaned,
    )
    names: list[str] = []
    # 这些片段不是姓名：疑问词 / 时间词 / 动作补语，混进来会写出「怎么排」这种值日学生。
    junk = (
        "怎么", "如何", "怎样", "什么", "哪些", "哪个", "哪儿", "多少", "几个",
        "是谁", "有谁", "谁值", "这周", "本周", "下周", "上周", "这学期", "本周",
        "今天", "明天", "后天", "昨天", "写一份", "做一份", "排一下", "看一下",
        "一下", "可以", "需要", "应该", "是否", "还是", "就是", "一个",
    )
    for part in re.split(r"[、，,;；:：\s和及与]+", cleaned):
        part = part.strip("。！？!?")
        if not (2 <= len(part) <= 4):
            continue
        if not re.fullmatch(r"[\u4e00-\u9fff·]+", part):
            continue
        if any(word in part for word in ("周", "星期", "礼拜", "第", "节", "班", "值日", "今天", "明天", "后天")):
            continue
        if any(word in part for word in junk):
            continue
        if part not in names:
            names.append(part)
    return names


def _workbench_overview_action(class_name: str | None) -> dict[str, Any] | None:
    if not class_name:
        return None
    return {
        "kind": "action",
        "agent": "workbench-builder",
        "tool": "workbench.class_overview",
        "args": {"className": class_name},
        "confidence": 0.86,
        "reason": f"工作台班级：《{class_name}》的课表 / 值日 / 座位 / 成绩 / 作业 / 档案（只读）",
    }


def extract_workbench_schedule_request(text: str) -> dict[str, Any] | None:
    """工作台课表 / 值日写入（P3）。

    只接工作台（state_json）里的课表 / 值日，不是 VTR 课程表。
    读请求（「X 的课表」「周三谁值日」）转给 workbench.class_overview，不在这里硬猜。
    """
    # 座位 / 成绩是第二批，交给 extract_workbench_record_request；这里的「安排」不能抢。
    if "座位" in text:
        return None

    # 整表调课：必须先于单格排课 / 值日识别
    batch = extract_workbench_timetable_batch_request(text)
    if batch:
        return batch

    day = _workbench_weekday(text)
    period = _workbench_period(text)
    triggers = ("值日", "课表", "课程表", "排课", "排到", "排进", "加课", "安排")
    if not any(word in text for word in triggers) and not (day and period):
        return None

    names = _workbench_duty_names(text) if "值日" in text else []
    class_name = _workbench_schedule_class_name(text, names)
    says_workbench = "工作台" in text
    wants_write = (
        any(word in text for word in _WB_WRITE_VERBS)
        or bool(names)
        or _workbench_duty_write_intent(text)
        or _workbench_timetable_write_intent(text)
    )
    wants_clear = any(word in text for word in _WB_DELETE_VERBS)

    # 没有班级名时：明确在排课 / 按天排值日，就问一句班级名；
    # 其余（「帮我写一份值日表」「课表怎么导出」）交给后面的领域，不在这里抢。
    if not class_name and not says_workbench:
        if wants_write or wants_clear:
            if "排课" in text or (day is not None and "值日" in text):
                return {
                    "kind": "clarify",
                    "reply": (
                        "要改哪个班的课表 / 值日？带上班级名，例如："
                        "给工作台高一(3)班排周一第1节，或给工作台高一(3)班排周三值日：张三、李四。"
                    ),
                    "confidence": 1.0,
                    "reason": "工作台课表 / 值日：缺班级名",
                }
        return None

    read_only = any(word in text for word in _WB_READ_MARKERS) and not wants_write and not wants_clear

    # ---------- 值日 ----------
    if "值日" in text:
        if read_only or (not wants_write and not wants_clear):
            return _workbench_overview_action(class_name)
        if not class_name:
            return {
                "kind": "clarify",
                "reply": "要改工作台哪个班的值日？带上班级名，例如：给工作台高一(3)班排周三值日：张三、李四。",
                "confidence": 1.0,
                "reason": "工作台值日：缺班级名",
            }
        if day is None:
            return {
                "kind": "clarify",
                "reply": f"要把《{class_name}》哪一天的值日排成谁？例如：给《{class_name}》排周三值日：张三、李四。",
                "confidence": 1.0,
                "reason": "工作台值日：缺星期几",
            }
        if wants_clear and not names:
            return {
                "kind": "action",
                "agent": "workbench-builder",
                "tool": "workbench.duty_clear",
                "args": {"className": class_name, "day": day},
                "confidence": 0.88,
                "reason": f"工作台值日：清空《{class_name}》周{day}的值日（R2）",
            }
        if not names:
            return {
                "kind": "clarify",
                "reply": f"要把《{class_name}》{_workbench_day_cn(day)}的值日排成谁？把学生姓名说全，例如：张三、李四。",
                "confidence": 1.0,
                "reason": "工作台值日：缺学生姓名",
            }
        return {
            "kind": "action",
            "agent": "workbench-builder",
            "tool": "workbench.duty_set",
            "args": {"className": class_name, "day": day, "students": names},
            "confidence": 0.86,
            "reason": f"工作台值日：把《{class_name}》周{day}的值日排成 {'、'.join(names)}（R2）",
        }

    # ---------- 课表 ----------
    if read_only or (day is None and period is None and not wants_write and not wants_clear):
        return _workbench_overview_action(class_name)
    if day is None or period is None:
        if wants_write or wants_clear:
            return {
                "kind": "clarify",
                "reply": "排课要说清周几、第几节，例如：给工作台高一(3)班排周一第1节。",
                "confidence": 1.0,
                "reason": "工作台排课：缺星期几或节次",
            }
        return _workbench_overview_action(class_name)
    if not class_name:
        return {
            "kind": "clarify",
            "reply": "要给工作台哪个班排课？带上班级名，例如：给工作台高一(3)班排周一第1节。",
            "confidence": 1.0,
            "reason": "工作台排课：缺班级名",
        }

    if not wants_write and not wants_clear:
        return _workbench_overview_action(class_name)

    if wants_clear:
        return {
            "kind": "action",
            "agent": "workbench-builder",
            "tool": "workbench.timetable_remove",
            "args": {"className": class_name, "day": day, "period": period},
            "confidence": 0.86,
            "reason": f"工作台排课：取消《{class_name}》周{day}{period}的课（R2）",
        }

    args: dict[str, Any] = {"className": class_name, "day": day, "period": period}
    for kind in ("早读", "辅导", "晚自习", "课后服务", "正课"):
        if kind in text:
            args["kind"] = kind
            break
    room = _workbench_room(text)
    if room:
        args["room"] = room
    return {
        "kind": "action",
        "agent": "workbench-builder",
        "tool": "workbench.timetable_set",
        "args": args,
        "confidence": 0.86,
        "reason": f"工作台排课：把《{class_name}》排到周{day}{period}（R2）",
    }


def _workbench_seat_key(text: str) -> str | None:
    """座位键：第3排第2列 → 2-1；也认 2-1 / L0 / R0。"""
    match = re.search(r"第?\s*(\d{1,2})\s*排\s*(?:第\s*)?(\d{1,2})\s*(?:列|座|位|个位|号位)", text)
    if match:
        row = max(0, int(match.group(1)) - 1)
        col = max(0, int(match.group(2)) - 1)
        return f"{row}-{col}"
    match = re.search(
        r"(?:座位(?:号|是|为|在|：|:)?|坐到?|坐在|排到?|调到?|换到?|挪到?)\s*"
        r"([0-9]{1,2}\s*[-－]\s*[0-9]{1,2}|[A-Za-z]\s*[0-9]{1,2})",
        text,
    )
    if match:
        key = re.sub(r"\s+", "", match.group(1)).replace("－", "-").upper()
        return key
    match = re.search(
        r"([0-9]{1,2}\s*[-－]\s*[0-9]{1,2}|[A-Za-z]\s*[0-9]{1,2})\s*(?:号)?\s*座位",
        text,
    )
    if match:
        return re.sub(r"\s+", "", match.group(1)).replace("－", "-").upper()
    return None


_WB_PERSON_JUNK = (
    "工作台", "班级", "学生", "成绩", "分数", "得分", "考试", "测验", "测试",
    "座位", "值日", "课表", "课程", "老师", "教师", "怎么", "如何", "什么", "哪一",
    "这个", "那个", "他的", "她的", "一下", "帮我", "请帮", "麻烦", "取消", "清空",
    "删除", "删掉", "去掉", "移除", "安排", "登记", "录入", "修改", "改成", "改为",
    "排到", "调到", "换到", "坐到", "坐在", "清空", "平时", "期中", "期末", "月考",
)


def _workbench_person_name(
    text: str, class_name: str | None, exam_name: str | None = None
) -> str | None:
    """从座位 / 成绩话术里取学生姓名；去掉班级名、考试名和指令词后再匹配。"""
    body = text
    if class_name:
        body = body.replace(class_name, " ")
    if exam_name:
        body = body.replace(f"《{exam_name}》", " ").replace(exam_name, " ")
    body = re.sub(r"《[^》]*》", " ", body)
    body = body.strip()
    body = re.sub(
        r"^(?:给|把|将|让|帮|请|麻烦|工作台|里|中|的|学生|同学|班级)+",
        "",
        body,
    ).strip("的 ")
    body = re.sub(
        r"^(?:(?:取消|清空|删除|删掉|去掉|移除|撤销|安排|排课|排|调|换|设置|登记|"
        r"录入|修改|改成|改为|查|看看|坐)\s*)+",
        "",
        body,
    ).strip("的 ")

    patterns = (
        re.compile(
            r"(?<!的)([\u4e00-\u9fff·]{2,6}?)(?:同学)?\s*(?:的)?\s*"
            r"(?:安排|排到|排进|调到|换到|坐到|坐在|挪到|登记|录入|记|打|改|设)"
        ),
        re.compile(r"(?<!的)([\u4e00-\u9fff·]{2,6}?)(?:同学)?\s*的?\s*(?:座位)"),
        re.compile(r"(?<!的)([\u4e00-\u9fff·]{2,6}?)(?:同学)?\s*的?\s*(?:成绩|分数|得分)"),
        re.compile(r"(?<!的)([\u4e00-\u9fff·]{2,6}?)(?:同学)?\s*(?:坐|安排|排|调|换|挪)(?:在|到|去)"),
    )
    for pattern in patterns:
        for match in pattern.finditer(body):
            name = match.group(1).strip()
            if name.endswith("同学") and len(name) >= 4:
                name = name[:-2]
            if name.endswith("的"):
                name = name[:-1]
            if _is_workbench_person(name):
                return name

    # 没有动词时（如「P9班《期中》张三 88 分」）退化为取一个干净的中文姓名片段。
    for token in re.split(r"[、，,;；:：\s和及与《》]+", body):
        token = token.strip("。！？!?的")
        if _is_workbench_person(token):
            return token
    return None


def _is_workbench_person(value: str) -> bool:
    if not (2 <= len(value) <= 4):
        return False
    if not re.fullmatch(r"[\u4e00-\u9fff·]+", value):
        return False
    # 「丙同学 / 甲同学」本身可能就是学生全名；只拒绝裸露的泛称。
    if value in ("同学", "学生", "班级", "老师", "教师"):
        return False
    if any(word in value for word in _WB_PERSON_JUNK):
        return False
    if any(word in value for word in ("周", "星期", "礼拜", "第", "节", "班", "分")):
        return False
    return True


def _workbench_exam_ref(text: str, class_name: str | None) -> str | None:
    marks = [m.group(1).strip() for m in re.finditer(r"《([^》]+)》", text)]
    for mark in marks:
        if mark and mark != class_name and not mark.endswith("班"):
            return mark
    body = text.replace(class_name, " ") if class_name else text
    match = re.search(
        r"([\u4e00-\u9fffA-Za-z0-9（）()·\-]{2,30}?(?:考试|测验|测试|月考|期中|期末|小测))",
        body,
    )
    if not match:
        return None
    candidate = match.group(1).strip("《》「」 ：:，,")
    candidate = re.sub(
        r"^(?:给|把|将|让|帮|请|麻烦|工作台|班级|的|学生|同学|登记|录入|修改|"
        r"改成|改为|查|看看|成绩|分数|得分|\s)+",
        "",
        candidate,
    ).strip()
    if candidate and not candidate.endswith("班") and len(candidate) >= 2:
        return candidate
    return None


def _workbench_score_value(text: str) -> int | float | None:
    match = re.search(
        r"(?:成绩|分数|得分|打分|记(?:作|为)?|改成|改为|登记为|录入为|设为|是|为|=|:|：)"
        r"\s*([0-9]+(?:\.[0-9]+)?)\s*分?",
        text,
    )
    if not match:
        match = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*分(?:$|[，。！？\s])", text)
    if not match:
        return None
    value = float(match.group(1))
    return int(value) if value.is_integer() else value


def extract_workbench_timetable_batch_request(text: str) -> dict[str, Any] | None:
    """工作台整表调课：「整表调课 / 批量调课 / 一周课表 / 批量排课」触发。

    只接批量意图；单格排课（「给高一(3)班排周一第1节」）仍走 timetable_set。
    缺班级名反问；缺格数（无 cells）反问。
    """
    batch_triggers = ("整表调课", "批量调课", "整表排课", "批量排课", "一周课表", "一周排课")
    if not any(word in text for word in batch_triggers):
        return None
    # 单格 / 值日的触发词也匹配时，仍然让位给单格（「整表调课周一第1节」这种少见情况）
    if "值日" in text:
        return None

    class_name = _workbench_schedule_class_name(text)
    if not class_name:
        return {
            "kind": "clarify",
            "reply": "要整表调课哪个班？带上班级名，例如：给工作台高一(3)班整表调课，周一第1节 正课、周二第1节 早读。",
            "confidence": 1.0,
            "reason": "工作台整表调课：缺班级名",
        }

    # 解析 cells：「周X第N节」+ 可选「正课/早读/辅导/晚自习/课后服务」
    cells: list[dict[str, Any]] = []
    day_re = re.compile(
        r"(?:周|星期|礼拜)\s*([一二三四五六日天1-7])\s*(?:第\s*)?([0-9一二三四五六七八九十]+)\s*节(?:课)?"
    )
    kind_map = {"正课": "正课", "早读": "早读", "辅导": "辅导", "晚自习": "晚自习", "课后服务": "课后服务"}
    for match in day_re.finditer(text):
        day_char = match.group(1)
        day = _WB_WEEKDAYS.get(day_char)
        if day is None:
            continue
        raw_period = re.sub(r"\s+", "", match.group(2))
        # 把中文数字转成阿拉伯数字
        period_num = _wb_grid_number(raw_period)
        period = f"第{period_num}节" if period_num is not None else raw_period
        # 在 match 之后 20 字符内找 kind
        after = text[match.end():match.end() + 20]
        kind = ""
        for k in ("正课", "早读", "辅导", "晚自习", "课后服务"):
            if k in after:
                kind = k
                break
        cells.append({"day": day, "period": period, "kind": kind})

    if not cells:
        return {
            "kind": "clarify",
            "reply": (
                f"《{class_name}》要整表调课哪些格？说清「周几 + 第几节」，"
                "例如：周一第1节 正课、周二第1节 早读、周三第2节 辅导。"
            ),
            "confidence": 1.0,
            "reason": "工作台整表调课：缺 cells",
        }

    return {
        "kind": "action",
        "agent": "workbench-builder",
        "tool": "workbench.timetable_batch",
        "args": {"className": class_name, "cells": cells},
        "confidence": 0.86,
        "reason": f"工作台整表调课：《{class_name}》{len(cells)} 格（R2）",
    }


def extract_workbench_record_request(text: str) -> dict[str, Any] | None:
    """工作台座位 / 成绩写入（P3 第二批）。

    只接明确的写入；「课表 / 座位表 / 成绩统计 / 平均分」这类只读继续走
    workbench.class_overview，不在这里抢。
    """
    has_seat = "座位" in text or bool(re.search(r"(?:坐到|坐在|排座)", text))
    has_score = (
        any(word in text for word in ("成绩", "分数", "得分", "打分"))
        or bool(re.search(r"[0-9]+(?:\.[0-9]+)?\s*分(?:$|[，。！？\s])", text))
    )
    if not has_seat and not has_score:
        return None

    if any(
        word in text
        for word in (
            "怎么排", "如何排", "座位表", "成绩单", "成绩统计", "平均分", "最高分",
            "最低分", "及格率", "排名", "怎么看", "怎么查",
        )
    ):
        return None

    class_name = _workbench_schedule_class_name(text)
    says_workbench = "工作台" in text
    # fallback 正则可能把「帮我写班级的…」截成「我写班」；只读转全景时要求班名可信。
    trusted_class = _workbench_class_name(text) is not None
    wants_clear = any(
        word in text for word in ("取消", "清空", "删除", "删掉", "去掉", "移除", "撤销", "不坐")
    )

    if has_seat:
        student = _workbench_person_name(text, class_name)
        seat = _workbench_seat_key(text)
        seat_write = (
            wants_clear
            or seat is not None
            or any(word in text for word in ("安排", "排到", "调到", "换到", "挪到", "坐到", "坐在", "设成"))
        )
        # 「张三的座位在哪 / 谁坐哪」是只读，交给 class_overview。
        if not seat_write:
            if class_name and (trusted_class or says_workbench):
                return _workbench_overview_action(class_name)
            return None
        if not class_name and not says_workbench:
            return None
        if not class_name:
            return {
                "kind": "clarify",
                "reply": "要调工作台哪个班的座位？带上班级名，例如：把工作台高一(3)班的张三安排到 2-1 座位。",
                "confidence": 1.0,
                "reason": "工作台座位：缺班级名",
            }
        if not student:
            return {
                "kind": "clarify",
                "reply": f"要给《{class_name}》的哪位学生安排座位？说全姓名，例如：把张三安排到 2-1 座位。",
                "confidence": 1.0,
                "reason": "工作台座位：缺学生",
            }
        if wants_clear and not seat:
            return {
                "kind": "action",
                "agent": "workbench-builder",
                "tool": "workbench.seat_clear",
                "args": {"className": class_name, "studentName": student},
                "confidence": 0.86,
                "reason": f"工作台座位：清空《{class_name}》{student}的座位（R2）",
            }
        if not seat:
            return {
                "kind": "clarify",
                "reply": (
                    f"要把《{class_name}》的{student}安排到哪个座位？"
                    "可以用「第3排第2列」，或直接说座位键 2-1 / L0。"
                ),
                "confidence": 1.0,
                "reason": "工作台座位：缺座位",
            }
        # 「取消座位 2-1」这种也按清空处理，避免把取消当成排座。
        if wants_clear:
            return {
                "kind": "action",
                "agent": "workbench-builder",
                "tool": "workbench.seat_clear",
                "args": {"className": class_name, "studentName": student},
                "confidence": 0.86,
                "reason": f"工作台座位：清空《{class_name}》{student}的座位（R2）",
            }
        return {
            "kind": "action",
            "agent": "workbench-builder",
            "tool": "workbench.seat_set",
            "args": {"className": class_name, "studentName": student, "seat": seat},
            "confidence": 0.86,
            "reason": f"工作台座位：把《{class_name}》的{student}安排到 {seat}（R2）",
        }

    # ---------- 成绩 ----------
    exam_name = _workbench_exam_ref(text, class_name)
    student = _workbench_person_name(text, class_name, exam_name)
    score = _workbench_score_value(text)
    score_write = (
        score is not None
        or wants_clear
        or any(
            word in text
            for word in ("登记", "录入", "打分", "改成", "改为", "设为", "修改", "记作")
        )
    )
    # 「张三成绩是多少 / 成绩怎么样」是只读，交给 class_overview。
    if not score_write:
        if class_name and (trusted_class or says_workbench):
            return _workbench_overview_action(class_name)
        return None

    if not class_name and not says_workbench:
        return None
    if not class_name:
        return {
            "kind": "clarify",
            "reply": "要登记工作台哪个班的成绩？带上班级名，例如：给工作台高一(3)班的张三登记《期中考试》成绩 88。",
            "confidence": 1.0,
            "reason": "工作台成绩：缺班级名",
        }
    if not exam_name:
        return {
            "kind": "clarify",
            "reply": f"要登记《{class_name}》哪场考试的成绩？把考试标题说全，例如：《期中考试》。",
            "confidence": 1.0,
            "reason": "工作台成绩：缺考试",
        }
    if not student:
        return {
            "kind": "clarify",
            "reply": f"要登记《{class_name}》里哪位学生的成绩？说全姓名。",
            "confidence": 1.0,
            "reason": "工作台成绩：缺学生",
        }
    if wants_clear and score is None:
        return {
            "kind": "action",
            "agent": "workbench-builder",
            "tool": "workbench.score_clear",
            "args": {"className": class_name, "examName": exam_name, "studentName": student},
            "confidence": 0.86,
            "reason": f"工作台成绩：清空《{class_name}》{student}的《{exam_name}》成绩（R2）",
        }
    if score is None:
        return {
            "kind": "clarify",
            "reply": f"要给《{class_name}》的{student}登记多少分？例如：登记《{exam_name}》成绩 88。",
            "confidence": 1.0,
            "reason": "工作台成绩：缺分数",
        }
    return {
        "kind": "action",
        "agent": "workbench-builder",
        "tool": "workbench.score_set",
        "args": {
            "className": class_name,
            "examName": exam_name,
            "studentName": student,
            "score": score,
        },
        "confidence": 0.86,
        "reason": f"工作台成绩：登记《{class_name}》{student}的《{exam_name}》成绩 {score}（R2）",
    }


_WB_CN_DIGIT = {
    "一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}


def _wb_grid_number(token: str) -> int | None:
    token = (token or "").strip()
    if not token:
        return None
    if token.isdigit():
        return int(token)
    if token == "十":
        return 10
    if len(token) == 1:
        return _WB_CN_DIGIT.get(token)
    if token.startswith("十") and len(token) == 2:
        return 10 + _WB_CN_DIGIT.get(token[1], 0)
    if token.endswith("十") and len(token) == 2:
        return _WB_CN_DIGIT.get(token[0], 0) * 10
    if "十" in token:
        head, _, tail = token.partition("十")
        return _WB_CN_DIGIT.get(head, 1) * 10 + (_WB_CN_DIGIT.get(tail, 0) if tail else 0)
    return None


_WB_GRID_NUM = r"(\d{1,2}|[一二三四五六七八九十]{1,3})"


def extract_workbench_seat_auto_request(text: str) -> dict[str, Any] | None:
    """工作台自动排座（P3 第三批）：按名单顺序行优先填「排 × 列」网格。

    必须早于座位 / 成绩写入，否则「自动排座位」会被当成只读的全景查询。
    缺排数 / 列数直接反问，不发确认卡。
    """
    auto_words = (
        "自动排座", "自动排座位", "一键排座", "一键排座位", "批量排座", "批量排座位",
        "全班排座", "全班排座位", "统一排座", "统一排座位", "按名单排座", "按名单排座位",
        "自动安排座位", "自动分配座位",
    )
    has_auto = any(word in text for word in auto_words)
    says_plan = any(word in text for word in ("排座位", "排座"))
    if not has_auto and not says_plan:
        return None
    if any(
        word in text
        for word in ("座位表", "谁坐哪", "怎么排", "如何排", "怎么调", "如何调", "怎么看")
    ):
        return None

    class_name = _workbench_schedule_class_name(text)
    # 只说「给张三排座位」时，那是一个学生的座位，交给 seat_set；不抢。
    if not has_auto and _workbench_person_name(text, class_name) is not None:
        return None
    if not class_name:
        return {
            "kind": "clarify",
            "reply": "要给工作台哪个班自动排座？带上班级名，例如：给工作台高一(3)班自动排座，5 排 6 列。",
            "confidence": 1.0,
            "reason": "工作台自动排座：缺班级名",
        }

    rows: int | None = None
    cols: int | None = None
    pair = re.search(_WB_GRID_NUM + r"\s*[×xX*]\s*" + _WB_GRID_NUM, text)
    if pair:
        rows = _wb_grid_number(pair.group(1))
        cols = _wb_grid_number(pair.group(2))
    if rows is None:
        match = re.search(_WB_GRID_NUM + r"\s*(?:排|行)", text)
        if match:
            rows = _wb_grid_number(match.group(1))
    if cols is None:
        match = re.search(_WB_GRID_NUM + r"\s*(?:列|组)", text)
        if match:
            cols = _wb_grid_number(match.group(1))
    if cols is None:
        match = re.search(r"每\s*排\s*" + _WB_GRID_NUM + r"\s*(?:人|个|座)", text)
        if match:
            cols = _wb_grid_number(match.group(1))

    start_row = 0
    start_col = 0
    start = re.search(
        r"从\s*第?\s*" + _WB_GRID_NUM + r"\s*排\s*(?:第?\s*" + _WB_GRID_NUM + r"\s*列)?\s*开始",
        text,
    )
    if start:
        start_row = max(0, (_wb_grid_number(start.group(1)) or 1) - 1)
        if start.group(2):
            start_col = max(0, (_wb_grid_number(start.group(2)) or 1) - 1)

    keep_existing = bool(
        re.search(
            r"保留(?:已有|原有|原来的?|现有)?座位|只给没(?:有)?座位|补(?:空位|座位)|不动已有",
            text,
        )
    )

    if rows is None and cols is None:
        return {
            "kind": "clarify",
            "reply": (
                f"《{class_name}》要按几排 × 几列排座？"
                "例如：给《" + class_name + "》自动排座，5 排 6 列。"
            ),
            "confidence": 1.0,
            "reason": "工作台自动排座：缺排数和列数",
        }
    if rows is None:
        return {
            "kind": "clarify",
            "reply": f"《{class_name}》排几排？例如：自动排座，5 排 {cols} 列。",
            "confidence": 1.0,
            "reason": "工作台自动排座：缺排数",
        }
    if cols is None:
        return {
            "kind": "clarify",
            "reply": f"《{class_name}》每排几列？例如：自动排座，{rows} 排 6 列。",
            "confidence": 1.0,
            "reason": "工作台自动排座：缺列数",
        }

    args: dict[str, Any] = {
        "className": class_name,
        "rows": rows,
        "cols": cols,
        "startRow": start_row,
        "startCol": start_col,
        "keepExisting": keep_existing,
    }
    return {
        "kind": "action",
        "agent": "workbench-builder",
        "tool": "workbench.seat_auto",
        "args": args,
        "confidence": 0.86,
        "reason": f"工作台自动排座：《{class_name}》{rows} 排 × {cols} 列（R2）",
    }


def extract_workbench_class_request(text: str) -> dict[str, Any] | None:
    """工作台里的「班级 / 学生」结构化意图（P8）。

    这是**工作台**的班级（state.classes），不是 VTR 教学班（/api/classes，仍只读）。
    只要话里带「工作台」就按工作台处理；不带「工作台」时，只接「高一(3)班」这类
    明显的年级班名，避免把「数据结构演示课那个班的学生名单」抢过来。
    """
    class_name = _workbench_class_name(text)
    says_workbench = "工作台" in text
    if not says_workbench and not _looks_like_school_class_name(class_name):
        return None

    # 1) 班级列表：我在工作台有哪些班 / 工作台里有几个班 / 看看工作台上的班级
    if (
        re.search(r"(?:哪些|几个|多少|几)\s*(?:个)?\s*班", text)
        or "班级列表" in text
        or "我的班" in text
        or "带的班" in text
        or "班级" in text
    ) and not _workbench_student_name(text):
        return {
            "kind": "action",
            "agent": "workbench-builder",
            "tool": "workbench.class_list",
            "args": {},
            "confidence": 0.88,
            "reason": "工作台班级：我的班级列表（只读）",
        }

    # 2) 改班名：把工作台的高一(3)班改名为高一(4)班
    if any(word in text for word in ("改名", "重命名", "改成", "改为")):
        new_name = _workbench_new_class_name(text)
        if not class_name:
            return {
                "kind": "clarify",
                "reply": "要改工作台里的哪个班？例如：把工作台的高一(3)班改名为高一(4)班。",
                "confidence": 1.0,
            }
        if not new_name:
            return {
                "kind": "clarify",
                "reply": f"要把工作台班级《{class_name}》改成什么名字？例如：改名为高一(4)班。",
                "confidence": 1.0,
            }
        args: dict[str, Any] = {"className": class_name, "name": new_name}
        room = _workbench_room(text)
        if room:
            args["room"] = room
        return {
            "kind": "action",
            "agent": "workbench-builder",
            "tool": "workbench.class_rename",
            "args": args,
            "confidence": 0.86,
            "reason": f"工作台班级：把《{class_name}》改名为《{new_name}》（R2）",
        }

    # 3) 移除学生（R3）：把工作台高一(3)班的学生李雷移除
    if any(word in text for word in ("移除", "移出", "删除", "去掉")) and any(
        word in text for word in ("学生", "同学")
    ):
        student = _workbench_student_name(text)
        if not class_name:
            return {
                "kind": "clarify",
                "reply": "要从工作台哪个班移除学生？例如：把工作台高一(3)班的学生李雷移除。",
                "confidence": 1.0,
            }
        if not student:
            return {
                "kind": "clarify",
                "reply": f"要从工作台班级《{class_name}》移除哪位学生？说全姓名，我再确认。",
                "confidence": 1.0,
            }
        return {
            "kind": "action",
            "agent": "workbench-builder",
            "tool": "workbench.student_remove",
            "args": {"className": class_name, "studentName": student},
            "confidence": 0.85,
            "reason": f"工作台班级：从《{class_name}》移除学生《{student}》（R3 两次确认 + 输入姓名）",
        }

    # 4) 加学生：给工作台的高一(3)班加个学生叫李雷
    if any(word in text for word in ("加", "添加", "新增", "加入")) and any(
        word in text for word in ("学生", "同学", "男生", "女生")
    ):
        student = _workbench_student_name(text)
        if not class_name:
            return {
                "kind": "clarify",
                "reply": "要往工作台哪个班加学生？例如：给工作台的高一(3)班加个学生叫李雷。",
                "confidence": 1.0,
            }
        if not student:
            return {
                "kind": "clarify",
                "reply": f"要给工作台班级《{class_name}》加哪位学生？告诉我姓名即可。",
                "confidence": 1.0,
            }
        args = {"className": class_name, "name": student}
        student_no = _workbench_student_no(text)
        if student_no:
            args["studentNo"] = student_no
        gender = _workbench_gender(text)
        if gender:
            args["gender"] = gender
        return {
            "kind": "action",
            "agent": "workbench-builder",
            "tool": "workbench.student_add",
            "args": args,
            "confidence": 0.86,
            "reason": f"工作台班级：给《{class_name}》加学生《{student}》（R2）",
        }

    # 5) 建班：在工作台建一个班叫高一(3)班
    if re.search(r"(?:建|新建|创建|开)\s*(?:一个|个|一间|间)?\s*(?:班|班级)", text):
        if not class_name or _is_action_phrase(class_name):
            return {
                "kind": "clarify",
                "reply": "要建的班叫什么名字？例如：在工作台建一个班叫高一(3)班。",
                "confidence": 1.0,
                "reason": "工作台建班：缺班级名称",
            }
        args = {"name": class_name}
        room = _workbench_room(text)
        if room:
            args["room"] = room
        if "班主任班" in text:
            args["headTeacher"] = True
        return {
            "kind": "action",
            "agent": "workbench-builder",
            "tool": "workbench.class_create",
            "args": args,
            "confidence": 0.88,
            "reason": f"工作台班级：新建《{class_name}》（R2）",
        }

    # 班级全景（只读）：工作台高一(3)班的课表 / 值日 / 座位 / 成绩 / 作业 / 档案
    # 位置很关键：必须排在「改名 / 移除 / 加学生 / 建班」之后（"加个学生"也含"学生"），
    # 但要在「查名单」之前（"学生成绩"里的"学生"不能被当成查名单）。
    # 判断关键词时要先把班级名抠掉，否则「P9全景演示班」里的「全景」会把自己判成全景请求。
    probe = text.replace(class_name, "") if class_name else text
    if any(word in probe for word in _WB_OVERVIEW_WORDS) and not any(
        word in text for word in ("布置", "发布", "批改", "催交", "录入", "导入")
    ):
        if not class_name:
            return {
                "kind": "clarify",
                "reply": "要看工作台哪个班的课表 / 值日 / 座位 / 成绩 / 作业 / 档案？带上班级名，例如：工作台高一(3)班的课表。",
                "confidence": 1.0,
                "reason": "工作台全景：缺班级名称",
            }
        return {
            "kind": "action",
            "agent": "workbench-builder",
            "tool": "workbench.class_overview",
            "args": {"className": class_name},
            "confidence": 0.86,
            "reason": f"工作台班级：《{class_name}》的课表 / 值日 / 座位 / 成绩 / 作业 / 档案（只读）",
        }

    # 6) 查名单 / 人数：工作台的高一(3)班有多少人
    # 注意：「看看…的学生名单」里的「名单」会被 _workbench_student_name 误认成学生姓名，
    # 所以这里要求「多少人/人数/学生/同学」，但不要求「名单」。
    if class_name and any(word in text for word in ("多少人", "人数", "学生", "同学")):
        return {
            "kind": "action",
            "agent": "workbench-builder",
            "tool": "workbench.student_list",
            "args": {"className": class_name},
            "confidence": 0.87,
            "reason": f"工作台班级：《{class_name}》的学生名单（只读）",
        }
    return None


def _workbench_class_name(text: str) -> str | None:
    """从工作台话术里取班级名；只认 ……班 结尾的片段。"""
    # 先去掉批量调课的触发词，避免「批量调课P9全景演示班」被当成班名的一部分。
    cleaned = re.sub(r"(?:整表|批量|一周)\s*(?:调课|排课|课表|排课表)", " ", text)
    marks = []
    for pattern in NAME_PATTERNS[:4]:
        marks.extend(m.group(1).strip() for m in pattern.finditer(cleaned))
    for mark in marks:
        if mark.endswith("班") and 2 <= len(mark) <= 30:
            return mark
    # 高一(3)班 / 初二（7）班 / 3年级2班：优先认这种标准行政班名，
    # 避免把「看看高一(3)班」里的「看看」当成名字的一部分。
    grade = re.search(
        r"((?:高|初|小)[一二三四五六]?[（(]\d{1,2}[）)]班|\d{1,2}年级\d{1,2}班)",
        cleaned,
    )
    if grade:
        return grade.group(1)
    for pattern in (
        re.compile(r"(?:叫|名为|叫做|名字是)\s*([^\s，。！？,；;]{1,30}?班)"),
        re.compile(r"工作台(?:里|中)?\s*的?\s*([\u4e00-\u9fffA-Za-z\d()（）·\-]{1,30}?班)"),
        re.compile(r"([\u4e00-\u9fffA-Za-z\d()（）·\-]{1,30}?班)(?:的|里|中|有多少|人数|学生|同学)"),
    ):
        match = pattern.search(cleaned)
        if match:
            name = match.group(1).strip("《》「」 ")
            if name and name not in ("这个班", "那个班", "哪个班", "几个班", "哪些班", "班级"):
                return name
    return None


def _workbench_new_class_name(text: str) -> str | None:
    match = re.search(
        r"(?:改名|改成|改为|重命名)\s*(?:为|成|叫)?\s*([^\s，。！？,；;]{1,30}?班)",
        text,
    )
    if match:
        return match.group(1).strip("《》「」 ")
    return None


def _workbench_student_name(text: str) -> str | None:
    patterns = (
        re.compile(r"(?:把|将)\s*([\u4e00-\u9fff·]{2,10})\s*(?:同学)?\s*从[^，。！？]{0,20}班"),
        re.compile(r"(?:学生|同学)\s*(?:叫|名为|叫做|名字是)\s*([\u4e00-\u9fff·]{2,10})"),
        re.compile(r"(?:学生|同学)\s*([\u4e00-\u9fff·]{2,10}?)(?=移除|删除|移出|去掉|$|[，。,\s])"),
        re.compile(r"(?:加|添加|新增|加入)\s*(?:个|一个|一名)?\s*(?:学生|同学)\s*([\u4e00-\u9fff·]{2,10})"),
        re.compile(r"叫\s*([\u4e00-\u9fff·]{2,10})"),
    )
    for pattern in patterns:
        match = pattern.search(text)
        if not match:
            continue
        name = match.group(1).strip()
        # 「加个学生叫李雷同学」→ 去掉口语后缀
        if name.endswith("同学") and len(name) >= 4:
            name = name[:-2]
        if name.endswith(("班", "级", "生", "同学")) or len(name) < 2:
            continue
        if name in ("名单", "人数", "多少", "移除", "删除", "添加"):
            continue
        if any(word in name for word in ("移除", "删除", "移出", "去掉", "添加", "新增")):
            continue
        return name
    return None


def _workbench_student_no(text: str) -> str | None:
    match = re.search(r"学号\s*(?:是|为|叫)?\s*([0-9A-Za-z\-]{1,20})", text)
    return match.group(1) if match else None


def _workbench_room(text: str) -> str | None:
    match = re.search(r"教室\s*(?:是|为|在|叫)?\s*([^\s，。！？,；;]{1,30})", text)
    return match.group(1) if match else None


def _workbench_gender(text: str) -> str | None:
    if "女生" in text or "女同学" in text:
        return "F"
    if "男生" in text or "男同学" in text:
        return "M"
    return None


def _looks_like_school_class_name(name: str | None) -> bool:
    """高一(3)班 / 初二（7）班 / 3年级2班：像工作台里的行政班，而不是 VTR 教学班全名。"""
    if not name:
        return False
    return bool(
        re.match(r"^(?:高|初|小)[一二三四五六]?[（(]\d{1,2}[）)]班$", name)
        or re.match(r"^\d{1,2}年级\d{1,2}班$", name)
    )


def _is_action_phrase(name: str | None) -> bool:
    """「建一个班」「加个班」不是班级名，是没说名字。"""
    if not name:
        return True
    return bool(
        re.match(r"^(?:建|新建|创建|开|来|加|删|移除|添加)", name)
        or name in ("一个班", "个班", "班级")
    )


# ---------------------------------------------------------------------------
# 通知 / 公告 / 系统消息（只读）
# ---------------------------------------------------------------------------
# VTR 里是两套数据，别混：
#   · 公告 notices：学校公告板（/api/notices），后端没有已读记录，做不了"未读公告"；
#   · 系统消息 notifications：发给"我"的站内信（/api/notifications），有未读状态和未读数。
NOTICE_DOMAIN_WORDS = ("公告",)
NOTIFICATION_DOMAIN_WORDS = ("通知", "消息", "站内信")
NOTICE_WRITE_WORDS = ("删除", "撤回", "置顶", "群发", "推送", "编辑")
NOTICE_WRITE_PATTERN = re.compile(
    r"(?:发|写|建|做|推|发布|新建|创建)\s*(?:个|一条|一个|条|一批)?\s*(?:通知|公告|消息)"
)
UNREAD_WORDS = ("未读", "没读", "未查看", "没看过", "新的", "新通知", "新消息")
UNREAD_COUNT_WORDS = ("几条", "多少条", "多少个未读", "未读数", "未读条数", "未读数量")


def extract_notice_request(text: str) -> dict[str, Any] | None:
    """公告 / 系统消息只读意图。写动作（发/写/撤回/置顶…）一律不接。"""
    if any(word in text for word in NOTICE_WRITE_WORDS) or NOTICE_WRITE_PATTERN.search(text):
        return None

    if any(word in text for word in NOTICE_DOMAIN_WORDS):
        if any(word in text for word in ("详情", "正文", "内容")):
            return {
                "kind": "clarify",
                "reply": "要看哪条公告？我先列出公告列表，你说标题或序号，我再打开详情。",
                "confidence": 1.0,
                "reason": "公告详情需要 id，先列列表让用户挑",
            }
        return {
            "kind": "action",
            "agent": "class-builder",
            "tool": "notice.list",
            "args": {},
            "confidence": 0.86,
            "reason": "公告域：已发布公告列表（只读，分页）",
        }

    if not any(word in text for word in NOTIFICATION_DOMAIN_WORDS):
        return None
    if any(word in text for word in UNREAD_COUNT_WORDS):
        return {
            "kind": "action",
            "agent": "class-builder",
            "tool": "notification.unread",
            "args": {},
            "confidence": 0.86,
            "reason": "系统消息：未读条数",
        }
    if any(word in text for word in UNREAD_WORDS):
        return {
            "kind": "action",
            "agent": "class-builder",
            "tool": "notification.list",
            "args": {"unreadOnly": True},
            "confidence": 0.86,
            "reason": "系统消息：只看未读",
        }
    return {
        "kind": "action",
        "agent": "class-builder",
        "tool": "notification.list",
        "args": {},
        "confidence": 0.84,
        "reason": "系统消息：我的站内消息列表",
    }


# ---------------------------------------------------------------------------
# 考试 / 章节测验（只读）
# ---------------------------------------------------------------------------
# 「考试」和「测试 / 测验」是两件事：考试走 /api/exams（按课程），
# 章节测验走 /api/chapter-quizzes（必须课程 + 小节，后端没有整门课的测验列表）。
EXAM_WRITE_WORDS = (
    "组卷", "出卷", "建考试", "加考试", "安排考试", "删除", "撤回", "撤销", "归档", "恢复", "修改", "改成", "设置",
)
EXAM_WRITE_PATTERN = re.compile(
    r"(?:新建|创建|发布|安排|加|建)\s*(?:一场|一个|个|场)?\s*考试"
)
EXAM_OTHER_DOMAINS = (
    "成绩", "分数", "得分", "及格", "批改", "阅卷", "监考", "报名", "补考", "作弊", "交卷", "答题",
    "分析", "总结", "反思", "报告",
)
# 考试成绩统计：这些词出现在「考试 + 成绩/统计/及格率」语境时走 exam.results，
# 不再被 EXAM_OTHER_DOMAINS 里的「成绩 / 分数 / 得分 / 及格」挡掉。
EXAM_RESULTS_WORDS = (
    "成绩统计", "考试成绩", "及格率", "考试平均分", "考试最高分", "考试最低分",
    "得分率", "最高分", "最低分",
    "正确率", "分数段", "谁考得最好", "谁考得最高", "考试统计",
)

QUIZ_WORDS = ("章节测验", "小节测验", "随堂测验", "随堂测", "章节测试", "小节测试", "测验")
QUIZ_WRITE_WORDS = ("组卷", "出卷", "删除", "撤回", "撤销", "归档", "修改", "改成")
QUIZ_WRITE_PATTERN = re.compile(
    r"(?:新建|创建|发布|安排|加|建)\s*(?:一个|个|场)?\s*(?:章节|小节|随堂)?\s*(?:测验|测试)"
    )
QUIZ_OTHER_DOMAINS = ("成绩", "分数", "得分", "批改", "阅卷", "交卷", "答题")
# 「已发布的章节测验」里的「已发布」不是课程名，别让它变成 courseName。
COURSE_NAME_STOPWORDS = frozenset(
    {
        "已发布", "未发布", "发布", "新建", "创建", "最近", "所有", "全部", "这些", "那些",
        "新的", "最新", "本课", "这门", "那门", "该门", "今天", "明天", "一场", "考试",
    }
)


EXAM_EDIT_WORDS = ("改", "修改", "调整", "换成", "换掉", "替换", "删除", "删掉", "取消", "撤回", "归档")
EXAM_WRITE_VERBS = ("创建", "新建", "组卷", "出卷", "发布", "安排")
# 成绩语境里的「改」是批改 / 改分，不在这里拦
EXAM_RESULT_CONTEXT = ("成绩", "分数", "得分", "及格", "批改", "阅卷", "评分")
# 「主题班会：期中考试后的反思与调整」这类是文案任务，不是改考试
EXAM_CONTENT_WORDS = ("班会", "主题", "教案", "反思", "方案", "设计", "试卷分析", "讲评", "评语")
EXAM_REVIEW_WORDS = ("批改考试", "阅卷", "批改答卷", "批改试卷", "给考试打分", "给考试评分")


def extract_exam_edit_request(text: str) -> dict[str, Any] | None:
    """改 / 删考试：exam.update（仅 DRAFT）/ exam.delete（仅 DRAFT 且无作答）。

    不拦的话，「删除《X》的考试《Y》」会被课件删除规则当成删课件，
    「把考试的时长改成 90 分钟」会被第二段模板猜成「试卷分析报告」。
    批改 / 阅卷不在这里：考试和章节测验共用一套答卷，交给 extract_quiz_manage_request
    走 quiz.review_pending / quiz.review_answer。
    """
    if "考试" not in text and not any(word in text for word in ("阅卷", "批改答卷", "批改试卷")):
        return None
    if any(word in text for word in EXAM_CONTENT_WORDS):
        return None
    # 批改 / 阅卷 / 改分交给测验批阅；不能在这里抢成「改考试」
    if any(word in text for word in EXAM_REVIEW_WORDS):
        return None
    if any(word in text for word in EXAM_WRITE_VERBS):
        return None
    if any(word in text for word in EXAM_RESULT_CONTEXT):
        return None
    if not any(word in text for word in EXAM_EDIT_WORDS):
        return None

    is_archive = "归档" in text
    course = _course_name_or_none(text)
    # 「归档考试《期中考试》」只有一个书名号：X 是考试标题，不是课程名。
    # extract_course_name 会把「期中考试」剥成「期中」当课程，必须先排除。
    if len(re.findall(r"《([^》]{1,200})》", text)) == 1 and re.search(r"(?:考试|试卷)\s*《", text):
        course = None
    if not course:
        return {
            "kind": "clarify",
            "reply": (
                "要归档哪门课的考试？把课程名和考试标题放在书名号里。"
                "例如：归档《数据结构演示课》的考试《期中考试》。"
                if is_archive
                else "要改 / 删哪门课的考试？把课程名放在书名号里。例如：删除《数据结构演示课》的考试《期中考试》。"
            ),
            "confidence": 1.0,
            "reason": "考试归档：缺课程名" if is_archive else "考试改删：缺课程名",
        }
    marks: list[str] = []
    for pattern in NAME_PATTERNS[:4]:
        for m in pattern.finditer(text):
            name = (m.group(1) or "").strip()
            if name:
                marks.append(name)
    title = next((mark for mark in marks if mark != course and mark not in NOT_COURSE_NAMES), None)
    if not title:
        return {
            "kind": "clarify",
            "reply": (
                f"要归档《{course}》下的哪一场考试？把考试标题放在书名号里，"
                f"例如：归档《{course}》的考试《期中考试》。"
                if is_archive
                else f"要改 / 删《{course}》下的哪一场考试？把考试标题放在书名号里，例如：删除《{course}》的考试《期中考试》。"
            ),
            "confidence": 1.0,
            "reason": "考试归档：缺考试标题" if is_archive else "考试改删：缺考试标题",
        }

    if is_archive:
        return {
            "kind": "action",
            "agent": "course-builder",
            "tool": "exam.archive",
            "args": {"courseName": course, "examTitle": title},
            "confidence": 0.9,
            "reason": f"归档考试《{title}》（仅已发布；归档后不可恢复）",
        }

    is_delete = any(word in text for word in ("删除", "删掉", "移除", "撤掉"))
    if is_delete:
        return {
            "kind": "action",
            "agent": "course-builder",
            "tool": "exam.delete",
            "args": {"courseName": course, "examTitle": title},
            "confidence": 0.9,
            "reason": f"删除考试《{title}》（仅草稿且无作答，R3）",
        }

    args: dict[str, Any] = {"courseName": course, "examTitle": title}
    changed = False
    new_title = None
    title_change = re.search(r"(?:考试)?(?:标题|名字)\s*(?:改成|改为|换成)\s*《?([^》，。；;]{1,100})》?", text)
    if title_change:
        new_title = title_change.group(1).strip()
    if new_title:
        args["title"] = new_title
        changed = True
    duration = re.search(r"(?:时长|答题时间|考试时间)\s*(?:改成|改为|设为|调整到|调整为|换成|为|是|：|:)?\s*(\d{1,3})\s*分钟", text)
    if duration:
        args["durationMinutes"] = int(duration.group(1))
        changed = True
    total = re.search(r"(?:总分|满分)\s*(?:改成|改为|设为|调整到|调整为|换成|为|是|：|:)?\s*(\d{1,3})", text)
    if total:
        args["totalScore"] = int(total.group(1))
        changed = True
    limit = re.search(r"(?:次数|提交次数|作答次数)\s*(?:改成|改为|设为|调整到|调整为|换成|为|是|：|:)?\s*(\d{1,2})", text)
    if limit:
        args["attemptLimit"] = int(limit.group(1))
        changed = True
    desc = re.search(r"(?:说明|描述|简介)\s*(?:改成|改为|换成)\s*(.+)$", text, re.S)
    if desc:
        args["description"] = desc.group(1).strip()
        changed = True
    if not changed:
        return {
            "kind": "clarify",
            "reply": (
                f"要把《{title}》改成什么？支持改标题 / 说明 / 总分 / 时长 / 作答次数 / 开始时间，"
                "例如：把《期中考试》的时长改成 90 分钟。"
            ),
            "confidence": 1.0,
            "reason": "考试修改：缺要改的字段",
        }
    return {
        "kind": "action",
        "agent": "course-builder",
        "tool": "exam.update",
        "args": args,
        "confidence": 0.88,
        "reason": f"修改考试《{title}》（仅草稿）",
    }


def extract_exam_write_request(text: str) -> dict[str, Any] | None:
    """考试写操作：创建草稿（可带题库题目组卷） / 发布。

    必须在成绩统计（EXAM_RESULTS_WORDS）之前判断，避免「发布考试的成绩统计」被当成只读统计。
    题目 id 必须逐道来自课程题库且已发布（PUBLISHED）：用户点名「第 1、2、3 题 / 第 1 题」
    这类明确序号时，路由只负责记下序号，执行前再用 exam.questions 按序号对回真实题库 id；
    用户没点名的，就建空卷草稿，让用户去考试页选题，不猜题。
    """
    # 只认明确写动词 + 考试（组卷 / 出卷 也指"建一场考试"）。
    # 口语里动词常常不挨着"考试"（「发布《X》的考试《Y》」），
    # 所以单独出现这些词也算写操作。
    if not re.search(
        r"(?:新建|创建|发布|安排|加|建|组卷|出卷)\s*(?:一场|一个|个|场)?\s*考试", text
    ) and not any(word in text for word in ("组卷", "出卷", "发布")):
        return None
    # 只读语境里的"发布"不算（「已发布的章节测验」「哪些已发布的考试」）
    if "已发布" in text and not any(word in text for word in ("组卷", "出卷", "新建", "创建", "安排")):
        return None
    # 成绩 / 分析等语境不是写操作
    if any(word in text for word in EXAM_OTHER_DOMAINS):
        return None
    course = _course_name_or_none(text)
    if not course:
        return {
            "kind": "clarify",
            "reply": "要操作哪门课的考试？把课程名放在书名号里。例如：在《数据结构演示课》创建考试《期末考试》。",
            "confidence": 1.0,
            "reason": "考试写操作：缺课程名",
        }
    # 标题：《X》《Y》里不是课程的那个；没有书名号就反问，不编。
    # 课程名也可能带书名号（在《X》创建…），所以用 finditer 拿全部书名号再排除课程名。
    marks: list[str] = []
    for pattern in NAME_PATTERNS[:4]:
        for m in pattern.finditer(text):
            name = (m.group(1) or "").strip()
            if name:
                marks.append(name)
    title = next((mark for mark in marks if mark != course and mark not in NOT_COURSE_NAMES), None)
    has_publish = "发布" in text
    tool = "exam.publish" if has_publish else "exam.create"
    args: dict[str, Any] = {"courseName": course}
    # 组卷：只认明确的题目序号（「第 1、2、3 题」/「前 3 道」），不猜题。
    # 序号是口语里的第 N 题，执行前由 exam.questions 按题库顺序对回真实 id。
    if tool == "exam.create":
        numbers: list[int] = []
        # 「第 1、2、3 题」：顿号串里的每个序号都算
        for m in re.finditer(r"第\s*(\d{1,2}(?:[、，,\s]+\d{1,2})*)\s*(?:道|个|题|题目)?", text):
            numbers.extend(int(part) for part in re.split(r"[、，,\s]+", m.group(1)) if part.isdigit())
        # 「前 2 道题」：取第 1..N 道
        m = re.search(r"前\s*(\d{1,2})\s*(?:道|个|题|题目)", text)
        if m:
            numbers.extend(range(1, int(m.group(1)) + 1))
        if numbers:
            args["questionIds"] = sorted(set(numbers))
    if not title:
        return {
            "kind": "clarify",
            "reply": (
                f"要发布《{course}》下的哪一场考试？把标题说全一点。"
                if has_publish
                else f"《{course}》下要创建一场叫什么名字的考试？把标题放在书名号里。"
            )
            + f"例如：{('发布' if has_publish else '创建')}《{course}》的考试《期中考试》。",
            "confidence": 1.0,
            "reason": "考试写操作：缺标题",
        }
    args["examTitle"] = title
    args["examName"] = title
    return {
        "kind": "action",
        "agent": "course-builder",
        "tool": tool,
        "args": args,
        "confidence": 0.88,
        "reason": f"考试域写操作：{course} 的{'发布' if has_publish else '创建'}考试",
    }


def extract_exam_results_request(text: str) -> dict[str, Any] | None:
    """考试成绩统计：有课程名 → exam.results；没课程名 → 反问，不编 courseId。

    「及格率 / 得分率 / 最低分」这类词本身就指向考试结果，不再要求话里出现「考试」。
    工作台班级有自己的成绩汇总（class_overview），作业域有自己的 submissions 路由（P10），都不碰。
    """
    if "工作台" in text or "作业" in text:
        return None
    if not any(word in text for word in EXAM_RESULTS_WORDS):
        return None
    course = _course_name_or_none(text)
    if not course:
        match = re.search(r"在\s*([\u4e00-\u9fff\w]{1,30}?)\s*(?:课程|课)\s*(?:下|下面|里|中)", text)
        if match:
            candidate = _clean_course_name(match.group(1))
            if candidate and candidate not in NOT_COURSE_NAMES and candidate not in COURSE_NAME_STOPWORDS:
                course = candidate
    if not course:
        return {
            "kind": "clarify",
            "reply": "要查哪门课的考试成绩？例如：《数据结构演示课》的考试成绩统计。",
            "confidence": 1.0,
            "reason": "考试成绩统计：缺课程名",
        }
    # 如果话里点到了具体考试标题（例如「期中考试」），带上 examTitle 让解析更准
    # 如果话里点到了具体考试标题（例如「期中考试」），带上 examTitle 让解析更准
    exam_title = None
    marks = [m.group(1).strip() for p in NAME_PATTERNS[:4] for m in [p.search(text)] if m]
    for mark in marks:
        if mark != course and not any(stop in mark for stop in ("课程", "课")):
            exam_title = mark
            break
    if not exam_title:
        # 「…的期中考试」这种没有书名号的口语
        bare = re.search(r"的\s*(期中|期末|单元|月|期|阶段|摸底|模拟|随堂)?\s*考试", text)
        if bare:
            candidate = bare.group(0).lstrip("的")
            if candidate not in ("考试", "一场考试", "这次考试"):
                exam_title = candidate
    args: dict[str, Any] = {"courseName": course}
    if exam_title:
        args["examTitle"] = exam_title
    return {
        "kind": "action",
        "agent": "course-builder",
        "tool": "exam.results",
        "args": args,
        "confidence": 0.88,
        "reason": f"考试成绩统计：{course} 的考试结果（只读）",
    }

def _course_name_or_none(text: str) -> str | None:
    course = extract_course_name(text)
    if not course or course in NOT_COURSE_NAMES or course in COURSE_NAME_STOPWORDS:
        return None
    if any(word in course for word in ("发布", "新建", "创建", "删除", "查询", "看看")):
        return None
    return course


# 题库域名下「题库」后面跟的是题目，不是课程；「在《X》的题库里」要把 X 认成课程。
def _question_course_name(text: str) -> str | None:
    course = _course_name_or_none(text)
    if course:
        return course
    m = re.search(r"在\s*([\u4e00-\u9fff\w]{1,30}?)\s*(?:课程|课)?\s*(?:的)?\s*题库", text)
    if m:
        candidate = _clean_course_name(m.group(1))
        if candidate and candidate not in NOT_COURSE_NAMES and candidate not in COURSE_NAME_STOPWORDS:
            return candidate
    m = re.search(r"题库\s*[:：]?\s*《([^》]{1,30})》", text)
    if m:
        return m.group(1).strip()
    return None


def extract_quiz_request(text: str) -> dict[str, Any] | None:
    """章节测验：后端只能按「课程 + 小节」查，缺哪个就问哪个，绝不编 sectionId。"""
    if not any(word in text for word in QUIZ_WORDS):
        return None
    if any(word in text for word in QUIZ_WRITE_WORDS + QUIZ_OTHER_DOMAINS) or QUIZ_WRITE_PATTERN.search(text):
        return None
    course = _course_name_or_none(text)
    if course:
        reply = (
            f"《{course}》的章节测验是按小节查的：告诉我是哪一小节"
            "（或者先看章节/小节列表），我再把该小节的测验列出来。"
        )
    else:
        reply = (
            "章节测验要按「课程 + 小节」查。要查哪门课的哪个小节？"
            "例如：先看看《数据结构演示课》的章节，再查对应小节的测验。"
        )
    return {"kind": "clarify", "reply": reply, "confidence": 1.0, "reason": "章节测验：需要 courseId + sectionId"}


def extract_exam_request(text: str) -> dict[str, Any] | None:
    """考试只读意图：有课程名 → exam.list；没课程名 → 反问，不编 courseId。"""
    quiz = extract_quiz_request(text)
    if quiz:
        return quiz
    if "考试" not in text:
        return None
    if any(word in text for word in EXAM_WRITE_WORDS + EXAM_OTHER_DOMAINS) or EXAM_WRITE_PATTERN.search(text):
        return None
    # 考试成绩统计走独立分支（exam.results），不能被 EXAM_OTHER_DOMAINS 挡掉
    if any(word in text for word in EXAM_RESULTS_WORDS):
        return extract_exam_results_request(text)
    course = _course_name_or_none(text)
    if not course:
        match = re.search(r"在\s*([\u4e00-\u9fff\w]{1,30}?)\s*(?:课程|课)\s*(?:下|下面|里|中)", text)
        if match:
            candidate = _clean_course_name(match.group(1))
            if candidate and candidate not in NOT_COURSE_NAMES and candidate not in COURSE_NAME_STOPWORDS:
                course = candidate
    if not course:
        return {
            "kind": "clarify",
            "reply": "要查哪门课的考试？例如：《数据结构演示课》有哪些考试。",
            "confidence": 1.0,
            "reason": "考试域：缺课程名",
        }
    return {
        "kind": "action",
        "agent": "course-builder",
        "tool": "exam.list",
        "args": {"courseName": course},
        "confidence": 0.87,
        "reason": f"考试域：{course} 的考试安排（只读）",
    }


# ---------------------------------------------------------------------------
# 题库题目级写操作（question.create / update / delete，/api/learning-resources/questions）
# ---------------------------------------------------------------------------
# 只在**明确说「题库 + 加题 / 改题 / 删题」**时接；裸的「题库」只读意图交给第二段。
# 后端三个端点全部 hasRole('TEACHER')：新增（courseId 必须是我负责的课程）、
# 编辑 / 删除（只能动自己建的题，删除是软删 status=DELETED）。
# 审核 / 归档 / 解析入库文档是 ADMIN 或 multipart，不接，明确告诉用户。
QUESTION_WRITE_CREATE_WORDS = ("加题", "加一道题", "加道题", "加一道", "加一题", "新增题", "添加题", "添一道题", "入库", "录一道题", "录一题", "录题", "补一道题", "补一题", "新题", "一道新")
QUESTION_WRITE_UPDATE_WORDS = ("改题", "改一道题", "改道题", "修改题", "编辑题", "调整题")
QUESTION_WRITE_DELETE_WORDS = ("删题", "删一道题", "删道题", "删掉题", "删除题", "去掉题", "移除题")


def extract_question_read_request(text: str) -> dict[str, Any] | None:
    """题库只读：有哪些题 / 题目列表 / 查题库 → question.list（R0）。"""
    if "题库" not in text:
        return None
    if any(w in text for w in ("加题", "改题", "删题", "加一道", "改一道", "删一道", "新增题", "编辑题", "删除题", "发布", "审核", "归档")):
        return None
    if not any(w in text for w in ("哪些", "列表", "查", "看看", "多少", "详情", "有没有", "几道")):
        return None
    course = _question_course_name(text)
    if not course:
        return {
            "kind": "clarify",
            "reply": "要查哪门课的题库？把课程名放在书名号里。例如：《数据结构演示课》题库里有哪些题。",
            "confidence": 1.0,
            "reason": "题库只读：缺课程名",
        }
    return {
        "kind": "action",
        "agent": "course-builder",
        "tool": "question.list",
        "args": {"courseName": course},
        "confidence": 0.85,
        "reason": f"题库只读：《{course}》的题目列表",
    }


QUESTION_TYPE_WORDS = (
    (("多选", "多项选择"), "MULTIPLE_CHOICE"),
    (("单选", "单项选择", "选择题"), "SINGLE_CHOICE"),
    (("判断", "对错"), "JUDGMENT"),
    (("填空",), "FILL"),
    (("简答", "问答", "论述", "主观题"), "TEXT"),
)


def _question_fields(text: str) -> dict[str, Any]:
    """从一句话里抽题目字段：题目名 / 题干 / 参考答案 / 难度 / 题型。

    只放「明确说了」的字段，取不到的留给执行前 missing_required 反问（不猜、不瞎填）。
    更新时这些字段会覆盖旧值，没说的字段由 main_agent 用旧题目预填。
    """
    fields: dict[str, Any] = {}
    rest = text
    # 先摘「参考答案」，否则它会被冒号 / 「改成」规则当成题干
    m = re.search(r"参考答案\s*(?:是|为|：|:)\s*([^。；;]{1,200})", rest)
    if m:
        fields["referenceAnswer"] = m.group(1).strip().rstrip("，,")
        rest = rest[: m.start()] + " " + rest[m.end():]

    m = re.search(r"题干\s*(?:是|为|：|:)\s*([^。；;]{1,200})", rest)
    if m:
        fields["stem"] = m.group(1).strip().rstrip("，,")
    else:
        # 「把第 2 题改成 X」→ X 是新题干
        m = re.search(r"(?:改成|改为|换成)\s*《?([^》，。；;《》]{1,200})》?", rest)
        if m:
            fields["stem"] = m.group(1).strip().rstrip("，,")
        else:
            m = re.search(r"[：:]\s*([^。；;]{1,200})", rest)
            if m:
                fields["stem"] = m.group(1).strip().rstrip("，,")

    m = re.search(r"(?:题目名|题目|标题)\s*(?:叫|是|为|：|:)\s*《?([^》，。；;《》]{1,60})》?", rest)
    if m:
        fields["title"] = m.group(1).strip()
    elif fields.get("stem"):
        fields["title"] = fields["stem"][:60]

    m = re.search(r"难度\s*(?:是|为|：|:)?\s*([1-5])", text)
    if m:
        fields["difficulty"] = int(m.group(1))

    for words, qtype in QUESTION_TYPE_WORDS:
        if any(w in text for w in words):
            fields["questionType"] = qtype
            break
    return fields


def extract_question_write_request(text: str) -> dict[str, Any] | None:
    """题库题目级写操作：必须同时出现「题库」和写动词；审核 / 归档走管理员规则。

    课程名解析交给 _question_course_name：「在《X》的题库里」里 X 是课程名
    （extract_course_name 会被「题库」这类领域名词尾巴剥掉，这里补上）。
    题库文档导入走 extract_question_document_request，排在本规则前面。
    """
    if "题库" not in text:
        return None
    # 审核 / 归档走 extract_question_admin_request（ADMIN）；这里只兜住说漏了的说法。
    # 「发布一道新题」是加题，不是审核，不能拦成权限说明。
    if any(word in text for word in ("审核", "审一下", "过审", "驳回", "发布", "归档")) and not any(
        word in text for word in QUESTION_ADMIN_CREATE_WORDS
    ):
        return {
            "kind": "clarify",
            "reply": (
                "题目的审核 / 归档是管理员（ADMIN）权限：管理员说「审核通过《课程》题库第 2 题」"
                "或「归档《课程》题库第 2 题」就能做；教师端能新增、编辑、删除自己建的题"
                "（说「题库加题 / 题库改题 / 题库删题」）。"
            ),
            "confidence": 1.0,
            "reason": "题库写操作：审核 / 归档需要管理员权限，且要说清课程与题目",
        }

    is_create = any(word in text for word in QUESTION_WRITE_CREATE_WORDS)
    is_update = any(word in text for word in QUESTION_WRITE_UPDATE_WORDS)
    is_delete = any(word in text for word in QUESTION_WRITE_DELETE_WORDS) or (
        any(word in text for word in ("删", "删除", "去掉", "移除")) and not is_create
    )
    if not is_delete and "改" in text and "题" in text and not is_create:
        is_update = True
    if not (is_create or is_update or is_delete):
        return None

    course = _question_course_name(text)
    tool = "question.delete" if is_delete else ("question.update" if is_update else "question.create")
    if not course:
        reply = "要操作哪门课的题库？把课程名放在书名号里。例如：在《数据结构演示课》的题库里加一道题。"
        return {"kind": "clarify", "reply": reply, "confidence": 1.0, "reason": "题库写操作：缺课程名"}

    args: dict[str, Any] = {"courseName": course}
    reason = f"题库域写操作：《{course}》的{tool.split('.')[1]}"
    if tool in ("question.delete", "question.update"):
        m = re.search(r"第\s*(\d{1,4})\s*(?:道|个|题)", text)
        if m:
            args["questionNumber"] = int(m.group(1))
            reason += f"（第 {args['questionNumber']} 题）"
        else:
            # 没有序号：把书名号里的题目名当目标（课程名已经单独取过，排除掉）
            marks = [mm.group(1).strip() for mm in re.finditer(r"《([^》]{1,60})》", text)]
            title = next((x for x in marks if x and x != course), "")
            args["questionTitle"] = title  # 空占位：执行前解析不到就拦下不猜
        if tool == "question.update":
            # 更新：只覆盖用户明说的字段，其余由 main_agent 用旧题目预填（PUT 是全量覆盖）
            args.update(_question_fields(text))
    else:
        # 创建 / 更新都用同一套字段解析：说的字段覆盖，没说的留给执行前预填或反问。
        args.update(_question_fields(text))
    return {
        "kind": "action",
        "agent": "course-builder",
        "tool": tool,
        "args": args,
        "confidence": 0.85,
        "reason": reason,
    }


# ---------------------------------------------------------------------------
# 题库题目审核 / 归档（question.review / question.archive，ADMIN / SUPER_ADMIN）
# ---------------------------------------------------------------------------
# 后端：POST /api/learning-resources/questions/{id}/review（action=APPROVE → PUBLISHED，
# 其余 → REJECTED，驳回必须带 remark）与 /archive（status=ARCHIVED）。
# 两个端点都是 hasAnyRole('ADMIN','SUPER_ADMIN')：路由不做角色判断（和论坛 / 公告一致），
# 由 main_agent._prepare_action 对教师 / 学生提前说清权限，管理员直接进确认卡。
QUESTION_ADMIN_REVIEW_WORDS = ("审核", "审一下", "过审", "驳回", "拒绝", "发布")
QUESTION_ADMIN_ARCHIVE_WORDS = ("归档",)
# 这些词说明在说别的域（课件 / 考试 / 作业…），不要被「审核」「归档」抢走。
QUESTION_ADMIN_OTHER_DOMAINS = (
    "课件", "考试", "测验", "作业", "教研", "活动", "公告", "论坛", "课程资源", "通知", "课程归档",
)
# 「发布一道新题 / 新增题目」是加题，不是审核通过。
QUESTION_ADMIN_CREATE_WORDS = ("加题", "加一道", "新增", "添加", "录入", "导入", "录题", "新题", "一道新")


def _question_admin_marker(text: str) -> bool:
    """是否在说「题目」这个对象（题库 / 题目 / 试题，或「审核题」「题归档」这类紧邻说法）。"""
    if any(word in text for word in ("题库", "题目", "试题")):
        return True
    if re.search(r"(?:审核|审一下|过审|驳回|发布|归档)[^，。；;]{0,6}题", text):
        return True
    return re.search(r"题[^，。；;]{0,6}(?:审核|归档|发布|驳回)", text) is not None


def extract_question_admin_request(text: str) -> dict[str, Any] | None:
    """题库题目审核 / 归档：课程 + 题目（第 N 题 / 书名号题名）都齐了才发动作。

    缺课程 / 缺题目都反问，不猜 id；权限不在这里判断（教师由执行前拦下并说明）。
    """
    if not _question_admin_marker(text):
        return None
    if any(word in text for word in QUESTION_ADMIN_OTHER_DOMAINS):
        return None

    head = _instruction_head(text)
    is_archive = any(word in head for word in QUESTION_ADMIN_ARCHIVE_WORDS)
    is_review = any(word in head for word in QUESTION_ADMIN_REVIEW_WORDS)
    if not (is_archive or is_review):
        return None
    # 归档优先：同时出现「归档」时按归档处理（审核通过只是恢复手段）
    if is_archive:
        is_review = False
    # 加题 / 导入题不是审核；但「审核通过新题」这种明确说审核的仍按审核走
    if (
        is_review
        and any(word in text for word in QUESTION_ADMIN_CREATE_WORDS)
        and not any(word in text for word in ("审核", "过审", "驳回", "拒绝"))
    ):
        return None

    tool = "question.archive" if is_archive else "question.review"
    verb = "归档" if is_archive else "审核"

    # 「题目《X》」里的 X 是题名，不是课程名；没有「题库」时别把它当课程。
    title_hint = ""
    hint = re.search(r"(?:题目|试题)\s*《([^》]{1,60})》", text)
    if hint:
        title_hint = hint.group(1).strip()
    course = _question_course_name(text)
    if title_hint and "题库" not in text and course == title_hint:
        course = None
    if not course:
        return {
            "kind": "clarify",
            "reply": (
                f"要{verb}哪门课题库里的题？把课程名放在书名号里。"
                "例如：审核通过《数据结构演示课》题库里的第 2 题。"
            ),
            "confidence": 1.0,
            "reason": f"题库题目{verb}：缺课程名",
        }

    args: dict[str, Any] = {"courseName": course}
    number = re.search(r"第\s*(\d{1,4})\s*(?:道|个|题)", text)
    if number:
        args["questionNumber"] = int(number.group(1))
    else:
        marks = [m.group(1).strip() for m in re.finditer(r"《([^》]{1,60})》", text)]
        title = title_hint or next((item for item in marks if item and item != course), "")
        args["questionTitle"] = title  # 空占位：执行前解析不到就拦下，不猜

    # 先确认「哪道题」，再问「通过还是驳回」：两样都缺时先补齐更自然的那个。
    if not args.get("questionNumber") and not args.get("questionTitle"):
        example = (
            f"归档《{course}》题库第 2 题"
            if is_archive
            else f"审核通过《{course}》题库第 2 题"
        )
        return {
            "kind": "clarify",
            "reply": (
                f"要{verb}《{course}》题库里的哪道题？说「第 N 题」或题目名称。"
                f"例如：{example}。"
            ),
            "confidence": 1.0,
            "reason": f"题库题目{verb}：缺题目",
        }

    if tool == "question.review":
        rejected = any(word in text for word in ("不通过", "未通过", "驳回", "拒绝"))
        approved = any(word in text for word in ("通过", "过审", "同意", "发布"))
        if not rejected and not approved:
            return {
                "kind": "clarify",
                "reply": "这道题要审核通过还是驳回？例如：审核通过《数据结构演示课》题库第 2 题；驳回时加上原因。",
                "confidence": 1.0,
                "reason": "题库题目审核：缺通过 / 驳回",
            }
        args["action"] = "REJECT" if rejected else "APPROVE"
        remark = _forum_remark(text)
        if remark:
            args["remark"] = remark
        # 后端驳回必须带原因（remark），没有就先问清楚，别让确认卡执行后才 400。
        if args["action"] == "REJECT" and not args.get("remark"):
            return {
                "kind": "clarify",
                "reply": "驳回要写原因。例如：驳回《数据结构演示课》题库第 2 题，原因：题干不完整。",
                "confidence": 1.0,
                "reason": "题库题目审核：驳回缺原因",
            }

    return {
        "kind": "action",
        "agent": "admin-builder",
        "tool": tool,
        "args": args,
        "confidence": 0.88,
        "reason": f"题库题目{verb}：《{course}》（管理员）",
    }

CLASS_WORDS = ("班级", "教学班", "班", "学生", "名单")
CLASS_WRITE_WORDS = ("加", "建", "创建", "上传", "删", "改", "发布", "移除", "添加")
CLASS_OTHER_DOMAINS = ("作业", "通知", "考试", "测验", "成绩", "课件", "章节", "课程", "活动", "论坛", "教案", "评语", "资源")
NOT_CLASS_NAMES = frozenset(
    {"这", "那", "这个", "那个", "该", "本", "它", "所有", "全部", "每", "各", "哪个", "哪些", "多少", "我", "我的", "学生", "名单"}
)

# 「把名单导入教学班」「导入班级」里的「教学班 / 班级」是类指，不是具体班名。
PLACEHOLDER_CLASS_NAMES = frozenset({"教学", "教学班", "班", "班级"})

CLASS_NAME_PATTERNS = (
    re.compile(r"《([^》]{1,40})》"),
    re.compile(r"(?:在)?\s*([\u4e00-\u9fff\w·\- ]{2,32}?)\s*(?:教学班|班)\s*(?:的|上|里|中)"),
    re.compile(r"([\u4e00-\u9fff\w·\- ]{2,32}?)\s*的\s*(?:学生|名单|学生名单)"),
)


def _clean_class_name(raw: str) -> str:
    """班级名清洗：去掉提问前缀和指示词，但**不动"课""班"这类真实字**。"""
    name = raw.strip().strip("《》").strip()
    name = re.sub(r"^(?:看看|看一下|查一下|查查|列出|给我|请)\s*", "", name)
    name = re.sub(r"^(?:这个|那个|该|本|这些|那些)\s*", "", name)
    name = re.sub(r"\s*(?:这个|那个|这些|那些)$", "", name)
    name = re.sub(r"\s*(?:的|上|里|中)$", "", name)
    return name.strip(" ·-")


def extract_class_name(text: str) -> str | None:
    for pattern in CLASS_NAME_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        name = _clean_class_name(match.group(1))
        if name and name not in NOT_CLASS_NAMES and len(name) >= 2:
            return name
    return None


def extract_class_name_from_course(text: str) -> str | None:
    """「在《课程》下建一个《班名》」/「在《课程》的 1 班」：取**不是课程名**的那个书名号。

    课程名由 extract_course_name 解析；剩余书名号里像班名的（短、不跨域）才当班名。
    没有剩余书名号就取「的 N 班 / N 班」这种裸字。
    """
    course = extract_course_name(text)
    marks: list[str] = []
    for pattern in NAME_PATTERNS[:4]:
        for m in pattern.finditer(text):
            name = (m.group(1) or "").strip()
            if name:
                marks.append(name)
    for mark in marks:
        if course and mark == course:
            continue
        if mark in NOT_CLASS_NAMES:
            continue
        if len(mark) <= 20:
            return _clean_class_name(mark)
    if not course:
        m = re.search(r"(?:把(?:这份|这份花名册|这份名单|名单|花名册|学生名单)?\s*导入|导入)\s*([^《》\s]{2,32}?)\s*班", text)
        if m:
            name = _clean_class_name(m.group(1))
            if name and name not in PLACEHOLDER_CLASS_NAMES:
                return f"{name} 班"
        return None
    m = re.search(r"(?:《[^》]*》的|的)\s*(\d{1,3})\s*班", text.replace("那个", "的", 1))
    if m:
        return f"{course} {m.group(1)} 班"
    m = re.search(r"(?:《[^》]*》的|的)\s*([\u4e00-\u9fff\w·\- ]{1,20}?)\s*班", text)
    if m:
        return f"{course} {m.group(1).strip()} 班"
    m = re.search(r"(?:导入|这份花名册|这份名单|花名册|名单)\s*(?:到|入)?\s*([^《》的。？?！!\s]{2,32}?)\s*(?:教学班|班)", text)
    if m and "那个" not in text and "这个" not in text and "哪个" not in text:
        name = _clean_class_name(m.group(1))
        if name and name not in NOT_CLASS_NAMES and name not in PLACEHOLDER_CLASS_NAMES:
            return f"{course} {name} 班" if course else f"{name} 班"
    return None


# ---------------------------------------------------------------------------
# 教研活动写操作（activity.*）：创建 / 编辑 / 取消 / 归档。
# 后端 /api/teaching-activities：创建 / 编辑 / 取消 / 归档 是 hasAnyRole('TEACHER',
# 'ADMIN', 'SUPER_ADMIN')，教师够用，接；置顶 PUT /{id}/pinned 和活动审核
# PUT /{id}/review 是 ADMIN/SUPER_ADMIN，教师不够，**不接**（在文案里明说）。
# 只接「教研活动」语境：话里必须出现「教研活动 / 教学研讨 / 教研」+「活动」这类
# 明确词，避免把「班级活动 / 主题班会 / 活动策划」误抓成教研域（那些归 workbench 模板）。
# ---------------------------------------------------------------------------
ACTIVITY_DOMAIN_WORDS = ("教研活动", "教研", "教学研讨", "公开课", "磨课")
# 不把裸「开」算创建动词：活动标题里常有「公开课 / 开放日 / 开学」，
# 否则「看看《秋季公开课研讨》的详情」会被误判成建活动。
ACTIVITY_CREATE_WORDS = (
    "新建",
    "创建",
    "建",
    "开办",
    "举办",
    "开一个",
    "开个",
    "开一场",
    "开一次",
    "办一个",
    "办个",
)
ACTIVITY_UPDATE_WORDS = ("改", "修改", "改成", "改为", "调整", "编辑")
ACTIVITY_CANCEL_WORDS = ("取消",)
ACTIVITY_ARCHIVE_WORDS = ("归档",)
# 互动写动作（登录用户即可）：报名 / 退报名 / 签到 / 反馈 / 评论。
# 必须带「教研活动」语境，避免跟教学班 / 课程讨论抢。
ACTIVITY_JOIN_WORDS = ("报名", "参加", "参与", "join", "报名参与")
ACTIVITY_LEAVE_WORDS = ("取消报名", "退出", "不参加了", "退掉", "leave")
ACTIVITY_CHECKIN_WORDS = ("签到", "打卡", "checkin", "签退")
ACTIVITY_FEEDBACK_WORDS = ("反馈", "评价", "打分", "打分给", "评分", "rating", "feedback")
ACTIVITY_DISCUSS_WORDS = ("评论", "讨论", "发帖", "评论一下", "reply", "discuss")
ACTIVITY_DISCUSSION_LIST_WORDS = ("看看评论", "讨论区", "评论区", "楼层", "评论列表")
# 没接的写动作（教师权限不够 / 后端语义特殊），命中就明说「没接」，不假装能做。
ACTIVITY_PIN_WORDS = ("置顶", "取消置顶", "取消置顶")
ACTIVITY_REVIEW_WORDS = ("审核", "通过审核", "驳回", "审批")


def _activity_name(text: str, course: str | None) -> str | None:
    """从话里取活动标题：优先书名号里非课程的那个；否则「教研活动《X》」的 X。"""
    marks = [m.group(1).strip() for p in NAME_PATTERNS[:4] for m in [p.search(text)] if m]
    marks = [m for m in marks if m and m not in (course, None) and m not in NOT_COURSE_NAMES]
    if marks:
        return marks[0]
    m = re.search(r"(?:教研活动|教研|教学研讨)\s*《([^》]{1,40})》", text)
    if m:
        return m.group(1).strip()
    return None


ACTIVITY_TYPE_WORDS = (
    (("集体备课",), "LESSON_PREP"),
    (("听评课", "听课", "评课"), "LESSON_OBSERVATION"),
    (("公开课",), "OPEN_LESSON"),
    (("研讨会", "研讨", "教研会"), "SEMINAR"),
    (("讲座",), "LECTURE"),
    (("培训",), "TRAINING"),
    (("经验分享", "分享会"), "EXPERIENCE_SHARE"),
)

_WEEKDAY = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}


def _hour24(hour: int, period: str | None) -> int:
    if period in ("下午", "晚上", "傍晚") and hour < 12:
        return hour + 12
    if period == "中午" and hour < 11:
        return hour + 12
    return hour


def _parse_activity_time(text: str) -> str | None:
    """把「2026-12-10 15:00 / 12月10日下午3点 / 明天下午3点 / 下周三上午9:30」解析成 ISO。

    解析不出来就返回 None，交给缺字段反问，不猜时间。
    """
    now = datetime.now()

    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T](\d{1,2}):(\d{2}))?", text)
    if m:
        year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
        hour, minute = (int(m.group(4)), int(m.group(5))) if m.group(4) else (9, 0)
        try:
            return datetime(year, month, day, hour, minute).strftime("%Y-%m-%dT%H:%M:%S")
        except ValueError:
            return None

    m = re.search(r"(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]\s*(?:(上午|下午|晚上|中午)\s*)?(\d{1,2})\s*[:点]\s*(\d{1,2})?", text)
    if m:
        month, day = int(m.group(1)), int(m.group(2))
        period = m.group(3)
        hour = _hour24(int(m.group(4)), period)
        minute = int(m.group(5) or 0)
        year = now.year
        try:
            dt = datetime(year, month, day, hour, minute)
        except ValueError:
            return None
        if dt < now:  # 说「1 月 5 日」而今年已过 → 明年
            try:
                dt = datetime(year + 1, month, day, hour, minute)
            except ValueError:
                return None
        return dt.strftime("%Y-%m-%dT%H:%M:%S")

    m = re.search(r"(今天|明天|后天|大后天)\s*(?:(上午|下午|晚上|中午)\s*)?(\d{1,2})\s*[:点]\s*(\d{1,2})?", text)
    if m:
        offset = {"今天": 0, "明天": 1, "后天": 2, "大后天": 3}[m.group(1)]
        hour = _hour24(int(m.group(3)), m.group(2))
        minute = int(m.group(4) or 0)
        dt = (now + timedelta(days=offset)).replace(hour=hour, minute=minute, second=0, microsecond=0)
        return dt.strftime("%Y-%m-%dT%H:%M:%S")

    m = re.search(r"下周([一二三四五六日天])\s*(?:(上午|下午|晚上|中午)\s*)?(\d{1,2})\s*[:点]\s*(\d{1,2})?", text)
    if m:
        target = _WEEKDAY[m.group(1)]
        days_ahead = (target - now.weekday()) % 7 + 7  # 下周的这一天
        hour = _hour24(int(m.group(3)), m.group(2))
        minute = int(m.group(4) or 0)
        dt = (now + timedelta(days=days_ahead)).replace(hour=hour, minute=minute, second=0, microsecond=0)
        return dt.strftime("%Y-%m-%dT%H:%M:%S")
    return None


_ACTIVITY_FIELD_MARK = r"(?:时间|地点|类型|时长|人数|内容|简介|主题|描述|说明|截止)"


def _cut_at_next_field(value: str) -> str:
    """「一起研讨，时间 明天下午3点」→ 只留「一起研讨」，别把后面字段吞进内容。"""
    return re.split(r"[，,]\s*" + _ACTIVITY_FIELD_MARK, value, maxsplit=1)[0].strip().rstrip("，,")


def _activity_create_fields(text: str) -> dict[str, Any]:
    """从一句话里抽活动字段：内容 / 类型 / 时间 / 地点 / 时长 / 人数上限。取不到就不放。"""
    fields: dict[str, Any] = {}
    m = re.search(r"(?:内容|简介|主题|说明)\s*(?:是|为|：|:)\s*([^。；;]{1,500})", text)
    if m:
        fields["content"] = _cut_at_next_field(m.group(1))
    # 明说「类型」时只看「类型」后面的词，避免标题里的「公开课」压过「类型改成研讨会」
    type_text = text.split("类型", 1)[1] if "类型" in text else text
    for words, code in ACTIVITY_TYPE_WORDS:
        if any(w in type_text for w in words):
            fields["type"] = code
            break
    activity_time = _parse_activity_time(text)
    if activity_time:
        fields["activityTime"] = activity_time
    m = re.search(r"地点\s*(?:是|为|改成|改为|换成|：|:)?\s*([^，。；;]{1,40})", text)
    if m:
        fields["location"] = _cut_at_next_field(m.group(1))
    m = re.search(r"(?:时长|持续)\s*(?:是|为|：|:)?\s*(\d{2,4})\s*分钟", text)
    if m:
        fields["duration"] = int(m.group(1))
    m = re.search(r"(?:人数上限|最多|限)\s*(?:是|为|：|:)?\s*(\d{1,4})\s*人", text)
    if m:
        fields["maxParticipants"] = int(m.group(1))
    return fields


def extract_activity_write_request(text: str) -> dict[str, Any] | None:
    """教研活动写操作：创建 / 编辑 / 取消 / 归档（TEACHER 够用）。

    置顶 / 审核是 ADMIN only，走 admin-builder（已接）；命中就返回 action 让权限层裁决。
    必须在 extract_class_write_request（教学班域）之前判断，否则「教研活动」里的
    「班」/「活动」字面会被教学班或课程域规则抢走。
    """
    has_domain = any(w in text for w in ACTIVITY_DOMAIN_WORDS)
    # 「报名《X》」「签到《X》」等互动词 + 书名号 本身就足够定位到活动域，
    # 不必强制出现「教研活动 / 教研」等域词。
    has_interact_signal = any(w in text for w in ACTIVITY_JOIN_WORDS + ACTIVITY_LEAVE_WORDS + ACTIVITY_CHECKIN_WORDS + ACTIVITY_FEEDBACK_WORDS + ACTIVITY_DISCUSS_WORDS) and bool(NAME_PATTERNS[0].search(text))
    # 判定动作词时去掉书名号：标题本身可能含「审核 / 置顶」（如「临时验证活动审核-…」），
    # 整句扫描会把「置顶《…审核…》」误判成审核。
    action_text = re.sub(r"《[^》]*》", "", text)
    has_admin_signal = any(w in action_text for w in ACTIVITY_REVIEW_WORDS + ACTIVITY_PIN_WORDS) and bool(NAME_PATTERNS[0].search(text))
    # 只读信号：「活动」+ 详情 / 签到统计 / 报名情况。不要求「教研」，
    # 否则「看看这个活动的详情」会掉到课程详情，拿「这个活动」当课程名。
    has_activity_read_signal = "活动" in text and any(
        w in text
        for w in (
            "详情",
            "介绍",
            "怎么样",
            "签到统计",
            "签到情况",
            "签到名单",
            "签到人数",
            "签到记录",
            "签到率",
            "谁签到",
            "报名情况",
            "报名人数",
            "报名名单",
            "谁报名",
            "参与人数",
            "参与情况",
            "报名详情",
        )
    )
    if not has_domain and not has_interact_signal and not has_activity_read_signal and not has_admin_signal:
        return None
    if not has_domain and "活动" not in text and "教研" not in text and "研讨" not in text:
        if not has_interact_signal and not has_admin_signal:
            return None
    # 「教研任务 / 教研成果」是另一个域，别被「教研」两个字抢走
    if "教研任务" in text or "教研成果" in text:
        return None

    course = extract_course_name(text)
    name = _activity_name(text, course)
    if course and name and course == name:
        course = None
    if name is None and course:
        # 书名号里只有一个名字且被 extract_course_name 抓走时，
        # 在「报名/签到/反馈/讨论」语境下它实际是活动标题而非课程名。
        # 但「这个活动 / 这场活动 / 本次活动」是代词，不是标题，别当活动名去查。
        if not re.fullmatch(r"(?:这个|那个|这场|那场|本次|该|本|这|那)?活动", course):
            name = course
            course = None

    # 管理员可按标题或数字 id 指定活动（ADMIN 的 school_id=NULL 时 activity.list 为空，
    # 只有 id 也能审；后端仍会做学校范围裁决）
    activity_id = None
    if not name:
        id_match = re.search(r"(?:教研)?活动\s*(?:id|ID|编号)?\s*[:：#]?\s*(\d{1,10})", action_text)
        if id_match:
            activity_id = int(id_match.group(1))

    # 管理员写动作（ADMIN only）：审核 / 置顶。返回 action 让 admin-builder 权限层裁决，
    # 教师会得到诚实的权限错误，不在路由里复制角色判断。
    if any(w in action_text for w in ACTIVITY_REVIEW_WORDS):
        rejected = any(w in action_text for w in ("驳回", "不通过", "未通过", "拒绝"))
        approved = any(w in action_text for w in ("通过", "过审", "同意"))
        if not rejected and not approved:
            return {
                "kind": "clarify",
                "reply": "这个活动要审核通过还是驳回？驳回请带原因，例如：驳回教研活动《X》，原因：材料不全。",
                "confidence": 1.0,
                "reason": "教研活动审核：缺通过 / 驳回",
            }
        if not name and activity_id is None:
            return {
                "kind": "clarify",
                "reply": "要审核哪个教研活动？把活动标题放在书名号里，例如：审核通过教研活动《秋季公开课研讨》。",
                "confidence": 1.0,
                "reason": "教研活动审核：缺标题",
            }
        args: dict[str, Any] = (
            {"id": activity_id} if activity_id is not None else {"activityTitle": name}
        )
        args["action"] = "reject" if rejected else "approve"
        reason = _forum_remark(text)
        if rejected:
            if not reason:
                return {
                    "kind": "clarify",
                    "reply": "驳回活动必须写原因。例如：驳回教研活动《X》，原因：材料不全。",
                    "confidence": 1.0,
                    "reason": "教研活动审核：驳回缺原因",
                }
            args["rejectReason"] = reason
        return {
            "kind": "action",
            "agent": "admin-builder",
            "tool": "activity.review",
            "args": args,
            "confidence": 0.9,
            "reason": f"教研活动审核：{'驳回' if rejected else '通过'}（管理员）",
        }

    if any(w in action_text for w in ACTIVITY_PIN_WORDS):
        if not name and activity_id is None:
            return {
                "kind": "clarify",
                "reply": "要置顶哪个教研活动？把活动标题放在书名号里，例如：置顶教研活动《秋季公开课研讨》。",
                "confidence": 1.0,
                "reason": "教研活动置顶：缺标题",
            }
        unpin = "取消" in action_text
        args = {"id": activity_id} if activity_id is not None else {"activityTitle": name}
        args["pinned"] = not unpin
        return {
            "kind": "action",
            "agent": "admin-builder",
            "tool": "activity.pin",
            "args": args,
            "confidence": 0.9,
            "reason": f"教研活动{'取消置顶' if unpin else '置顶'}（管理员）",
        }

    # 互动写动作（登录用户即可）：报名 / 退报名 / 签到 / 反馈 / 评论。
    # 必须命中域词 + 明确动词，避免跟教学班 / 课程讨论抢。
    # 放在 create/update 之前：「参加教研活动《X》」里「参加」不跟「开/改」冲突，
    # 但「报名 / 签到」是独立动作，先判更稳。
    has_join = any(w in text for w in ACTIVITY_JOIN_WORDS)
    has_leave = any(w in text for w in ACTIVITY_LEAVE_WORDS)
    has_checkin = any(w in text for w in ACTIVITY_CHECKIN_WORDS)
    has_feedback = any(w in text for w in ACTIVITY_FEEDBACK_WORDS)
    has_discuss = any(w in text for w in ACTIVITY_DISCUSS_WORDS)
    has_discussion_list = any(w in text for w in ACTIVITY_DISCUSSION_LIST_WORDS)
    # 写动词：发评论/写评论/回复 → 走 discuss（写），不读讨论列表
    has_write_discuss = any(w in text for w in ("发评论", "发条", "写评论", "回复", "评论一下"))

    if has_discussion_list and has_discuss and not has_write_discuss:
        if not name:
            return {
                "kind": "clarify",
                "reply": "想看哪个教研活动的讨论区？把活动标题放在书名号里。例如：看看教研活动《秋季公开课研讨》的评论列表。",
                "confidence": 1.0,
                "reason": "教研活动：看评论列表缺标题",
            }
        args = {"activityTitle": name}
        if course:
            args["courseName"] = course
        return {
            "kind": "action",
            "agent": "activity-builder",
            "tool": "activity.discussion_list",
            "args": args,
            "confidence": 0.86,
            "reason": f"教研活动：查看《{name}》讨论区评论（只读）",
        }

    # 只读：签到统计 / 报名情况 / 活动详情。必须排在「签到 / 报名」之前——
    # 「看看《X》的签到统计」不是替用户签到，「报名情况」也不是替用户报名。
    has_checkin_stats = any(
        w in text
        for w in ("签到统计", "签到情况", "签到名单", "签到人数", "签到记录", "签到率", "谁签到")
    )
    has_signup_info = any(
        w in text
        for w in ("报名情况", "报名人数", "报名名单", "谁报名", "参与人数", "参与情况", "报名详情")
    )
    has_detail = any(w in text for w in ("详情", "怎么样", "介绍", "活动信息")) or (
        "情况" in text and not has_checkin_stats and not has_signup_info
    )

    if has_checkin_stats:
        if not name:
            return {
                "kind": "clarify",
                "reply": "要看哪个教研活动的签到统计？把活动标题放在书名号里。例如：看看教研活动《秋季公开课研讨》的签到统计。",
                "confidence": 1.0,
                "reason": "教研活动：签到统计缺标题",
            }
        args = {"activityTitle": name}
        if course:
            args["courseName"] = course
        return {
            "kind": "action",
            "agent": "activity-builder",
            "tool": "activity.checkin_stats",
            "args": args,
            "confidence": 0.86,
            "reason": f"教研活动：查看《{name}》签到统计（只读）",
        }

    if has_signup_info:
        if not name:
            return {
                "kind": "clarify",
                "reply": "要看哪个教研活动的报名情况？把活动标题放在书名号里。例如：看看教研活动《秋季公开课研讨》的报名情况。",
                "confidence": 1.0,
                "reason": "教研活动：报名情况缺标题",
            }
        args = {"activityTitle": name}
        if course:
            args["courseName"] = course
        return {
            "kind": "action",
            "agent": "activity-builder",
            "tool": "activity.detail",
            "args": args,
            "confidence": 0.86,
            "reason": f"教研活动：查看《{name}》报名情况（只读）",
        }

    if has_detail and not any(
        w in text
        for w in (
            "报名",
            "签到",
            "反馈",
            "评价",
            "打分",
            "评分",
            "评论",
            "讨论",
            "创建",
            "新建",
            "建",
            "取消",
            "归档",
            "改",
            "编辑",
            "调整",
        )
    ):
        if not name:
            return {
                "kind": "clarify",
                "reply": "要看哪个教研活动的详情？把活动标题放在书名号里。例如：看看教研活动《秋季公开课研讨》的详情。",
                "confidence": 1.0,
                "reason": "教研活动：详情缺标题",
            }
        args = {"activityTitle": name}
        if course:
            args["courseName"] = course
        return {
            "kind": "action",
            "agent": "activity-builder",
            "tool": "activity.detail",
            "args": args,
            "confidence": 0.86,
            "reason": f"教研活动：查看《{name}》详情（只读）",
        }

    if has_discuss and name:
        args = {"activityTitle": name}
        if course:
            args["courseName"] = course
        # 提取评论内容：优先匹配冒号/分号后的内容
        content = ""
        if "：" in text:
            content = text.split("：", 1)[1].strip()
        elif ":" in text:
            content = text.split(":", 1)[1].strip()
        if not content:
            # 没有明确内容时反问
            return {
                "kind": "clarify",
                "reply": f"想在教研活动《{name}》的讨论区发什么评论？把评论内容告诉我。",
                "confidence": 1.0,
                "reason": "教研活动：讨论区发帖缺评论内容",
            }
        args["content"] = content
        return {
            "kind": "action",
            "agent": "activity-builder",
            "tool": "activity.discuss",
            "args": args,
            "confidence": 0.82,
            "reason": f"教研活动：在《{name}》讨论区发帖（R2 二次确认）",
        }

    if has_checkin and not has_feedback:
        if not name:
            return {
                "kind": "clarify",
                "reply": "要给哪个教研活动签到？把活动标题放在书名号里。例如：给教研活动《秋季公开课研讨》签到。",
                "confidence": 1.0,
                "reason": "教研活动：签到缺标题",
            }
        args = {"activityTitle": name}
        if course:
            args["courseName"] = course
        return {
            "kind": "action",
            "agent": "activity-builder",
            "tool": "activity.checkin",
            "args": args,
            "confidence": 0.88,
            "reason": f"教研活动：《{name}》签到",
        }

    if has_feedback:
        if not name:
            return {
                "kind": "clarify",
                "reply": "要给哪个教研活动反馈？把活动标题放在书名号里。例如：给教研活动《秋季公开课研讨》打反馈，说这次课讲得不错。",
                "confidence": 1.0,
                "reason": "教研活动：反馈缺标题",
            }
        args = {"activityTitle": name}
        if course:
            args["courseName"] = course
        # 提取反馈内容：优先匹配冒号/分号后的内容
        content = ""
        if "：" in text:
            content = text.split("：", 1)[1].strip()
        elif ":" in text:
            content = text.split(":", 1)[1].strip()
        if not content:
            # 没有明确内容时反问
            return {
                "kind": "clarify",
                "reply": f"给教研活动《{name}》提反馈前，请告诉我具体反馈内容（比如哪里好、哪里可以改进）。",
                "confidence": 1.0,
                "reason": "教研活动：反馈缺内容",
            }
        args["content"] = content
        m = re.search(r"(?:打|给|评分)\s*(\d)\s*分", text)
        if not m:
            return {
                "kind": "clarify",
                "reply": f"给教研活动《{name}》写反馈还需要评分：请说「打 N 分」（N 为 1-5）。",
                "confidence": 1.0,
                "reason": "教研活动：反馈缺评分",
            }
        rating = int(m.group(1))
        if rating < 1 or rating > 5:
            return {
                "kind": "clarify",
                "reply": "评分需要 1 到 5 分，请重新说。",
                "confidence": 1.0,
                "reason": "教研活动：评分越界",
            }
        args["rating"] = rating
        return {
            "kind": "action",
            "agent": "activity-builder",
            "tool": "activity.feedback",
            "args": args,
            "confidence": 0.82,
            "reason": f"教研活动：《{name}》反馈（rating={rating}）",
        }

    if has_leave:
        if not name:
            return {
                "kind": "clarify",
                "reply": "要退出哪个已报名的教研活动？把活动标题放在书名号里。例如：退出教研活动《秋季公开课研讨》。",
                "confidence": 1.0,
                "reason": "教研活动：退报名缺标题",
            }
        args = {"activityTitle": name}
        if course:
            args["courseName"] = course
        return {
            "kind": "action",
            "agent": "activity-builder",
            "tool": "activity.leave",
            "args": args,
            "confidence": 0.86,
            "reason": f"教研活动：退出《{name}》",
        }

    if has_join:
        if not name:
            return {
                "kind": "clarify",
                "reply": "要报名哪个教研活动？把活动标题放在书名号里。例如：报名教研活动《秋季公开课研讨》。",
                "confidence": 1.0,
                "reason": "教研活动：报名缺标题",
            }
        args = {"activityTitle": name}
        if course:
            args["courseName"] = course
        return {
            "kind": "action",
            "agent": "activity-builder",
            "tool": "activity.join",
            "args": args,
            "confidence": 0.86,
            "reason": f"教研活动：报名《{name}》",
        }

    # 动词优先级：取消 / 归档 / 编辑 都要排在「创建」之前——
    # 因为「取消 / 改成 / 归档」这些词里含「开」「改」，若先判 create 会误抓。
    has_cancel = any(w in text for w in ACTIVITY_CANCEL_WORDS)
    has_archive = any(w in text for w in ACTIVITY_ARCHIVE_WORDS)
    has_update = any(w in text for w in ACTIVITY_UPDATE_WORDS)
    has_create = any(w in text for w in ACTIVITY_CREATE_WORDS)

    if has_cancel:
        if not name:
            return {
                "kind": "clarify",
                "reply": "要取消哪个教研活动？把活动标题放在书名号里。例如：取消教研活动《秋季公开课研讨》。",
                "confidence": 1.0,
                "reason": "取消教研活动：缺标题",
            }
        args: dict[str, Any] = {"activityTitle": name}
        if course:
            args["courseName"] = course
        return {
            "kind": "action",
            "agent": "activity-builder",
            "tool": "activity.cancel",
            "args": args,
            "confidence": 0.85,
            "reason": f"教研活动：取消《{name}》（R3 两次确认 + 输入标题）",
        }

    if has_archive:
        if not name:
            return {
                "kind": "clarify",
                "reply": "要归档哪个教研活动？把活动标题放在书名号里。例如：归档教研活动《秋季公开课研讨》。",
                "confidence": 1.0,
                "reason": "归档教研活动：缺标题",
            }
        args = {"activityTitle": name}
        if course:
            args["courseName"] = course
        return {
            "kind": "action",
            "agent": "activity-builder",
            "tool": "activity.archive",
            "args": args,
            "confidence": 0.85,
            "reason": f"教研活动：归档《{name}》",
        }

    if has_update:
        if not name:
            return {
                "kind": "clarify",
                "reply": "要改哪个教研活动的什么？把活动标题放在书名号里。例如：把教研活动《秋季公开课研讨》的地点改成 3 号楼 201。",
                "confidence": 1.0,
                "reason": "编辑教研活动：缺标题",
            }
        args = {"activityTitle": name}
        if course:
            args["courseName"] = course
        # 部分更新：只解析明确说了的字段（地点 / 时间 / 内容 / 时长 / 人数），其余不动。
        # 类型只在明说「类型」时才改，避免「《公开课研讨》改地点」把 type 一起覆盖。
        fields = _activity_create_fields(text)
        if "类型" not in text:
            fields.pop("type", None)
        args.update(fields)
        return {
            "kind": "action",
            "agent": "activity-builder",
            "tool": "activity.update",
            "args": args,
            "confidence": 0.8,
            "reason": f"教研活动：编辑《{name}》",
        }

    if has_create:
        if not name:
            return {
                "kind": "clarify",
                "reply": "要建的教研活动叫什么名字？把活动标题放在书名号里。例如：创建教研活动《秋季公开课研讨》。",
                "confidence": 1.0,
                "reason": "创建教研活动：缺标题",
            }
        args = {"activityTitle": name}
        if course:
            args["courseName"] = course
        args.update(_activity_create_fields(text))
        return {
            "kind": "action",
            "agent": "activity-builder",
            "tool": "activity.create",
            "args": args,
            "confidence": 0.86,
            "reason": f"教研活动：创建《{name}》",
        }

    # 只读：「有哪些教研活动 / 查活动列表」→ activity.list（R0）。
    # 不放「我」：「教研组活动安排」这类话含「组」但不含「教研」，但「我」太宽会抢走
    # 工作台模板（workbench.activity）语境；只接明确的列表 / 查询动词。
    if any(w in text for w in ("哪些", "列表", "查", "看看", "多少", "详情")):
        args = {}
        if course:
            args["courseName"] = course
        return {
            "kind": "action",
            "agent": "activity-builder",
            "tool": "activity.list",
            "args": args,
            "confidence": 0.85,
            "reason": "教研活动：查看活动列表（只读）",
        }
    return None


# ---------------------------------------------------------------------------
# 课程归档 / 恢复：必须显式说「课程」，避免和章节 / 测验 / 活动 / 教学班 / 教研任务
# / 题库题目的「归档」互相抢。归档与恢复都改可见性，不是删除。
# ---------------------------------------------------------------------------
COURSE_ARCHIVE_MARK = "课程"
COURSE_ARCHIVE_VERBS = (("恢复", "restore"), ("归档", "archive"))
COURSE_ARCHIVE_EXCLUDE = (
    "章节",
    "测验",
    "考试",
    "作业",
    "活动",
    "教研",
    "任务",
    "题目",
    "题库",
    "课件",
    "教学班",
    "班级",
    "资源",
    "公告",
    "通知",
    "帖子",
    "学生",
)


COURSE_MANAGE_MARKS = (
    "我管理的课程",
    "我负责的课程",
    "管理的课程",
    "已归档的课程",
    "归档的课程",
)

# 这些词出现时是在问别的领域，交给对应规则（作业 / 考试 / 名单 …）
COURSE_MANAGE_OTHER_DOMAINS = (
    "作业",
    "考试",
    "测验",
    "学生",
    "名单",
    "章节",
    "小节",
    "课件",
    "题库",
    "题目",
    "教学班",
    "班级",
    "活动",
    "教研",
    "资源",
    "公告",
    "通知",
    "帖子",
)


def extract_course_manage_request(text: str) -> dict[str, Any] | None:
    """查看我管理的课程（含已归档）。"""
    query_marks = ("查看", "看看", "查一下", "查查", "哪些", "列表", "我归档的")
    wants_archived = "归档" in text and any(word in text for word in query_marks)
    if not wants_archived and not any(mark in text for mark in COURSE_MANAGE_MARKS):
        return None
    if any(word in text for word in COURSE_MANAGE_OTHER_DOMAINS):
        return None
    args: dict[str, Any] = {}
    if "归档" in text:
        args["status"] = "ARCHIVED"
    return {
        "kind": "action",
        "agent": "course-builder",
        "tool": "course.manage_list",
        "args": args,
        "confidence": 0.8,
        "reason": "查看我管理的课程（含已归档）",
    }


def extract_course_archive_request(text: str) -> dict[str, Any] | None:
    """课程归档 / 恢复：归档课程《X》 / 恢复课程《X》。

    没写「课程」时，只接受「把《X》归档 / 恢复」这种**只有一个书名号**的短句，
    避免把「归档《X》的章节 / 考试 / 教学班」抢过来。
    """
    action = None
    for word, kind in COURSE_ARCHIVE_VERBS:
        if word in text:
            action = kind
            break
    if action is None:
        return None
    if any(word in text for word in COURSE_ARCHIVE_EXCLUDE) or "班" in text:
        return None
    verb = "恢复" if action == "restore" else "归档"
    # 问「怎么归档 / 能不能归档」：给做法，不执行；
    # 但「能不能帮我归档 / 能不能把《X》归档」是请求，继续按动作走。
    soft_request = any(word in text for word in ("帮我", "给我", "把", "一下"))
    if any(word in text for word in ("怎么", "如何")) or (
        "能不能" in text and not soft_request
    ):
        effect = (
            "恢复后它会重新出现在默认课程列表里。"
            if action == "restore"
            else "归档后默认课程列表里看不到它，但课程数据和教学班关系都保留。"
        )
        return {
            "kind": "help",
            "reply": (
                f"要{verb}课程，直接说「{verb}课程《课程名》」。{effect}"
                "想看全部课程（含已归档），说「我管理的课程」或「已归档的课程」。"
            ),
            "confidence": 1.0,
            "reason": f"课程{verb}：问做法",
        }
    # 问「已经归档了吗 / 哪些」：转成只读查询，不执行写操作
    if any(word in text for word in ("吗", "是否", "有没有", "哪些")):
        name = extract_course_name(text)
        args = {"keyword": name} if name else {"status": "ARCHIVED"}
        return {
            "kind": "action",
            "agent": "course-builder",
            "tool": "course.manage_list",
            "args": args,
            "confidence": 0.8,
            "reason": f"查课程状态《{name}》" if name else "查已归档课程",
        }
    if COURSE_ARCHIVE_MARK not in text:
        if len(re.findall(r"《([^》]{1,200})》", text)) != 1:
            return None
    name = extract_course_name(text)
    tool = "course.restore" if action == "restore" else "course.archive"
    if not name:
        return {
            "kind": "clarify",
            "reply": (
                "要恢复哪门课程？把课程名放在书名号里，例如：恢复课程《数据结构演示课》。"
                if action == "restore"
                else "要归档哪门课程？把课程名放在书名号里，例如：归档课程《数据结构演示课》。"
            ),
            "confidence": 1.0,
            "reason": f"课程{'恢复' if action == 'restore' else '归档'}：缺课程名",
        }
    return {
        "kind": "action",
        "agent": "course-builder",
        "tool": tool,
        "args": {"courseName": name},
        "confidence": 0.86,
        "reason": f"课程{'恢复' if action == 'restore' else '归档'}《{name}》",
    }


UNSUPPORTED_ARCHIVE_DOMAINS = (
    (("章节", "小节"), "章节 / 小节"),
    (("考试", "试卷"), "考试"),
)


def extract_unsupported_archive_request(text: str) -> dict[str, Any] | None:
    """章节归档 / 恢复、考试恢复没有公开工具（章节 archive 只作建章回滚内部用）。"""
    if "课程" in text or "班" in text:
        return None
    if not any(word in text for word in ("归档", "恢复")):
        return None
    for words, label in UNSUPPORTED_ARCHIVE_DOMAINS:
        if not any(word in text for word in words):
            continue
        # 考试的归档已接（exam.archive）；只剩「恢复」没有后端端点。
        if label == "考试" and "归档" in text and "恢复" not in text:
            continue
        if label == "考试":
            return {
                "kind": "help",
                "reply": (
                    "考试的恢复还没接：后端没有「取消归档」端点，考试归档后不能恢复。"
                    "现在能恢复的是课程和教学班：「恢复课程《X》」「恢复《X》的 1 班」。"
                ),
                "confidence": 1.0,
                "reason": "考试恢复：后端没有取消归档端点",
            }
        return {
            "kind": "help",
            "reply": (
                f"{label}的归档 / 恢复还没接。现在能归档 / 恢复的是课程和教学班："
                "「归档课程《X》」「恢复课程《X》」「归档《X》的 1 班」「恢复《X》的 1 班」。"
            ),
            "confidence": 1.0,
            "reason": f"{label}归档 / 恢复：没有公开工具",
        }
    return None


CLASS_CREATE_WORDS = ("建", "新建", "创建", "开")
CLASS_UPDATE_WORDS = ("改名", "改叫", "改名为", "改一下名字")
CLASS_ADD_STUDENTS_WORDS = ("加学生", "添加学生", "拉学生", "把学生加进", "把学号加进", "加进")
CLASS_REMOVE_STUDENT_WORDS = ("移除学生", "把学生移出", "把学生移走", "删学生", "移出", "移走")
CLASS_ARCHIVE_WORDS = ("归档",)
CLASS_RESTORE_WORDS = ("恢复",)
CLASS_WRITE_VERBS = (
    CLASS_CREATE_WORDS
    + CLASS_UPDATE_WORDS
    + CLASS_ADD_STUDENTS_WORDS
    + CLASS_REMOVE_STUDENT_WORDS
    + CLASS_ARCHIVE_WORDS
    + CLASS_RESTORE_WORDS
)
# 工作台班级是另一套（wb-class.yaml），明确提到「工作台」时不进 VTR 教学班规则
CLASS_WORKBENCH_MARK = "工作台"


def extract_class_write_request(text: str, attachment_names: list[str] | None = None) -> dict[str, Any] | None:
    """VTR 教学班写操作：建班 / 改名 / 加学生 / 移除学生 / 归档 / 恢复。

    必须在 extract_class_request（只读）之前判断，否则「建教学班」会被
    CLASS_WRITE_WORDS 挡掉；同时必须排除「工作台」（走 wb-class 规则）。
    """
    if CLASS_WORKBENCH_MARK in text:
        return None
    # 查已归档教学班是只读，不能反问「要归档哪个班」。
    if "归档" in text and any(
        word in text for word in ("查看", "看看", "查一下", "哪些", "列表", "有没有")
    ):
        return {
            "kind": "action",
            "agent": "class-builder",
            "tool": "class.list",
            "args": {"status": "ARCHIVED"},
            "confidence": 0.8,
            "reason": "查看已归档教学班",
        }
    if "教学班" not in text and "班级" not in text and "班" not in text:
        # 「移除学生」没说哪个班：问清楚，不要落到「要删什么？支持删课件」
        if "学生" in text and any(word in text for word in CLASS_REMOVE_STUDENT_WORDS):
            return {
                "kind": "clarify",
                "reply": "要把学生从哪个班移出？例如：把张三从《数据结构演示课》的 1 班移出。",
                "confidence": 1.0,
                "reason": "移除学生：缺班级名",
            }
        # 「给这个班加个学生」/「给这个班加个李雷」：没说哪个班，也不能落到泛化「加课件」。
        if "学生" in text or "加个" in text or "添加" in text:
            if any(word in text for word in CLASS_ADD_STUDENTS_WORDS) or re.search(r"加(?:个|一名)\s*[一-龥A-Za-z]{1,10}", text):
                return {
                    "kind": "clarify",
                    "reply": "要往哪个班加学生？例如：给《数据结构演示课》的 1 班加一个学生叫李雷。",
                    "confidence": 1.0,
                    "reason": "加学生：缺班级名",
                }
        return None
    has_create = any(w in text for w in CLASS_CREATE_WORDS)
    has_update = any(w in text for w in CLASS_UPDATE_WORDS)
    has_add = any(w in text for w in CLASS_ADD_STUDENTS_WORDS) or ("加" in text and "学生" in text)
    has_import = "导入" in text or "花名册" in text or ("上传" in text and "名单" in text)
    has_remove = any(w in text for w in CLASS_REMOVE_STUDENT_WORDS) or bool(
        re.search(r"移除\s*[一-龥A-Za-z]{2,20}", text)
    )
    has_archive = "归档" in text
    has_restore = "恢复" in text
    if not (has_create or has_update or has_add or has_remove or has_archive or has_restore or has_import):
        return None

    course = extract_course_name(text)
    class_name = extract_class_name_from_course(text)
    # 「建一个教学班《1 班》」没有课程名，书名号里的就是班级名，不能当课程名用。
    # 有「在《课程》下」的「下」才说明书名号是课程；没有「下」且解析不出班名时，
    # 说明唯一的书名号被当成了课程名，其实是班级名 → 缺的是课程名。
    if course and class_name and course == class_name:
        course = None
    if course and not class_name and "下" not in text:
        course = None

    if has_import:
        # 带名单文件：先解析文件拿学号，再把学号加进教学班（两步一张确认卡）。
        files = attachment_names or []
        roster_file = next(
            (n for n in files if str(n).lower().endswith((".csv", ".txt", ".xlsx", ".xls"))),
            None,
        )
        if class_name and roster_file:
            steps = [
                {"tool": "class.parse_roster", "args": {"fileName": roster_file}},
                {
                    "tool": "class.add_students",
                    "args": {
                        "className": class_name,
                        **({"courseName": course} if course else {}),
                        "_defer_roster": True,
                    },
                },
            ]
            return {
                "kind": "action",
                "agent": "class-builder",
                "tool": "class.parse_roster",
                "args": {"fileName": roster_file},
                "steps": steps,
                "confidence": 0.86,
                "reason": f"教学班：解析名单文件《{roster_file}》后把学号加进《{class_name}》",
            }
        # 没带文件但文本里有学号：直接按学号批量加。
        numbers: list[str] = []
        for m in re.finditer(r"(?<![0-9])([0-9]{5,12})(?![0-9])", text):
            if m.group(1) not in numbers:
                numbers.append(m.group(1))
        if class_name and numbers:
            args = {"className": class_name}
            if course:
                args["courseName"] = course
            args["studentNumbers"] = numbers
            return {
                "kind": "action",
                "agent": "class-builder",
                "tool": "class.add_students",
                "args": args,
                "confidence": 0.86,
                "reason": f"教学班：按学号把 {len(numbers)} 名学生加进《{class_name}》",
            }
        if class_name:
            return {
                "kind": "clarify",
                "reply": (
                    f"《{class_name}》的名单文件导入：请附上 CSV / Excel 名单文件，"
                    "或直接把学号发我（5–12 位，用顿号隔开），我按学号加进去。"
                ),
                "confidence": 1.0,
                "reason": "导入名单：后端不收文件，需学号",
            }
        return {
            "kind": "clarify",
            "reply": "要导入哪个教学班？把班级名放在书名号里，例如：把学号 2024001、2024002 导入高一（1）班。",
            "confidence": 1.0,
            "reason": "导入名单：缺班级名",
        }

    if has_create:
        if not course:
            return {
                "kind": "clarify",
                "reply": "要建哪个班？把课程名放在书名号里。例如：在《数据结构演示课》下建一个《1 班》。",
                "confidence": 1.0,
                "reason": "建教学班：缺课程名",
            }
        args = {"courseName": course}
        if class_name:
            args["className"] = class_name
        else:
            m = re.search(r"(?:建|新建|创建|开)\s*(?:一个|个|个教学班)?\s*(?:教学班|班)\s*[，,]?\s*(?:名字叫|叫|名)\s*《?([^》]{1,30})》?", text)
            if m:
                args["className"] = m.group(1).strip()
        if not args.get("className"):
            return {
                "kind": "clarify",
                "reply": f"《{course}》下要建一个叫什么名字的班？把班级名放在书名号里。例如：在《{course}》下建一个《1 班》。",
                "confidence": 1.0,
                "reason": "建教学班：缺班级名",
            }
        return {
            "kind": "action",
            "agent": "class-builder",
            "tool": "class.create",
            "args": args,
            "confidence": 0.85,
            "reason": f"教学班：在《{course}》下建《{args['className']}》",
        }

    if has_update:
        if not class_name:
            return {
                "kind": "clarify",
                "reply": "要改哪个教学班的名字？例如：把《数据结构演示课》的 1 班改名叫 1 班（甲）。",
                "confidence": 1.0,
                "reason": "改教学班：缺班级名",
            }
        args = {"className": class_name}
        m = re.search(r"(?:改名|改叫|改名为)\s*《?([^》]{1,30})》?", text)
        if m:
            candidate = m.group(1).strip()
            candidate = re.sub(r"^(?:叫|名为)\s*", "", candidate)
            if candidate:
                args["newClassName"] = candidate
        if not args.get("newClassName"):
            return {
                "kind": "clarify",
                "reply": f"《{class_name}》要改名叫什么？例如：把《{class_name}》改名叫 1 班（甲）。",
                "confidence": 1.0,
                "reason": "改教学班：缺新名字",
            }
        return {
            "kind": "action",
            "agent": "class-builder",
            "tool": "class.update",
            "args": args,
            "confidence": 0.82,
            "reason": f"教学班：改《{class_name}》为《{args['newClassName']}》",
        }

    if has_add:
        numbers: list[str] = []
        for m in re.finditer(r"(?:学号|号)\s*([0-9]{4,10})(?![0-9])", text):
            if m.group(1) not in numbers:
                numbers.append(m.group(1))
        # 「学号 2024001、2024002」只有第一个带「学号」前缀，后面要单独捡；
        # 只收 5 位以上的数字，避免把「1 班」的 1 当学号。
        for m in re.finditer(r"(?<![0-9])([0-9]{5,10})(?![0-9])", text):
            if m.group(1) not in numbers:
                numbers.append(m.group(1))
        if not numbers:
            names: list[str] = []
            m = re.search(r"把\s*([一-龥A-Za-z、，\s]{2,60}?)\s*加进", text)
            if m:
                raw = m.group(1)
                raw = re.sub(r"^(?:学号|号)\s*", "", raw)
                names = [n.strip() for n in re.split(r"[、,，\s]+", raw) if n.strip() and n.strip() not in ("学号", "号")]
            if not names:
                marks = [m.group(1).strip() for p in NAME_PATTERNS[:4] for m in [p.search(text)] if m and m.group(1).strip()]
                names = [n for n in marks if n not in (course, class_name)]
            if not names:
                return {
                    "kind": "clarify",
                    "reply": f"要把哪些学生加进《{class_name}》？说学生姓名（用顿号隔开）或学号。",
                    "confidence": 1.0,
                    "reason": "加学生：缺学生名 / 学号",
                }
        if not class_name:
            return {
                "kind": "clarify",
                "reply": "要把学生加进哪个班？例如：把张三、李四加进《数据结构演示课》的 1 班。",
                "confidence": 1.0,
                "reason": "加学生：缺班级名",
            }
        args = {"className": class_name}
        if numbers:
            args["studentNumbers"] = numbers
        else:
            args["studentNames"] = names
        return {
            "kind": "action",
            "agent": "class-builder",
            "tool": "class.add_students",
            "args": args,
            "confidence": 0.84,
            "reason": f"教学班：加学生进《{class_name}》",
        }

    if has_remove:
        if not class_name:
            return {
                "kind": "clarify",
                "reply": "要把学生从哪个班移出？例如：把张三从《数据结构演示课》的 1 班移出。",
                "confidence": 1.0,
                "reason": "移除学生：缺班级名",
            }
        m = re.search(r"把\s*([一-龥A-Za-z]{1,20}?)\s*(?:移出|移走|删掉)", text)
        name = m.group(1).strip() if m else None
        if not name:
            m = re.search(r"把\s*([一-龥A-Za-z]{1,20}?)\s*从[^，。；]{0,20}(?:移出|移走|删掉)", text)
            name = m.group(1).strip() if m else None
        if not name:
            m = re.search(r"移除\s*([一-龥A-Za-z]{2,20})", text)
            name = m.group(1).strip() if m else None
        if not name:
            return {
                "kind": "clarify",
                "reply": f"要把《{class_name}》里的哪个学生移出？说个学生姓名。",
                "confidence": 1.0,
                "reason": "移除学生：缺学生名",
            }
        return {
            "kind": "action",
            "agent": "class-builder",
            "tool": "class.remove_student",
            "args": {"className": class_name, "studentName": name},
            "confidence": 0.86,
            "reason": f"教学班：把{name}从《{class_name}》移出",
        }

    if has_restore:
        if not class_name:
            return {
                "kind": "clarify",
                "reply": "要恢复哪个教学班？例如：恢复《数据结构演示课》的 1 班。",
                "confidence": 1.0,
                "reason": "恢复教学班：缺班级名",
            }
        return {
            "kind": "action",
            "agent": "class-builder",
            "tool": "class.restore",
            "args": {"className": class_name},
            "confidence": 0.85,
            "reason": f"教学班：恢复《{class_name}》",
        }

    if has_archive:
        if not class_name:
            return {
                "kind": "clarify",
                "reply": "要归档哪个教学班？例如：归档《数据结构演示课》的 1 班。",
                "confidence": 1.0,
                "reason": "归档教学班：缺班级名",
            }
        return {
            "kind": "action",
            "agent": "class-builder",
            "tool": "class.archive",
            "args": {"className": class_name},
            "confidence": 0.85,
            "reason": f"教学班：归档《{class_name}》",
        }
    return None


# ---------------------------------------------------------------------------
# 教研任务写操作：创建 / 认领 / 提交成果 / 归档。
# 后端 /api/research-tasks，写端点全部 TEACHER 够用；审核（review）要课程组负责人
# + 成果 id，没接，不抢。必须排在 extract_class_write_request 之前（教学班/班级规则
# 会先拦下带「班」字的话），且明确带「教研任务 / 教研」才进本域。
# ---------------------------------------------------------------------------
RESEARCH_TASK_MARK = ("教研任务", "教研成果")


_RESEARCH_TITLE_STOPWORDS = ("任务", "成果", "列表", "详情", "记录", "活动", "安排", "计划")


def _research_task_title(text: str) -> str | None:
    """从「教研任务《X》」「教研任务叫 X」里取任务标题；课程名是另一个书名号，别混。"""
    m = re.search(r"教研(?:任务)?\s*《([^》]{1,40})》", text)
    if m:
        return m.group(1).strip()
    # 不带书名号时，只认「教研任务叫 / 名为 X」这种明确写法；
    # 不认「归档教研任务」这种——否则会把「任务」两个字当标题。
    m = re.search(r"教研(?:任务)?\s*(?:叫|名为|标题是|标题为|是)\s*([^\s，。！？；;《》]{1,40})", text)
    if m:
        name = m.group(1).strip()
        if name and name not in _RESEARCH_TITLE_STOPWORDS:
            return name
    return None


def extract_research_write_request(text: str) -> dict[str, Any] | None:
    """教研任务写操作：创建 / 认领 / 提交成果 / 归档。

    只有明确带「教研」字样才进本域，避免把课程 / 班级 / 活动规则里的话抢走。
    缺必填字段时反问，不猜 id。
    """
    if not any(mark in text for mark in RESEARCH_TASK_MARK):
        return None
    if "工作台" in text:
        return None

    has_create = any(word in text for word in ("创建教研任务", "建教研任务", "新建教研任务", "开一个教研任务")) or (
        "教研任务" in text and any(word in text for word in ("创建", "建", "新建", "开"))
    )
    has_claim = "认领" in text and ("教研任务" in text or "教研" in text)
    has_submit = "提交" in text and "教研" in text and ("成果" in text or "教研任务" in text)
    has_archive = "归档" in text and "教研" in text
    if not (has_create or has_claim or has_submit or has_archive):
        return None

    title = _research_task_title(text)

    if has_create:
        course = extract_course_name(text)
        if course and title and course == title:
            course = None
        missing = []
        if not course:
            missing.append("课程名")
        if not title:
            missing.append("教研任务标题（放在书名号里）")
        type_m = re.search(r"类型\s*(?:是|为|叫)?\s*(\w{2,20})", text)
        task_type = type_m.group(1) if type_m else None
        if not task_type:
            missing.append("任务类型（如 LECTURE / WORKSHOP / RESEARCH）")
        # 后端 CreateTaskRequest.description 是 @NotBlank：必须给，不能省
        desc_m = re.search(r"(?:描述|说明|内容)\s*(?:是|为|：|:)\s*([^。；;]{1,200})", text)
        description = _cut_at_next_field(desc_m.group(1)) if desc_m else None
        if not description:
            missing.append("任务描述（一句话说明要做什么）")
        if missing:
            return {
                "kind": "clarify",
                "reply": "创建教研任务还缺：" + "、".join(missing) + "。例如：在《数据结构演示课》下创建教研任务《集体备课》，类型 RESEARCH，描述是 集体备下周的课。",
                "confidence": 1.0,
                "reason": "创建教研任务：缺字段",
            }
        args: dict[str, Any] = {
            "courseName": course,
            "title": title,
            "type": task_type,
            "description": description,
        }
        deadline = parse_deadline(text)
        if deadline:
            args["dueAt"] = deadline
        return {
            "kind": "action",
            "agent": "research-builder",
            "tool": "research.create",
            "args": args,
            "confidence": 0.85,
            "reason": f"教研任务：在《{course}》下创建《{title}》",
        }

    if has_archive:
        if not title:
            return {
                "kind": "clarify",
                "reply": "要归档哪个教研任务？把任务标题放在书名号里。例如：归档教研任务《集体备课》。",
                "confidence": 1.0,
                "reason": "归档教研任务：缺任务名",
            }
        course = extract_course_name(text)
        if course and course == title:
            course = None
        args = {"taskTitle": title}
        if course:
            args["courseName"] = course
        return {
            "kind": "action",
            "agent": "research-builder",
            "tool": "research.archive",
            "args": args,
            "confidence": 0.85,
            "reason": f"教研任务：归档《{title}》（R3 两次确认 + 输入任务名）",
        }

    if has_submit:
        if not title:
            return {
                "kind": "clarify",
                "reply": "要给哪个教研任务提交成果？把任务标题放在书名号里。例如：给教研任务《集体备课》提交成果。",
                "confidence": 1.0,
                "reason": "提交教研成果：缺任务名",
            }
        # 成果内容：「提交成果：X」「成果内容 X」；没有就反问
        content_m = re.search(r"提交(?:成果)?\s*[:：]\s*([^，。；;]{1,100})", text)
        content = content_m.group(1).strip() if content_m else None
        if not content:
            return {
                "kind": "clarify",
                "reply": f"要给教研任务《{title}》提交什么成果内容？例如：给教研任务《{title}》提交成果：我上传了集体备课课件。",
                "confidence": 1.0,
                "reason": "提交教研成果：缺内容",
            }
        args = {"taskTitle": title, "content": content}
        course = extract_course_name(text)
        if course and course != title:
            args["courseName"] = course
        return {
            "kind": "action",
            "agent": "research-builder",
            "tool": "research.submit",
            "args": args,
            "confidence": 0.84,
            "reason": f"教研任务：给《{title}》提交成果",
        }

    if has_claim:
        if not title:
            return {
                "kind": "clarify",
                "reply": "要认领哪个教研任务？把任务标题放在书名号里。例如：认领教研任务《集体备课》。",
                "confidence": 1.0,
                "reason": "认领教研任务：缺任务名",
            }
        args = {"taskTitle": title}
        course = extract_course_name(text)
        if course and course != title:
            args["courseName"] = course
        return {
            "kind": "action",
            "agent": "research-builder",
            "tool": "research.claim",
            "args": args,
            "confidence": 0.85,
            "reason": f"教研任务：认领《{title}》",
        }
    return None


def extract_research_read_request(text: str) -> dict[str, Any] | None:
    """教研任务只读：有哪些 / 列表 / 查 / 看看 / 多少 / 详情 → research.list。"""
    if not any(mark in text for mark in RESEARCH_TASK_MARK):
        return None
    if any(w in text for w in ("创建", "建", "新建", "认领", "提交", "归档", "取消", "编辑", "改")):
        return None
    # 排除「教研成果评审」类语句（由 research_results 处理）
    if any(w in text for w in ("评审", "待评审", "成果", "提交记录")):
        return None
    if not any(w in text for w in ("哪些", "列表", "查", "看看", "多少", "详情", "有没有")):
        return None
    course = extract_course_name(text)
    args: dict[str, Any] = {}
    if course:
        args["courseName"] = course
    return {
        "kind": "action",
        "agent": "research-builder",
        "tool": "research.list",
        "args": args,
        "confidence": 0.85,
        "reason": "教研任务：查看任务列表（只读）",
    }


def extract_research_results_request(text: str) -> dict[str, Any] | None:
    """教研成果：按任务查成果 / 评审。

    后端成果挂在任务下（GET/POST /api/research-tasks/{id}/submissions...），
    没有全局成果列表；缺少任务名时一律反问，不猜、不编端点。
    """
    marks = ("教研成果", "成果", "提交记录", "评审", "审核")
    if not any(mark in text for mark in marks):
        return None
    # 教研任务的写操作由 extract_research_write_request 先处理
    if any(w in text for w in ("创建教研任务", "新建教研任务", "归档任务", "认领任务")):
        return None
    # 活动域的「审核 / 评审」不是教研成果
    if "教研活动" in text and not any(k in text for k in ("教研成果", "成果", "提交记录")):
        return None

    course = extract_course_name(text)
    titles = [m.group(1).strip() for m in re.finditer(r"《([^》]{1,200})》", text)]
    direct_task = re.search(r"《([^》]{1,200})》\s*(?:的)?\s*教研成果", text)
    review_task = re.search(r"(?:通过|批准|驳回|退回|审批)\s*《([^》]{1,200})》", text)
    task_title = (
        _research_task_title(text)
        or (direct_task.group(1).strip() if direct_task else None)
        or (review_task.group(1).strip() if review_task else None)
        or next((t for t in titles if not course or t != course), None)
    )
    number_m = re.search(r"(?:成果|提交|编号|id)\s*[#：:]?\s*(\d{1,12})", text, re.IGNORECASE)
    if not number_m:
        number_m = re.search(r"\b(\d{1,12})\b", text)
    contribution_id = number_m.group(1) if number_m else None

    def _base_args() -> dict[str, Any]:
        args: dict[str, Any] = {}
        if task_title:
            args["taskTitle"] = task_title
        if course and course != task_title:
            args["courseName"] = course
        return args

    # 评审：通过 / 驳回 / 退回。必须先有任务名和成果编号，缺一个就反问。
    if any(w in text for w in ("通过", "驳回", "退回", "审批")):
        if not any(w in text for w in ("通过", "批准", "驳回", "退回")):
            return {
                "kind": "clarify",
                "reply": "这条成果是要通过还是退回？说清楚后我再提交评审。",
                "confidence": 1.0,
                "reason": "教研成果：评审缺结论",
            }
        if not task_title:
            return {
                "kind": "clarify",
                "reply": "要评审哪个教研任务下的成果？把任务标题放在书名号里。例如：通过教研任务《集体备课》的成果 12。",
                "confidence": 1.0,
                "reason": "教研成果：评审缺任务名",
            }
        if not contribution_id:
            return {
                "kind": "clarify",
                "reply": f"要评审《{task_title}》下的哪条成果？先看任务成果列表，把成果编号告诉我。",
                "confidence": 1.0,
                "reason": "教研成果：评审缺成果编号",
            }
        args = _base_args()
        args["contributionId"] = contribution_id
        args["approved"] = any(w in text for w in ("通过", "批准"))
        comment_m = re.search(r"[：:]\s*(.+)$", text, re.S)
        if comment_m:
            comment = re.sub(
                r"^(?:通过|批准|驳回|退回|审批|评审)\s*[：:]?\s*", "", comment_m.group(1)
            ).strip()
            if comment:
                args["comment"] = comment
        return {
            "kind": "action",
            "agent": "research-builder",
            "tool": "research.review_result",
            "args": args,
            "confidence": 0.85,
            "reason": "教研成果：评审（通过 / 退回）",
        }

    # 待评审 / 评审列表：没有全局列表，只能按任务查
    if "待评审" in text or (
        ("评审" in text or "审核" in text)
        and any(w in text for w in ("有哪些", "看看", "列表", "多少"))
    ):
        if not task_title:
            return {
                "kind": "clarify",
                "reply": "要看哪个教研任务的成果？把任务标题放在书名号里。例如：看看教研任务《集体备课》的成果。",
                "confidence": 1.0,
                "reason": "教研成果：待评审列表缺任务名",
            }
        return {
            "kind": "action",
            "agent": "research-builder",
            "tool": "research.submissions",
            "args": _base_args(),
            "confidence": 0.84,
            "reason": f"教研成果：查看《{task_title}》的成果（含待评审）",
        }

    # 详情 / 列表：都落到「按任务查成果」；缺任务名就反问
    if not task_title:
        return {
            "kind": "clarify",
            "reply": "要看哪个教研任务的成果？把任务标题放在书名号里。例如：看看教研任务《集体备课》的成果。",
            "confidence": 1.0,
            "reason": "教研成果：缺任务名",
        }
    return {
        "kind": "action",
        "agent": "research-builder",
        "tool": "research.submissions",
        "args": _base_args(),
        "confidence": 0.85,
        "reason": f"教研成果：查看《{task_title}》的成果",
    }


FORUM_MARK = ("论坛", "帖子")


def _forum_title(text: str) -> str | None:
    """取第一个书名号里的标题（论坛发帖标题）。"""
    m = re.search(r"《([^》]{1,200})》", text)
    return m.group(1).strip() if m else None


def _forum_content(text: str, title: str | None) -> str | None:
    """取正文：优先「：/：」之后的内容；没有冒号就取「内容是 X」。"""
    m = re.search(r"[：:]\s*(.+)$", text, re.S)
    if m:
        body = m.group(1).strip()
        # 只剥「内容是」「正文是」这类完整引导短语，不能把正文本身剥没了
        body = re.sub(r"^(?:帖子内容|正文内容|正文|内容)\s*(?:是|为)\s*", "", body).strip()
        if body:
            return body
    if title:
        m2 = re.search(r"(?:帖子内容|正文内容|正文|内容)\s*(?:是|为)\s*[:：]?\s*(.+)$", text, re.S)
        if m2:
            body = m2.group(1).strip()
            if body and body != title:
                return body
    return None


def _instruction_head(text: str) -> str:
    """只看冒号前的「指令部分」。

    用户常在正文里写「验证删除流程」「提到了评论」这类词；如果整句扫描，
    发帖会被误判成删帖 / 评论。动作判断只认指令部分，标题 / 正文仍从整句提取。
    """
    return re.split(r"[：:]", text, maxsplit=1)[0]


def extract_forum_write_request(text: str) -> dict[str, Any] | None:
    """论坛发帖（forum.create_post）。

    触发词必须带「论坛」或「帖子」，否则会跟「教研活动讨论」「作业讨论」抢。
    审核 / 置顶 / 删帖是 ADMIN only 或需作者判定，本域不接。
    """
    if not any(mark in text for mark in FORUM_MARK):
        return None

    has_post_verb = any(word in text for word in ("发帖", "发个帖", "发一条", "发个帖子", "发布帖子", "发帖子"))
    if not has_post_verb:
        # 「在论坛发《X》：…」「论坛发布…」「论坛分享…」「论坛提问…」
        if "论坛" not in text:
            return None
        has_post_verb = any(word in text for word in ("发", "发布", "分享", "提问"))
    if not has_post_verb:
        return None
    # 只读 / 管理员动作不接：只看冒号前的指令，正文里出现「删除 / 评论」不算
    head = _instruction_head(text)
    if any(word in head for word in ("审核", "置顶", "删除", "删帖", "取消置顶", "评论", "点赞")):
        return None
    if any(word in text for word in ("哪些", "列表", "看看", "有没有", "多少")):
        return None

    title = _forum_title(text)
    content = _forum_content(text, title)
    if not title or not content:
        missing = []
        if not title:
            missing.append("标题（放在书名号里）")
        if not content:
            missing.append("正文（放在冒号后面）")
        return {
            "kind": "clarify",
            "reply": "要发什么帖？还缺" + "、".join(missing) + "。例如：在论坛发帖《第一次教研活动复盘》：这次公开课……",
            "confidence": 1.0,
            "reason": "论坛发帖：缺字段",
        }

    post_type = "QUESTION"
    if "分享" in text:
        post_type = "SHARE"
    elif "讨论" in text:
        post_type = "DISCUSSION"
    elif "提问" in text or "问" in text:
        post_type = "QUESTION"

    args: dict[str, Any] = {"title": title, "content": content, "postType": post_type}
    course = extract_course_name(text)
    if course and course != title:
        args["courseName"] = course

    return {
        "kind": "action",
        "agent": "forum-builder",
        "tool": "forum.create_post",
        "args": args,
        "confidence": 0.8,
        "reason": f"论坛发帖《{title}》（{post_type}）",
    }


AI_RESOURCE_MARK = ("课程资源", "知识库", "资料", "文献", "教材")


def extract_ai_resource_write_request(text: str) -> dict[str, Any] | None:
    """课程资源上传（ai-resource.upload，multipart）。

    必须与「上传课件」严格分流：带「课件 / PPT / 视频」一律返回 None，交给 courseware 规则。
    """
    if not any(word in text for word in ("上传", "传", "导入", "添加")):
        return None
    # 课件走 courseware.upload，本域不接
    if any(word in text for word in ("课件", "PPT", "ppt", "视频", "幻灯片")):
        return None
    if not any(mark in text for mark in AI_RESOURCE_MARK):
        return None
    # 只读 / 审核 / 重建索引不接
    if any(word in text for word in ("审核", "重建索引", "reindex", "下载", "删除", "删掉", "移除")):
        return None
    if any(word in text for word in ("哪些", "列表", "看看", "有没有", "多少")):
        return None

    names = [m.group(1).strip() for m in re.finditer(r"《([^》]{1,200})》", text)]
    # 课程名：优先「上传到 / 传到 / 存到 / 放到 / 加到《X》」里的那个书名号，
    # 否则退化成 extract_course_name（它取第一个书名号，对本句会把文件名当课程名）。
    course = None
    dest_m = re.search(r"(?:上传到|传到|存到|放到|加到|导入到|归到)\s*《([^》]{1,200})》", text)
    if dest_m:
        course = dest_m.group(1).strip()
    if not course:
        course = extract_course_name(text)
    file_name = None
    for n in names:
        if course and n == course:
            continue
        file_name = n
        break
    if course is None and len(names) >= 2:
        course = names[-1]
    # 课程名里带扩展名说明认错了（把文件名当课程名）
    if course and re.search(r"\.(pdf|docx?|pptx?|xlsx?|txt|md|zip)$", course, re.I):
        course = None

    missing = []
    if not course:
        missing.append("课程名（放在书名号里）")
    if not file_name:
        missing.append("文件名（放在书名号里，或先在对话里选好附件）")
    if missing:
        return {
            "kind": "clarify",
            "reply": "上传课程资源还缺：" + "、".join(missing)
            + "。例如：把《数据结构讲义.pdf》上传到《数据结构演示课》的课程资源。",
            "confidence": 1.0,
            "reason": "课程资源上传：缺字段",
        }

    args: dict[str, Any] = {"courseName": course, "fileName": file_name}
    chapter_m = re.search(r"第\s*([0-9一二三四五六七八九十]+)\s*章", text)
    if chapter_m:
        args["chapter"] = f"第{chapter_m.group(1)}章"
    if "自建" in text or "自己写" in text:
        args["sourceType"] = "SELF_CREATED"

    return {
        "kind": "action",
        "agent": "forum-builder",
        "tool": "ai-resource.upload",
        "args": args,
        "confidence": 0.8,
        "reason": f"课程资源上传《{file_name}》→《{course}》（需附件 filePath）",
    }


def extract_forum_read_request(text: str) -> dict[str, Any] | None:
    """论坛只读（forum.list_posts）：看帖子列表 / 按关键词找帖。

    只读信号不够强时返回 None，避免「论坛」两个字出现在别的话里就抢走。
    审核 / 置顶 / 删帖 / 评论 / 点赞 都不接（ADMIN only 或未接）。
    """
    if not any(mark in text for mark in FORUM_MARK):
        return None
    if any(word in text for word in ("发帖", "发个帖", "发帖子", "发布帖子", "发一条")):
        return None
    if any(word in text for word in ("审核", "置顶", "删除", "删帖", "取消置顶", "评论", "点赞")):
        return None
    if not any(
        word in text
        for word in ("哪些", "列表", "看看", "有没有", "多少", "有什么", "最近", "最新", "查一下", "找一下", "搜")
    ):
        return None

    args: dict[str, Any] = {"page": 1, "size": 10}
    title = _forum_title(text)
    if title:
        args["keyword"] = title
    for word, post_type in (("提问", "QUESTION"), ("分享", "SHARE"), ("讨论", "DISCUSSION")):
        if word in text:
            args["postType"] = post_type
            break
    where = f"关键词《{title}》" if title else "论坛"
    return {
        "kind": "action",
        "agent": "forum-builder",
        "tool": "forum.list_posts",
        "args": args,
        "confidence": 0.8,
        "reason": f"论坛列表：{where}",
    }


def extract_ai_resource_read_request(text: str) -> dict[str, Any] | None:
    """课程资源只读（ai-resource.list）：看某门课已上传的资料 / 审核状态。

    与课件（courseware.list）严格分流：带「课件 / PPT / 视频」让路。
    上传 / 审核 / 重建索引 / 下载 不接。
    """
    if not any(mark in text for mark in AI_RESOURCE_MARK):
        return None
    if any(word in text for word in ("上传", "导入", "添加", "传个", "传一份")):
        return None
    if any(word in text for word in ("课件", "PPT", "ppt", "视频", "幻灯片")):
        return None
    if any(word in text for word in ("审核", "重建索引", "reindex", "下载", "删除", "删掉", "移除")):
        return None
    if not any(word in text for word in ("哪些", "列表", "看看", "有没有", "多少", "有什么", "查一下")):
        return None

    course = extract_course_name(text)
    args: dict[str, Any] = {"courseName": course} if course else {}
    return {
        "kind": "action",
        "agent": "forum-builder",
        "tool": "ai-resource.list",
        "args": args,
        # 没点名课程时由执行阶段沿用本会话最近的课程，仍没有才反问
        "confidence": 0.8 if course else 0.6,
        "reason": f"课程资源列表：{f'《{course}》' if course else '未点名课程'}",
    }


# ---------------------------------------------------------------------------
# 论坛管理 / 互动：审核 / 置顶 / 取消置顶（ADMIN），删帖 / 删评论（管理员或作者），
# 评论 / 点赞（登录用户）。
# ---------------------------------------------------------------------------
FORUM_DELETE_WORDS = ("删", "删除", "删掉", "移除", "撤掉")


ACTIVITY_DISCUSSION_LIKE_WORDS = ("点赞", "赞一下", "点个赞", "like")
ACTIVITY_DISCUSSION_DELETE_WORDS = ("删除评论", "删评论", "删掉评论", "删除讨论", "删讨论", "撤回评论")


def extract_outer_loop_request(text: str) -> dict[str, Any] | None:
    """外循环（通用工作流框架）话术识别：任何可拆成有序子项、逐项推进的事都能用。

    出卷 / 教案只是快捷模板；也支持「开始一个任务：A、B、C」这种自定义子项。
    只认强信号，避免抢现有题库 / 课程路由（225 条语料）。
    """
    # 开始任务：出卷 / 教案快捷模板，或通用的「开始一个任务：…」
    is_exam = any(w in text for w in ("开始出", "出一套", "出一份卷", "出卷"))
    is_plan = ("教案" in text or "教学设计" in text) and any(
        w in text for w in ("写一份", "做一份", "开始写", "开始做")
    )
    is_generic = (
        any(w in text for w in ("开始一个任务", "新建任务", "建一个任务", "开始做一件事", "启动任务"))
        or ("外循环" in text and any(w in text for w in ("开始", "新建", "建一个")))
    )
    if is_exam or is_plan or is_generic:
        title = ""
        m = re.search(r"《([^》]{1,100})》", text)
        if m:
            title = m.group(1)
        # 冒号后的内容作为自定义子项（顿号 / 逗号分隔）
        items: list[str] = []
        m = re.search(r"[:：]\s*(.{2,300})$", text)
        if m and not is_exam and not is_plan:
            items = [x.strip() for x in re.split(r"[,，、;；]", m.group(1)) if x.strip()]
        kind = "LESSON_PLAN" if is_plan else ("EXAM_PAPER" if is_exam else "GENERIC")
        count = 1
        mc = re.search(r"(\d{1,2})\s*(?:道|题|个|项)", text)
        if mc:
            count = int(mc.group(1))
        if not title:
            # 通用任务允许没有书名号，用整句当标题；出卷 / 教案仍要求课程名
            if is_generic and items:
                # 标题用冒号前的指令部分，避免把整个子项列表塞进标题
                title = re.split(r"[:：]", text, maxsplit=1)[0][:60]
            else:
                return {
                    "kind": "clarify",
                    "reply": "要给哪门课做这个任务？把课程名放在书名号里，例如：开始出一套《数据结构》期中卷，10 道题。通用任务可以说：开始一个任务：调研、整理、结论。",
                    "confidence": 1.0,
                    "reason": "外循环：缺标题",
                }
        args: dict[str, Any] = {"title": title, "kind": kind, "count": count}
        if items:
            args["items"] = items
        return {
            "kind": "action",
            "agent": "outer-builder",
            "tool": "outer.task_start",
            "args": args,
            "confidence": 0.86,
            "reason": "外循环：开始长期任务",
        }

    # 发布 / 导出：把已完成的锁定项组装成考试草稿（仍走确认卡）
    if any(w in text for w in ("发布这套", "发布这份", "导出试卷", "生成试卷", "组卷发布")):
        return {
            "kind": "action",
            "agent": "outer-builder",
            "tool": "outer.task_publish",
            "args": {},
            "confidence": 0.86,
            "reason": "外循环：把锁定项组装成考试草稿",
        }

    # 回头改第 N 项（必须先于「下一题」/「定了」）
    m = re.search(r"回头改\s*第?\s*(\d{1,2})\s*(?:题|项|道)?", text)
    if m:
        return {
            "kind": "action",
            "agent": "outer-builder",
            "tool": "outer.item_go",
            "args": {"seq": int(m.group(1)) - 1},
            "confidence": 0.9,
            "reason": "外循环：回头改已锁定项",
        }

    # 暂停 / 继续（必须先于「进度」，否则「暂停这个任务」会被当成查进度）
    if "暂停" in text and any(w in text for w in ("任务", "这个", "出卷", "教案")):
        return {"kind": "action", "agent": "outer-builder", "tool": "outer.task_pause", "args": {}, "confidence": 0.85, "reason": "外循环：暂停"}
    if "继续" in text and any(w in text for w in ("任务", "出卷", "教案")):
        return {"kind": "action", "agent": "outer-builder", "tool": "outer.task_resume", "args": {}, "confidence": 0.85, "reason": "外循环：继续"}

    # 进度
    if any(w in text for w in ("整卷进度", "任务进度", "做到哪", "进度怎么样", "这个任务的进度")):
        return {
            "kind": "action",
            "agent": "outer-builder",
            "tool": "outer.task_status",
            "args": {},
            "confidence": 0.86,
            "reason": "外循环：查任务进度",
        }

    # 锁定当前项 / 下一项
    if any(w in text for w in ("定了", "下一题", "下一道", "下一项", "下一个", "就这个", "锁定", "通过这一项")):
        return {
            "kind": "action",
            "agent": "outer-builder",
            "tool": "outer.item_lock",
            "args": {},
            "confidence": 0.86,
            "reason": "外循环：锁定当前项并推进",
        }

    # 直接给当前项写内容（通用任务，不依赖题库候选）。
    # 只认「这一项/当前项/这项」开头——“内容是/结果是”太通用，会抢论坛/教研等域。
    m = re.match(r"^\s*(?:这一项|当前项|这项|本项)\s*(?:是|为)?\s*[:：]?\s*(.{2,300})$", text)
    if m:
        return {
            "kind": "action",
            "agent": "outer-builder",
            "tool": "outer.item_set",
            "args": {"content": m.group(1).strip()},
            "confidence": 0.84,
            "reason": "外循环：设定当前项内容",
        }

    # 文档导入（要先于「用第 N 个」/「下一项」）
    # 外循环文档导入：只在「当前项 / 这份题库文档」等外循环语境才抢，
    # 否则「把题库文档导入《课程》」仍走 question.import_document
    sec = re.search(r"小节\s*(\d{1,10})", text)
    section_id = sec.group(1) if sec else ""
    outer_import = (
        any(w in text for w in ("这份题库文档", "这份文档", "导入当前项", "给当前项导入", "外循环导入"))
        or (sec is not None and "题库" in text and "导入" in text and "《" not in text)
    )
    if outer_import:
        return {
            "kind": "action",
            "agent": "outer-builder",
            "tool": "outer.item_import",
            "args": {"sectionId": section_id},
            "confidence": 0.83,
            "reason": "外循环：导入题库文档到当前项",
        }

    # 选候选
    m = re.search(r"(?:用|选|要)\s*第\s*(\d{1,2})\s*个", text)
    if m and any(w in text for w in ("候选", "题", "选项", "个")):
        return {
            "kind": "action",
            "agent": "outer-builder",
            "tool": "outer.item_pick",
            "args": {"index": int(m.group(1)) - 1},
            "confidence": 0.86,
            "reason": "外循环：选候选",
        }

    # 调整：只用外循环专属词。「改成 / 调整一下」太通用，会抢考试/公告/题库/成绩域
    if any(w in text for w in ("太难", "太简单", "换一道", "换简单", "这道题不要", "这道题太")):
        note = re.sub(r"^(?:这|那)?(?:道|个)?题?\s*", "", text).strip()
        return {
            "kind": "action",
            "agent": "outer-builder",
            "tool": "outer.item_adjust",
            "args": {"note": note},
            "confidence": 0.84,
            "reason": "外循环：调整当前项",
        }

    # 找题（强信号：明确说「找一道…的题」；「找一道题」也算，用当前项标签当关键词）
    m = re.search(r"找\s*一?\s*道\s*(.{1,40}?)\s*的?\s*题", text)
    if m or re.fullmatch(r"找\s*一?\s*道\s*题", text.strip()):
        keyword = (m.group(1).strip("的 ") if m else "") or "当前题"
        return {
            "kind": "action",
            "agent": "outer-builder",
            "tool": "outer.item_search",
            "args": {"keyword": keyword},
            "confidence": 0.83,
            "reason": f"外循环：为当前项找题「{keyword}」",
        }

    # 关联课程（任务级）：支持课程名或数字 id
    m = re.search(r"(?:关联课程|这门课是|课程用)\s*《([^》]{1,100})》", text)
    if m:
        return {
            "kind": "action",
            "agent": "outer-builder",
            "tool": "outer.item_search",
            "args": {"keyword": "*", "courseName": m.group(1)},
            "confidence": 0.8,
            "reason": "外循环：关联课程",
        }
    m = re.search(r"关联课程\s*(\d{1,10})", text)
    if m:
        return {
            "kind": "action",
            "agent": "outer-builder",
            "tool": "outer.item_search",
            "args": {"keyword": "*", "courseId": m.group(1)},
            "confidence": 0.85,
            "reason": "外循环：按 id 关联课程",
        }
    return None


def extract_activity_discussion_action_request(text: str) -> dict[str, Any] | None:
    """活动讨论点赞 / 删除：路径参数是「讨论 id」，不是活动 id。

    必须排在 extract_activity_engage_request 之前，否则「给活动 2 的讨论 5 点赞」
    会被抢成 activity.discuss（发评论）。论坛语境不抢。
    """
    # 论坛语境下「楼/层/条」也是讨论/评论的代称，不能只认「讨论/评论」两字，
    # 否则「给活动 X 第 2 楼点赞」「活动 2 的三楼给它删了」这类常见说法会直落 help。
    if (
        "讨论" not in text
        and "评论" not in text
        and "楼" not in text
        and "层" not in text
        and "条" not in text
    ):
        return None
    if "论坛" in text:
        return None
    head = _instruction_head(text)
    like = any(w in text for w in ACTIVITY_DISCUSSION_LIKE_WORDS)
    # 「删除活动 2 的讨论 5」里「删除」和「讨论」不相邻，不能只靠连续词匹配
    delete = any(w in text for w in ACTIVITY_DISCUSSION_DELETE_WORDS) or (
        any(w in head for w in ("删除", "删掉", "删", "撤回"))
        and (
            "讨论" in text
            or "评论" in text
            or "楼" in text
            or "层" in text
            or "条" in text
        )
    )
    if not (like or delete):
        return None
    m = re.search(r"(?:讨论|评论|楼|层|条)\s*(?:id|ID|编号)?\s*[:：#]?\s*(\d{1,10})", text)
    if not m:
        # 中文常见说法：「第 2 楼」「第 5 条」，编号在「楼/条」之前
        m = re.search(r"第\s*(\d{1,10})\s*(?:讨论|评论|楼|层|条)", text)
    if not m:
        return {
            "kind": "clarify",
            "reply": "要操作哪条讨论？先看讨论列表，再把讨论编号告诉我，例如：给讨论 12 点赞。",
            "confidence": 1.0,
            "reason": "活动讨论动作：缺讨论编号",
        }
    discussion_id = int(m.group(1))
    activity_match = re.search(r"活动\s*(?:id|ID|编号)?\s*[:：#]?\s*(\d{1,10})", text)
    args: dict[str, Any] = {"id": discussion_id}
    if activity_match:
        # 只为 R3 确认名查讨论内容用；path 参数仍是讨论 id
        args["activityId"] = int(activity_match.group(1))
    return {
        "kind": "action",
        "agent": "activity-builder",
        "tool": "activity.delete_discussion" if delete else "activity.like_discussion",
        "args": args,
        "confidence": 0.88,
        "reason": f"活动讨论{'删除' if delete else '点赞'} #{discussion_id}",
    }


def extract_activity_engage_request(text: str) -> dict[str, Any] | None:
    """活动讨论 / 反馈：给活动发评论（activity.discuss）、提反馈（activity.feedback）。

    活动评论与论坛评论区分：本提取器只认「活动」上下文，「论坛」走 forum_manage。
    需明确「活动」+ 互动动词（评论/反馈）才进入，避免误伤其他「发评论」。
    """
    if "活动" not in text:
        return None
    # 点赞 / 删讨论走独立工具（路径参数是讨论 id），不要抢成发评论
    if any(w in text for w in ACTIVITY_DISCUSSION_LIKE_WORDS + ACTIVITY_DISCUSSION_DELETE_WORDS) or (
        any(w in text for w in ("删", "撤回")) and ("讨论" in text or "评论" in text)
    ):
        return None
    head = _instruction_head(text)
    is_discuss = ("评论" in head or "发评" in head or "讨论" in head) and "反馈" not in head
    is_feedback = ("反馈" in head or "提反" in head)
    if not (is_discuss or is_feedback):
        return None
    # 活动 ID：复用研究任务标题/ID 提取（「活动123」「活动A-2」）
    id_match = re.search(r"活动\s*(?:id|ID|编号)?\s*[:：#]?\s*([A-Za-z0-9-]+)", text)
    if not id_match:
        return None
    content = _forum_comment_content(text)
    args: dict[str, Any] = {"activityId": id_match.group(1)}
    if content:
        args["content"] = content
    tool = "activity.discuss" if is_discuss else "activity.feedback"
    return {
        "kind": "action",
        "agent": "activity",
        "tool": tool,
        "args": args,
        "confidence": 0.86,
        "reason": f"活动{('评论' if is_discuss else '反馈')}（R1）",
    }


def _forum_remark(text: str) -> str | None:
    match = re.search(r"(?:备注|原因|理由|意见)\s*(?:是|为|：|:)\s*([^。；;]{1,200})", text)
    return match.group(1).strip() if match else None


def _forum_comment_content(text: str) -> str | None:
    match = re.search(r"(?:评论内容|评论|回复)\s*(?:是|为|：|:)\s*(.+)$", text, re.S)
    if match:
        return match.group(1).strip()
    # 「评论论坛帖子《X》：正文」：冒号前面还有帖子标题，取最后一个冒号后的正文
    match = re.search(r"[：:]\s*(.+)$", text, re.S)
    if match:
        body = match.group(1).strip()
        return body or None
    return None


def extract_forum_comment_admin_request(text: str) -> dict[str, Any] | None:
    """论坛评论审核 / 审核列表（管理员）。

    和帖子审核分开：`forum.audit` 操作的是帖子，`forum.comment_audit` 操作评论。
    必须带「论坛」或明确的「评论审核 / 待审评论」语境，避免抢课程 / 活动评论。
    """
    if "评论" not in text:
        return None
    forum_ctx = "论坛" in text or any(
        word in text for word in ("评论审核", "待审评论", "待审核评论", "评论待审")
    )
    if not forum_ctx:
        return None

    head = _instruction_head(text)
    if any(word in head for word in FORUM_DELETE_WORDS + ("发评论", "发表评论", "写评论")):
        return None

    comment_id_match = re.search(
        r"(?:评论|comment)\s*(?:id|ID|编号)?\s*[:：#]?\s*(\d{1,10})", text
    )
    comment_id = int(comment_id_match.group(1)) if comment_id_match else None

    is_list = any(
        word in text
        for word in (
            "待审",
            "待审核",
            "未审核",
            "评论列表",
            "审核列表",
            "已通过",
            "已驳回",
            "全部评论",
            "所有评论",
            "全部论坛评论",
            "所有论坛评论",
        )
    )
    if is_list:
        if any(word in text for word in ("已驳回", "已拒绝")):
            scope = "rejected"
        elif "已通过" in text:
            scope = "approved"
        elif any(word in text for word in ("待审", "待审核", "未审核")):
            scope = "pending"
        else:
            scope = "all"
        return {
            "kind": "action",
            "agent": "admin-builder",
            "tool": "forum.comments_list",
            "args": {"scope": scope, "page": 1, "size": 20},
            "confidence": 0.88,
            "reason": f"论坛评论审核列表：{scope}（管理员）",
        }

    is_audit = any(word in head for word in ("审核", "通过", "驳回", "拒绝"))
    if not is_audit:
        return None

    rejected = any(word in text for word in ("不通过", "未通过", "驳回", "拒绝"))
    approved = any(word in text for word in ("通过", "过审", "同意"))
    if not rejected and not approved:
        return {
            "kind": "clarify",
            "reply": "这条评论要审核通过还是驳回？例如：审核通过论坛评论 12；驳回时加上原因。",
            "confidence": 1.0,
            "reason": "论坛评论审核：缺通过 / 驳回",
        }
    if comment_id is None:
        return {
            "kind": "clarify",
            "reply": "要审核哪条评论？先看待审评论列表，再把评论编号告诉我，例如：审核通过论坛评论 12。",
            "confidence": 1.0,
            "reason": "论坛评论审核：缺评论编号",
        }
    args: dict[str, Any] = {
        "id": comment_id,
        "status": "REJECTED" if rejected else "APPROVED",
    }
    remark = _forum_remark(text)
    if remark:
        args["remark"] = remark
    return {
        "kind": "action",
        "agent": "admin-builder",
        "tool": "forum.comment_audit",
        "args": args,
        "confidence": 0.9,
        "reason": f"论坛评论审核：{'驳回' if rejected else '通过'} #{comment_id}（管理员）",
    }


def extract_forum_manage_request(text: str) -> dict[str, Any] | None:
    """论坛管理 / 互动：审核、置顶、取消置顶、删帖、删评论、评论、点赞。"""
    if not any(mark in text for mark in FORUM_MARK):
        return None

    # 动作词只认冒号前的指令；正文里写「删除 / 评论」不算
    head = _instruction_head(text)
    title = _forum_title(text)
    post_id_match = re.search(r"(?:帖子|post)\s*(?:id|ID|编号)?\s*[:：#]?\s*(\d{1,10})", text)
    post_id = int(post_id_match.group(1)) if post_id_match else None

    # 管理员帖子审核列表（只读）：全部 / 待审核 / 已通过 / 已驳回。
    # 必须排在具体审核 / 置顶动作之前，否则「待审核的论坛帖子」会被问「通过还是驳回」。
    # 只认明确的列表语境，且不抢带标题 / 编号的具体操作。
    list_scope = None
    if any(word in text for word in ("待审核", "待审", "未审核")):
        list_scope = "pending"
    elif any(word in text for word in ("已驳回", "已拒绝")):
        list_scope = "rejected"
    elif any(word in text for word in ("已通过", "已通过审核")):
        list_scope = "approved"
    elif any(
        word in text
        for word in ("全部论坛帖子", "所有论坛帖子", "论坛帖子列表", "帖子审核列表", "审核列表")
    ):
        list_scope = "all"
    if list_scope and "帖子" in text and not title and not post_id:
        return {
            "kind": "action",
            "agent": "admin-builder",
            "tool": "forum.posts_list",
            "args": {"scope": list_scope, "page": 1, "size": 20},
            "confidence": 0.88,
            "reason": f"论坛帖子审核列表：{list_scope}（管理员）",
        }

    # 删评论：必须同时出现「评论」和删除动词
    if "评论" in head and any(word in head for word in FORUM_DELETE_WORDS):
        comment_id_match = re.search(r"(?:评论|comment)\s*(?:id|ID|编号)?\s*[:：#]?\s*(\d{1,10})", text)
        args: dict[str, Any] = {}
        if comment_id_match:
            args["id"] = int(comment_id_match.group(1))
        if title:
            args["postTitle"] = title
        if post_id:
            args["postId"] = post_id
        content = _forum_comment_content(text)
        if content:
            args["commentContent"] = content
        return {
            "kind": "action",
            "agent": "forum-builder",
            "tool": "forum.delete_comment",
            "args": args,
            "confidence": 0.86,
            "reason": "论坛删评论（管理员或评论作者，R3）",
        }

    # 审核（通过 / 驳回）；审核通过时可以顺带置顶
    if "审核" in head or "驳回" in head:
        rejected = any(word in text for word in ("不通过", "未通过", "驳回", "拒绝", "不通过审核"))
        approved = any(word in text for word in ("通过", "过审", "同意"))
        if not rejected and not approved:
            return {
                "kind": "clarify",
                "reply": "这条帖子要审核通过还是驳回？例如：审核通过论坛帖子《复盘》；驳回时加上备注。",
                "confidence": 1.0,
                "reason": "论坛审核：缺通过 / 驳回",
            }
        if not title and not post_id:
            return {
                "kind": "clarify",
                "reply": "要审核哪条帖子？把标题放在书名号里，例如：审核通过论坛帖子《第一次教研活动复盘》。",
                "confidence": 1.0,
                "reason": "论坛审核：缺帖子标题",
            }
        args = {"status": "REJECTED" if rejected else "APPROVED"}
        if title:
            args["postTitle"] = title
        if post_id:
            args["id"] = post_id
        remark = _forum_remark(text)
        if remark:
            args["remark"] = remark
        if not rejected and "置顶" in text:
            args["pin"] = True
            days = re.search(r"置顶\s*(\d{1,3})\s*天", text)
            args["pinDays"] = int(days.group(1)) if days else 1
        return {
            "kind": "action",
            "agent": "admin-builder",
            "tool": "forum.audit",
            "args": args,
            "confidence": 0.9,
            "reason": f"论坛审核：{'驳回' if rejected else '通过'}《{title or post_id}》（管理员）",
        }

    # 取消置顶必须排在置顶之前
    if "取消置顶" in head:
        if not title and not post_id:
            return {
                "kind": "clarify",
                "reply": "要取消哪条帖子的置顶？把标题放在书名号里，例如：取消置顶论坛帖子《通知》。",
                "confidence": 1.0,
                "reason": "论坛取消置顶：缺帖子标题",
            }
        args = {"postTitle": title} if title else {"id": post_id}
        return {
            "kind": "action",
            "agent": "admin-builder",
            "tool": "forum.cancel_pin",
            "args": args,
            "confidence": 0.9,
            "reason": f"论坛取消置顶《{title or post_id}》（管理员）",
        }

    if "置顶" in head:
        if not title and not post_id:
            return {
                "kind": "clarify",
                "reply": "要置顶哪条帖子？把标题放在书名号里，例如：把论坛帖子《通知》置顶 3 天。",
                "confidence": 1.0,
                "reason": "论坛置顶：缺帖子标题",
            }
        args = {"postTitle": title} if title else {"id": post_id}
        days = re.search(r"置顶\s*(\d{1,3})\s*天", text)
        args["pinDays"] = int(days.group(1)) if days else 1
        return {
            "kind": "action",
            "agent": "admin-builder",
            "tool": "forum.pin",
            "args": args,
            "confidence": 0.9,
            "reason": f"论坛置顶《{title or post_id}》（管理员）",
        }

    if any(word in head for word in ("点赞", "赞一下", "点个赞")):
        if not title and not post_id:
            return {
                "kind": "clarify",
                "reply": "要给哪条帖子点赞？把标题放在书名号里，例如：给论坛帖子《复盘》点赞。",
                "confidence": 1.0,
                "reason": "论坛点赞：缺帖子标题",
            }
        return {
            "kind": "action",
            "agent": "forum-builder",
            "tool": "forum.like",
            "args": ({"postTitle": title} if title else {"id": post_id}),
            "confidence": 0.88,
            "reason": f"论坛点赞《{title or post_id}》",
        }

    if "评论" in head:
        content = _forum_comment_content(text)
        if not title and not post_id:
            return {
                "kind": "clarify",
                "reply": "要在哪个帖子下评论？把帖子标题放在书名号里，例如：评论论坛帖子《复盘》：写得好。",
                "confidence": 1.0,
                "reason": "论坛评论：缺帖子标题",
            }
        if not content:
            return {
                "kind": "clarify",
                "reply": "评论内容还没给：在冒号后面写评论，例如：评论论坛帖子《复盘》：这次公开课很有启发。",
                "confidence": 1.0,
                "reason": "论坛评论：缺内容",
            }
        args = {"content": content}
        if title:
            args["postTitle"] = title
        if post_id:
            args["postId"] = post_id
        return {
            "kind": "action",
            "agent": "forum-builder",
            "tool": "forum.comment",
            "args": args,
            "confidence": 0.86,
            "reason": f"论坛评论《{title or post_id}》",
        }

    # 删帖：明确「帖子」+ 删除动词（删评论已在上面拦掉）
    if "帖子" in head and any(word in head for word in FORUM_DELETE_WORDS):
        if not title and not post_id:
            return {
                "kind": "clarify",
                "reply": "要删哪条帖子？把标题放在书名号里，例如：删除论坛帖子《旧通知》。",
                "confidence": 1.0,
                "reason": "论坛删帖：缺帖子标题",
            }
        return {
            "kind": "action",
            "agent": "forum-builder",
            "tool": "forum.delete_post",
            "args": ({"postTitle": title} if title else {"id": post_id}),
            "confidence": 0.88,
            "reason": f"论坛删帖《{title or post_id}》（管理员或作者，R3）",
        }
    return None


# ---------------------------------------------------------------------------
# 公告写操作（ADMIN）：发布 / 修改 / 删除 / 上线 / 撤回 / 置顶。
# 只认公告板的「公告」；「通知」单独出现时可能指系统消息，必须有明确写动词 + 书名号才接。
# ---------------------------------------------------------------------------
NOTICE_TYPE_WORDS = (
    (("紧急", "特急"), "URGENT"),
    (("重要",), "IMPORTANT"),
    (("系统",), "SYSTEM"),
    (("普通", "一般", "常规"), "NORMAL"),
)
NOTICE_TARGET_WORDS = (
    (("学生", "全体学生"), "STUDENTS"),
    (("教师", "老师", "全体教师"), "TEACHERS"),
    (("管理员",), "ADMINS"),
)


def _notice_title(text: str) -> str | None:
    marks = [m.group(1).strip() for m in re.finditer(r"《([^》]{1,200})》", text)]
    return marks[0] if marks else None


def _notice_content(text: str) -> str | None:
    match = re.search(r"[：:]\s*(.+)$", text, re.S)
    if not match:
        return None
    body = re.sub(r"^(?:公告内容|正文|内容)\s*(?:是|为)\s*", "", match.group(1).strip()).strip()
    return body or None


def extract_notice_write_request(text: str) -> dict[str, Any] | None:
    """公告写操作：创建 / 修改 / 删除 / 发布 / 撤回 / 置顶（管理员）。"""
    if "公告" not in text:
        # 「通知」也可能指发布公告，但必须是「发/发布通知 + 书名号标题」这种明确写法；
        # 「帮我写一条学科通知」这类是工作台模板（生成文案），不能抢。
        if "通知" not in text:
            return None
        if any(
            word in text
            for word in (
                "学科通知", "家长群通知", "班级通知", "家长通知",
                "写通知", "写个通知", "写一条通知", "写一份通知",
            )
        ):
            return None
        if not re.search(r"(?:发|发布|群发|推送|新建|创建|撤回|下线|删除|置顶)通知", text):
            return None
        if not _notice_title(text):
            return None
    title = _notice_title(text)
    content = _notice_content(text)

    if any(word in text for word in ("删除", "删掉", "移除")):
        if not title:
            return {
                "kind": "clarify",
                "reply": "要删哪条公告？把标题放在书名号里，例如：删除公告《旧通知》。",
                "confidence": 1.0,
                "reason": "公告删除：缺标题",
            }
        return {
            "kind": "action",
            "agent": "admin-builder",
            "tool": "notice.delete",
            "args": {"noticeTitle": title},
            "confidence": 0.9,
            "reason": f"删除公告《{title}》（管理员，R3）",
        }

    if any(word in text for word in ("撤回", "下线")):
        if not title:
            return {
                "kind": "clarify",
                "reply": "要撤回哪条公告？把标题放在书名号里，例如：撤回公告《期末考试安排》。",
                "confidence": 1.0,
                "reason": "公告撤回：缺标题",
            }
        return {
            "kind": "action",
            "agent": "admin-builder",
            "tool": "notice.withdraw",
            "args": {"noticeTitle": title},
            "confidence": 0.9,
            "reason": f"撤回公告《{title}》（管理员）",
        }

    if "置顶" in text:
        if not title:
            return {
                "kind": "clarify",
                "reply": "要置顶哪条公告？把标题放在书名号里，例如：置顶公告《期末考试安排》。",
                "confidence": 1.0,
                "reason": "公告置顶：缺标题",
            }
        return {
            "kind": "action",
            "agent": "admin-builder",
            "tool": "notice.pin",
            "args": {"noticeTitle": title, "isTop": not any(w in text for w in ("取消置顶", "取消"))},
            "confidence": 0.9,
            "reason": f"{'取消置顶' if '取消' in text else '置顶'}公告《{title}》（管理员）",
        }

    if any(word in text for word in ("修改", "编辑", "调整")) or re.search(r"改成|改为", text):
        if not title:
            return {
                "kind": "clarify",
                "reply": "要改哪条公告？把标题放在书名号里，例如：把公告《期末考试安排》的内容改成……",
                "confidence": 1.0,
                "reason": "公告修改：缺标题",
            }
        args: dict[str, Any] = {"noticeTitle": title}
        if content:
            args["content"] = content
        content_change = re.search(r"(?:内容|正文)\s*(?:改成|改为|换成)\s*(.+)$", text, re.S)
        if content_change:
            args["content"] = content_change.group(1).strip()
        new_title = None
        marks = [m.group(1).strip() for m in re.finditer(r"《([^》]{1,200})》", text)]
        if len(marks) >= 2:
            new_title = marks[1]
        title_change = re.search(r"(?:标题|名字)\s*(?:改成|改为|换成)\s*《?([^》，。；;]{1,100})》?", text)
        if title_change:
            new_title = title_change.group(1).strip()
        if new_title:
            args["newTitle"] = new_title
        if not args.get("content") and not new_title:
            return {
                "kind": "clarify",
                "reply": "要把公告改成什么？说清楚新标题或新内容，例如：把公告《期末考试安排》的内容改成 1 月 11 日考试。",
                "confidence": 1.0,
                "reason": "公告修改：缺新内容 / 新标题",
            }
        return {
            "kind": "action",
            "agent": "admin-builder",
            "tool": "notice.update",
            "args": args,
            "confidence": 0.88,
            "reason": f"修改公告《{title}》（管理员）",
        }

    is_create = any(word in text for word in ("发布", "发", "新建", "创建", "写", "做", "群发", "推送", "上线"))
    if is_create:
        if title and content:
            args = {"title": title, "content": content, "type": "NORMAL", "targetUser": "ALL"}
            for words, code in NOTICE_TYPE_WORDS:
                if any(word in text for word in words):
                    args["type"] = code
                    break
            for words, code in NOTICE_TARGET_WORDS:
                if any(word in text for word in words):
                    args["targetUser"] = code
                    break
            return {
                "kind": "action",
                "agent": "admin-builder",
                "tool": "notice.create",
                "args": args,
                "confidence": 0.9,
                "reason": f"新建公告《{title}》（管理员，先落草稿）",
            }
        # 有标题但没正文：如果只是「发布《X》」，按发布已有草稿处理
        if title and not content and "发布" in text:
            return {
                "kind": "action",
                "agent": "admin-builder",
                "tool": "notice.publish",
                "args": {"noticeTitle": title},
                "confidence": 0.88,
                "reason": f"发布公告《{title}》（管理员）",
            }
        if title and not content:
            return {
                "kind": "clarify",
                "reply": "公告正文还没给：在冒号后面写正文，例如：发布公告《期末考试安排》：1 月 10 日上午 9 点。",
                "confidence": 1.0,
                "reason": "公告创建：缺正文",
            }
        return {
            "kind": "clarify",
            "reply": "要发布什么公告？把标题放在书名号里、正文放在冒号后面，例如：发布公告《期末考试安排》：1 月 10 日上午 9 点。",
            "confidence": 1.0,
            "reason": "公告创建：缺标题",
        }
    return None


# ---------------------------------------------------------------------------
# 课程资源审核 / 重建索引（课程团队编辑者可用，不是 ADMIN only）
# ---------------------------------------------------------------------------
def extract_ai_resource_review_request(text: str) -> dict[str, Any] | None:
    if not any(mark in text for mark in AI_RESOURCE_MARK):
        return None
    if not any(word in text for word in ("审核", "通过", "驳回", "重建索引", "重建", "reindex", "索引")):
        return None
    if any(word in text for word in ("课件", "PPT", "ppt", "视频")):
        return None

    marks = [m.group(1).strip() for m in re.finditer(r"《([^》]{1,200})》", text)]
    course = extract_course_name(text)
    doc = next((mark for mark in marks if mark != course), None)
    if not doc and marks:
        doc = marks[0]
    if not doc:
        return {
            "kind": "clarify",
            "reply": "要处理哪份课程资源？把文档名放在书名号里，例如：审核通过《数据结构演示课》的课程资源《讲义.pdf》。",
            "confidence": 1.0,
            "reason": "课程资源审核：缺文档名",
        }

    if any(word in text for word in ("重建索引", "重建", "reindex", "索引")):
        args: dict[str, Any] = {"documentName": doc}
        if course:
            args["courseName"] = course
        return {
            "kind": "action",
            "agent": "forum-builder",
            "tool": "ai-resource.reindex",
            "args": args,
            "confidence": 0.88,
            "reason": f"重建课程资源《{doc}》的 RAG 索引",
        }

    if any(word in text for word in ("驳回", "不通过", "拒绝")):
        action = "REJECT"
        reason_text = "驳回"
    elif any(word in text for word in ("通过", "审核通过", "过审", "同意")):
        action = "APPROVE"
        reason_text = "通过"
    else:
        return {
            "kind": "clarify",
            "reply": "这份课程资源是审核通过还是驳回？例如：审核通过《数据结构演示课》的课程资源《讲义.pdf》。",
            "confidence": 1.0,
            "reason": "课程资源审核：缺通过 / 驳回",
        }
    args = {"documentName": doc, "action": action}
    if course:
        args["courseName"] = course
    remark = _forum_remark(text)
    if remark:
        args["remark"] = remark
    return {
        "kind": "action",
        "agent": "forum-builder",
        "tool": "ai-resource.review",
        "args": args,
        "confidence": 0.9,
        "reason": f"课程资源审核{reason_text}《{doc}》",
    }


# ---------------------------------------------------------------------------
# 题库主观题批阅 / 文档解析入库
# ---------------------------------------------------------------------------
def extract_question_review_request(text: str) -> dict[str, Any] | None:
    if "题库" not in text and "练习" not in text:
        return None
    if not any(word in text for word in ("批改", "批阅", "打分", "评分", "待批改", "主观题")):
        return None
    if not any(word in text for word in ("题库", "练习", "作答", "主观题")):
        return None

    course = _question_course_name(text)
    attempt_match = re.search(r"(?:作答|答题|记录|attempt)\s*(?:id|ID|编号)?\s*[:：#]?\s*(\d{1,10})", text)
    score_match = re.search(r"(\d{1,3})\s*分", text)
    if attempt_match and score_match:
        if not course:
            return {
                "kind": "action",
                "agent": "course-builder",
                "tool": "question.review_attempt",
                "args": {
                    "id": int(attempt_match.group(1)),
                    "score": int(score_match.group(1)),
                },
                "confidence": 0.9,
                "reason": "题库主观题批阅：直接按作答记录 id 打分",
            }
        return {
            "kind": "action",
            "agent": "course-builder",
            "tool": "question.review_attempt",
            "args": {
                "courseName": course,
                "id": int(attempt_match.group(1)),
                "score": int(score_match.group(1)),
            },
            "confidence": 0.9,
            "reason": "题库主观题批阅：按作答记录 id 打分",
        }

    if not course:
        return {
            "kind": "clarify",
            "reply": "要看哪门课题库的待批改主观题？把课程名放在书名号里，例如：《数据结构演示课》题库有哪些待批改的主观题。",
            "confidence": 1.0,
            "reason": "题库批阅：缺课程名",
        }
    return {
        "kind": "action",
        "agent": "course-builder",
        "tool": "question.review_pending",
        "args": {"courseName": course},
        "confidence": 0.88,
        "reason": f"题库待批改主观题：《{course}》",
    }


def extract_question_document_request(text: str) -> dict[str, Any] | None:
    if "题库" not in text:
        return None
    # 「题库导入验证」这类小节名里的「题库」不是题库文档意图
    if "小节" in text or "章节" in text:
        return None
    if not any(word in text for word in ("导入", "解析", "文档", "入库", "上传题库")):
        return None
    course = _question_course_name(text)
    if not course:
        return {
            "kind": "clarify",
            "reply": "要导入哪门课的题库？把课程名放在书名号里，例如：把题库文档导入《数据结构演示课》。",
            "confidence": 1.0,
            "reason": "题库文档导入：缺课程名",
        }
    tool = "question.import_document" if any(word in text for word in ("导入", "入库", "上传")) else "question.parse_document"
    return {
        "kind": "action",
        "agent": "course-builder",
        "tool": tool,
        "args": {"courseName": course},
        "confidence": 0.88,
        "reason": f"题库文档{'解析入库' if tool == 'question.import_document' else '预览'}：《{course}》",
    }


# ---------------------------------------------------------------------------
# 章节测验写操作 / 主观题批阅（与考试共用 chapter_quiz 表）
# ---------------------------------------------------------------------------
QUIZ_MANAGE_WORDS = ("章节测验", "小节测验", "随堂测验", "随堂测", "章节测试", "小节测试", "测验")
QUIZ_REVIEW_WORDS = ("批改", "批阅", "阅卷", "打分", "评分", "待批改", "主观题")


def _quiz_title(text: str, course: str | None = None) -> str | None:
    marks = [m.group(1).strip() for m in re.finditer(r"《([^》]{1,200})》", text)]
    if not marks:
        return None
    # 优先取最后一个：测验 / 章节标题通常出现在句子末尾（「在《课》的《小节》下建章节测验《标题》」）
    last = marks[-1].strip()
    if last and last != course and any(word in last for word in ("测验", "测试", "卷", "小测")):
        return last
    # 退而求其次：第一个不等于 course 的书名号
    for mark in marks:
        if mark and mark != course:
            return mark
    return None


def extract_quiz_manage_request(text: str) -> dict[str, Any] | None:
    is_quiz = any(word in text for word in QUIZ_MANAGE_WORDS)
    is_exam_review = "考试" in text and any(word in text for word in QUIZ_REVIEW_WORDS)
    # 「待批改 / 主观题」+ 答卷 / 测验，也是批阅意图（不能只说「考试」才算）
    is_review = (
        "待批改" in text
        or "待批阅" in text
        or ("主观题" in text and "作业" not in text)
        or ("批改" in text and any(word in text for word in ("答卷", "测验", "作答")))
        # 「给考试答卷 12 打 8 分」：没有“批改”字样，但答卷 + 分数就是批阅
        or ("答卷" in text and re.search(r"\d{1,3}\s*分", text) is not None)
    )
    # 阅卷 / 批阅是明确的批阅意图（extract_exam_edit_request 也把这两种让给这里）；
    # 裸「批改」只在这种情况收：带课程书名号，且没说作业 / 实验报告 / 课件，
    # 否则「批改作业《X》」会被抢走、或掉进第二段模板猜成「教案」。
    is_review_intent = (
        is_review
        or is_exam_review
        or any(word in text for word in ("批阅", "阅卷"))
        or (
            "批改" in text
            and "作业" not in text
            and not any(word in text for word in ("实验报告", "报告", "课件"))
            and re.search(r"《[^》]{1,200}》", text) is not None
        )
    )
    if not is_quiz and not is_review_intent:
        return None
    # 纯只读的章节测验列表仍交给 quiz.list 规则（「有章节测验吗」也是只读）
    read_only = any(word in text for word in ("哪些", "列表", "看看", "有没有", "多少", "吗", "？", "?"))
    if read_only and not any(
        word in text
        for word in QUIZ_REVIEW_WORDS + ("创建", "新建", "建", "发布", "归档", "删除", "修改", "改")
    ):
        return None

    course = _course_name_or_none(text)
    title = _quiz_title(text, course)
    # 只有一个书名号、且它明显是测验 / 考试标题（如「发布章节测验《第 2 章测验》」）时，
    # 别把它当成课程名，否则会变成「缺标题」。
    if not title:
        marks = [m.group(1).strip() for m in re.finditer(r"《([^》]{1,200})》", text)]
        if len(marks) == 1 and any(
            word in marks[0] for word in ("测验", "测试", "考试", "试卷", "卷")
        ):
            title = marks[0]
            if course == title:
                course = None

    if is_review_intent:
        # 单一书名号**本身像测验 / 考试标题**时，它不是课程名；
        # 但「批改《数据结构演示课》的考试答卷」里的书名号是课程，
        # 不能因为句尾出现「考试」就把课程名抹掉（否则会误报缺课程）。
        marks = [m.group(1).strip() for m in re.finditer(r"《([^》]{1,200})》", text)]
        single = marks[0] if len(marks) == 1 else None
        if (
            single
            and any(word in single for word in ("测验", "测试", "考试", "试卷", "卷"))
            and "课程" not in text
            and "这门课" not in text
        ):
            course = None
        if not course:
            return {
                "kind": "clarify",
                "reply": "要看哪门课的待批改答卷？把课程名放在书名号里，例如：《数据结构演示课》有哪些待批改的主观题。",
                "confidence": 1.0,
                "reason": "测验批阅：缺课程名",
            }
        answer_match = re.search(r"(?:答卷|作答|答题记录|answer)\s*(?:id|ID|编号)?\s*[:：#]?\s*(\d{1,10})", text)
        score_match = re.search(r"(\d{1,3})\s*分", text)
        if answer_match and score_match:
            args: dict[str, Any] = {
                "courseName": course,
                "answerId": int(answer_match.group(1)),
                "score": int(score_match.group(1)),
            }
            comment = re.search(r"(?:评语|意见|备注)\s*(?:是|为|：|:)\s*([^。；;]{1,300})", text)
            if comment:
                args["comment"] = comment.group(1).strip()
            return {
                "kind": "action",
                "agent": "course-builder",
                "tool": "quiz.review_answer",
                "args": args,
                "confidence": 0.9,
                "reason": "测验 / 考试主观题批阅：按答卷 id 打分",
            }
        return {
            "kind": "action",
            "agent": "course-builder",
            "tool": "quiz.review_pending",
            "args": {"courseName": course},
            "confidence": 0.88,
            "reason": f"待批改主观题：《{course}》的章节测验 / 考试答卷",
        }

    if any(word in text for word in ("删除", "删掉", "移除")):
        if not title:
            return {
                "kind": "clarify",
                "reply": "要删哪场章节测验？把测验标题放在书名号里，例如：删除《数据结构演示课》的章节测验《第 2 章测验》。",
                "confidence": 1.0,
                "reason": "章节测验删除：缺标题",
            }
        return {
            "kind": "action",
            "agent": "course-builder",
            "tool": "quiz.delete",
            "args": {"courseName": course, "quizTitle": title},
            "confidence": 0.9,
            "reason": f"删除章节测验《{title}》（R3）",
        }

    if "归档" in text:
        if not title:
            return {
                "kind": "clarify",
                "reply": "要归档哪场章节测验？把测验标题放在书名号里。",
                "confidence": 1.0,
                "reason": "章节测验归档：缺标题",
            }
        return {
            "kind": "action",
            "agent": "course-builder",
            "tool": "quiz.archive",
            "args": {"courseName": course, "quizTitle": title},
            "confidence": 0.9,
            "reason": f"归档章节测验《{title}》",
        }

    if "发布" in text:
        if not title:
            return {
                "kind": "clarify",
                "reply": "要发布哪场章节测验？把测验标题放在书名号里。",
                "confidence": 1.0,
                "reason": "章节测验发布：缺标题",
            }
        return {
            "kind": "action",
            "agent": "course-builder",
            "tool": "quiz.publish",
            "args": {"courseName": course, "quizTitle": title},
            "confidence": 0.9,
            "reason": f"发布章节测验《{title}》",
        }

    if any(word in text for word in ("修改", "编辑", "调整")) or re.search(r"改成|改为", text):
        if not title:
            return {
                "kind": "clarify",
                "reply": "要改哪场章节测验？把测验标题放在书名号里。",
                "confidence": 1.0,
                "reason": "章节测验修改：缺标题",
            }
        args = {"courseName": course, "quizTitle": title}
        total = re.search(r"(?:总分|满分)\s*(?:改成|改为|设为|为|是|：)?\s*(\d{1,3})", text)
        if total:
            args["totalScore"] = int(total.group(1))
        duration = re.search(r"(?:时长|答题时间|考试时间)\s*(?:改成|改为|设为|为|是|：)?\s*(\d{1,3})\s*分钟", text)
        if duration:
            args["durationMinutes"] = int(duration.group(1))
        limit = re.search(r"(?:次数|提交次数)\s*(?:改成|改为|设为|为|是|：)?\s*(\d{1,2})", text)
        if limit:
            args["attemptLimit"] = int(limit.group(1))
        if not any(key in args for key in ("totalScore", "durationMinutes", "attemptLimit")):
            return {
                "kind": "clarify",
                "reply": "要把章节测验改成什么？例如：把《第 2 章测验》的时长改成 40 分钟。",
                "confidence": 1.0,
                "reason": "章节测验修改：缺要改的字段",
            }
        return {
            "kind": "action",
            "agent": "course-builder",
            "tool": "quiz.update",
            "args": args,
            "confidence": 0.88,
            "reason": f"修改章节测验《{title}》",
        }

    # 创建
    if not title:
        return {
            "kind": "clarify",
            "reply": "要给哪门课建章节测验？把课程名和测验标题放在书名号里，例如：在《数据结构演示课》建章节测验《第 2 章测验》。",
            "confidence": 1.0,
            "reason": "章节测验创建：缺标题",
        }
    if not course:
        return {
            "kind": "clarify",
            "reply": "章节测验要挂在某门课程的小节下。要建哪门课的测验？例如：在《数据结构演示课》建章节测验《第 2 章测验》。",
            "confidence": 1.0,
            "reason": "章节测验创建：缺课程名",
        }
    args = {"courseName": course, "title": title}
    total = re.search(r"(?:总分|满分)\s*(?:是|为|：|:)?\s*(\d{1,3})", text)
    if total:
        args["totalScore"] = int(total.group(1))
    duration = re.search(r"(?:时长|答题时间|考试时间)\s*(?:是|为|：|:)?\s*(\d{1,3})\s*分钟", text)
    if duration:
        args["durationMinutes"] = int(duration.group(1))
    limit = re.search(r"(?:次数|提交次数)\s*(?:是|为|：|:)?\s*(\d{1,2})", text)
    if limit:
        args["attemptLimit"] = int(limit.group(1))
    section = re.search(r"《([^》]{1,30})》\s*小节", text)
    if section:
        args["sectionTitle"] = section.group(1).strip()
    else:
        section = re.search(r"(?:第\s*[0-9一二三四五六七八九十]+\s*[章节]|[^\s，。；;]{1,30}\s*小节)", text)
        if section:
            args["sectionTitle"] = section.group(0).strip()
    return {
        "kind": "action",
        "agent": "course-builder",
        "tool": "quiz.create",
        "args": args,
        "confidence": 0.86,
        "reason": f"创建章节测验《{title}》",
    }


# ---------------------------------------------------------------------------
# 作业批量给分 / 催交
# ---------------------------------------------------------------------------
def extract_assignment_bulk_request(text: str) -> dict[str, Any] | None:
    if "作业" not in text:
        return None
    title = extract_assignment_title(text)
    course = extract_course_name(text)
    # 只写了一个书名号时，它其实是作业标题（「催一下作业《实验一》」），不能当课程名
    if title and course == title:
        course = None

    # 「催一下 / 催催」和「催交 / 提醒」都算催交；只提醒未提交的学生。
    if "催" in text or ("提醒" in text and any(word in text for word in ("没交", "未交", "提交", "学生", "交作业"))):
        if not title:
            return {
                "kind": "clarify",
                "reply": "要催交哪份作业？把作业标题放在书名号里，例如：催交作业《实验一》里还没交的学生。",
                "confidence": 1.0,
                "reason": "作业催交：缺作业标题",
            }
        args: dict[str, Any] = {"assignmentTitle": title}
        if course:
            args["courseName"] = course
        return {
            "kind": "action",
            "agent": "assignment-builder",
            "tool": "assignment.remind",
            "args": args,
            "confidence": 0.9,
            "reason": f"作业催交《{title}》（只提醒未提交学生）",
        }

    batch = any(word in text for word in ("批量", "全部", "所有", "都打", "统一")) or bool(
        re.search(r"打\s*\d{1,3}\s*分", text)
    )
    if batch and (
        any(word in text for word in ("给分", "打分", "评分", "批改"))
        or re.search(r"打\s*\d{1,3}\s*分", text)
    ):
        score_match = re.search(r"(\d{1,3})\s*分", text)
        if not title:
            return {
                "kind": "clarify",
                "reply": "要给哪份作业批量打分？把作业标题放在书名号里，例如：给作业《实验一》所有提交都打 80 分。",
                "confidence": 1.0,
                "reason": "作业批量给分：缺作业标题",
            }
        if not score_match:
            return {
                "kind": "clarify",
                "reply": "批量打多少分？例如：给作业《实验一》所有提交都打 80 分。",
                "confidence": 1.0,
                "reason": "作业批量给分：缺分数",
            }
        args = {"assignmentTitle": title, "score": int(score_match.group(1))}
        if course:
            args["courseName"] = course
        comment = re.search(r"(?:评语|意见)\s*(?:是|为|：|:)\s*([^。；;]{1,300})", text)
        if comment:
            args["comment"] = comment.group(1).strip()
        return {
            "kind": "action",
            "agent": "assignment-builder",
            "tool": "assignment.batch_review",
            "args": args,
            "confidence": 0.88,
            "reason": f"作业批量给分《{title}》：统一 {args['score']} 分",
        }
    return None


def extract_class_request(text: str) -> dict[str, Any] | None:
    """班级 / 学生的只读意图。写操作、跨域词一律不接，交给前面的 extract_class_write_request。"""
    if not any(word in text for word in CLASS_WORDS):
        return None
    if any(word in text for word in CLASS_WRITE_WORDS):
        return None
    if any(word in text for word in CLASS_OTHER_DOMAINS):
        return None

    name = extract_class_name(text)

    if not name and any(
        word in text
        for word in ("多少学生", "学生总数", "我的学生", "所有学生", "名下", "我有哪些学生", "哪几个学生")
    ):
        return {
            "kind": "action",
            "agent": "class-builder",
            "tool": "student.list",
            "args": {},
            "confidence": 0.85,
            "reason": "班级学生域：我名下的学生",
        }

    if "名单" in text or "学生" in text:
        if not name:
            return {
                "kind": "clarify",
                "reply": "要查哪个班的学生？例如：数据结构演示课那个班的学生名单。",
                "confidence": 1.0,
            }
        return {
            "kind": "action",
            "agent": "class-builder",
            "tool": "class.students",
            "args": {"className": name},
            "confidence": 0.86,
            "reason": f"班级学生域：{name} 的学生名单",
        }

    if "详情" in text or "概况" in text or "信息" in text:
        if not name:
            return {
                "kind": "clarify",
                "reply": "要看哪个班的详情？例如：数据结构演示课那个班的详情。",
                "confidence": 1.0,
            }
        return {
            "kind": "action",
            "agent": "class-builder",
            "tool": "class.detail",
            "args": {"className": name},
            "confidence": 0.84,
            "reason": f"班级学生域：{name} 的班级详情",
        }

    if any(word in text for word in ("哪些", "列表", "我的班", "带的班", "所有班级", "教学班")):
        return {
            "kind": "action",
            "agent": "class-builder",
            "tool": "class.list",
            "args": {},
            "confidence": 0.85,
            "reason": "班级学生域：我的教学班列表",
        }
    return None


ATTACHMENT_WORDS = ("课件", "附件", "上传", "传")
ATTACHMENT_COURSE_PATTERNS = (
    re.compile(r"(?:(?:传到|挂到|放到|加到)|(?:上传|传)(?:课件|附件)?到)\s*《?([^》，。！？的\s]{1,30})》?"),
)


def extract_attachment_request(text: str, file_names: list[str] | None) -> dict[str, Any] | None:
    """带附件的一句话：文件名就是标题，课程名可以只说一半。"""
    if not file_names:
        return None
    if not any(w in text for w in ATTACHMENT_WORDS):
        return None
    # 课程资源（AI 知识库）上传走 ai-resource.upload，别按课件处理。
    if "课程资源" in text or "知识库" in text:
        return None

    # 课程名：优先取「不像文件名」的那个书名号（同一句里通常课程在前、文件在后，
    # 也可能反过来："上传课件《第1章.pdf》到《数据结构演示课》"），取最后一个候选。
    names = [m.group(1).strip() for m in re.finditer(r"《([^》]{1,60})》", text)]
    file_like = set(file_names or [])
    candidates = [
        n
        for n in names
        if n not in file_like
        and n not in NOT_COURSE_NAMES
        and not re.search(r"\.[A-Za-z0-9]{1,5}$", n)
    ]
    course = candidates[-1] if candidates else extract_course_name(text)
    if not course:
        for pattern in ATTACHMENT_COURSE_PATTERNS:
            match = pattern.search(text)
            if match:
                course = _clean_course_name(match.group(1))
                break
    # 认成文件名了就当作没认出来，反问课程名，别拿文件去撞课程。
    if course and (course in file_like or re.search(r"\.[A-Za-z0-9]{1,5}$", course)):
        course = None
    if not course or course in NOT_COURSE_NAMES:
        return {
            "kind": "clarify",
            "reply": f"文件收到了（{file_names[0]}），但要挂到哪门课？例如：在《操作系统原理》下上传课件。",
            "confidence": 1.0,
        }
    return {
        "kind": "action",
        "agent": "course-builder",
        "tool": "courseware.create",
        "args": {"courseName": course, "title": file_names[0]},
        "confidence": 0.9,
        "reason": "带附件的课件上传：先上传文件，再建课件记录",
        "attachment": True,
    }


def extract_courseware_delete(text: str) -> dict[str, Any] | None:
    """删除课件（R3）：「删掉《X》里《Y》」「把《Y》从《X》里删了」。

    返回 {courseName, coursewareTitle}；缺任何一项返回 None。
    """
    write = any(w in text for w in ("删", "删除", "移除", "去掉", "撤掉"))
    if not write:
        return None
    # 只有明确写“课件”或者带书名号才接，避免“删掉《X》”被误判成删除课件
    has_courseware_word = "课件" in text
    marks: list[str] = []
    for pattern in NAME_PATTERNS[:4]:
        for m in pattern.finditer(text):
            marks.append(m.group(1).strip())
        if len(marks) >= 2:
            break
    if not has_courseware_word and len(marks) < 2:
        return None
    course: str | None = None
    title: str | None = None
    # 把《Y》从《X》里删了：Y 是课件，X 是课程
    m = re.search(r"把《([^》]+)》从《([^》]+)》", text)
    if m:
        title, course = m.group(1).strip(), m.group(2).strip()
    # 删掉《X》里《Y》 / 《X》里《Y》（带“课件”上下文）：X 是课程，Y 是课件
    if course is None and len(marks) >= 2:
        course, title = marks[0], marks[1]
    if title is None:
        for pattern in (
            re.compile(r"(?:删|删除|移除|去掉)\s*(?:掉|了)?\s*课件\s*[:：]?\s*《([^》]+)》"),
            re.compile(r"课件\s*[:：]\s*《([^》]+)》"),
        ):
            m = pattern.search(text)
            if m:
                title = m.group(1).strip()
                break
    if course is None and title is not None:
        # 避免“删掉课件《X.pdf》”里的 X 被当课程名
        course = extract_course_name(text)
        if course == title:
            course = None
    if not course or not title or course == title:
        return None
    return {"courseName": course, "coursewareTitle": title}


def extract_courseware_download(text: str) -> dict[str, Any] | None:
    """下载课件原文件：「下载《X》里《Y》的原文件」「给我《Y》课件的下载链接」。"""
    if not ("下载" in text or "原文件" in text or "源文件" in text):
        return None
    if any(w in text for w in ("删", "删除", "移除", "上传", "课件列表")):
        return None
    marks: list[str] = []
    for pattern in NAME_PATTERNS[:4]:
        for m in pattern.finditer(text):
            marks.append(m.group(1).strip())
        if len(marks) >= 2:
            break
    if "课件" not in text and len(marks) < 2:
        return None
    course: str | None = None
    title: str | None = None
    m = re.search(r"下载\s*《([^》]+)》\s*(?:里|中)?\s*《([^》]+)》", text)
    if m:
        course, title = m.group(1).strip(), m.group(2).strip()
    if course is None and len(marks) >= 2:
        course, title = marks[0], marks[1]
    if title is None:
        for pattern in (
            re.compile(r"课件\s*[:：]?\s*《([^》]+)》"),
            re.compile(r"下载\s*(?:课件\s*)?《([^》]+)》"),
        ):
            m = pattern.search(text)
            if m:
                title = m.group(1).strip()
                break
    if course is None and title is not None:
        course = extract_course_name(text)
        if course == title:
            course = None
    if not course or not title or course == title:
        return None
    return {"courseName": course, "coursewareTitle": title}


# ---------------------------------------------------------------------------
# 学生端意图（只读）：错题 / 学情 / 学习规划 / 题库自测 / 我的课程作业考试
# ---------------------------------------------------------------------------
_STUDENT_COURSE_NOISE = frozenset(
    {
        "我", "我的", "我们", "最近", "刚才", "上面", "所有", "全部", "这些", "那些",
        "这门", "那门", "这门课", "那门课", "课程", "错题", "学情", "练习", "考试",
        "题库", "作业", "成绩", "薄弱", "薄弱点", "自测", "复习", "规划", "计划",
    }
)

STUDENT_PLAN_WORDS = (
    "学习规划", "复习计划", "复习规划", "学习计划", "规划", "计划", "薄弱", "薄弱点",
    "学情", "学习报告", "学习情况", "怎么复习", "复习建议", "学习建议", "怎么学",
)
STUDENT_PRACTICE_WORDS = (
    "自测", "给我出题", "出题", "出几道", "练习卷", "试卷", "考考我", "刷题",
    "做几道", "做题", "小测", "测试一下", "给自己布置", "来几道",
)
STUDENT_ATTEMPT_WORDS = ("练习记录", "答题记录", "做题记录", "做过哪些题", "练习情况", "答题情况")
STUDENT_FAVORITE_LIST_WORDS = ("我的收藏", "收藏夹", "收藏列表", "我收藏的", "收藏了哪些")


def _student_question_ref(
    text: str, course_hint: str | None = None
) -> tuple[str | None, str | None, int | None]:
    """学生题目标识：返回 (课程名, 题目标题, 第 N 题)。

    「收藏《课程》第 3 题」里的书名号是课程；「收藏《冒泡排序》这道题」里的
    书名号是题目。先认题目，再把剩下的书名号当课程，避免把题目标题误当课程名。
    """
    title: str | None = None
    for pattern in (
        r"题目\s*《([^》]{1,80})》",
        r"(?:里的|中的|里面的)\s*《([^》]{1,80})》",
        r"《([^》]{1,80})》\s*(?:这|那)?(?:一)?道?题",
    ):
        match = re.search(pattern, text)
        if match:
            title = match.group(1).strip()
            break
    marks = [m.group(1).strip() for m in re.finditer(r"《([^》]{1,80})》", text)]
    course = course_hint
    if title:
        course = next((mark for mark in marks if mark != title), None)
    elif marks:
        course = marks[0]
    number_match = re.search(r"第\s*(\d{1,3})\s*题", text)
    number = int(number_match.group(1)) if number_match else None
    return course, title, number


def _student_practice_answer(text: str) -> str | None:
    """学生自测作答内容：冒号后、或「答案是 / 作答是 / 回答是」后的原文。"""
    match = re.search(r"(?:答案|作答|回答)\s*(?:是|为|：|:)\s*(.+)$", text, re.S)
    if match:
        return match.group(1).strip() or None
    match = re.search(r"[：:]\s*(.+)$", text, re.S)
    if match:
        return match.group(1).strip() or None
    return None


def _student_course_name(text: str) -> str | None:
    """学生口语里的课程名：优先书名号，其次「X 的错题 / X 这门课」。"""
    name = extract_course_name(text)
    if name:
        return name
    patterns = (
        re.compile(
            r"([\u4e00-\u9fff\w]{2,30})\s*(?:这门课|课程)\s*的?\s*"
            r"(?:错题|学情|薄弱|自测|练习|考试|题库|成绩|作业)"
        ),
        re.compile(
            r"([\u4e00-\u9fff\w]{2,30})\s*的\s*"
            r"(?:错题|学情|薄弱点?|自测|练习卷|考试|题库|成绩|作业)"
        ),
    )
    for pattern in patterns:
        match = pattern.search(text)
        if not match:
            continue
        candidate = match.group(1).strip()
        # 只去掉口语前缀；不能像课程域那样去掉结尾的"课"，
        # 否则《数据结构演示课》会被截成《数据结构演示》。
        candidate = re.sub(
            r"^(?:在|把|给|帮|请|对|从|为|将|拿|用|我|根据|总结|看看|查一下|查查|查询|打开)+",
            "",
            candidate,
        ).strip()
        if not candidate or candidate in NOT_COURSE_NAMES or candidate in _STUDENT_COURSE_NOISE:
            continue
        if any(word in candidate for word in ("我", "帮", "请", "总结", "根据", "最近", "所有", "哪些", "一下", "这门", "那门")):
            continue
        return candidate
    return None


def _student_count(text: str) -> int | None:
    """自测题数量：「5 道」「来三道」。"""
    match = re.search(r"(\d{1,2})\s*(?:道|题)", text)
    if match:
        return max(1, min(int(match.group(1)), 20))
    chinese = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
    match = re.search(r"([一两二三四五六七八九十])\s*(?:道|题)", text)
    if match:
        return chinese.get(match.group(1))
    return None


def _student_body(text: str) -> str | None:
    """学生提交内容：冒号后面的正文（作业正文 / 考试答案）。"""
    match = re.search(r"[：:]\s*(.+)$", text, re.S)
    if not match:
        return None
    body = re.sub(
        r"^(?:作业内容|作业正文|正文|内容|答案|我的答案|作答)\s*(?:是|为)\s*",
        "",
        match.group(1).strip(),
    ).strip()
    return body or None


def _student_exam_answers(text: str) -> str | None:
    """考试答案原文：形如「1.A 2.B 3.对」或「1:A,2:B」。"""
    match = re.search(r"(?:答案|作答)\s*(?:是|为|：|:)\s*(.+)$", text, re.S)
    if match:
        return match.group(1).strip()
    match = re.search(r"[：:]\s*(.+)$", text, re.S)
    if match and re.search(r"\d\s*[.、:：)]\s*\S", match.group(1)):
        return match.group(1).strip()
    return None


def extract_student_request(text: str) -> dict[str, Any] | None:
    """学生端规则路由：只读学情 + 学生本人提交（作业 / 考试答卷）。"""
    course = _student_course_name(text)
    course_args = {"courseName": course} if course else {}

    # ---- 学生本人提交（R2）：必须先于只读分支，否则「提交作业」会被当成查看作业列表 ----
    if "作业" in text and any(word in text for word in ("提交", "交作业", "交一下", "交一份")):
        if not any(word in text for word in ("提交记录", "提交情况", "谁交了", "没交", "未交", "待批改")):
            title = extract_assignment_title(text, course)
            if not title:
                return {
                    "kind": "clarify",
                    "reply": "要交哪份作业？把作业标题放在书名号里，例如：提交作业《实验一》：这是我的实验报告。",
                    "confidence": 1.0,
                    "reason": "学生提交作业：缺作业标题",
                }
            body = _student_body(text)
            if not body:
                return {
                    "kind": "clarify",
                    "reply": f"作业《{title}》要提交什么内容？在冒号后面写正文，例如：提交作业《{title}》：我的实验结论是……",
                    "confidence": 1.0,
                    "reason": "学生提交作业：缺正文",
                }
            args: dict[str, Any] = {"assignmentTitle": title, "content": body}
            if course:
                args["courseName"] = course
            return {
                "kind": "action",
                "agent": "student-diagnosis",
                "tool": "student.submit_assignment",
                "args": args,
                "confidence": 0.9,
                "reason": f"学生提交作业《{title}》（R2）",
            }

    if "考试" in text and any(word in text for word in ("开始考试", "开始做", "开考", "提交考试", "交卷", "提交答卷", "交卷子")):
        title = _quiz_title(text, course)
        if not title:
            return {
                "kind": "clarify",
                "reply": "是哪一场考试？把考试标题放在书名号里，例如：开始考试《期中考试》。",
                "confidence": 1.0,
                "reason": "学生考试：缺考试标题",
            }
        start_args: dict[str, Any] = {"examTitle": title}
        if course:
            start_args["courseName"] = course
        is_submit = any(word in text for word in ("提交", "交卷"))
        if not is_submit:
            return {
                "kind": "action",
                "agent": "student-diagnosis",
                "tool": "student.exam_start",
                "args": start_args,
                "confidence": 0.9,
                "reason": f"学生开始考试《{title}》",
            }
        answers = _student_exam_answers(text)
        if not answers:
            return {
                "kind": "clarify",
                "reply": (
                    f"考试《{title}》的答案还没给。按题号写答案，例如：提交考试《{title}》：1.A 2.B 3.对。"
                    "不确定题号可以先说「开始考试《" + title + "》」看题目。"
                ),
                "confidence": 1.0,
                "reason": "学生提交考试：缺答案",
            }
        return {
            "kind": "action",
            "agent": "student-diagnosis",
            "tool": "student.exam_start",
            "args": start_args,
            "steps": [
                {"tool": "student.exam_start", "args": dict(start_args)},
                {
                    "tool": "student.exam_submit",
                    "args": {"_defer_attempt": True, "answerText": answers, "examTitle": title},
                },
            ],
            "confidence": 0.88,
            "reason": f"学生提交考试《{title}》：先开始答卷，再按题号提交答案",
        }

    # ---- 收藏 / 取消收藏 / 我的收藏（学生本人，R1 / R0）----
    if "收藏" in text:
        ref_course, ref_title, ref_number = _student_question_ref(text, course)
        fav_args: dict[str, Any] = {}
        if ref_course:
            fav_args["courseName"] = ref_course
        if ref_title:
            fav_args["questionTitle"] = ref_title
        if ref_number:
            fav_args["questionNumber"] = ref_number
        is_cancel = any(word in text for word in ("取消收藏", "取消", "删掉收藏", "移除收藏", "不收藏"))
        is_list = any(word in text for word in STUDENT_FAVORITE_LIST_WORDS)
        if is_list and not ref_title and not ref_number:
            if not ref_course:
                return {
                    "kind": "clarify",
                    "reply": "要看哪门课的收藏？例如：看看《数据结构演示课》的我的收藏。",
                    "confidence": 1.0,
                    "reason": "学生收藏列表：缺课程名",
                }
            return {
                "kind": "action",
                "agent": "student-diagnosis",
                "tool": "student.favorites",
                "args": fav_args,
                "confidence": 0.9,
                "reason": "学生查看课程收藏题目",
            }
        if not ref_title and not ref_number:
            return {
                "kind": "clarify",
                "reply": "要收藏哪道题？说课程 + 第 N 题，或者题目名称，例如：收藏《数据结构演示课》第 3 题。",
                "confidence": 1.0,
                "reason": "学生收藏：缺题目",
            }
        return {
            "kind": "action",
            "agent": "student-diagnosis",
            "tool": "student.unfavorite" if is_cancel else "student.favorite",
            "args": fav_args,
            "confidence": 0.9,
            "reason": ("学生取消收藏题目" if is_cancel else "学生收藏题目"),
        }

    # ---- 学生自测作答（R2）：必须排在「出题 / 做题」之前，否则「作答第 3 题」会被当成出卷 ----
    if any(word in text for word in ("作答", "提交答案", "提交练习")):
        ref_course, ref_title, ref_number = _student_question_ref(text, course)
        if not ref_title and not ref_number:
            return {
                "kind": "clarify",
                "reply": "要作答哪道题？说课程 + 第 N 题，或者题目名称，例如：作答《数据结构演示课》第 3 题：B。",
                "confidence": 1.0,
                "reason": "学生作答：缺题目",
            }
        answer = _student_practice_answer(text)
        if not answer:
            return {
                "kind": "clarify",
                "reply": "这道题的答案是什么？在冒号后面写，例如：作答《数据结构演示课》第 3 题：B。",
                "confidence": 1.0,
                "reason": "学生作答：缺答案",
            }
        practice_args: dict[str, Any] = {"answer": answer}
        if ref_course:
            practice_args["courseName"] = ref_course
        if ref_title:
            practice_args["questionTitle"] = ref_title
        if ref_number:
            practice_args["questionNumber"] = ref_number
        return {
            "kind": "action",
            "agent": "student-diagnosis",
            "tool": "student.submit_practice",
            "args": practice_args,
            "confidence": 0.88,
            "reason": "学生作答题库题目（客观题自动判分）",
        }

    if any(word in text for word in STUDENT_PLAN_WORDS):
        return {
            "kind": "action",
            "agent": "student-diagnosis",
            "tool": "student.study_report",
            "args": dict(course_args),
            "confidence": 0.9,
            "reason": "学生学情：练习正确率 / 薄弱章节 / 复习建议",
        }

    # 自测优先于「错题总结」：像「根据错题给我出一套练习卷」要出卷，不是只列错题。
    wants_practice = any(word in text for word in STUDENT_PRACTICE_WORDS) or bool(
        re.search(r"(?:来|出|做)\s*[一两二三四五六七八九十\d]+\s*(?:道|题)", text)
    )
    if wants_practice:
        args = dict(course_args)
        count = _student_count(text)
        if count:
            args["count"] = count
        if any(word in text for word in ("错题", "薄弱", "不会", "没掌握")):
            args["focus"] = "weak"
        return {
            "kind": "action",
            "agent": "student-practice",
            "tool": "student.practice_paper",
            "args": args,
            "confidence": 0.9,
            "reason": "学生自测卷：从已发布题库抽客观题（不写考试表）",
        }

    if "错题" in text:
        return {
            "kind": "action",
            "agent": "student-diagnosis",
            "tool": "student.mistakes",
            "args": dict(course_args),
            "confidence": 0.92,
            "reason": "学生错题总结（练习 + 测验 + 作业客观题）",
        }

    if any(word in text for word in STUDENT_ATTEMPT_WORDS):
        return {
            "kind": "action",
            "agent": "student-diagnosis",
            "tool": "student.attempts",
            "args": dict(course_args),
            "confidence": 0.88,
            "reason": "学生练习作答记录",
        }

    if "题库" in text:
        if not course:
            return {
                "kind": "clarify",
                "reply": "要看哪门课的题库？例如：《数据结构演示课》题库里有哪些题。",
                "confidence": 0.9,
            }
        return {
            "kind": "action",
            "agent": "student-diagnosis",
            "tool": "student.questions",
            "args": dict(course_args),
            "confidence": 0.88,
            "reason": "学生查看已发布题库",
        }

    if "作业" in text:
        return {
            "kind": "action",
            "agent": "student-diagnosis",
            "tool": "student.assignments",
            "args": {},
            "confidence": 0.88,
            "reason": "学生查看布置给自己的作业",
        }

    if any(word in text for word in ("考试", "成绩", "考了多少", "分数", "考得怎么样")):
        return {
            "kind": "action",
            "agent": "student-diagnosis",
            "tool": "student.exams",
            "args": dict(course_args),
            "confidence": 0.88,
            "reason": "学生查看已发布考试与最近得分",
        }

    if any(word in text for word in ("课程", "我学", "上课", "选了哪些课")):
        return {
            "kind": "action",
            "agent": "student-diagnosis",
            "tool": "student.courses",
            "args": {},
            "confidence": 0.9,
            "reason": "学生查看自己加入的课程",
        }
    return None


# ---- Bot 间交接（coordinate_bots）----
# 只在明确「让/派/交给 + XX机器人 + 任务」时命中；不依赖 @（@ 在 route 开头已被剥掉）。
_BOT_TARGET_RE = r"(.{2,12}?(?:机器人|助手|小助|[Bb][Oo][Tt])|.{2,8}?)(?=\s|[:：,，]|帮我|帮忙|替我|去|给|为|做|处理|写|查|生成|完成|梳理|整理|总结|$)"
_DELEGATE_RE = re.compile(
    r"^(?:请|让|叫|派|委托|交给|转给|把任务(?:书)?(?:交给|派给|转给))\s*" + _BOT_TARGET_RE
    + r"\s*(?:帮我|帮忙|替我|去|给|为|做|处理|写|查|生成|完成|梳理|整理|总结)?\s*[:：,，]?\s*(.*)$"
)


def extract_bot_delegate_request(text: str) -> dict[str, Any] | None:
    """识别「把自包含任务书交给另一个机器人」。

    目标 Bot 的名字交给 bot_handoff 解析（精确匹配，不猜）；任务书必须自包含，
    太短则反问。不会与群 @ 冲突（群 @ 在 route 开头已剥离，由 main.py 单独处理）。
    """
    m = _DELEGATE_RE.match((text or "").strip())
    if not m:
        return None
    target, task = m.group(1).strip(), m.group(2).strip()
    # 「请/让 X 查一下 / 有哪些 / 是什么」是直接用 X 对话，不是派任务书；
    # 只有明确"交给/派给/把任务交给"或带产出动词的才走交接。
    query_words = ("查一下", "查查", "看看", "有哪些", "是什么", "有没有", "多少", "谁", "在哪", "列一下", "告诉我")
    if not re.match(r"^(?:把任务|交给|转给|委托)", text) and any(w in task[:8] for w in query_words):
        return None
    if len(task) < 4:
        return {
            "kind": "clarify",
            "reply": f"要把什么任务交给「{target}」？请写一份自包含的任务书（目标、约束、需要的输入），它看不到我们前面的对话。",
            "confidence": 1.0,
            "reason": "Bot 交接：任务书不完整",
        }
    return {
        "kind": "action",
        "agent": "outer-builder",
        "tool": "bot.delegate",
        "args": {"targetBot": target, "task": task},
        "confidence": 0.84,
        "reason": f"Bot 交接：派任务书给「{target}」",
    }


_RELAY_RE = re.compile(
    r"^(?:请|让|叫)?\s*(.{2,10}?(?:机器人|助手|小助|[Bb][Oo][Tt])|.{2,8}?)"
    r"\s*(?:和|与|跟|、|,|，)\s*(.{2,10}?(?:机器人|助手|小助|[Bb][Oo][Tt])|.{2,8}?)"
    r"\s*(?:接力|协作|配合|依次|先后|串起来)"
    r"\s*(?:帮我|帮忙|替我|去|给|为|做|处理|写|查|生成|完成|梳理|整理|总结)?\s*[:：,，]?\s*(.*)$"
)


def extract_bot_relay_request(text: str) -> dict[str, Any] | None:
    """识别「Bot 之间的多 Agent 协作」：两个 Bot 接力/协作/配合做一件事。"""
    m = _RELAY_RE.match((text or "").strip())
    if not m:
        return None
    a, b, task = m.group(1).strip(), m.group(2).strip(), m.group(3).strip()
    if len(task) < 4:
        return {
            "kind": "clarify",
            "reply": f"要让「{a}」和「{b}」接力做什么？请写清任务目标与约束。",
            "confidence": 1.0,
            "reason": "Bot 接力：任务不完整",
        }
    return {
        "kind": "action",
        "agent": "outer-builder",
        "tool": "bot.relay",
        "args": {"chain": [a, b], "task": task},
        "confidence": 0.82,
        "reason": f"Bot 之间的多 Agent 协作：{a} → {b}",
    }


def route(message: str, attachment_names: list[str] | None = None, role: str | None = None) -> dict[str, Any]:
    text = (message or "").strip()

    # Bot 之间的多 Agent 协作：两个 Bot 接力/协作/配合，优先于单次交接
    relayed = extract_bot_relay_request(text)
    if relayed:
        return relayed

    # /reply <回答> 显式回答外循环内循环中断时模型提出的问题（方案/权限）
    if text.startswith("/reply"):
        reply = text[6:].strip()
        if not reply:
            return {"kind": "clarify",
                    "reply": "请写下你的回答，例如：/reply 就按简单版，发布前我确认。",
                    "confidence": 1.0}
        return {
            "kind": "action",
            "agent": "outer-builder",
            "tool": "outer.reply_to_human",
            "args": {"reply": reply},
            "confidence": 0.9,
            "reason": "外循环：回答内循环中断时模型提出的问题",
        }

    # /loop 显式启动外循环：/loop <目标> [--mode=batch|step] [--items=...] [--n=N] [--ratio=...]
    if text.startswith("/loop"):
        rest = text[5:].strip()
        mode = "STEP"
        m = re.search(r"--mode\s*=\s*(batch|step)", rest, re.I)
        if m:
            mode = "BATCH" if m.group(1).lower() == "batch" else "STEP"
        items: list[str] = []
        m = re.search(r"--items\s*=\s*(.+)", rest)
        if m:
            items = [x.strip() for x in re.split(r"[,，、;；]", m.group(1)) if x.strip()]
        strategy_parts: list[str] = []
        for flag in ("--ratio", "--n", "--course"):
            m = re.search(rf"{flag}\s*=\s*(\S+)", rest)
            if m:
                strategy_parts.append(f"{flag}: {m.group(1)}")
        title = re.sub(r"--\w+\s*=\s*\S+", "", rest).strip() or "外循环任务"
        # 去掉口语开头（"从现在开始，我想做一个 X" / "帮我写一份 X"）→ 用核心目标当标题
        _clean = re.sub(r"^(?:从现在开始[，,]?\s*)?(?:我想|我要|请(?:帮我)?|帮我|麻烦(?:帮我)?|帮我做|想)\s*"
                        r"(?:做(?:一个|一份|一套)?|写(?:一份|一套)?|生成(?:一份|一套|一个)?|出(?:一套|一份)?)?\s*", "", title)
        _clean = re.sub(r"^(?:一个|一份|一套)\s*", "", _clean).strip(" ，,。.！!~")
        if len(_clean) >= 2:
            title = _clean[:120]
        args: dict[str, Any] = {"title": title, "mode": mode}
        if items:
            args["items"] = items
        m = re.search(r"--n\s*=\s*(\d+)", rest)
        if m:
            args["count"] = int(m.group(1))
        if strategy_parts:
            args["strategy"] = "；".join(strategy_parts)
        return {
            "kind": "action",
            "agent": "outer-builder",
            "tool": "outer.task_start",
            "args": args,
            "confidence": 0.95,
            "reason": f"/loop 启动外循环（{mode}）",
        }
    # @mention 是「寻址」，不是意图内容。群聊里「@教学 找一道题」的 @ 前缀
    # 会让外循环 / 题库等正则失配，这里统一剥掉再识别（mention 本身由 main.py 处理）。
    text = re.sub(r"[@＠][^\s@＠]{1,30}\s*", "", text).strip()
    if not text:
        return {"kind": "help", "reply": HELP_TEXT, "confidence": 1.0}

    # 学生端：共用主 Agent 外壳，但只派发学生自己的子 Agent（student-diagnosis / student-practice）。
    # 教师规则一条都不走，避免学生误触建课、布置作业、批改等教师工具。
    if (role or "").strip().upper() == "STUDENT":
        student_request = extract_student_request(text)
        if student_request:
            return student_request
        return {
            "kind": "help",
            "reply": STUDENT_HELP_TEXT,
            "confidence": 0.6,
            "reason": "学生端只开通学习助手能力",
        }

    # Bot 交接：明确「让/派/交给 XX机器人 + 任务书」时优先派活，不走普通领域规则
    delegated = extract_bot_delegate_request(text)
    if delegated:
        return delegated

    # 生成课件内容（做/写/生成一份课件）：这是 AI 模板产出，不是「查已有课件」
    # 必须早于「X 的课件 → courseware.list」规则，否则「做一个安全与消防的课件」会被当成查课件。
    if re.match(r"^(?:那|就|你|先|然后|接着)?(?:帮我|请帮我|帮忙)?(?:做|生成|写|出|创建|弄)\s*(?:一个|一份|一套|个|份|门|套)?", text) and "课件" in text:
        topic_course = extract_course_name(text)
        return {
            "kind": "action",
            "agent": "workbench-builder",
            "tool": "workbench.ppt_outline",
            "args": {
                "message": text,
                "contextTitle": "课件大纲",
                **({"courseName": topic_course} if topic_course else {}),
            },
            "confidence": 0.86,
            "reason": "生成课件内容（课件大纲）",
        }

    # 外循环反馈修改：用户看完结果后提意见（「根据意见改一下刚才的卷子」「第3题换简单点」）
    # 域词拦截：题库/作业/考试里的「改第 2 题」归各自领域，不是外循环反馈
    _outer_feedback_domainblock = ("题库", "作业", "考试", "测验", "公告", "论坛")
    if not any(w in text for w in _outer_feedback_domainblock) and re.search(
        r"(根据意见|按意见|改一下刚才|刚才的.{0,8}(改|换|重做)|重新做|重做一份|再出一版|第\s*\d+\s*(题|项).{0,12}(换简单|换难|换一道))",
        text,
    ):
        seq_m = re.search(r"第\s*(\d+)\s*(?:题|项)", text)
        return {
            "kind": "action",
            "agent": "outer-builder",
            "tool": "outer.task_revise",
            "args": {
                "feedback": text,
                **({"seq": int(seq_m.group(1)) - 1} if seq_m else {}),
            },
            "confidence": 0.82,
            "reason": "外循环：按用户意见修改",
        }

    # 外循环（长期任务）：必须在教师域其他规则之前，避免「找一道题」被题库只读抢走
    outer = extract_outer_loop_request(text)
    if outer:
        return outer

    # 活动讨论 / 反馈（「给活动X发评论/提反馈」需早于论坛管理，避免活动评论被 forum 吃掉）
    # 活动讨论点赞 / 删除：必须早于发评论（路径参数是讨论 id，不是活动 id）。
    activity_discussion_action = extract_activity_discussion_action_request(text)
    if activity_discussion_action:
        return activity_discussion_action

    activity_engage = extract_activity_engage_request(text)
    if activity_engage:
        return activity_engage

    attachment = extract_attachment_request(text, attachment_names)
    if attachment:
        return attachment

    # 公告写操作（ADMIN）：必须在「删什么」兜底之前，否则「删除公告《旧通知》」会被截走。
    notice_write = extract_notice_write_request(text)
    if notice_write:
        return notice_write

    # 论坛评论审核 / 审核列表（ADMIN）：必须在帖子审核 / 置顶之前，
    # 否则「审核通过论坛评论 12」会被当成审核帖子。
    forum_comment_admin = extract_forum_comment_admin_request(text)
    if forum_comment_admin:
        return forum_comment_admin

    # 论坛管理 / 互动：审核 / 置顶 / 取消置顶 / 删帖 / 删评论 / 评论 / 点赞。
    # 同样必须早于「删什么」兜底，否则「删除论坛帖子《旧通知》」会被当成删课件。
    forum_manage = extract_forum_manage_request(text)
    if forum_manage:
        return forum_manage

    # 题库题目审核 / 归档（ADMIN）：必须早于题目级写操作和题库文档规则，
    # 否则「审核通过《X》题库第 2 题」会被「题库 + 审核」的旧反问截走。
    question_admin = extract_question_admin_request(text)
    if question_admin:
        return question_admin

    # 题库文档解析 / 导入：要先于题目级写操作和题库只读。
    question_document = extract_question_document_request(text)
    if question_document:
        return question_document

    # 题库主观题批阅：待批改列表 / 按作答记录打分。
    question_review = extract_question_review_request(text)
    if question_review:
        return question_review

    # 课程资源审核 / 重建索引（课程团队编辑者可用，R2）。
    ai_resource_review = extract_ai_resource_review_request(text)
    if ai_resource_review:
        return ai_resource_review

    # 章节测验写操作 / 主观题批阅：必须先于考试写（「发布章节测验」含「发布」会被当成发布考试）
    # 和考试改删（「批改考试答卷」要走测验批阅）。
    quiz_manage = extract_quiz_manage_request(text)
    if quiz_manage:
        return quiz_manage

    # 作业批量给分 / 催交：必须早于单条作业批改规则。
    assignment_bulk = extract_assignment_bulk_request(text)
    if assignment_bulk:
        return assignment_bulk

    # 改 / 删考试：exam.update / exam.delete（都只对草稿生效）。
    exam_edit = extract_exam_edit_request(text)
    if exam_edit:
        return exam_edit

    # 题库题目级写操作：加 / 改 / 删题（后端 TEACHER 权限）。必须排在"删课件兜底"之前，
    # 否则「删掉题库里的第 3 题」会被"要删什么？支持删课件"截走。
    question_write = extract_question_write_request(text)
    if question_write:
        return question_write
    question_read = extract_question_read_request(text)
    if question_read:
        return question_read

    # 工作台课表 / 值日写入（P3）：必须在「删」兜底之前，
    # 否则「把高一(3)班周一第1节的课删掉」会被"要删什么？支持删课件"截走。
    workbench_schedule = extract_workbench_schedule_request(text)
    if workbench_schedule:
        return workbench_schedule

    # 工作台自动排座：必须早于座位 / 成绩写入，否则「自动排座位」会被当成只读全景。
    workbench_seat_auto = extract_workbench_seat_auto_request(text)
    if workbench_seat_auto:
        return workbench_seat_auto

    # 工作台座位 / 成绩写入（P3 第二批）：同样必须在「删」兜底之前。
    workbench_record = extract_workbench_record_request(text)
    if workbench_record:
        return workbench_record

    # “删” + 没有“课件”也没两个书名号 → 反问，不落到章节/建课规则。
    # 例外：明确在说「工作台班级的学生」时，交给后面的工作台班级规则（R3）。
    _has_two_marks = len([m for p in NAME_PATTERNS[:1] for m in p.finditer(text)]) >= 2
    _workbench_student_op = "工作台" in text and any(w in text for w in ("学生", "同学"))
    _assignment_delete = "作业" in text and any(w in text for w in ("删", "删除", "移除", "撤掉"))
    _head = _instruction_head(text)
    if (
        any(w in _head for w in ("删", "删除", "移除", "撤掉"))
        and "课件" not in text
        and not _has_two_marks
        and not _workbench_student_op
        and not _assignment_delete
    ):
        # 分领域说清楚，别一律回答「支持删课件」
        if "学生" in text or ("班" in text and "移除" in text):
            return {
                "kind": "clarify",
                "reply": "要把学生从哪个班移出？例如：把张三从《数据结构演示课》的 1 班移出。",
                "confidence": 1.0,
            }
        if "课程" in text:
            return {
                "kind": "help",
                "reply": (
                    "课程没有删除功能，只能归档：说「归档课程《课程名》」，归档后学生看不到，"
                    "需要时再「恢复课程《课程名》」。"
                ),
                "confidence": 1.0,
            }
        if "章节" in text or "小节" in text:
            return {
                "kind": "help",
                "reply": (
                    "章节删除还没接：现在能删的是课件和题库题目；章节可以改名、调整顺序，"
                    "或者归档整门课程。"
                ),
                "confidence": 1.0,
            }
        return {
            "kind": "clarify",
            "reply": "要删什么？目前我支持删除课件。例如：删掉《操作系统原理》里的《第1章讲义.pdf》。",
            "confidence": 1.0,
        }

    # 课件原文件下载链接（只读）：必须在课件删除 / “删什么”兜底之前
    download = extract_courseware_download(text)
    if download:
        return {
            "kind": "action",
            "agent": "course-builder",
            "tool": "courseware.download_link",
            "args": download,
            "confidence": 0.84,
            "reason": "课件原文件下载链接（签名短链）",
        }
    if ("下载" in text or "原文件" in text or "源文件" in text) and "课件" in text:
        return {
            "kind": "clarify",
            "reply": "要下载哪个课件的原文件？说全课程名 + 课件标题，例如：下载《操作系统原理》里《第1章讲义.pdf》的原文件。",
            "confidence": 1.0,
        }

    # 课件删除（R3）：「删掉《X》里的《Y》」「把《Y》从《X》里删了」
    delete = extract_courseware_delete(text)
    if delete:
        return {
            "kind": "action",
            "agent": "course-builder",
            "tool": "courseware.delete",
            "args": delete,
            "confidence": 0.8,
            "reason": "课件删除（R3 两次确认 + 输入标题）",
        }

    # 写了“删”+“课件”但没有给出课程名 → 反问，不落到章节
    if (
        any(w in text for w in ("删", "删除", "移除", "撤掉"))
        and "课件" in text
        and extract_courseware_delete(text) is None
    ):
        return {
            "kind": "clarify",
            "reply": "要删哪个课程的课件？请带课程名 + 课件标题。例如：删掉《操作系统原理》里的《第1章讲义.pdf》。",
            "confidence": 1.0,
        }

    delete = extract_courseware_delete(text)
    if delete:
        return {
            "kind": "action",
            "agent": "course-builder",
            "tool": "courseware.delete",
            "args": delete,
            "confidence": 0.8,
            "reason": "课件删除（R3 两次确认 + 输入标题）",
        }

    if text.startswith("/建课") or text.startswith("/新建课程"):
        name = text.split(maxsplit=1)[1].strip() if " " in text else ""
        if not name:
            return {"kind": "clarify", "reply": "要建哪门课？例如：/建课 数据结构", "confidence": 1.0}
        return {
            "kind": "action",
            "agent": "course-builder",
            "tool": "course.create",
            "args": {"courseName": name.strip("《》")},
            "confidence": 1.0,
            "reason": "斜杠命令",
        }

    # 考试写操作（创建草稿 / 发布）：必须在成绩统计之前判断
    exam_write_request = extract_exam_write_request(text)
    if exam_write_request:
        return exam_write_request

    # 考试成绩统计（exam.results）：必须在 24 模板之前，
    # 否则「《X》的考试成绩统计 / 及格率 / 得分率」会被「试卷分析报告」「试卷讲评课」模板抢走。
    exam_results_request = extract_exam_results_request(text)
    if exam_results_request:
        return exam_results_request

    # 作业批改（P10）：批改/打分 + 提交情况。必须在 24 模板之前，
    # 否则「批改作业…评语…」会被「学科评语」模板抢走。
    review_request = extract_assignment_review_request(text)
    if review_request:
        return review_request

    # 教研任务（写 + 只读）：必须在 24 模板之前，否则「教研任务」会被「备课教案」模板抢走。
    research_write = extract_research_write_request(text)
    if research_write:
        return research_write
    research_read = extract_research_read_request(text)
    if research_read:
        return research_read
    # 教研成果查/评审（research.submissions / review_result，成果挂在任务下）
    research_results = extract_research_results_request(text)
    if research_results:
        return research_results

    # 论坛发帖（forum.create_post）：必须早于「24 模板」和「教研活动」规则，
    # 否则「论坛发帖…教研活动复盘」会被教研活动截走。
    forum_write = extract_forum_write_request(text)
    if forum_write:
        return forum_write

    # 课程资源上传（ai-resource.upload）：与「上传课件」严格分流（带课件/PPT 的直接返回 None）。
    ai_resource_write = extract_ai_resource_write_request(text)
    if ai_resource_write:
        return ai_resource_write

    # 论坛 / 课程资源只读：必须在「24 模板」和课程通用规则之前，
    # 否则「看看论坛的帖子」会落到 help、「《X》有哪些课程资源」会被课程列表抢走。
    forum_read = extract_forum_read_request(text)
    if forum_read:
        return forum_read
    ai_resource_read = extract_ai_resource_read_request(text)
    if ai_resource_read:
        return ai_resource_read

    # 教研活动写操作：创建 / 编辑 / 取消 / 归档（TEACHER 够用）。必须在教学班之前，
    # 否则「教研活动」里的「班」会被教学班规则抢走。
    a = extract_activity_write_request(text)
    if a:
        return a

    # 工作台 6 模板（P3）：比作业/课程规则更窄，先试；"分层作业"优先于"作业"
    workbench_request = extract_workbench_request(text)
    if workbench_request:
        return workbench_request

    # 工作台班级/学生（P8）：必须排在 24 个模板之后，避免抢「帮我写班会」；
    # 但要在 VTR 教学班规则之前，因为「工作台的高一(3)班」不是 /api/classes 的教学班。
    workbench_class = extract_workbench_class_request(text)
    if workbench_class:
        return workbench_class

    # 公告 / 系统消息（只读）：必须先于班级（"通知"）和课程（《X》有哪些…）规则
    notice_request = extract_notice_request(text)
    if notice_request:
        return notice_request

    # 考试 / 章节测验（只读）：必须先于"章节"规则，否则"章节测验"会被当成建章节
    exam_request = extract_exam_request(text)
    if exam_request:
        return exam_request

    # 我管理的课程（含已归档）：比归档 / 恢复动作更早，避免「已归档的课程有哪些」
    # 被当成「要归档哪门课」反问。
    course_manage = extract_course_manage_request(text)
    if course_manage:
        return course_manage

    # 跨域写编排：建课 + 章节 + 作业，一张确认卡；必须在作业/课程单域规则之前
    multi_write = extract_multi_write(text)
    if multi_write:
        return multi_write

    # 课程归档 / 恢复：必须显式说「课程」，且排在作业 / 班级规则之前，
    # 但让位给上面的跨域建课（「建课并归档」不在这里）。
    course_archive = extract_course_archive_request(text)
    if course_archive:
        return course_archive

    # 章节 / 考试的归档 / 恢复没有公开工具：明说没接，不让模板猜成「备课教案 / 班会」
    unsupported_archive = extract_unsupported_archive_request(text)
    if unsupported_archive:
        return unsupported_archive

    # 作业：在班级与课程规则之前，避免「班的作业」被班级规则挡掉或被课程名抢走
    assignment_request = extract_assignment_request(text)
    if assignment_request:
        return assignment_request

    # 班级 / 学生（写操作）：建 / 改 / 加学生 / 移除 / 归档。必须在只读之前判断
    class_write = extract_class_write_request(text, attachment_names)
    if class_write:
        return class_write

    # 班级 / 学生（只读）：必须在课程规则之前，「班的课程/学生」不能被课程名解析抢走
    class_request = extract_class_request(text)
    if class_request:
        return class_request

    # 跨域多步：主 Agent 拆解派发给多个子任务（A2 入口）
    # 必须在"章节"检查之前，否则"并加一章"会被误判成 chapter.create
    if "并" in text and ("章节" in text or "加一章" in text or "加两章" in text or "加三章" in text) and looks_like_course(text) and any(w in text for w in CREATE_COURSE_WORDS):
        course_name = extract_course_name(text)
        titles = extract_chapters(text)
        if course_name and titles:
            steps = [{"tool": "course.create", "args": {"courseName": course_name}}]
            steps += [
                {"tool": "chapter.create", "args": {"courseName": course_name, "chapterTitle": t}}
                for t in titles
            ]
            return {
                "kind": "action",
                "agent": "course-builder",
                "tool": "course.create",
                "args": {"courseName": course_name},
                "steps": steps,
                "confidence": 0.86,
                "reason": f"跨域多步：建课 + {len(titles)} 个章节，合并为一次确认",
            }

    # 动态扇出：先读课程列表，再按课程数展开（每门课一个节点）
    fanout = extract_fanout_request(text)
    if fanout:
        return {
            "kind": "action",
            "agent": "course-builder",
            "tool": "course.list",
            "args": {},
            "fanout": fanout,
            "confidence": 0.83,
            "reason": f"动态扇出：课程列表 → 每门课的{ '/'.join(p['label'] for p in fanout['parts']) }",
        }

    # 任务图：一句话要好几件只读结果（详情 / 章节 / 课件）→ 扇出并发 + 汇总
    dag_request = extract_dag_request(text)
    if dag_request:
        dag = dag_request["dag"]
        return {
            "kind": "action",
            "agent": "course-builder",
            "tool": dag[0]["tool"],
            "args": dag[0]["args"],
            "dag": dag,
            "confidence": 0.84,
            "reason": f"任务图：{len(dag) - 1} 个只读节点并发 + 1 个汇总节点",
        }

    # 只读聚合：一句话问两件事，两个查询可以并发跑（A3 并发派发入口）
    if "课件" in text and ("章节" in text or "章" in text) and not any(
        w in text for w in ("加", "建", "创建", "上传", "传", "删", "改")
    ):
        course = extract_course_name(text)
        if not course:
            m = re.search(r"在?\s*([\u4e00-\u9fff\w]{1,30}?)\s*(?:课程|课)\s*(下|下面|的)", text)
            if m:
                course = _clean_course_name(m.group(1))
        if course:
            return {
                "kind": "action",
                "agent": "course-builder",
                "tool": "chapter.list",
                "args": {"courseName": course},
                "steps": [
                    {"tool": "chapter.list", "args": {"courseName": course}},
                    {"tool": "courseware.list", "args": {"courseName": course}},
                ],
                "confidence": 0.82,
                "reason": "只读聚合：章节 + 课件并发查询",
            }

    # "我开了一门课 / 我开了哪些课 / 我开过哪些课 / 我开过的课 / 我建的课" 是查课程列表，不是建课。
    is_my_course_query = bool(
        (
            looks_like_course(text)
            and re.match(
                r"^我\s*[开建传设]\s*(了|过|的)?\s*(一门|一个|几门|门|个)?\s*课(程)?\s*(有哪些|哪些|有哪些课|的有哪些)?$",
                text,
            )
        )
        or re.match(r"^我\s*[开建传设]\s*(了|过)?\s*哪些?\s*课(程)?$", text) is not None
        or re.match(r"^我\s*[开建传设]\s*的\s*哪些?\s*课(程)?$", text) is not None
        or re.match(r"^我\s*[开建传设]过\s*的?\s*课(程)?$", text) is not None
        or re.match(r"^我\s*[开建传设]\s*了\s*(一门|一个|门|个)\s*课(程)?$", text) is not None
    )
    if not is_my_course_query and looks_like_course(text) and any(word in text for word in CREATE_COURSE_WORDS):
        # "章节" / "加一章" 优先于"建课"：先试章节意图，再回退到建课
        if "章节" in text or "加一章" in text:
            chapter = extract_chapter(text)
            if chapter:
                return {
                    "kind": "action",
                    "agent": "course-builder",
                    "tool": "chapter.create",
                    "args": chapter,
                    "confidence": 0.88,
                    "reason": "章节操作 + 宿主课程 + 章标题",
                }
        name = extract_course_name(text)
        if not name:
            return {
                "kind": "clarify",
                "reply": "要建哪门课？把课程名放在书名号里就行，例如：帮我建一门《数据结构》。",
                "confidence": 0.9,
                "reason": "识别到建课意图，但缺课程名",
            }
        return {
            "kind": "action",
            "agent": "course-builder",
            "tool": "course.create",
            "args": {"courseName": name},
            "confidence": 0.92,
            "reason": "课程域 + 建课动词 + 课程名",
        }

    single_read = extract_single_read(text)
    if single_read:
        return {
            "kind": "action",
            "agent": "course-builder",
            "tool": single_read["tool"],
            "args": {"courseName": single_read["courseName"]},
            "confidence": 0.86,
            "reason": f"只读单件：{single_read['goal']}",
        }

    if looks_like_course(text) and any(word in text for word in LIST_COURSE_WORDS):
        return {
            "kind": "action",
            "agent": "course-builder",
            "tool": "course.list",
            "args": {},
            "confidence": 0.9,
            "reason": "课程域 + 查询动词",
        }

    # 课件意图：在《X》下加课件《Y.pdf》（必须在"章节"检查之前）
    if "课件" in text and ("加" in text or "建" in text or "传" in text or "上传" in text):
        cw = extract_courseware(text)
        if cw:
            return {
                "kind": "action",
                "agent": "course-builder",
                "tool": "courseware.create",
                "args": cw,
                "confidence": 0.85,
                "reason": "课件操作 + 宿主课程 + 课件标题",
            }
        return {
            "kind": "clarify",
            "reply": "课件要挂在某门课程下。例如：在《数据结构》下加课件《第1章讲义.pdf》。",
            "confidence": 0.6,
            "reason": "课件操作缺少宿主课程或课件标题",
        }

    if "章节" in text or "章" in text:
        chapter = extract_chapter(text)
        if chapter:
            return {
                "kind": "action",
                "agent": "course-builder",
                "tool": "chapter.create",
                "args": chapter,
                "confidence": 0.88,
                "reason": "章节操作 + 宿主课程 + 章标题",
            }
        read_only = any(word in text for word in READ_WORDS) and not any(word in text for word in WRITE_WORDS)
        if read_only:
            return {
                "kind": "clarify",
                "reply": "要查哪门课？例如：把《操作系统原理》的章节和课件一起看，汇总给我。",
                "confidence": 0.6,
                "reason": "只读请求但缺课程名",
            }
        return {
            "kind": "clarify",
            "reply": "章节要挂在某门课程下。例如：在《数据结构》下面加一章：二叉树。",
            "confidence": 0.6,
            "reason": "章节操作缺少宿主课程或章标题",
        }

    # 明确没接的能力：具体说清楚，不要用模板候选去"猜"
    unsupported = unsupported_intent(text)
    if unsupported:
        return {
            "kind": "help",
            "reply": unsupported + "\n其他能做的事可以问我「你能做什么」。",
            "confidence": 0.9,
            "reason": "明确未开通的能力",
        }

    # 能力咨询：交给模型答，不落到下面的模板模糊匹配去"猜你想生成什么"。
    if is_capability_question(text):
        return {
            "kind": "help",
            "reply": HELP_TEXT,
            "confidence": 0.5,
            "reason": "能力咨询（交给模型回答）",
        }

    # 第二段路由：第一段的确定规则没命中时，用模板语料做模糊匹配（不调模型）。
    # 命中就给出建议，不直接执行写操作；只读模板也要求确认课程。
    # 「我开的课 / 我建的课」这类「我 X 的课」是查课程列表，不是「课件 / 教案」。
    fuzzy = [] if is_my_course_query else fuzzy_candidates(text)
    if fuzzy:
        tpl, score = fuzzy[0]
        course = extract_course_name(text)
        if score >= 0.34 and (course or not tpl.needs_course):
            args: dict[str, Any] = {"message": text, "contextTitle": tpl.title}
            if course:
                args["courseName"] = course
            return {
                "kind": "action",
                "agent": "workbench-builder",
                "tool": tpl.tool,
                "args": args,
                "confidence": score,
                "stage": 2,
                "reason": f"两段式路由·第二段模糊匹配：{tpl.title}（{score:.2f}）",
            }
        if score >= 0.22:
            names = "、".join(f"「{t.title}」" for t, _ in fuzzy[:2])
            hint = "要针对哪门课？把课程名放在书名号里。" if tpl.needs_course and not course else ""
            return {
                "kind": "clarify",
                "reply": f"我没完全听懂。你是想生成{names}吗？{hint}\n例如：{tpl.example}",
                "confidence": score,
                "stage": 2,
                "reason": f"两段式路由·第二段候选：{tpl.title}（{score:.2f}）",
            }

    tools = load_tools()
    if is_my_course_query:
        # 「我开的课 / 我建的课 / 我建的课有哪些」：查课程列表
        return {
            "kind": "action",
            "agent": "course-builder",
            "tool": "course.list",
            "args": {},
            "confidence": 0.85,
            "reason": "查我开的课 / 我建的课",
        }
    return {
        "kind": "help",
        "reply": HELP_TEXT,
        "confidence": 0.3,
        "reason": f"未命中工具（已注册 {len(tools)} 个）",
    }
