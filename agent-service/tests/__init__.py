"""测试包：把 SQLite 落在临时目录，避免测试写入污染本机 data/agent.db。

用 `python -m unittest discover -s tests -t .` 运行时会先导入本模块，
因此环境变量在任何 app 模块导入之前生效。
"""
from __future__ import annotations

import os
import tempfile

if not os.getenv("AGENT_DATA_DIR"):
    os.environ["AGENT_DATA_DIR"] = tempfile.mkdtemp(prefix="vtr-agent-test-")

# 临时库里还没有表，先把表建好，单测才能直接用 store。
from app.memory import store as _store  # noqa: E402

_store.init()
