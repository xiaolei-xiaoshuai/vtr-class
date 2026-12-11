"""活动审核 / 置顶 / 讨论点赞 / 删讨论的测试（P1-3 补齐）。

覆盖工具声明 / 路由 / 执行层 / 回复 / 白名单，不依赖 VTR 与真实模型。
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

ACTIVITY = "秋季公开课研讨"
ACTIVITIES = [
    {"id": 1, "title": "秋季公开课研讨", "status": "PENDING", "typeName": "讲座"},
]
DISCUSSIONS = {
    "list": [
        {"id": 5, "activityId": 2, "content": "这个活动建议增加习题讲解环节", "likeCount": 0},
    ]
}


class ActivityAdminToolsTest(unittest.TestCase):
    def setUp(self):
        from app.tools.registry import load_tools

        self.tools = load_tools()

    def test_admin_tools(self):
        for name, risk, method, path in (
            ("activity.review", "R2", "PUT", "/api/teaching-activities/{id}/review"),
            ("activity.pin", "R2", "PUT", "/api/teaching-activities/{id}/pinned"),
        ):
            spec = self.tools[name]
            self.assertEqual(spec.risk, risk, name)
            self.assertEqual(spec.method, method, name)
            self.assertEqual(spec.path, path, name)
            self.assertEqual(spec.agent, "admin-builder", name)
        self.assertIn("pinned", self.tools["activity.pin"].query)

    def test_discussion_tools(self):
        for name, risk, method, path in (
            ("activity.like_discussion", "R1", "POST", "/api/teaching-activities/discussions/{id}/like"),
            ("activity.delete_discussion", "R3", "DELETE", "/api/teaching-activities/discussions/{id}"),
        ):
            spec = self.tools[name]
            self.assertEqual(spec.risk, risk, name)
            self.assertEqual(spec.method, method, name)
            self.assertEqual(spec.path, path, name)


class ActivityAdminRoutingTest(unittest.TestCase):
    def _route(self, text):
        from app.routing.router import route

        return route(text)

    def test_review_approve(self):
        r = self._route(f"审核通过教研活动《{ACTIVITY}》")
        self.assertEqual(r["kind"], "action")
        self.assertEqual(r["agent"], "admin-builder")
        self.assertEqual(r["tool"], "activity.review")
        self.assertEqual(r["args"]["action"], "approve")
        self.assertEqual(r["args"]["activityTitle"], ACTIVITY)

    def test_review_reject_with_reason(self):
        r = self._route(f"驳回教研活动《{ACTIVITY}》，原因：材料不全")
        self.assertEqual(r["tool"], "activity.review")
        self.assertEqual(r["args"]["action"], "reject")
        self.assertEqual(r["args"]["rejectReason"], "材料不全")

    def test_review_reject_without_reason_asks(self):
        r = self._route(f"驳回教研活动《{ACTIVITY}》")
        self.assertEqual(r["kind"], "clarify")
        self.assertIn("原因", r["reply"])

    def test_review_missing_choice_asks(self):
        r = self._route(f"审核教研活动《{ACTIVITY}》")
        self.assertEqual(r["kind"], "clarify")
        self.assertIn("通过还是驳回", r["reply"])

    def test_pin_and_unpin(self):
        r = self._route(f"置顶教研活动《{ACTIVITY}》")
        self.assertEqual(r["tool"], "activity.pin")
        self.assertTrue(r["args"]["pinned"])
        r = self._route(f"取消教研活动《{ACTIVITY}》的置顶")
        self.assertEqual(r["tool"], "activity.pin")
        self.assertFalse(r["args"]["pinned"])

    def test_pin_by_id(self):
        r = self._route("置顶教研活动 4")
        self.assertEqual(r["tool"], "activity.pin")
        self.assertEqual(r["args"]["id"], 4)

    def test_review_by_id(self):
        r = self._route("审核通过教研活动 4")
        self.assertEqual(r["tool"], "activity.review")
        self.assertEqual(r["args"]["id"], 4)

    def test_discussion_like(self):
        r = self._route("给活动 2 的讨论 5 点赞")
        self.assertEqual(r["tool"], "activity.like_discussion")
        self.assertEqual(r["args"]["id"], 5)

    def test_discussion_delete(self):
        r = self._route("删除活动 2 的讨论 5")
        self.assertEqual(r["tool"], "activity.delete_discussion")
        self.assertEqual(r["args"]["id"], 5)
        self.assertEqual(r["args"].get("activityId"), 2)

    def test_discussion_action_missing_id_asks(self):
        r = self._route("给活动的讨论点赞")
        self.assertEqual(r["kind"], "clarify")
        self.assertIn("讨论编号", r["reply"])

    def test_not_hijack_discuss(self):
        r = self._route("给活动 2 的讨论区发评论：讲得很好")
        self.assertEqual(r["tool"], "activity.discuss")

    def test_not_hijack_forum_comment_delete(self):
        r = self._route("删除论坛帖子《广告》的评论 5")
        self.assertEqual(r["tool"], "forum.delete_comment")


class ActivityAdminPrepareTest(unittest.TestCase):
    def _prepare(self, tool, raw_args, payload=None):
        import app.graph.main_agent as ma

        state = {"token": "t0k", "session_id": "s1", "results": []}
        with patch("app.graph.main_agent.call_tool", return_value=payload if payload is not None else {"list": ACTIVITIES}):
            return state, ma._prepare_action(state, tool, raw_args)

    def test_review_resolves_title(self):
        state, args = self._prepare("activity.review", {"activityTitle": ACTIVITY, "action": "APPROVE"})
        self.assertIsNotNone(args, state.get("reply"))
        self.assertEqual(args["id"], 1)
        self.assertEqual(args["action"], "approve")

    def test_review_reject_missing_reason_stops(self):
        state, args = self._prepare("activity.review", {"activityTitle": ACTIVITY, "action": "reject"})
        self.assertIsNone(args)
        self.assertIn("原因", state["reply"])

    def test_pin_resolves_title(self):
        state, args = self._prepare("activity.pin", {"activityTitle": ACTIVITY, "pinned": True})
        self.assertIsNotNone(args, state.get("reply"))
        self.assertEqual(args["id"], 1)
        self.assertTrue(args["pinned"])

    def test_like_discussion_uses_discussion_id(self):
        state, args = self._prepare("activity.like_discussion", {"id": "5", "activityId": 2})
        self.assertEqual(args["id"], 5)
        self.assertNotIn("activityId", args)

    def test_delete_discussion_gets_confirm_name(self):
        state, args = self._prepare(
            "activity.delete_discussion", {"id": 5, "activityId": 2}, payload=DISCUSSIONS
        )
        self.assertEqual(args["id"], 5)
        self.assertIn("增加习题讲解", args["commentContent"])

    def test_teacher_gets_permission_message_before_confirm(self):
        import app.graph.main_agent as ma

        state = {"token": "t", "session_id": "s", "results": [], "role": "TEACHER"}
        args = ma._prepare_action(
            state, "activity.review", {"id": 4, "action": "approve"}
        )
        self.assertIsNone(args)
        self.assertIn("没有管理员权限", state["reply"])


class ActivityAdminReplyTest(unittest.TestCase):
    def _reply(self, tool, args):
        from app.graph.main_agent import _compose_reply

        state = {"action": {"tool": tool, "args": args}, "result": None, "results": []}
        return _compose_reply(state)

    def test_review_approve_reply(self):
        text = self._reply("activity.review", {"activityTitle": ACTIVITY, "action": "approve"})
        self.assertIn(f"已通过教研活动《{ACTIVITY}》", text)
        self.assertIn("/activities", text)

    def test_review_reject_reply(self):
        text = self._reply("activity.review", {"activityTitle": ACTIVITY, "action": "reject", "rejectReason": "材料不全"})
        self.assertIn("已驳回", text)
        self.assertIn("材料不全", text)

    def test_pin_reply(self):
        text = self._reply("activity.pin", {"activityTitle": ACTIVITY, "pinned": False})
        self.assertIn("已取消置顶", text)

    def test_discussion_replies(self):
        self.assertIn("点赞", self._reply("activity.like_discussion", {"id": 5}))
        text = self._reply("activity.delete_discussion", {"id": 5})
        self.assertIn("软删除", text)


class ActivityAdminWhitelistTest(unittest.TestCase):
    def test_admin_builder_allow(self):
        from app.guard.tool_policy import describe_agents

        agents = {a["id"]: a for a in describe_agents()}
        for name in ("activity.review", "activity.pin", "activity.list", "activity.detail"):
            self.assertIn(name, agents["admin-builder"]["allow"], name)

    def test_activity_builder_allow(self):
        from app.guard.tool_policy import describe_agents

        agents = {a["id"]: a for a in describe_agents()}
        allowed = agents["activity-builder"]["allow"]
        for name in ("activity.like_discussion", "activity.delete_discussion"):
            # activity-builder 用 activity.* 通配覆盖
            self.assertTrue(("activity.*" in allowed) or (name in allowed), name)


if __name__ == "__main__":
    unittest.main()
