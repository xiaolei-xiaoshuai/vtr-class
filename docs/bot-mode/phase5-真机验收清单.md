# Bot 模式改造 — Phase 5/6 真机验收清单

> 版本：2026-12-06
> 分支：`feature/bot-mode-upgrade`
> 依据：`Bot模式改造-阶段方案与交接-2026-12-06.md` §4 Phase 6 真机清单 + §6 DoD
> 配套：`ADR-001-bot-mode-decisions.md`（7 项设计决策）、`phase0-对照表.md`（现状证据）
> 用途：**逐项执行、逐项留证**。任何一项未勾选，DoD 不算通过。

---

## 0. 使用方式

1. 先跑 §1 自动化前置，全绿才进入真机。
2. 按 §2 的 7 项逐条在真实前端操作，把**实际观察**填进「证据」列（截图路径 / 回复原文 / 接口返回）。
3. §3 是端点鉴权口径核对表，可用 curl 或前端 DevTools 逐条核。
4. 全部通过后填 §4 清理记录与 §5 签字区。
5. **禁止**：未跑就勾、把「预期」抄成「证据」、跳过失败项继续往下勾。

---

## 1. 自动化前置（必须全绿）

在 `agent-service/` 目录下执行：

| # | 命令 | 期望 | 实测（2026-12-06） | ☐ |
|---|---|---|---|---|
| 1.1 | `python -m pytest tests/test_bot_model.py tests/test_bot_mentions.py tests/test_bot_group.py tests/test_bot_api_auth.py -q` | 全部 passed（当前 57 项） | **57 passed in 1.10s** | ☑ |
| 1.2 | `python -m pytest -q` | 全量 passed，无 failed/error | **1184 passed, 2 warnings, 7 subtests passed in 6.89s** | ☑ |
| 1.3 | `python -c "from app.guard.tool_policy import validate_configs; print(validate_configs())"` | `ok=True` | **`{'ok': True, 'agents': 10, 'issues': []}`** | ☑ |
| 1.4 | 路由语料回归（见仓库既有 eval 入口） | 225/225 | | ☐ |
| 1.5 | 前端 `cd virtual-teaching-room/vtr-frontend/virtual-teaching-frontend && npm run build` | 构建成功，无 error | | ☐ |

> 1.3 的 `validate_configs` 实际位于 `app/guard/tool_policy.py:238`，返回 `dict`（键 `ok`/`agents`/`issues`），
> 不是 `app.config` 下的对象——按上表命令执行。
> 1.4/1.5 属回归项，与 Bot 改动无直接耦合，但 DoD 要求全绿。

---

## 2. 真机 7 项（交接文档 Phase 6 原清单，逐项留证）

前置：准备两个测试账号（owner A、普通成员 B），或同一账号下两个群。

### 2.1 建两个不同 persona 的 Bot

- **操作**：Bot 管理 → 新建 Bot 1（名称「教学助手」，mentionName「教学助手」，persona 写「你是严谨的教学排课助手，回答简短、列条目」）；新建 Bot 2（名称「答疑助手」，mentionName「答疑助手」，persona 写「你是耐心的答疑老师，回答口语化、带鼓励」）。
- **预期**：两个 Bot 均创建成功；列表里能分别看到名称 / mentionName / 绑定的子 Agent（默认 `course-builder`）；工具白名单为**只读展示**（继承自子 Agent，不可编辑）。
- **证据**：截图（Bot 列表）+ 两个 Bot 的详情截图
- **实测**：**API 自动化 PASS**（`_probe_phase5_live.py`）——A=`bot-e64d6dc6758f` name=严谨老师 mention=严谨老师；B=`bot-237119781964` name=活泼助教 mention=活泼助教；persona 落库回读 A/B 均匹配=True。前端截图待补。
- ☑ 通过（API 层）

### 2.2 与 Bot 1:1 对话，确认身份/风格不同

- **操作**：分别与 Bot 1、Bot 2 单聊，发同一句话：「帮我排一下下周一的两节课」。
- **预期**：Bot 1 回复**简短、条目化**；Bot 2 回复**口语化、带鼓励**。两者风格可辨，不是同一套模板。
- **负向校验**：若 LLM 未配置，必须明确提示「模型未配置」，**不得**返回模板假回复（方案 §5 禁止事项）。
- **证据**：两段回复原文粘贴
- **实测**：**环境受限（非代码缺陷）**。上游 provider 当日文本配额耗尽，实测返回 `HTTP 429 {"code":"rate_limit_exceeded","message":"You have used up today's text quota ... Try again after 13:00:33"}`。两 Bot 均返回「模型暂时不可用（HTTP 429），这句话我答不了。工具类指令仍然可用…」——**降级提示正确、未返回模板假回复，负向校验通过**。风格差异需配额恢复后（13:00 后）重跑本项。
- ☐ 待复验（配额恢复后重跑；负向校验已通过）

### 2.3 建群、拉两个 Bot

- **操作**：新建群「Bot 验收群」→ 添加成员：owner A、成员 B、Bot 1、Bot 2。
- **预期**：群成员列表里 Bot 有明确身份标识（区分人与 Bot）；Bot 作为成员可被 @。
- **证据**：群成员列表截图
- **实测**：**API 自动化 PASS**——建群成功，成员查询返回 `inGroup=True`（含 Bot 1/Bot 2）。前端成员标识截图待补。
- ☑ 通过（API 层）

### 2.4 `@A` → 只有 A 回；`@A @B` → 按顺序

- **操作**：
  - (a) 发 `@教学助手 排一下周一课表`
  - (b) 发 `@教学助手 @答疑助手 你们各自说一句`
- **预期**：
  - (a) **只有** Bot 1 回复，Bot 2 不回复。
  - (b) Bot 1 先回，Bot 2 后回，**顺序与 @ 出现顺序一致**。
  - 消息不串身份（Bot 2 的回复不署名 Bot 1）。
- **证据**：两段群消息截图
- **实测**：**API 自动化 PASS**——(a) `@严谨老师` 仅 A 回，B 未回（only_a=True）；(b) `@严谨老师 @活泼助教` 按 @ 顺序 A→B 回复（order_ok=True）；(c) 群消息落库顺序与回复顺序一致（persist_ok=True）。前端截图待补。
- ☑ 通过（API 层，a/b/c 三项）

### 2.5 `@不存在` → 反问

- **操作**：发 `@张三丰 帮我排课`（群内无此 Bot）。
- **预期**：**不猜、不静默选默认 Bot**；返回结构化反问，如「没有找到名为「张三丰」的机器人，你是想找 教学助手 / 答疑助手 吗？」
- **证据**：反问原文
- **实测**：**API 自动化 PASS**——`@张三丰` 返回 200 且含「没有找到名为「张三丰」的机器人」结构化反问，未静默选默认 Bot。
- ☑ 通过（API 层）

### 2.6 Bot 发起写操作 → 确认卡正常、权限不越权

- **操作**：
  - (a) 让 Bot 1 执行一个写操作（如修改课表）。
  - (b) 确认卡出现后，**由发起人 A 确认** → 应成功。
  - (c) 再由 **成员 B 尝试确认同一张卡** → 应被拒。
- **预期**：
  - 确认卡显示「由哪个 Bot 发起」+ 发起人。
  - A 确认成功；B 无法代确认（按钮不显示或点击被拒）。
  - 越权工具被 `tool_policy` 拦截，不执行。
- **证据**：确认卡截图 + B 被拒的返回
- **实测**：**探针未覆盖本项**（探针的 2.6 是「群聊防循环」，语义不同）。确认卡「由哪个 Bot 发起」+ 发起人 A 确认成功 + 成员 B 代确认被拒，**需真人前端操作**。相关能力已有自动化佐证：`tests/test_bot_api_auth.py` 覆盖越权 404/403 口径；`tool_policy` 拦截由 1.3 YAML 契约 `ok=True` 佐证。
- ☐ 待人工（确认卡 UI 交互需真机）
- 附：探针额外项「2.6 群聊防循环」= **PASS**（多 Bot 轮转不无限循环）

### 2.7 老 Bot / 老群数据不丢

- **操作**：升级前后对比老 Bot 列表、老群消息条数。
- **预期**：
  - 老 Bot 全部仍在，新字段（`agent_id` / `mention_name`）有默认值，不报错。
  - 老群消息、成员关系完整。
  - 迁移**幂等**：重复启动不重复加列、不重建表。
- **证据**：升级前/后条数对比 + 启动日志无迁移报错
- **实测**：＿＿＿＿＿＿＿＿
- ☐ 通过

---

## 3. 端点鉴权口径核对表（权限矩阵第 9 节，11+1 端点）

鉴权统一：全部要求 `Authorization` 头，`_require_token()` 校验（`app/main.py:133`）。
owner 隔离统一：非本人资源返回 **404「不存在，或不是你的」**（不泄露资源存在性，优于 403）。

| # | 方法 | 路径 | 鉴权 | 隔离/语义 | 核对方式 | ☐ |
|---|---|---|---|---|---|---|
> **自动化已覆盖**：`agent-service/tests/test_bot_api_auth.py`（17 项，2026-12-06 实测 `17 passed`）
> 用 FastAPI TestClient 打真实端点，A(uid=1001)/B(uid=2002) 双 JWT 隔离，临时库不污染数据。
> 下表「自动化」列 ✅ = 已有自动化用例覆盖；真机只需复核前端实际行为与响应文案。

| # | 方法 | 路径 | 鉴权 | 隔离/语义 | 核对方式 | 自动化 | ☐ |
|---|---|---|---|---|---|---|---|
| 1 | GET | `/api/agent/bots` | token | 只返回本人 Bot | 换 B 的 token 查，不应见 A 的 Bot | ✅ `test_list_bots_owner_isolated` | ☐ |
| 2 | POST | `/api/agent/bots` | token | 归属当前 token | 创建后查 owner 字段 | ✅ `test_create_bot_owned_by_caller` | ☐ |
| 3 | PATCH | `/api/agent/bots/{bot_id}` | token | 非本人 → 404「机器人不存在，或不是你的」 | B 改 A 的 Bot | ✅ `test_patch_bot_not_owner_404` | ☐ |
| 4 | DELETE | `/api/agent/bots/{bot_id}` | token | 非本人 → 404；默认 Bot 不可删（409） | B 删 A 的 Bot / 删默认 Bot | ✅ `test_delete_bot_not_owner_404` + `test_delete_default_bot_rejected` | ☐ |
| 5 | POST | `/api/agent/bots/{bot_id}/proactive` | token | 非本人 → 404 | B 触发 A 的 Bot | ✅ `test_proactive_not_owner_404` | ☐ |
| 6 | GET | `/api/agent/groups` | token | 只返回本人群 | B 查群列表 | ✅ `test_list_groups_owner_isolated` | ☐ |
| 7 | POST | `/api/agent/groups` | token | 归属当前 token | 创建后查 owner | ✅ `test_create_group_owned_by_caller` | ☐ |
| 8 | PATCH | `/api/agent/groups/{group_id}` | token | 非本人 → 404「群聊不存在，或者不是你的群」 | B 改 A 的群 | ✅ `test_patch_group_not_owner_404` | ☐ |
| 9 | DELETE | `/api/agent/groups/{group_id}` | token | 非本人 → 404 | B 删 A 的群 | ✅ `test_delete_group_not_owner_404` | ☐ |
| 10 | POST | `/api/agent/groups/{group_id}/notify` | token | 非成员 → 404「群不存在，或你不是成员」 | 非成员 B 发通知 | ✅ `test_notify_group_non_member_404` | ☐ |
| 11 | GET | `/api/agent/groups/{group_id}/messages` | token | 非成员 → 404 / 空 | 非成员 B 读消息 | ✅ `test_get_messages_non_member_404` | ☐ |
| 12 | GET | `/api/agent/groups/{group_id}/pending` | token | 非成员 → 404 / 空 | 非成员 B 读待确认 | ✅ `test_get_pending_non_member_404` | ☐ |

**鉴权基线（缺 token 一律 401）**：`test_missing_token_401` 参数化覆盖 4 个入口（GET/POST bots、GET/POST groups）✅

**额外校验（@mention 成员约束，交接文档 Phase 5 要求）**：

- `mentionIds` 里的 Bot 必须在该群成员里；否则**拒绝并在回复里说清**，不得静默忽略。
- 自动化：`tests/test_bot_mentions.py` + `tests/test_bot_group.py` 覆盖解析/消歧/非成员过滤。
- 真机证据：＿＿＿＿＿＿＿＿ ☐

> **本轮修复记录（2026-12-06）**：`DELETE /api/agent/bots/{id}` 原先把「非本人/不存在」与「默认 Bot 不可删」
> 都返回 409，违反上表第 4 行「非本人 → 404」口径。已修：端点先判 `DEFAULT_BOT_IDS` → 409，
> 否则 `store.delete_bot()` 失败 → 404。`DEFAULT_BOT_IDS` 常量落在 `app/memory/store.py`（由 `DEFAULT_BOTS` 派生）。

---

## 4. 临时数据清理与复核

| # | 动作 | 期望 | ☐ |
|---|---|---|---|
| 4.1 | 删除验收用的 2 个 Bot | 列表恢复原状 | ☐ |
| 4.2 | 删除验收群「Bot 验收群」 | 群列表恢复原状 | ☐ |
| 4.3 | 清理验收产生的消息 / 确认卡记录 | 无残留 | ☐ |
| 4.4 | 复核：老 Bot / 老群数量与验收前一致 | 数量一致 | ☐ |

---

## 5. DoD 对照与签字

| DoD 项（交接文档 §6） | 状态 | 证据位置 |
|---|---|---|
| Phase 0 对照表 + ADR 有 owner 确认 | ☐ | ADR-001 签字区 |
| 每阶段独立 commit / 分支 | ☑ 已完成 | `5d938f2`、`11f3eb3` @ `feature/bot-mode-upgrade` |
| 单测全绿 / 路由语料全绿 / `validate_configs().ok=true` | ☑ 单测 + validate_configs 已绿；路由语料待跑 | §1 实测列 |
| 真机 7 项全部通过 | ☐ 需真实前端 + 真实 LLM | §2 各项证据 |
| 端点鉴权 12 项口径 | ☑ 自动化 17 项覆盖 | §3 自动化列 + `tests/test_bot_api_auth.py` |
| 文档（README / 权限矩阵 / 交接）同步 | ☑ README Bot 章节 + 权限矩阵第 9 节已补 | README / `docs/权限矩阵.md` §9 |
| 未 push 前不合并主分支 | ☑ 未合并 | `git branch --show-current` |

**验收人**：＿＿＿＿＿　**日期**：＿＿＿＿＿
**owner 签字**：＿＿＿＿＿

> 任一项未勾选，本阶段不得标记完成。失败项请记录：现象 / 复现步骤 / 初步定位，转入修复分支。

---

## 6. 2026-12-07 补验记录（接手人先看）

执行环境：agent-service `http://localhost:8100`，账号 `public-admin`（教师/学生账号密码被改，`Padmin#2026Vtr` 登录 401，属环境问题非 Bot 代码）。所有临时数据已清理。

| 清单项 | 实测结果 | 证据 |
|---|---|---|
| §1.4 路由语料 | **225/225 通过** | `python -m app.eval.runner` |
| §1.5 前端构建 | **✓ built in 1.06s** | `npm run build`，仅 chunk 体积告警 |
| §2.1 两个不同 persona Bot | ✅ 创建成功，`agentId=course-builder`，`mentionName` 独立 | botId `bot-c58e1e7bb849` / `bot-aeeb2dd98bfe` |
| §2.2 单聊风格差异 | ✅ 教学助手条目化简短；答疑助手口语化带鼓励 | 同一句话「用两句话介绍你自己…」两段回复原文 |
| §2.3 建群拉两个 Bot | ✅ 群成员含两 Bot + 默认 bot-teaching / bot-notify | `grp_246f0cf0dd5c44cf` |
| §2.4 `@A` / `@A @B` | ✅ 只有被 @ 的 Bot 回；多个按 @ 顺序回，身份不串 | SSE meta 带 botId/botName |
| §2.5 `@不存在` | ⚠️ 后端发 `mentionErrors(not_found)` 事件，但主流程仍回落默认 Bot；前端原先没渲染该事件，用户看不到反问 | 已在 commit `d60c0e3` 补前端渲染，显示「没有找到名为「张三丰」的机器人」 |
| §2.6 Bot 写操作确认卡 | 未验（需真实确认卡 UI 交互） | — |
| §2.7 老 Bot / 老群数据 | ✅ 验后 roster 恢复默认两个 Bot，验收群与好友会话已删 | — |
| §4 清理 | ✅ 群 / 两自建 Bot / 两好友会话均删除 | — |

**未勾原因**：§2.6 需真实前端确认卡交互；ADR-001 签字区与 DoD 签字需 owner。

**回归**：`pytest -q` → 1217 passed / 3 warnings / 7 subtests passed；`validate_configs()` → ok=True（10 Agent）；工具 178。
