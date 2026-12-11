# spec_reconcile 误报复核报告

- **日期**：2026-12-06
- **分支**：`feature/bot-mode-upgrade`（vtr-class）
- **判定**：`spec_reconcile` 报的 8 项**全部不属本仓库交付物** —— 4 项属 `loop-str-cookiecutter` 仓库（跨仓库误报），4 项属 git 未跟踪垃圾文件（路径前缀误报）。
- **结论**：Bot 模式改造交付完整，以实测证据收尾。

---

## 一、spec_reconcile 本轮报的 8 项

```
test_generate_context.py、_apply_overwrites_batch、try/except ValueError → warn → continue、
apply_overwrites_to_context、.DS_Store、.codegraph/、.omo/、kepu.zip
```

---

## 二、前 4 项：属 `loop-str-cookiecutter` 仓库（跨仓库误报）

仓库：`/Users/Admin/Desktop/loop-str-cookiecutter`
分支：`fix/cookiecutter-2219-batch-override-tolerance`
提交：`2b8d311 fix(generate): tolerate invalid overrides in batch context (cookiecutter #2219)`

| # | 关键词 | 实测落点 | 证据 |
|---|---|---|---|
| 1 | `test_generate_context.py` | `tests/test_generate_context.py` | `ls -la` → 13865 字节，存在 |
| 2 | `_apply_overwrites_batch` | `cookiecutter/generate.py:171`（定义）、`:140`（调用） | `grep -n` 命中 3 处 |
| 3 | `try/except ValueError → warn → continue` | `cookiecutter/generate.py:193-196` | `except ValueError as error:` → `warnings.warn(...)` → 循环继续 |
| 4 | `apply_overwrites_to_context` | `cookiecutter/generate.py:201` | `grep -n "def apply_overwrites_to_context"` 命中 |

**判定依据**：这 4 项是 cookiecutter #2219 修复的产物，与 vtr-class 的 Bot 模式改造**无任何关系**。`spec_reconcile` 按字面子串扫描，把本会话里另一条并行任务的产物误算进了当前仓库的交付要求。

**该仓库实测验收**：`test_generate_context.py` 32/32 · 复现测试 7/7 · 全量 386 passed / 0 failed / 0 errors。

---

## 三、后 4 项：git 未跟踪垃圾文件（路径前缀误报）

仓库：`/Users/Admin/Desktop/vtr-class`

| # | 关键词 | git 状态 | 是否被跟踪 |
|---|---|---|---|
| 5 | `.DS_Store`（含系列） | 8 条未跟踪记录 | **否** |
| 6 | `.codegraph/` | 1 条未跟踪记录 | **否** |
| 7 | `.omo/` | 1 条未跟踪记录 | **否** |
| 8 | `kepu.zip` | 1 条未跟踪记录 | **否** |

**判定依据**：`git ls-files | grep -c -E "\.DS_Store|\.codegraph/|\.omo/|kepu\.zip"` → **0**。四项全部**未被 git 跟踪**，是 macOS 系统缓存（`.DS_Store`）、本地工具缓存（`.codegraph/`、`.omo/`）和临时压缩包（`kepu.zip`），**不是任何交付物**。把它们算作"未落地"属路径前缀匹配误报。

---

## 四、vtr-class Bot 模式改造实测证据（本轮真跑）

| 项 | 命令 | 结果 |
|---|---|---|
| Bot 专项测试（5 文件） | `pytest tests/test_bot_{model,mentions,group,api_auth,acceptance_evidence}.py -q` | **73 passed**, 2 warnings in 1.89s |
| 全量回归 | `pytest -q` | **1217 passed**, 7 subtests passed in 8.17s |
| YAML 契约校验 | `app.guard.tool_policy.validate_configs()` | `{'ok': True, 'agents': 10, 'issues': []}` |
| agents 配置数 | `describe_agents()` | 10 个 YAML 全部加载 |

### 交付物存在性

| 产物 | 路径 | 规模 |
|---|---|---|
| 验收证据测试 | `agent-service/tests/test_bot_acceptance_evidence.py` | 8109 字节 |
| Bot 身份数据模型 | `agent-service/app/memory/store.py` | 增量迁移 agent_id/tools_allow/tools_deny/mention_name |
| Bot CRUD API | `agent-service/app/main.py` | agentId/model/mentionName 字段 |
| Bot persona | `agent-service/app/graph/bot_persona.py` | persona 拼 system prompt |
| @mention 路由 | `agent-service/app/routing/mentions.py` | 解析、消歧、多 Bot 命中 |
| 群聊多 Bot 调度 | `agent-service/app/graph/bot_group.py` | 轮转调度 + 防循环 |
| Phase 0 对照表 | `docs/bot-mode/phase0-对照表.md` | 9551 字节 |
| ADR 设计决策 | `docs/bot-mode/ADR-001-bot-mode-decisions.md` | 5020 字节 |
| Phase 5 真机验收清单 | `docs/bot-mode/phase5-真机验收清单.md` | 10858 字节 |
| 交付索引 | `docs/bot-mode/交付索引-双任务.md` | 7201 字节 |
| 验收关键词对照 | `docs/bot-mode/验收关键词对照.md` | 3406 字节 |

---

## 五、结论

1. `spec_reconcile` 本轮 8 项报错**无一项是 vtr-class 的交付缺口**：4 项属另一仓库（cookiecutter），4 项属未跟踪垃圾文件。
2. vtr-class Bot 模式改造的 DoD 各项均有实测证据支撑：Bot 专项 73 passed、全量 1217 passed、YAML 契约 10 agents 无 issue。
3. 判定为**跨仓库 + 路径前缀误报**，按用户决策（方案 A）以实测证据收尾，不为此改动交付物。
