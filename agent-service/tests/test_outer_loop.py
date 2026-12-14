"""外循环（Outer Loop）专项测试：工具 / 路由 / 本地执行 / 状态机。"""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

OWNER = "utest_outer_owner"
SESSION = "utest_outer_session"


class OuterToolsTest(unittest.TestCase):
    def test_tools_loaded(self):
        from app.tools.registry import load_tools

        tools = load_tools()
        for name in (
            "outer.task_start", "outer.task_status", "outer.item_search",
            "outer.item_pick", "outer.item_adjust", "outer.item_lock",
            "outer.item_go", "outer.task_pause", "outer.task_resume",
        ):
            self.assertIn(name, tools, name)

    def test_agent_config(self):
        from app.guard.tool_policy import describe_agents

        agents = {a["id"]: a for a in describe_agents()}
        self.assertIn("outer-builder", agents)
        self.assertIn("outer.*", agents["outer-builder"]["allow"])


class OuterRoutingTest(unittest.TestCase):
    def _route(self, text):
        from app.routing.router import route

        return route(text)

    def test_start(self):
        r = self._route("开始出一套《数据结构》期中卷，3 道题")
        self.assertEqual(r["tool"], "outer.task_start")
        self.assertEqual(r["args"]["count"], 3)
        self.assertEqual(r["args"]["kind"], "EXAM_PAPER")

    def test_lesson_plan_start(self):
        r = self._route("开始写一份《数据结构》的教案")
        self.assertEqual(r["tool"], "outer.task_start")
        self.assertEqual(r["args"]["kind"], "LESSON_PLAN")

    def test_flow_phrases(self):
        cases = {
            "找一道栈和队列的题": ("outer.item_search", {"keyword": "栈和队列"}),
            "找一道题": ("outer.item_search", None),
            "用第 2 个": ("outer.item_pick", {"index": 1}),
            "这题太难，换简单点的": ("outer.item_adjust", None),
            "定了，下一题": ("outer.item_lock", {}),
            "看看整卷进度": ("outer.task_status", {}),
            "回头改第 3 题": ("outer.item_go", {"seq": 2}),
            "暂停这个任务": ("outer.task_pause", {}),
            "继续这个任务": ("outer.task_resume", {}),
            "关联课程 10": ("outer.item_search", {"courseId": "10"}),
            "下一项": ("outer.item_lock", {}),
            "发布这套卷子": ("outer.task_publish", {}),
            "把这份题库文档导入到小节 2": ("outer.item_import", {"sectionId": "2"}),
        }
        for text, (tool, subset) in cases.items():
            r = self._route(text)
            self.assertEqual(r.get("tool"), tool, text)
            if subset is not None:
                for k, v in subset.items():
                    self.assertEqual(r["args"].get(k), v, text)

    def test_generic_task_start(self):
        r = self._route("开始一个任务：调研、整理、结论")
        self.assertEqual(r["tool"], "outer.task_start")
        self.assertEqual(r["args"]["kind"], "GENERIC")
        self.assertEqual(r["args"]["items"], ["调研", "整理", "结论"])
        self.assertEqual(r["args"]["title"], "开始一个任务")

    def test_not_hijack_existing_domains(self):
        for text, tool in (
            ("把考试的时长改成 90 分钟", None),
            ("把《数据结构演示课》题库里的第 2 题改成简答题", "question.update"),
            ("给P9全景演示班的张三登记《期中考试》成绩 90", "workbench.score_set"),
        ):
            r = self._route(text)
            self.assertNotIn(
                r.get("tool"),
                ("outer.item_adjust", "outer.task_start", "outer.item_pick"),
                text,
            )


class OuterExecuteTest(unittest.TestCase):
    def setUp(self):
        from app.memory import store

        self.store = store
        for t in store.list_outer_tasks(OWNER):
            store.set_outer_task_status(str(t["taskId"]), OWNER, "archived")
        self.state = {"user_id": OWNER, "session_id": SESSION, "token": "", "results": []}

    def _run(self, tool, args=None):
        from app import outer_loop

        return outer_loop.execute(tool, args or {}, self.state)

    def test_full_loop(self):
        r = self._run("outer.task_start", {"title": "数据结构期中卷", "kind": "EXAM_PAPER", "count": 2})
        task_id = r["taskId"]
        self.assertEqual(r["total"], 2)
        self.assertEqual(r["status"], "active")

        with patch("app.outer_loop.call_tool", return_value=[
            {"id": 1, "title": "题1", "stem": "栈", "chapter": "第3章"},
            {"id": 2, "title": "题2", "stem": "队列", "chapter": "第3章"},
        ]):
            r = self._run("outer.item_search", {"taskId": task_id, "courseId": "10", "keyword": "*"})
        self.assertEqual(r["count"], 2)

        r = self._run("outer.item_pick", {"taskId": task_id, "index": 0})
        self.assertEqual(r["picked"]["title"], "题1")

        r = self._run("outer.item_adjust", {"taskId": task_id, "note": "太难"})
        self.assertEqual(r["rounds"], 1)

        r = self._run("outer.item_lock", {"taskId": task_id})
        self.assertEqual(r["nextIndex"], 1)

        r = self._run("outer.task_status", {"taskId": task_id})
        self.assertEqual(r["lockedCount"], 1)
        self.assertEqual(r["current"]["label"], "第 2 题")

        r = self._run("outer.item_go", {"taskId": task_id, "seq": 0})
        self.assertEqual(r["wentTo"], 0)

    def test_generic_task_with_custom_items(self):
        r = self._run("outer.task_start", {
            "title": "开始做一件事", "kind": "GENERIC", "items": "调研、整理、结论",
        })
        self.assertEqual(r["kind"], "GENERIC")
        self.assertEqual(r["total"], 3)
        self.assertEqual([i["label"] for i in r["items"]], ["调研", "整理", "结论"])
        r2 = self._run("outer.task_status", {"taskId": r["taskId"]})
        self.assertEqual(r2["current"]["label"], "调研")

    def test_custom_kind_free_form(self):
        r = self._run("outer.task_start", {
            "title": "课堂观察", "kind": "OBSERVATION", "items": ["听课", "记录", "反馈"],
        })
        self.assertEqual(r["kind"], "OBSERVATION")
        self.assertEqual(r["total"], 3)

    def test_publish_after_completion(self):
        tid = self._run("outer.task_start", {"title": "小卷", "kind": "EXAM_PAPER", "count": 1})["taskId"]
        item = self.store.outer_items(tid)[0]
        self.store.update_outer_item(
            item["itemId"], status="locked",
            picked='{"questionId": 1, "title": "题1"}',
        )
        self.store.set_outer_task_course(tid, OWNER, "10")
        with self.store._lock, self.store._conn() as conn:
            conn.execute("UPDATE outer_task SET status='completed' WHERE task_id=?", (tid,))
        with patch("app.outer_loop.call_tool", return_value={"id": 99}) as mock:
            r = self._run("outer.task_publish", {"taskId": tid})
        self.assertEqual(r["published"], True)
        self.assertEqual(r["examId"], 99)
        self.assertEqual(r["questionIds"], [1])
        args = mock.call_args.args[1]
        self.assertEqual(args["courseId"], 10)
        self.assertEqual(args["questionIds"], [1])

    def test_publish_requires_completion(self):
        tid = self._run("outer.task_start", {"title": "小卷", "count": 1})["taskId"]
        from app.tools.registry import ToolError
        with self.assertRaises(ToolError):
            self._run("outer.task_publish", {"taskId": tid})

    def test_item_import_uses_attachment_and_candidates(self):
        import tempfile, os
        tid = self._run("outer.task_start", {"title": "导入测试", "count": 1})["taskId"]
        self.store.set_outer_task_course(tid, OWNER, "10")
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
            f.write("题目：测试题？\n答案：A\n")
            path = f.name
        class R:
            status_code = 200
            def json(self):
                return {"code": 200, "data": {"imported": 1, "questions": [{"id": 7, "title": "测试题"}]}}
        try:
            with patch("httpx.Client") as hc:
                hc.return_value.__enter__.return_value.post.return_value = R()
                r = self._run("outer.item_import", {
                    "taskId": tid, "sectionId": "2", "filePath": path, "fileName": "q.txt",
                })
            self.assertEqual(r["imported"], 1)
            self.assertEqual(r["candidates"][0]["questionId"], 7)
        finally:
            os.unlink(path)

    def test_pause_resume(self):
        task_id = self._run("outer.task_start", {"title": "教案", "kind": "LESSON_PLAN"})["taskId"]
        self.assertEqual(self._run("outer.task_pause", {"taskId": task_id})["paused"], True)
        self.assertEqual(self.store.get_outer_task(task_id, OWNER)["status"], "paused")
        self.assertEqual(self._run("outer.task_resume", {"taskId": task_id})["resumed"], True)
        self.assertEqual(self.store.get_outer_task(task_id, OWNER)["status"], "active")

    def test_lock_all_completes(self):
        task_id = self._run("outer.task_start", {"title": "小卷", "count": 1})["taskId"]
        items = self.store.outer_items(task_id)
        self.store.update_outer_item(items[0]["itemId"], picked="x")
        r = self._run("outer.item_lock", {"taskId": task_id, "picked": "x"})
        self.assertEqual(r["status"], "completed")

    def test_no_task_errors(self):
        from app.tools.registry import ToolError

        with self.assertRaises(ToolError):
            self._run("outer.task_status", {})


class OuterReplyTest(unittest.TestCase):
    def _reply(self, tool, data):
        from app.graph.main_agent import _compose_reply

        state = {"action": {"tool": tool, "args": {}}, "result": data, "results": []}
        return _compose_reply(state)

    def test_start_reply(self):
        text = self._reply("outer.task_start", {
            "created": True, "title": "数据结构", "total": 3, "current": {"label": "第 1 题"},
        })
        self.assertIn("共 3 项", text)
        self.assertIn("下一项", text)

    def test_search_reply(self):
        text = self._reply("outer.item_search", {
            "label": "第 1 题", "keyword": "栈", "count": 1,
            "candidates": [{"title": "栈题", "stem": "FIFO?"}],
        })
        self.assertIn("找到 1 道候选题", text)
        self.assertIn("栈题", text)

    def test_publish_reply(self):
        text = self._reply("outer.task_publish", {
            "published": True, "examId": 9, "title": "期中卷",
            "questionIds": [1, 2], "skipped": ["小结"],
        })
        self.assertIn("考试草稿", text)
        self.assertIn("ID 9", text)
        self.assertIn("小结", text)

    def test_status_reply(self):
        text = self._reply("outer.task_status", {
            "title": "数据结构", "lockedCount": 1, "total": 3, "status": "active",
            "current": {"label": "第 2 题", "status": "pending"},
            "items": [{"label": "第 1 题", "status": "locked"},
                      {"label": "第 2 题", "status": "pending"}],
        })
        self.assertIn("1/3", text)
        self.assertIn("第 2 题", text)



class ItemSetContentPrefixTest(unittest.TestCase):
    def test_content_excludes_leading_colon(self):
        from app.routing.router import route
        for text, expected in [
            ("当前项是：本地模型延迟低", "本地模型延迟低"),
            ("这一项：abc", "abc"),
            ("这项是 xyz", "xyz"),
        ]:
            r = route(text)
            self.assertEqual(r.get("tool"), "outer.item_set", text)
            self.assertEqual(r["args"]["content"], expected, text)


if __name__ == "__main__":
    unittest.main()


class OuterRecentTaskTest(unittest.TestCase):
    """定稿后工作台要能再打开刚做完的任务，而不是老一辈没跑完的空任务。"""

    def test_recent_prefers_latest_completed_over_older_active(self):
        from app.memory import store

        owner = "utest_recent_owner"
        old = store.create_outer_task(owner, "旧的没跑完任务", session_id="s", item_labels=["a"])
        new = store.create_outer_task(owner, "刚定稿的任务", session_id="s", item_labels=["a"])
        store.set_outer_task_engine(new["taskId"], owner, status="completed")

        recent = store.recent_outer_task(owner)
        self.assertEqual(recent["taskId"], new["taskId"])
        self.assertEqual(recent["status"], "completed")
        # 旧任务确实还 active，只是不该再抢「最近」
        self.assertEqual((store.get_outer_task(old["taskId"], owner) or {}).get("status"), "active")

    def test_review_board_carries_landing_info(self):
        from app import outer_loop
        from app.memory import store

        owner = "utest_landing_owner"
        task = store.create_outer_task(owner, "写一份 PPT", session_id="s", item_labels=["导入"])
        items = store.outer_items(task["taskId"])
        store.add_outer_round(
            items[0]["itemId"], "system", "land",
            json.dumps(
                {
                    "landingType": "COURSEWARE",
                    "courseName": "数据结构",
                    "businessLabel": "教学课件",
                    "businessPath": "/courseware/teaching-courseware?courseId=20&resourceId=27",
                    "fileName": "二叉树遍历.pptx",
                },
                ensure_ascii=False,
            ),
        )
        board = outer_loop.execute(
            "outer.task_review", {"taskId": task["taskId"]}, {"user_id": owner}
        )
        self.assertEqual(board["landing"]["businessLabel"], "教学课件")
        self.assertEqual(
            board["landing"]["businessPath"],
            "/courseware/teaching-courseware?courseId=20&resourceId=27",
        )
        self.assertEqual(board["items"][0]["content"], "（还没生成）")

    def test_republish_refreshes_landing_link(self):
        """「AI 产物」页重发同一份产物后，工作台里的落地链接要指到新文件。"""
        from app import outer_loop
        from app.memory import store

        owner = "utest_relink_owner"
        task = store.create_outer_task(owner, "写一份 PPT", session_id="s", item_labels=["导入"])
        item = store.outer_items(task["taskId"])[0]
        store.add_outer_round(
            item["itemId"], "system", "land",
            json.dumps(
                {
                    "landingType": "COURSEWARE",
                    "artifactId": "25",
                    "businessLabel": "教学课件",
                    "businessPath": "/courseware/teaching-courseware?resourceId=23",
                    "fileName": "old.pptx",
                },
                ensure_ascii=False,
            ),
        )
        changed = store.update_outer_landing(
            owner, "25",
            {
                "landingType": "COURSEWARE",
                "landingRef": "28",
                "businessPath": "/courseware/teaching-courseware?resourceId=28",
                "businessLabel": "教学课件",
                "businessCourse": "数据结构",
                "fileName": "new.pptx",
            },
        )
        self.assertEqual(changed, 1)
        board = outer_loop.execute(
            "outer.task_review", {"taskId": task["taskId"]}, {"user_id": owner}
        )
        self.assertTrue(board["landing"]["businessPath"].endswith("resourceId=28"))
        self.assertEqual(board["landing"]["businessCourse"], "数据结构")
        # 别的产物不会被误改
        self.assertEqual(store.update_outer_landing(owner, "999", {"fileName": "x"}), 0)
