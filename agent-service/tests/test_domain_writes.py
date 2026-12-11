"""新增教学域写能力的路由 / 工具声明 / 回读测试。

覆盖：
1. 论坛互动与管理（评论 / 点赞 / 删帖 / 删评论 / 审核 / 置顶 / 取消置顶）
2. 公告写操作（新建 / 修改 / 删除 / 发布 / 撤回 / 置顶）
3. 课程资源审核 / 重建索引
4. 题库主观题批阅 / 文档解析入库
5. 章节测验写操作 / 主观题批阅
6. 作业批量给分 / 催交
7. 学生提交作业 / 考试
8. 核对入口与写后回读

不依赖 VTR 服务与真实模型。
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

from app.routing.router import route


class ForumManageRoutingTest(unittest.TestCase):
    def test_audit_approve(self):
        result = route("审核通过论坛帖子《第一次教研活动复盘》")
        self.assertEqual(result["kind"], "action")
        self.assertEqual(result["tool"], "forum.audit")
        self.assertEqual(result["agent"], "admin-builder")
        self.assertEqual(result["args"]["status"], "APPROVED")
        self.assertEqual(result["args"]["postTitle"], "第一次教研活动复盘")

    def test_audit_reject_with_remark(self):
        result = route("驳回论坛帖子《广告贴》，备注：与课程无关")
        self.assertEqual(result["tool"], "forum.audit")
        self.assertEqual(result["args"]["status"], "REJECTED")
        self.assertEqual(result["args"]["remark"], "与课程无关")

    def test_audit_approve_with_pin(self):
        result = route("审核通过论坛帖子《通知》并置顶 3 天")
        self.assertEqual(result["tool"], "forum.audit")
        self.assertTrue(result["args"]["pin"])
        self.assertEqual(result["args"]["pinDays"], 3)

    def test_pin(self):
        result = route("把论坛帖子《通知》置顶 3 天")
        self.assertEqual(result["tool"], "forum.pin")
        self.assertEqual(result["args"]["pinDays"], 3)

    def test_cancel_pin(self):
        result = route("取消置顶论坛帖子《通知》")
        self.assertEqual(result["tool"], "forum.cancel_pin")

    def test_delete_post(self):
        result = route("删除论坛帖子《旧通知》")
        self.assertEqual(result["tool"], "forum.delete_post")
        self.assertEqual(result["args"]["postTitle"], "旧通知")

    def test_like(self):
        result = route("给论坛帖子《复盘》点赞")
        self.assertEqual(result["tool"], "forum.like")
        self.assertEqual(result["agent"], "forum-builder")

    def test_comment(self):
        result = route("评论论坛帖子《复盘》：这次公开课很有启发")
        self.assertEqual(result["tool"], "forum.comment")
        self.assertEqual(result["args"]["content"], "这次公开课很有启发")

    def test_delete_comment(self):
        result = route("删除论坛帖子《复盘》下评论：广告")
        self.assertEqual(result["tool"], "forum.delete_comment")
        self.assertEqual(result["args"]["commentContent"], "广告")

    def test_review_without_verdict_asks_back(self):
        result = route("审核论坛帖子《复盘》")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("通过", result["reply"])


class NoticeWriteRoutingTest(unittest.TestCase):
    def test_create(self):
        result = route("发布公告《期末考试安排》：1 月 10 日上午 9 点")
        self.assertEqual(result["tool"], "notice.create")
        self.assertEqual(result["agent"], "admin-builder")
        self.assertEqual(result["args"]["title"], "期末考试安排")
        self.assertIn("1 月 10 日", result["args"]["content"])

    def test_withdraw(self):
        result = route("撤回公告《期末考试安排》")
        self.assertEqual(result["tool"], "notice.withdraw")

    def test_delete(self):
        result = route("删除公告《旧通知》")
        self.assertEqual(result["tool"], "notice.delete")

    def test_pin(self):
        result = route("置顶公告《期末考试安排》")
        self.assertEqual(result["tool"], "notice.pin")
        self.assertTrue(result["args"]["isTop"])

    def test_update_content(self):
        result = route("把公告《期末考试安排》的内容改成 1 月 11 日")
        self.assertEqual(result["tool"], "notice.update")
        self.assertEqual(result["args"]["content"], "1 月 11 日")

    def test_notice_read_not_hijacked(self):
        result = route("看看学校公告")
        self.assertNotIn(result.get("tool"), {"notice.create", "notice.delete"})


class AiResourceReviewRoutingTest(unittest.TestCase):
    def test_review_approve(self):
        result = route("审核通过《数据结构演示课》的课程资源《讲义.pdf》")
        self.assertEqual(result["tool"], "ai-resource.review")
        self.assertEqual(result["args"]["action"], "APPROVE")
        self.assertEqual(result["args"]["documentName"], "讲义.pdf")

    def test_review_reject(self):
        result = route("驳回《数据结构演示课》的课程资源《讲义.pdf》，备注：内容不完整")
        self.assertEqual(result["tool"], "ai-resource.review")
        self.assertEqual(result["args"]["action"], "REJECT")
        self.assertEqual(result["args"]["remark"], "内容不完整")

    def test_reindex(self):
        result = route("重建《数据结构演示课》课程资源《讲义.pdf》的索引")
        self.assertEqual(result["tool"], "ai-resource.reindex")


class QuizManageRoutingTest(unittest.TestCase):
    def test_create(self):
        result = route("在《数据结构演示课》建章节测验《第 2 章测验》")
        self.assertEqual(result["tool"], "quiz.create")
        self.assertEqual(result["args"]["title"], "第 2 章测验")

    def test_publish(self):
        result = route("发布章节测验《第 2 章测验》")
        self.assertEqual(result["tool"], "quiz.publish")

    def test_delete(self):
        result = route("删除《数据结构演示课》的章节测验《第 2 章测验》")
        self.assertEqual(result["tool"], "quiz.delete")

    def test_review_pending(self):
        result = route("《数据结构演示课》有哪些待批改的主观题")
        self.assertEqual(result["tool"], "quiz.review_pending")

    def test_review_answer(self):
        result = route("《数据结构演示课》批改答卷 34 给 8 分")
        self.assertEqual(result["tool"], "quiz.review_answer")
        self.assertEqual(result["args"]["score"], 8)

    def test_review_exam_answers_by_course(self):
        # 「批改《课程》的考试答卷」里的书名号是课程，不是考试标题
        result = route("批改《数据结构演示课》的考试答卷")
        self.assertEqual(result["tool"], "quiz.review_pending")
        self.assertEqual(result["args"]["courseName"], "数据结构演示课")

    def test_review_course_only(self):
        result = route("批改《数据结构演示课》")
        self.assertEqual(result["tool"], "quiz.review_pending")

    def test_review_by_exam_title_asks_course(self):
        # 单一书名号本身是考试标题时，不能把它当课程
        for text in ("批改《期中考试》", "批改试卷《期中考试》"):
            result = route(text)
            self.assertEqual(result["kind"], "clarify", text)
            self.assertIn("待批改答卷", result["reply"], text)
            self.assertNotEqual(result.get("tool"), "workbench.lesson_plan", text)

    def test_review_answer_without_course_asks_course(self):
        result = route("给考试答卷 12 打 8 分")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("哪门课", result["reply"])

    def test_assignment_review_not_hijacked(self):
        result = route("批改作业《实验一》里张三的提交，给 88 分")
        self.assertEqual(result["tool"], "assignment.review")

    def test_quiz_read_not_hijacked(self):
        result = route("《数据结构演示课》有章节测验吗")
        self.assertNotEqual(result.get("tool"), "quiz.create")


class AssignmentBulkRoutingTest(unittest.TestCase):
    def test_batch_review(self):
        result = route("给作业《实验一》所有提交都打 80 分")
        self.assertEqual(result["tool"], "assignment.batch_review")
        self.assertEqual(result["args"]["score"], 80)

    def test_remind(self):
        result = route("催交作业《实验一》还没交的学生")
        self.assertEqual(result["tool"], "assignment.remind")

    def test_remind_missing_title(self):
        result = route("催交作业")
        self.assertEqual(result["kind"], "clarify")


class StudentSubmitRoutingTest(unittest.TestCase):
    def test_submit_assignment(self):
        result = route("提交作业《实验一》：我的实验报告", role="STUDENT")
        self.assertEqual(result["tool"], "student.submit_assignment")
        self.assertEqual(result["args"]["assignmentTitle"], "实验一")
        self.assertEqual(result["args"]["content"], "我的实验报告")

    def test_submit_assignment_missing_content(self):
        result = route("提交作业《实验一》", role="STUDENT")
        self.assertEqual(result["kind"], "clarify")
        self.assertIn("正文", result["reply"])

    def test_start_exam(self):
        result = route("开始考试《期中考试》", role="STUDENT")
        self.assertEqual(result["tool"], "student.exam_start")
        self.assertEqual(result["args"]["examTitle"], "期中考试")

    def test_submit_exam_is_two_steps(self):
        result = route("提交考试《期中考试》：1.A 2.B", role="STUDENT")
        self.assertEqual(result["tool"], "student.exam_start")
        steps = result["steps"]
        self.assertEqual([s["tool"] for s in steps], ["student.exam_start", "student.exam_submit"])
        self.assertTrue(steps[1]["args"]["_defer_attempt"])
        self.assertEqual(steps[1]["args"]["answerText"], "1.A 2.B")


class QuestionReviewRoutingTest(unittest.TestCase):
    def test_review_pending(self):
        result = route("《数据结构演示课》题库有哪些待批改的主观题")
        self.assertEqual(result["tool"], "question.review_pending")

    def test_review_attempt(self):
        result = route("《数据结构演示课》批改题库作答 12 给 8 分")
        self.assertEqual(result["tool"], "question.review_attempt")
        self.assertEqual(result["args"]["id"], 12)
        self.assertEqual(result["args"]["score"], 8)

    def test_parse_document(self):
        result = route("解析《数据结构演示课》的题库文档")
        self.assertEqual(result["tool"], "question.parse_document")


class ToolDeclarationTest(unittest.TestCase):
    def test_new_tools_declared(self):
        from app.tools.registry import get_tool

        names = {
            "forum.audit": ("POST", "/api/forum/admin/post/{id}/audit", "R2"),
            "forum.pin": ("POST", "/api/forum/admin/post/{id}/audit", "R2"),
            "forum.cancel_pin": ("POST", "/api/forum/admin/post/{id}/cancel-pin", "R2"),
            "forum.delete_post": ("DELETE", "/api/forum/post/{id}", "R3"),
            "forum.delete_comment": ("DELETE", "/api/forum/comment/{id}", "R3"),
            "notice.create": ("POST", "/api/notices", "R2"),
            "notice.delete": ("DELETE", "/api/notices/{id}", "R3"),
            "ai-resource.review": ("POST", "/api/ai/course-resources/{id}/review", "R2"),
            "ai-resource.reindex": ("POST", "/api/ai/course-resources/{id}/reindex", "R2"),
            "quiz.create": ("POST", "/api/chapter-quizzes", "R2"),
            "quiz.delete": ("DELETE", "/api/chapter-quizzes/{id}", "R3"),
            "quiz.review_answer": ("POST", "/api/chapter-quizzes/answers/{answerId}/review", "R2"),
            "exam.update": ("PUT", "/api/exams/{id}", "R2"),
            "exam.delete": ("DELETE", "/api/exams/{id}", "R3"),
            "assignment.batch_review": ("POST", "/api/submissions/batch-review", "R2"),
            "assignment.remind": ("POST", "/api/assignments/{id}/remind", "R2"),
            "student.exam_start": ("POST", "/api/chapter-quizzes/{id}/start", "R2"),
            "student.exam_submit": ("POST", "/api/chapter-quizzes/attempts/{attemptId}/submit", "R2"),
            "course.sections": ("GET", "/api/courses/{id}/sections", "R0"),
        }
        for name, (method, path, risk) in names.items():
            spec = get_tool(name)
            self.assertEqual(spec.method, method, name)
            self.assertEqual(spec.path, path, name)
            self.assertEqual(spec.risk, risk, name)

    def test_admin_tools_go_to_admin_builder(self):
        from app.tools.registry import get_tool

        self.assertEqual(get_tool("notice.create").agent, "admin-builder")
        self.assertEqual(get_tool("forum.audit").agent, "admin-builder")
        # 只读公告仍走班级助手，不能被整份文件带走
        self.assertEqual(get_tool("notification.list").agent, "class-builder")


class VerifyAndLinkTest(unittest.TestCase):
    def test_forum_admin_readback_matches(self):
        from app.graph.main_agent import _verify_forum_admin

        state = {"token": "t0k"}

        def fake_call_tool(spec, args, token):
            return {"id": 7, "title": "通知", "auditStatus": "APPROVED", "pinned": True}

        with patch("app.graph.main_agent.call_tool", fake_call_tool):
            payload = _verify_forum_admin(state, 7, "APPROVED", True)
        self.assertTrue(payload["verified"])
        self.assertEqual(payload["auditStatus"], "APPROVED")

    def test_forum_admin_readback_mismatch(self):
        from app.graph.main_agent import _verify_forum_admin

        state = {"token": "t0k"}

        def fake_call_tool(spec, args, token):
            return {"id": 7, "title": "通知", "auditStatus": "PENDING", "pinned": False}

        with patch("app.graph.main_agent.call_tool", fake_call_tool):
            payload = _verify_forum_admin(state, 7, "APPROVED", True)
        self.assertFalse(payload["verified"])

    def test_exam_delete_readback_404(self):
        from app.graph.main_agent import _verify_exam
        from app.tools.registry import ToolError

        state = {"token": "t0k"}

        def fake_call_tool(spec, args, token):
            raise ToolError("考试不存在", code=404)

        with patch("app.graph.main_agent.call_tool", fake_call_tool):
            payload = _verify_exam(state, 9, expect_absent=True)
        self.assertTrue(payload["deleted"])

    def test_links(self):
        from app.links import verify_line

        self.assertIn("/forum", verify_line("forum.pin", {"postTitle": "通知"}, {}))
        self.assertIn("/notices", verify_line("notice.delete", {"noticeTitle": "旧通知"}, {}))
        self.assertIn("/courseware", verify_line("quiz.publish", {"courseId": 3, "quizTitle": "测验"}, {}))
        self.assertIn("/assignments", verify_line("assignment.remind", {"assignmentTitle": "实验一"}, {}))
        self.assertIn("/courseware", verify_line("exam.delete", {"courseId": 3, "examTitle": "期中"}, {}))

    def test_reply_mentions_unknown_state(self):
        from app.graph.main_agent import _compose_reply

        text = _compose_reply(
            {
                "action": {"tool": "forum.audit", "args": {"postTitle": "通知"}},
                "result": {"postId": 7, "title": "通知", "verified": False, "note": "回读失败"},
                "results": [],
            }
        )
        self.assertIn("核对", text)

    def test_exam_submit_answers_mapping(self):
        from app.graph.main_agent import _build_exam_answers

        questions = [{"id": 11, "sortOrder": 1}, {"id": 12, "sortOrder": 2}]
        answers, problem = _build_exam_answers("1.A 2.对", questions)
        self.assertIsNone(problem)
        self.assertEqual(answers[0], {"questionId": 11, "answer": "A"})
        self.assertEqual(answers[1], {"questionId": 12, "answer": "对"})

    def test_exam_submit_answers_out_of_range(self):
        from app.graph.main_agent import _build_exam_answers

        answers, problem = _build_exam_answers("5.A", [{"id": 11, "sortOrder": 1}])
        self.assertEqual(answers, [])
        self.assertIn("题号对不上", problem)


if __name__ == "__main__":
    unittest.main()
