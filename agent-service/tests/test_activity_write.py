"""教研活动写操作（activity.create / update / cancel / archive）测试。

覆盖：yaml 工具声明 / 路由（建活动、编辑、取消、归档、缺标题反问、
审核/置顶没接、只读不被劫持）/ 参数归一化 / 活动名 → id 解析 / 写后回读 /
R3 双确认名称 / 核对入口。
不依赖 VTR 服务与真实模型：所有接口调用都用 mock 顶掉。
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

ACTIVITY = "秋季公开课研讨"
COURSE = "数据结构演示课"

ACTIVITIES = [
    {"id": 1, "title": "秋季公开课研讨", "status": "APPROVED", "type": "LECTURE", "typeName": "讲座"},
    {"id": 2, "title": "春季磨课", "status": "CANCELLED", "type": "WORKSHOP", "typeName": "工作坊"},
    {"id": 3, "title": "期末教研复盘", "status": "APPROVED", "type": "REVIEW", "typeName": "复盘"},
]


class ActivityWriteToolsTest(unittest.TestCase):
    def setUp(self):
        from app.tools.registry import load_tools

        self.tools = load_tools()

    def test_write_tools_loaded(self):
        for name in ("activity.create", "activity.update", "activity.cancel", "activity.archive"):
            self.assertIn(name, self.tools, name)

    def test_create_is_r2_and_posts_to_activities(self):
        spec = self.tools["activity.create"]
        self.assertEqual(spec.risk, "R2")
        self.assertEqual(spec.method, "POST")
        self.assertEqual(spec.path, "/api/teaching-activities")
        self.assertIn("title", spec.body)
        self.assertIn("content", spec.body)
        self.assertIn("type", spec.body)
        self.assertIn("activityTime", spec.body)

    def test_update_is_r2_put(self):
        spec = self.tools["activity.update"]
        self.assertEqual(spec.risk, "R2")
        self.assertEqual(spec.method, "PUT")
        self.assertEqual(spec.path, "/api/teaching-activities/{id}")

    def test_cancel_is_r3(self):
        spec = self.tools["activity.cancel"]
        self.assertEqual(spec.risk, "R3")
        self.assertEqual(spec.method, "POST")
        self.assertEqual(spec.path, "/api/teaching-activities/{id}/cancel")

    def test_archive_is_r2(self):
        spec = self.tools["activity.archive"]
        self.assertEqual(spec.risk, "R2")
        self.assertEqual(spec.path, "/api/teaching-activities/{id}/archive")

    def test_agent_allowlist_covers_write_tools(self):
        from app.guard.tool_policy import tool_allowed

        for name in ("activity.create", "activity.update", "activity.cancel", "activity.archive", "activity.list", "activity.detail"):
            ok, reason = tool_allowed("activity-builder", name)
            self.assertTrue(ok, f"{name}: {reason}")

    def test_feedback_uses_backend_query_param(self):
        # 后端是 @RequestParam String feedback + 必填 rating；不能继续用 content
        spec = self.tools["activity.feedback"]
        self.assertEqual(spec.query, ["feedback", "rating"])
        self.assertIn("feedback", spec.required)
        self.assertIn("rating", spec.required)
        self.assertNotIn("content", spec.query)


class ActivityWriteRoutingTest(unittest.TestCase):
    def _route(self, text: str) -> dict:
        from app.routing.router import route

        return route(text)

    def test_create_with_title(self):
        result = self._route(f"创建教研活动《{ACTIVITY}》")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "activity.create")
        self.assertEqual(result["agent"], "activity-builder")
        self.assertEqual(result["args"]["activityTitle"], ACTIVITY)

    def test_create_with_course(self):
        result = self._route(f"在《{COURSE}》创建教研活动《{ACTIVITY}》")
        self.assertEqual(result["tool"], "activity.create")
        self.assertEqual(result["args"]["courseName"], COURSE)
        self.assertEqual(result["args"]["activityTitle"], ACTIVITY)

    def test_create_without_title_asks_back(self):
        result = self._route("创建一个教研活动")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("标题", result["reply"])

    def test_create_parses_all_fields(self):
        result = self._route(
            f"创建教研活动《{ACTIVITY}》，类型公开课，时间 2026-12-10 15:00，"
            "地点 3 号楼 201，内容是 一起研讨公开课设计"
        )
        self.assertEqual(result["tool"], "activity.create")
        args = result["args"]
        self.assertEqual(args["type"], "OPEN_LESSON")
        self.assertEqual(args["activityTime"], "2026-12-10T15:00:00")
        self.assertEqual(args["location"], "3 号楼 201")
        self.assertEqual(args["content"], "一起研讨公开课设计")

    def test_create_parses_relative_time(self):
        from app.routing.router import _parse_activity_time

        self.assertIsNotNone(_parse_activity_time("时间 明天下午3点"))
        self.assertIsNotNone(_parse_activity_time("时间 下周三上午9:30"))
        self.assertIsNotNone(_parse_activity_time("时间 12月10日下午2点"))
        self.assertIsNone(_parse_activity_time("时间 回头再说"))

    def test_create_content_stops_at_next_field(self):
        result = self._route(
            f"创建教研活动《{ACTIVITY}》，内容是 集体备下周的课，时间 明天下午3点，地点 教研室"
        )
        self.assertEqual(result["args"]["content"], "集体备下周的课")
        self.assertEqual(result["args"]["location"], "教研室")

    def test_create_without_required_fields_asks_back(self):
        from app.tools.registry import get_tool, missing_required

        result = self._route(f"创建教研活动《{ACTIVITY}》")
        spec = get_tool("activity.create")
        missing = missing_required(spec, result["args"])
        self.assertIn("content", missing)
        self.assertIn("activityTime", missing)

    def test_update(self):
        result = self._route(f"把教研活动《{ACTIVITY}》的地点改成 3 号楼 201")
        self.assertEqual(result["tool"], "activity.update")
        self.assertEqual(result["args"]["activityTitle"], ACTIVITY)

    def test_cancel(self):
        result = self._route(f"取消教研活动《{ACTIVITY}》")
        self.assertEqual(result["tool"], "activity.cancel")
        self.assertEqual(result["args"]["activityTitle"], ACTIVITY)

    def test_cancel_r3_flag(self):
        result = self._route(f"取消教研活动《{ACTIVITY}》")
        self.assertEqual(result["tool"], "activity.cancel")
        # risk 由 spec 提供（R3），路由层不写 risk 字段
        self.assertNotIn("risk", result.get("args", {}))

    def test_archive(self):
        result = self._route(f"归档教研活动《{ACTIVITY}》")
        self.assertEqual(result["tool"], "activity.archive")

    def test_review_routes_to_admin_builder(self):
        # 审核已接：走 admin-builder，教师会被权限层诚实拒绝，不再只回 clarify
        result = self._route(f"审核通过教研活动《{ACTIVITY}》")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["agent"], "admin-builder")
        self.assertEqual(result["tool"], "activity.review")
        self.assertEqual(result["args"]["action"], "approve")

    def test_pin_routes_to_admin_builder(self):
        result = self._route(f"把教研活动《{ACTIVITY}》置顶")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["agent"], "admin-builder")
        self.assertEqual(result["tool"], "activity.pin")
        self.assertTrue(result["args"]["pinned"])

    def test_review_reject_needs_reason(self):
        result = self._route(f"驳回教研活动《{ACTIVITY}》")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("原因", result["reply"])

    def test_read_only_not_hijacked(self):
        # 只读问法（「有哪些 / 查」）：不该命中任何 activity 写工具
        result = self._route("有哪些教研活动")
        self.assertNotIn(
            result.get("tool"),
            ("activity.create", "activity.update", "activity.cancel", "activity.archive"),
        )

    def test_read_only_routes_to_activity_list(self):
        result = self._route("有哪些教研活动")
        self.assertEqual(result["tool"], "activity.list")
        self.assertEqual(result["kind"], "action")

    def test_read_detail_does_not_create(self):
        # 标题「公开课」里有「开」；只读问法不能被当成建活动
        result = self._route(f"看看《{ACTIVITY}》的详情")
        self.assertEqual(result["tool"], "activity.detail")
        self.assertEqual(result["args"]["activityTitle"], ACTIVITY)

    def test_read_checkin_stats_does_not_checkin(self):
        # 「签到统计」不是替用户签到
        result = self._route(f"看看《{ACTIVITY}》的签到统计")
        self.assertEqual(result["tool"], "activity.checkin_stats")
        self.assertEqual(result["args"]["activityTitle"], ACTIVITY)

    def test_read_signup_info_does_not_join(self):
        # 「报名情况」不是替用户报名
        result = self._route(f"看看《{ACTIVITY}》的报名情况")
        self.assertEqual(result["tool"], "activity.detail")

    def test_create_title_with_kai_still_creates(self):
        result = self._route("创建教研活动《开放日研讨》")
        self.assertEqual(result["tool"], "activity.create")
        self.assertEqual(result["args"]["activityTitle"], "开放日研讨")

    def test_detail_without_title_asks_back(self):
        result = self._route("看看这个活动的详情")
        self.assertEqual(result["kind"], "clarify")

    def test_class_activity_not_hijacked(self):
        # 「班级活动」是工作台模板语境，不该被教研域抢走（没有「教研」词）
        result = self._route("帮我写一份班级活动策划：秋季趣味运动会")
        self.assertNotIn(
            result.get("tool"),
            ("activity.create", "activity.update", "activity.cancel", "activity.archive"),
        )

    def test_interact_not_hijacked_by_write(self):
        # 互动写动作（报名/签到/反馈/评论/讨论）不该命中建改取归的写工具
        result = self._route(f"帮我报名教研活动《{ACTIVITY}》")
        self.assertNotIn(
            result.get("tool"),
            ("activity.create", "activity.update", "activity.cancel", "activity.archive"),
        )

    # ── P1-1 互动写动作路由 ──
    def test_join_routes(self):
        result = self._route(f"帮我报名教研活动《{ACTIVITY}》")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "activity.join")
        self.assertEqual(result["agent"], "activity-builder")
        self.assertEqual(result["args"]["activityTitle"], ACTIVITY)

    def test_leave_routes(self):
        result = self._route(f"取消报名教研活动《{ACTIVITY}》")
        self.assertEqual(result["tool"], "activity.leave")
        self.assertEqual(result["args"]["activityTitle"], ACTIVITY)

    def test_checkin_routes(self):
        result = self._route(f"教研活动《{ACTIVITY}》签到")
        self.assertEqual(result["tool"], "activity.checkin")
        self.assertEqual(result["args"]["activityTitle"], ACTIVITY)

    def test_feedback_routes(self):
        result = self._route(f"给教研活动《{ACTIVITY}》提个反馈意见：希望多安排现场提问，打 4 分")
        self.assertEqual(result["tool"], "activity.feedback")
        self.assertEqual(result["args"]["activityTitle"], ACTIVITY)
        self.assertIn("现场提问", result["args"]["content"])
        self.assertEqual(result["args"]["rating"], 4)

    def test_feedback_requires_rating(self):
        result = self._route(f"给教研活动《{ACTIVITY}》提个反馈意见：希望多安排现场提问")
        self.assertEqual(result.get("kind"), "clarify")
        self.assertIn("评分", result.get("reply", ""))

    def test_comment_routes(self):
        result = self._route(f"在教研活动《{ACTIVITY}》的讨论区发条评论：讲得很精彩")
        self.assertEqual(result["tool"], "activity.discuss")
        self.assertEqual(result["args"]["activityTitle"], ACTIVITY)
        self.assertIn("讲得很精彩", result["args"]["content"])

    def test_feedback_missing_content_clarify(self):
        result = self._route(f"给教研活动《{ACTIVITY}》提个反馈")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("内容", result["reply"])

    def test_discuss_not_intercepted(self):
        # 「讨论」是泛词，须配教研域词才命中，否则不劫持
        result = self._route("帮我报名教研活动《秋季公开课研讨》")
        self.assertEqual(result["tool"], "activity.join")
        result2 = self._route("我们讨论下下周的排课")
        self.assertNotIn(result2.get("tool"), ("activity.join", "activity.discuss", "activity.feedback"))


class ActivityArgsTest(unittest.TestCase):
    def test_activity_title_alias_satisfies_required_id(self):
        from app.tools.registry import get_tool, missing_required

        spec = get_tool("activity.update")
        self.assertEqual(missing_required(spec, {"activityTitle": ACTIVITY}), [])

    def test_cancel_required_id_satisfied_by_title(self):
        from app.tools.registry import get_tool, missing_required

        spec = get_tool("activity.cancel")
        self.assertEqual(missing_required(spec, {"activityTitle": ACTIVITY}), [])

    def test_create_missing_fields_reported(self):
        from app.tools.registry import get_tool, missing_required

        spec = get_tool("activity.create")
        missing = missing_required(spec, {"title": ACTIVITY})
        self.assertIn("content", missing)
        self.assertIn("type", missing)
        self.assertIn("activityTime", missing)
        self.assertNotIn("title", missing)

    def test_normalize_keeps_activity_title(self):
        from app.tools.registry import get_tool, normalize_args

        spec = get_tool("activity.update")
        args = normalize_args(spec, {"activityTitle": ACTIVITY, "location": "3 号楼 201"})
        self.assertEqual(args["activityTitle"], ACTIVITY)
        self.assertEqual(args["location"], "3 号楼 201")

    def test_non_activity_tool_untouched(self):
        from app.tools.registry import _map_activity_aliases, get_tool

        spec = get_tool("course.create")
        args = {"activityTitle": ACTIVITY}
        _map_activity_aliases(spec, args)
        # 不报错即可（非 activity 工具直接返回）
        self.assertEqual(args, {"activityTitle": ACTIVITY})


class ActivityResolutionTest(unittest.TestCase):
    def _state(self):
        return {"token": "t0k", "session_id": "s1", "results": []}

    def test_title_resolves_to_id(self):
        from app.graph.main_agent import _resolve_activity

        state = self._state()
        args = {"activityTitle": ACTIVITY}
        with patch("app.graph.main_agent.call_tool", return_value={"list": ACTIVITIES}):
            aid = _resolve_activity(state, args)
        self.assertEqual(aid, 1)
        self.assertEqual(args["activityId"], 1)
        self.assertEqual(state["activityTitle"], ACTIVITY)

    def test_unknown_title_blocks(self):
        from app.graph.main_agent import _resolve_activity

        state = self._state()
        args = {"activityTitle": "不存在的活动"}
        with patch("app.graph.main_agent.call_tool", return_value={"list": ACTIVITIES}):
            aid = _resolve_activity(state, args)
        self.assertIsNone(aid)
        self.assertEqual(state["status"], "DONE")
        self.assertIn("没找到", state["reply"])

    def test_duplicate_title_blocks(self):
        from app.graph.main_agent import _resolve_activity

        dup = [
            {"id": 11, "title": "同题"},
            {"id": 12, "title": "同题"},
        ]
        state = self._state()
        args = {"activityTitle": "同题"}
        with patch("app.graph.main_agent.call_tool", return_value={"list": dup}):
            aid = _resolve_activity(state, args)
        self.assertIsNone(aid)
        self.assertIn("2 个教研活动", state["reply"])

    def test_tool_error_blocks(self):
        from app.graph.main_agent import _resolve_activity
        from app.tools.registry import ToolError

        state = self._state()
        args = {"activityTitle": ACTIVITY}
        with patch("app.graph.main_agent.call_tool", side_effect=ToolError("boom", code=500)):
            aid = _resolve_activity(state, args)
        self.assertIsNone(aid)
        self.assertIn("没法读取", state["reply"])

    def test_existing_id_pass_through(self):
        from app.graph.main_agent import _resolve_activity

        state = self._state()
        args = {"id": 7}
        with patch("app.graph.main_agent.call_tool") as call:
            aid = _resolve_activity(state, args)
        self.assertEqual(aid, 7)
        call.assert_not_called()


class ActivityInteractionPrepareTest(unittest.TestCase):
    """P1-1 互动动作的执行层：标题必须换成真实 id，字段名要与后端一致。

    路由测试只保证「选对工具」；这里保证「执行时发得出去」。
    """

    def _state(self):
        return {"token": "t0k", "session_id": "s1", "results": []}

    def _prepare(self, tool, raw_args):
        import app.graph.main_agent as ma

        state = self._state()
        with patch("app.graph.main_agent.call_tool", return_value={"list": ACTIVITIES}):
            return state, ma._prepare_action(state, tool, raw_args)

    def test_join_resolves_title_to_id(self):
        state, args = self._prepare("activity.join", {"activityTitle": ACTIVITY})
        self.assertIsNotNone(args, state.get("reply"))
        self.assertEqual(args["id"], 1)
        self.assertEqual(args["activityId"], 1)
        self.assertIsInstance(args["id"], int)

    def test_leave_resolves_title_to_id(self):
        state, args = self._prepare("activity.leave", {"activityTitle": ACTIVITY})
        self.assertIsNotNone(args, state.get("reply"))
        self.assertEqual(args["id"], 1)

    def test_checkin_resolves_title_to_id(self):
        state, args = self._prepare("activity.checkin", {"activityTitle": ACTIVITY})
        self.assertIsNotNone(args, state.get("reply"))
        self.assertEqual(args["id"], 1)

    def test_discussion_list_resolves_title_to_id(self):
        state, args = self._prepare("activity.discussion_list", {"activityTitle": ACTIVITY})
        self.assertIsNotNone(args, state.get("reply"))
        self.assertEqual(args["id"], 1)
        self.assertEqual(args["page"], 1)
        self.assertEqual(args["size"], 20)

    def test_discuss_activity_id_is_int(self):
        state, args = self._prepare(
            "activity.discuss", {"activityTitle": ACTIVITY, "content": "讲得很精彩"}
        )
        self.assertIsNotNone(args, state.get("reply"))
        self.assertEqual(args["activityId"], 1)
        self.assertIsInstance(args["activityId"], int)
        self.assertEqual(args["content"], "讲得很精彩")

    def test_feedback_maps_content_to_backend_param(self):
        state, args = self._prepare(
            "activity.feedback",
            {"activityTitle": ACTIVITY, "content": "希望多安排现场提问", "rating": 4},
        )
        self.assertIsNotNone(args, state.get("reply"))
        self.assertEqual(args["id"], 1)
        self.assertEqual(args["feedback"], "希望多安排现场提问")
        self.assertEqual(args["rating"], 4)

    def test_feedback_keeps_rating(self):
        state, args = self._prepare(
            "activity.feedback", {"activityTitle": ACTIVITY, "content": "整体不错", "rating": 5}
        )
        self.assertIsNotNone(args, state.get("reply"))
        self.assertEqual(args["rating"], 5)

    def test_unknown_title_blocks_instead_of_guessing(self):
        import app.graph.main_agent as ma

        state = self._state()
        with patch("app.graph.main_agent.call_tool", return_value={"list": ACTIVITIES}):
            args = ma._prepare_action(state, "activity.join", {"activityTitle": "不存在的活动"})
        self.assertIsNone(args)
        self.assertEqual(state["status"], "DONE")
        self.assertIn("没找到", state["reply"])

    def test_existing_id_passes_through(self):
        import app.graph.main_agent as ma

        state = self._state()
        with patch("app.graph.main_agent.call_tool") as call:
            args = ma._prepare_action(state, "activity.join", {"id": 7})
        self.assertEqual(args["id"], 7)
        call.assert_not_called()

    def test_detail_resolves_title_to_id(self):
        state, args = self._prepare("activity.detail", {"activityTitle": ACTIVITY})
        self.assertIsNotNone(args, state.get("reply"))
        self.assertEqual(args["id"], 1)
        self.assertIsInstance(args["id"], int)

    def test_checkin_stats_resolves_title_to_id(self):
        state, args = self._prepare("activity.checkin_stats", {"activityTitle": ACTIVITY})
        self.assertIsNotNone(args, state.get("reply"))
        self.assertEqual(args["id"], 1)
        self.assertIsInstance(args["id"], int)


class ActivityWriteReplyTest(unittest.TestCase):
    def _reply(self, tool, data, args, **extra):
        from app.graph.main_agent import _compose_reply

        state = {
            "action": {"tool": tool, "args": args},
            "result": data,
            "results": [],
            **extra,
        }
        return _compose_reply(state)

    def test_create_reply(self):
        text = self._reply(
            "activity.create",
            {"activityId": 1, "activityTitle": ACTIVITY, "verified": True},
            {"activityTitle": ACTIVITY, "title": ACTIVITY},
            activityTitle=ACTIVITY,
        )
        self.assertIn(f"已创建教研活动《{ACTIVITY}》", text)
        self.assertIn("已回读确认", text)

    def test_create_reply_mentions_status(self):
        text = self._reply(
            "activity.create",
            {"activityId": 1, "activityTitle": ACTIVITY, "status": "APPROVED", "verified": True},
            {"activityTitle": ACTIVITY, "courseName": COURSE},
            courseName=COURSE,
            activityTitle=ACTIVITY,
        )
        self.assertIn("APPROVED", text)

    def test_update_reply(self):
        text = self._reply(
            "activity.update",
            {"activityId": 1, "activityTitle": ACTIVITY, "verified": True},
            {"activityTitle": ACTIVITY, "id": 1},
            activityTitle=ACTIVITY,
        )
        self.assertIn(f"已修改教研活动《{ACTIVITY}》", text)

    def test_cancel_reply(self):
        text = self._reply(
            "activity.cancel",
            {"activityId": 1, "cancelled": True, "verified": True},
            {"activityTitle": ACTIVITY, "id": 1},
            activityTitle=ACTIVITY,
        )
        self.assertIn(f"已取消教研活动《{ACTIVITY}》", text)

    def test_archive_error_explains_state(self):
        """后端只允许「已结束待归档」的活动归档，错误要翻成人话。"""
        from app.graph.main_agent import _ERROR_HINTS

        hint = _ERROR_HINTS.get("活动必须处于待归档状态")
        self.assertIsNotNone(hint)
        self.assertIn("取消", hint)

    def test_archive_reply(self):
        text = self._reply(
            "activity.archive",
            {"activityId": 1, "activityTitle": ACTIVITY, "verified": True},
            {"activityTitle": ACTIVITY, "id": 1},
            activityTitle=ACTIVITY,
        )
        self.assertIn(f"已归档教研活动《{ACTIVITY}》", text)


class ActivityListReplyTest(unittest.TestCase):
    def test_list_reply(self):
        from app.graph.main_agent import _compose_reply

        text = _compose_reply(
            {
                "action": {"tool": "activity.list", "args": {}},
                "result": {
                    "list": [
                        {
                            "id": 1,
                            "title": ACTIVITY,
                            "typeName": "公开课",
                            "activityTime": "2026-12-10T15:00:00",
                            "location": "3 号楼 201",
                            "status": "APPROVED",
                            "statusName": "已通过",
                        }
                    ],
                    "total": 1,
                },
                "results": [],
            }
        )
        self.assertIn(ACTIVITY, text)
        self.assertIn("公开课", text)
        self.assertIn("2026-12-10 15:00", text)
        self.assertIn("已通过", text)

    def test_list_reply_empty(self):
        from app.graph.main_agent import _compose_reply

        text = _compose_reply(
            {"action": {"tool": "activity.list", "args": {}}, "result": {"list": [], "total": 0}, "results": []}
        )
        self.assertIn("还没有教研活动", text)


class ActivityWriteLinksTest(unittest.TestCase):
    def test_create_link_uses_verified_id(self):
        """create 的 id 只在回读结果里：不能退化成 /activities 列表页。"""
        from app.links import target_for

        label, path = target_for(
            "activity.create",
            {"activityTitle": ACTIVITY},
            {"activityId": 7, "activityTitle": ACTIVITY, "verified": True},
        )
        self.assertIn(ACTIVITY, label)
        self.assertEqual(path, "/activities/7")

    def test_activity_link_points_to_detail(self):
        from app.links import target_for

        label, path = target_for(
            "activity.cancel",
            {"activityTitle": ACTIVITY, "id": 1},
            None,
        )
        self.assertIn(ACTIVITY, label)
        self.assertEqual(path, "/activities/1")

    def test_activity_link_without_id_falls_back(self):
        from app.links import target_for

        target = target_for("activity.create", {"activityTitle": ACTIVITY}, None)
        self.assertIsNotNone(target)
        self.assertEqual(target[1], "/activities")


class ActivityVerifyTest(unittest.TestCase):
    def test_verify_found_by_id(self):
        from app.graph.main_agent import _verify_activity

        state = {"token": "t", "results": []}
        with patch("app.graph.main_agent.call_tool", return_value={"list": ACTIVITIES}):
            payload = _verify_activity(state, 1)
        self.assertTrue(payload["verified"])
        self.assertEqual(payload["activityTitle"], ACTIVITY)

    def test_verify_title_mismatch(self):
        from app.graph.main_agent import _verify_activity

        state = {"token": "t", "results": []}
        with patch("app.graph.main_agent.call_tool", return_value={"list": ACTIVITIES}):
            payload = _verify_activity(state, 1, expect_title="春季磨课")
        self.assertFalse(payload["verified"])

    def test_verify_cancelled(self):
        from app.graph.main_agent import _verify_activity_cancelled

        state = {"token": "t", "results": []}
        with patch("app.graph.main_agent.call_tool", return_value={"id": 1, "status": "CANCELLED"}):
            payload = _verify_activity_cancelled(state, 1)
        self.assertTrue(payload["verified"])
        self.assertTrue(payload["cancelled"])

    def test_verify_cancel_not_cancelled(self):
        from app.graph.main_agent import _verify_activity_cancelled

        state = {"token": "t", "results": []}
        with patch("app.graph.main_agent.call_tool", return_value={"id": 1, "status": "APPROVED"}):
            payload = _verify_activity_cancelled(state, 1)
        self.assertFalse(payload["verified"])


class ActivityInteractionReplyTest(unittest.TestCase):
    def _reply(self, tool, data, args, **extra):
        from app.graph.main_agent import _compose_reply

        state = {
            "action": {"tool": tool, "args": args},
            "result": data,
            "results": [],
            **extra,
        }
        return _compose_reply(state)

    def test_join_reply(self):
        text = self._reply("activity.join", None, {"id": 1}, activityTitle=ACTIVITY)
        self.assertIn(f"已报名教研活动《{ACTIVITY}》", text)

    def test_leave_reply(self):
        text = self._reply("activity.leave", None, {"id": 1}, activityTitle=ACTIVITY)
        self.assertIn(f"已退出教研活动《{ACTIVITY}》", text)

    def test_checkin_reply(self):
        text = self._reply("activity.checkin", None, {"id": 1}, activityTitle=ACTIVITY)
        self.assertIn(f"已给教研活动《{ACTIVITY}》签到", text)

    def test_feedback_reply_mentions_rating(self):
        text = self._reply(
            "activity.feedback", None, {"id": 1, "rating": 4}, activityTitle=ACTIVITY
        )
        self.assertIn(f"已提交对教研活动《{ACTIVITY}》的反馈", text)
        self.assertIn("评分 4 分", text)

    def test_feedback_reply_always_mentions_rating(self):
        text = self._reply(
            "activity.feedback", None, {"id": 1, "rating": 3}, activityTitle=ACTIVITY
        )
        self.assertIn("评分 3 分", text)

    def test_discuss_reply(self):
        text = self._reply("activity.discuss", 88, {"id": 1}, activityTitle=ACTIVITY)
        self.assertIn(f"已在教研活动《{ACTIVITY}》的讨论区发表评论", text)

    def test_discussion_list_reply(self):
        data = {"list": [{"content": "讲得很精彩", "userName": "李老师"}], "total": 1}
        text = self._reply("activity.discussion_list", data, {"id": 1}, activityTitle=ACTIVITY)
        self.assertIn("共 1 条评论", text)
        self.assertIn("李老师", text)
        self.assertIn("讲得很精彩", text)

    def test_discussion_list_empty(self):
        text = self._reply("activity.discussion_list", {"list": []}, {"id": 1}, activityTitle=ACTIVITY)
        self.assertIn("还没有评论", text)

    def test_checkin_stats_reply(self):
        text = self._reply(
            "activity.checkin_stats",
            {"totalParticipants": 10, "checkedInCount": 3, "checkinRate": 0.3},
            {"id": 1},
            activityTitle=ACTIVITY,
        )
        self.assertIn(f"教研活动《{ACTIVITY}》", text)
        self.assertIn("已签到 3/10 人", text)
        self.assertIn("签到率 30%", text)

    def test_checkin_stats_reply_zero(self):
        text = self._reply(
            "activity.checkin_stats",
            {"totalParticipants": 0, "checkedInCount": 0, "checkinRate": 0.0},
            {"id": 1},
            activityTitle=ACTIVITY,
        )
        self.assertIn("已签到 0/0 人", text)
        self.assertIn("签到率 0%", text)


class ActivityConfigTest(unittest.TestCase):
    def test_validate_configs_ok(self):
        from app.guard.tool_policy import validate_configs

        report = validate_configs()
        self.assertTrue(report["ok"], report["issues"])

    def test_activity_builder_exists(self):
        from app.guard.tool_policy import load_agent_config

        cfg = load_agent_config("activity-builder")
        self.assertEqual(cfg["id"], "activity-builder")
        self.assertIn("activity:write", cfg["permissions"]["scopes"])


if __name__ == "__main__":
    unittest.main()
