"""课程归档 / 恢复 + 教学班恢复测试。

覆盖：工具声明（course.archive 公开 R2、course.restore、course.manage_list、class.restore）/
路由（归档/恢复课程、恢复教学班、不抢章节/测验/活动）/ 归档课程按 ARCHIVED 列表解析 /
写后回读 / 回复文案 / 权限与参数归一化。
不依赖 VTR 服务与真实模型：所有接口调用都用 mock 顶掉。
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

COURSE = "数据结构演示课"
ACTIVE_COURSES = [
    {"id": 10, "courseName": COURSE, "status": "ACTIVE"},
    {"id": 11, "courseName": "操作系统原理", "status": "ACTIVE"},
]
ARCHIVED_COURSES = [
    {"id": 12, "courseName": "离散数学", "status": "ARCHIVED"},
]


class CourseArchiveToolsTest(unittest.TestCase):
    def setUp(self):
        from app.tools.registry import load_tools

        self.tools = load_tools()

    def test_archive_is_public_r2(self):
        spec = self.tools["course.archive"]
        self.assertFalse(spec.internal)
        self.assertEqual(spec.risk, "R2")
        self.assertEqual(spec.method, "POST")
        self.assertEqual(spec.path, "/api/courses/{courseId}/archive")

    def test_restore_is_r2(self):
        spec = self.tools["course.restore"]
        self.assertFalse(spec.internal)
        self.assertEqual(spec.risk, "R2")
        self.assertEqual(spec.path, "/api/courses/{courseId}/restore")

    def test_manage_list_reads_archived(self):
        spec = self.tools["course.manage_list"]
        self.assertEqual(spec.risk, "R0")
        self.assertEqual(spec.method, "GET")
        self.assertEqual(spec.path, "/api/courses/manage")
        self.assertIn("status", spec.query)

    def test_class_restore_is_r2(self):
        spec = self.tools["class.restore"]
        self.assertEqual(spec.risk, "R2")
        self.assertEqual(spec.path, "/api/classrooms/{id}/restore")

    def test_agent_policy_covers_new_tools(self):
        from app.guard.tool_policy import tool_allowed

        for agent, name in (
            ("course-builder", "course.archive"),
            ("course-builder", "course.restore"),
            ("course-builder", "course.manage_list"),
            ("class-builder", "class.restore"),
        ):
            ok, reason = tool_allowed(agent, name)
            self.assertTrue(ok, f"{agent} -> {name}: {reason}")

    def test_course_name_satisfies_required_id(self):
        from app.tools.registry import get_tool, missing_required

        for name in ("course.archive", "course.restore"):
            spec = get_tool(name)
            self.assertEqual(missing_required(spec, {"courseName": COURSE}), [], name)


class CourseArchiveRoutingTest(unittest.TestCase):
    def _route(self, text: str) -> dict:
        from app.routing.router import route

        return route(text)

    def test_archive_course(self):
        result = self._route(f"归档课程《{COURSE}》")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "course.archive")
        self.assertEqual(result["args"], {"courseName": COURSE})

    def test_restore_course(self):
        result = self._route(f"恢复课程《{COURSE}》")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "course.restore")
        self.assertEqual(result["args"], {"courseName": COURSE})

    def test_archive_course_without_name_asks_back(self):
        result = self._route("归档课程")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("哪门课程", result["reply"])

    def test_restore_course_without_name_asks_back(self):
        result = self._route("恢复课程")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("哪门课程", result["reply"])

    def test_restore_class(self):
        result = self._route(f"恢复《{COURSE}》的 1 班")
        self.assertEqual(result["tool"], "class.restore")
        self.assertIn("1 班", result["args"]["className"])

    def test_archive_class_not_hijacked(self):
        result = self._route(f"归档《{COURSE}》的 1 班")
        self.assertEqual(result["tool"], "class.archive")

    def test_manage_list_request(self):
        self.assertEqual(self._route("我管理的课程")["tool"], "course.manage_list")

    def test_archived_courses_request(self):
        result = self._route("已归档的课程有哪些")
        self.assertEqual(result["tool"], "course.manage_list")
        self.assertEqual(result["args"], {"status": "ARCHIVED"})

    def test_view_archived_courses_phrasings(self):
        for text in ("查看归档课程", "我归档的课", "看看已归档的课程"):
            result = self._route(text)
            self.assertEqual(result["tool"], "course.manage_list", text)
            self.assertEqual(result["args"], {"status": "ARCHIVED"}, text)

    def test_view_archived_classes(self):
        for text in ("查看已归档教学班", "归档的班级有哪些"):
            result = self._route(text)
            self.assertEqual(result["tool"], "class.list", text)
            self.assertEqual(result["args"], {"status": "ARCHIVED"}, text)

    def test_remove_student_without_class_asks_back(self):
        for text in ("移除学生", "教学班里移除张三"):
            result = self._route(text)
            self.assertEqual(result["kind"], "clarify", text)
            self.assertIn("哪个班", result["reply"], text)

    def test_delete_course_points_to_archive(self):
        for text in ("删除课程", "删掉课程《数据结构》"):
            result = self._route(text)
            self.assertEqual(result["kind"], "help", text)
            self.assertIn("归档课程", result["reply"], text)

    def test_delete_chapter_is_honest(self):
        result = self._route("删除章节")
        self.assertEqual(result["kind"], "help")
        self.assertIn("章节删除还没接", result["reply"])

    def test_status_question_is_read_only(self):
        result = self._route(f"《{COURSE}》归档了吗")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "course.manage_list")
        self.assertEqual(result["args"], {"keyword": COURSE})

    def test_how_to_archive_is_help(self):
        result = self._route(f"怎么归档课程《{COURSE}》")
        self.assertEqual(result["kind"], "help")
        self.assertNotIn("tool", result)
        self.assertIn("归档课程《", result["reply"])

    def test_polite_request_still_archives(self):
        for text in (
            f"能不能帮我归档课程《{COURSE}》",
            f"能不能把《{COURSE}》归档",
        ):
            result = self._route(text)
            self.assertEqual(result["tool"], "course.archive", text)
            self.assertEqual(result["args"], {"courseName": COURSE}, text)

    def test_archive_course_without_mark_word(self):
        """「把《X》归档」也认：只有一个书名号、没有别的领域词时，X 就是课程。"""
        result = self._route(f"把《{COURSE}》归档")
        self.assertEqual(result["tool"], "course.archive")
        self.assertEqual(result["args"], {"courseName": COURSE})

    def test_restore_course_without_mark_word(self):
        result = self._route(f"《{COURSE}》恢复")
        self.assertEqual(result["tool"], "course.restore")

    def test_chapter_archive_is_unsupported_help(self):
        result = self._route("归档章节《第一章》")
        self.assertEqual(result["kind"], "help")
        self.assertIn("章节", result["reply"])
        self.assertNotIn("tool", result)

    def test_exam_archive_needs_course(self):
        """「归档考试《X》」只有一个书名号：X 是考试标题，先反问课程名，不猜。"""
        result = self._route("归档考试《期中考试》")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("哪门课", result["reply"])
        self.assertNotIn("tool", result)

    def test_exam_restore_is_unsupported_help(self):
        result = self._route("恢复考试《期中考试》")
        self.assertEqual(result["kind"], "help")
        self.assertIn("恢复", result["reply"])
        self.assertNotIn("tool", result)

    def test_other_archive_intents_not_hijacked(self):
        cases = {
            f"归档《{COURSE}》的章节《第一章》": "course.archive",
            f"归档课程《{COURSE}》的测验": "course.archive",
            f"归档教研活动《集体备课》": "course.archive",
            f"归档考试《期中考试》": "course.archive",
        }
        for text, forbidden in cases.items():
            result = self._route(text)
            self.assertNotEqual(result.get("tool"), forbidden, text)


class ResolveArchivedCourseTest(unittest.TestCase):
    def _state(self):
        return {"token": "t0k", "results": []}

    def test_exact_name(self):
        from app.graph.main_agent import _resolve_archived_course

        state = self._state()
        with patch("app.graph.main_agent.call_tool", return_value=ARCHIVED_COURSES):
            resolved = _resolve_archived_course(state, {"courseName": "离散数学"})
        self.assertEqual(resolved, 12)

    def test_fuzzy_is_not_guessed(self):
        """归档 / 恢复改可见性，相近名只列出来，不自动选中。"""
        from app.graph.main_agent import _resolve_archived_course

        state = self._state()
        with patch("app.graph.main_agent.call_tool", return_value=ARCHIVED_COURSES):
            resolved = _resolve_archived_course(state, {"courseName": "离散"})
        self.assertIsNone(resolved)
        self.assertIn("离散数学", state["reply"])

    def test_missing_lists_archived(self):
        from app.graph.main_agent import _resolve_archived_course

        state = self._state()
        with patch("app.graph.main_agent.call_tool", return_value=ARCHIVED_COURSES):
            resolved = _resolve_archived_course(state, {"courseName": "数据结构演示课"})
        self.assertIsNone(resolved)
        self.assertIn("已归档", state["reply"])
        self.assertIn("离散数学", state["reply"])

    def test_empty_name_asks_back(self):
        from app.graph.main_agent import _resolve_archived_course

        state = self._state()
        self.assertIsNone(_resolve_archived_course(state, {}))
        self.assertIn("恢复哪门课", state["reply"])

    def test_permission_error_is_honest(self):
        from app.graph.main_agent import _resolve_archived_course
        from app.tools.registry import ToolError

        state = self._state()
        error = ToolError("没有权限", code=403)
        with patch("app.graph.main_agent.call_tool", side_effect=error):
            resolved = _resolve_archived_course(state, {"courseName": "离散数学"})
        self.assertIsNone(resolved)
        self.assertIn("没有权限", state["reply"])


class PrepareArchiveActionTest(unittest.TestCase):
    def test_prepare_archive_uses_active_list(self):
        from app.graph.main_agent import _prepare_action

        state = {"token": "t0k"}
        with patch("app.graph.main_agent.call_tool", return_value=ACTIVE_COURSES):
            prepared = _prepare_action(state, "course.archive", {"courseName": COURSE})
        self.assertEqual(prepared["courseId"], 10)

    def test_prepare_restore_uses_archived_list(self):
        from app.graph.main_agent import _prepare_action

        state = {"token": "t0k"}
        with patch("app.graph.main_agent.call_tool", return_value=ARCHIVED_COURSES):
            prepared = _prepare_action(state, "course.restore", {"courseName": "离散数学"})
        self.assertEqual(prepared["courseId"], 12)

    def test_prepare_class_restore_looks_in_archived(self):
        from app.graph.main_agent import _prepare_action

        state = {"token": "t0k"}
        archived = [{"id": 9, "className": f"{COURSE} 1 班", "status": "ARCHIVED"}]
        with patch("app.graph.main_agent.call_tool", return_value={"list": archived}):
            prepared = _prepare_action(state, "class.restore", {"className": "1 班"})
        self.assertEqual(prepared["classId"], 9)


class ArchiveVerifyTest(unittest.TestCase):
    def test_course_archived_status_is_checked(self):
        from app.graph.main_agent import _verify_course_archived

        state = {"token": "t", "results": []}
        rows = [{"id": 10, "courseName": COURSE, "status": "ARCHIVED"}]
        with patch("app.graph.main_agent.call_tool", return_value=rows):
            payload = _verify_course_archived(state, 10)
        self.assertTrue(payload["verified"])
        self.assertTrue(payload["archived"])
        self.assertEqual(payload["status"], "ARCHIVED")

    def test_course_archived_still_present(self):
        from app.graph.main_agent import _verify_course_archived

        state = {"token": "t", "results": []}
        with patch("app.graph.main_agent.call_tool", return_value=ACTIVE_COURSES):
            payload = _verify_course_archived(state, 10)
        self.assertFalse(payload["verified"])

    def test_course_archived_missing_is_not_success(self):
        """不在 manage 列表里 ≠ 归档成功；不能靠「列表里看不到」假装成功。"""
        from app.graph.main_agent import _verify_course_archived

        state = {"token": "t", "results": []}
        remaining = [c for c in ACTIVE_COURSES if c["id"] != 10]
        with patch("app.graph.main_agent.call_tool", return_value=remaining):
            payload = _verify_course_archived(state, 10)
        self.assertFalse(payload["verified"])

    def test_course_restored_back_in_list(self):
        from app.graph.main_agent import _verify_course_restored

        state = {"token": "t", "results": []}
        with patch("app.graph.main_agent.call_tool", return_value=ACTIVE_COURSES):
            payload = _verify_course_restored(state, 10)
        self.assertTrue(payload["verified"])
        self.assertTrue(payload["restored"])

    def test_course_restore_still_archived_is_not_success(self):
        from app.graph.main_agent import _verify_course_restored

        state = {"token": "t", "results": []}
        rows = [{"id": 10, "courseName": COURSE, "status": "ARCHIVED"}]
        with patch("app.graph.main_agent.call_tool", return_value=rows):
            payload = _verify_course_restored(state, 10)
        self.assertFalse(payload["verified"])
        self.assertFalse(payload["restored"])

    def test_class_restored_back_in_list(self):
        from app.graph.main_agent import _verify_class_restored

        state = {"token": "t", "results": []}
        classes = [{"id": 1, "className": f"{COURSE} 1 班"}]
        with patch("app.graph.main_agent.call_tool", return_value={"list": classes}):
            payload = _verify_class_restored(state, 1)
        self.assertTrue(payload["verified"])
        self.assertTrue(payload["restored"])


class ClassImpactTest(unittest.TestCase):
    def _prepare(self, tool, name, rows):
        from app.graph.main_agent import _prepare_action

        state = {"token": "t0k"}
        with patch("app.graph.main_agent.call_tool", return_value={"list": rows}):
            return _prepare_action(state, tool, {"className": name})

    def test_archive_impact_is_about_visibility(self):
        prepared = self._prepare("class.archive", "1 班", [{"id": 1, "className": "1 班"}])
        self.assertIn("学生关系保留", prepared["_impact"])
        self.assertNotIn("移出", prepared["_impact"])

    def test_restore_impact_is_about_visibility(self):
        prepared = self._prepare(
            "class.restore", "1 班", [{"id": 1, "className": "1 班", "status": "ARCHIVED"}]
        )
        self.assertIn("重新出现在默认列表", prepared["_impact"])
        self.assertNotIn("移出", prepared["_impact"])


class ArchiveLinksTest(unittest.TestCase):
    def test_course_archive_links_to_course_page(self):
        from app.links import target_for

        label, path = target_for("course.archive", {"courseName": COURSE, "courseId": 10}, None)
        self.assertIn(COURSE, label)
        self.assertEqual(path, "/courseware?courseId=10")

    def test_class_restore_links_to_workspace(self):
        from app.links import target_for

        label, path = target_for("class.restore", {"className": "1 班", "courseId": 10}, None)
        self.assertIn("1 班", label)
        self.assertEqual(path, "/courses/10")


class ArchiveReplyTest(unittest.TestCase):
    def _reply(self, tool, data, args, **extra):
        from app.graph.main_agent import _compose_reply

        state = {
            "action": {"tool": tool, "args": args},
            "result": data,
            "results": [],
            **extra,
        }
        return _compose_reply(state)

    def test_archive_reply(self):
        text = self._reply(
            "course.archive",
            {"courseId": 10, "verified": True, "archived": True},
            {"courseName": COURSE, "courseId": 10},
            courseName=COURSE,
        )
        self.assertIn(f"已归档课程《{COURSE}》", text)
        self.assertIn("回读确认", text)

    def test_restore_reply(self):
        text = self._reply(
            "course.restore",
            {"courseId": 10, "verified": True, "restored": True},
            {"courseName": COURSE, "courseId": 10},
            courseName=COURSE,
        )
        self.assertIn(f"已恢复课程《{COURSE}》", text)
        self.assertIn("学生可以看到了", text)

    def test_manage_list_reply_shows_status(self):
        text = self._reply(
            "course.manage_list",
            [
                {"id": 10, "courseName": COURSE, "status": "ACTIVE"},
                {"id": 17, "courseName": "P8观测演示课", "status": "ARCHIVED"},
            ],
            {},
        )
        self.assertIn("我管理的课程共 2 门", text)
        self.assertIn(f"《{COURSE}》— 授课中", text)
        self.assertIn("《P8观测演示课》— 已归档", text)
        self.assertIn("恢复课程", text)

    def test_manage_list_reply_archived_only(self):
        text = self._reply(
            "course.manage_list",
            [{"id": 17, "courseName": "P8观测演示课", "status": "ARCHIVED"}],
            {"status": "ARCHIVED"},
        )
        self.assertIn("已归档", text)
        self.assertIn("P8观测演示课", text)

    def test_manage_list_empty_by_status(self):
        text = self._reply("course.manage_list", [], {"status": "ARCHIVED"})
        self.assertIn("没有已归档的课程", text)

    def test_manage_list_empty_by_keyword(self):
        text = self._reply("course.manage_list", [], {"keyword": COURSE})
        self.assertIn(COURSE, text)
        self.assertIn("说全一点", text)

    def test_class_list_reply_archived(self):
        text = self._reply(
            "class.list",
            [{"id": 9, "className": "1 班", "status": "ARCHIVED"}],
            {"status": "ARCHIVED"},
        )
        self.assertIn("已归档的教学班", text)
        self.assertIn("1 班", text)

    def test_verify_failed_is_honest(self):
        text = self._reply(
            "course.archive",
            {"courseId": 10, "verified": False},
            {"courseName": COURSE, "courseId": 10},
            courseName=COURSE,
        )
        self.assertIn("建议去课程页核对", text)
        self.assertNotIn("回读确认", text)


if __name__ == "__main__":
    unittest.main()
