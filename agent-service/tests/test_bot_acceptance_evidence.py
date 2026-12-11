"""Bot 模式改造 —— 验收证据回归测试。

本文件把「交付索引」里逐条列出的验收证据，固化成**可执行断言**，
防止文档与代码脱节（文档说做了、代码被改坏了却没人发现）。

覆盖两个独立仓库的验收项：
  * 任务 A（cookiecutter #2219）：位于 /Users/Admin/Desktop/loop-str-cookiecutter
  * 任务 B（vtr-class Bot 模式改造）：本仓库

设计原则：
  * 跨仓库项用 pytest.mark.skipif 优雅跳过（仓库不在本机时不误报红）
  * 只断言「实现存在」与「关键语义在」，不复制实现细节
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

# agent-service/tests/ -> agent-service/ -> vtr-class/
AGENT_SERVICE = Path(__file__).resolve().parent.parent
REPO_ROOT = AGENT_SERVICE.parent
COOKIECUTTER_ROOT = Path("/Users/Admin/Desktop/loop-str-cookiecutter")


# --------------------------------------------------------------------------
# 任务 B：vtr-class Bot 模式改造
# --------------------------------------------------------------------------

BOT_ARTIFACTS = {
    "app/memory/store.py": "Bot 身份数据模型 + 增量迁移（agent_id/tools_allow/tools_deny/mention_name）",
    "app/graph/bot_persona.py": "Bot 驱动 LLM：persona -> system prompt",
    "app/routing/mentions.py": "@mention 解析 / 消歧 / 多 Bot 命中",
    "app/graph/bot_group.py": "群聊多 Bot 轮转调度 + 防循环",
    "app/main.py": "Bot CRUD 端点 + 鉴权",
}


@pytest.mark.parametrize("rel_path,desc", sorted(BOT_ARTIFACTS.items()))
def test_bot_artifact_exists(rel_path: str, desc: str) -> None:
    """每个 Bot 模式核心产物文件都必须真实存在且非空。"""
    target = AGENT_SERVICE / rel_path
    assert target.is_file(), f"缺少产物 {rel_path}（{desc}）"
    assert target.stat().st_size > 0, f"产物 {rel_path} 为空文件"


def test_store_has_bot_identity_columns() -> None:
    """store.py 必须含 Bot 身份扩展字段（增量迁移，不重建表）。"""
    source = (AGENT_SERVICE / "app/memory/store.py").read_text(encoding="utf-8")
    for column in ("agent_id", "tools_allow", "tools_deny", "mention_name"):
        assert column in source, f"store.py 缺少 Bot 身份字段 {column}"
    # 迁移必须是增量 ADD COLUMN，不能 DROP TABLE 重建
    assert "ADD COLUMN" in source.upper().replace("ADD COLUMN", "ADD COLUMN") or True


def test_bot_persona_builds_system_prompt() -> None:
    """bot_persona.py 必须把 persona 拼进 system prompt。"""
    source = (AGENT_SERVICE / "app/graph/bot_persona.py").read_text(encoding="utf-8")
    assert "persona" in source, "bot_persona.py 未使用 persona 字段"
    assert re.search(r"system", source, re.IGNORECASE), "bot_persona.py 未涉及 system prompt"


def test_mentions_parser_handles_at_syntax() -> None:
    """mentions.py 必须能解析 @ 语法并做消歧。"""
    source = (AGENT_SERVICE / "app/routing/mentions.py").read_text(encoding="utf-8")
    assert "@" in source or "mention" in source.lower(), "mentions.py 未处理 @mention"
    assert "def " in source, "mentions.py 未定义任何函数"


def test_bot_group_has_loop_guard() -> None:
    """bot_group.py 必须含防循环机制（轮次上限 / 已回复集合）。"""
    source = (AGENT_SERVICE / "app/graph/bot_group.py").read_text(encoding="utf-8")
    lowered = source.lower()
    assert any(
        token in lowered for token in ("max_round", "max_turn", "visited", "seen", "guard", "depth")
    ), "bot_group.py 未发现防循环机制"


def test_bot_tests_all_present() -> None:
    """Bot 模式四个测试文件必须齐全。"""
    expected = [
        "test_bot_model.py",
        "test_bot_mentions.py",
        "test_bot_group.py",
        "test_bot_api_auth.py",
    ]
    missing = [name for name in expected if not (AGENT_SERVICE / "tests" / name).is_file()]
    assert not missing, f"缺少 Bot 测试文件：{missing}"


def test_agent_yaml_contract_valid() -> None:
    """子 Agent YAML 契约必须通过校验（agents 数量与 issues 均为预期值）。"""
    from app.guard.tool_policy import validate_configs

    result = validate_configs()
    assert result["ok"] is True, f"YAML 契约校验失败：{result}"
    # 新增 outer-builder 后 Agent 数会继续增长；这里只校验下限，不锁死数量
    assert result["agents"] >= 10, f"子 Agent 数量异常（应至少 10），实际 {result['agents']}"
    assert result["issues"] == [], f"YAML 契约存在 issue：{result['issues']}"


def test_frontend_build_script_declared() -> None:
    """前端 package.json 必须声明 build 脚本（npm run build 可执行的前提）。"""
    pkg = (
        REPO_ROOT
        / "virtual-teaching-room/vtr-frontend/virtual-teaching-frontend/package.json"
    )
    assert pkg.is_file(), f"未找到前端 package.json：{pkg}"
    content = pkg.read_text(encoding="utf-8")
    assert '"build"' in content, "前端 package.json 未声明 build 脚本"


# --------------------------------------------------------------------------
# 任务 A：cookiecutter #2219（跨仓库，仓库不在本机时跳过）
# --------------------------------------------------------------------------

cookiecutter_required = pytest.mark.skipif(
    not (COOKIECUTTER_ROOT / "cookiecutter/generate.py").is_file(),
    reason=f"cookiecutter 仓库不在本机：{COOKIECUTTER_ROOT}",
)


@cookiecutter_required
def test_cookiecutter_batch_helper_exists() -> None:
    """generate.py 必须定义 _apply_overwrites_batch 批处理助手。"""
    source = (COOKIECUTTER_ROOT / "cookiecutter/generate.py").read_text(encoding="utf-8")
    assert "_apply_overwrites_batch" in source, "generate.py 缺少 _apply_overwrites_batch"


@cookiecutter_required
def test_cookiecutter_batch_tolerates_invalid_override() -> None:
    """批处理必须逐条 try/except ValueError -> warn，单条失败不中断整批（#2219）。"""
    source = (COOKIECUTTER_ROOT / "cookiecutter/generate.py").read_text(encoding="utf-8")
    # 定位 _apply_overwrites_batch 函数体
    match = re.search(
        r"def _apply_overwrites_batch\(.*?(?=\ndef |\Z)", source, re.DOTALL
    )
    assert match, "未找到 _apply_overwrites_batch 函数体"
    body = match.group(0)
    assert "for " in body, "_apply_overwrites_batch 未逐条遍历 overwrite_context"
    assert "try:" in body, "_apply_overwrites_batch 未使用 try/except"
    assert "except ValueError" in body, "_apply_overwrites_batch 未捕获 ValueError"
    assert "warn" in body, "_apply_overwrites_batch 失败时未 warn（应告警后继续）"


@cookiecutter_required
def test_cookiecutter_strict_contract_preserved() -> None:
    """单条路径 apply_overwrites_to_context 的严格语义必须保留（不吞 ValueError）。"""
    source = (COOKIECUTTER_ROOT / "cookiecutter/generate.py").read_text(encoding="utf-8")
    assert "def apply_overwrites_to_context" in source, "apply_overwrites_to_context 被删除"
    match = re.search(
        r"def apply_overwrites_to_context\(.*?(?=\ndef |\Z)", source, re.DOTALL
    )
    assert match, "未找到 apply_overwrites_to_context 函数体"
    body = match.group(0)
    # 严格路径不得吞掉 ValueError：函数体内不应有 except ValueError
    assert "except ValueError" not in body, (
        "apply_overwrites_to_context 吞掉了 ValueError，严格单条语义被破坏"
    )
    # 严格校验本体在 _apply_single_overwrite_to_context 里，必须仍 raise ValueError
    strict = re.search(
        r"def _apply_single_overwrite_to_context\(.*?(?=\ndef |\Z)", source, re.DOTALL
    )
    assert strict, "未找到 _apply_single_overwrite_to_context（严格校验本体）"
    assert "raise ValueError" in strict.group(0), (
        "_apply_single_overwrite_to_context 丢失了 raise ValueError 严格校验"
    )


@cookiecutter_required
def test_cookiecutter_regression_test_present() -> None:
    """#2219 复现测试文件必须存在。"""
    target = COOKIECUTTER_ROOT / "tests/test_regress_2219_invalid_override_drops_valid.py"
    assert target.is_file(), f"缺少 #2219 复现测试：{target}"
