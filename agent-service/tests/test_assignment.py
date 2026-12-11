"""作业域路由：查/布置的意图切分 + 截止时间解析。"""
from __future__ import annotations

import unittest
from datetime import datetime

from app.routing.router import parse_deadline, route


class AssignmentRouteTest(unittest.TestCase):
    def test_list(self):
        for text in ("我布置了哪些作业", "我布置的作业", "我的作业"):
            result = route(text)
            self.assertEqual(result["kind"], "action", text)
            self.assertEqual(result["tool"], "assignment.list", text)
            self.assertEqual(result["args"], {}, text)

    def test_list_by_course_and_class(self):
        result = route("《数据结构演示课》的 1 班有哪些作业")
        self.assertEqual(result["tool"], "assignment.list")
        self.assertEqual(result["args"]["courseName"], "数据结构演示课")
        self.assertEqual(result["args"]["className"], "1 班")

    def test_create_full(self):
        result = route("在《数据结构演示课》的 1 班布置作业《实验一》，下周五截止")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "assignment.create")
        args = result["args"]
        self.assertEqual(args["courseName"], "数据结构演示课")
        self.assertEqual(args["title"], "实验一")
        self.assertEqual(args["className"], "1 班")
        self.assertIn("deadline", args)

    def test_create_course_only(self):
        # 用相对日期：硬编码绝对日期会随时间过期，路由会把「已过期截止」判成缺字段
        result = route("在《操作系统原理》下布置作业《报告》，下周五截止")
        self.assertEqual(result["tool"], "assignment.create")
        self.assertEqual(result["args"]["courseName"], "操作系统原理")
        self.assertNotIn("className", result["args"])
        self.assertRegex(result["args"]["deadline"], r"^\d{4}-\d{2}-\d{2}T23:59:00$")

    def test_create_missing_fields_asks_back(self):
        for text in ("给学生布置作业", "布置作业《实验三》"):
            result = route(text)
            self.assertEqual(result["kind"], "clarify", text)
            self.assertIn("还缺", result["reply"], text)

    def test_other_domains_not_handled(self):
        for text in ("提交作业", "作业成绩怎么样", "给我批改作业"):
            self.assertNotEqual(route(text).get("tool"), "assignment.list", text)
            self.assertNotEqual(route(text).get("tool"), "assignment.create", text)

    def test_course_intents_not_hijacked(self):
        self.assertEqual(route("把《操作系统原理》的章节都看一下")["tool"], "chapter.list")
        self.assertEqual(route("帮我建一门《编译原理》")["tool"], "course.create")


class DeadlineParseTest(unittest.TestCase):
    NOW = datetime(2026, 11, 18, 10, 0)

    def parse(self, text):
        return parse_deadline(text, self.NOW)

    def test_explicit_date_time(self):
        self.assertEqual(self.parse("2026-12-01 18:00"), "2026-12-01T18:00:00")

    def test_explicit_date_only(self):
        self.assertEqual(self.parse("2026-12-01"), "2026-12-01T23:59:00")

    def test_month_day(self):
        self.assertEqual(self.parse("12月1日 08:30"), "2026-12-01T08:30:00")

    def test_relative_day(self):
        self.assertEqual(self.parse("明天 18:00"), "2026-11-19T18:00:00")
        self.assertEqual(self.parse("后天"), "2026-11-20T23:59:00")

    def test_next_week(self):
        self.assertEqual(self.parse("下周五"), "2026-11-27T23:59:00")

    def test_this_week(self):
        self.assertEqual(self.parse("本周五"), "2026-11-20T23:59:00")

    def test_past_returns_none(self):
        self.assertIsNone(self.parse("2026-01-01"))
        # “11月1日”在 11 月 18 日看来已经过去，但按“明年”规则会落到 2027 年，
        # 这不是 bug，是规则本身。这里只断言它不会返回 2026 年的过去时间。
        self.assertNotEqual(self.parse("11月1日"), "2026-11-01T23:59:00")


if __name__ == "__main__":
    unittest.main()
