"""路由规则测试：DAG 编译、写操作排除、只读批、建课批量。

只测规则，不打 VTR。
"""
from __future__ import annotations

import unittest

from app.routing.router import extract_dag_request, route


class DagRoutingTest(unittest.TestCase):
    def test_three_parts_compile_to_fanout_plus_compose(self):
        req = extract_dag_request("把《操作系统原理》的课程详情、章节、课件都拉一遍，汇总给我")
        self.assertIsNotNone(req)
        self.assertEqual(req["courseName"], "操作系统原理")
        nodes = req["dag"]
        self.assertEqual([n["id"] for n in nodes], ["n1", "n2", "n3", "n4"])
        self.assertEqual([n["tool"] for n in nodes[:3]], ["course.detail", "chapter.list", "courseware.list"])
        self.assertEqual(nodes[3]["kind"], "compose")
        self.assertEqual(nodes[3]["deps"], ["n1", "n2", "n3"])
        self.assertEqual(nodes[0]["deps"], [])

    def test_two_parts_still_compile(self):
        req = extract_dag_request("《操作系统原理》的详情和章节一起看")
        self.assertIsNotNone(req)
        self.assertEqual(len(req["dag"]), 3)
        self.assertEqual([n["tool"] for n in req["dag"][:2]], ["course.detail", "chapter.list"])

    def test_write_never_becomes_dag(self):
        for text in (
            "在《操作系统原理》下加一章：测试章",
            "在《操作系统原理》下加课件《第9章.pdf》并看一下详情和章节",
            "把《操作系统原理》的章节和课件都删掉",
        ):
            self.assertIsNone(extract_dag_request(text), text)

    def test_single_part_is_not_dag(self):
        self.assertIsNone(extract_dag_request("把《操作系统原理》的详情都看一下"))

    def test_no_course_name_is_not_dag(self):
        self.assertIsNone(extract_dag_request("把详情和章节都看一下"))

    def test_read_batch_is_not_dag(self):
        # 没有"都/一起/汇总"这类词，应走两条只读并发，而不是任务图
        result = route("看看《操作系统原理》的章节和课件")
        self.assertEqual(result["kind"], "action")
        self.assertFalse(result.get("dag"))
        self.assertEqual([s["tool"] for s in result["steps"]], ["chapter.list", "courseware.list"])

    def test_dag_route_shape(self):
        result = route("把《操作系统原理》的详情、章节、课件一起看，汇总给我")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "course.detail")
        self.assertEqual(len(result["dag"]), 4)
        self.assertIn("任务图", result["reason"])

    def test_multi_write_with_class_after_chapters(self):
        result = route(
            "帮我建一门《P8观测演示课》，加两章：绪论、线性表，"
            "再给量子力学班布置作业《实验一》，下周五截止"
        )
        steps = result["steps"]
        self.assertEqual(
            [step["tool"] for step in steps],
            ["course.create", "chapter.create", "chapter.create", "assignment.create"],
        )
        self.assertEqual([step["args"].get("chapterTitle") for step in steps[1:3]], ["绪论", "线性表"])
        self.assertEqual(steps[3]["args"]["className"], "量子力学班")
        self.assertEqual(steps[3]["args"]["title"], "实验一")

    def test_write_still_routes_to_single_tool(self):
        result = route("在《操作系统原理》下加一章：测试章")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "chapter.create")
        self.assertFalse(result.get("dag"))

    def test_course_name_without_book_marks(self):
        result = route("把操作系统原理的详情和章节一起看")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["args"]["courseName"], "操作系统原理")
        self.assertEqual(len(result["dag"]), 3)

    def test_course_name_with_zhemenke(self):
        result = route("看看操作系统原理这门课的章节和课件")
        self.assertEqual([s["tool"] for s in result["steps"]], ["chapter.list", "courseware.list"])
        self.assertEqual(result["args"]["courseName"], "操作系统原理")

    def test_chapter_with_course_suffix(self):
        result = route("在操作系统原理这门课下面加一章：第9章")
        self.assertEqual(result["tool"], "chapter.create")
        self.assertEqual(result["args"]["courseName"], "操作系统原理")
        self.assertEqual(result["args"]["chapterTitle"], "第9章")

    def test_read_without_course_asks_which_course(self):
        result = route("把章节的详情和课件都看一下")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("要查哪门课", result["reply"])

    def test_fanout_over_all_courses(self):
        result = route("把所有课程的章节都数一下，汇总给我")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "course.list")
        self.assertEqual([p["tool"] for p in result["fanout"]["parts"]], ["chapter.list"])

    def test_fanout_two_parts(self):
        result = route("每门课的章节和课件都统计一下")
        self.assertEqual([p["tool"] for p in result["fanout"]["parts"]], ["chapter.list", "courseware.list"])

    def test_fanout_never_for_writes(self):
        self.assertNotIn("fanout", route("把每门课的章节都加一遍"))

    def test_single_read_not_course_list(self):
        cases = {
            "把《操作系统原理》的章节都看一下": "chapter.list",
            "《操作系统原理》的课件有哪些": "courseware.list",
            "《操作系统原理》的详情": "course.detail",
        }
        for text, tool in cases.items():
            result = route(text)
            self.assertEqual(result["tool"], tool, text)
            self.assertEqual(result["args"]["courseName"], "操作系统原理", text)

    def test_course_list_still_works(self):
        self.assertEqual(route("现在有哪些课程")["tool"], "course.list")

    def test_single_read_without_verb_or_marks(self):
        cases = {
            "操作系统的课件有哪些": "courseware.list",
            "操作系统的章节": "chapter.list",
            "操作系统的详情": "course.detail",
            "我想知道操作系统的章节": "chapter.list",
        }
        for text, tool in cases.items():
            result = route(text)
            self.assertEqual(result["tool"], tool, text)
            self.assertEqual(result["args"]["courseName"], "操作系统", text)

    def test_demonstrative_is_not_course_name(self):
        for text in ("那门课的课件", "这门课的章节"):
            self.assertNotEqual(route(text).get("tool"), "courseware.list", text)
            self.assertNotEqual(route(text).get("tool"), "chapter.list", text)

    def test_fanout_implied_by_all_courses(self):
        for text in ("所有课程的章节", "每门课的章节", "全部课程的课件"):
            result = route(text)
            self.assertEqual(result["kind"], "action", text)
            self.assertTrue(result.get("fanout"), text)


class AttachmentIntentTest(unittest.TestCase):
    """带附件的句子：文件名当标题，课程名可以只说一半。"""

    def test_course_in_marks(self):
        result = route("在《操作系统原理》下上传课件", ["第5章.pdf"])
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "courseware.create")
        self.assertEqual(result["args"]["courseName"], "操作系统原理")
        self.assertEqual(result["args"]["title"], "第5章.pdf")
        self.assertTrue(result.get("attachment"))

    def test_course_by_pattern(self):
        cases = {
            "把讲义传到操作系统": "操作系统",
            "上传课件到操作系统原理": "操作系统原理",
            "文件放到数据结构": None,
        }
        for text, course in cases.items():
            result = route(text, ["讲义.pdf"])
            if course is None:
                self.assertNotEqual(result.get("tool"), "courseware.create", text)
                continue
            self.assertEqual(result["tool"], "courseware.create", text)
            self.assertEqual(result["args"]["courseName"], course, text)

    def test_missing_course_asks_back(self):
        result = route("上传课件", ["讲义.pdf"])
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("哪门课", result["reply"])

    def test_read_intent_not_hijacked(self):
        result = route("现在有哪些课程", ["讲义.pdf"])
        self.assertEqual(result["tool"], "course.list")

    def test_no_attachment_keeps_old_behaviour(self):
        result = route("上传课件")
        self.assertNotEqual(result.get("tool"), "courseware.upload")


class ClassIntentTest(unittest.TestCase):
    """班级 / 学生只读意图：不能抢课程规则，也不能接写操作。"""

    def test_class_list(self):
        for text in ("我有哪些教学班", "我的班级", "看看班级列表"):
            result = route(text)
            self.assertEqual(result["tool"], "class.list", text)
            self.assertEqual(result["agent"], "class-builder", text)

    def test_students_by_class_name(self):
        cases = {
            "数据结构演示课那个班的学生名单": "数据结构演示课",
            "《数据结构演示课》班上有多少学生": "数据结构演示课",
        }
        for text, name in cases.items():
            result = route(text)
            self.assertEqual(result["tool"], "class.students", text)
            self.assertEqual(result["args"]["className"], name, text)

    def test_class_detail(self):
        result = route("数据结构演示课那个班的详情")
        self.assertEqual(result["tool"], "class.detail")
        self.assertEqual(result["args"]["className"], "数据结构演示课")

    def test_student_count(self):
        result = route("我有多少学生")
        self.assertEqual(result["tool"], "student.list")
        self.assertEqual(result["args"], {})

    def test_missing_class_asks_back(self):
        result = route("这个班的学生名单")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("哪个班", result["reply"])

    def test_write_words_not_handled(self):
        result = route("给这个班加个学生")
        self.assertNotEqual(result.get("tool"), "class.students")

    def test_chapter_title_uses_second_quoted_name(self):
        result = route("在《数据结构演示课》下加一个章节《验证链接演示章》")
        self.assertEqual(result["tool"], "chapter.create")
        self.assertEqual(result["args"]["courseName"], "数据结构演示课")
        self.assertEqual(result["args"]["chapterTitle"], "验证链接演示章")

    def test_chapter_add_after_course_with_spoken_phrase(self):
        result = route("在《数据结构演示课》下面再加一个章节《排序算法》")
        self.assertEqual(result["args"]["chapterTitle"], "排序算法")

    def test_chapter_called_phrase_strips_suffix(self):
        result = route("在《操作系统原理》下加一个叫进程调度的章节")
        self.assertEqual(result["args"]["chapterTitle"], "进程调度")

    def test_course_intents_not_hijacked(self):
        self.assertEqual(route("把《操作系统原理》的章节都看一下")["tool"], "chapter.list")
        self.assertEqual(route("帮我建一门《数据结构》")["tool"], "course.create")
        self.assertEqual(route("在《操作系统原理》下上传课件", ["x.pdf"])["tool"], "courseware.create")


if __name__ == "__main__":
    unittest.main()
