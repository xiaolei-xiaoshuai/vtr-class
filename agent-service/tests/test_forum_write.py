"""论坛发帖（forum.create_post / forum.list_posts）的测试。

覆盖：yaml 工具声明 / 路由（发帖、分享、讨论、缺字段反问、不被其它规则抢）/
执行（POST /api/forum/post）/ 回读（按标题查、审核态文案）/ 核对入口。

不依赖 VTR 服务与真实模型：所有接口调用都用 mock 顶掉。
"""

from __future__ import annotations

import unittest
from unittest.mock import patch


class ForumToolsTest(unittest.TestCase):
    def setUp(self):
        from app.tools.registry import load_tools

        self.tools = load_tools()

    def test_forum_tools_loaded(self):
        for name in ("forum.create_post", "forum.list_posts"):
            self.assertIn(name, self.tools, name)

    def test_create_post_is_r2(self):
        spec = self.tools["forum.create_post"]
        self.assertEqual(spec.risk, "R2")
        self.assertEqual(spec.method, "POST")
        self.assertEqual(spec.path, "/api/forum/post")
        self.assertEqual(sorted(spec.required), ["content", "title"])
        # 论坛发帖是 JSON body，不是 multipart
        self.assertFalse(getattr(spec, "multipart", False))

    def test_create_post_defaults(self):
        spec = self.tools["forum.create_post"]
        self.assertEqual(spec.defaults.get("postType"), "QUESTION")
        self.assertEqual(spec.defaults.get("audience"), "ALL")

    def test_list_posts_is_read_only(self):
        spec = self.tools["forum.list_posts"]
        self.assertEqual(spec.risk, "R0")
        self.assertEqual(spec.method, "GET")
        self.assertEqual(spec.path, "/api/forum/posts")

    def test_agent_allowlist_covers_tools(self):
        from app.guard.tool_policy import tool_allowed

        for name in ("forum.create_post", "forum.list_posts"):
            ok, reason = tool_allowed("forum-builder", name)
            self.assertTrue(ok, f"{name}: {reason}")


class ForumRoutingTest(unittest.TestCase):
    def _route(self, text: str) -> dict:
        from app.routing.router import route

        return route(text)

    def test_create_with_title_and_content(self):
        result = self._route("在论坛发帖《第一次教研活动复盘》：这次公开课效果不错")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "forum.create_post")
        self.assertEqual(result["agent"], "forum-builder")
        self.assertEqual(result["args"]["title"], "第一次教研活动复盘")
        self.assertEqual(result["args"]["content"], "这次公开课效果不错")
        self.assertEqual(result["args"]["postType"], "QUESTION")

    def test_share_maps_to_share_type(self):
        result = self._route("在论坛分享《备课心得》：第三章讲法调整")
        self.assertEqual(result["tool"], "forum.create_post")
        self.assertEqual(result["args"]["postType"], "SHARE")

    def test_discussion_maps_to_discussion_type(self):
        result = self._route("在论坛发个讨论帖《分层作业怎么布置》：想听听大家做法")
        self.assertEqual(result["tool"], "forum.create_post")
        self.assertEqual(result["args"]["postType"], "DISCUSSION")

    def test_content_with_leading_phrase(self):
        """「，内容是 X」这种写法不能被剥成空正文。"""
        result = self._route("在论坛发帖《复盘》，内容是这次公开课效果不错")
        self.assertEqual(result["tool"], "forum.create_post")
        self.assertEqual(result["args"]["content"], "这次公开课效果不错")

    def test_missing_content_asks_back(self):
        result = self._route("在论坛发帖《只有标题》")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("正文", result["reply"])

    def test_missing_title_asks_back(self):
        result = self._route("在论坛发帖：这次公开课效果不错")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("标题", result["reply"])

    def test_plain_forum_mention_not_hijacked(self):
        """「帮我审核论坛帖子」不是发帖，不能被 forum.create_post 抢走。"""
        result = self._route("帮我审核论坛帖子")
        self.assertNotEqual(result.get("tool"), "forum.create_post")

    def test_read_posts_not_hijacked(self):
        result = self._route("看看论坛有哪些帖子")
        self.assertNotEqual(result.get("tool"), "forum.create_post")

    def test_activity_not_hijacked(self):
        """「论坛发帖…教研活动复盘」必须归论坛，不能被教研活动规则截走。"""
        result = self._route("在论坛发帖《教研活动复盘》：这次活动办得不错")
        self.assertEqual(result["tool"], "forum.create_post")

    def test_courseware_not_hijacked(self):
        result = self._route("上传课件《第1章.pdf》到《数据结构演示课》")
        self.assertNotEqual(result.get("tool"), "forum.create_post")

    def test_create_content_with_delete_word_is_not_delete(self):
        """正文里写「验证删除流程」不能被整句扫成删帖。"""
        result = self._route(
            "在论坛发一条帖子，标题《E2E验收临时帖》，内容：这是一条用于端到端验收的临时帖子，验证创建和删除流程。"
        )
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "forum.create_post")
        self.assertEqual(result["args"]["title"], "E2E验收临时帖")

    def test_create_content_with_comment_word_is_not_comment(self):
        result = self._route("在论坛发帖《复盘》：正文里提到了评论和点赞，但这是一条分享")
        self.assertEqual(result["tool"], "forum.create_post")

    def test_delete_with_content_after_colon_still_deletes(self):
        result = self._route("删除论坛帖子《旧通知》：内容已经过期")
        self.assertEqual(result["tool"], "forum.delete_post")

    def test_comment_with_content_after_colon_still_comments(self):
        result = self._route("评论论坛帖子《复盘》：这次公开课很有启发，删除这句话也没关系")
        self.assertEqual(result["tool"], "forum.comment")

    def test_read_posts_routes_to_list(self):
        for text in ("论坛里有哪些帖子", "看看论坛的帖子"):
            result = self._route(text)
            self.assertEqual(result["kind"], "action", text)
            self.assertEqual(result["tool"], "forum.list_posts", text)

    def test_read_posts_keyword_and_type(self):
        result = self._route("看看论坛里关于《复盘》的提问")
        self.assertEqual(result["tool"], "forum.list_posts")
        self.assertEqual(result["args"]["keyword"], "复盘")
        self.assertEqual(result["args"]["postType"], "QUESTION")

    def test_admin_actions_not_routed(self):
        """审核 / 置顶 / 删帖 是 ADMIN only，本域不接，也不能被只读规则吞掉。"""
        for text in ("审核论坛帖子", "置顶论坛帖子《复盘》", "删除论坛帖子《复盘》"):
            result = self._route(text)
            self.assertNotEqual(result.get("tool"), "forum.list_posts", text)


class ForumExecuteTest(unittest.TestCase):
    def test_create_post_calls_forum_api(self):
        from app.tools.registry import call_tool, get_tool

        spec = get_tool("forum.create_post")
        captured = {}

        class FakeResp:
            status_code = 200

            def json(self):
                return {"code": 200, "message": "ok", "data": None}

        def fake_request(self, method, url, **kwargs):
            captured["method"] = method
            captured["url"] = url
            captured["json"] = kwargs.get("json")
            return FakeResp()

        with patch("httpx.Client.request", fake_request):
            call_tool(spec, {"title": "复盘", "content": "内容", "postType": "QUESTION"}, "t0k")

        self.assertEqual(captured["method"], "POST")
        self.assertIn("/api/forum/post", captured["url"])
        self.assertEqual(captured["json"]["title"], "复盘")
        self.assertEqual(captured["json"]["content"], "内容")

    def test_list_posts_by_keyword(self):
        from app.tools.registry import call_tool, get_tool

        spec = get_tool("forum.list_posts")
        captured = {}

        class FakeResp:
            status_code = 200

            def json(self):
                return {"code": 200, "data": [{"id": 7, "title": "复盘", "auditStatus": "APPROVED"}]}

        def fake_request(self, method, url, **kwargs):
            captured["url"] = url
            captured["params"] = kwargs.get("params")
            return FakeResp()

        with patch("httpx.Client.request", fake_request):
            rows = call_tool(spec, {"keyword": "复盘"}, "t0k")

        self.assertIn("/api/forum/posts", captured["url"])
        self.assertEqual((captured["params"] or {}).get("keyword"), "复盘")
        self.assertEqual(rows[0]["id"], 7)


class ForumReplyTest(unittest.TestCase):
    def _reply(self, tool, data, args, **extra):
        from app.graph.main_agent import _compose_reply

        state = {"action": {"tool": tool, "args": args}, "result": data, "results": [], **extra}
        return _compose_reply(state)

    def test_pending_review_mentions_audit(self):
        text = self._reply(
            "forum.create_post",
            {"id": 7, "title": "复盘", "auditStatus": "PENDING"},
            {"title": "复盘", "content": "内容"},
            title="复盘",
        )
        self.assertIn("审核", text)

    def test_approved_post_mentions_published(self):
        text = self._reply(
            "forum.create_post",
            {"id": 7, "title": "复盘", "auditStatus": "APPROVED"},
            {"title": "复盘", "content": "内容"},
        )
        self.assertIn("已在论坛发布", text)
        self.assertNotIn("审核通过后才", text)

    def test_pending_says_needs_review(self):
        text = self._reply(
            "forum.create_post",
            {"id": 7, "title": "复盘", "auditStatus": "PENDING"},
            {"title": "复盘", "content": "内容"},
        )
        self.assertIn("审核", text)
        self.assertNotIn("已在论坛发布", text)

    def test_rejected_says_blocked(self):
        text = self._reply(
            "forum.create_post",
            {"id": 7, "title": "复盘", "auditStatus": "REJECTED"},
            {"title": "复盘", "content": "内容"},
        )
        self.assertIn("拦下", text)
        self.assertNotIn("已在论坛发布", text)

    def test_readback_miss_says_unknown(self):
        """回读没命中（data 还是新帖 id，不是 dict）时不能假装已发布。"""
        text = self._reply(
            "forum.create_post",
            7,
            {"title": "复盘", "content": "内容"},
        )
        self.assertIn("状态未知", text)
        self.assertNotIn("已在论坛发布", text)

    def test_duplicate_titles_warned(self):
        text = self._reply(
            "forum.create_post",
            {"id": 7, "title": "复盘", "auditStatus": "APPROVED", "sameTitleCount": 2},
            {"title": "复盘", "content": "内容"},
        )
        self.assertIn("2 条同名帖子", text)

    def test_post_title_from_state(self):
        """标题优先取会话里的 postTitle（执行阶段写入）。"""
        text = self._reply(
            "forum.create_post",
            {"id": 7, "auditStatus": "APPROVED"},
            {"title": "参数里的标题", "content": "内容"},
            postTitle="会话里的标题",
        )
        self.assertIn("会话里的标题", text)


class ForumVerifyTest(unittest.TestCase):
    """写后回读：Spring Page 的 content[] + 按 id / 标题命中。"""

    def _state(self):
        events: list[dict] = []
        return {"token": "t0k", "emit": events.append, "events": events}

    def _patch(self, data):
        from app.graph import main_agent

        return patch.object(main_agent, "call_tool", lambda *a, **k: data)

    def test_items_reads_spring_page_content(self):
        from app.graph.main_agent import _items

        page = {"content": [{"id": 1}, {"id": 2}], "totalElements": 2}
        self.assertEqual(len(_items(page)), 2)
        self.assertEqual(_items(page)[0]["id"], 1)

    def test_verify_hits_by_id(self):
        from app.graph import main_agent

        state = self._state()
        with self._patch({"content": [{"id": 7, "title": "复盘", "auditStatus": "APPROVED"}]}):
            payload = main_agent._verify_forum_post(state, 7, "复盘")
        self.assertTrue(payload["verified"])
        self.assertEqual(payload["auditStatus"], "APPROVED")
        self.assertEqual(payload["sameTitleCount"], 1)

    def test_verify_counts_same_title(self):
        from app.graph import main_agent

        state = self._state()
        rows = {"content": [
            {"id": 7, "title": "复盘", "auditStatus": "APPROVED"},
            {"id": 6, "title": "复盘", "auditStatus": "APPROVED"},
        ]}
        with self._patch(rows):
            payload = main_agent._verify_forum_post(state, 7, "复盘")
        self.assertEqual(payload["sameTitleCount"], 2)
        self.assertIn("2 条同名帖子", main_agent._compose_reply(
            {"action": {"tool": "forum.create_post", "args": {"title": "复盘"}},
             "result": payload, "results": []}
        ))

    def test_verify_fallback_by_title(self):
        from app.graph import main_agent

        state = self._state()
        with self._patch({"content": [{"id": 9, "title": "复盘", "auditStatus": "PENDING"}]}):
            payload = main_agent._verify_forum_post(state, None, "复盘")
        self.assertTrue(payload["verified"])
        self.assertEqual(payload["id"], 9)
        self.assertEqual(payload["auditStatus"], "PENDING")

    def test_verify_miss_returns_unverified(self):
        from app.graph import main_agent

        state = self._state()
        with self._patch({"content": []}):
            payload = main_agent._verify_forum_post(state, 7, "复盘")
        self.assertFalse(payload["verified"])
        self.assertIsNone(payload["auditStatus"])

    def test_verify_tool_error_returns_none(self):
        from app.graph import main_agent
        from app.tools.registry import ToolError

        state = self._state()

        def boom(*a, **k):
            raise ToolError("VTR 返回 500", code=500)

        with patch.object(main_agent, "call_tool", boom):
            payload = main_agent._verify_forum_post(state, 7, "复盘")
        self.assertIsNone(payload)

    def test_prepare_action_records_post_title(self):
        from app.graph.main_agent import _prepare_action

        state = {"token": "t0k"}
        args = _prepare_action(state, "forum.create_post", {"title": "复盘", "content": "内容"})
        self.assertEqual(args["title"], "复盘")
        self.assertEqual(state["postTitle"], "复盘")


class ForumDeleteArgsTest(unittest.TestCase):
    """删帖的帖子标题不能被参数归一化过滤掉。

    过滤掉的后果有两个，都是真机上出现过的：
    1. R3 第二次确认拿不到期望名称，随便输一个非空名字都能过；
    2. 回复只能说「已删除《这条帖子》」，用户没法核对删的是哪条。
    """

    def test_normalize_args_keeps_post_title(self):
        from app.tools.registry import get_tool, normalize_args

        spec = get_tool("forum.delete_post")
        args = normalize_args(spec, {"id": 7, "postTitle": "E2E验收临时帖", "_impact": "将删除 1 条帖子"})
        self.assertEqual(args["postTitle"], "E2E验收临时帖")
        self.assertNotIn("_impact", args)

    def test_normalize_args_keeps_comment_content(self):
        from app.tools.registry import get_tool, normalize_args

        spec = get_tool("forum.delete_comment")
        args = normalize_args(spec, {"id": 3, "postTitle": "复盘", "commentContent": "写错了"})
        self.assertEqual(args["commentContent"], "写错了")

    def test_r3_expected_name_is_post_title(self):
        from app.graph.main_agent import _public_name_for_pending

        pending = {
            "actions": [
                {"tool": "forum.delete_post", "args": {"id": 7, "postTitle": "E2E验收临时帖"}, "risk": "R3"}
            ]
        }
        self.assertEqual(_public_name_for_pending(pending), "E2E验收临时帖")


class ForumLinksTest(unittest.TestCase):
    def test_link_points_to_forum(self):
        from app.links import target_for

        target = target_for("forum.create_post", {"title": "第一次教研活动复盘"}, None)
        self.assertIsNotNone(target)
        label, path = target
        self.assertIn("第一次教研活动复盘", label)
        self.assertEqual(path, "/forum")

    def test_list_link_points_to_forum(self):
        from app.links import target_for

        target = target_for("forum.list_posts", {}, None)
        self.assertIsNotNone(target)
        self.assertEqual(target[1], "/forum")


if __name__ == "__main__":
    unittest.main()
