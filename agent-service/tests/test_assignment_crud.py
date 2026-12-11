"""作业改 / 删：写后回读（_verify_assignment / _verify_assignment_deleted）单元测试。

覆盖点（对应端到端验收里最容易误判的三处）：
1. update 改截止时间时 args 里没有 title —— 必须靠调用方传 expected_title，
   否则拿空串去比会误判；没传期望标题时只校验存在性，不做标题比对。
2. detail 返回可能包一层 data / assignment / detail，要能剥壳取到真实 id。
3. 删除回读：列表里已不存在才算删成功；列表里还在要判失败（防止"以为删了其实没删"）。

全部用 patch 把 get_tool / call_tool 换成假实现，不打真实后端、不需要 token。
"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from app.graph import main_agent
from app.tools.registry import ToolError


class _Recorder:
    """收集 _emit 抛出的事件，供断言。"""

    def __init__(self) -> None:
        self.events: list[dict] = []

    def __call__(self, event: dict) -> None:
        self.events.append(event)

    def of(self, name: str) -> list[dict]:
        return [e for e in self.events if e.get("event") == name]


def _state(**extra) -> dict:
    rec = _Recorder()
    state = {"token": "fake-token", "emit": rec, "studentCount": 0}
    state.update(extra)
    state["_rec"] = rec
    return state


class VerifyAssignmentTest(unittest.TestCase):
    """_verify_assignment：create / update 写后回读。"""

    def test_create_title_matches(self):
        state = _state()
        with patch.object(main_agent, "get_tool", return_value=object()), patch.object(
            main_agent, "call_tool", return_value={"id": 21, "title": "实验一", "deadline": "2026-12-25"}
        ):
            payload = main_agent._verify_assignment(state, 21, {"title": "实验一"})

        self.assertIsNotNone(payload)
        self.assertTrue(payload["verified"])
        self.assertEqual(payload["assignmentId"], 21)
        self.assertEqual(payload["title"], "实验一")
        verified = state["_rec"].of("verified")
        self.assertEqual(len(verified), 1)
        self.assertTrue(verified[0]["ok"])

    def test_update_without_title_uses_expected_title(self):
        """update 改截止时间：args 无 title，靠 expected_title 校验，不能误判失败。"""
        state = _state(assignmentTitle="实验一")
        with patch.object(main_agent, "get_tool", return_value=object()), patch.object(
            main_agent,
            "call_tool",
            return_value={"id": 22, "title": "实验一", "deadline": "2026-12-25T23:59:00"},
        ):
            payload = main_agent._verify_assignment(
                state, 22, {"id": 22, "deadline": "2026-12-25T23:59:00"}, expected_title="实验一"
            )

        self.assertTrue(payload["verified"])
        self.assertEqual(payload["deadline"], "2026-12-25T23:59:00")

    def test_update_without_any_title_only_checks_existence(self):
        """既没 args.title 也没 expected_title：只校验存在性，不因空串恒不匹配而失败。"""
        state = _state()
        with patch.object(main_agent, "get_tool", return_value=object()), patch.object(
            main_agent, "call_tool", return_value={"id": 22, "title": "随便什么标题"}
        ):
            payload = main_agent._verify_assignment(state, 22, {"id": 22})

        self.assertTrue(payload["verified"])

    def test_title_mismatch_fails(self):
        state = _state()
        with patch.object(main_agent, "get_tool", return_value=object()), patch.object(
            main_agent, "call_tool", return_value={"id": 21, "title": "别的作业"}
        ):
            payload = main_agent._verify_assignment(state, 21, {"title": "实验一"})

        self.assertFalse(payload["verified"])
        self.assertFalse(state["_rec"].of("verified")[0]["ok"])

    def test_id_mismatch_fails(self):
        state = _state()
        with patch.object(main_agent, "get_tool", return_value=object()), patch.object(
            main_agent, "call_tool", return_value={"id": 999, "title": "实验一"}
        ):
            payload = main_agent._verify_assignment(state, 21, {"title": "实验一"})

        self.assertFalse(payload["verified"])

    def test_detail_wrapped_in_data_is_unwrapped(self):
        """detail 包一层 data 时要剥壳，否则 found 恒 False。"""
        state = _state()
        with patch.object(main_agent, "get_tool", return_value=object()), patch.object(
            main_agent, "call_tool", return_value={"data": {"id": 23, "title": "实验三"}}
        ):
            payload = main_agent._verify_assignment(state, 23, {"title": "实验三"})

        self.assertTrue(payload["verified"])
        self.assertEqual(payload["title"], "实验三")

    def test_detail_wrapped_in_assignment_is_unwrapped(self):
        state = _state()
        with patch.object(main_agent, "get_tool", return_value=object()), patch.object(
            main_agent, "call_tool", return_value={"assignment": {"id": "24", "title": "实验四"}}
        ):
            payload = main_agent._verify_assignment(state, 24, {"title": "实验四"})

        self.assertTrue(payload["verified"], "id 是字符串 '24' 也应与 int 24 等价")

    def test_tool_error_returns_none_and_emits_ok_false(self):
        state = _state()
        with patch.object(main_agent, "get_tool", return_value=object()), patch.object(
            main_agent, "call_tool", side_effect=ToolError("作业不存在", code=404)
        ):
            payload = main_agent._verify_assignment(state, 21, {"title": "实验一"})

        self.assertIsNone(payload)
        verified = state["_rec"].of("verified")
        self.assertEqual(len(verified), 1)
        self.assertFalse(verified[0]["ok"])
        self.assertEqual(verified[0]["message"], "作业不存在")


class VerifyAssignmentDeletedTest(unittest.TestCase):
    """_verify_assignment_deleted：删除后回读列表。"""

    @staticmethod
    def _list_payload(titles: list[str]) -> dict:
        return {"records": [{"id": i + 1, "title": t} for i, t in enumerate(titles)]}

    def test_deleted_when_title_gone(self):
        state = _state()
        with patch.object(main_agent, "get_tool", return_value=object()), patch.object(
            main_agent, "call_tool", return_value=self._list_payload(["实验一", "实验二"])
        ):
            payload = main_agent._verify_assignment_deleted(state, {"assignmentTitle": "实验三"})

        self.assertIsNotNone(payload)
        self.assertTrue(payload["verified"])
        self.assertTrue(state["_rec"].of("verified")[0]["ok"])

    def test_not_deleted_when_title_still_present(self):
        """列表里还在 = 没删掉，必须判失败（防止误报成功）。"""
        state = _state()
        with patch.object(main_agent, "get_tool", return_value=object()), patch.object(
            main_agent, "call_tool", return_value=self._list_payload(["实验一", "实验三"])
        ):
            payload = main_agent._verify_assignment_deleted(state, {"assignmentTitle": "实验三"})

        self.assertFalse(payload["verified"])
        self.assertFalse(state["_rec"].of("verified")[0]["ok"])

    def test_list_tool_error_returns_none(self):
        state = _state()
        with patch.object(main_agent, "get_tool", return_value=object()), patch.object(
            main_agent, "call_tool", side_effect=ToolError("登录已失效", code=401)
        ):
            payload = main_agent._verify_assignment_deleted(state, {"assignmentTitle": "实验三"})

        self.assertIsNone(payload)
        self.assertFalse(state["_rec"].of("verified")[0]["ok"])


if __name__ == "__main__":
    unittest.main()
