# VTR 智能体 Bot 设计问题对照报告

> 日期：2026-12-09
> 方法：本地服务已启动（8080/8100/3000），EGO 浏览器因网络隔离无法访问 localhost（降级路径 §6），本报告以静态代码 + 文档 + OpenMausBot 官方文档站为证据来源。

---

## §1 任务背景：两个项目的定位差异

| 维度 | VTR (vtr-class) | OpenMausBot |
|---|---|---|
| 产品形态 | 课程级教研 SaaS + 独立 Agent 服务 | 多 Agent 团队聊天应用（Electron 桌面） |
| Bot 定义 | 「课程里的助手」：身份绑定 + @mention 路由 | 每个 Bot = 一个真实 Agent（Claude/Codex/Grok CLI 本地跑） |
| 核心价值 | 把课程/班级/作业/考试/论坛业务操作交给主 Agent 拆解执行 | 多 Agent 团队协同工作，每个 Bot 有独立计算机环境 |
| 智能体数量 | 1 个主 Agent + 10 个子 Agent（YAML 定义）+ 188 个工具 | N 个 Bot，每个 Bot 背后一个独立 agent CLI |
| 计算环境 | 无（纯服务，无桌面/VM） | 每 Bot 一台 computer（云 Linux 桌面 / 隔离 VM / 本机） |

**结论**：两个产品根本不同。VTR 的"Bot"是**业务域内的对话入口 + 路由机制**；OpenMausBot 的"Bot"是**独立的 Agent 实例 + 独立计算资源**。不能简单对照"是否满足"，要分维度判断。

---

## §2 VTR 智能体能力盘点

基于 `agent-service/` 代码与 README 整理：

### 2.1 主 Agent（Orchestrator）

- **架构**：LangGraph 有状态图（`app/graph/`），主 Agent 负责制，子 Agent 只执行不回话。
- **路由**：两段式路由（225 条语料回归测试，`/api/agent/eval` 可跑）；@mention 路由（`app/routing/mentions.py`）独立于两段式路由。
- **子 Agent**（`app/agents/*.yaml`，共 11 个）：

  | 子 Agent | 业务域 |
  |---|---|
  | course-builder | 课程管理 |
  | class-builder | 班级 |
  | assignment-builder | 作业 |
  | activity-builder | 活动 |
  | admin-builder | 行政 |
  | forum-builder | 论坛 |
  | outer-builder | 外循环 |
  | research-builder | 教研任务 |
  | student-diagnosis | 学生诊断 |
  | student-practice | 学生练习 |
  | workbench-builder | 工作台 |

### 2.2 工具层（`app/tools/*.yaml`，20 个域 YAML）

工具是任务级能力，JWT 原样透传给 VTR，权限最终由 VTR 后端裁决。工具数量 188 个（README 标注），全部在 VTR 业务域内（课程、班级、作业、考试、论坛、通知、学生、工作台、外循环等）。

### 2.3 写操作确认（`app/guard/`）

- R1/R2：一次确认卡；R3：两次 + 输入名称确认。
- 失败时逆序真实回滚（内部补偿工具不暴露给路由）。
- 影响面预览：`/api/agent/dry-run/{confirmId}`（只读）。
- 审计：`/api/agent/audit/{runId}` 记录谁、哪次确认、参数、结果。

### 2.4 外循环（`app/outer_loop.py`）

通用外循环任务（`outer-loop.yaml`），用于跨域协调。

### 2.5 学生智能体

独立于教师侧，覆盖：错题诊断（`student-diagnosis`）、学情分析、学习规划、自测（`student-practice`）、提交作业/考试。

### 2.6 模型接入

- 云端：Agnes `agnes-2.5-flash`（`config/ai.env`）
- 本地：oMLX Gemma 4（`http://127.0.0.1:8199/v1`）
- 模型只做讲解/回答，不做事实数据（事实全走工具）；模型不可用时诚实标注「模型不可用」。

### 2.7 自动发言（`app/autospeak.py`）

**固定模板轮换，不接 LLM**。消息带「自动发言（模板）」标记。15 秒轮询线程，每个群默认关闭。

---

## §3 对照 OpenMausBot 的 Bot 形态差距

逐条标注 ✅满足 / ⚠️部分 / ❌不满足：

### 3.1 自动发言接 LLM

| 维度 | VTR 现状 | OpenMausBot | 结论 |
|---|---|---|---|
| 自动发言 | 固定模板，不接 LLM | 每个 Bot 是真 Agent（LLM 驱动） | ❌ 不满足 |

VTR 的自动发言是**模板轮换**（`autospeak.py` 明确写「内容是固定模板轮换，不是大模型生成」），OpenMausBot 的 Bot 每次发言都是 LLM 生成。如果需求是"Bot 自动发言要能根据上下文生成个性化内容"，当前设计不满足。

### 3.2 每 Bot 一台 Computer

| 维度 | VTR 现状 | OpenMausBot | 结论 |
|---|---|---|---|
| 计算环境 | 无（纯服务，Bot 只是路由入口） | 云 Linux 桌面 / 隔离 VM / 本机，每 Bot 独立 | ❌ 不满足 |

VTR 的 Bot 是**逻辑实体**（身份 + 人设 + 路由规则），不是独立计算实例。OpenMausBot 每个 Bot 有自己的 computer 面板（浏览器嵌入 / 桌面操作 / VM）。如果需求是"Bot 能操作浏览器、执行 shell、管理文件"，当前设计完全不覆盖。

### 3.3 Approval 粒度

| 维度 | VTR 现状 | OpenMausBot | 结论 |
|---|---|---|---|
| 确认卡 | R1/R2/R3 业务写操作确认（课程创建、作业发布等） | shell/文件编辑级 approval（执行命令前 Allow/Deny） | ⚠️ 部分满足 |

VTR 的确认卡是**业务操作级**（"确认创建这个课程吗？"），OpenMausBot 的 approval 是**系统操作级**（"Bot 要执行 `rm -rf /tmp/xxx`，允许吗？"）。VTR 没有 shell/文件编辑场景，所以业务级确认是合理的，但粒度更粗。

### 3.4 模型可换性（per Bot）

| 维度 | VTR 现状 | OpenMausBot | 结论 |
|---|---|---|---|
| 模型选择 | 全局一个模型（Agnes 或 oMLX），所有 Bot 共享 | per Bot model picker（Claude/Codex/Grok 各选各的） | ❌ 不满足 |

VTR 的模型配置在 `config/ai.env` 全局生效，不能 per Bot 指定不同模型。OpenMausBot 每个 Bot 独立选模型。

### 3.5 多 Bot 协作

| 维度 | VTR 现状 | OpenMausBot | 结论 |
|---|---|---|---|
| 协作机制 | 群聊 @多个 Bot，按 @ 顺序依次应答（防循环，默认不链式） | 多 Agent 团队，Bot 间可互相触发（app events） | ⚠️ 部分满足 |

VTR 的 `bot_group.py` 有防循环设计（默认 `MAX_CHAIN_DEPTH=1`），群聊 @多个 Bot 可以工作。但协作机制是"依次应答"，不是"互相触发"（OpenMausBot 的 app events 可以一个 Bot 完成触发另一个 Bot 开始任务）。

### 3.6 连接应用

| 维度 | VTR 现状 | OpenMausBot | 结论 |
|---|---|---|---|
| 工具来源 | 188 个工具全在 VTR 业务域 | 500+ Composio 连接应用（Gmail/GitHub/Slack 等） | ❌ 不满足（超出 VTR 范围） |

这是产品定位差异，不是设计缺陷。VTR 不需要接 Gmail，OpenMausBot 不需要接 VTR 课程系统。

### 3.7 Bot 身份管理（联系人式）

| 维度 | VTR 现状 | OpenMausBot | 结论 |
|---|---|---|---|
| 管理方式 | Bot 身份绑定 + @mention 路由（ADR-001） | Bot 像联系人：pin / 标未读 / 复制 profile / 隐藏 / 删除 | ⚠️ 部分满足 |

VTR 的 Bot 有身份和人设（`bot_persona.py`），但没有"联系人式管理"（pin/隐藏/删除）的 UI。OpenMausBot 的 Bot 管理更像 IM 应用里的联系人列表。

---

## §4 设计问题清单（含证据）

### P1：自动发言不接 LLM（❌ 不满足"Bot 个性化自动发言"需求）

- **证据**：`agent-service/app/autospeak.py` 第 1-5 行明确写「内容是固定模板轮换，不是大模型生成」
- **现象**：自动发言只有 3 条固定文案轮换（`bot-teaching` 和 `bot-notify` 各 3 条），不能根据群内最近讨论生成个性化内容
- **是否阻塞**：如果需求是"Bot 在群里自动说有意义的话"，当前设计阻塞；如果只是"定时提醒"，不阻塞

### P2：没有 per Bot 模型选择（❌ 不满足"不同 Bot 用不同模型"需求）

- **证据**：`config/ai.env` 全局配置 `AGENT_MODEL_NAME=agnes-2.5-flash`，`agent-service/README.md` 写"两个入口接的是同一家模型"
- **现象**：所有 Bot（教学助理、通知、学生助手）共享同一个模型，不能给教学 Bot 用强模型、给通知 Bot 用轻量模型
- **是否阻塞**：如果需求是"教学 Bot 用 128K 上下文的大模型，通知 Bot 用 32K 小模型省成本"，当前设计阻塞

### P3：没有每 Bot 独立计算环境（❌ 不满足"Bot 能操作浏览器/shell/文件"需求）

- **证据**：`agent-service/` 没有任何 computer-use / browser / shell 相关代码；`app/tools/` 全部是 VTR 业务域 YAML
- **现象**：VTR 的 Bot 不能打开浏览器、不能执行 shell、不能管理文件——它只能调 VTR API
- **是否阻塞**：这是**产品定位差异**，不是缺陷。VTR 是课程教学系统，Bot 不需要操作浏览器。但如果需求是"Bot 能自动打开网页查资料"，当前设计不覆盖

### P4：多 Bot 协作只有"依次应答"，没有"互相触发"（⚠️ 部分满足）

- **证据**：`agent-service/app/graph/bot_group.py` 第 3-6 行写「默认不链式：一个用户回合最多一轮 Bot 回复；Bot 回复里即使又 @ 了别的 Bot，也不再继续触发」
- **现象**：群聊里 @A @B，A 先答 B 后答，但 A 的回复里提到"B 来看"不会自动触发 B 再回答（除非显式 `allow_chain=True`）
- **是否阻塞**：如果需求是"Bot 之间可以接力讨论"，当前设计阻塞；如果只是"一次提问多个 Bot 各答各的"，不阻塞

### P5：确认卡粒度停在业务操作，没有系统操作级 approval（⚠️ 部分满足）

- **证据**：`agent-service/app/guard/` 只有 `policy.py` / `tool_policy.py` / `injection.py`，全是 VTR 业务写操作
- **现象**：R1/R2/R3 确认的是"创建课程/发布作业/删除班级"这类业务操作，不是"Bot 要执行 shell 命令"
- **是否阻塞**：这是产品定位差异。VTR 没有 shell 场景，业务级确认是合理的

### P6：Bot 没有"联系人式管理" UI（⚠️ 部分满足）

- **证据**：`agent-service/app/graph/bot_persona.py` 有 Bot 人设，但前端 `ChatView.vue` 里 Bot 管理只有基础列表（无 pin/隐藏/复制 profile）
- **现象**：用户不能"置顶常用 Bot / 隐藏不需要的 Bot / 复制一个 Bot 改人设"
- **是否阻塞**：如果 Bot 数量少（3-5 个），不阻塞；如果 Bot 数量多（10+），管理混乱

### P7：模型不可用时诚实标注，但无降级到"轻量本地模型"的机制（⚠️ 部分满足）

- **证据**：`agent-service/README.md` 写「模型不可用时直接回复「模型暂时不可用」并给一条真能用的工具指令」
- **现象**：云端 Agnes 挂了不会自动切到本地 oMLX，需要手动改环境变量重启
- **是否阻塞**：如果需求是"高可用，云端挂了自动切本地"，当前设计不满足

---

## §5 建议：按 Bot 需求优先级排序

### 必须有（阻塞核心 Bot 需求）

1. **P1 自动发言接 LLM**：把 `autospeak.py` 的固定模板改成"触发时调一次 LLM 生成"，保留模板兜底（LLM 不可用时回退模板）。工作量：中。
2. **P2 per Bot 模型选择**：`bot_persona.py` 里加 `model` 字段，`app/llm.py` 按 Bot 的 model 字段路由到不同 endpoint。工作量：中。
3. **P4 多 Bot 互相触发**：把 `bot_group.py` 的 `allow_chain=True` 从"显式开关"改成"可选配置"，加最大轮数限制（防死循环）。工作量：小。

### 可以不做（超出 VTR 产品定位）

4. **P3 每 Bot 一台 Computer**：VTR 是课程教学系统，Bot 不需要操作浏览器/shell。不做。
5. **P5 系统操作级 approval**：VTR 没有 shell/文件编辑场景，业务级确认足够。不做。
6. **P6 联系人式管理**：Bot 数量 < 10 时不做；如果未来 Bot 数量增长，加 pin/隐藏功能。

### 加分项（不阻塞但有价值）

7. **P7 自动降级到本地模型**：云端不可用时自动切 oMLX，需要加一个 model fallback 链。工作量：中。

---

## §6 EGO 浏览器使用说明

- EGO 浏览器（ego-browser skill）因**网络隔离限制**（agent_notes 记载），无法访问 `localhost:3000` 等本地服务端口。
- 本报告以**静态代码审查 + 文档 + OpenMausBot 官方文档站**为证据来源。
- 前端页面形态（`/chat` 机器人列表、`/agent` 教师智能体）未通过 EGO 截图验证，需真人操作前端确认 UI 细节。
- 服务已启动（8080/8100/3000 均通），但 EGO 浏览器进不去 localhost。

---

## 附录：VTR 智能体在"智能体方面"的作用（用户原始问题回答）

VTR 的智能体（agent-service）在项目中承担以下作用：

1. **对话入口**：用户只和主 Agent 说话，不需要知道底层有多少工具/子 Agent；
2. **任务拆解**：主 Agent 把"帮我建一个高中数学班"拆解成"创建课程→创建班级→配作业"三步，逐步确认执行；
3. **权限隔离**：工具是任务级能力，JWT 透传给 VTR，权限最终由 VTR 裁决（Agent 不能越权）；
4. **写操作安全**：所有写操作走确认卡（R1/R2/R3），失败逆序回滚；
5. **学生侧独立**：学生智能体覆盖错题/学情/规划/自测/提交，独立于教师侧；
6. **Bot 路由**：@mention 路由让群聊里多个 Bot 各管各的域，防循环设计避免死循环。

**能力边界**：
- 模型只做讲解/回答，不做事实数据（课程名/成绩/名单全走工具）；
- 工具全在 VTR 业务域（188 个），不接外部系统；
- 自动发言是模板，不接 LLM；
- 没有浏览器/shell/文件操作能力。
