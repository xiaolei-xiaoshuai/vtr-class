"""本机 SQLite 存储：待确认动作 + 运行记录。

不存业务数据（业务数据都在 VTR），只存"agent 自己需要记住的东西"。
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import uuid
from typing import Any

from app.config import CONFIRM_TTL_SECONDS, DB_PATH

_lock = threading.Lock()


def _conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init() -> None:
    with _lock, _conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS pending_action (
              confirm_id TEXT PRIMARY KEY,
              session_id TEXT NOT NULL,
              user_id  TEXT NOT NULL,
              tool     TEXT NOT NULL,
              args_json TEXT NOT NULL,
              risk     TEXT NOT NULL,
              plan_json TEXT NOT NULL,
              status   TEXT NOT NULL,
              created_at REAL NOT NULL,
              actions_json TEXT,
              run_id TEXT
            );
            CREATE TABLE IF NOT EXISTS session_context (
              session_id TEXT PRIMARY KEY,
              course_name TEXT NOT NULL,
              updated_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS model_usage (
              usage_id  TEXT PRIMARY KEY,
              run_id    TEXT NOT NULL,
              session_id TEXT NOT NULL,
              user_id   TEXT NOT NULL,
              provider  TEXT,
              model     TEXT,
              prompt_tokens     INTEGER NOT NULL,
              completion_tokens INTEGER NOT NULL,
              total_tokens      INTEGER NOT NULL,
              method    TEXT,
              created_at REAL NOT NULL
            );
            CREATE UNIQUE INDEX IF NOT EXISTS ux_model_usage_run ON model_usage(run_id);
            CREATE TABLE IF NOT EXISTS run_progress (
              run_id     TEXT PRIMARY KEY,
              session_id TEXT NOT NULL,
              user_id    TEXT NOT NULL,
              step_index INTEGER NOT NULL,
              total      INTEGER NOT NULL,
              status     TEXT NOT NULL,
              actions_json TEXT NOT NULL,
              results_json TEXT NOT NULL,
              updated_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_run_progress_status ON run_progress(status, updated_at);
            CREATE TABLE IF NOT EXISTS user_memory (
              user_id    TEXT NOT NULL,
              mem_key    TEXT NOT NULL,
              value      TEXT NOT NULL,
              updated_at REAL NOT NULL,
              PRIMARY KEY (user_id, mem_key)
            );
            CREATE TABLE IF NOT EXISTS agent_run (
              run_id     TEXT PRIMARY KEY,
              session_id TEXT NOT NULL,
              user_id    TEXT NOT NULL,
              message    TEXT,
              status     TEXT NOT NULL,
              created_at REAL NOT NULL,
              finished_at REAL
            );
            """
        )
        # 老库平滑升级：A3 之后才有"一次确认多个动作"的列
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(pending_action)")}
        if "actions_json" not in cols:
            conn.execute("ALTER TABLE pending_action ADD COLUMN actions_json TEXT")
        if "run_id" not in cols:
            conn.execute("ALTER TABLE pending_action ADD COLUMN run_id TEXT")
        # P2：tool_call 级审计 + R3 两次确认
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS tool_call (
              call_id      TEXT PRIMARY KEY,
              run_id       TEXT NOT NULL,
              session_id   TEXT NOT NULL,
              user_id      TEXT NOT NULL,
              tool         TEXT NOT NULL,
              agent_id     TEXT,
              risk         TEXT,
              args_json    TEXT,
              result_json  TEXT,
              ok           INTEGER NOT NULL,
              confirmed_by TEXT,
              confirmed_at REAL,
              message      TEXT,
              created_at   REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_tool_call_run ON tool_call(run_id);
            """
        )
        # A4：教师使用报告（按人按周期落库，供定时任务与前端查看）
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS teacher_report (
              report_id   TEXT PRIMARY KEY,
              user_id     TEXT NOT NULL,
              period_days INTEGER NOT NULL,
              content     TEXT NOT NULL,
              created_at  REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_teacher_report_user ON teacher_report(user_id, created_at);
            """
        )
        # P7：子 Agent 任务记录（DAG / 扇出 / 写操作统一记账）
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS sub_agent_task (
              task_id     TEXT PRIMARY KEY,
              run_id      TEXT NOT NULL,
              session_id  TEXT NOT NULL,
              agent_id    TEXT NOT NULL,
              tool        TEXT,
              goal        TEXT,
              status      TEXT NOT NULL,
              risk        TEXT,
              prompt_tokens     INTEGER NOT NULL DEFAULT 0,
              completion_tokens INTEGER NOT NULL DEFAULT 0,
              total_tokens      INTEGER NOT NULL DEFAULT 0,
              method      TEXT,
              ms          INTEGER NOT NULL DEFAULT 0,
              error       TEXT,
              created_at  REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_sub_agent_task_run ON sub_agent_task(run_id, created_at);
            CREATE TABLE IF NOT EXISTS agent_message (
              message_id  TEXT PRIMARY KEY,
              session_id  TEXT NOT NULL,
              user_id     TEXT NOT NULL,
              role        TEXT NOT NULL,
              content     TEXT NOT NULL,
              run_id      TEXT,
              created_at  REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_agent_message_session ON agent_message(session_id, created_at);
            CREATE TABLE IF NOT EXISTS agent_thread (
              thread_id   TEXT PRIMARY KEY,
              session_id  TEXT NOT NULL,
              owner_id    TEXT NOT NULL,
              bot_id      TEXT NOT NULL DEFAULT '',
              title       TEXT NOT NULL DEFAULT '',
              status      TEXT NOT NULL DEFAULT 'active',
              pinned      INTEGER NOT NULL DEFAULT 0,
              created_at  REAL NOT NULL,
              updated_at  REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_agent_thread_session ON agent_thread(session_id, updated_at);
            CREATE TABLE IF NOT EXISTS agent_unread (
              session_id  TEXT NOT NULL,
              user_id     TEXT NOT NULL,
              last_read_at REAL NOT NULL,
              count       INTEGER NOT NULL DEFAULT 0,
              PRIMARY KEY (session_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS agent_group (
              group_id   TEXT PRIMARY KEY,
              owner_id   TEXT NOT NULL,
              title      TEXT NOT NULL,
              kind       TEXT NOT NULL DEFAULT 'direct',
              members_json TEXT NOT NULL,
              created_at REAL NOT NULL,
              updated_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_agent_group_owner ON agent_group(owner_id, updated_at);
            CREATE TABLE IF NOT EXISTS agent_bot (
              bot_id      TEXT NOT NULL,
              owner_id    TEXT NOT NULL,
              name        TEXT NOT NULL,
              avatar      TEXT NOT NULL DEFAULT '',
              desc        TEXT NOT NULL DEFAULT '',
              persona     TEXT NOT NULL DEFAULT '',
              active      INTEGER NOT NULL DEFAULT 1,
              created_at  REAL NOT NULL,
              PRIMARY KEY (owner_id, bot_id)
            );
            CREATE INDEX IF NOT EXISTS idx_agent_bot_owner ON agent_bot(owner_id, active);
            -- 外循环（Outer Loop）：跨回合、逐项迭代的工作流任务
            CREATE TABLE IF NOT EXISTS outer_task (
              task_id       TEXT PRIMARY KEY,
              owner_id      TEXT NOT NULL,
              session_id    TEXT NOT NULL DEFAULT '',
              kind          TEXT NOT NULL DEFAULT 'EXAM_PAPER',
              course_id     TEXT NOT NULL DEFAULT '',
              title         TEXT NOT NULL,
              status        TEXT NOT NULL DEFAULT 'active',
              current_index INTEGER NOT NULL DEFAULT 0,
              created_at    REAL NOT NULL,
              updated_at    REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_outer_task_owner ON outer_task(owner_id, status, updated_at);
            CREATE TABLE IF NOT EXISTS outer_item (
              item_id   TEXT PRIMARY KEY,
              task_id   TEXT NOT NULL,
              seq       INTEGER NOT NULL,
              label     TEXT NOT NULL,
              status    TEXT NOT NULL DEFAULT 'pending',
              candidates TEXT NOT NULL DEFAULT '[]',
              picked    TEXT NOT NULL DEFAULT '',
              note      TEXT NOT NULL DEFAULT '',
              rounds    INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_outer_item_task ON outer_item(task_id, seq);
            CREATE TABLE IF NOT EXISTS outer_round (
              round_id  TEXT PRIMARY KEY,
              item_id   TEXT NOT NULL,
              round_no  INTEGER NOT NULL,
              actor     TEXT NOT NULL,
              action    TEXT NOT NULL,
              payload   TEXT NOT NULL DEFAULT '',
              created_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_outer_round_item ON outer_round(item_id, round_no);
            CREATE TABLE IF NOT EXISTS agent_friend (
              friend_id   TEXT PRIMARY KEY,
              user_id     TEXT NOT NULL,
              peer_id     TEXT NOT NULL,
              peer_name   TEXT NOT NULL,
              peer_role   TEXT NOT NULL DEFAULT '',
              peer_avatar TEXT NOT NULL DEFAULT '',
              status      TEXT NOT NULL DEFAULT 'pending_in',
              group_id    TEXT NOT NULL DEFAULT '',
              created_at  REAL NOT NULL,
              updated_at  REAL NOT NULL
            );
            CREATE UNIQUE INDEX IF NOT EXISTS ux_agent_friend_pair ON agent_friend(user_id, peer_id);
            CREATE INDEX IF NOT EXISTS idx_agent_friend_user ON agent_friend(user_id, status);
            CREATE TABLE IF NOT EXISTS agent_auto_speak (
              group_id         TEXT PRIMARY KEY,
              owner_id         TEXT NOT NULL,
              bot_id           TEXT NOT NULL,
              interval_seconds INTEGER NOT NULL DEFAULT 600,
              enabled          INTEGER NOT NULL DEFAULT 0,
              last_at          REAL NOT NULL DEFAULT 0,
              cursor           INTEGER NOT NULL DEFAULT 0,
              updated_at       REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_agent_auto_speak_due ON agent_auto_speak(enabled, last_at);
            """
        )
        # 老库迁移：agent_bot 早期是 bot_id 单主键，导致不同 owner 抢同一个 bot-teaching。
        # 改成 (owner_id, bot_id) 复合主键，每个账号都能有自己的默认机器人。
        bot_pk = {r["name"]: r["pk"] for r in conn.execute("PRAGMA table_info(agent_bot)")}
        if bot_pk.get("owner_id") != 2:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS agent_bot_new (
                  bot_id      TEXT NOT NULL,
                  owner_id    TEXT NOT NULL,
                  name        TEXT NOT NULL,
                  avatar      TEXT NOT NULL DEFAULT '',
                  desc        TEXT NOT NULL DEFAULT '',
                  persona     TEXT NOT NULL DEFAULT '',
                  active      INTEGER NOT NULL DEFAULT 1,
                  created_at  REAL NOT NULL,
                  PRIMARY KEY (owner_id, bot_id)
                );
                INSERT OR IGNORE INTO agent_bot_new(bot_id, owner_id, name, avatar, desc, persona, active, created_at)
                  SELECT bot_id, owner_id, name, avatar, desc, persona, active, created_at FROM agent_bot;
                DROP TABLE agent_bot;
                ALTER TABLE agent_bot_new RENAME TO agent_bot;
                CREATE INDEX IF NOT EXISTS idx_agent_bot_owner ON agent_bot(owner_id, active);
                """
            )
        # Bot 模式改造 Phase 1：agent_bot 增列（身份绑定 / 工具白名单 / @提及名）。
        # 必须放在上面的历史迁移（DROP TABLE 重建）之后，否则新列会被重建吞掉。
        # 只 ADD COLUMN，不重建表；老数据 agent_id 默认 course-builder。
        bot_cols = {row["name"] for row in conn.execute("PRAGMA table_info(agent_bot)")}
        for col, ddl in (
            ("agent_id", "TEXT NOT NULL DEFAULT 'course-builder'"),
            ("model", "TEXT NOT NULL DEFAULT ''"),
            ("tools_allow", "TEXT NOT NULL DEFAULT ''"),
            ("tools_deny", "TEXT NOT NULL DEFAULT ''"),
            ("mention_name", "TEXT NOT NULL DEFAULT ''"),
            # OpenMausBot 对齐：富身份字段
            ("soul", "TEXT NOT NULL DEFAULT ''"),
            ("color", "TEXT NOT NULL DEFAULT 'brand'"),
            ("activity", "TEXT NOT NULL DEFAULT 'idle'"),
            ("pinned", "INTEGER NOT NULL DEFAULT 0"),
            ("peers", "TEXT NOT NULL DEFAULT ''"),
            ("memory_enabled", "INTEGER NOT NULL DEFAULT 0"),
            ("main_thread_id", "TEXT NOT NULL DEFAULT ''"),
        ):
            if col not in bot_cols:
                conn.execute(f"ALTER TABLE agent_bot ADD COLUMN {col} {ddl}")
        msg_cols = {row["name"] for row in conn.execute("PRAGMA table_info(agent_message)")}
        for col in ("sender_id", "sender_name", "sender_type", "mention_ids"):
            if col not in msg_cols:
                conn.execute(f"ALTER TABLE agent_message ADD COLUMN {col} TEXT")
        if "thread_id" not in msg_cols:
            conn.execute("ALTER TABLE agent_message ADD COLUMN thread_id TEXT NOT NULL DEFAULT ''")
        group_cols = {row["name"] for row in conn.execute("PRAGMA table_info(agent_group)")}
        if "pinned" not in group_cols:
            conn.execute("ALTER TABLE agent_group ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0")
        # 外循环 v2：模式 / 策略 / 版本 / 生成结果 / 反馈快照
        task_cols = {row["name"] for row in conn.execute("PRAGMA table_info(outer_task)")}
        if "mode" not in task_cols:
            conn.execute("ALTER TABLE outer_task ADD COLUMN mode TEXT NOT NULL DEFAULT 'STEP'")
        if "strategy" not in task_cols:
            conn.execute("ALTER TABLE outer_task ADD COLUMN strategy TEXT NOT NULL DEFAULT ''")
        if "current_version" not in task_cols:
            conn.execute("ALTER TABLE outer_task ADD COLUMN current_version INTEGER NOT NULL DEFAULT 0")
        item_cols = {row["name"] for row in conn.execute("PRAGMA table_info(outer_item)")}
        if "version" not in item_cols:
            conn.execute("ALTER TABLE outer_item ADD COLUMN version INTEGER NOT NULL DEFAULT 0")
        if "generated" not in item_cols:
            conn.execute("ALTER TABLE outer_item ADD COLUMN generated TEXT NOT NULL DEFAULT ''")
        if "review_snapshot" not in item_cols:
            conn.execute("ALTER TABLE outer_item ADD COLUMN review_snapshot TEXT NOT NULL DEFAULT ''")
        if "feedback_count" not in item_cols:
            conn.execute("ALTER TABLE outer_item ADD COLUMN feedback_count INTEGER NOT NULL DEFAULT 0")
        # W2：自动校验结果（JSON 文本，只给提示）
        if "validation" not in item_cols:
            conn.execute("ALTER TABLE outer_item ADD COLUMN validation TEXT NOT NULL DEFAULT ''")
        # 真正的外循环（True Outer Loop）：半自动引擎字段（ALTER 兼容老库）
        task_cols2 = {row["name"] for row in conn.execute("PRAGMA table_info(outer_task)")}
        for col, ddl in (
            ("max_rounds", "INTEGER NOT NULL DEFAULT 5"),
            ("exit_reason", "TEXT NOT NULL DEFAULT ''"),
            ("auto_tick", "INTEGER NOT NULL DEFAULT 0"),
            ("current_stage", "INTEGER NOT NULL DEFAULT 1"),
            # 内循环中断：模型做到一半问人（方案/权限），及人回答后的回复
            ("pending_question", "TEXT NOT NULL DEFAULT ''"),
            ("latest_user_reply", "TEXT NOT NULL DEFAULT ''"),
            # 引擎是否正在跑（异常也要熄灯，前端靠它显示「正在工作」而不是退回开始页）
            ("engine_running", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if col not in task_cols2:
                conn.execute(f"ALTER TABLE outer_task ADD COLUMN {col} {ddl}")
        item_cols2 = {row["name"] for row in conn.execute("PRAGMA table_info(outer_item)")}
        for col, ddl in (
            ("stage", "INTEGER NOT NULL DEFAULT 1"),
            ("acceptance", "TEXT NOT NULL DEFAULT '[]'"),
            ("done", "INTEGER NOT NULL DEFAULT 0"),
            ("round_no", "INTEGER NOT NULL DEFAULT 0"),
            ("instruction", "TEXT NOT NULL DEFAULT ''"),
        ):
            if col not in item_cols2:
                conn.execute(f"ALTER TABLE outer_item ADD COLUMN {col} {ddl}")
        conn.execute("DROP INDEX IF EXISTS idx_model_usage_run")
        if "confirm_stage" not in cols:
            conn.execute("ALTER TABLE pending_action ADD COLUMN confirm_stage TEXT")
        # Phase 5：确认卡记录发起 Bot，前端显示归属
        if "sender_bot_id" not in cols:
            conn.execute("ALTER TABLE pending_action ADD COLUMN sender_bot_id TEXT")
        if "sender_bot_name" not in cols:
            conn.execute("ALTER TABLE pending_action ADD COLUMN sender_bot_name TEXT")
        if "attachments_json" not in cols:
            conn.execute("ALTER TABLE pending_action ADD COLUMN attachments_json TEXT")
        if "bot_model" not in cols:
            conn.execute("ALTER TABLE pending_action ADD COLUMN bot_model TEXT NOT NULL DEFAULT ''")


def start_run(session_id: str, user_id: str, message: str) -> str:
    run_id = "run_" + uuid.uuid4().hex[:16]
    with _lock, _conn() as conn:
        conn.execute(
            "INSERT INTO agent_run(run_id, session_id, user_id, message, status, created_at) VALUES (?,?,?,?,?,?)",
            (run_id, session_id, user_id, message[:2000], "RUNNING", time.time()),
        )
    return run_id


def finish_run(run_id: str, status: str) -> None:
    with _lock, _conn() as conn:
        conn.execute(
            "UPDATE agent_run SET status=?, finished_at=? WHERE run_id=?",
            (status, time.time(), run_id),
        )


def save_pending(
    session_id: str,
    user_id: str,
    actions: list[dict[str, Any]],
    plan: list[dict],
    run_id: str = "",
    bot_id: str = "",
    bot_name: str = "",
    attachments: list[dict[str, Any]] | None = None,
    bot_model: str = "",
) -> str:
    """一张确认卡可以挂多个写动作（按顺序执行，后一个能用到前一个的结果）。

    bot_id / bot_name：Phase 5 记下这张卡是哪个 Bot 发起的，前端确认卡据此显示归属。
    bot_model：确认轮要沿用发起轮的 per-Bot 模型。
    """
    confirm_id = "cfm_" + uuid.uuid4().hex[:16]
    first = actions[0]
    risk_rank = {"R0": 0, "R1": 1, "R2": 2, "R3": 3}
    risk = max((a.get("risk", "R2") for a in actions), key=lambda r: risk_rank.get(r, 2))
    with _lock, _conn() as conn:
        conn.execute(
            "INSERT INTO pending_action(confirm_id, session_id, user_id, tool, args_json, risk, plan_json,"
            " status, created_at, actions_json, confirm_stage, run_id, sender_bot_id, sender_bot_name,"
            " attachments_json, bot_model)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                confirm_id,
                session_id,
                user_id,
                first["tool"],
                json.dumps(first.get("args") or {}, ensure_ascii=False),
                risk,
                json.dumps(plan, ensure_ascii=False),
                "PENDING",
                time.time(),
                json.dumps(actions, ensure_ascii=False),
                "FIRST" if risk == "R3" else None,
                run_id,
                bot_id,
                bot_name,
                json.dumps(attachments or [], ensure_ascii=False),
                str(bot_model or "")[:100],
            ),
        )
    return confirm_id


def list_pending(session_id: str, user_id: str) -> list[dict[str, Any]]:
    """列出某会话仍然待确认的动作（重进聊天页时把确认卡还原出来）。"""
    now = time.time()
    with _lock, _conn() as conn:
        rows = conn.execute(
            """
            SELECT confirm_id, plan_json, risk, created_at, confirm_stage,
                   sender_bot_id, sender_bot_name
            FROM pending_action
            WHERE session_id = ? AND user_id = ? AND status = 'PENDING'
            ORDER BY created_at ASC
            """,
            (session_id, user_id),
        ).fetchall()
        actions_by_confirm: dict[str, list[dict[str, Any]]] = {}
        if rows:
            ids = [row["confirm_id"] for row in rows]
            placeholders = ",".join("?" for _ in ids)
            act_rows = conn.execute(
                f"SELECT confirm_id, tool, args_json, risk FROM pending_action WHERE confirm_id IN ({placeholders})",
                ids,
            ).fetchall()
            for act in act_rows:
                try:
                    args = json.loads(act["args_json"])
                except (TypeError, json.JSONDecodeError):
                    args = {}
                actions_by_confirm.setdefault(act["confirm_id"], []).append(
                    {"tool": act["tool"], "args": args, "risk": act["risk"]}
                )
    cards = []
    for row in rows:
        actions = actions_by_confirm.get(row["confirm_id"]) or []
        if not actions:
            continue
        cards.append(
            {
                "confirmId": row["confirm_id"],
                "actions": actions,
                "count": len(actions),
                "risk": row["risk"],
                "stage": row["confirm_stage"],
                "createdAt": row["created_at"],
                "expired": bool(now - row["created_at"] > CONFIRM_TTL_SECONDS * 2),
                "botId": row["sender_bot_id"] or "",
                "botName": row["sender_bot_name"] or "",
            }
        )
    return cards


def claim_pending(
    confirm_id: str,
    session_id: str,
    user_id: str,
    confirm_name: str | None = None,
    stage: str | None = None,
) -> dict[str, Any] | None:
    """原子领取：只有第一个调用者能拿到 PENDING 且未过期的动作。

    R3 分两次：
      stage=None / "ANY"   → 第一次确认（把 confirm_stage 从 FIRST 推到 SECOND）
      stage="SECOND"       → 第二次确认，必须带 confirm_name 且与目标名一致
    """
    now = time.time()
    with _lock, _conn() as conn:
        row = conn.execute(
            "SELECT * FROM pending_action WHERE confirm_id=?",
            (confirm_id,),
        ).fetchone()
        if row is None:
            return None
        if row["session_id"] != session_id or row["user_id"] != user_id:
            return None
        if row["status"] != "PENDING" or now - row["created_at"] > CONFIRM_TTL_SECONDS:
            return None
        current_stage = row["confirm_stage"] if "confirm_stage" in row.keys() else None
        if row["risk"] == "R3":
            if stage is None or stage == "FIRST":
                # 第一次：推到 SECOND，不 TAKE，让用户输入名称
                conn.execute(
                    "UPDATE pending_action SET confirm_stage='SECOND' WHERE confirm_id=? AND status='PENDING'",
                    (confirm_id,),
                )
                current_stage = "SECOND"
                stage_to_use = "FIRST"
            elif stage == "SECOND":
                if not confirm_name:
                    return None
                conn.execute("UPDATE pending_action SET status='TAKEN' WHERE confirm_id=?", (confirm_id,))
                stage_to_use = "SECOND"
            else:
                return None
        else:
            conn.execute("UPDATE pending_action SET status='TAKEN' WHERE confirm_id=?", (confirm_id,))
            stage_to_use = None
    actions = None
    if "actions_json" in row.keys() and row["actions_json"]:
        try:
            actions = json.loads(row["actions_json"])
        except json.JSONDecodeError:
            actions = None
    if not actions:  # 老数据只有单个 tool/args
        actions = [{"tool": row["tool"], "args": json.loads(row["args_json"]), "risk": row["risk"]}]
    return {
        "confirm_id": confirm_id,
        "tool": row["tool"],
        "args": json.loads(row["args_json"]),
        "risk": row["risk"],
        "plan": json.loads(row["plan_json"]),
        "actions": actions,
        "stage": stage_to_use,
        "confirm_name": confirm_name,
        "run_id": row["run_id"] if "run_id" in row.keys() and row["run_id"] else "",
        "attachments": json.loads(row["attachments_json"])
        if "attachments_json" in row.keys() and row["attachments_json"] else [],
        "bot_model": row["bot_model"] if "bot_model" in row.keys() else "",
    }


def record_tool_call(
    call_id: str,
    run_id: str,
    session_id: str,
    user_id: str,
    tool: str,
    agent_id: str | None,
    risk: str | None,
    args: Any,
    result: Any,
    ok: bool,
    confirmed_by: str | None = None,
    confirmed_at: float | None = None,
    message: str | None = None,
) -> None:
    import json as _json
    with _lock, _conn() as conn:
        conn.execute(
            "INSERT INTO tool_call(call_id, run_id, session_id, user_id, tool, agent_id, risk,"
            " args_json, result_json, ok, confirmed_by, confirmed_at, message, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                call_id,
                run_id,
                session_id,
                user_id,
                tool,
                agent_id,
                risk,
                _json.dumps(args or {}, ensure_ascii=False),
                _json.dumps(result if result is not None else {}, ensure_ascii=False),
                1 if ok else 0,
                confirmed_by,
                confirmed_at,
                message,
                time.time(),
            ),
        )


def audit_by_run(run_id: str) -> list[dict[str, Any]]:
    with _lock, _conn() as conn:
        rows = conn.execute(
            "SELECT call_id, run_id, tool, agent_id, risk, args_json, result_json, ok,"
            " confirmed_by, confirmed_at, message, created_at FROM tool_call WHERE run_id=? ORDER BY created_at",
            (run_id,),
        ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        d: dict[str, Any] = dict(row)
        for key in ("args_json", "result_json"):
            short = key[: -len("_json")]
            try:
                d[short] = json.loads(d[key]) if d[key] else {}
            except json.JSONDecodeError:
                d[short] = None
        out.append(d)
    return out


def peek_pending(confirm_id: str, user_id: str) -> dict[str, Any] | None:
    """只读查看 pending，不推进状态。用于 dry-run 影响面预览。"""
    with _lock, _conn() as conn:
        row = conn.execute(
            "SELECT * FROM pending_action WHERE confirm_id=?",
            (confirm_id,),
        ).fetchone()
    if row is None:
        return None
    if row["user_id"] != user_id:
        return None
    if row["status"] not in ("PENDING",):
        return None
    actions = None
    if "actions_json" in row.keys() and row["actions_json"]:
        try:
            actions = json.loads(row["actions_json"])
        except json.JSONDecodeError:
            actions = None
    if not actions:
        actions = [{"tool": row["tool"], "args": json.loads(row["args_json"]), "risk": row["risk"]}]
    return {
        "confirm_id": confirm_id,
        "actions": actions,
        "risk": row["risk"],
        # 确认轮要沿用原 run（任务记录 / 用量归属），否则前端拿到的 runId 查不到子任务
        "run_id": row["run_id"] if "run_id" in row.keys() else "",
        "stage": row["confirm_stage"] if "confirm_stage" in row.keys() else None,
        "attachments": json.loads(row["attachments_json"])
        if "attachments_json" in row.keys() and row["attachments_json"] else [],
        "bot_model": row["bot_model"] if "bot_model" in row.keys() else "",
    }


def record_usage(
    run_id: str,
    session_id: str,
    user_id: str,
    *,
    provider: str,
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    total_tokens: int,
    method: str,
) -> None:
    with _lock, _conn() as conn:
        conn.execute(
            "INSERT INTO model_usage(usage_id, run_id, session_id, user_id, provider, model,"
            " prompt_tokens, completion_tokens, total_tokens, method, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(run_id) DO UPDATE SET"
            " prompt_tokens=excluded.prompt_tokens, completion_tokens=excluded.completion_tokens,"
            " total_tokens=excluded.total_tokens, method=excluded.method, created_at=excluded.created_at",
            (
                "usage_" + uuid.uuid4().hex[:16],
                run_id,
                session_id,
                user_id,
                provider,
                model,
                int(prompt_tokens),
                int(completion_tokens),
                int(total_tokens),
                method,
                time.time(),
            ),
        )


def usage_for_run(run_id: str) -> dict[str, Any] | None:
    with _lock, _conn() as conn:
        row = conn.execute(
            "SELECT * FROM model_usage WHERE run_id=? ORDER BY created_at DESC LIMIT 1", (run_id,)
        ).fetchone()
    if not row:
        return None
    return {
        "runId": row["run_id"],
        "provider": row["provider"],
        "model": row["model"],
        "promptTokens": row["prompt_tokens"],
        "completionTokens": row["completion_tokens"],
        "totalTokens": row["total_tokens"],
        "method": row["method"],
        "estimated": str(row["method"] or "").startswith("estimate"),
    }


def usage_summary(days: int = 7) -> dict[str, Any]:
    """token 级用量统计。method 如实标注是估算还是供应商返回。"""
    since = time.time() - max(days, 1) * 86400
    with _lock, _conn() as conn:
        rows = conn.execute(
            "SELECT prompt_tokens, completion_tokens, total_tokens, method, provider, run_id"
            " FROM model_usage WHERE created_at >= ?",
            (since,),
        ).fetchall()
        top = conn.execute(
            "SELECT run_id, total_tokens FROM model_usage WHERE created_at >= ?"
            " ORDER BY total_tokens DESC LIMIT 5",
            (since,),
        ).fetchall()
    prompt = sum(row["prompt_tokens"] for row in rows)
    completion = sum(row["completion_tokens"] for row in rows)
    total = sum(row["total_tokens"] for row in rows)
    methods = sorted({row["method"] for row in rows if row["method"]})
    providers = sorted({row["provider"] for row in rows if row["provider"]})
    return {
        "runs": len(rows),
        "promptTokens": prompt,
        "completionTokens": completion,
        "totalTokens": total,
        "avgTokens": round(total / len(rows), 1) if rows else 0,
        "method": ",".join(methods) or "none",
        "providers": providers,
        "estimated": all(method.startswith("estimate") for method in methods) if methods else True,
        "topRuns": [{"runId": row["run_id"], "tokens": row["total_tokens"]} for row in top],
        "note": "按字符估算（中文 1 字≈1 token），不是供应商计费",
    }


def record_sub_agent_task(
    *,
    task_id: str,
    run_id: str,
    session_id: str,
    agent_id: str,
    tool: str,
    goal: str,
    status: str,
    risk: str,
    prompt_tokens: int,
    completion_tokens: int,
    total_tokens: int,
    method: str,
    ms: int,
    error: str = "",
) -> None:
    """P7：一条子 Agent 任务。task_id 唯一，重试/超时占位用 upsert。

    TIMEOUT 记录不会被后到的完成结果覆盖：超时是真的发生过，不能事后假装没发生。
    """
    with _lock, _conn() as conn:
        conn.execute(
            "INSERT INTO sub_agent_task(task_id, run_id, session_id, agent_id, tool, goal, status,"
            " risk, prompt_tokens, completion_tokens, total_tokens, method, ms, error, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(task_id) DO UPDATE SET"
            " status=excluded.status, prompt_tokens=excluded.prompt_tokens,"
            " completion_tokens=excluded.completion_tokens, total_tokens=excluded.total_tokens,"
            " method=excluded.method, ms=excluded.ms, error=excluded.error, created_at=excluded.created_at"
            " WHERE sub_agent_task.status != 'TIMEOUT'",
            (
                task_id,
                run_id,
                session_id,
                agent_id,
                tool,
                goal[:400],
                status,
                risk,
                int(prompt_tokens),
                int(completion_tokens),
                int(total_tokens),
                method,
                int(ms),
                error[:1000],
                time.time(),
            ),
        )


def tasks_for_run(run_id: str) -> list[dict[str, Any]]:
    """P7：查看一次运行里所有子 Agent 任务（派给谁、调了什么、成败、耗时、估算 token）。"""
    with _lock, _conn() as conn:
        rows = conn.execute(
            "SELECT * FROM sub_agent_task WHERE run_id=? ORDER BY created_at, task_id",
            (run_id,),
        ).fetchall()
    return [
        {
            "taskId": row["task_id"],
            "agentId": row["agent_id"],
            "tool": row["tool"],
            "goal": row["goal"],
            "status": row["status"],
            "risk": row["risk"],
            "promptTokens": row["prompt_tokens"],
            "completionTokens": row["completion_tokens"],
            "totalTokens": row["total_tokens"],
            "method": row["method"],
            "ms": row["ms"],
            "error": row["error"] or "",
            "createdAt": row["created_at"],
        }
        for row in rows
    ]


def sub_task_stats(days: int = 7) -> dict[str, Any]:
    """P7：近 N 天的子 Agent 任务汇总（状态 / Agent / 工具 / 估算 token）。"""
    since = time.time() - max(days, 1) * 86400
    with _lock, _conn() as conn:
        rows = conn.execute(
            "SELECT agent_id, tool, status, total_tokens, ms FROM sub_agent_task"
            " WHERE created_at >= ?",
            (since,),
        ).fetchall()
    by_status: dict[str, int] = {}
    by_agent: dict[str, dict[str, Any]] = {}
    by_tool: dict[str, dict[str, int]] = {}
    tokens = 0
    elapsed = 0
    for row in rows:
        status = str(row["status"] or "UNKNOWN")
        agent = str(row["agent_id"] or "unknown")
        tool = str(row["tool"] or "unknown")
        by_status[status] = by_status.get(status, 0) + 1
        tokens += int(row["total_tokens"] or 0)
        elapsed += int(row["ms"] or 0)
        bucket = by_agent.setdefault(agent, {"count": 0, "tokens": 0, "failed": 0})
        bucket["count"] += 1
        bucket["tokens"] += int(row["total_tokens"] or 0)
        if status in ("FAILED", "TIMEOUT"):
            bucket["failed"] += 1
        tool_bucket = by_tool.setdefault(tool, {"ok": 0, "failed": 0})
        if status == "DONE":
            tool_bucket["ok"] += 1
        elif status in ("FAILED", "TIMEOUT"):
            tool_bucket["failed"] += 1
    total = len(rows)
    return {
        "days": days,
        "total": total,
        "done": by_status.get("DONE", 0),
        "failed": by_status.get("FAILED", 0) + by_status.get("TIMEOUT", 0),
        "manual": by_status.get("MANUAL", 0),
        "byStatus": by_status,
        "byAgent": by_agent,
        "byTool": by_tool,
        "tokens": tokens,
        "avgMs": round(elapsed / total, 1) if total else 0,
        "method": "estimate:char",
        "note": "只统计子 Agent 任务；token 按字符估算，不是供应商计费",
    }


def tokens_for_agent(run_id: str, agent_id: str) -> int:
    """同一个 run + agent 已累计的估算 token（超 max_tokens 时后续任务直接拒绝）。"""
    if not run_id:
        return 0
    with _lock, _conn() as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(total_tokens), 0) AS used FROM sub_agent_task"
            " WHERE run_id=? AND agent_id=? AND status != 'TIMEOUT'",
            (run_id, agent_id),
        ).fetchone()
    return int(row["used"] if row else 0)


def save_progress(
    *,
    run_id: str,
    session_id: str,
    user_id: str,
    step_index: int,
    total: int,
    status: str,
    actions: list[dict[str, Any]],
    results: list[dict[str, Any]],
) -> None:
    """记录多步写操作的执行进度（每成功一步覆盖一次）。"""
    with _lock, _conn() as conn:
        conn.execute(
            "INSERT INTO run_progress(run_id, session_id, user_id, step_index, total, status,"
            " actions_json, results_json, updated_at) VALUES (?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(run_id) DO UPDATE SET step_index=excluded.step_index, total=excluded.total,"
            " status=excluded.status, actions_json=excluded.actions_json,"
            " results_json=excluded.results_json, updated_at=excluded.updated_at",
            (
                run_id,
                session_id,
                user_id,
                int(step_index),
                int(total),
                status,
                json.dumps(actions, ensure_ascii=False, default=str),
                json.dumps(results, ensure_ascii=False, default=str),
                time.time(),
            ),
        )


def load_progress(run_id: str) -> dict[str, Any] | None:
    with _lock, _conn() as conn:
        row = conn.execute("SELECT * FROM run_progress WHERE run_id=?", (run_id,)).fetchone()
    if not row:
        return None
    return {
        "runId": row["run_id"],
        "sessionId": row["session_id"],
        "userId": row["user_id"],
        "stepIndex": row["step_index"],
        "total": row["total"],
        "status": row["status"],
        "actions": json.loads(row["actions_json"] or "[]"),
        "results": json.loads(row["results_json"] or "[]"),
        "updatedAt": row["updated_at"],
    }


def resumable_runs(limit: int = 20) -> list[dict[str, Any]]:
    """还没跑完的多步写操作（FAILED / RUNNING），给断点恢复用。"""
    with _lock, _conn() as conn:
        rows = conn.execute(
            "SELECT run_id, session_id, step_index, total, status, updated_at FROM run_progress"
            " WHERE status IN ('FAILED','RUNNING') AND step_index < total"
            " ORDER BY updated_at DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
    return [
        {
            "runId": row["run_id"],
            "sessionId": row["session_id"],
            "stepIndex": row["step_index"],
            "total": row["total"],
            "status": row["status"],
            "updatedAt": row["updated_at"],
        }
        for row in rows
    ]


def audit_stats(days: int = 7) -> dict[str, Any]:
    """P5：成本 / 运行统计。按工具调用次数统计（不是 token 计费，模型还是规则）。

    审计表里一次写操作会写两行：
      - 开始行：`ok=0` + `message='开始执行'`（行数与动作数一致）
      - 结束行：`ok=1` 或 `ok=0` + 失败原因
    只读工具可能只有一行（没有开始行）。因此：
      - `attempts` = 开始行数
      - `ok` / `failed` / `byTool` = 结束行（排除开始行）
    """
    import time as _time

    since = _time.time() - max(days, 1) * 86400
    with _lock, _conn() as conn:
        rows = conn.execute(
            "SELECT tool, risk, ok, agent_id, message, run_id, call_id FROM tool_call"
            " WHERE created_at >= ? ORDER BY created_at",
            (since,),
        ).fetchall()
    by_tool: dict[str, dict[str, int]] = {}
    by_risk: dict[str, int] = {}
    runs: set[str] = set()
    attempts = 0
    ok_count = 0
    fail_count = 0
    for row in rows:
        tool = row["tool"] or "unknown"
        runs.add(row["run_id"] or "")
        if row["ok"] == 0 and (row["message"] or "") == "开始执行":
            attempts += 1
            continue
        bucket = by_tool.setdefault(tool, {"ok": 0, "failed": 0})
        if row["ok"]:
            bucket["ok"] += 1
            ok_count += 1
        else:
            bucket["failed"] += 1
            fail_count += 1
        risk = row["risk"] or "R0"
        by_risk[risk] = by_risk.get(risk, 0) + 1
    return {
        "days": days,
        "runs": len(runs),
        "attempts": attempts,
        "ok": ok_count,
        "failed": fail_count,
        "byTool": by_tool,
        "byRisk": by_risk,
        "note": "按工具调用次数统计，不含模型 token 计费",
    }


def teacher_profile(user_id: str, days: int = 30) -> dict[str, Any]:
    """A4：单个教师近 N 天的使用画像（数据源是 tool_call 审计表）。

    一次写操作会写开始行 + 结束行，画像只统计结束行（排除 `message='开始执行'`），
    避免调用次数翻倍；`confirmRate` 只统计 R1/R2/R3 的确认通过率。
    """
    since = time.time() - max(days, 1) * 86400
    with _lock, _conn() as conn:
        rows = conn.execute(
            "SELECT tool, agent_id, risk, ok, message, run_id, confirmed_by, created_at"
            " FROM tool_call WHERE user_id=? AND created_at>=? ORDER BY created_at",
            (user_id, since),
        ).fetchall()

    by_tool: dict[str, dict[str, int]] = {}
    by_domain: dict[str, int] = {}
    by_risk: dict[str, int] = {}
    by_day: dict[str, int] = {}
    runs: set[str] = set()
    ok_count = 0
    fail_count = 0
    confirmed = 0
    write_calls = 0
    last_active = 0.0
    for row in rows:
        runs.add(row["run_id"] or "")
        last_active = max(last_active, float(row["created_at"] or 0))
        if row["ok"] == 0 and (row["message"] or "") == "开始执行":
            continue
        tool = row["tool"] or "unknown"
        bucket = by_tool.setdefault(tool, {"ok": 0, "failed": 0})
        if row["ok"]:
            bucket["ok"] += 1
            ok_count += 1
        else:
            bucket["failed"] += 1
            fail_count += 1
        domain = tool.split(".", 1)[0] or "unknown"
        by_domain[domain] = by_domain.get(domain, 0) + 1
        risk = row["risk"] or "R0"
        by_risk[risk] = by_risk.get(risk, 0) + 1
        day = time.strftime("%Y-%m-%d", time.localtime(row["created_at"] or 0))
        by_day[day] = by_day.get(day, 0) + 1
        if risk in ("R1", "R2", "R3"):
            write_calls += 1
            if row["confirmed_by"]:
                confirmed += 1

    top_tools = sorted(
        by_tool.items(), key=lambda kv: kv[1]["ok"] + kv[1]["failed"], reverse=True
    )[:8]
    return {
        "userId": user_id,
        "days": days,
        "runs": len([r for r in runs if r]),
        "calls": ok_count + fail_count,
        "ok": ok_count,
        "failed": fail_count,
        "writeCalls": write_calls,
        "confirmed": confirmed,
        "confirmRate": round(confirmed / write_calls, 3) if write_calls else None,
        "activeDays": len(by_day),
        "lastActiveAt": last_active or None,
        "byTool": dict(top_tools),
        "byDomain": by_domain,
        "byRisk": by_risk,
        "byDay": by_day,
        "note": "数据来自 tool_call 审计表；token 成本见 /api/agent/stats（字符估算，不是供应商计费）",
    }


def save_teacher_report(
    user_id: str, period_days: int, content: str, report_id: str | None = None
) -> dict[str, Any]:
    report_id = report_id or ("rpt_" + uuid.uuid4().hex[:16])
    created_at = time.time()
    with _lock, _conn() as conn:
        conn.execute(
            "INSERT INTO teacher_report(report_id, user_id, period_days, content, created_at)"
            " VALUES (?,?,?,?,?)",
            (report_id, user_id, int(period_days), content, created_at),
        )
    return {
        "reportId": report_id,
        "userId": user_id,
        "periodDays": int(period_days),
        "content": content,
        "createdAt": created_at,
    }


def list_teacher_reports(user_id: str, limit: int = 10) -> list[dict[str, Any]]:
    with _lock, _conn() as conn:
        rows = conn.execute(
            "SELECT report_id, user_id, period_days, content, created_at FROM teacher_report"
            " WHERE user_id=? ORDER BY created_at DESC LIMIT ?",
            (user_id, max(1, min(int(limit), 100))),
        ).fetchall()
    return [
        {
            "reportId": row["report_id"],
            "userId": row["user_id"],
            "periodDays": row["period_days"],
            "content": row["content"],
            "createdAt": row["created_at"],
        }
        for row in rows
    ]


def active_users(days: int = 1) -> list[str]:
    """近 N 天有工具调用的用户（定时报告用）。"""
    since = time.time() - max(days, 1) * 86400
    with _lock, _conn() as conn:
        rows = conn.execute(
            "SELECT DISTINCT user_id FROM tool_call WHERE created_at>=? AND user_id!=''",
            (since,),
        ).fetchall()
    return [row["user_id"] for row in rows if row["user_id"]]


def cancel_pending(confirm_id: str, session_id: str, user_id: str) -> bool:
    with _lock, _conn() as conn:
        cur = conn.execute(
            "UPDATE pending_action SET status='CANCELLED'"
            " WHERE confirm_id=? AND session_id=? AND user_id=? AND status='PENDING'",
            (confirm_id, session_id, user_id),
        )
        return cur.rowcount > 0


def set_session_course(session_id: str, course_name: str) -> None:
    """记住这个会话最近提到的课程：只用于接话，不做完整对话记忆。"""
    if not session_id or not course_name:
        return
    with _lock, _conn() as conn:
        conn.execute(
            "INSERT INTO session_context(session_id, course_name, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(session_id) DO UPDATE SET course_name=excluded.course_name, updated_at=excluded.updated_at",
            (session_id, course_name, time.time()),
        )


def set_user_memory(user_id: str, key: str, value: str) -> None:
    """跨会话的用户级记忆（目前只有 last_course）。"""
    with _lock, _conn() as conn:
        conn.execute(
            "INSERT INTO user_memory(user_id, mem_key, value, updated_at) VALUES (?,?,?,?) "
            "ON CONFLICT(user_id, mem_key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (user_id, key, value, time.time()),
        )


def get_user_memory(user_id: str, key: str) -> str | None:
    with _lock, _conn() as conn:
        row = conn.execute(
            "SELECT value FROM user_memory WHERE user_id=? AND mem_key=?", (user_id, key)
        ).fetchone()
    return row["value"] if row else None


def get_session_course(session_id: str) -> str | None:
    if not session_id:
        return None
    with _lock, _conn() as conn:
        row = conn.execute(
            "SELECT course_name FROM session_context WHERE session_id=?", (session_id,)
        ).fetchone()
    return row["course_name"] if row else None


# ---------------------------------------------------------------------------
# 微信式聊天：消息持久化与会话列表
# ---------------------------------------------------------------------------

TEACHING_BOT: dict[str, Any] = {
    "id": "bot-teaching",
    "name": "教学机器人",
    "type": "bot",
    "role": "assistant",
}
NOTIFY_BOT: dict[str, Any] = {
    "id": "bot-notify",
    "name": "通知机器人",
    "type": "bot",
    "role": "announcer",
}
OWNER_MEMBER: dict[str, Any] = {"id": "__owner__", "name": "我", "type": "owner"}

DEFAULT_GROUP_TITLES = ("", "新对话", "新会话", "新群聊")


def _owner_member(owner_id: str, owner_name: str = "我") -> dict[str, Any]:
    """Owner 成员：id 取 JWT sub（真实用户键），老数据里可能还是 __owner__。"""
    return {"id": owner_id, "name": owner_name or "我", "type": "owner"}


def _default_members(owner_id: str = "", with_notify: bool = True, owner_name: str = "我") -> list[dict[str, Any]]:
    members = [_owner_member(owner_id, owner_name), dict(TEACHING_BOT)]
    if with_notify:
        members.append(dict(NOTIFY_BOT))
    return members


def _preview(text: str, max_chars: int = 80) -> str:
    """会话列表的一行预览：去掉 Markdown 链接语法，别让列表里露出 [..](/..)。"""
    if not text:
        return ""
    plain = re.sub(r"\[([^\]\n]+)\]\(([^)\n]+)\)", r"\1", text)
    plain = re.sub(r"\s+", " ", plain).strip()
    return plain[:max_chars]


def _members_user_ids(row: sqlite3.Row) -> set[str]:
    """从 members_json 里提取所有真人（type 为 owner / member）的 user 键。"""
    try:
        members = json.loads(row["members_json"] or "[]")
    except (TypeError, json.JSONDecodeError):
        members = []
    ids: set[str] = set()
    if row["owner_id"]:
        ids.add(row["owner_id"])
    for m in members:
        uid = m.get("id") or m.get("userId") or ""
        if uid and uid != "__owner__" and m.get("type") in ("owner", "member"):
            ids.add(uid)
    return ids


def _can_access_group(row: sqlite3.Row, user_id: str) -> bool:
    """owner 或成员都可以访问（读 / 发消息 / 发通知）。"""
    if not user_id:
        return True  # 老调用方没传 user 时不做限制
    if row["owner_id"] == user_id:
        return True
    return user_id in _members_user_ids(row)


def _group_payload(
    row: sqlite3.Row,
    last: sqlite3.Row | None = None,
    msg_count: int = 0,
) -> dict[str, Any]:
    try:
        members = json.loads(row["members_json"] or "[]")
    except (TypeError, json.JSONDecodeError):
        members = []
    last_sender = ""
    if last is not None:
        last_sender = last["sender_name"] or ("教学机器人" if last["role"] == "assistant" else "我")
    return {
        "groupId": row["group_id"],
        "sessionId": row["group_id"],
        "title": row["title"],
        "kind": row["kind"],
        "ownerId": row["owner_id"],
        "members": members,
        "memberCount": len(members),
        "lastMessage": _preview(last["content"]) if last is not None else "",
        "lastSender": last_sender,
        "lastRole": last["role"] if last is not None else "",
        "lastAt": last["created_at"] if last is not None else row["created_at"],
        "msgCount": msg_count,
        "createdAt": row["created_at"],
        "pinned": bool(row["pinned"]) if "pinned" in row.keys() else False,
    }


def _ensure_group_conn(
    conn: sqlite3.Connection,
    session_id: str,
    owner_id: str,
    title: str = "",
    kind: str = "direct",
    with_notify: bool = False,
    owner_name: str = "我",
) -> sqlite3.Row:
    """会话没有 agent_group 行就补一条；已存在则原样返回（不改名、不改成员）。"""
    row = conn.execute("SELECT * FROM agent_group WHERE group_id=?", (session_id,)).fetchone()
    if row is not None:
        return row
    now = time.time()
    conn.execute(
        "INSERT INTO agent_group(group_id, owner_id, title, kind, members_json, created_at, updated_at)"
        " VALUES (?,?,?,?,?,?,?)",
        (
            session_id,
            owner_id,
            title or ("新群聊" if kind == "group" else "新对话"),
            kind,
            json.dumps(_default_members(owner_id, with_notify, owner_name), ensure_ascii=False),
            now,
            now,
        ),
    )
    return conn.execute("SELECT * FROM agent_group WHERE group_id=?", (session_id,)).fetchone()


def ensure_group(
    session_id: str,
    owner_id: str,
    title: str = "",
    kind: str = "direct",
    with_notify: bool = True,
    owner_name: str = "我",
) -> dict[str, Any]:
    if not session_id:
        return {}
    with _lock, _conn() as conn:
        row = _ensure_group_conn(conn, session_id, owner_id, title=title, kind=kind, with_notify=with_notify, owner_name=owner_name)
    return _group_payload(row)


def create_group(
    owner_id: str,
    title: str,
    kind: str = "group",
    with_notify: bool = True,
    owner_name: str = "我",
) -> dict[str, Any]:
    group_id = "grp_" + uuid.uuid4().hex[:16]
    clean = (title or "").strip()[:40] or "新群聊"
    with _lock, _conn() as conn:
        row = _ensure_group_conn(conn, group_id, owner_id, title=clean, kind=kind, with_notify=with_notify, owner_name=owner_name)
    return _group_payload(row)


def get_group(group_id: str, user_id: str = "") -> dict[str, Any] | None:
    with _lock, _conn() as conn:
        if user_id:
            row = conn.execute(
                "SELECT * FROM agent_group WHERE group_id=?", (group_id,)
            ).fetchone()
            if row is not None and not _can_access_group(row, user_id):
                return None
        else:
            row = conn.execute("SELECT * FROM agent_group WHERE group_id=?", (group_id,)).fetchone()
        if row is None:
            return None
        last = conn.execute(
            "SELECT role, content, sender_name, created_at FROM agent_message"
            " WHERE session_id=? ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (group_id,),
        ).fetchone()
        count = conn.execute(
            "SELECT COUNT(*) AS c FROM agent_message WHERE session_id=?", (group_id,)
        ).fetchone()["c"]
    return _group_payload(row, last, count)


def list_groups(user_id: str, limit: int = 50) -> list[dict[str, Any]]:
    """我创建的群 + 我作为成员被拉进的群；老消息补 group 行。"""
    now = time.time()
    with _lock, _conn() as conn:
        known = {
            row["group_id"]
            for row in conn.execute("SELECT group_id FROM agent_group", ())
        }
        # 老会话回填（owner 的）
        legacy = conn.execute(
            "SELECT DISTINCT session_id FROM agent_message WHERE user_id=?", (user_id,)
        ).fetchall()
        for item in legacy:
            sid = item["session_id"]
            if sid in known:
                continue
            first = conn.execute(
                "SELECT content FROM agent_message WHERE session_id=? AND role='user'"
                " ORDER BY created_at ASC, rowid ASC LIMIT 1",
                (sid,),
            ).fetchone()
            last = conn.execute(
                "SELECT created_at FROM agent_message WHERE session_id=?"
                " ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (sid,),
            ).fetchone()
            title = _preview(first["content"], 40) if first else "新对话"
            conn.execute(
                "INSERT INTO agent_group(group_id, owner_id, title, kind, members_json, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (
                    sid,
                    user_id,
                    title or "新对话",
                    "direct",
                    json.dumps(_default_members(user_id, False), ensure_ascii=False),
                    last["created_at"] if last else now,
                    last["created_at"] if last else now,
                ),
            )
            known.add(sid)
        # 取所有群：owner = me 或 members 里有我
        all_rows = conn.execute("SELECT * FROM agent_group", ()).fetchall()
        my_rows = [r for r in all_rows if _can_access_group(r, user_id)]
        my_rows.sort(key=lambda r: r["updated_at"], reverse=True)
        my_rows = my_rows[:limit]
        out: list[dict[str, Any]] = []
        for row in my_rows:
            last_msg = conn.execute(
                "SELECT role, content, sender_name, created_at FROM agent_message"
                " WHERE session_id=? ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (row["group_id"],),
            ).fetchone()
            count = conn.execute(
                "SELECT COUNT(*) AS c FROM agent_message WHERE session_id=?",
                (row["group_id"],),
            ).fetchone()["c"]
            payload = _group_payload(row, last_msg, count)
            ur = conn.execute(
                "SELECT count FROM agent_unread WHERE session_id=? AND user_id=?",
                (row["group_id"], user_id),
            ).fetchone()
            payload["unread"] = int(ur["count"]) if ur else 0
            out.append(payload)
    return out


def rename_group(group_id: str, owner_id: str, title: str) -> bool:
    """只有 owner 可以改名。"""
    clean = (title or "").strip()[:40]
    if not clean:
        return False
    with _lock, _conn() as conn:
        row = conn.execute(
            "SELECT * FROM agent_group WHERE group_id=?", (group_id,)
        ).fetchone()
        if row is None or row["owner_id"] != owner_id:
            return False
        conn.execute(
            "UPDATE agent_group SET title=?, updated_at=? WHERE group_id=?",
            (clean, time.time(), group_id),
        )
    return True


def delete_group(group_id: str, owner_id: str) -> bool:
    """只有 owner 可以删群；把群里的所有消息（含其他成员的）一起清掉。"""
    with _lock, _conn() as conn:
        row = conn.execute(
            "SELECT * FROM agent_group WHERE group_id=?", (group_id,)
        ).fetchone()
        if row is None or row["owner_id"] != owner_id:
            return False
        conn.execute("DELETE FROM agent_message WHERE session_id=?", (group_id,))
        conn.execute("DELETE FROM agent_group WHERE group_id=?", (group_id,))
    return True


# ---------------- 机器人 roster（多机器人） ----------------

DEFAULT_BOT_IDS = {"bot-teaching", "bot-notify"}

DEFAULT_BOTS: list[dict[str, Any]] = [
    {
        "bot_id": "bot-teaching",
        "name": "教学机器人",
        "avatar": "教",
        "desc": "课程、班级、作业、成绩、工作台，都能问。",
        "persona": "你是教学智能体，负责课程、班级、作业、成绩和教师工作台的读写。",
        "active": 1,
        "agent_id": "course-builder",
        "mention_name": "教学",
    },
    {
        "bot_id": "bot-notify",
        "name": "通知机器人",
        "avatar": "通",
        "desc": "往群里发站内通知。",
        "persona": "你是通知机器人，负责在群里发布作业截止、考试安排等站内通知。",
        "active": 1,
        "agent_id": "admin-builder",
        "mention_name": "通知",
    },
]


def _bot_row(row) -> dict[str, Any]:
    keys = row.keys()
    return {
        "botId": row["bot_id"],
        "name": row["name"],
        "avatar": row["avatar"] or row["name"][:1],
        "desc": row["desc"],
        "persona": row["persona"],
        "active": bool(row["active"]),
        "agentId": (row["agent_id"] if "agent_id" in keys else "") or "course-builder",
        "model": (row["model"] if "model" in keys else "") or "",
        "toolsAllow": _split_csv(row["tools_allow"] if "tools_allow" in keys else ""),
        "toolsDeny": _split_csv(row["tools_deny"] if "tools_deny" in keys else ""),
        "mentionName": (row["mention_name"] if "mention_name" in keys else "") or "",
        "createdAt": row["created_at"],
        "soul": (row["soul"] if "soul" in keys else "") or "",
        "color": (row["color"] if "color" in keys else "") or "brand",
        "activity": (row["activity"] if "activity" in keys else "") or "idle",
        "pinned": bool(row["pinned"]) if "pinned" in keys else False,
        "peers": _split_csv(row["peers"] if "peers" in keys else ""),
        "memoryEnabled": bool(row["memory_enabled"]) if "memory_enabled" in keys else False,
        "mainThreadId": (row["main_thread_id"] if "main_thread_id" in keys else "") or "",
    }


def _split_csv(value: Any) -> list[str]:
    """逗号分隔字符串 → 去空去重的列表（工具白/黑名单存储格式）。"""
    if not value:
        return []
    seen: list[str] = []
    for part in str(value).split(","):
        item = part.strip()
        if item and item not in seen:
            seen.append(item)
    return seen


def _join_csv(value: Any) -> str:
    """list / 逗号串 → 规范化的逗号分隔字符串。"""
    if not value:
        return ""
    if isinstance(value, str):
        return ",".join(_split_csv(value))
    return ",".join(_split_csv(",".join(str(v) for v in value)))


def list_bots(owner_id: str) -> list[dict[str, Any]]:
    """列出 owner 的机器人；默认的两个 bot 缺哪个补哪个（不覆盖已改过的）。"""
    with _lock, _conn() as conn:
        for b in DEFAULT_BOTS:
            conn.execute(
                "INSERT OR IGNORE INTO agent_bot"
                "(bot_id, owner_id, name, avatar, desc, persona, active, created_at, agent_id, mention_name)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    b["bot_id"], owner_id, b["name"], b["avatar"], b["desc"],
                    b["persona"], b["active"], time.time(),
                    b.get("agent_id", "course-builder"), b.get("mention_name", ""),
                ),
            )
        rows = conn.execute(
            "SELECT * FROM agent_bot WHERE owner_id=? ORDER BY created_at ASC", (owner_id,)
        ).fetchall()
    return [_bot_row(r) for r in rows]


def create_bot(
    owner_id: str,
    name: str,
    avatar: str = "",
    desc: str = "",
    persona: str = "",
    agent_id: str = "course-builder",
    model: str = "",
    tools_allow: Any = None,
    tools_deny: Any = None,
    mention_name: str = "",
    soul: str = "",
    color: str = "",
    activity: str = "",
    pinned: bool = False,
    peers: Any = None,
    memory_enabled: bool = False,
    main_thread_id: str = "",
) -> dict[str, Any]:
    clean = (name or "").strip()[:20] or "新机器人"
    bot_id = "bot-" + uuid.uuid4().hex[:12]
    now = time.time()
    with _lock, _conn() as conn:
        conn.execute(
            "INSERT INTO agent_bot"
            "(bot_id, owner_id, name, avatar, desc, persona, active, created_at,"
            " agent_id, model, tools_allow, tools_deny, mention_name,"
            " soul, color, activity, pinned, peers, memory_enabled, main_thread_id)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                bot_id, owner_id, clean, avatar or clean[:1], desc or "", persona or "", 1, now,
                (agent_id or "course-builder").strip() or "course-builder",
                (model or "").strip(),
                _join_csv(tools_allow), _join_csv(tools_deny),
                (mention_name or "").strip()[:20],
                str(soul or "")[:2000],
                (color or "").strip()[:40] or "brand",
                (activity or "").strip()[:40] or "idle",
                int(bool(pinned)),
                _join_csv(peers),
                int(bool(memory_enabled)),
                str(main_thread_id or "")[:100],
            ),
        )
        row = conn.execute("SELECT * FROM agent_bot WHERE bot_id=?", (bot_id,)).fetchone()
    return _bot_row(row)


def update_bot(bot_id: str, owner_id: str, **fields: Any) -> dict[str, Any] | None:
    with _lock, _conn() as conn:
        row = conn.execute(
            "SELECT * FROM agent_bot WHERE bot_id=? AND owner_id=?", (bot_id, owner_id)
        ).fetchone()
        if row is None:
            return None
        sets = []
        vals = []
        for key in (
            "name", "avatar", "desc", "persona", "active", "agent_id", "model", "mention_name",
            "soul", "color", "activity", "pinned", "peers", "memory_enabled", "main_thread_id",
        ):
            if key in fields and fields[key] is not None:
                sets.append(f"{key}=?")
                vals.append(fields[key])
        for key, col in (("tools_allow", "tools_allow"), ("tools_deny", "tools_deny")):
            if key in fields and fields[key] is not None:
                sets.append(f"{col}=?")
                vals.append(_join_csv(fields[key]))
        if sets:
            conn.execute(
                f"UPDATE agent_bot SET {', '.join(sets)}, created_at=created_at WHERE bot_id=?",
                vals + [bot_id],
            )
        row = conn.execute("SELECT * FROM agent_bot WHERE bot_id=?", (bot_id,)).fetchone()
    return _bot_row(row)


def delete_bot(bot_id: str, owner_id: str) -> bool:
    """只有默认的两个 bot（教学/通知）不能删，自定义的可以删。"""
    with _lock, _conn() as conn:
        row = conn.execute(
            "SELECT * FROM agent_bot WHERE bot_id=? AND owner_id=?", (bot_id, owner_id)
        ).fetchone()
        if row is None:
            return False
        if bot_id in ("bot-teaching", "bot-notify"):
            return False
        conn.execute("DELETE FROM agent_bot WHERE bot_id=?", (bot_id,))
    return True


def get_bot(bot_id: str, owner_id: str) -> dict[str, Any] | None:
    with _lock, _conn() as conn:
        row = conn.execute(
            "SELECT * FROM agent_bot WHERE bot_id=? AND owner_id=?", (bot_id, owner_id)
        ).fetchone()
        if row is None:
            for b in DEFAULT_BOTS:
                if b["bot_id"] == bot_id:
                    conn.execute(
                        "INSERT OR IGNORE INTO agent_bot(bot_id, owner_id, name, avatar, desc, persona, active, created_at)"
                        " VALUES (?,?,?,?,?,?,?,?)",
                        (
                            b["bot_id"], owner_id, b["name"], b["avatar"], b["desc"],
                            b["persona"], b["active"], time.time(),
                        ),
                    )
                    row = conn.execute(
                        "SELECT * FROM agent_bot WHERE bot_id=? AND owner_id=?", (bot_id, owner_id)
                    ).fetchone()
                    break
    return _bot_row(row) if row else None


# ---------------- 真人好友（跨账号，像微信加好友） ----------------
#
# 每个好友关系存两行（A→B、B→A），方便各自列表直接查。
# status 的语义站在「这一行属于谁」的角度：
#   pending_out = 我发起的申请，等对方同意
#   pending_in  = 对方发起的申请，等我同意
#   accepted    = 已经是好友
# 通过后自动建一个 kind=direct 的 1:1 会话，群成员就是这两个真实账号。

def _friend_row(row) -> dict[str, Any]:
    return {
        "friendId": row["friend_id"],
        "userId": row["user_id"],
        "peerId": row["peer_id"],
        "peerName": row["peer_name"],
        "peerRole": row["peer_role"],
        "peerAvatar": row["peer_avatar"],
        "status": row["status"],
        "groupId": row["group_id"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def list_friends(user_id: str, status: str | None = None) -> list[dict[str, Any]]:
    with _lock, _conn() as conn:
        if status:
            rows = conn.execute(
                "SELECT * FROM agent_friend WHERE user_id=? AND status=? ORDER BY updated_at DESC",
                (user_id, status),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM agent_friend WHERE user_id=? ORDER BY updated_at DESC",
                (user_id,),
            ).fetchall()
    return [_friend_row(r) for r in rows]


def get_friend(user_id: str, peer_id: str) -> dict[str, Any] | None:
    with _lock, _conn() as conn:
        row = conn.execute(
            "SELECT * FROM agent_friend WHERE user_id=? AND peer_id=?", (user_id, peer_id)
        ).fetchone()
    return _friend_row(row) if row else None


def _find_direct_group_conn(conn: sqlite3.Connection, a: str, b: str):
    rows = conn.execute("SELECT * FROM agent_group WHERE kind='direct'").fetchall()
    for row in rows:
        ids = _members_user_ids(row)
        if a in ids and b in ids:
            return row
    return None


def _ensure_direct_group_conn(
    conn: sqlite3.Connection,
    a: str,
    name_a: str,
    b: str,
    name_b: str,
    role_b: str = "",
    role_a: str = "",
):
    """两个人的 1:1 会话；已经是群成员就直接复用，不重复建。"""
    row = _find_direct_group_conn(conn, a, b)
    if row is not None:
        return row
    group_id = "dm_" + uuid.uuid4().hex[:16]
    now = time.time()
    title = f"{name_a or '我'} 和 {name_b or '好友'}"[:40]
    members = [
        {"id": a, "name": name_a or "我", "type": "owner", "role": role_a or ""},
        {"id": b, "name": name_b or "好友", "type": "member", "role": role_b or ""},
    ]
    conn.execute(
        "INSERT INTO agent_group(group_id, owner_id, title, kind, members_json, created_at, updated_at)"
        " VALUES (?,?,?,?,?,?,?)",
        (group_id, a, title, "direct", json.dumps(members, ensure_ascii=False), now, now),
    )
    return conn.execute("SELECT * FROM agent_group WHERE group_id=?", (group_id,)).fetchone()


def _accept_friend_conn(
    conn: sqlite3.Connection,
    user_id: str,
    peer_id: str,
    my_name: str = "",
    my_role: str = "",
) -> dict[str, Any] | None:
    """在我这一侧通过 peer 的申请：两条关系都改成 accepted，并建 1:1 会话。"""
    row = conn.execute(
        "SELECT * FROM agent_friend WHERE user_id=? AND peer_id=?", (user_id, peer_id)
    ).fetchone()
    if row is None:
        return None
    reverse = conn.execute(
        "SELECT * FROM agent_friend WHERE user_id=? AND peer_id=?", (peer_id, user_id)
    ).fetchone()
    if not my_name:
        my_name = (reverse["peer_name"] if reverse else "") or "我"
    now = time.time()
    conn.execute(
        "UPDATE agent_friend SET status='accepted', updated_at=? WHERE user_id=? AND peer_id=?",
        (now, user_id, peer_id),
    )
    if reverse is None:
        conn.execute(
            "INSERT INTO agent_friend(friend_id, user_id, peer_id, peer_name, peer_role, peer_avatar,"
            " status, group_id, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                "frd_" + uuid.uuid4().hex[:16],
                peer_id,
                user_id,
                my_name,
                my_role or "",
                "",
                "accepted",
                "",
                now,
                now,
            ),
        )
    else:
        conn.execute(
            "UPDATE agent_friend SET status='accepted', updated_at=? WHERE user_id=? AND peer_id=?",
            (now, peer_id, user_id),
        )
    # 我是被申请人：会话 owner 用申请人（peer）更自然
    group = _ensure_direct_group_conn(
        conn, peer_id, row["peer_name"], user_id, my_name, my_role or "",
        (reverse["peer_role"] if reverse else "") or "",
    )
    conn.execute(
        "UPDATE agent_friend SET group_id=?, updated_at=? WHERE user_id=? AND peer_id=?",
        (group["group_id"], now, user_id, peer_id),
    )
    conn.execute(
        "UPDATE agent_friend SET group_id=?, updated_at=? WHERE user_id=? AND peer_id=?",
        (group["group_id"], now, peer_id, user_id),
    )
    row = conn.execute(
        "SELECT * FROM agent_friend WHERE user_id=? AND peer_id=?", (user_id, peer_id)
    ).fetchone()
    return _friend_row(row)


def send_friend_request(
    from_id: str,
    from_name: str,
    from_role: str,
    from_avatar: str,
    to_id: str,
    to_name: str,
    to_role: str = "",
    to_avatar: str = "",
) -> dict[str, Any]:
    """A 申请加 B 为好友；如果 B 之前已经申请过 A，则直接互相通过。"""
    if not from_id or not to_id or from_id == to_id:
        return {"status": "invalid", "message": "不能加自己为好友"}
    now = time.time()
    with _lock, _conn() as conn:
        mine = conn.execute(
            "SELECT * FROM agent_friend WHERE user_id=? AND peer_id=?", (from_id, to_id)
        ).fetchone()
        if mine is not None and mine["status"] == "accepted":
            return {**_friend_row(mine), "status": "accepted", "message": "已经是好友"}
        if mine is not None and mine["status"] == "pending_in":
            # 对方已经申请过我，这次点击 = 直接同意
            accepted = _accept_friend_conn(conn, from_id, to_id, from_name, from_role)
            if accepted:
                return {**accepted, "message": "对方之前已经申请过，已互相通过"}
        if mine is not None and mine["status"] == "pending_out":
            return {**_friend_row(mine), "message": "申请已发出，等对方同意"}

        if mine is None:
            conn.execute(
                "INSERT INTO agent_friend(friend_id, user_id, peer_id, peer_name, peer_role,"
                " peer_avatar, status, group_id, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    "frd_" + uuid.uuid4().hex[:16], from_id, to_id, to_name or to_id,
                    to_role or "", to_avatar or "", "pending_out", "", now, now,
                ),
            )
        else:
            conn.execute(
                "UPDATE agent_friend SET status='pending_out', peer_name=?, peer_role=?,"
                " peer_avatar=?, updated_at=? WHERE user_id=? AND peer_id=?",
                (to_name or to_id, to_role or "", to_avatar or "", now, from_id, to_id),
            )
        reverse = conn.execute(
            "SELECT * FROM agent_friend WHERE user_id=? AND peer_id=?", (to_id, from_id)
        ).fetchone()
        if reverse is None:
            conn.execute(
                "INSERT INTO agent_friend(friend_id, user_id, peer_id, peer_name, peer_role,"
                " peer_avatar, status, group_id, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    "frd_" + uuid.uuid4().hex[:16], to_id, from_id, from_name or from_id,
                    from_role or "", from_avatar or "", "pending_in", "", now, now,
                ),
            )
        else:
            conn.execute(
                "UPDATE agent_friend SET status='pending_in', peer_name=?, peer_role=?,"
                " peer_avatar=?, updated_at=? WHERE user_id=? AND peer_id=?",
                (from_name or from_id, from_role or "", from_avatar or "", now, to_id, from_id),
            )
        mine = conn.execute(
            "SELECT * FROM agent_friend WHERE user_id=? AND peer_id=?", (from_id, to_id)
        ).fetchone()
    return {**_friend_row(mine), "message": "好友申请已发出"}


def respond_friend_request(
    user_id: str,
    peer_id: str,
    accept: bool,
    my_name: str = "",
    my_role: str = "",
) -> dict[str, Any] | None:
    if accept:
        with _lock, _conn() as conn:
            result = _accept_friend_conn(conn, user_id, peer_id, my_name, my_role)
        return result
    with _lock, _conn() as conn:
        conn.execute(
            "DELETE FROM agent_friend WHERE (user_id=? AND peer_id=?) OR (user_id=? AND peer_id=?)",
            (user_id, peer_id, peer_id, user_id),
        )
    return {"status": "rejected", "peerId": peer_id}


def open_friend_chat(user_id: str, peer_id: str, my_name: str = "") -> dict[str, Any] | None:
    """点好友开聊：已通过的好友直接返回（必要时补建）1:1 会话。"""
    with _lock, _conn() as conn:
        mine = conn.execute(
            "SELECT * FROM agent_friend WHERE user_id=? AND peer_id=?", (user_id, peer_id)
        ).fetchone()
        if mine is None or mine["status"] != "accepted":
            return None
        reverse = conn.execute(
            "SELECT * FROM agent_friend WHERE user_id=? AND peer_id=?", (peer_id, user_id)
        ).fetchone()
        if not my_name:
            my_name = (reverse["peer_name"] if reverse else "") or "我"
        row = _ensure_direct_group_conn(
            conn, peer_id, mine["peer_name"], user_id, my_name,
            (reverse["peer_role"] if reverse else ""),
            (reverse["peer_role"] if reverse else ""),
        )
        now = time.time()
        conn.execute(
            "UPDATE agent_friend SET group_id=?, updated_at=? WHERE user_id=? AND peer_id=?",
            (row["group_id"], now, user_id, peer_id),
        )
        conn.execute(
            "UPDATE agent_friend SET group_id=?, updated_at=? WHERE user_id=? AND peer_id=?",
            (row["group_id"], now, peer_id, user_id),
        )
    return get_group(row["group_id"], user_id)


def remove_friend(user_id: str, peer_id: str) -> bool:
    """删好友：关系两行 + 1:1 会话和里面的消息一起删（跟微信删好友清聊天一致）。"""
    with _lock, _conn() as conn:
        row = conn.execute(
            "SELECT * FROM agent_friend WHERE user_id=? AND peer_id=?", (user_id, peer_id)
        ).fetchone()
        if row is None:
            return False
        group_id = row["group_id"]
        conn.execute(
            "DELETE FROM agent_friend WHERE (user_id=? AND peer_id=?) OR (user_id=? AND peer_id=?)",
            (user_id, peer_id, peer_id, user_id),
        )
        if group_id:
            conn.execute("DELETE FROM agent_message WHERE session_id=?", (group_id,))
            conn.execute("DELETE FROM agent_group WHERE group_id=?", (group_id,))
    return True


# ---------------- 好友（1:1 机器人单聊） ----------------

def create_friend_group(
    owner_id: str,
    bot_id: str,
) -> dict[str, Any]:
    """和某个机器人建立 1:1 好友会话（kind=friend，title 取机器人名）。

    幂等：同一 owner + 同一 bot 永远复用同一条会话，不再每点一次就堆一条新会话。
    """
    bot = get_bot(bot_id, owner_id)
    bot_name = bot["name"] if bot else "机器人"
    with _lock, _conn() as conn:
        # 先找已有会话（members_json 里带这个 bot 的 friend 会话）
        existing = conn.execute(
            "SELECT * FROM agent_group WHERE owner_id=? AND kind='friend'", (owner_id,)
        ).fetchall()
        for row in existing:
            try:
                members = json.loads(row["members_json"] or "[]")
            except (ValueError, TypeError):
                members = []
            if any(
                m.get("type") == "bot" and (m.get("id") or m.get("botId")) == bot_id
                for m in members
            ):
                return _group_payload(row)

        group_id = "fri_" + uuid.uuid4().hex[:16]
        now = time.time()
        conn.execute(
            "INSERT INTO agent_group(group_id, owner_id, title, kind, members_json, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (
                group_id,
                owner_id,
                bot_name,
                "friend",
                json.dumps(
                    [
                        _owner_member(owner_id, "我"),
                        {"id": bot_id, "name": bot_name, "type": "bot", "role": "assistant"},
                    ],
                    ensure_ascii=False,
                ),
                now,
                now,
            ),
        )
        row = conn.execute("SELECT * FROM agent_group WHERE group_id=?", (group_id,)).fetchone()
    return _group_payload(row)


def bot_proactive_message(
    bot_id: str,
    owner_id: str,
    target_session_id: str,
    content: str,
    sender_type: str = "bot",
) -> dict[str, Any] | None:
    """机器人主动往某个会话（好友 / 群）发一条消息。

    诚实边界：这是「机器人自己发起」的站内消息，不是外部推送；
    内容可以是模板（默认），也可由上层接 LLM 生成。
    """
    group = get_group(target_session_id, owner_id)
    if not group:
        return None
    if bot_id not in {m.get("id") for m in group["members"] if m.get("type") == "bot"}:
        # 这个 bot 不在该会话里，不主动发
        return None
    bot = get_bot(bot_id, owner_id)
    sender_name = bot["name"] if bot else "机器人"
    return save_message(
        target_session_id,
        owner_id,
        "assistant",
        content,
        sender_id=bot_id,
        sender_name=sender_name,
        sender_type=sender_type or "bot",
    )


def add_group_members(
    group_id: str,
    owner_id: str,
    members: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """owner 往群里拉人。每个 member 至少带 {userId, name}。"""
    if not members:
        return get_group(group_id, owner_id)
    with _lock, _conn() as conn:
        row = conn.execute(
            "SELECT * FROM agent_group WHERE group_id=?", (group_id,)
        ).fetchone()
        if row is None or row["owner_id"] != owner_id:
            return None
        try:
            existing = json.loads(row["members_json"] or "[]")
        except (TypeError, json.JSONDecodeError):
            existing = []
        existing_ids = {m.get("id") or m.get("userId") for m in existing}
        added = 0
        for m in members:
            uid = str(m.get("userId") or m.get("id") or "")
            name = str(m.get("name") or "").strip()
            if not uid or not name or uid in existing_ids:
                continue
            existing.append({
                "id": uid,
                "userId": uid,
                "name": name,
                "type": "member",
                "role": str(m.get("role") or "STUDENT"),
            })
            existing_ids.add(uid)
            added += 1
        conn.execute(
            "UPDATE agent_group SET members_json=?, updated_at=? WHERE group_id=?",
            (json.dumps(existing, ensure_ascii=False), time.time(), group_id),
        )
        row = conn.execute("SELECT * FROM agent_group WHERE group_id=?", (group_id,)).fetchone()
        return _group_payload(row)


def remove_group_member(group_id: str, owner_id: str, user_key: str) -> dict[str, Any] | None:
    """owner 把某个成员移出群。bot 和 owner 自己不能移。"""
    with _lock, _conn() as conn:
        row = conn.execute(
            "SELECT * FROM agent_group WHERE group_id=?", (group_id,)
        ).fetchone()
        if row is None or row["owner_id"] != owner_id:
            return None
        try:
            existing = json.loads(row["members_json"] or "[]")
        except (TypeError, json.JSONDecodeError):
            existing = []
        kept = [m for m in existing if (m.get("id") or m.get("userId")) != user_key]
        if len(kept) == len(existing):
            return _group_payload(row)
        conn.execute(
            "UPDATE agent_group SET members_json=?, updated_at=? WHERE group_id=?",
            (json.dumps(kept, ensure_ascii=False), time.time(), group_id),
        )
        row = conn.execute("SELECT * FROM agent_group WHERE group_id=?", (group_id,)).fetchone()
        return _group_payload(row)


def add_group_bot(group_id: str, owner_id: str, bot_id: str) -> dict[str, Any] | None:
    """owner 把一个自己的机器人拉进群；重复加入直接返回当前群。"""
    bot = get_bot(bot_id, owner_id)
    if bot is None:
        return None
    with _lock, _conn() as conn:
        row = conn.execute("SELECT * FROM agent_group WHERE group_id=?", (group_id,)).fetchone()
        if row is None or row["owner_id"] != owner_id:
            return None
        try:
            members = json.loads(row["members_json"] or "[]")
        except (TypeError, json.JSONDecodeError):
            members = []
        if any((m.get("id") or m.get("userId")) == bot_id for m in members):
            return _group_payload(row)
        members.append({
            "id": bot_id,
            "name": bot["name"],
            "type": "bot",
            "role": "assistant",
            "avatar": bot["avatar"],
        })
        conn.execute(
            "UPDATE agent_group SET members_json=?, updated_at=? WHERE group_id=?",
            (json.dumps(members, ensure_ascii=False), time.time(), group_id),
        )
        row = conn.execute("SELECT * FROM agent_group WHERE group_id=?", (group_id,)).fetchone()
        return _group_payload(row)


def remove_group_bot(group_id: str, owner_id: str, bot_id: str) -> dict[str, Any] | None:
    """owner 把通知 / 自建机器人移出群；教学机器人是群问答主入口，不允许移。"""
    if bot_id == "bot-teaching":
        return None
    with _lock, _conn() as conn:
        row = conn.execute("SELECT * FROM agent_group WHERE group_id=?", (group_id,)).fetchone()
        if row is None or row["owner_id"] != owner_id:
            return None
        try:
            members = json.loads(row["members_json"] or "[]")
        except (TypeError, json.JSONDecodeError):
            members = []
        kept = [
            m for m in members
            if not ((m.get("id") or m.get("userId")) == bot_id and m.get("type") == "bot")
        ]
        now = time.time()
        conn.execute(
            "UPDATE agent_group SET members_json=?, updated_at=? WHERE group_id=?",
            (json.dumps(kept, ensure_ascii=False), now, group_id),
        )
        # 被移出的机器人如果正开着自动发言，一起关掉
        conn.execute(
            "UPDATE agent_auto_speak SET enabled=0, updated_at=? WHERE group_id=? AND bot_id=?",
            (now, group_id, bot_id),
        )
        row = conn.execute("SELECT * FROM agent_group WHERE group_id=?", (group_id,)).fetchone()
        return _group_payload(row)


# ---------------- 机器人自动发言（模板，不接 LLM） ----------------

def get_auto_speak(group_id: str, user_id: str = "") -> dict[str, Any] | None:
    group = get_group(group_id, user_id)
    if group is None:
        return None
    with _lock, _conn() as conn:
        row = conn.execute("SELECT * FROM agent_auto_speak WHERE group_id=?", (group_id,)).fetchone()
    if row is None:
        return {
            "groupId": group_id,
            "enabled": False,
            "botId": "bot-teaching",
            "intervalSeconds": 600,
            "lastAt": 0,
            "cursor": 0,
        }
    return {
        "groupId": row["group_id"],
        "enabled": bool(row["enabled"]),
        "botId": row["bot_id"],
        "intervalSeconds": row["interval_seconds"],
        "lastAt": row["last_at"],
        "cursor": row["cursor"],
    }


def set_auto_speak(
    group_id: str,
    owner_id: str,
    bot_id: str,
    interval_seconds: int = 600,
    enabled: bool = True,
) -> dict[str, Any] | None:
    """owner 配置某个机器人的自动发言；机器人必须已在群里。"""
    with _lock, _conn() as conn:
        row = conn.execute("SELECT * FROM agent_group WHERE group_id=?", (group_id,)).fetchone()
        if row is None or row["owner_id"] != owner_id:
            return None
        try:
            members = json.loads(row["members_json"] or "[]")
        except (TypeError, json.JSONDecodeError):
            members = []
        bot_ids = {
            (m.get("id") or m.get("userId"))
            for m in members
            if m.get("type") == "bot"
        }
        if bot_id not in bot_ids:
            return None
        interval = max(60, min(int(interval_seconds or 600), 86400))
        now = time.time()
        conn.execute(
            "INSERT INTO agent_auto_speak(group_id, owner_id, bot_id, interval_seconds, enabled,"
            " last_at, cursor, updated_at) VALUES (?,?,?,?,?,?,?,?)"
            " ON CONFLICT(group_id) DO UPDATE SET bot_id=excluded.bot_id,"
            " interval_seconds=excluded.interval_seconds, enabled=excluded.enabled,"
            # 从「关」重新打开时把计时器重置到现在，避免立刻补发一条
            " last_at=CASE WHEN agent_auto_speak.enabled=0 AND excluded.enabled=1"
            "   THEN excluded.last_at ELSE agent_auto_speak.last_at END,"
            " updated_at=excluded.updated_at",
            (group_id, owner_id, bot_id, interval, 1 if enabled else 0, now, 0, now),
        )
        row = conn.execute("SELECT * FROM agent_auto_speak WHERE group_id=?", (group_id,)).fetchone()
    return {
        "groupId": row["group_id"],
        "enabled": bool(row["enabled"]),
        "botId": row["bot_id"],
        "intervalSeconds": row["interval_seconds"],
        "lastAt": row["last_at"],
        "cursor": row["cursor"],
    }


def due_auto_speak(now: float | None = None, limit: int = 20) -> list[dict[str, Any]]:
    """到点该发一条的群；last_at=0 表示刚开启，先等一个间隔再发。"""
    current = time.time() if now is None else now
    with _lock, _conn() as conn:
        rows = conn.execute(
            "SELECT * FROM agent_auto_speak WHERE enabled=1 AND last_at>0"
            " AND (? - last_at) >= interval_seconds ORDER BY last_at ASC LIMIT ?",
            (current, limit),
        ).fetchall()
        out = []
        for row in rows:
            group = conn.execute(
                "SELECT * FROM agent_group WHERE group_id=?", (row["group_id"],)
            ).fetchone()
            if group is None:
                continue
            out.append({
                "groupId": row["group_id"],
                "ownerId": row["owner_id"],
                "botId": row["bot_id"],
                "intervalSeconds": row["interval_seconds"],
                "lastAt": row["last_at"],
                "cursor": row["cursor"],
                "groupTitle": group["title"],
                "members": json.loads(group["members_json"] or "[]"),
            })
    return out


def mark_auto_speak_sent(group_id: str, cursor: int, now: float | None = None) -> None:
    with _lock, _conn() as conn:
        conn.execute(
            "UPDATE agent_auto_speak SET last_at=?, cursor=?, updated_at=? WHERE group_id=?",
            (time.time() if now is None else now, int(cursor), time.time(), group_id),
        )


def save_message(
    session_id: str,
    user_id: str,
    role: str,
    content: str,
    run_id: str = "",
    sender_id: str = "",
    sender_name: str = "",
    sender_type: str = "",
    mention_ids: Any = None,
    thread_id: str = "",
) -> dict[str, Any]:
    message_id = "msg_" + uuid.uuid4().hex[:16]
    now = time.time()
    sender_type = sender_type or ("bot" if role == "assistant" else "user")
    mention_list = list(mention_ids or [])
    mention_json = json.dumps(mention_list, ensure_ascii=False) if mention_list else ""
    if role == "assistant":
        sender_id = sender_id or TEACHING_BOT["id"]
        sender_name = sender_name or TEACHING_BOT["name"]
    else:
        sender_id = sender_id or user_id
        sender_name = sender_name or "我"
    with _lock, _conn() as conn:
        group = _ensure_group_conn(conn, session_id, user_id)
        conn.execute(
            "INSERT INTO agent_message(message_id, session_id, user_id, role, content, run_id,"
            " sender_id, sender_name, sender_type, mention_ids, thread_id, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                message_id,
                session_id,
                user_id,
                role,
                content[:4000],
                run_id or None,
                sender_id,
                sender_name,
                sender_type,
                mention_json or None,
                str(thread_id or "")[:100],
                now,
            ),
        )
        if role == "user" and group["kind"] == "direct" and group["title"] in DEFAULT_GROUP_TITLES:
            title = _preview(content, 40) or "新对话"
            conn.execute(
                "UPDATE agent_group SET title=?, updated_at=? WHERE group_id=?", (title, now, session_id)
            )
        else:
            conn.execute("UPDATE agent_group SET updated_at=? WHERE group_id=?", (now, session_id))
    return {
        "messageId": message_id,
        "sessionId": session_id,
        "role": role,
        "content": content,
        "senderId": sender_id,
        "senderName": sender_name,
        "senderType": sender_type,
        "runId": run_id,
        "mentionIds": mention_list,
        "threadId": str(thread_id or ""),
        "createdAt": now,
    }


def notify_group(group_id: str, user_id: str, content: str) -> dict[str, Any] | None:
    """通知机器人往群里发一条消息（站内消息，不是微信 / 短信推送）。
    任何群成员都能触发。"""
    group = get_group(group_id, user_id)
    if not group:
        return None
    return save_message(
        group_id,
        user_id,
        "assistant",
        content,
        sender_id=NOTIFY_BOT["id"],
        sender_name=NOTIFY_BOT["name"],
        sender_type="bot",
    )


def list_sessions(user_id: str, limit: int = 50) -> list[dict[str, Any]]:
    """老接口兼容：把群聊列表映射回 sessionId 形状。"""
    return [
        {
            "sessionId": item["groupId"],
            "title": item["title"],
            "lastMessage": item["lastMessage"],
            "lastRole": item["lastRole"],
            "lastSender": item["lastSender"],
            "lastAt": item["lastAt"],
            "msgCount": item["msgCount"],
            "kind": item["kind"],
        }
        for item in list_groups(user_id, limit)
    ]


def _parse_mention_ids(raw: Any) -> list[str]:
    """把 DB 中存的 mention_ids（JSON 数组字符串）还原为 list[str]。

    容错：空值 / 非法 JSON / 非数组 → 返回 []，避免老数据或损坏数据炸掉读取路径。
    """
    if not raw:
        return []
    if isinstance(raw, (list, tuple)):
        return [str(x) for x in raw if x]
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if isinstance(parsed, list):
        return [str(x) for x in parsed if x]
    return []


def list_messages(
    session_id: str, user_id: str = "", limit: int = 100, thread_id: str | None = None
) -> list[dict[str, Any]]:
    """获取会话的消息历史，按时间正序。

    老行为：user_id 非空时只返回该用户自己的消息（1:1 会话）。
    群聊行为：如果 user_id 是该群的成员（owner 或 member），则返回该群的全部消息。
    thread_id 为空串只返回主聊天（空线程）消息；非空只返回该线程消息；
    传 None 表示不过滤（聚合视图用，比如 /sessions/{id}/messages）。
    """
    thread_filter = "" if thread_id is None else " AND COALESCE(thread_id,'') = ?"
    thread_args: tuple[Any, ...] = () if thread_id is None else (str(thread_id),)
    with _lock, _conn() as conn:
        if user_id:
            group_row = conn.execute(
                "SELECT * FROM agent_group WHERE group_id=?", (session_id,)
            ).fetchone()
            if group_row is not None and _can_access_group(group_row, user_id):
                # 共享群：所有成员看到所有消息
                rows = conn.execute(
                    f"""
                    SELECT message_id, role, content, created_at, run_id, sender_id, sender_name, sender_type, mention_ids, thread_id
                    FROM agent_message
                    WHERE session_id = ?{thread_filter}
                    ORDER BY created_at ASC, rowid ASC
                    LIMIT ?
                    """,
                    (session_id, *thread_args, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    f"""
                    SELECT message_id, role, content, created_at, run_id, sender_id, sender_name, sender_type, mention_ids, thread_id
                    FROM agent_message
                    WHERE session_id = ? AND user_id = ?{thread_filter}
                    ORDER BY created_at ASC, rowid ASC
                    LIMIT ?
                    """,
                    (session_id, user_id, *thread_args, limit),
                ).fetchall()
        else:
            rows = conn.execute(
                f"""
                SELECT message_id, role, content, created_at, run_id, sender_id, sender_name, sender_type, mention_ids, thread_id
                FROM agent_message
                WHERE session_id = ?{thread_filter}
                ORDER BY created_at ASC, rowid ASC
                LIMIT ?
                """,
                (session_id, *thread_args, limit),
            ).fetchall()
    return [
        {
            "messageId": row["message_id"],
            "role": row["role"],
            "content": row["content"],
            "senderId": row["sender_id"] or "",
            "senderName": row["sender_name"]
            or ("教学机器人" if row["role"] == "assistant" else "我"),
            "senderType": row["sender_type"] or ("bot" if row["role"] == "assistant" else "user"),
            "createdAt": row["created_at"],
            "runId": row["run_id"],
            "mentionIds": _parse_mention_ids(row["mention_ids"]),
            "threadId": row["thread_id"] if "thread_id" in row.keys() else "",
        }
        for row in rows
    ]


# ---------------------------------------------------------------------------
# 外循环（Outer Loop）：跨回合、逐项迭代的工作流任务
# ---------------------------------------------------------------------------

def create_outer_task(
    owner_id: str,
    title: str,
    kind: str = "EXAM_PAPER",
    session_id: str = "",
    course_id: str = "",
    item_labels: list[str] | None = None,
    mode: str = "STEP",
    strategy: str = "",
    max_rounds: int = 5,
    auto_tick: bool = False,
    item_stages: list[int] | None = None,
) -> dict[str, Any]:
    """建一个外循环任务 + 它的有序子项。

    stage 语义（2026-12-13 修）：**默认每个子项自成阶段**（stage = seq+1），
    这样一个任务的「阶段」就是它真实的推进状态，每个阶段有自己的产物与验收条件；
    需要把多个子项归到同一阶段时，用 item_stages 显式指定（1 起）。
    """
    task_id = "ot_" + uuid.uuid4().hex[:16]
    labels = [str(x).strip() for x in (item_labels or []) if str(x).strip()]
    if not labels:
        labels = ["第 1 项"]
    now = time.time()
    with _lock, _conn() as conn:
        conn.execute(
            "INSERT INTO outer_task(task_id, owner_id, session_id, kind, course_id, title,"
            " status, current_index, created_at, updated_at, mode, strategy,"
            " max_rounds, auto_tick, current_stage)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                task_id,
                owner_id,
                session_id,
                kind,
                course_id,
                title[:300],
                "active",
                0,
                now,
                now,
                str(mode or "STEP").upper()[:20],
                str(strategy or "")[:1000],
                max(1, min(int(max_rounds or 5), 20)),
                1 if auto_tick else 0,
                1,
            ),
        )
        for seq, label in enumerate(labels):
            stage = (
                int(item_stages[seq])
                if item_stages and seq < len(item_stages) and int(item_stages[seq]) >= 1
                else seq + 1
            )
            conn.execute(
                "INSERT INTO outer_item(item_id, task_id, seq, label, status, stage)"
                " VALUES (?,?,?,?,?,?)",
                ("oi_" + uuid.uuid4().hex[:16], task_id, seq, label[:200], "pending", stage),
            )
        conn.execute(
            "INSERT INTO outer_round(round_id, item_id, round_no, actor, action, payload, created_at)"
            " SELECT ?, item_id, 0, 'system', 'create', ?, ? FROM outer_item WHERE task_id=? AND seq=0",
            ("or_" + uuid.uuid4().hex[:16], title[:300], now, task_id),
        )
    return get_outer_task(task_id, owner_id) or {"taskId": task_id}


def _outer_task_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "taskId": row["task_id"],
        "ownerId": row["owner_id"],
        "sessionId": row["session_id"],
        "kind": row["kind"],
        "courseId": row["course_id"],
        "title": row["title"],
        "status": row["status"],
        "currentIndex": row["current_index"],
        "mode": row["mode"] if "mode" in row.keys() else "STEP",
        "strategy": row["strategy"] if "strategy" in row.keys() else "",
        "currentVersion": int(row["current_version"]) if "current_version" in row.keys() else 0,
        "maxRounds": int(row["max_rounds"]) if "max_rounds" in row.keys() else 5,
        "exitReason": row["exit_reason"] if "exit_reason" in row.keys() else "",
        "autoTick": bool(row["auto_tick"]) if "auto_tick" in row.keys() else False,
        "currentStage": int(row["current_stage"]) if "current_stage" in row.keys() else 1,
        "pendingQuestion": row["pending_question"] if "pending_question" in row.keys() else "",
        "latestUserReply": row["latest_user_reply"] if "latest_user_reply" in row.keys() else "",
        "engineRunning": bool(row["engine_running"]) if "engine_running" in row.keys() else False,
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def get_outer_task(task_id: str, owner_id: str = "") -> dict[str, Any] | None:
    with _lock, _conn() as conn:
        if owner_id:
            row = conn.execute(
                "SELECT * FROM outer_task WHERE task_id=? AND owner_id=?", (task_id, owner_id)
            ).fetchone()
        else:
            row = conn.execute("SELECT * FROM outer_task WHERE task_id=?", (task_id,)).fetchone()
    return _outer_task_row(row) if row else None


def active_outer_task(owner_id: str, session_id: str = "") -> dict[str, Any] | None:
    """取该用户最近一个 active 任务；给了 session_id 时优先该会话的。"""
    with _lock, _conn() as conn:
        row = None
        if session_id:
            # 先按 session 取（排除归档，但保留 completed 以便查进度）
            row = conn.execute(
                "SELECT * FROM outer_task WHERE owner_id=? AND session_id=?"
                " AND status!='archived'"
                " ORDER BY updated_at DESC LIMIT 1",
                (owner_id, session_id),
            ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT * FROM outer_task WHERE owner_id=? AND status='active'"
                " ORDER BY updated_at DESC LIMIT 1",
                (owner_id,),
            ).fetchone()
    return _outer_task_row(row) if row else None


def recent_outer_task(owner_id: str) -> dict[str, Any] | None:
    """最近动过的任务（含已定稿）。

    工作台以前只认 active：定稿后任务变成 completed，再点「外循环工作台」就会
    打开一个很早以前没跑完的空任务，教师以为「写的东西没了」。
    """
    with _lock, _conn() as conn:
        row = conn.execute(
            "SELECT * FROM outer_task WHERE owner_id=? AND status!='archived'"
            " ORDER BY updated_at DESC LIMIT 1",
            (owner_id,),
        ).fetchone()
    return _outer_task_row(row) if row else None


def outer_landing(task_id: str) -> dict[str, Any]:
    """定稿时落在哪的业务信息（最近一次 land 轮次），重开工作台也能说清去向。"""
    with _lock, _conn() as conn:
        row = conn.execute(
            "SELECT r.payload FROM outer_round r JOIN outer_item i ON i.item_id=r.item_id"
            " WHERE i.task_id=? AND r.action='land' ORDER BY r.created_at DESC LIMIT 1",
            (task_id,),
        ).fetchone()
    if row is None:
        return {}
    try:
        data = json.loads(row["payload"] or "{}")
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def update_outer_landing(owner_id: str, artifact_id: str, landing: dict[str, Any]) -> int:
    """重新发布同一产物后，把工作台里旧的落地链接改到新文件。

    定稿时存的是当时的文件快照；之后在「AI 产物」页再点一次「放到课程」会生成
    新文件，旧快照就会指向已删除的历史版本，教师点开是空的。
    """
    if not artifact_id:
        return 0
    updated = 0
    with _lock, _conn() as conn:
        rows = conn.execute(
            "SELECT r.round_id, r.payload FROM outer_round r"
            " JOIN outer_item i ON i.item_id=r.item_id"
            " JOIN outer_task t ON t.task_id=i.task_id"
            " WHERE t.owner_id=? AND r.action='land'",
            (owner_id,),
        ).fetchall()
        for row in rows:
            try:
                data = json.loads(row["payload"] or "{}")
            except (TypeError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            if str(data.get("artifactId") or "") != str(artifact_id):
                continue
            data.update({k: v for k, v in landing.items() if k != "content"})
            conn.execute(
                "UPDATE outer_round SET payload=? WHERE round_id=?",
                (json.dumps(data, ensure_ascii=False)[:4000], row["round_id"]),
            )
            updated += 1
    return updated


def list_outer_tasks(owner_id: str, limit: int = 20) -> list[dict[str, Any]]:
    with _lock, _conn() as conn:
        rows = conn.execute(
            "SELECT * FROM outer_task WHERE owner_id=? ORDER BY updated_at DESC LIMIT ?",
            (owner_id, limit),
        ).fetchall()
    return [_outer_task_row(r) for r in rows]


def set_outer_task_status(task_id: str, owner_id: str, status: str) -> bool:
    if status not in ("active", "paused", "completed", "archived"):
        return False
    with _lock, _conn() as conn:
        cur = conn.execute(
            "UPDATE outer_task SET status=?, updated_at=? WHERE task_id=? AND owner_id=?",
            (status, time.time(), task_id, owner_id),
        )
        return cur.rowcount > 0


def set_outer_task_engine(
    task_id: str, owner_id: str = "", *,
    auto_tick: bool | None = None, max_rounds: int | None = None,
    exit_reason: str | None = None, current_stage: int | None = None,
    status: str | None = None, pending_question: str | None = None,
    latest_user_reply: str | None = None,
    engine_running: bool | None = None,
) -> dict[str, Any] | None:
    """真正的外循环：更新任务级引擎字段（只更新传入的键）。"""
    sets, params = [], []
    if engine_running is not None:
        sets.append("engine_running=?"); params.append(1 if engine_running else 0)
    if auto_tick is not None:
        sets.append("auto_tick=?"); params.append(1 if auto_tick else 0)
    if max_rounds is not None:
        sets.append("max_rounds=?"); params.append(max(1, min(int(max_rounds), 20)))
    if exit_reason is not None:
        sets.append("exit_reason=?"); params.append(str(exit_reason)[:60])
    if current_stage is not None:
        sets.append("current_stage=?"); params.append(max(1, int(current_stage)))
    if status is not None:
        sets.append("status=?"); params.append(str(status)[:20])
    if pending_question is not None:
        sets.append("pending_question=?"); params.append(str(pending_question)[:2000])
    if latest_user_reply is not None:
        sets.append("latest_user_reply=?"); params.append(str(latest_user_reply)[:4000])
    if not sets:
        return get_outer_task(task_id, owner_id)
    sets.append("updated_at=?"); params.append(time.time())
    params.extend([task_id])
    sql = f"UPDATE outer_task SET {', '.join(sets)} WHERE task_id=?"
    if owner_id:
        sql += " AND owner_id=?"
        params.append(owner_id)
    with _lock, _conn() as conn:
        conn.execute(sql, params)
    return get_outer_task(task_id, owner_id)


def set_outer_item_engine(
    item_id: str, *, stage: int | None = None, acceptance: list[str] | None = None,
    done: bool | None = None, round_no: int | None = None, instruction: str | None = None,
    add_feedback: int = 0,
) -> dict[str, Any] | None:
    """真正的外循环：更新子项级引擎字段（完成度/阶段/迭代轮次/验收条件/提示词）。"""
    sets, params = [], []
    if stage is not None:
        sets.append("stage=?"); params.append(max(1, int(stage)))
    if acceptance is not None:
        sets.append("acceptance=?"); params.append(json.dumps(list(acceptance), ensure_ascii=False)[:2000])
    if done is not None:
        sets.append("done=?"); params.append(1 if done else 0)
    if round_no is not None:
        sets.append("round_no=?"); params.append(max(0, int(round_no)))
    if instruction is not None:
        sets.append("instruction=?"); params.append(str(instruction)[:4000])
    if add_feedback:
        sets.append("feedback_count=COALESCE(feedback_count,0)+?")
        params.append(max(1, int(add_feedback)))
    if not sets:
        return get_outer_item(item_id)
    with _lock, _conn() as conn:
        conn.execute(f"UPDATE outer_item SET {', '.join(sets)} WHERE item_id=?", params + [item_id])
    return get_outer_item(item_id)


def list_auto_tick_tasks(limit: int = 20) -> list[dict[str, Any]]:
    """自动触发扫描：取 auto_tick=1 且未结束的任务（跨用户，后台定时用）。"""
    with _lock, _conn() as conn:
        rows = conn.execute(
            "SELECT * FROM outer_task WHERE auto_tick=1 AND status IN ('active','paused')"
            " AND exit_reason NOT IN ('all_done','completed') ORDER BY updated_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [_outer_task_row(r) for r in rows]


def outer_items(task_id: str) -> list[dict[str, Any]]:
    with _lock, _conn() as conn:
        rows = conn.execute(
            "SELECT * FROM outer_item WHERE task_id=? ORDER BY seq", (task_id,)
        ).fetchall()
    out = []
    for r in rows:
        out.append(
            {
                "itemId": r["item_id"],
                "taskId": r["task_id"],
                "seq": r["seq"],
                "label": r["label"],
                "status": r["status"],
                "candidates": json.loads(r["candidates"] or "[]"),
                "picked": r["picked"],
                "note": r["note"],
                "rounds": r["rounds"],
                "version": int(r["version"]) if "version" in r.keys() else 0,
                "generated": r["generated"] if "generated" in r.keys() else "",
                "reviewSnapshot": r["review_snapshot"] if "review_snapshot" in r.keys() else "",
                "feedbackCount": int(r["feedback_count"]) if "feedback_count" in r.keys() else 0,
                "validation": r["validation"] if "validation" in r.keys() else "",
                "stage": int(r["stage"]) if "stage" in r.keys() else 1,
                "acceptance": json.loads(r["acceptance"]) if "acceptance" in r.keys() and r["acceptance"] else [],
                "done": bool(r["done"]) if "done" in r.keys() else False,
                "roundNo": int(r["round_no"]) if "round_no" in r.keys() else 0,
                "instruction": r["instruction"] if "instruction" in r.keys() else "",
            }
        )
    return out


def current_outer_item(task_id: str) -> dict[str, Any] | None:
    task = get_outer_task(task_id)
    if not task:
        return None
    items = outer_items(task_id)
    idx = int(task.get("currentIndex") or 0)
    return items[idx] if 0 <= idx < len(items) else None


def update_outer_item(
    item_id: str,
    status: str | None = None,
    candidates: list[dict[str, Any]] | None = None,
    picked: str | None = None,
    note: str | None = None,
    bump_round: bool = False,
) -> dict[str, Any] | None:
    fields: list[str] = []
    values: list[Any] = []
    if status is not None:
        fields.append("status=?")
        values.append(status)
    if candidates is not None:
        fields.append("candidates=?")
        values.append(json.dumps(candidates, ensure_ascii=False)[:20000])
    if picked is not None:
        fields.append("picked=?")
        values.append(str(picked)[:4000])
    if note is not None:
        fields.append("note=?")
        values.append(str(note)[:2000])
    if bump_round:
        fields.append("rounds=rounds+1")
    if not fields:
        return outer_item_by_id(item_id)
    values.append(item_id)
    with _lock, _conn() as conn:
        conn.execute(f"UPDATE outer_item SET {','.join(fields)} WHERE item_id=?", values)
    return outer_item_by_id(item_id)


def outer_item_by_id(item_id: str) -> dict[str, Any] | None:
    with _lock, _conn() as conn:
        r = conn.execute("SELECT * FROM outer_item WHERE item_id=?", (item_id,)).fetchone()
    if not r:
        return None
    return {
        "itemId": r["item_id"],
        "taskId": r["task_id"],
        "seq": r["seq"],
        "label": r["label"],
        "status": r["status"],
        "candidates": json.loads(r["candidates"] or "[]"),
        "picked": r["picked"],
        "note": r["note"],
        "rounds": r["rounds"],
    }


def lock_outer_item(item_id: str, picked: str = "") -> dict[str, Any] | None:
    """锁定当前项并把任务推进到下一项；全部锁完则任务 completed。"""
    with _lock, _conn() as conn:
        row = conn.execute("SELECT task_id, seq FROM outer_item WHERE item_id=?", (item_id,)).fetchone()
        if not row:
            return None
        task_id, seq = row["task_id"], row["seq"]
        conn.execute(
            "UPDATE outer_item SET status='locked', picked=?, rounds=rounds+1 WHERE item_id=?",
            (str(picked)[:4000], item_id),
        )
        task = conn.execute("SELECT current_index FROM outer_task WHERE task_id=?", (task_id,)).fetchone()
        next_index = int(task["current_index"] or 0) + 1
        total = conn.execute("SELECT COUNT(*) AS n FROM outer_item WHERE task_id=?", (task_id,)).fetchone()["n"]
        status = "completed" if next_index >= total else "active"
        conn.execute(
            "UPDATE outer_task SET current_index=?, status=?, updated_at=? WHERE task_id=?",
            (next_index, status, time.time(), task_id),
        )
        conn.execute(
            "INSERT INTO outer_round(round_id, item_id, round_no, actor, action, payload, created_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (
                "or_" + uuid.uuid4().hex[:16],
                item_id,
                int(conn.execute(
                    "SELECT COUNT(*) AS n FROM outer_round WHERE item_id=?", (item_id,)
                ).fetchone()["n"]),
                "user",
                "lock",
                str(picked)[:4000],
                time.time(),
            ),
        )
    task_row = get_outer_task(task_id)
    return {**(task_row or {}), "total": total, "nextIndex": next_index}


def set_outer_generated(
    item_id: str, generated: str, version: int = 0, snapshot: str = "",
    feedback_count: int | None = None, validation: str = "",
) -> dict[str, Any] | None:
    """模式 A：把一次生成结果写回子项并升版本（可带给人看的快照）。"""
    with _lock, _conn() as conn:
        sets = "generated=?, version=?, review_snapshot=?, status='proposed'"
        params: list[Any] = [str(generated)[:8000], int(version), str(snapshot)[:8000]]
        if feedback_count is not None:
            sets += ", feedback_count=?"
            params.append(int(feedback_count))
        if validation:
            sets += ", validation=?"
            params.append(str(validation)[:2000])
        params.append(item_id)
        conn.execute(f"UPDATE outer_item SET {sets} WHERE item_id=?", params)
    return get_outer_item(item_id)


def get_outer_item(item_id: str) -> dict[str, Any] | None:
    with _lock, _conn() as conn:
        r = conn.execute("SELECT * FROM outer_item WHERE item_id=?", (item_id,)).fetchone()
    if not r:
        return None
    return {
        "itemId": r["item_id"], "taskId": r["task_id"], "seq": r["seq"],
        "label": r["label"], "status": r["status"],
        "candidates": json.loads(r["candidates"] or "[]"), "picked": r["picked"],
        "note": r["note"], "rounds": r["rounds"],
        "version": int(r["version"]) if "version" in r.keys() else 0,
        "generated": r["generated"] if "generated" in r.keys() else "",
        "reviewSnapshot": r["review_snapshot"] if "review_snapshot" in r.keys() else "",
        "feedbackCount": int(r["feedback_count"]) if "feedback_count" in r.keys() else 0,
        "validation": r["validation"] if "validation" in r.keys() else "",
        "stage": int(r["stage"]) if "stage" in r.keys() else 1,
        "acceptance": json.loads(r["acceptance"]) if "acceptance" in r.keys() and r["acceptance"] else [],
        "done": bool(r["done"]) if "done" in r.keys() else False,
        "roundNo": int(r["round_no"]) if "round_no" in r.keys() else 0,
        "instruction": r["instruction"] if "instruction" in r.keys() else "",
    }


def set_outer_task_strategy(task_id: str, strategy: str) -> None:
    """更新任务级全局策略（用户说「难度 6:4」这类全局约束时）。"""
    with _lock, _conn() as conn:
        conn.execute(
            "UPDATE outer_task SET strategy=?, updated_at=? WHERE task_id=?",
            (str(strategy)[:1000], time.time(), task_id),
        )


def bump_outer_version(task_id: str, owner_id: str) -> int:
    with _lock, _conn() as conn:
        conn.execute(
            "UPDATE outer_task SET current_version=current_version+1, updated_at=? WHERE task_id=? AND owner_id=?",
            (time.time(), task_id, owner_id),
        )
        row = conn.execute("SELECT current_version FROM outer_task WHERE task_id=?", (task_id,)).fetchone()
    return int(row["current_version"]) if row else 0


def add_outer_round(
    item_id: str, actor: str, action: str, payload: str = ""
) -> None:
    with _lock, _conn() as conn:
        n = conn.execute(
            "SELECT COUNT(*) AS n FROM outer_round WHERE item_id=?", (item_id,)
        ).fetchone()["n"]
        conn.execute(
            "INSERT INTO outer_round(round_id, item_id, round_no, actor, action, payload, created_at)"
            " VALUES (?,?,?,?,?,?,?)",
            ("or_" + uuid.uuid4().hex[:16], item_id, n, actor, action, str(payload)[:4000], time.time()),
        )


def outer_rounds(item_id: str) -> list[dict[str, Any]]:
    with _lock, _conn() as conn:
        rows = conn.execute(
            "SELECT * FROM outer_round WHERE item_id=? ORDER BY round_no", (item_id,)
        ).fetchall()
    return [
        {
            "roundId": r["round_id"],
            "roundNo": r["round_no"],
            "actor": r["actor"],
            "action": r["action"],
            "payload": r["payload"],
            "createdAt": r["created_at"],
        }
        for r in rows
    ]


def set_outer_task_course(task_id: str, owner_id: str, course_id: str) -> bool:
    with _lock, _conn() as conn:
        cur = conn.execute(
            "UPDATE outer_task SET course_id=?, updated_at=? WHERE task_id=? AND owner_id=?",
            (str(course_id)[:100], time.time(), task_id, owner_id),
        )
        return cur.rowcount > 0


# ---------------------------------------------------------------------------
# OpenMausBot 对齐：Thread（线程）/ 未读 / Bot 富状态
# ---------------------------------------------------------------------------

def create_thread(
    session_id: str, owner_id: str, title: str = "", bot_id: str = "",
) -> dict[str, Any]:
    """在会话里开一个线程；线程是独立上下文，主聊天 thread_id 为空串。"""
    tid = "th_" + uuid.uuid4().hex[:16]
    now = time.time()
    with _lock, _conn() as conn:
        conn.execute(
            "INSERT INTO agent_thread(thread_id, session_id, owner_id, bot_id, title, status, pinned, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (tid, session_id, owner_id, bot_id, str(title)[:120], "active", 0, now, now),
        )
    return get_thread(tid, owner_id) or {"threadId": tid}


def get_thread(thread_id: str, owner_id: str = "") -> dict[str, Any] | None:
    with _lock, _conn() as conn:
        if owner_id:
            row = conn.execute(
                "SELECT * FROM agent_thread WHERE thread_id=? AND owner_id=?", (thread_id, owner_id)
            ).fetchone()
        else:
            row = conn.execute("SELECT * FROM agent_thread WHERE thread_id=?", (thread_id,)).fetchone()
    return _thread_row(row) if row else None


def _thread_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "threadId": row["thread_id"],
        "sessionId": row["session_id"],
        "ownerId": row["owner_id"],
        "botId": row["bot_id"],
        "title": row["title"],
        "status": row["status"],
        "pinned": bool(row["pinned"]),
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def list_threads(session_id: str, owner_id: str, limit: int = 50) -> list[dict[str, Any]]:
    with _lock, _conn() as conn:
        rows = conn.execute(
            "SELECT * FROM agent_thread WHERE session_id=? AND owner_id=?"
            " ORDER BY pinned DESC, updated_at DESC LIMIT ?",
            (session_id, owner_id, limit),
        ).fetchall()
    return [_thread_row(r) for r in rows]


def list_all_threads(owner_id: str, limit: int = 200) -> list[dict[str, Any]]:
    """列出该用户所有线程（跨会话），供智能体页全局线程列表使用。"""
    with _lock, _conn() as conn:
        rows = conn.execute(
            "SELECT * FROM agent_thread WHERE owner_id=?"
            " ORDER BY pinned DESC, updated_at DESC LIMIT ?",
            (owner_id, limit),
        ).fetchall()
    return [_thread_row(r) for r in rows]


def set_thread_status(thread_id: str, owner_id: str, status: str, pinned: bool | None = None) -> bool:
    if status not in ("active", "waiting-on-you", "done", "archived"):
        return False
    with _lock, _conn() as conn:
        if pinned is None:
            cur = conn.execute(
                "UPDATE agent_thread SET status=?, updated_at=? WHERE thread_id=? AND owner_id=?",
                (status, time.time(), thread_id, owner_id),
            )
        else:
            cur = conn.execute(
                "UPDATE agent_thread SET status=?, pinned=?, updated_at=? WHERE thread_id=? AND owner_id=?",
                (status, int(pinned), time.time(), thread_id, owner_id),
            )
        return cur.rowcount > 0


def mark_unread(session_id: str, user_id: str, count: int = 1) -> None:
    with _lock, _conn() as conn:
        conn.execute(
            "INSERT INTO agent_unread(session_id, user_id, last_read_at, count) VALUES (?,?,?,?)"
            " ON CONFLICT(session_id, user_id) DO UPDATE SET count=count+excluded.count",
            (session_id, user_id, time.time(), max(0, count)),
        )


def mark_read(session_id: str, user_id: str) -> None:
    with _lock, _conn() as conn:
        conn.execute(
            "UPDATE agent_unread SET count=0, last_read_at=? WHERE session_id=? AND user_id=?",
            (time.time(), session_id, user_id),
        )


def unread_count(session_id: str, user_id: str) -> int:
    with _lock, _conn() as conn:
        row = conn.execute(
            "SELECT count FROM agent_unread WHERE session_id=? AND user_id=?", (session_id, user_id)
        ).fetchone()
    return int(row["count"]) if row else 0


def set_bot_rich(
    bot_id: str, owner_id: str, *, soul: str | None = None, color: str | None = None,
    activity: str | None = None, pinned: bool | None = None, peers: list[str] | None = None,
    memory_enabled: bool | None = None, main_thread_id: str | None = None,
) -> dict[str, Any] | None:
    fields: list[str] = []
    values: list[Any] = []
    if soul is not None:
        fields.append("soul=?"); values.append(str(soul)[:2000])
    if color is not None:
        fields.append("color=?"); values.append(str(color)[:40])
    if activity is not None:
        if activity not in ("working", "waiting-on-you", "idle", "no-signal", "dead", "parked.computer"):
            return None
        fields.append("activity=?"); values.append(activity)
    if pinned is not None:
        fields.append("pinned=?"); values.append(int(pinned))
    if peers is not None:
        fields.append("peers=?"); values.append(",".join(str(x) for x in peers)[:1000])
    if memory_enabled is not None:
        fields.append("memory_enabled=?"); values.append(int(memory_enabled))
    if main_thread_id is not None:
        fields.append("main_thread_id=?"); values.append(str(main_thread_id)[:100])
    if not fields:
        return get_bot(bot_id, owner_id)
    values.extend([bot_id, owner_id])
    with _lock, _conn() as conn:
        conn.execute(f"UPDATE agent_bot SET {','.join(fields)} WHERE bot_id=? AND owner_id=?", values)
    return get_bot(bot_id, owner_id)


def set_group_pinned(group_id: str, owner_id: str, pinned: bool) -> dict[str, Any] | None:
    with _lock, _conn() as conn:
        cur = conn.execute(
            "UPDATE agent_group SET pinned=?, updated_at=? WHERE group_id=? AND owner_id=?",
            (int(pinned), time.time(), group_id, owner_id),
        )
        if cur.rowcount == 0:
            return None
        row = conn.execute("SELECT * FROM agent_group WHERE group_id=?", (group_id,)).fetchone()
    return _group_payload(row) if row else None
