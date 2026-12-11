"""P6：token 级用量估算 + 落库 + 统计。"""
from __future__ import annotations

import unittest
import uuid

from app.memory import store
from app.usage.tokens import estimate_payload, estimate_prompt, estimate_tokens, usage_record


class EstimateTest(unittest.TestCase):
    def test_empty_is_zero(self):
        self.assertEqual(estimate_tokens(""), 0)
        self.assertEqual(estimate_payload(None), 0)

    def test_cjk_is_about_one_per_char(self):
        text = "帮我写一份教案"  # 7 个汉字
        self.assertGreaterEqual(estimate_tokens(text), 7)
        self.assertLessEqual(estimate_tokens(text), 9)

    def test_ascii_is_cheaper_per_char(self):
        self.assertLess(estimate_tokens("hello world"), len("hello world"))

    def test_payload_handles_dict(self):
        self.assertGreater(estimate_payload({"courseName": "数据结构演示课"}), 6)

    def test_prompt_includes_retrieved_content(self):
        base = {"message": "检索二叉树"}
        with_content = {
            **base,
            "results": [{"tool": "ai.retrieve", "data": {"content": "二叉树是每个结点最多有两个子结点的树。" * 5}}],
        }
        self.assertGreater(estimate_prompt(with_content), estimate_prompt(base) + 40)

    def test_usage_record_marks_estimate(self):
        usage = usage_record({"message": "你好"}, "你好呀")
        self.assertEqual(usage["method"], "estimate:char")
        self.assertEqual(usage["totalTokens"], usage["promptTokens"] + usage["completionTokens"])
        self.assertEqual(usage["provider"], "rules")


class UsageStoreTest(unittest.TestCase):
    def test_record_and_summary(self):
        run_id = "run_usage_" + uuid.uuid4().hex[:8]
        store.record_usage(
            run_id,
            "s-usage",
            "u-usage",
            provider="rules",
            model="rule-router",
            prompt_tokens=10,
            completion_tokens=20,
            total_tokens=30,
            method="estimate:char",
        )
        single = store.usage_for_run(run_id)
        self.assertEqual(single["totalTokens"], 30)
        self.assertTrue(single["estimated"])

        summary = store.usage_summary(days=1)
        self.assertGreaterEqual(summary["runs"], 1)
        self.assertGreaterEqual(summary["totalTokens"], 30)
        self.assertIn("estimate", summary["method"])
        self.assertTrue(summary["estimated"])
        self.assertIn("估算", summary["note"])

    def test_same_run_updates_not_duplicates(self):
        run_id = "run_usage_dup_" + uuid.uuid4().hex[:8]
        for total in (10, 25):
            store.record_usage(
                run_id,
                "s",
                "u",
                provider="rules",
                model="m",
                prompt_tokens=total - 5,
                completion_tokens=5,
                total_tokens=total,
                method="estimate:char",
            )
        self.assertEqual(store.usage_for_run(run_id)["totalTokens"], 25)

    def test_unknown_run_returns_none(self):
        self.assertIsNone(store.usage_for_run("nope-" + uuid.uuid4().hex))


if __name__ == "__main__":
    unittest.main()
