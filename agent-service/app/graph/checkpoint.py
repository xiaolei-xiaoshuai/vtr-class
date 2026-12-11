"""LangGraph checkpointer 的 SQLite 实现（本机开发用）。

为什么不用 `langgraph-checkpoint-sqlite`：没装，而且我们要做两件额外的事：

1. **脱敏**：state 里有 VTR JWT（`token`）和流式回调（`emit`），这两样都不能落到
   磁盘里。写检查点前统一清空；
2. **按 run 隔离**：每次运行用自己的 `thread_id`（= run_id），确认轮和恢复轮都不会
   串到别的会话状态。

实现方式是继承 `InMemorySaver`：内存里的读写逻辑不变，只是 `put` / `put_writes` 时
写穿到 SQLite，`get_tuple` / `list` 时按需把某个 thread 回填进内存。
"""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterator, Sequence

from langgraph.checkpoint.base import (
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    copy_checkpoint,
    get_checkpoint_metadata,
)
from langgraph.checkpoint.memory import InMemorySaver

from app.config import DB_PATH

_SCHEMA = """
CREATE TABLE IF NOT EXISTS graph_checkpoint (
  thread_id       TEXT NOT NULL,
  checkpoint_ns   TEXT NOT NULL,
  checkpoint_id   TEXT NOT NULL,
  parent_id       TEXT,
  checkpoint_type TEXT,
  checkpoint_blob BLOB,
  metadata_type   TEXT,
  metadata_blob   BLOB,
  created_at      REAL NOT NULL,
  PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
);
CREATE TABLE IF NOT EXISTS graph_checkpoint_blob (
  thread_id     TEXT NOT NULL,
  checkpoint_ns TEXT NOT NULL,
  channel       TEXT NOT NULL,
  version       TEXT NOT NULL,
  value_type    TEXT,
  value_blob    BLOB,
  PRIMARY KEY (thread_id, checkpoint_ns, channel, version)
);
CREATE TABLE IF NOT EXISTS graph_checkpoint_write (
  thread_id     TEXT NOT NULL,
  checkpoint_ns TEXT NOT NULL,
  checkpoint_id TEXT NOT NULL,
  task_id       TEXT NOT NULL,
  idx           INTEGER NOT NULL,
  channel       TEXT NOT NULL,
  value_type    TEXT,
  value_blob    BLOB,
  task_path     TEXT,
  PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
);
"""

REDACTED_KEYS = ("token", "emit")


class SqliteCheckpointSaver(InMemorySaver):
    """把 LangGraph 的检查点持久化到本机 SQLite，并脱敏 JWT / 回调。"""

    def __init__(self, path: Path | None = None) -> None:
        super().__init__()
        self.path = Path(path or DB_PATH)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._loaded: set[str] = set()
        with self._db() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(_SCHEMA)

    # ------------------------------------------------------------------ 基础
    def _db(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=15, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _ensure_loaded(self, thread_id: str) -> None:
        if thread_id in self._loaded:
            return
        with self._lock, self._db() as conn:
            checkpoints = conn.execute(
                "SELECT * FROM graph_checkpoint WHERE thread_id=?", (thread_id,)
            ).fetchall()
            blobs = conn.execute(
                "SELECT * FROM graph_checkpoint_blob WHERE thread_id=?", (thread_id,)
            ).fetchall()
            writes = conn.execute(
                "SELECT * FROM graph_checkpoint_write WHERE thread_id=?", (thread_id,)
            ).fetchall()
            for row in blobs:
                self.blobs[(thread_id, row["checkpoint_ns"], row["channel"], row["version"])] = (
                    row["value_type"],
                    row["value_blob"],
                )
            for row in checkpoints:
                self.storage[thread_id][row["checkpoint_ns"]][row["checkpoint_id"]] = (
                    (row["checkpoint_type"], row["checkpoint_blob"]),
                    (row["metadata_type"], row["metadata_blob"]),
                    row["parent_id"],
                )
            for row in writes:
                self.writes[(thread_id, row["checkpoint_ns"], row["checkpoint_id"])][
                    (row["task_id"], int(row["idx"]))
                ] = (row["task_id"], row["channel"], (row["value_type"], row["value_blob"]), row["task_path"] or "")
        self._loaded.add(thread_id)

    # ------------------------------------------------------------- 脱敏写入
    @staticmethod
    def _clean(value: Any, depth: int = 0) -> Any:
        """递归清掉 JWT / 回调和不可序列化的函数。

        LangGraph 的 `__start__` 通道会把整份输入 state（含 emit 回调）原样带进来，
        所以只清顶层是不够的。
        """
        if depth > 8:
            return value
        if callable(value):
            return None
        if isinstance(value, dict):
            return {
                key: SqliteCheckpointSaver._clean(item, depth + 1)
                for key, item in value.items()
                if key not in REDACTED_KEYS
            }
        if isinstance(value, list):
            return [SqliteCheckpointSaver._clean(item, depth + 1) for item in value]
        if isinstance(value, tuple):
            return tuple(SqliteCheckpointSaver._clean(item, depth + 1) for item in value)
        return value

    @classmethod
    def _redact(cls, checkpoint: Checkpoint) -> Checkpoint:
        copy = copy_checkpoint(checkpoint)
        values = dict(copy.get("channel_values") or {})
        # 直接移除而不是置空：InMemorySaver 对缺失的通道存 "empty"，读回来就没有这个键
        for key in REDACTED_KEYS:
            values.pop(key, None)
        copy["channel_values"] = {key: cls._clean(value) for key, value in values.items()}
        return copy

    def put(
        self,
        config: Any,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> Any:
        thread_id = config["configurable"]["thread_id"]
        checkpoint_ns = config["configurable"].get("checkpoint_ns", "")
        self._ensure_loaded(thread_id)
        safe = self._redact(checkpoint)
        result = super().put(config, safe, metadata, new_versions)

        stored = self.storage[thread_id][checkpoint_ns][safe["id"]]
        meta = get_checkpoint_metadata(config, metadata)
        with self._lock, self._db() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO graph_checkpoint(thread_id, checkpoint_ns, checkpoint_id,"
                " parent_id, checkpoint_type, checkpoint_blob, metadata_type, metadata_blob, created_at)"
                " VALUES (?,?,?,?,?,?,?,?, strftime('%s','now'))",
                (
                    thread_id,
                    checkpoint_ns,
                    safe["id"],
                    config["configurable"].get("checkpoint_id"),
                    stored[0][0],
                    stored[0][1],
                    stored[1][0],
                    stored[1][1],
                ),
            )
            for channel, version in new_versions.items():
                entry = self.blobs.get((thread_id, checkpoint_ns, channel, version))
                if entry is None:
                    continue
                conn.execute(
                    "INSERT OR REPLACE INTO graph_checkpoint_blob(thread_id, checkpoint_ns, channel,"
                    " version, value_type, value_blob) VALUES (?,?,?,?,?,?)",
                    (thread_id, checkpoint_ns, channel, str(version), entry[0], entry[1]),
                )
        # metadata 只用于调试：把原始 metadata 也塞进内存（InMemorySaver 已经存了）
        _ = meta
        return result

    def put_writes(
        self,
        config: Any,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        thread_id = config["configurable"]["thread_id"]
        checkpoint_ns = config["configurable"].get("checkpoint_ns", "")
        checkpoint_id = config["configurable"].get("checkpoint_id")
        # 回调 / JWT 不能进 pending writes（msgpack 序列化函数会直接报错）
        writes = tuple(
            (channel, self._clean(value))
            for channel, value in writes
            if channel not in REDACTED_KEYS
        )
        super().put_writes(config, writes, task_id, task_path)
        if not checkpoint_id:
            return
        with self._lock, self._db() as conn:
            for key, entry in self.writes[(thread_id, checkpoint_ns, checkpoint_id)].items():
                if entry[0] != task_id:
                    continue
                conn.execute(
                    "INSERT OR REPLACE INTO graph_checkpoint_write(thread_id, checkpoint_ns,"
                    " checkpoint_id, task_id, idx, channel, value_type, value_blob, task_path)"
                    " VALUES (?,?,?,?,?,?,?,?,?)",
                    (
                        thread_id,
                        checkpoint_ns,
                        checkpoint_id,
                        entry[0],
                        int(key[1]),
                        entry[1],
                        entry[2][0],
                        entry[2][1],
                        entry[3],
                    ),
                )

    # ------------------------------------------------------------------ 读取
    def get_tuple(self, config: Any) -> CheckpointTuple | None:
        self._ensure_loaded(config["configurable"]["thread_id"])
        return super().get_tuple(config)

    def list(self, config: Any = None, **kwargs: Any) -> Iterator[CheckpointTuple]:
        if config is not None:
            self._ensure_loaded(config["configurable"]["thread_id"])
        else:
            with self._lock, self._db() as conn:
                rows = conn.execute("SELECT DISTINCT thread_id FROM graph_checkpoint").fetchall()
            for row in rows:
                self._ensure_loaded(row["thread_id"])
        return super().list(config, **kwargs)

    def delete_thread(self, thread_id: str) -> None:
        super().delete_thread(thread_id)
        self._loaded.discard(thread_id)
        with self._lock, self._db() as conn:
            for table in ("graph_checkpoint", "graph_checkpoint_blob", "graph_checkpoint_write"):
                conn.execute(f"DELETE FROM {table} WHERE thread_id=?", (thread_id,))

    # ---------------------------------------------------------------- 调试用
    def latest_values(self, thread_id: str) -> dict[str, Any] | None:
        """取某个 thread 最近一次检查点的 state（已脱敏）。"""
        self._ensure_loaded(thread_id)
        config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
        item = super().get_tuple(config)
        return dict(item.checkpoint.get("channel_values") or {}) if item else None

    def history(self, thread_id: str, limit: int = 20) -> list[dict[str, Any]]:
        self._ensure_loaded(thread_id)
        config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
        items = list(super().list(config, limit=limit))
        result: list[dict[str, Any]] = []
        for item in items:
            values = item.checkpoint.get("channel_values") or {}
            result.append(
                {
                    "checkpointId": item.checkpoint.get("id"),
                    "step": (item.metadata or {}).get("step"),
                    "source": (item.metadata or {}).get("source"),
                    "status": values.get("status"),
                    "reply": (values.get("reply") or "")[:200],
                }
            )
        return result


_saver: BaseCheckpointSaver | None = None


def get_checkpointer() -> BaseCheckpointSaver:
    global _saver
    if _saver is None:
        _saver = SqliteCheckpointSaver()
    return _saver
