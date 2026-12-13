"""外循环产物自动校验（W2）。

纯函数、只给提示（warn），不修改产物、不阻断生成 —— 人在回路。
本地模型输出格式不固定，解析宁可少报也不误报成 error。
"""

from __future__ import annotations

import re
from typing import Any


def _parse_strategy(strategy: str) -> dict[str, Any]:
    """从「简单30%难70%，共3题」里解析难度声明，解析不出就空。"""
    out: dict[str, Any] = {}
    m = re.search(r"简单\s*(\d+)\s*%", strategy or "")
    if m:
        out["easy_pct"] = int(m.group(1))
    m = re.search(r"难\s*(\d+)\s*%", strategy or "")
    if m:
        out["hard_pct"] = int(m.group(1))
    m = re.search(r"共?\s*(\d+)\s*题", strategy or "")
    if m:
        out["count"] = int(m.group(1))
    return out


def _split_questions(text: str) -> list[str]:
    """把试卷文本按题号切成题块；切不出就返回空（宁可少报）。"""
    # 支持「1.」「1、」「一、」等，取题号后的内容到下一题号前
    hits = list(re.finditer(r"(?:^|\n)\s*(?:\d{1,2}[.、]|[一二三四五六七八九十]+、)\s*(.+)", text or ""))
    blocks: list[str] = []
    for i, h in enumerate(hits):
        end = hits[i + 1].start() if i + 1 < len(hits) else len(text)
        blocks.append(text[h.start():end].strip())
    return [b for b in blocks if len(b) >= 8]


def _normalize(s: str) -> str:
    s = s or ""
    # 去掉行首题号（1. / 2、/ 一、），避免同内容不同题号被判为不同题
    s = re.sub(r"^\s*(?:\d{1,2}[.、]|[一二三四五六七八九十]+、)\s*", "", s)
    return re.sub(r"[\s，。、：:；;（）()「」『』\"'’‘\-\*#]", "", s)


def _looks_similar(a: str, b: str) -> bool:
    na, nb = _normalize(a), _normalize(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    # 一方是另一方前缀，或前 40 字相同 → 高度相似
    if na in nb or nb in na:
        return True
    return na[:40] == nb[:40]


def validate_exam_text(text: str, strategy: str = "") -> dict[str, Any]:
    """校验试卷文本：重复题 / 难度标记偏差 / 主观题缺答案。全是 warn。"""
    warns: list[str] = []
    questions = _split_questions(text)
    if not questions:
        return {"kind": "EXAM_PAPER", "ok": True, "warns": [], "note": "未识别到题号，跳过自动校验（格式不固定）。"}

    # 1. 重复题（完全重复或高度相似）
    dup_pairs: list[tuple[int, int]] = []
    for i in range(len(questions)):
        for j in range(i + 1, len(questions)):
            if _looks_similar(questions[i], questions[j]):
                dup_pairs.append((i + 1, j + 1))
    if dup_pairs:
        warns.append(f"疑似重复题：{', '.join(f'第{a}题≈第{b}题' for a, b in dup_pairs[:5])}")

    # 2. 难度声明 vs 文本里可识别的难度词（只提示，不判定为错）
    spec = _parse_strategy(strategy)
    if spec.get("easy_pct") is not None or spec.get("hard_pct") is not None:
        easy = sum(1 for q in questions if re.search(r"简单|基础|容易", q))
        hard = sum(1 for q in questions if re.search(r"难|提高|综合|压轴", q))
        total = len(questions)
        declared = f"简单{spec.get('easy_pct', '?')}% / 难{spec.get('hard_pct', '?')}%"
        actual = f"识别到简单标记 {easy}/{total}、难标记 {hard}/{total}"
        warns.append(f"难度策略声明 {declared}，{actual}（模型未必逐题标注，仅供参考）。")

    # 3. 主观题缺答案/解析
    subjective = [q for q in questions if re.search(r"简答|论述|计算|证明|编程|设计|作文", q)]
    if subjective and not re.search(r"参考答案|答案[:：]|解析[:：]", text):
        warns.append(f"含 {len(subjective)} 道主观题，但全文未见「参考答案/解析」，建议补齐后再用。")

    return {"kind": "EXAM_PAPER", "ok": not warns, "warns": warns, "questions": len(questions)}


def validate_lesson_text(text: str) -> dict[str, Any]:
    """校验教案文本：基本结构（导入/新授/练习/小结）是否齐全。只给 warn。"""
    warns: list[str] = []
    need = {"导入": ["导入", "引入", "开场"], "新授": ["新授", "讲授", "知识点"],
            "练习": ["练习", "巩固", "活动"], "小结": ["小结", "总结", "归纳"]}
    for part, keys in need.items():
        if not any(k in (text or "") for k in keys):
            warns.append(f"教案未见「{part}」环节的明显标记。")
    return {"kind": "LESSON_PLAN", "ok": not warns, "warns": warns}


def validate_generic_text(text: str) -> dict[str, Any]:
    return {"kind": "GENERIC", "ok": True, "warns": [], "note": "通用产物无可自动校验项（人在回路，自行核对）。"}


def validate_artifact(text: str, kind: str = "", strategy: str = "") -> dict[str, Any]:
    """按任务类型分派校验；异常一律降级为「跳过，不报错」。"""
    try:
        if kind == "EXAM_PAPER" or re.search(r"卷|试题|小测|考试", text[:80]):
            return validate_exam_text(text, strategy)
        if kind == "LESSON_PLAN" or re.search(r"教案|教学", text[:80]):
            return validate_lesson_text(text)
        return validate_generic_text(text)
    except Exception as exc:  # noqa: BLE001 - 校验失败不应影响产物
        return {"kind": kind or "GENERIC", "ok": True, "warns": [], "note": f"自动校验跳过：{type(exc).__name__}"}
