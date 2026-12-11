"""Bot 模式 Phase 1：agent_bot 数据模型测试。

覆盖：增量迁移幂等 / CRUD 新字段 / 默认 Bot 不可删 / owner 隔离 / 老库兼容。
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
from pathlib import Path

import pytest

from app.memory import store


@pytest.fixture()
def fresh_db(monkeypatch):
    """每个测试用独立临时库，避免污染真实数据。

    store 的 ``_conn()`` 直接读模块全局 ``DB_PATH``（Path 对象），
    所以 monkeypatch 模块属性即可生效。
    """
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    os.unlink(path)
    monkeypatch.setattr(store, "DB_PATH", Path(path), raising=False)
    store.init()
    yield path
    try:
        os.unlink(path)
    except OSError:
        pass


def test_migration_columns_exist(fresh_db):
    with sqlite3.connect(fresh_db) as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(agent_bot)")}
    for col in ("agent_id", "model", "tools_allow", "tools_deny", "mention_name"):
        assert col in cols, f"缺列 {col}"


def test_migration_idempotent(fresh_db):
    """重复 init 不报错、不丢数据。"""
    bots = store.list_bots("u1")
    assert bots, "默认 Bot 应存在"
    store.init()
    store.init()
    again = store.list_bots("u1")
    assert len(again) == len(bots)


def test_default_bots_have_agent_id(fresh_db):
    bots = store.list_bots("u1")
    for b in bots:
        assert b["agentId"], f"{b['name']} 缺 agentId"
    names = {b["mentionName"] for b in bots}
    assert "教学" in names


def test_create_bot_with_new_fields(fresh_db):
    bot = store.create_bot(
        "u1", "助教A", desc="d", persona="p",
        agent_id="assignment-builder", model="glm-4",
        tools_allow=["read_file", "write_file"], tools_deny=["shell"],
        mention_name="助教",
    )
    assert bot["agentId"] == "assignment-builder"
    assert bot["model"] == "glm-4"
    assert bot["toolsAllow"] == ["read_file", "write_file"]
    assert bot["toolsDeny"] == ["shell"]
    assert bot["mentionName"] == "助教"


def test_create_bot_default_agent(fresh_db):
    bot = store.create_bot("u1", "无身份Bot")
    assert bot["agentId"] == "course-builder"
    assert bot["toolsAllow"] == []


def test_update_bot_identity(fresh_db):
    bot = store.create_bot("u1", "改我")
    updated = store.update_bot(
        bot["botId"], "u1",
        agent_id="forum-builder", mention_name="论坛",
        tools_allow=["search"],
    )
    assert updated["agentId"] == "forum-builder"
    assert updated["mentionName"] == "论坛"
    assert updated["toolsAllow"] == ["search"]


def test_update_bot_owner_isolation(fresh_db):
    bot = store.create_bot("u1", "私有")
    assert store.update_bot(bot["botId"], "u2", name="偷改") is None


def test_default_bot_cannot_delete(fresh_db):
    bots = store.list_bots("u1")
    default = bots[0]
    assert store.delete_bot(default["botId"], "u1") is False


def test_custom_bot_can_delete(fresh_db):
    bot = store.create_bot("u1", "可删")
    assert store.delete_bot(bot["botId"], "u1") is True
    assert all(b["botId"] != bot["botId"] for b in store.list_bots("u1"))


def test_list_bots_owner_isolation(fresh_db):
    store.create_bot("u1", "A的")
    store.create_bot("u2", "B的")
    a_names = {b["name"] for b in store.list_bots("u1")}
    b_names = {b["name"] for b in store.list_bots("u2")}
    assert "A的" in a_names and "B的" not in a_names
    assert "B的" in b_names and "A的" not in b_names


def test_old_db_upgrade_keeps_data(monkeypatch):
    """模拟老库（无新列）→ init 后数据不丢、新列有默认值。"""
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE agent_bot (bot_id TEXT, owner_id TEXT, name TEXT, avatar TEXT,"
            " desc TEXT, persona TEXT, active INTEGER, created_at REAL,"
            " PRIMARY KEY (owner_id, bot_id))"
        )
        conn.execute(
            "INSERT INTO agent_bot VALUES ('bot-old','u9','老Bot','老','','', 1, 1.0)"
        )
    monkeypatch.setattr(store, "DB_PATH", Path(path), raising=False)
    store.init()
    bots = store.list_bots("u9")
    old = [b for b in bots if b["botId"] == "bot-old"]
    assert old, "老数据丢失"
    assert old[0]["agentId"] == "course-builder"
    assert old[0]["mentionName"] == ""
    os.unlink(path)
