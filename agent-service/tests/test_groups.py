"""群聊：多个群、教学机器人 / 通知机器人、老会话回填。"""
from __future__ import annotations

import time
import uuid
import unittest

from app import autospeak
from app.memory import store


class GroupStoreTest(unittest.TestCase):
    def setUp(self):
        self.owner = "u-" + uuid.uuid4().hex[:8]
        store.init()

    def _group(self, title="高一(1)班 教学群", with_notify=True):
        return store.create_group(self.owner, title, kind="group", with_notify=with_notify)

    def test_create_group_has_owner_teaching_bot_and_notify_bot(self):
        group = self._group()
        self.assertEqual(group["kind"], "group")
        self.assertEqual(group["title"], "高一(1)班 教学群")
        ids = [m["id"] for m in group["members"]]
        self.assertEqual(ids[1], "bot-teaching")
        self.assertEqual(ids[2], "bot-notify")
        self.assertEqual(group["memberCount"], 3)
        self.assertEqual(group["ownerId"], self.owner)

    def test_create_group_without_notify_bot(self):
        group = self._group(with_notify=False)
        self.assertEqual([m["name"] for m in group["members"]], ["我", "教学机器人"])

    def test_multiple_groups_are_listed_by_recent_activity(self):
        first = self._group("高一(1)班")
        second = self._group("高一(2)班")
        store.save_message(first["groupId"], self.owner, "user", "第一句")
        titles = [g["title"] for g in store.list_groups(self.owner)]
        self.assertEqual(titles[:2], ["高一(1)班", "高一(2)班"])
        self.assertIn(second["groupId"], [g["groupId"] for g in store.list_groups(self.owner)])

    def test_group_title_is_not_overwritten_by_first_message(self):
        group = self._group("保持这个名字")
        store.save_message(group["groupId"], self.owner, "user", "随便问一句")
        self.assertEqual(store.get_group(group["groupId"], self.owner)["title"], "保持这个名字")

    def test_rename_and_delete_are_scoped_to_owner(self):
        group = self._group("旧名字")
        other = "u-" + uuid.uuid4().hex[:8]
        self.assertFalse(store.rename_group(group["groupId"], other, "抢名字"))
        self.assertTrue(store.rename_group(group["groupId"], self.owner, "新名字"))
        self.assertEqual(store.get_group(group["groupId"], self.owner)["title"], "新名字")
        self.assertFalse(store.delete_group(group["groupId"], other))
        self.assertTrue(store.delete_group(group["groupId"], self.owner))
        self.assertIsNone(store.get_group(group["groupId"], self.owner))

    def test_delete_group_removes_its_messages(self):
        group = self._group()
        store.save_message(group["groupId"], self.owner, "user", "会被一起删掉")
        store.delete_group(group["groupId"], self.owner)
        self.assertEqual(store.list_messages(group["groupId"], user_id=self.owner), [])

    def test_notify_group_posts_as_notify_bot_and_persists(self):
        group = self._group()
        message = store.notify_group(group["groupId"], self.owner, "明天上午 9 点交实验一")
        self.assertIsNotNone(message)
        self.assertEqual(message["senderId"], "bot-notify")
        self.assertEqual(message["senderName"], "通知机器人")
        self.assertEqual(message["senderType"], "bot")
        items = store.list_messages(group["groupId"], user_id=self.owner)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["senderName"], "通知机器人")
        self.assertEqual(items[0]["senderType"], "bot")

    def test_notify_unknown_group_returns_none(self):
        self.assertIsNone(store.notify_group("grp_missing", self.owner, "hi"))

    def test_save_message_records_sender_for_both_sides(self):
        session = "s-" + uuid.uuid4().hex[:8]
        user_msg = store.save_message(session, self.owner, "user", "现在有哪些课程")
        bot_msg = store.save_message(session, self.owner, "assistant", "当前共有 3 门课程")
        self.assertEqual((user_msg["senderName"], user_msg["senderType"]), ("我", "user"))
        self.assertEqual((bot_msg["senderName"], bot_msg["senderType"]), ("教学机器人", "bot"))
        items = store.list_messages(session, user_id=self.owner)
        self.assertEqual([m["senderName"] for m in items], ["我", "教学机器人"])

    def test_new_direct_session_has_no_notify_bot(self):
        session = "s-" + uuid.uuid4().hex[:8]
        store.save_message(session, self.owner, "user", "你好")
        group = store.get_group(session, self.owner)
        self.assertEqual(group["kind"], "direct")
        self.assertNotIn("bot-notify", [m["id"] for m in group["members"]])

    def test_legacy_session_is_backfilled_and_preview_strips_markdown(self):
        session = "s-" + uuid.uuid4().hex[:8]
        # 模拟本次升级前的老数据：只有消息，没有 agent_group 行
        store.save_message(session, self.owner, "user", "在课程下加章节")
        store.save_message(session, self.owner, "assistant", "已添加\n\n👉 核对入口：[查看章节](/courseware?courseId=10)")
        with store._lock, store._conn() as conn:  # noqa: SLF001 - 测试老数据迁移
            conn.execute("DELETE FROM agent_group WHERE group_id=?", (session,))
        groups = store.list_groups(self.owner)
        hit = next(g for g in groups if g["groupId"] == session)
        self.assertEqual(hit["kind"], "direct")
        self.assertNotIn("](", hit["lastMessage"])
        self.assertIn("查看章节", hit["lastMessage"])

    # ---------- 多用户群 / 成员管理 ----------

    def test_add_members_and_student_access(self):
        student = "u-" + uuid.uuid4().hex[:8]
        group = self._group("多人群")
        result = store.add_group_members(group["groupId"], self.owner, [
            {"userId": student, "name": "小明", "role": "STUDENT"}
        ])
        self.assertEqual(result["memberCount"], 4)
        seen = store.get_group(group["groupId"], student)
        self.assertIsNotNone(seen)
        self.assertFalse(store.rename_group(group["groupId"], student, "抢名"))
        self.assertFalse(store.delete_group(group["groupId"], student))
        self.assertTrue(store.rename_group(group["groupId"], self.owner, "改过的名"))

    def test_member_sees_all_messages_in_group(self):
        student = "u-" + uuid.uuid4().hex[:8]
        group = self._group()
        store.add_group_members(group["groupId"], self.owner, [
            {"userId": student, "name": "小红"}
        ])
        store.save_message(group["groupId"], self.owner, "user", "老师的话")
        store.save_message(group["groupId"], student, "user", "学生的话")
        store.notify_group(group["groupId"], self.owner, "通知")
        msgs = store.list_messages(group["groupId"], user_id=student)
        self.assertEqual(len(msgs), 3)
        senders = [m["senderName"] for m in msgs]
        self.assertIn("通知机器人", senders)

    def test_remove_member(self):
        student = "u-" + uuid.uuid4().hex[:8]
        group = self._group()
        store.add_group_members(group["groupId"], self.owner, [
            {"userId": student, "name": "小明"}
        ])
        result = store.remove_group_member(group["groupId"], self.owner, student)
        self.assertIsNotNone(result)
        ids = [m.get("id") for m in result["members"]]
        self.assertNotIn(student, ids)
        self.assertIsNone(store.get_group(group["groupId"], student))

    def test_student_sees_group_in_list(self):
        student = "u-" + uuid.uuid4().hex[:8]
        group = self._group("拉人测试群")
        store.add_group_members(group["groupId"], self.owner, [
            {"userId": student, "name": "学生A"}
        ])
        groups = store.list_groups(student)
        titles = [g["title"] for g in groups]
        self.assertIn("拉人测试群", titles)

    def test_add_duplicate_member_is_noop(self):
        student = "u-" + uuid.uuid4().hex[:8]
        group = self._group()
        store.add_group_members(group["groupId"], self.owner, [
            {"userId": student, "name": "小明"}
        ])
        count_after = store.get_group(group["groupId"], self.owner)["memberCount"]
        result = store.add_group_members(group["groupId"], self.owner, [
            {"userId": student, "name": "小明"}
        ])
        self.assertEqual(result["memberCount"], count_after)


if __name__ == "__main__":
    unittest.main()

class BotStoreTest(unittest.TestCase):
    def setUp(self):
        self.owner = "u-" + uuid.uuid4().hex[:8]
        store.init()

    def test_default_bots_seeded(self):
        bots = store.list_bots(self.owner)
        ids = [b["botId"] for b in bots]
        self.assertIn("bot-teaching", ids)
        self.assertIn("bot-notify", ids)

    def test_create_custom_bot(self):
        bot = store.create_bot(self.owner, "备课助手", "备", "写教案")
        self.assertEqual(bot["name"], "备课助手")
        self.assertTrue(bot["active"])
        bots = store.list_bots(self.owner)
        self.assertEqual(len(bots), 3)

    def test_default_bots_cannot_be_deleted(self):
        self.assertFalse(store.delete_bot("bot-teaching", self.owner))
        self.assertFalse(store.delete_bot("bot-notify", self.owner))

    def test_custom_bot_can_be_deleted(self):
        bot = store.create_bot(self.owner, "临时助手")
        self.assertTrue(store.delete_bot(bot["botId"], self.owner))
        bots = store.list_bots(self.owner)
        self.assertEqual(len(bots), 2)

    def test_create_friend_group_with_bot(self):
        friend = store.create_friend_group(self.owner, "bot-teaching")
        self.assertEqual(friend["kind"], "friend")
        self.assertEqual(friend["title"], "教学机器人")
        # owner + 教学机器人
        types = [m["type"] for m in friend["members"]]
        self.assertIn("owner", types)
        self.assertIn("bot", types)

    def test_friend_group_is_idempotent_per_bot(self):
        a = store.create_friend_group(self.owner, "bot-teaching")
        b = store.create_friend_group(self.owner, "bot-teaching")
        self.assertEqual(a["groupId"], b["groupId"])
        groups = [g for g in store.list_groups(self.owner) if g["kind"] == "friend"]
        self.assertEqual(len(groups), 1)

    def test_proactive_message_only_from_member_bot(self):
        friend = store.create_friend_group(self.owner, "bot-teaching")
        sid = friend["groupId"]
        # 教学机器人在群里，能发
        m1 = store.bot_proactive_message("bot-teaching", self.owner, sid, "你好")
        self.assertIsNotNone(m1)
        self.assertEqual(m1["senderId"], "bot-teaching")
        # 通知机器人不在这个好友会话里，不能发
        m2 = store.bot_proactive_message("bot-notify", self.owner, sid, "你好")
        self.assertIsNone(m2)

    def test_friend_group_shows_in_owner_list(self):
        friend = store.create_friend_group(self.owner, "bot-teaching")
        groups = store.list_groups(self.owner)
        titles = [g["title"] for g in groups]
        self.assertIn("教学机器人", titles)


class FriendStoreTest(unittest.TestCase):
    """真人好友：跨账号申请 / 通过 / 1:1 会话。"""

    def setUp(self):
        self.a = "u-a-" + uuid.uuid4().hex[:8]
        self.b = "u-b-" + uuid.uuid4().hex[:8]
        store.init()

    def _request(self, frm, to, frm_name="甲", to_name="乙"):
        return store.send_friend_request(frm, frm_name, "TEACHER", "", to, to_name, "STUDENT", "")

    def test_request_creates_both_directions(self):
        self._request(self.a, self.b)
        mine = store.list_friends(self.a)
        theirs = store.list_friends(self.b)
        self.assertEqual(mine[0]["status"], "pending_out")
        self.assertEqual(theirs[0]["status"], "pending_in")
        self.assertEqual(theirs[0]["peerName"], "甲")

    def test_cannot_add_self(self):
        result = store.send_friend_request(self.a, "我", "", "", self.a, "我")
        self.assertEqual(result["status"], "invalid")

    def test_accept_creates_direct_chat_visible_to_both(self):
        self._request(self.a, self.b)
        result = store.respond_friend_request(self.b, self.a, True, "乙", "STUDENT")
        self.assertEqual(result["status"], "accepted")
        group = store.get_group(result["groupId"], self.a)
        self.assertIsNotNone(group)
        self.assertEqual(group["kind"], "direct")
        ids = {m["id"] for m in group["members"]}
        self.assertEqual(ids, {self.a, self.b})
        # 双方的好友列表都能看到对方
        self.assertEqual(store.list_friends(self.a, "accepted")[0]["peerId"], self.b)
        self.assertEqual(store.list_friends(self.b, "accepted")[0]["peerId"], self.a)

    def test_mutual_request_auto_accepts(self):
        self._request(self.a, self.b)
        result = self._request(self.b, self.a, "乙", "甲")
        self.assertEqual(result["status"], "accepted")
        self.assertTrue(result["groupId"].startswith("dm_"))

    def test_open_friend_chat_is_idempotent(self):
        self._request(self.a, self.b)
        accepted = store.respond_friend_request(self.b, self.a, True, "乙", "STUDENT")
        g1 = store.open_friend_chat(self.a, self.b, "甲")
        g2 = store.open_friend_chat(self.a, self.b, "甲")
        self.assertEqual(g1["groupId"], g2["groupId"])
        self.assertEqual(g1["groupId"], accepted["groupId"])

    def test_non_friend_cannot_open_chat(self):
        self._request(self.a, self.b)
        self.assertIsNone(store.open_friend_chat(self.b, self.a, "乙"))

    def test_reject_removes_both_rows(self):
        self._request(self.a, self.b)
        store.respond_friend_request(self.b, self.a, False)
        self.assertEqual(store.list_friends(self.a), [])
        self.assertEqual(store.list_friends(self.b), [])

    def test_remove_friend_deletes_chat_and_messages(self):
        self._request(self.a, self.b)
        accepted = store.respond_friend_request(self.b, self.a, True, "乙", "STUDENT")
        store.save_message(accepted["groupId"], self.a, "user", "在吗")
        self.assertTrue(store.remove_friend(self.a, self.b))
        self.assertIsNone(store.get_group(accepted["groupId"], self.a))
        self.assertEqual(store.list_friends(self.a), [])
        self.assertEqual(store.list_friends(self.b), [])


class GroupBotsAndAutoSpeakTest(unittest.TestCase):
    """群里的机器人 + 自动发言（模板，不接 LLM）。"""

    def setUp(self):
        self.owner = "u-" + uuid.uuid4().hex[:8]
        store.init()
        self.group = store.create_group(self.owner, "自动发言测试群", with_notify=True)
        self.group_id = self.group["groupId"]

    def _custom_bot(self, name="备课助手"):
        return store.create_bot(self.owner, name, "备", "写教案")

    def test_add_bot_requires_owner_and_existing_bot(self):
        bot = self._custom_bot()
        other = "u-" + uuid.uuid4().hex[:8]
        self.assertIsNone(store.add_group_bot(self.group_id, other, bot["botId"]))
        self.assertIsNone(store.add_group_bot(self.group_id, self.owner, "bot-missing"))
        result = store.add_group_bot(self.group_id, self.owner, bot["botId"])
        self.assertIsNotNone(result)
        ids = [m.get("id") for m in result["members"] if m.get("type") == "bot"]
        self.assertIn(bot["botId"], ids)

    def test_add_bot_is_idempotent(self):
        bot = self._custom_bot()
        first = store.add_group_bot(self.group_id, self.owner, bot["botId"])
        second = store.add_group_bot(self.group_id, self.owner, bot["botId"])
        self.assertEqual(first["memberCount"], second["memberCount"])

    def test_cannot_remove_teaching_bot(self):
        self.assertIsNone(store.remove_group_bot(self.group_id, self.owner, "bot-teaching"))
        ids = [m.get("id") for m in store.get_group(self.group_id, self.owner)["members"]]
        self.assertIn("bot-teaching", ids)

    def test_remove_bot_disables_its_auto_speak(self):
        bot = self._custom_bot()
        store.add_group_bot(self.group_id, self.owner, bot["botId"])
        store.set_auto_speak(self.group_id, self.owner, bot["botId"], 60, True)
        self.assertTrue(store.get_auto_speak(self.group_id, self.owner)["enabled"])
        store.remove_group_bot(self.group_id, self.owner, bot["botId"])
        self.assertFalse(store.get_auto_speak(self.group_id, self.owner)["enabled"])

    def test_auto_speak_off_by_default_and_requires_bot_in_group(self):
        setting = store.get_auto_speak(self.group_id, self.owner)
        self.assertFalse(setting["enabled"])
        # bot 不在群里不能配置
        self.assertIsNone(store.set_auto_speak(self.group_id, self.owner, "bot-notify-x", 60, True))
        # 通知机器人在群里，可以
        result = store.set_auto_speak(self.group_id, self.owner, "bot-notify", 60, True)
        self.assertTrue(result["enabled"])
        self.assertEqual(result["intervalSeconds"], 60)

    def test_auto_speak_interval_is_clamped(self):
        result = store.set_auto_speak(self.group_id, self.owner, "bot-teaching", 5, True)
        self.assertEqual(result["intervalSeconds"], 60)
        result = store.set_auto_speak(self.group_id, self.owner, "bot-teaching", 999999, True)
        self.assertEqual(result["intervalSeconds"], 86400)

    def test_due_only_after_interval(self):
        store.set_auto_speak(self.group_id, self.owner, "bot-teaching", 60, True)
        now = time.time()
        due_now = [x for x in store.due_auto_speak(now=now + 10) if x["groupId"] == self.group_id]
        self.assertEqual(due_now, [])
        due_later = [x for x in store.due_auto_speak(now=now + 61) if x["groupId"] == self.group_id]
        self.assertEqual(len(due_later), 1)
        self.assertEqual(due_later[0]["botId"], "bot-teaching")

    def test_tick_posts_template_message_as_auto(self):
        bot = self._custom_bot("小备")
        store.add_group_bot(self.group_id, self.owner, bot["botId"])
        store.set_auto_speak(self.group_id, self.owner, bot["botId"], 60, True)
        future = time.time() + 120
        sent = [x for x in autospeak.tick(now=future) if x["groupId"] == self.group_id]
        self.assertEqual(len(sent), 1)
        message = sent[0]["message"]
        self.assertEqual(message["senderType"], "auto")
        self.assertEqual(message["senderId"], bot["botId"])
        self.assertIn("自动发言（模板）", message["content"])
        self.assertEqual(store.get_auto_speak(self.group_id, self.owner)["cursor"], 1)
        # 刚发过，再次 tick 不到期
        again = [x for x in autospeak.tick(now=future) if x["groupId"] == self.group_id]
        self.assertEqual(again, [])

    def test_template_is_deterministic_and_cycles(self):
        first = autospeak._bot_template("bot-teaching", "教学机器人", 0, "")
        again = autospeak._bot_template("bot-teaching", "教学机器人", 0, "")
        self.assertEqual(first, again)
        size = len(autospeak.TEMPLATES["bot-teaching"])
        self.assertEqual(autospeak._bot_template("bot-teaching", "教学机器人", size, ""), first)
        custom = autospeak._bot_template("bot-custom", "小备", 0, "高一(1)班")
        self.assertIn("小备", custom)
        self.assertIn("高一(1)班", custom)

    def test_disabling_auto_speak_stops_due(self):
        store.set_auto_speak(self.group_id, self.owner, "bot-teaching", 60, True)
        store.set_auto_speak(self.group_id, self.owner, "bot-teaching", 60, False)
        future = time.time() + 3600
        due = [x for x in store.due_auto_speak(now=future) if x["groupId"] == self.group_id]
        self.assertEqual(due, [])
