"""P2-3 论坛评论审核 + 管理员评论列表：工具声明、路由、回复、权限。

覆盖：
- forum.comment_audit（R2 / POST /api/forum/admin/comment/{id}/audit）
- forum.comments_list（R0 / GET /api/forum/admin/comments/{scope}）
- 「审核通过论坛评论 12」「驳回论坛评论 12，原因：…」
- 「看看待审核的论坛评论」「已驳回的论坛评论」→ 对应 scope
- 缺通过 / 驳回、缺评论编号 → 反问，不猜
- 不抢帖子审核 / 发评论 / 删评论
不依赖 VTR 服务与真实模型。
"""

from __future__ import annotations

import unittest

from app.graph.main_agent import _compose_reply
from app.routing.router import route


class ForumCommentToolsTest(unittest.TestCase):
    def setUp(self):
        from app.tools.registry import load_tools

        self.tools = load_tools()

    def test_tools_loaded(self):
        self.assertIn("forum.comment_audit", self.tools)
        self.assertIn("forum.comments_list", self.tools)

    def test_comment_audit_spec(self):
        spec = self.tools["forum.comment_audit"]
        self.assertEqual(spec.risk, "R2")
        self.assertEqual(spec.method, "POST")
        self.assertEqual(spec.path, "/api/forum/admin/comment/{id}/audit")
        self.assertIn("status", spec.body)
        self.assertIn("remark", spec.body)
        self.assertEqual(set(spec.required), {"id", "status"})
        self.assertEqual(spec.agent, "admin-builder")

    def test_comments_list_spec(self):
        spec = self.tools["forum.comments_list"]
        self.assertEqual(spec.risk, "R0")
        self.assertEqual(spec.method, "GET")
        self.assertEqual(spec.path, "/api/forum/admin/comments/{scope}")
        self.assertEqual(spec.defaults.get("page"), 1)
        self.assertEqual(spec.defaults.get("size"), 20)
        self.assertEqual(spec.agent, "admin-builder")


class ForumCommentRoutingTest(unittest.TestCase):
    def test_approve(self):
        result = route("审核通过论坛评论 12", role="ADMIN")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "forum.comment_audit")
        self.assertEqual(result["agent"], "admin-builder")
        self.assertEqual(result["args"], {"id": 12, "status": "APPROVED"})

    def test_reject_with_remark(self):
        result = route("驳回论坛评论 12，原因：与课程无关", role="ADMIN")
        self.assertEqual(result["tool"], "forum.comment_audit")
        self.assertEqual(result["args"]["status"], "REJECTED")
        self.assertEqual(result["args"]["remark"], "与课程无关")

    def test_audit_without_verdict_asks_back(self):
        result = route("审核论坛评论 12", role="ADMIN")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("通过", result["reply"])
        self.assertIn("驳回", result["reply"])

    def test_audit_without_id_asks_back(self):
        result = route("审核通过论坛评论", role="ADMIN")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("哪条评论", result["reply"])

    def test_pending_list(self):
        for text in ("看看待审核的论坛评论", "待审评论列表", "论坛未审核评论"):
            result = route(text, role="ADMIN")
            self.assertEqual(result["tool"], "forum.comments_list", text)
            self.assertEqual(result["args"]["scope"], "pending", text)

    def test_rejected_and_approved_lists(self):
        self.assertEqual(route("已驳回的论坛评论", role="ADMIN")["args"]["scope"], "rejected")
        self.assertEqual(route("已通过的论坛评论", role="ADMIN")["args"]["scope"], "approved")

    def test_all_list(self):
        for text in ("全部论坛评论", "所有论坛评论", "论坛评论列表"):
            self.assertEqual(route(text, role="ADMIN")["args"]["scope"], "all", text)

    def test_does_not_hijack_post_audit(self):
        result = route("审核通过论坛帖子《复盘》", role="ADMIN")
        self.assertEqual(result["tool"], "forum.audit")

    def test_does_not_hijack_post_comment(self):
        result = route("评论论坛帖子《复盘》：很有启发", role="ADMIN")
        self.assertEqual(result["tool"], "forum.comment")

    def test_does_not_hijack_delete_comment(self):
        result = route("删除论坛帖子《复盘》下评论：广告", role="ADMIN")
        self.assertEqual(result["tool"], "forum.delete_comment")

    def test_course_comment_is_not_forum_comment_audit(self):
        result = route("给活动《公开课》发评论：讲得好", role="TEACHER")
        self.assertNotEqual(result.get("tool"), "forum.comment_audit")


class ForumCommentReplyTest(unittest.TestCase):
    def _state(self, tool: str, data, **extra):
        state = {
            "action": {"tool": tool, "args": {"id": 12, "status": "APPROVED", "scope": "pending"}},
            "result": data,
            "results": [],
        }
        state.update(extra)
        return state

    def test_audit_approved_reply(self):
        text = _compose_reply(self._state("forum.comment_audit", None))
        self.assertIn("已通过论坛评论 #12", text)

    def test_audit_rejected_reply(self):
        text = _compose_reply(
            self._state("forum.comment_audit", None, action={"tool": "forum.comment_audit", "args": {"id": 12, "status": "REJECTED"}})
        )
        self.assertIn("已驳回论坛评论 #12", text)

    def test_pending_list_reply(self):
        data = {
            "content": [
                {"id": 12, "authorName": "张三", "content": "这条评论有广告嫌疑", "auditStatus": "PENDING"},
                {"id": 13, "authorName": "李四", "content": "同意", "auditStatus": "PENDING"},
            ]
        }
        text = _compose_reply(self._state("forum.comments_list", data))
        self.assertIn("待审核", text)
        self.assertIn("共 2 条", text)
        self.assertIn("评论 12", text)
        self.assertIn("张三", text)
        self.assertIn("审核通过论坛评论 12", text)

    def test_empty_list_reply(self):
        text = _compose_reply(self._state("forum.comments_list", {"content": []}))
        self.assertIn("没有评论", text)


class ForumCommentPolicyTest(unittest.TestCase):
    def test_admin_builder_allowlist_covers_new_tools(self):
        from app.guard.tool_policy import tool_allowed

        for name in ("forum.comment_audit", "forum.comments_list"):
            ok, reason = tool_allowed("admin-builder", name)
            self.assertTrue(ok, f"{name}: {reason}")

    def test_config_validation_ok(self):
        from app.guard.tool_policy import validate_configs

        result = validate_configs()
        self.assertTrue(result["ok"], result["issues"])


if __name__ == "__main__":
    unittest.main()
