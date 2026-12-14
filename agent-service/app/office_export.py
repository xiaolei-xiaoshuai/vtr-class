"""把智能体生成的 Markdown 文本导出成真正的 Office 文件。

为什么需要这一层：VTR 的「教学课件」和课程资源要求真实文件
（fileUrl / fileName / fileType / fileSize），只把文字塞进 AI 产物表，
教师在课程里永远找不到。这里用 python-pptx / python-docx 生成可下载、
可编辑的 .pptx / .docx，再由 app.publish 落到课程资源。

不做复杂排版：标题分页、要点成条、长段落切分，保证内容完整、可读。
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

EXPORT_DIR = Path(__file__).resolve().parent.parent / "data" / "exports"

_INLINE_RULES = (
    (re.compile(r"!\[[^\]]*\]\([^)]*\)"), ""),
    (re.compile(r"\[([^\]]+)\]\([^)]*\)"), r"\1"),
    (re.compile(r"\*\*(.+?)\*\*"), r"\1"),
    (re.compile(r"__(.+?)__"), r"\1"),
    (re.compile(r"`([^`]+)`"), r"\1"),
    (re.compile(r"<br\s*/?>"), " "),
)

_HEADING = re.compile(r"^(#{1,6})\s*(.+?)\s*$")
_BULLET = re.compile(r"^\s*[-*+•]\s+(.+?)\s*$")
_ORDERED = re.compile(r"^\s*(\d+)[.、)）]\s+(.+?)\s*$")
_BRACKET = re.compile(r"^【(.+?)】\s*$")
_RULE = re.compile(r"^\s*([-*_])\1{2,}\s*$")
# 模型自带的「第 N 页 / Page N / Slide N」分页标题
_PAGE_TITLE = re.compile(r"^\s*(第\s*\d+\s*页|page\s*\d+|slide\s*\d+)", re.IGNORECASE)


def _clean(text: str) -> str:
    value = str(text or "").strip()
    for pattern, repl in _INLINE_RULES:
        value = pattern.sub(repl, value)
    return value.strip()


def _safe_name(text: str, limit: int = 40) -> str:
    name = re.sub(r"[\\/:*?\"<>|\r\n\t]+", " ", str(text or "")).strip()
    name = re.sub(r"\s+", " ", name)
    return (name[:limit] or "AI 产物").strip()


def _outline_json(text: str) -> dict | None:
    """识别「课件大纲」的结构化产物（思维导图 JSON）。"""
    body = str(text or "").strip()
    if not body.startswith("{") or "nodes" not in body:
        return None
    try:
        data = json.loads(body)
    except ValueError:
        return None
    nodes = data.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        return None
    if not all(isinstance(n, dict) and str(n.get("name") or "").strip() for n in nodes):
        return None
    return data


def _outline_to_markdown(nodes: list[dict]) -> tuple[str, str]:
    """思维导图节点 → Markdown：根标题 + 概览要点 + 每章一节、每节一条。

    工作台「课件大纲」返回的是 JSON 节点树；直接当正文导出，PPT 里会是一屏
    裸 JSON。这里转成人类能讲的页面结构。
    """
    by_parent: dict[str, list[dict]] = {}
    for node in nodes:
        by_parent.setdefault(str(node.get("parentId") or ""), []).append(node)
    root = next(
        (n for n in nodes if str(n.get("parentId") or "") in ("", "None", "null")),
        nodes[0],
    )
    root_id = str(root.get("id") or "")
    root_name = str(root.get("name") or "").strip()

    lines = [f"# {root_name}"]
    children = by_parent.get(root_id, [])
    # 根下面没有子节点的「章」类节点（目标 / 方法 / 考核）先放成概览要点
    overview = [c for c in children if not by_parent.get(str(c.get("id") or ""))]
    for node in overview:
        lines.append(f"- {str(node.get('name') or '').strip()}")
    for node in children:
        if node in overview:
            continue
        lines.append(f"## {str(node.get('name') or '').strip()}")
        for child in by_parent.get(str(node.get("id") or ""), []):
            lines.append(f"- {str(child.get('name') or '').strip()}")
            for grand in by_parent.get(str(child.get("id") or ""), []):
                lines.append(f"  - {str(grand.get('name') or '').strip()}")
    return root_name, "\n".join(lines)


def normalize_content(content: str) -> tuple[str, str]:
    """返回（建议标题, 可导出的正文）。结构化大纲转成 Markdown，其余原样。"""
    data = _outline_json(content)
    if not data:
        return "", content
    title, markdown = _outline_to_markdown(data["nodes"])
    return title, markdown


def _sections(markdown: str) -> list[tuple[str, list[tuple[str, str]]]]:
    """把 Markdown 拆成 [(小节标题, [("bullet"/"para", 文本)])]。"""
    sections: list[tuple[str, list[tuple[str, str]]]] = []
    title = ""
    blocks: list[tuple[str, str]] = []

    def flush() -> None:
        nonlocal title, blocks
        if title or blocks:
            sections.append((title, blocks))
        title, blocks = "", []

    for raw in str(markdown or "").splitlines():
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped:
            continue
        if _RULE.match(stripped):
            continue
        # 代码围栏本身不是内容（```），留着会变成一条只有三个反引号的要点
        if stripped.startswith("```"):
            continue

        bracket = _BRACKET.match(stripped)
        if bracket:
            flush()
            title = _clean(bracket.group(1))
            continue

        heading = _HEADING.match(stripped)
        if heading:
            level, text = len(heading.group(1)), _clean(heading.group(2))
            if level <= 2 or not title:
                flush()
                title = text
            else:
                blocks.append(("bullet", text))
            continue

        bullet = _BULLET.match(line)
        if bullet:
            blocks.append(("bullet", _clean(bullet.group(1))))
            continue
        ordered = _ORDERED.match(line)
        if ordered:
            blocks.append(("bullet", _clean(ordered.group(2))))
            continue

        if stripped.startswith("|"):
            cells = [_clean(c) for c in stripped.strip("|").split("|")]
            if cells and all(re.fullmatch(r":?-{2,}:?", c or "-") for c in cells):
                continue
            joined = " · ".join(c for c in cells if c)
            if joined:
                blocks.append(("bullet", joined))
            continue

        blocks.append(("para", _clean(stripped)))

    flush()
    return sections or [("", [])]


def _chunks(blocks: list[tuple[str, str]], max_items: int = 6, max_chars: int = 420) -> list[list[tuple[str, str]]]:
    """把一页的要点按条数 / 字数切开，避免文字挤出页面。"""
    pages: list[list[tuple[str, str]]] = [[]]
    used = 0
    for kind, text in blocks:
        cost = max(len(text), 18)
        if pages[-1] and (len(pages[-1]) >= max_items or used + cost > max_chars):
            pages.append([])
            used = 0
        pages[-1].append((kind, text))
        used += cost
    return [page for page in pages if page] or [[]]


def _set_font(run, size: float, bold: bool = False, color=None) -> None:
    from pptx.util import Pt

    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.name = "微软雅黑"
    if color is not None:
        run.font.color.rgb = color


def export_pptx(title: str, content: str, course_name: str = "", subtitle: str = "") -> Path:
    """.pptx：封面 + 每节一页（最多 6 条/页，自动续页）+ 结束页。"""
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.text import PP_ALIGN
    from pptx.util import Emu, Pt

    prs = Presentation()
    prs.slide_width = Emu(12192000)   # 16:9
    prs.slide_height = Emu(6858000)

    cover = prs.slides.add_slide(prs.slide_layouts[0])
    cover.shapes.title.text = _clean(title)[:60] or "AI 生成课件"
    for paragraph in cover.shapes.title.text_frame.paragraphs:
        for run in paragraph.runs:
            _set_font(run, 36, bold=True)
    body = cover.placeholders[1].text_frame
    body.text = " · ".join(x for x in (course_name, subtitle or "VTR 智能体生成 · 待教师核对") if x)
    for paragraph in body.paragraphs:
        for run in paragraph.runs:
            _set_font(run, 16)

    sections = _sections(content)
    if len(sections) == 1 and not sections[0][0] and not sections[0][1]:
        sections = [(title, [("para", content[:800])])]

    seen_page_titles: set[str] = set()
    page_no = 0
    for section_title, blocks in sections:
        # 空小节不出页（模型常写「【导入】」这种纯标签行，单独成页就是一张空白片）
        if not blocks and len(sections) > 1:
            continue
        # 模型自己已经按「第 N 页：标题」写好一页内容时，就按它的分页来，
        # 不要再按 6 条/页切碎（否则会出现只剩「A. A」这种碎片页）。
        per_page = bool(_PAGE_TITLE.match(section_title or ""))
        if per_page:
            key = (section_title or "").strip()
            if key in seen_page_titles:
                continue
            seen_page_titles.add(key)
            # 外循环每个子项各自从「第 1 页」编号，拼成一份 PPT 会重复编号；
            # 这里按实际出片顺序重排，页面上的页码才是连贯的。
            page_no += 1
        for page_index, page in enumerate(
            _chunks(blocks, max_items=10 if per_page else 6, max_chars=800 if per_page else 420)
        ):
            if per_page and page_no:
                slide_title = _PAGE_TITLE.sub(f"第 {page_no} 页", (section_title or "").strip(), count=1)
            else:
                slide_title = section_title or title or "AI 生成课件"
            if page_index:
                slide_title = f"{slide_title}（续）"
            slide = prs.slides.add_slide(prs.slide_layouts[1])
            slide.shapes.title.text = slide_title[:48]
            for paragraph in slide.shapes.title.text_frame.paragraphs:
                for run in paragraph.runs:
                    _set_font(run, 28, bold=True)
            frame = slide.placeholders[1].text_frame
            frame.word_wrap = True
            if hasattr(frame, "clear"):
                frame.clear()
            first = True
            for kind, text in page:
                paragraph = frame.paragraphs[0] if first else frame.add_paragraph()
                first = False
                paragraph.level = 0
                paragraph.alignment = PP_ALIGN.LEFT
                prefix = "· " if kind == "bullet" else ""
                display = text if len(text) <= 180 else text[:177] + "…"
                run = paragraph.add_run()
                run.text = prefix + display
                _set_font(run, 17, color=RGBColor(0x33, 0x33, 0x33))
                paragraph.space_after = Pt(6)

    end = prs.slides.add_slide(prs.slide_layouts[0])
    end.shapes.title.text = "谢谢"
    for paragraph in end.shapes.title.text_frame.paragraphs:
        for run in paragraph.runs:
            _set_font(run, 40, bold=True)
    end_body = end.placeholders[1].text_frame
    end_body.text = "由 VTR 智能体生成，内容请教师核对后使用"
    for paragraph in end_body.paragraphs:
        for run in paragraph.runs:
            _set_font(run, 15)

    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    path = EXPORT_DIR / f"{_safe_name(title)}-{datetime.now():%Y%m%d%H%M%S}.pptx"
    prs.save(str(path))
    return path


def _docx_font(style_or_run) -> None:
    from docx.oxml.ns import qn

    style_or_run.font.name = "宋体"
    element = style_or_run.element
    rpr = element.get_or_add_rPr()
    fonts = rpr.get_or_add_rFonts()
    fonts.set(qn("w:eastAsia"), "宋体")


def export_docx(title: str, content: str, course_name: str = "", subtitle: str = "") -> Path:
    """.docx：标题 + 小节标题 + 要点/段落，保留可编辑结构。"""
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    doc = Document()
    for style_name in ("Normal", "Title", "Heading 1", "Heading 2", "List Bullet"):
        try:
            _docx_font(doc.styles[style_name])
        except KeyError:
            pass

    heading = doc.add_heading(_clean(title)[:80] or "AI 生成教案", level=0)
    heading.alignment = WD_ALIGN_PARAGRAPH.LEFT
    meta = " · ".join(x for x in (course_name, subtitle or "VTR 智能体生成 · 待教师核对") if x)
    if meta:
        paragraph = doc.add_paragraph(meta)
        for run in paragraph.runs:
            run.font.size = None
            run.italic = True

    sections = _sections(content)
    for section_title, blocks in sections:
        if section_title:
            doc.add_heading(section_title[:80], level=1)
        for kind, text in blocks:
            if not text:
                continue
            if kind == "bullet":
                paragraph = doc.add_paragraph(text, style="List Bullet")
            else:
                paragraph = doc.add_paragraph(text)
            for run in paragraph.runs:
                run.font.size = None

    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    path = EXPORT_DIR / f"{_safe_name(title)}-{datetime.now():%Y%m%d%H%M%S}.docx"
    doc.save(str(path))
    return path


def export_file(ext: str, title: str, content: str, course_name: str = "", subtitle: str = "") -> Path:
    if ext == "pptx":
        return export_pptx(title, content, course_name, subtitle)
    if ext == "docx":
        return export_docx(title, content, course_name, subtitle)
    raise ValueError(f"不支持导出格式：{ext}")
