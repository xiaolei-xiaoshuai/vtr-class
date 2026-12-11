"""P2-3 补全：论坛帖子审核列表（管理员）。

覆盖：
- forum.posts_list（R0 / GET /api/forum/admin/posts/{scope}）
- 「待审核的论坛帖子」「已驳回的论坛帖子」「已通过的论坛帖子」「全部论坛帖子」→ 对应 scope
- 不抢帖子审核 / 置顶 / 点赞 / 评论 / 删帖，也不抢教师侧 forum.list_posts
- 空列表 / 多条列表 / 置顶标记的回复
- admin-builder 白名单与角色限制
不依赖 VTR 服务与真实模型。
"""

from __future__ import annotations

import unittest

from app.graph.main_agent import _compose_reply
from app.routing.router import route


class ForumPostListToolsTest(unittest.TestCase):
    def setUp(self):
        from app.tools.registry import load_tools

        self.tools = load_tools()

    def test_tool_loaded(self):
        self.assertIn("forum.posts_list", self.tools)

    def test_posts_list_spec(self):
        spec = self.tools["forum.posts_list"]
        self.assertEqual(spec.risk, "R0")
        self.assertEqual(spec.method, "GET")
        self.assertEqual(spec.path, "/api/forum/admin/posts/{scope}")
        self.assertEqual(set(spec.required), {"scope"})
        self.assertEqual(spec.defaults.get("page"), 1)
        self.assertEqual(spec.defaults.get("size"), 20)
        self.assertIn("page", spec.query)
        self.assertIn("size", spec.query)
        self.assertEqual(spec.agent, "admin-builder")


class ForumPostListRoutingTest(unittest.TestCase):
    def test_pending_list(self):
        for text in ("待审核的论坛帖子", "看看待审核的论坛帖子", "论坛待审帖子"):
            result = route(text, role="ADMIN")
            self.assertEqual(result["kind"], "action", text)
            self.assertEqual(result["tool"], "forum.posts_list", text)
            self.assertEqual(result["agent"], "admin-builder", text)
            self.assertEqual(result["args"]["scope"], "pending", text)

    def test_rejected_and_approved_lists(self):
        rejected = route("已驳回的论坛帖子", role="ADMIN")
        self.assertEqual(rejected["tool"], "forum.posts_list")
        self.assertEqual(rejected["args"]["scope"], "rejected")

        approved = route("已通过的论坛帖子", role="ADMIN")
        self.assertEqual(approved["tool"], "forum.posts_list")
        self.assertEqual(approved["args"]["scope"], "approved")

    def test_all_list(self):
        for text in ("全部论坛帖子", "所有论坛帖子", "帖子审核列表"):
            result = route(text, role="ADMIN")
            self.assertEqual(result["tool"], "forum.posts_list", text)
            self.assertEqual(result["args"]["scope"], "all", text)

    def test_teacher_still_gets_admin_action(self):
        """权限不在路由判断：教师也拿到 action，由 admin-builder 角色策略诚实拒绝。"""
        result = route("待审核的论坛帖子", role="TEACHER")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "forum.posts_list")
        self.assertEqual(result["agent"], "admin-builder")


class ForumPostListNoHijackTest(unittest.TestCase):
    def test_does_not_hijack_post_audit(self):
        result = route("审核通过论坛帖子《复盘》", role="ADMIN")
        self.assertEqual(result["tool"], "forum.audit")

    def test_does_not_hijack_reject_with_remark(self):
        result = route("驳回论坛帖子《广告贴》，备注：与课程无关", role="ADMIN")
        self.assertEqual(result["tool"], "forum.audit")
        self.assertEqual(result["args"]["status"], "REJECTED")

    def test_does_not_hijack_pin(self):
        self.assertEqual(
            route("取消置顶论坛帖子《通知》", role="ADMIN")["tool"], "forum.cancel_pin"
        )
        self.assertEqual(route("把论坛帖子《通知》置顶 3 天", role="ADMIN")["tool"], "forum.pin")

    def test_does_not_hijack_like_comment_delete(self):
        self.assertEqual(route("给论坛帖子《复盘》点赞", role="ADMIN")["tool"], "forum.like")
        self.assertEqual(
            route("评论论坛帖子《复盘》：很有启发", role="ADMIN")["tool"], "forum.comment"
        )
        self.assertEqual(
            route("删除论坛帖子《复盘》下评论：广告", role="ADMIN")["tool"],
            "forum.delete_comment",
        )

    def test_teacher_read_list_stays_list_posts(self):
        result = route("论坛有哪些帖子", role="TEACHER")
        self.assertEqual(result["tool"], "forum.list_posts")

    def test_comment_audit_stays_comment_list(self):
        result = route("看看待审核的论坛评论", role="ADMIN")
        self.assertEqual(result["tool"], "forum.comments_list")


class ForumPostListReplyTest(unittest.TestCase):
    def _state(self, data, **extra):
        state = {
            "action": {
                "tool": "forum.posts_list",
                "args": {"scope": "pending", "page": 1, "size": 20},
            },
            "result": data,
            "results": [],
        }
        state.update(extra)
        return state

    def test_pending_list_reply(self):
        data = {
            "content": [
                {
                    "id": 21,
                    "title": "第一次教研活动复盘",
                    "authorName": "张三",
                    "auditStatus": "PENDING",
                    "createTime": "2026-12-04T10:00:00",
                },
                {
                    "id": 22,
                    "title": "期末复习资料",
                    "authorName": "李四",
                    "auditStatus": "PENDING",
                    "pinned": True,
                },
            ]
        }
        text = _compose_reply(self._state(data))
        self.assertIn("待审核", text)
        self.assertIn("共 2 条", text)
        self.assertIn("21《第一次教研活动复盘》", text)
        self.assertIn("张三", text)
        self.assertIn("置顶", text)
        self.assertIn("审核通过论坛帖子《标题》", text)

    def test_empty_list_reply(self):
        text = _compose_reply(self._state({"content": []}))
        self.assertIn("没有帖子", text)

    def test_truncates_long_list(self):
        data = {
            "content": [
                {"id": i, "title": f"帖子{i}", "auditStatus": "PENDING"} for i in range(25)
            ]
        }
        text = _compose_reply(self._state(data))
        self.assertIn("共 25 条", text)
        self.assertIn("还有 5 条", text)


class ForumPostListPolicyTest(unittest.TestCase):
    def test_admin_builder_allowlist_covers_posts_list(self):
        from app.guard.tool_policy import tool_allowed

        ok, reason = tool_allowed("admin-builder", "forum.posts_list")
        self.assertTrue(ok, reason)

    def test_admin_builder_roles_exclude_teacher(self):
        from app.guard.tool_policy import load_agent_config

        roles = load_agent_config("admin-builder")["permissions"]["roles"]
        self.assertNotIn("TEACHER", roles)
        self.assertIn("ADMIN", roles)

    def test_config_validation_ok(self):
        from app.guard.tool_policy import validate_configs

        result = validate_configs()
        self.assertTrue(result["ok"], result["issues"])


if __name__ == "__main__":
    unittest.main()
