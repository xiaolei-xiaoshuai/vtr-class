"""P6：24 个工作台模板的路由 + 骨架一致性。"""
from __future__ import annotations

import unittest

from app.graph.main_agent import _draft_content
from app.routing.router import route
from app.routing.templates import BY_ID, BY_TOOL, TEMPLATES, fuzzy_candidates, match_keyword
from app.tools.registry import get_tool, load_tools


class TemplateRegistryTest(unittest.TestCase):
    def test_24_visible_templates(self):
        self.assertEqual(len(TEMPLATES), 24)
        self.assertEqual(len({t.tool for t in TEMPLATES}), 24)
        self.assertEqual(len({t.id for t in TEMPLATES}), 24)

    def test_every_template_has_tool(self):
        tools = load_tools()
        for tpl in TEMPLATES:
            self.assertIn(tpl.tool, tools, tpl.tool)

    def test_every_template_has_skeleton(self):
        for tpl in TEMPLATES:
            self.assertGreaterEqual(len(tpl.skeleton), 2, tpl.id)
            self.assertTrue(tpl.example, tpl.id)

    def test_example_routes_to_itself(self):
        failures = []
        for tpl in TEMPLATES:
            result = route(tpl.example)
            if result.get("tool") != tpl.tool:
                failures.append((tpl.id, tpl.example, result.get("kind"), result.get("tool")))
        self.assertEqual(failures, [])

    def test_keyword_match_prefers_homeroom(self):
        self.assertEqual(match_keyword("帮我写期末评语").tool, "workbench.hr_comments")
        self.assertEqual(match_keyword("给《数据结构演示课》的学生写评语").tool, "workbench.comments")

    def test_longest_keyword_wins(self):
        self.assertEqual(match_keyword("出一份分层作业").tool, "workbench.homework")
        self.assertEqual(match_keyword("帮我写试卷分析").tool, "workbench.report")
        self.assertEqual(match_keyword("帮我设计试卷讲评课").tool, "workbench.jiangping")

    def test_draft_label_matches_registry(self):
        for tpl in TEMPLATES:
            label, content = _draft_content(tpl.tool, "示例课程", "示例提示词")
            self.assertEqual(label, tpl.title, tpl.id)
            self.assertIn(tpl.skeleton[0], content, tpl.id)


class TwoStageRoutingTest(unittest.TestCase):
    def test_stage2_action_marks_stage(self):
        result = route("帮我写一份教研组活动安排")
        self.assertEqual(result["tool"], "workbench.activity")
        self.assertEqual(result.get("stage"), 2)

    def test_stage2_candidates_when_ambiguous(self):
        result = route("帮我写个通知")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("学科通知", result["reply"])

    def test_unsupported_is_specific_help(self):
        for text in ("提交作业", "帮我排一下值日表"):
            result = route(text)
            self.assertEqual(result["kind"], "help", text)
            self.assertNotIn("你是想生成", result["reply"], text)

    def test_create_class_now_asks_for_course(self):
        """建教学班已经从「不支持」变成可写：缺课程名时反问，不再走 help。"""
        result = route("帮我建一个教学班")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("课程名", result["reply"])

    def test_fuzzy_scores_are_bounded(self):
        for _tpl, score in fuzzy_candidates("帮我写一份期末评语"):
            self.assertGreaterEqual(score, 0.0)
            self.assertLessEqual(score, 1.0)


if __name__ == "__main__":
    unittest.main()
