"""工作台模板注册表：24 个高频模板（TPLS 全量可见项）。

只放"配置"，不放业务逻辑：
- 路由用它做触发词匹配与两段式模糊匹配；
- 主图用它生成模型未配置时的草稿骨架；
- `app/tools/workbench.yaml` 里的工具名必须与这里的 `tool` 一一对应。

前 6 个是 P3 已有的（工具名保持兼容），后面 18 个是 P6 补齐的。
"hidden" 的两个模板（单学生评语 / 退步家长沟通）不在这里：它们本质是批量模板的单人调用。
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class WorkbenchTemplate:
    id: str
    tool: str
    title: str
    task_type: str
    risk: str
    keywords: tuple[str, ...]
    skeleton: tuple[str, ...]
    needs_course: bool = True
    homeroom: bool = False
    example: str = ""
    extra_keywords: tuple[str, ...] = field(default_factory=tuple)

    def all_keywords(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys((*self.keywords, *self.extra_keywords)))


TEMPLATES: tuple[WorkbenchTemplate, ...] = (
    # ---------- 教学备课 ----------
    WorkbenchTemplate(
        id="lesson_plan",
        tool="workbench.lesson_plan",
        title="备课教案",
        task_type="LESSON_PLAN",
        risk="R1",
        keywords=("教案", "备课", "教学设计"),
        skeleton=(
            "一、教材与学情分析",
            "二、教学目标（核心素养导向）",
            "三、教学重难点",
            "四、教学准备",
            "五、教学过程（导入 / 新授 / 练习 / 小结 / 作业）",
            "六、板书设计",
            "七、分层作业",
            "八、课后反思提示",
        ),
        example="帮我写《数据结构演示课》的教案",
    ),
    WorkbenchTemplate(
        id="ppt_outline",
        tool="workbench.ppt_outline",
        title="课件大纲",
        task_type="TEACHING_OUTLINE",
        risk="R1",
        keywords=("课件大纲", "课件结构", "PPT 大纲", "ppt 大纲", "幻灯片大纲"),
        skeleton=(
            "封面（课题 / 课时 / 授课人）",
            "学习目标",
            "情境导入",
            "核心概念",
            "例题与演示",
            "课堂互动",
            "小结与作业",
        ),
        example="出一份《操作系统原理》的课件大纲",
    ),
    WorkbenchTemplate(
        id="homework",
        tool="workbench.homework",
        title="分层作业",
        task_type="QUESTION_GENERATION",
        risk="R1",
        keywords=("分层作业", "出题", "练习题", "作业设计"),
        skeleton=(
            "基础层（必做）",
            "提高层（选做）",
            "拓展层（挑战）",
            "参考答案与提示",
            "分层说明（适合哪类学生）",
        ),
        example="出一份《数据结构演示课》的二叉树分层作业",
    ),
    WorkbenchTemplate(
        id="shuoke",
        tool="workbench.shuoke",
        title="说课稿",
        task_type="TUTOR",
        risk="R1",
        keywords=("说课稿", "说课"),
        skeleton=(
            "说教材",
            "说学情",
            "说教学目标与重难点",
            "说教法学法",
            "说教学过程（含设计意图）",
            "说板书",
            "说评价与反思",
        ),
        needs_course=True,
        example="帮我写《数据结构演示课》的说课稿，10 分钟",
    ),
    WorkbenchTemplate(
        id="review",
        tool="workbench.review",
        title="单元复习课",
        task_type="TUTOR",
        risk="R1",
        keywords=("复习课", "单元复习", "复习方案", "复习设计"),
        skeleton=(
            "知识结构梳理",
            "核心方法归纳",
            "典型例题（含思路点拨）",
            "学生易错点与纠正",
            "课堂分层练习",
            "课后巩固作业",
        ),
        example="帮我设计《数据结构演示课》的单元复习课",
    ),
    # ---------- 测评分析 ----------
    WorkbenchTemplate(
        id="report",
        tool="workbench.report",
        title="试卷分析报告",
        task_type="LEARNING_ANALYSIS",
        risk="R1",
        keywords=("试卷分析", "考情分析", "质量分析", "考试分析"),
        skeleton=(
            "一、考试基本情况",
            "二、试题与得分分析",
            "三、学生分层情况（优秀 / 临界 / 低分）",
            "四、教学反思（哪些知识没落实）",
            "五、下一步措施（课堂 / 作业 / 辅导）",
        ),
        example="帮我写《数据结构演示课》的试卷分析报告",
    ),
    WorkbenchTemplate(
        id="jiangping",
        tool="workbench.jiangping",
        title="试卷讲评课",
        task_type="LEARNING_ANALYSIS",
        risk="R1",
        keywords=("试卷讲评", "讲评课", "错题讲评"),
        skeleton=(
            "整体反馈（3 分钟，只说群体数据）",
            "讲评重点（按得分率从低到高）",
            "错因分类（审题 / 概念 / 计算 / 表达）",
            "变式训练（每类 1–2 道）",
            "学生互讲与小组订正",
            "订正要求与课后巩固",
        ),
        example="帮我设计《数据结构演示课》的试卷讲评课",
    ),
    WorkbenchTemplate(
        id="fudao",
        tool="workbench.fudao",
        title="临界生辅导计划",
        task_type="LEARNING_ANALYSIS",
        risk="R1",
        keywords=("临界生", "辅导计划", "培优补差", "学困生"),
        skeleton=(
            "辅导对象与分组（按薄弱点，不按名次）",
            "每组目标与关键知识点",
            "每周安排（课后服务 / 早读 / 面批）",
            "分层练习与作业",
            "效果跟踪（小测频率与记录方式）",
            "需要家长配合的事项",
        ),
        example="帮我做《数据结构演示课》的临界生辅导计划，4 周",
    ),
    # ---------- 家校沟通 ----------
    WorkbenchTemplate(
        id="parent",
        tool="workbench.parent",
        title="家长沟通",
        task_type="TUTOR",
        risk="R1",
        keywords=("家长沟通", "给家长写", "跟家长说", "家长消息", "联系家长", "家长"),
        skeleton=(
            "开头：先肯定孩子的优点（具体事实）",
            "正文：用事实说明本学科情况",
            "建议：2–3 条家里能做的具体办法",
            "结尾：邀请回应、约定跟进",
            "另附：250 字以内微信版",
        ),
        example="帮我给《数据结构演示课》的学生家长写微信消息，事由：作业问题",
    ),
    WorkbenchTemplate(
        id="notice",
        tool="workbench.notice",
        title="学科通知",
        task_type="TUTOR",
        risk="R1",
        keywords=("学科通知", "发通知", "写通知", "通知家长", "群通知"),
        skeleton=(
            "称呼（各位家长 / 各位同学）",
            "事项与时间",
            "具体要求",
            "需要家长配合的事",
            "回执方式",
            "另附：80 字以内精简版",
        ),
        example="帮我写一条《数据结构演示课》的学科通知：下周三单元测",
    ),
    # ---------- 学生评价 ----------
    WorkbenchTemplate(
        id="comments",
        tool="workbench.comments",
        title="学科评语（批量）",
        task_type="LEARNING_ANALYSIS",
        risk="R2",
        keywords=("评语", "学生评语", "学科评语"),
        skeleton=(
            "整体表现",
            "学科优势（具体到作业 / 课堂）",
            "需要改进的地方",
            "下一步建议",
        ),
        example="给《数据结构演示课》的学生写评语",
    ),
    WorkbenchTemplate(
        id="praise",
        tool="workbench.praise",
        title="进步表扬语",
        task_type="LEARNING_ANALYSIS",
        risk="R1",
        keywords=("表扬语", "进步表扬", "表扬一下", "夸夸"),
        skeleton=(
            "逐个表扬语（每人 30 字以内，不提排名）",
            "全班鼓励话（100 字左右）",
        ),
        example="帮我给《数据结构演示课》进步的同学写表扬语",
    ),
    WorkbenchTemplate(
        id="reflection",
        tool="workbench.reflection",
        title="教学反思",
        task_type="TUTOR",
        risk="R1",
        keywords=("教学反思", "反思"),
        skeleton=(
            "本节亮点",
            "出现的问题及原因",
            "学生反馈",
            "下次改进（具体到下节课怎么做）",
        ),
        example="写一篇《操作系统原理》的教学反思：讲内存管理太赶",
    ),
    WorkbenchTemplate(
        id="summary",
        tool="workbench.summary",
        title="教学工作总结",
        task_type="TUTOR",
        risk="R1",
        keywords=("教学总结", "工作总结", "学期总结", "教学计划"),
        skeleton=(
            "本学期完成情况（班级 / 课时 / 进度）",
            "主要做法（课堂 / 作业 / 辅导）",
            "取得的效果",
            "存在的问题",
            "下学期计划",
        ),
        example="帮我写《数据结构演示课》的教学总结",
    ),
    # ---------- 班主任 ----------
    WorkbenchTemplate(
        id="banhui",
        tool="workbench.banhui",
        title="班会课方案",
        task_type="TUTOR",
        risk="R1",
        keywords=("班会", "主题班会", "班会课"),
        skeleton=(
            "活动目标",
            "课前准备（含学生分工）",
            "活动流程（时间 / 做法 / 主持词要点）",
            "互动环节设计",
            "班主任总结发言（300 字左右）",
            "课后延伸",
        ),
        needs_course=False,
        homeroom=True,
        example="帮我设计一节主题班会：期中考试后的反思与调整",
    ),
    WorkbenchTemplate(
        id="hr_comments",
        tool="workbench.hr_comments",
        title="期末评语（批量）",
        task_type="LEARNING_ANALYSIS",
        risk="R2",
        keywords=("期末评语", "班主任评语"),
        skeleton=(
            "具体细节（档案 / 成绩变化 / 考勤 / 成长记录）",
            "学习与品行",
            "集体生活",
            "一条可操作的期望",
        ),
        needs_course=False,
        homeroom=True,
        example="帮我写期末评语",
    ),
    WorkbenchTemplate(
        id="hr_parent",
        tool="workbench.hr_parent",
        title="家长沟通（班主任）",
        task_type="TUTOR",
        risk="R1",
        keywords=("家长沟通", "给家长写", "跟家长说", "家长消息", "联系家长", "家长"),
        skeleton=(
            "开头：先肯定孩子的优点",
            "正文：各科成绩 / 考勤 / 在校表现",
            "建议：家校可以一起做的 2–3 件事",
            "结尾：邀请回应、约定跟进",
            "另附：250 字以内微信版",
        ),
        needs_course=False,
        homeroom=True,
        example="帮我给家长写微信消息（班主任），事由：成绩波动",
    ),
    WorkbenchTemplate(
        id="talk",
        tool="workbench.talk",
        title="谈心谈话提纲",
        task_type="TUTOR",
        risk="R1",
        keywords=("谈心", "谈话提纲", "谈话准备", "个别谈话"),
        skeleton=(
            "谈话目标",
            "合适的时间与地点",
            "开场白（2 种）",
            "倾听与提问清单（开放式问题）",
            "可能的情况与应对",
            "小约定与后续跟进",
        ),
        needs_course=False,
        homeroom=True,
        example="帮我准备和学生的谈心谈话：最近和同学闹矛盾",
    ),
    WorkbenchTemplate(
        id="hr_notice",
        tool="workbench.hr_notice",
        title="家长群通知",
        task_type="TUTOR",
        risk="R1",
        keywords=("家长群通知", "班级通知", "家长通知"),
        skeleton=(
            "称呼（各位家长）",
            "事项与时间地点",
            "需要家长配合的事",
            "回执方式与截止时间",
            "另附：100 字以内精简版",
        ),
        needs_course=False,
        homeroom=True,
        example="帮我写一条家长群通知：周五下午秋游",
    ),
    WorkbenchTemplate(
        id="pmeeting",
        tool="workbench.pmeeting",
        title="家长会发言稿",
        task_type="TUTOR",
        risk="R1",
        keywords=("家长会", "家长会发言"),
        skeleton=(
            "问候与感谢",
            "班级近况",
            "考试情况分析（只说群体数据）",
            "表扬进步（可点名表扬）",
            "存在的问题",
            "家校配合建议（具体可执行）",
            "结束语",
        ),
        needs_course=False,
        homeroom=True,
        example="帮我写家长会发言稿，15 分钟",
    ),
    WorkbenchTemplate(
        id="hr_report",
        tool="workbench.hr_report",
        title="全科成绩分析",
        task_type="LEARNING_ANALYSIS",
        risk="R1",
        keywords=("全科成绩", "全科分析", "班级成绩分析"),
        skeleton=(
            "一、总体情况",
            "二、各科分析（优势 / 薄弱 / 与上次变化）",
            "三、学生层面（进步 / 退步 / 多科不及格）",
            "四、原因分析（标注需要核实的推断）",
            "五、下一步措施（班主任 / 各科老师 / 家长）",
        ),
        needs_course=False,
        homeroom=True,
        example="帮我写班级的全科成绩分析",
    ),
    WorkbenchTemplate(
        id="activity",
        tool="workbench.activity",
        title="活动策划",
        task_type="TUTOR",
        risk="R1",
        keywords=("活动策划", "策划书", "班级活动"),
        skeleton=(
            "活动目的",
            "活动内容与流程（时间表）",
            "人员分工（可安排班干部）",
            "物资与预算清单",
            "安全预案",
            "宣传与总结方式",
        ),
        needs_course=False,
        homeroom=True,
        example="帮我写一份班级活动策划：秋季趣味运动会",
    ),
    WorkbenchTemplate(
        id="birthday",
        tool="workbench.birthday",
        title="生日祝福",
        task_type="TUTOR",
        risk="R1",
        keywords=("生日祝福", "生日"),
        skeleton=(
            "祝福一（温暖）",
            "祝福二（幽默）",
            "祝福三（诗意）",
        ),
        needs_course=False,
        homeroom=True,
        example="帮我写一段生日祝福（温暖）",
    ),
    WorkbenchTemplate(
        id="hr_summary",
        tool="workbench.hr_summary",
        title="班主任工作总结 / 计划",
        task_type="TUTOR",
        risk="R1",
        keywords=("班主任工作总结", "班主任学期总结", "班主任计划", "班主任总结", "班主任工作计划", "班级工作总结"),
        skeleton=(
            "班级基本情况",
            "主要工作与成效（班风 / 学业 / 德育 / 家校）",
            "存在的问题",
            "下一步措施",
        ),
        needs_course=False,
        homeroom=True,
        example="帮我写班主任工作总结",
    ),
)

BY_TOOL = {tpl.tool: tpl for tpl in TEMPLATES}
BY_ID = {tpl.id: tpl for tpl in TEMPLATES}

# 班主任语境词：出现这些词时优先选 homeroom=True 的模板
HOMEROOM_HINTS = (
    "班主任",
    "班会",
    "家长会",
    "班级活动",
    "谈心",
    "生日",
    "期末评语",
    "全科成绩",
    "家长群",
)

# 触发词按长度降序：先匹配"分层作业"再匹配"作业"这类包含关系
_KEYWORD_INDEX: tuple[tuple[str, WorkbenchTemplate], ...] = tuple(
    sorted(
        ((kw, tpl) for tpl in TEMPLATES for kw in tpl.all_keywords()),
        key=lambda item: len(item[0]),
        reverse=True,
    )
)


def is_homeroom_context(text: str) -> bool:
    return any(hint in text for hint in HOMEROOM_HINTS)


def match_keyword(text: str) -> WorkbenchTemplate | None:
    """第一段：触发词精确匹配（长词优先，班主任语境优先）。"""
    homeroom = is_homeroom_context(text)
    candidates: list[WorkbenchTemplate] = []
    for keyword, tpl in _KEYWORD_INDEX:
        if keyword in text:
            candidates.append(tpl)
    if not candidates:
        return None
    for tpl in candidates:
        if tpl.homeroom == homeroom:
            return tpl
    return candidates[0]


def _bigrams(text: str) -> set[str]:
    cleaned = "".join(ch for ch in text if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")
    return {cleaned[i : i + 2] for i in range(len(cleaned) - 1)}


def fuzzy_candidates(text: str, limit: int = 3) -> list[tuple[WorkbenchTemplate, float]]:
    """第二段：没有精确命中时，用字二元组重合度给模板打分（不调模型）。

    分数 = 覆盖查询词的比例（0–1）。只用来"猜你想做什么"，不直接执行。
    """
    query = _bigrams(text)
    if not query:
        return []
    scored: list[tuple[WorkbenchTemplate, float]] = []
    for tpl in TEMPLATES:
        corpus = _bigrams(tpl.title + "".join(tpl.keywords) + "".join(tpl.skeleton) + tpl.example)
        if not corpus:
            continue
        score = len(query & corpus) / len(query)
        # 标题命中给一点加权，避免只靠骨架里的通用词
        if any(kw in text for kw in tpl.keywords):
            score += 0.15
        scored.append((tpl, round(min(score, 1.0), 3)))
    scored.sort(key=lambda item: item[1], reverse=True)
    return scored[:limit]


def skeleton_for(tool: str) -> tuple[str, tuple[str, ...], bool]:
    """给草稿兜底用：返回 (标题, 小节, 是否需要课程)。未知工具返回通用骨架。"""
    tpl = BY_TOOL.get(tool)
    if tpl is None:
        return "模板草稿", ("待补充",), False
    return tpl.title, tpl.skeleton, tpl.needs_course
