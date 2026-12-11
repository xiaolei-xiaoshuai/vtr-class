"""课程资源上传（ai-resource.upload）测试。

覆盖：
1. yaml 声明：multipart=True、required=[file, courseId]、risk=R2
2. 路由分流：资源语句 → ai-resource.upload；课件语句 → 不抢
3. 执行：mock httpx，断言 multipart files 被传入
4. 回复文案：PENDING_REVIEW 时提示「审核通过前学生检索不到」
5. links.py：入口指向 /courseware?courseId=（课程资源在课程页里，没有独立路由）
"""

import unittest
from unittest.mock import patch

from app.routing.router import extract_ai_resource_write_request, route


class AiResourceToolsTest(unittest.TestCase):
    def test_tools_loaded(self):
        from app.tools.registry import get_tool

        self.assertIsNotNone(get_tool("ai-resource.upload"))
        self.assertIsNotNone(get_tool("ai-resource.list"))

    def test_upload_is_multipart(self):
        from app.tools.registry import get_tool

        spec = get_tool("ai-resource.upload")
        self.assertTrue(getattr(spec, "multipart", False))

    def test_upload_is_r2(self):
        from app.tools.registry import get_tool

        spec = get_tool("ai-resource.upload")
        self.assertEqual(spec.risk, "R2")
        self.assertEqual(spec.method, "POST")

    def test_upload_requires_file_and_course(self):
        from app.tools.registry import get_tool

        spec = get_tool("ai-resource.upload")
        required = set(spec.required or [])
        self.assertIn("file", required)
        self.assertIn("courseId", required)

    def test_list_is_read_only(self):
        from app.tools.registry import get_tool

        spec = get_tool("ai-resource.list")
        self.assertEqual(spec.risk, "R0")
        self.assertEqual(spec.method, "GET")


class AiResourceRouteTest(unittest.TestCase):
    def test_upload_intent(self):
        r = extract_ai_resource_write_request("把《数据结构讲义.pdf》上传到《数据结构演示课》的课程资源")
        self.assertIsNotNone(r)
        self.assertEqual(r["kind"], "action")
        self.assertEqual(r["tool"], "ai-resource.upload")
        self.assertEqual(r["args"]["fileName"], "数据结构讲义.pdf")
        self.assertEqual(r["args"]["courseName"], "数据结构演示课")

    def test_courseware_not_hijacked(self):
        """「上传课件」必须留给 courseware 规则，不被 ai-resource 抢。"""
        self.assertIsNone(extract_ai_resource_write_request("上传课件《第1章.pdf》到《数据结构演示课》"))
        self.assertIsNone(extract_ai_resource_write_request("传个PPT到数据结构课"))

    def test_read_intent_not_write(self):
        self.assertIsNone(extract_ai_resource_write_request("看看《数据结构演示课》有哪些课程资源"))

    def test_missing_fields_clarify(self):
        r = extract_ai_resource_write_request("把资料上传到课程资源")
        self.assertEqual(r["kind"], "clarify")
        self.assertIn("课程名", r["reply"])

    def test_route_dispatches(self):
        r = route("把《数据结构讲义.pdf》上传到《数据结构演示课》的课程资源")
        self.assertEqual(r.get("tool"), "ai-resource.upload")


class AiResourceReadRouteTest(unittest.TestCase):
    def test_read_intent_routes_to_list(self):
        r = route("《数据结构演示课》有哪些课程资源")
        self.assertEqual(r["kind"], "action")
        self.assertEqual(r["tool"], "ai-resource.list")
        self.assertEqual(r["args"]["courseName"], "数据结构演示课")

    def test_read_without_course_defers_to_memory(self):
        """「看看这门课的课程资源」不在路由阶段反问，交给执行阶段查会话记忆。"""
        r = route("看看这门课的课程资源")
        self.assertEqual(r.get("tool"), "ai-resource.list")
        self.assertNotIn("courseName", r["args"])

    def test_courseware_still_wins(self):
        r = route("看看《数据结构演示课》的课件")
        self.assertEqual(r.get("tool"), "courseware.list")

    def test_admin_actions_not_routed(self):
        for text in ("审核课程资源", "重建课程资源索引"):
            r = route(text)
            self.assertNotEqual(r.get("tool"), "ai-resource.list", text)


class AiResourcePrepareTest(unittest.TestCase):
    def _prepare(self, raw_args, attachments=None, courses=None):
        from unittest.mock import patch as _patch

        from app.graph import main_agent

        state = {"token": "t0k", "user_id": 52, "session_id": "s1"}
        if attachments is not None:
            state["attachments"] = attachments
        rows = courses if courses is not None else [{"id": 1, "courseName": "数据结构演示课"}]
        with _patch.object(main_agent, "call_tool", lambda *a, **k: rows), _patch.object(
            main_agent.store, "get_session_course", lambda *a, **k: None
        ), _patch.object(main_agent.store, "get_user_memory", lambda *a, **k: None):
            args = main_agent._prepare_action(state, "ai-resource.upload", raw_args)
        return args, state

    def test_resolves_course_and_attachment(self):
        args, state = self._prepare(
            {"courseName": "数据结构演示课", "fileName": "讲义.pdf"},
            attachments=[{
                "fileName": "讲义.pdf",
                "fileType": "application/pdf",
                "fileSize": 81,
                "filePath": "/tmp/agent/attachments/x.pdf",
            }],
        )
        self.assertEqual(args["courseId"], 1)
        self.assertEqual(args["filePath"], "/tmp/agent/attachments/x.pdf")
        self.assertEqual(args["fileName"], "讲义.pdf")
        self.assertEqual(args["title"], "讲义.pdf")

    def test_single_attachment_used_when_name_differs(self):
        args, _ = self._prepare(
            {"courseName": "数据结构演示课", "fileName": "别的名字.pdf"},
            attachments=[{
                "fileName": "讲义.pdf",
                "fileType": "application/pdf",
                "filePath": "/tmp/agent/attachments/x.pdf",
            }],
        )
        self.assertEqual(args["fileName"], "讲义.pdf")

    def test_missing_attachment_asks_back(self):
        args, state = self._prepare({"courseName": "数据结构演示课", "fileName": "讲义.pdf"})
        self.assertIsNone(args)
        self.assertIn("附件", state["reply"])

    def test_multiple_attachments_asks_which(self):
        args, state = self._prepare(
            {"courseName": "数据结构演示课"},
            attachments=[
                {"fileName": "a.pdf", "filePath": "/tmp/a.pdf"},
                {"fileName": "b.pdf", "filePath": "/tmp/b.pdf"},
            ],
        )
        self.assertIsNone(args)
        self.assertIn("a.pdf", state["reply"])
        self.assertIn("b.pdf", state["reply"])

    def test_list_uses_session_course(self):
        from unittest.mock import patch as _patch

        from app.graph import main_agent

        state = {"token": "t0k", "user_id": 52, "session_id": "s1"}
        with _patch.object(
            main_agent, "call_tool", lambda *a, **k: [{"id": 1, "courseName": "数据结构演示课"}]
        ), _patch.object(main_agent.store, "get_session_course", lambda *a, **k: "数据结构演示课"), _patch.object(
            main_agent.store, "get_user_memory", lambda *a, **k: None
        ):
            args = main_agent._prepare_action(state, "ai-resource.list", {})
        self.assertEqual(args["courseId"], 1)

    def test_list_without_course_asks_back(self):
        from unittest.mock import patch as _patch

        from app.graph import main_agent

        state = {"token": "t0k", "user_id": 52, "session_id": "s1"}
        with _patch.object(main_agent.store, "get_session_course", lambda *a, **k: None), _patch.object(
            main_agent.store, "get_user_memory", lambda *a, **k: None
        ):
            args = main_agent._prepare_action(state, "ai-resource.list", {})
        self.assertIsNone(args)
        self.assertIn("哪门课", state["reply"])


class AiResourceExecuteTest(unittest.TestCase):
    def test_upload_sends_multipart(self):
        from app.tools.registry import call_tool, get_tool

        spec = get_tool("ai-resource.upload")
        captured = {}

        class FakeResp:
            status_code = 200

            def json(self):
                return {"code": 200, "message": "ok", "data": {"id": 9, "status": "PENDING_REVIEW"}}

        def fake_request(self, method, url, **kwargs):
            captured["method"] = method
            captured["url"] = url
            captured["files"] = kwargs.get("files")
            captured["data"] = kwargs.get("data")
            return FakeResp()

        with patch("httpx.Client.request", fake_request):
            call_tool(
                spec,
                {"courseId": 1, "fileContent": "aGVsbG8=", "fileName": "讲义.pdf"},
                "t0k",
            )

        self.assertEqual(captured["method"], "POST")
        self.assertIn("/api/ai/course-resources", captured["url"])
        self.assertIsNotNone(captured["files"], "multipart 必须传 files")
        self.assertIn("file", captured["files"])
        # 其它 body 字段必须作为 multipart 表单字段一起发，否则后端 400 缺 courseId
        self.assertEqual((captured["data"] or {}).get("courseId"), "1")
        # 本地路径 / 文件名这类只在 agent 侧用的键不能混进表单
        for key in ("filePath", "fileContent", "fileName", "fileType", "fileSize", "file"):
            self.assertNotIn(key, captured["data"] or {})


class AiResourceReplyTest(unittest.TestCase):
    def _reply(self, tool, data, args, **extra):
        from app.graph.main_agent import _compose_reply

        state = {"action": {"tool": tool, "args": args}, "result": data, "results": [], **extra}
        return _compose_reply(state)

    def test_pending_review_mentions_student_invisible(self):
        text = self._reply(
            "ai-resource.upload",
            {"id": 9, "status": "PENDING_REVIEW", "fileName": "讲义.pdf"},
            {"courseId": 1, "courseName": "数据结构演示课", "fileName": "讲义.pdf"},
        )
        self.assertIn("审核", text)
        self.assertIn("检索不到", text)

    def test_approved_mentions_uploaded(self):
        text = self._reply(
            "ai-resource.upload",
            {"id": 9, "status": "APPROVED", "fileName": "讲义.pdf"},
            {"courseId": 1, "courseName": "数据结构演示课", "fileName": "讲义.pdf"},
        )
        self.assertIn("讲义.pdf", text)


class AiResourceLinksTest(unittest.TestCase):
    def test_link_points_to_course_resources(self):
        from app.links import target_for

        target = target_for(
            "ai-resource.upload",
            {"courseId": 1, "courseName": "数据结构演示课"},
            {"id": 9},
        )
        self.assertIsNotNone(target)
        label, path = target
        self.assertIn("数据结构演示课", label)
        # 课程资源没有独立路由：核对入口指向课程页（/courseware?courseId=）
        self.assertIn("/courseware", path)
        self.assertIn("courseId=1", path)


if __name__ == "__main__":
    unittest.main()
