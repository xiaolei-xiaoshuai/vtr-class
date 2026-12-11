"""Agent 服务配置。全部走环境变量，本机零配置可跑。"""
from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

# VTR Java 后端
VTR_BASE_URL = os.getenv("VTR_BASE_URL", "http://127.0.0.1:8080")

# 本机 SQLite：待确认动作、运行记录
DATA_DIR = Path(os.getenv("AGENT_DATA_DIR", BASE_DIR / "data"))
DB_PATH = Path(os.getenv("AGENT_DB_PATH", DATA_DIR / "agent.db"))

# 配置目录
AGENTS_DIR = Path(os.getenv("AGENT_AGENTS_DIR", BASE_DIR / "app" / "agents"))
TOOLS_DIR = Path(os.getenv("AGENT_TOOLS_DIR", BASE_DIR / "app" / "tools"))

# 单次运行预算
MAX_TOOL_CALLS = int(os.getenv("AGENT_MAX_TOOL_CALLS", "30"))

# 待确认动作有效期（秒）
CONFIRM_TTL_SECONDS = int(os.getenv("AGENT_CONFIRM_TTL", "1800"))

# 可选大模型（OpenAI 兼容）。三个都填了才启用；不填 = 纯规则，不联网。
# 只用于「规则没命中时的自由问答」，事实数据仍然只来自工具调用。
MODEL_API_BASE = os.getenv("AGENT_MODEL_API_BASE", "")
MODEL_API_KEY = os.getenv("AGENT_MODEL_API_KEY", "")
MODEL_NAME = os.getenv("AGENT_MODEL_NAME", "")
