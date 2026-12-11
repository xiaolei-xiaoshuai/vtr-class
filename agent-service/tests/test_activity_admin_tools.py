"""P1-3 交接回归守卫：活动审核 / 置顶 / 讨论互动 工具契约 + 路由词表。

覆盖任务书 § 点名的功能 / 参数 / 子命令：
  1. 工具契约 activity.yaml：activity.review / activity.pin /
     activity.like_discussion / activity.delete_discussion 四工具字段完整
  2. 工具契约 admin.yaml：activity.review / activity.pin 镜像同步
  3. 路由词表 ACTIVITY_REVIEW_WORDS / ACTIVITY_PIN_WORDS 内容稳定（防回归误改）
  4. 路由层「讨论 N」→ activity.like_discussion / activity.delete_discussion
     （路由层实际实现名；「楼」字样未接入，路由词表只认「讨论」/「评论」）

注意：
  - 审核 / 置顶 在路由层走 activity.review / activity.pin 工具（kind=tool）；
  - 讨论点赞 / 讨论删除 在路由层走 activity.like_discussion / activity.delete_discussion
    （kind=action，路径参数是讨论 id，不是活动 id）；
  - 路由触发词：ACTIVITY_DISCUSSION_LIKE_WORDS 含「点赞」；
    ACTIVITY_DISCUSSION_DELETE_WORDS 含「删除讨论」「删讨论」等。
    文本里没有「讨论」或「评论」字样时提取器返回 None，走 clarify 兜底。
"""

from __future__ import annotations

import sys
from pathlib import Path

# 本文件在 agent-service/tests/ 下，`agent-service` 目录本身即 app 包所在目录，
# 取 parent.parent 即为仓库根下 agent-service/，把它加入 sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import yaml  # noqa: E402  (import after sys.path insert)

from app.routing.router import ACTIVITY_REVIEW_WORDS, ACTIVITY_PIN_WORDS  # noqa: E402


# ── 工具契约：activity.yaml ─────────────────────────────────────────────

def _load_tools(filename: str) -> list[dict]:
    path = Path(__file__).resolve().parent.parent / "app" / "tools" / filename
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return data["tools"]


def _load_activity_tools() -> list[dict]:
    return _load_tools("activity.yaml")


def _load_admin_tools() -> list[dict]:
    # activity.review / activity.pin 是 ADMIN 工具，放 admin.yaml（admin-builder 专属）
    return _load_tools("admin.yaml")


class TestActivityToolContract:
    """activity.yaml 中 P1-3 新增 4 工具字段完整性。"""

    def test_activity_review_tool_fields(self):
        tools = _load_admin_tools()
        t = next(t for t in tools if t["name"] == "activity.review")
        assert t["method"] == "PUT"
        assert t["path"] == "/api/teaching-activities/{id}/review"
        assert "action" in t["body"]
        assert "id" in t["required"]
        assert "action" in t["required"]

    def test_activity_pin_tool_fields(self):
        tools = _load_admin_tools()
        t = next(t for t in tools if t["name"] == "activity.pin")
        assert t["method"] == "PUT"
        # 后端真实签名：pinned 是 query 参数，不是 body
        assert t["path"] == "/api/teaching-activities/{id}/pinned"
        assert "pinned" in t["query"]
        assert "id" in t["required"]
        assert "pinned" in t["required"]

    def test_like_discussion_tool_fields(self):
        """activity.like_discussion（路由层实际实现名）。"""
        tools = _load_activity_tools()
        t = next(t for t in tools if t["name"] == "activity.like_discussion")
        assert t["method"] == "POST"
        # 后端 TeachingActivityController：/discussions/{id}/like，路径参数只有讨论 id
        assert t["path"] == "/api/teaching-activities/discussions/{id}/like"
        assert "id" in t["required"]

    def test_delete_discussion_tool_fields(self):
        """activity.delete_discussion（路由层实际实现名）。"""
        tools = _load_activity_tools()
        t = next(t for t in tools if t["name"] == "activity.delete_discussion")
        assert t["method"] == "DELETE"
        # 后端 TeachingActivityController：/discussions/{id}，路径参数只有讨论 id
        assert t["path"] == "/api/teaching-activities/discussions/{id}"
        assert "id" in t["required"]


# ── 工具契约：admin.yaml 镜像 ────────────────────────────────────────────

def _load_admin_tools() -> list[dict]:
    path = Path(__file__).resolve().parent.parent / "app" / "tools" / "admin.yaml"
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return data["tools"]


class TestAdminToolContract:
    """admin.yaml 中 P1-3 镜像同步 2 工具字段完整性。"""

    def test_admin_activity_review_tool(self):
        tools = _load_admin_tools()
        t = next(t for t in tools if t["name"] == "activity.review")
        assert t["method"] == "PUT"
        assert "action" in t["required"]

    def test_admin_activity_pin_tool(self):
        tools = _load_admin_tools()
        t = next(t for t in tools if t["name"] == "activity.pin")
        assert t["method"] == "PUT"
        assert "pinned" in t["required"]


# ── 路由词表完整性（防回归误改）─────────────────────────────────────────

class TestActivityWordTables:
    """ACTIVITY_REVIEW_WORDS / ACTIVITY_PIN_WORDS 词表内容稳定。"""

    def test_review_words(self):
        assert "审核" in ACTIVITY_REVIEW_WORDS
        assert "通过审核" in ACTIVITY_REVIEW_WORDS
        assert "驳回" in ACTIVITY_REVIEW_WORDS

    def test_pin_words(self):
        assert "置顶" in ACTIVITY_PIN_WORDS
        assert "取消置顶" in ACTIVITY_PIN_WORDS


# ── 路由层：讨论互动（P1-3 已接入）─────────────────────────────────────
# 路由触发词是「讨论」/「评论」/「楼」/「层」/「条」字样 + 编号；
# 论坛语境下「楼/层/条」也是讨论/评论的代称，必须命中 extract_activity_discussion_action_request。

class TestActivityDiscussionRouting:
    """活动讨论路由：列表走 clarify，点赞/删除走 action（P1-3 已接入）。"""

    def test_discussion_list_clarify(self):
        """「看看活动《X》的讨论」→ clarify（缺讨论编号）。"""
        from app.routing.router import route
        r = route("看看活动《X》的讨论", role="ADMIN")
        assert r["kind"] == "clarify"

    def test_discussion_like_action(self):
        """「给活动 12 的讨论 5 点赞」命中 action（activity.like_discussion）。"""
        from app.routing.router import route
        r = route("给活动 12 的讨论 5 点赞", role="ADMIN")
        assert r["kind"] == "action"
        assert r.get("tool") == "activity.like_discussion"

    def test_discussion_delete_action(self):
        """「删掉活动 12 的讨论 3」命中 action（activity.delete_discussion）。"""
        from app.routing.router import route
        r = route("删掉活动 12 的讨论 3", role="ADMIN")
        assert r["kind"] == "action"
        assert r.get("tool") == "activity.delete_discussion"

    def test_discussion_like_floor_action(self):
        """「给活动 12 的第 2 楼点赞」命中 action（activity.like_discussion）。"""
        from app.routing.router import route
        r = route("给活动 12 的第 2 楼点赞", role="ADMIN")
        assert r["kind"] == "action"
        assert r.get("tool") == "activity.like_discussion"

    def test_discussion_like_layer_action(self):
        """「活动 12 的第 5 层点个赞」命中 action（activity.like_discussion）。"""
        from app.routing.router import route
        r = route("活动 12 的第 5 层点个赞", role="ADMIN")
        assert r["kind"] == "action"
        assert r.get("tool") == "activity.like_discussion"

    def test_discussion_like_strip_action(self):
        """「活动 12 的第 8 条点赞」命中 action（activity.like_discussion）。"""
        from app.routing.router import route
        r = route("活动 12 的第 8 条点赞", role="ADMIN")
        assert r["kind"] == "action"
        assert r.get("tool") == "activity.like_discussion"

    def test_discussion_delete_floor_action(self):
        """「活动 2 的三楼给它删了」命中 action（activity.delete_discussion）。"""
        from app.routing.router import route
        r = route("活动 2 的第 3 楼给它删了", role="ADMIN")
        assert r["kind"] == "action"
        assert r.get("tool") == "activity.delete_discussion"

    def test_discussion_delete_strip_action(self):
        """「活动《X》第 5 条差评撤回」命中 action（activity.delete_discussion）。"""
        from app.routing.router import route
        r = route("活动《X》第 5 条差评撤回", role="ADMIN")
        assert r["kind"] == "action"
        assert r.get("tool") == "activity.delete_discussion"

    def test_discussion_like_no_id_clarify(self):
        """「给活动 2 里那个说课程无聊的点个赞」缺编号 → clarify。"""
        from app.routing.router import route
        r = route("给活动 2 里那个说课程无聊的点个赞", role="ADMIN")
        assert r["kind"] == "clarify"
