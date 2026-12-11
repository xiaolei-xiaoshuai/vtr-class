"""学生专属智能体：路由隔离、工具边界、回复文案。

不依赖 VTR / 模型：只测规则、配置和回复组装。
"""
from __future__ import annotations

import unittest

from app.graph.main_agent import _compose_reply
from app.guard.tool_policy import roles_allowed, tool_allowed, validate_configs
from app.routing.router import route


class StudentRoutingTest(unittest.TestCase):
    def test_mistakes(self):
        for text in ("总结我最近的错题", "帮我总结最近错题", "数据结构演示课的错题"):
            result = route(text, role="STUDENT")
            self.assertEqual(result["kind"], "action", text)
            self.assertEqual(result["tool"], "student.mistakes", text)
            self.assertEqual(result["agent"], "student-diagnosis", text)
        result = route("数据结构演示课的错题", role="STUDENT")
        # 不能把《数据结构演示课》截成《数据结构演示》
        self.assertEqual(result["args"]["courseName"], "数据结构演示课")

    def test_plan_and_weak_chapters(self):
        for text in (
            "根据我的错题给我做一个复习计划",
            "我哪些章节比较薄弱",
            "给我一份学情报告",
            "我应该怎么复习",
        ):
            result = route(text, role="STUDENT")
            self.assertEqual(result["tool"], "student.study_report", text)
            self.assertEqual(result["agent"], "student-diagnosis", text)

    def test_self_practice_paper(self):
        cases = {
            "从《数据结构演示课》题库给我出 5 道自测题": (5, None),
            "来三道判断题": (3, None),
            "根据错题给我出一套练习卷": (None, "weak"),
        }
        for text, (count, focus) in cases.items():
            result = route(text, role="STUDENT")
            self.assertEqual(result["tool"], "student.practice_paper", text)
            self.assertEqual(result["agent"], "student-practice", text)
            if count:
                self.assertEqual(result["args"]["count"], count, text)
            if focus:
                self.assertEqual(result["args"]["focus"], focus, text)

    def test_my_courses_assignments_exams(self):
        self.assertEqual(route("我加入了哪些课程", role="STUDENT")["tool"], "student.courses")
        self.assertEqual(route("我有哪些作业", role="STUDENT")["tool"], "student.assignments")
        result = route("《数据结构演示课》有哪些考试", role="STUDENT")
        self.assertEqual(result["tool"], "student.exams")
        self.assertEqual(result["args"]["courseName"], "数据结构演示课")

    def test_no_course_question_bank_asks_back(self):
        result = route("题库里有哪些题", role="STUDENT")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("哪门课", result["reply"])

    def test_teacher_never_hits_student_agents(self):
        for text in ("总结我最近的错题", "我哪些章节比较薄弱", "来三道判断题"):
            result = route(text, role="TEACHER")
            self.assertNotIn(str(result.get("agent") or ""), {"student-diagnosis", "student-practice"}, text)
            self.assertNotEqual(result.get("tool"), "student.study_report", text)

    def test_student_never_hits_teacher_tools(self):
        result = route("我布置了哪些作业", role="STUDENT")
        self.assertNotEqual(result.get("tool"), "assignment.list")
        result = route("帮我建一门《数据结构》", role="STUDENT")
        self.assertEqual(result["kind"], "help")
        self.assertIn("学习助手", result["reply"])

    def test_student_help_lists_real_capabilities(self):
        result = route("随便聊聊", role="STUDENT")
        self.assertEqual(result["kind"], "help")
        for word in ("错题", "学情", "学习规划", "自测"):
            self.assertIn(word, result["reply"])


class StudentAgentConfigTest(unittest.TestCase):
    def test_configs_are_valid(self):
        report = validate_configs()
        self.assertTrue(report["ok"], report["issues"])
        self.assertGreaterEqual(report["agents"], 6)

    def test_student_tools_only_for_student_agents(self):
        for tool in (
            "student.mistakes",
            "student.study_report",
            "student.practice_paper",
        ):
            self.assertTrue(tool_allowed("student-diagnosis", tool)[0] or tool_allowed("student-practice", tool)[0], tool)

    def test_teacher_cannot_use_student_agents(self):
        import base64
        import json

        def token(role: str) -> str:
            def part(data: dict) -> str:
                return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")

            return f"{part({'alg': 'none'})}.{part({'roles': [role]})}.sig"

        ok, reason = roles_allowed("student-diagnosis", token("TEACHER"))
        self.assertFalse(ok)
        self.assertIn("TEACHER", reason)
        self.assertTrue(roles_allowed("student-diagnosis", token("STUDENT"))[0])


class StudentReplyTest(unittest.TestCase):
    def _state(self, tool: str, data):
        return {
            "action": {"tool": tool, "args": {"courseName": "数据结构演示课"}},
            "result": data,
            "courseName": "数据结构演示课",
            "results": [],
        }

    def test_practice_paper_reply_is_honest_and_hides_answers(self):
        data = {
            "courseName": "数据结构演示课",
            "count": 1,
            "poolSize": 8,
            "focus": "random",
            "notice": "这是临时练习卷：只从已发布题库抽客观题，不写入考试表，也不会生成正式考试。",
            "questions": [
                {
                    "id": 7,
                    "title": "栈的特点",
                    "stem": "栈的特点是？",
                    "questionType": "SINGLE_CHOICE",
                    "options": "A. 先进先出\nB. 后进先出",
                }
            ],
        }
        text = _compose_reply(self._state("student.practice_paper", data))
        self.assertIn("自测卷", text)
        self.assertIn("不写入考试表", text)
        self.assertIn("B. 后进先出", text)
        self.assertNotIn("正确答案", text)
        self.assertIn("/courseware", text)

    def test_practice_paper_parses_json_option_arrays(self):
        data = {
            "courseName": "数据结构演示课",
            "poolSize": 3,
            "focus": "random",
            "questions": [
                {
                    "id": 2,
                    "stem": "下列哪个数据结构是 FIFO？",
                    "questionType": "SINGLE_CHOICE",
                    "options": '["栈","队列","堆","图"]',
                }
            ],
        }
        text = _compose_reply(self._state("student.practice_paper", data))
        self.assertIn("A. 栈", text)
        self.assertIn("B. 队列", text)
        self.assertNotIn('["栈"', text)

    def test_empty_tool_does_not_crash(self):
        text = _compose_reply(
            {
                "action": {},
                "result": None,
                "results": [],
                "route": {"kind": "help"},
            }
        )
        self.assertTrue(text)
        self.assertIn("没有要执行的动作", text)

    def test_study_report_uses_real_counts(self):
        data = {
            "courseName": "数据结构演示课",
            "questionCount": 10,
            "practicedCount": 5,
            "correctCount": 3,
            "wrongCount": 2,
            "accuracy": 60.0,
            "mistakeCount": 2,
            "weakChapters": [{"chapter": "栈", "practicedCount": 3, "accuracy": 33.3}],
            "recommendations": ["优先复习「栈」：已练 3 题，正确率 33.3%。"],
            "notice": "只统计客观题自动判分记录。",
        }
        text = _compose_reply(self._state("student.study_report", data))
        self.assertIn("练过 5 题", text)
        self.assertIn("正确率 60.0%", text)
        self.assertIn("薄弱章节", text)
        self.assertIn("优先复习「栈」", text)

    def test_mistakes_reply_shows_answer_and_analysis(self):
        data = [
            {
                "id": 1,
                "title": "入栈顺序",
                "chapter": "栈",
                "source": "练习",
                "answer": "A",
                "referenceAnswer": "B",
                "analysis": "栈是后进先出。",
            }
        ]
        text = _compose_reply(self._state("student.mistakes", data))
        self.assertIn("1 道错题", text)
        self.assertIn("我的答案：A", text)
        self.assertIn("正确答案：B", text)
        self.assertIn("栈是后进先出", text)


if __name__ == "__main__":
    unittest.main()
