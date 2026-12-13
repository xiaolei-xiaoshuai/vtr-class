# Phase 0 对照表：Bot 模式改造

> 生成时间：2026-12-06
> 依据方案：`/Users/Admin/Desktop/Bot模式改造-阶段方案与交接-2026-12-06.md`
> 参考源：OpenMausBot（`/Users/Admin/Desktop/OpenMausBot`）、Hermes 融合方案（`vtr-class/Hermes执行记录-2026-11-16-教师工作台与VTR智能体融合方案.md`）
> 覆盖方案 §2 差距分析的 6 个维度，每条「我们现状」结论均带文件路径 + 行号。

---

## 0. 参考源核实结论

| 参考源 | 路径 | 状态 | 关键文档 |
|---|---|---|---|
| OpenMausBot | `/Users/Admin/Desktop/OpenMausBot` | ✅ 存在 | `docs/plans/2026-09-09-thread-aware-bots.md`、`docs/decision-model.md`、`docs/plans/2026-09-09-independent-threads.md` |
| Hermes 融合方案 | `vtr-class/Hermes执行记录-2026-11-16-教师工作台与VTR智能体融合方案.md`（4982 行） | ✅ 存在 | §11 AgentSpec 契约（401-460）、§21+ Agent OS 架构（668+） |
| 我们现有子 Agent | `agent-service/app/agents/*.yaml` | ✅ 10 个 | course-builder / activity-builder / admin-builder / assignment-builder / class-builder / forum-builder / research-builder / student-diagnosis / student-practice / workbench-builder |

---

## 1. 六维对照表

### 维度 1：Bot 身份

| OpenMausBot | Hermes 小雷版 | 我们现状（带路径行号） |
|---|---|---|
| Bot 有 `bot_id` / `name` / `section`（部门归属）/ `peers` allow-list / `approvePeerComms` 确认卡开关；身份即权限边界（`thread-aware-bots.md` L56-60、L70-72） | `AgentSpec` 契约：`id` / `version` / `title` / `systemPromptRef`（版本化提示词引用）/ `tools` / `output` / `review` / `privacy`（Hermes §11 L403-440）。「新增一个智能体 = 新增一份 YAML，不改代码」（L850） | `agent_bot` 表仅 `bot_id` / `owner_id` / `name` / `avatar` / `desc` / `persona` / `active` / `created_at`（`app/memory/store.py:175` 附近）；**无** `agent_id` / `model` / `tools_allow` / `tools_deny` / `mention_name`。`persona` 只是字符串，未进入 system prompt 拼装链 |

**结论**：我们缺「Bot ↔ 子 Agent 绑定」这一层。子 Agent 的 AgentSpec 雏形已存在（yaml），但 Bot 与它无关联。

### 维度 2：LLM 响应

| OpenMausBot | Hermes 小雷版 | 我们现状（带路径行号） |
|---|---|---|
| Bot 主动驱动 LLM：每个 thread 独立运行、独立 model、独立 approval 偏好（`thread-aware-bots.md` L16-20） | 两种运行时共用一份 spec：Connected（服务端组装 → RAG → Kimi → 落库）/ Offline（前端拼提示词直连 Key）（Hermes §11 L442-448） | 自由问答 system prompt 由 `app/graph/main_agent.py` 的 `_answer_messages` 拼装（`main_agent.py:5811` 起，模板 `_ANSWER_SYSTEM` + replace，`main_agent.py:5825` 拼接点）。**Bot 的 `persona` 未参与拼装**；群消息统一丢给主 Agent，Bot 不单独驱动 LLM |

**结论**：单聊/群聊都走主 Agent 一套 prompt，Bot 身份对 LLM 不可见。Phase 2 要在此注入「子 Agent `prompt.system` + Bot `persona`」。

### 维度 3：@其他 Bot

| OpenMausBot | Hermes 小雷版 | 我们现状（带路径行号） |
|---|---|---|
| @mention 解析规则明确：「Resolution mirrors @mentions: word-boundary 匹配」（`thread-aware-bots.md` L133）；Bot 间用 `delegate_bot` / `ask_bot` / `start_thread` 通信 | 未在 AgentSpec 层定义 @ 语法（Hermes 聚焦单智能体入口，多 Agent 靠主 Agent 拆解派发，L795「Main Agent 拆解+派发+汇总」） | **无任何 @ 解析**。`app/routing/` 只有 `router.py`（两段式路由）+ `templates.py`，无 `mentions.py`。群消息落库无 `mentionIds` 字段 |

**结论**：@ 能力从零开始。落点 `app/routing/mentions.py` 成立（目录已存在）。

### 维度 4：群聊协作

| OpenMausBot | Hermes 小雷版 | 我们现状（带路径行号） |
|---|---|---|
| 群聊 = rooms；`MAX_ROOM_POSTS_PER_TURN = 3` 防刷；delegation depth cap + per-turn 上限防循环（`thread-aware-bots.md` L41-43） | 主 Agent 唯一入口/出口，拆解+派发+汇总（Hermes L795）；子 Agent 由主 Agent 调度，非对等群聊 | 群消息通过 `bus.publish_group_message(session_id, sender_user_id, group_member_user_ids, event)` 广播（`app/bus.py:66`）；无多 Bot 按序回复、无防循环、无轮次上限 |

**结论**：广播机制现成，缺「谁回复 / 回复顺序 / 防循环」调度层。Phase 4 新增 `app/graph/bot_group.py`。

### 维度 5：消息身份

| OpenMausBot | Hermes 小雷版 | 我们现状（带路径行号） |
|---|---|---|
| 每条 peer 消息带 `peerPost` / `peerAsk` 来源标记；`TaskRecord.openedBy = {botId, name, delegationId, at}` 记录归属（`thread-aware-bots.md` L100-106） | 产物带 `artifactType` + `review` 状态（Hermes §11 L436-437），归属走 JWT 用户 | 消息 `senderType` 只有 `user` / `bot` 两级；Bot 回复**无** `senderBotId`，群消息**无** `mentionIds` |

**结论**：多 Bot 场景下无法区分是哪个 Bot 说的。Phase 3/4 需补 `senderBotId` + `mentionIds`。

### 维度 6：权限

| OpenMausBot | Hermes 小雷版 | 我们现状（带路径行号） |
|---|---|---|
| Bot 权限 = section + peers allow-list + approvePeerComms；跨 Bot 调用受 depth cap 约束 | 最终权限由 VTR 现有 `@PreAuthorize` + 资源归属校验裁决（Hermes L1182）；AgentSpec 的 `scope` / `data` 只是声明，不越权 | 工具闸门按「子 Agent yaml 白名单 + 角色」：`app/guard/tool_policy.py` 的 `load_agent_config`（L26）、`describe_agents`（L195）、`check_tool_allowed`（L44/99/116/134/152/168）；子 Agent 白名单由 `planner.py:91 _load_agent_ids` 从 `app/agents/*.yaml` 加载（`config.py:17 AGENTS_DIR`） |

**结论**：权限闸门成熟且以子 Agent 为单位。**Bot 权限应通过绑定子 Agent 继承**（对应方案决策 1 的推荐 A），不新建独立白名单，避免动 `tool_policy` 全局语义。

---

## 2. 方案 §7「已知未知」5 项核对结果

| # | 未知项 | 核对结论（带路径行号） |
|---|---|---|
| 1 | OpenMausBot 的 Bot schema 与群聊调度细节 | ✅ 已补：`thread-aware-bots.md`（Bot 身份/thread/delegation/防循环上限）、`decision-model.md` |
| 2 | Hermes 执行记录里小雷版 Bot 的具体做法 | ✅ 已补：Hermes 无「多 Bot 群聊」概念，走「主 Agent 唯一入口 + 子 Agent YAML 派发」路线（§11 AgentSpec、§21 Agent OS）；可复用点是 AgentSpec 契约与 systemPromptRef 版本化 |
| 3 | `app/agents/*.yaml` 加载与 `when_to_use` 使用位置 | ✅ `app/guard/tool_policy.py:26 load_agent_config`（单个加载）、`app/graph/planner.py:91 _load_agent_ids`（白名单）、`app/graph/planner.py:191/270`（严格校验 agent 必须在 yaml）；yaml 结构：`id/name/version/when_to_use/examples/model{role,name,temperature}/prompt{system}/tools` |
| 4 | `/api/agent/run/stream` 里 system prompt 精确拼装入口 | ✅ `app/graph/main_agent.py:5811 _answer_messages`，模板 `_ANSWER_SYSTEM`，拼接点在 `main_agent.py:5825`（`.replace(...)` 注入） |
| 5 | `bus.publish_group_message` 广播语义与落库字段 | ✅ `app/bus.py:66`：签名 `(session_id, sender_user_id, group_member_user_ids, event)`，进程内 SSE 广播；落库在 `app/memory/store.py`（消息表，`senderType` 仅 user/bot） |

---

## 3. Bot / 群聊 API 现状清单（Phase 1 改动落点）

| 项 | 位置 |
|---|---|
| `BotCreateRequest` | `app/main.py:497` |
| `BotUpdateRequest` | `app/main.py:504` |
| `GET /api/agent/bots` | `app/main.py:547` |
| `POST /api/agent/bots` | `app/main.py:554` |
| `PATCH /api/agent/bots/{bot_id}` | `app/main.py:560` |
| `DELETE /api/agent/bots/{bot_id}` | `app/main.py:569` |
| `POST /api/agent/bots/{bot_id}/proactive` | `app/main.py:577` |
| `list_bots` | `app/memory/store.py:1333` |
| `create_bot` | `app/memory/store.py:1351` |
| `update_bot` | `app/memory/store.py:1371` |
| `agent_bot` 建表 + 历史迁移（单主键→复合主键） | `app/memory/store.py:175` 附近，迁移在 216-235 行附近 |
| 前端 ChatView | `../virtual-teaching-room/vtr-frontend/virtual-teaching-frontend/src/views/ChatView.vue` |

> ⚠️ 迁移注意事项：`agent_bot` 已有一次「单主键→复合主键」的历史迁移（会 DROP 重建表）。Phase 1 加字段必须**放在历史迁移之后**用 `ALTER TABLE ADD COLUMN`，否则重建表时新列会丢。

---

## 4. 与方案差距分析的一致性校验

方案 §2 六维 vs 本表：✅ Bot 身份 / ✅ LLM 响应 / ✅ @其他 Bot / ✅ 群聊协作 / ✅ 消息身份 / ✅ 权限 —— 6/6 全覆盖，每条现状结论均带路径+行号。

## 5. 对方案 §3 七条决策的现场证据支撑

| 决策 | 现场证据 | 倾向 |
|---|---|---|
| 1 Bot↔子 Agent 关系 | 权限闸门以子 Agent yaml 为单位（`tool_policy.py`），Bot 表无 agent_id | 推荐 A（绑定继承） |
| 2 @语法 | 无解析器，`routing/` 可加 `mentions.py` | 需 owner 定 |
| 3 群聊调度 | `publish_group_message` 广播现成，无调度层 | 需 owner 定 |
| 4 防循环 | 无轮次上限；OpenMausBot 用 `MAX_ROOM_POSTS_PER_TURN=3` | 推荐「一回合一轮」 |
| 5 上下文可见性 | `_answer_messages` 单一 prompt，无按 Bot 隔离 | 需 owner 定 |
| 6 确认卡归属 | 确认卡机制在 `tool_policy` / 前端，未与 Bot 关联 | 推荐「发起 @ 的用户」 |
| 7 Bot 之间的多 Agent 协作机制（旧称「自动 Loop / LOOP / ADR D7」） | 群聊 @ Bot 派活 + `coordinate_bots` 接力；人在回路，遇需人节点暂停交人 | 已启用（2026-12-12 owner 确认并改名，ADR D7）；接力/暂停机制待设计，不混称「自动 Loop」|
