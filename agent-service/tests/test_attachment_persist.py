"""附件跨轮持久化：pending 保存附件元信息，confirm 轮恢复。"""

from __future__ import annotations

import unittest

from app.memory import store


class AttachmentPersistTest(unittest.TestCase):
    def test_pending_roundtrips_attachments(self):
        owner = "uattach_owner"
        cid = store.save_pending(
            session_id="sess_attach",
            user_id=owner,
            actions=[{"tool": "courseware.create", "args": {"title": "x"}, "risk": "R2"}],
            plan=[],
            attachments=[{"fileName": "a.pdf", "filePath": "/tmp/a.pdf", "fileType": "application/pdf", "fileSize": 10}],
        )
        got = store.peek_pending(cid, owner)
        self.assertIsNotNone(got)
        self.assertEqual(got["attachments"][0]["fileName"], "a.pdf")
        self.assertEqual(got["attachments"][0]["filePath"], "/tmp/a.pdf")
        claim = store.claim_pending(cid, "sess_attach", owner)
        self.assertEqual(claim["attachments"][0]["fileName"], "a.pdf")

    def test_old_pending_without_attachments(self):
        owner = "uattach_owner2"
        cid = store.save_pending(
            session_id="sess_old", user_id=owner,
            actions=[{"tool": "course.create", "args": {}, "risk": "R2"}], plan=[],
        )
        self.assertEqual(store.peek_pending(cid, owner)["attachments"], [])


if __name__ == "__main__":
    unittest.main()
