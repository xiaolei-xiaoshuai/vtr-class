"""Phase 5 §3：Bot 域 12 端点鉴权口径 + owner 隔离（API 层自动化）。

对应 docs/bot-mode/phase5-真机验收清单.md §3 核对表。

设计要点：
- 用 FastAPI TestClient 直接打真实端点，不 mock 业务逻辑；
- 两个用户 A(uid=1001) / B(uid=2002) 各用独立 JWT（payload 里带 sub），
  `_user_key` 会解析成 `u1001` / `u2002`，从而天然隔离；
- store 用临时库（monkeypatch DB_PATH），不污染真实数据。
- 鉴权口径：无 Authorization → 401；非本人资源 → 404（不泄露存在性）。
- 真实返回字段：Bot 用 `botId`，Group 用 `groupId`；内置默认 Bot 为 `bot-teaching` / `bot-notify`。
"""

from __future__ import annotations

import base64
import json
import os
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.memory import store


def _make_token(sub: str) -> str:
    """构造一个结构合法的 JWT（不签名，服务端只解析 payload.sub）。"""
    header = base64.urlsafe_b64encode(json.dumps({"alg": "none", "typ": "JWT"}).encode()).decode().rstrip("=")
    payload = base64.urlsafe_b64encode(json.dumps({"sub": sub}).encode()).decode().rstrip("=")
    return f"{header}.{payload}.sig"


TOKEN_A = _make_token("1001")
TOKEN_B = _make_token("2002")
AUTH_A = {"Authorization": f"Bearer {TOKEN_A}"}
AUTH_B = {"Authorization": f"Bearer {TOKEN_B}"}

DEFAULT_BOT_IDS = {"bot-teaching", "bot-notify"}


@pytest.fixture()
def client(monkeypatch):
    """每个测试独立临时库 + 独立 TestClient。"""
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    os.unlink(path)
    monkeypatch.setattr(store, "DB_PATH", Path(path), raising=False)
    store.init()

    from app.main import app

    with TestClient(app) as c:
        yield c
    try:
        os.unlink(path)
    except OSError:
        pass


def _create_bot(client, name="A的Bot", auth=AUTH_A) -> str:
    r = client.post("/api/agent/bots", json={"name": name}, headers=auth)
    assert r.status_code == 200, r.text
    return r.json()["bot"]["botId"]


def _create_group(client, title="A的群", auth=AUTH_A) -> str:
    r = client.post("/api/agent/groups", json={"title": title}, headers=auth)
    assert r.status_code == 200, r.text
    return r.json()["group"]["groupId"]


# ---------------- 鉴权基线：缺 token 一律 401 ----------------

@pytest.mark.parametrize(
    "method,path,body",
    [
        ("get", "/api/agent/bots", None),
        ("post", "/api/agent/bots", {"name": "x"}),
        ("get", "/api/agent/groups", None),
        ("post", "/api/agent/groups", {"title": "x"}),
    ],
)
def test_missing_token_401(client, method, path, body):
    resp = getattr(client, method)(path, json=body) if body is not None else getattr(client, method)(path)
    assert resp.status_code == 401, resp.text


# ---------------- 1. GET /api/agent/bots 只返回本人 Bot ----------------

def test_list_bots_owner_isolated(client):
    bot_id = _create_bot(client, "A的Bot", AUTH_A)
    names_a = {b["name"] for b in client.get("/api/agent/bots", headers=AUTH_A).json()["bots"]}
    assert "A的Bot" in names_a
    bots_b = client.get("/api/agent/bots", headers=AUTH_B).json()["bots"]
    assert "A的Bot" not in {b["name"] for b in bots_b}
    assert bot_id not in {b["botId"] for b in bots_b}


# ---------------- 2. POST /api/agent/bots 归属当前 token ----------------

def test_create_bot_owned_by_caller(client):
    bot_id = _create_bot(client, "归属测试", AUTH_A)
    # A 能看到自己创建的 Bot（归属正确）
    assert bot_id in {b["botId"] for b in client.get("/api/agent/bots", headers=AUTH_A).json()["bots"]}
    # B 看不到 → 说明归属 A
    assert bot_id not in {b["botId"] for b in client.get("/api/agent/bots", headers=AUTH_B).json()["bots"]}


# ---------------- 3. PATCH 非本人 → 404 ----------------

def test_patch_bot_not_owner_404(client):
    bot_id = _create_bot(client, "A的Bot", AUTH_A)
    r = client.patch(f"/api/agent/bots/{bot_id}", json={"name": "被B改名"}, headers=AUTH_B)
    assert r.status_code == 404, r.text
    # A 自己能改
    r2 = client.patch(f"/api/agent/bots/{bot_id}", json={"name": "A改名"}, headers=AUTH_A)
    assert r2.status_code == 200, r2.text


# ---------------- 4. DELETE 非本人 → 404；默认 Bot 不可删 ----------------

def test_delete_bot_not_owner_404(client):
    bot_id = _create_bot(client, "A的Bot", AUTH_A)
    r = client.delete(f"/api/agent/bots/{bot_id}", headers=AUTH_B)
    assert r.status_code == 404, r.text


def test_delete_default_bot_rejected(client):
    bots = client.get("/api/agent/bots", headers=AUTH_A).json()["bots"]
    default_bots = [b for b in bots if b["botId"] in DEFAULT_BOT_IDS]
    assert default_bots, "应至少有一个默认 Bot"
    r = client.delete(f"/api/agent/bots/{default_bots[0]['botId']}", headers=AUTH_A)
    # 默认 Bot 不可删：端点应返回 4xx（409 或 400）
    assert r.status_code in (400, 409), r.text


# ---------------- 5. POST /bots/{id}/proactive 非本人 → 404 ----------------

def test_proactive_not_owner_404(client):
    bot_id = _create_bot(client, "A的Bot", AUTH_A)
    gid = _create_group(client, "B群", AUTH_B)
    r = client.post(
        f"/api/agent/bots/{bot_id}/proactive",
        json={"botId": bot_id, "sessionId": gid, "message": "hi"},
        headers=AUTH_B,
    )
    assert r.status_code == 404, r.text


# ---------------- 6. GET /api/agent/groups 只返回本人群 ----------------

def test_list_groups_owner_isolated(client):
    _create_group(client, "A的群", AUTH_A)
    titles_a = {g["title"] for g in client.get("/api/agent/groups", headers=AUTH_A).json()["groups"]}
    titles_b = {g["title"] for g in client.get("/api/agent/groups", headers=AUTH_B).json()["groups"]}
    assert "A的群" in titles_a
    assert "A的群" not in titles_b


# ---------------- 7. POST /api/agent/groups 归属当前 token ----------------

def test_create_group_owned_by_caller(client):
    gid = _create_group(client, "归属群", AUTH_A)
    groups_a = {g["groupId"]: g for g in client.get("/api/agent/groups", headers=AUTH_A).json()["groups"]}
    assert gid in groups_a
    assert groups_a[gid]["ownerId"] == "u1001"


# ---------------- 8. PATCH 群 非本人 → 404 ----------------

def test_patch_group_not_owner_404(client):
    gid = _create_group(client, "A的群", AUTH_A)
    r = client.patch(f"/api/agent/groups/{gid}", json={"title": "被B改"}, headers=AUTH_B)
    assert r.status_code == 404, r.text


# ---------------- 9. DELETE 群 非本人 → 404 ----------------

def test_delete_group_not_owner_404(client):
    gid = _create_group(client, "A的群", AUTH_A)
    r = client.delete(f"/api/agent/groups/{gid}", headers=AUTH_B)
    assert r.status_code == 404, r.text


# ---------------- 10. POST notify 非成员 → 404 ----------------

def test_notify_group_non_member_404(client):
    gid = _create_group(client, "A的群", AUTH_A)
    r = client.post(f"/api/agent/groups/{gid}/notify", json={"message": "hi"}, headers=AUTH_B)
    assert r.status_code == 404, r.text


# ---------------- 11. GET messages 非成员 → 404 / 空 ----------------

def test_get_messages_non_member_404(client):
    gid = _create_group(client, "A的群", AUTH_A)
    r = client.get(f"/api/agent/groups/{gid}/messages", headers=AUTH_B)
    assert r.status_code in (200, 404), r.text
    if r.status_code == 200:
        assert r.json()["messages"] == [], "非成员不应读到消息"


# ---------------- 12. GET pending 非成员 → 404 / 空 ----------------

def test_get_pending_non_member_404(client):
    gid = _create_group(client, "A的群", AUTH_A)
    r = client.get(f"/api/agent/groups/{gid}/pending", headers=AUTH_B)
    assert r.status_code in (200, 404), r.text
    if r.status_code == 200:
        assert r.json()["confirmations"] == [], "非成员不应读到待确认"
