"""失败回滚：逆序、真实逆操作、没有逆操作就如实标出来。"""
from __future__ import annotations

import unittest

from app.graph.compensation import plan_compensation, summarize_compensation


class CompensationPlanTest(unittest.TestCase):
    def test_reverse_order(self):
        completed = [
            {"tool": "course.create", "args": {"courseName": "数据结构实验"}, "data": 101},
            {"tool": "chapter.create", "args": {"courseId": 101, "title": "绪论"}, "data": 201},
        ]
        plan = plan_compensation(completed)
        self.assertEqual([step["tool"] for step in plan], ["chapter.archive", "course.archive"])
        self.assertEqual(plan[0]["args"], {"courseId": 101, "chapterId": 201})
        self.assertEqual(plan[1]["args"], {"courseId": 101})

    def test_assignment_delete(self):
        # 布置作业的逆操作是内部工具 assignment.delete_rollback（不进路由）
        plan = plan_compensation(
            [{"tool": "assignment.create", "args": {"title": "实验一"}, "data": {"id": 88, "title": "实验一"}}]
        )
        self.assertEqual(plan[0]["tool"], "assignment.delete_rollback")
        self.assertEqual(plan[0]["args"], {"id": 88})

    def test_upload_has_no_inverse(self):
        plan = plan_compensation(
            [{"tool": "courseware.upload", "args": {"fileName": "第1章.pdf"}, "data": "/uploads/x.pdf"}]
        )
        self.assertTrue(plan[0]["manual"])
        self.assertIsNone(plan[0]["tool"])
        self.assertIn("手动", plan[0]["reason"])

    def test_missing_id_becomes_manual(self):
        plan = plan_compensation([{"tool": "course.create", "args": {}, "data": None}])
        self.assertTrue(plan[0]["manual"])
        self.assertIn("没有课程 ID", plan[0]["reason"])

    def test_summary_is_honest(self):
        text = summarize_compensation(
            [
                {"label": "建课程", "ok": True},
                {"label": "上传文件", "manual": True, "reason": "没有删除接口"},
                {"label": "加章节", "ok": False, "message": "403"},
            ]
        )
        self.assertIn("已回滚：建课程", text)
        self.assertIn("回滚失败：加章节（403）", text)
        self.assertIn("需要手动处理：上传文件", text)

    def test_manual_hints_are_actionable(self):
        from app.graph.compensation import plan_compensation

        plan = plan_compensation([
            {"tool": "course.create", "ok": True, "data": {"id": 9}, "args": {"courseName": "测试课"}},
            {"tool": "courseware.upload", "ok": True, "data": {"fileUrl": "/uploads/x.pdf"}, "args": {}},
            {"tool": "assignment.create", "ok": True, "data": 3, "args": {"title": "作业一"}},
        ])
        hints = " ".join(str(x.get("reason") or "") for x in plan if x.get("manual"))
        # course.create / assignment.create 已有真实逆操作，会被自动补偿；
        # 只有无逆操作的项目才是 MANUAL，提示必须可照着做
        self.assertIn("课件管理", hints)
        from app.graph.compensation import _MANUAL_HINT
        self.assertIn("归档课程", _MANUAL_HINT["course.create"])
        self.assertIn("删掉作业", _MANUAL_HINT["assignment.create"])


if __name__ == "__main__":
    unittest.main()


class CompensationExecutionTest(unittest.TestCase):
    """execute_node 里真的按逆序调用回滚接口。"""

    def test_failed_batch_is_rolled_back(self):
        import unittest.mock as mock

        from app.graph import main_agent
        from app.tools.registry import ToolError

        calls: list[tuple[str, dict]] = []

        def fake_call(spec, args, token):
            calls.append((spec.name, dict(args)))
            if spec.name == "course.create":
                return 900
            if spec.name == "chapter.create":
                return 901
            if spec.name == "assignment.create":
                raise ToolError("作业服务 500", code=500)
            return None

        actions = [
            {"tool": "course.create", "args": {"courseName": "回滚演示课"}},
            {"tool": "chapter.create", "args": {"courseId": 900, "title": "第一章"}},
            {"tool": "assignment.create", "args": {
                "courseId": 900, "title": "作业一", "deadline": "2026-12-01T23:59:00",
                "publishType": "ALL",
            }},
        ]
        state = {
            "mode": "run", "run_id": "run_comp_test", "session_id": "s", "user_id": "u",
            "token": "", "actions": actions,
        }
        with mock.patch("app.graph.sub_agent.call_tool", side_effect=fake_call), \
             mock.patch.object(main_agent, "call_tool", side_effect=fake_call), \
             mock.patch.object(main_agent, "_verify_course", return_value={"verified": True}), \
             mock.patch.object(main_agent, "_verify_chapter", return_value={"verified": True}):
            result = main_agent.execute_node(state)

        names = [name for name, _ in calls]
        # 逆序：先撤章节，再撤课程；失败的那一步不撤
        self.assertEqual(names[-2:], ["chapter.archive", "course.archive"])
        self.assertEqual(calls[-2][1], {"courseId": 900, "chapterId": 901})
        self.assertEqual(result["status"], "FAILED")
        self.assertEqual(result["failedStep"], 3)
        self.assertTrue(all(item["ok"] for item in result["compensations"]))
        self.assertEqual(result["compensations"][0]["label"], "加章节")
        # 回滚后不能再出现在「可续跑」列表里：课程已经撤了，续跑第 4 步没有意义
        from app.memory import store

        progress = store.load_progress("run_comp_test")
        self.assertEqual(progress["status"], "COMPENSATED")
        # 失败的是第 3 步，已完成 2 步；续跑语义记的是“已完成步数”，不是失败步号
        self.assertEqual(progress["stepIndex"], 2)


class CompensationReplyTest(unittest.TestCase):
    def test_existing_reply_keeps_compensation(self):
        """失败步骤自己写了具体原因时，回滚结果不能被覆盖。"""
        from app.graph import main_agent

        state = {
            "reply": "没找到和《量子力学班》对得上的教学班。",
            "compensations": [
                {"label": "加章节", "ok": True},
                {"label": "建课程", "ok": True},
            ],
        }
        main_agent._attach_compensation(state, 4)
        self.assertIn("第 4 步没成", state["reply"])
        self.assertIn("没找到和《量子力学班》对得上的教学班", state["reply"])
        self.assertIn("已回滚：加章节、建课程", state["reply"])
