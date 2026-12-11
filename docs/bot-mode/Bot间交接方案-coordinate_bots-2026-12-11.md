# Bot 间交接方案（coordinate_bots）

> 日期：2026-12-11
> 分支：`feature/bot-handoff`
> 实现提交：`004fe0e`；验收记录：Hermes §90
> 对标：OpenMausBot 的「A 把任务书交给 B，B 用本人身份干，结果回流 A」

## 1. 结论先说

小雷之前**群 @ 已追平 OMB**（@ 谁谁回、按 @ 顺序、身份不串），但缺的是 **Bot 间交接 + 结果定向回流**：
在单聊里 @ 另一个机器人不会打通（后端只在群聊解析 @，前端单聊无下拉）。

本方案补上 `coordinate_bots`：**A Bot 把一份自包含任务书交给 B Bot，B 用自己的身份（名字 / persona / soul / 绑定 agent 的领域规则 / per-Bot 模型 / 记忆开关）执行，结果以 B 的身份落库回 A 的会话**。

## 2. 两种机制的分工（对齐 OMB）

| 机制 | 适用场景 | 行为 |
|---|---|---|
| **群 @** | B 已经在群里 | 被 @ 的 Bot 按顺序回复，一轮为止（防循环）。@ 到不在群里的 Bot 时，前端/后端要明说「把它拉进群，或用 coordinate_bots」 |
| **coordinate_bots** | B 不在群里 / 需要正式派活 | A 写自包含任务书 → B 用自己的身份执行 → 结果定向回流 A 的会话；B 的结果不会再触发 C（防链式） |

一句话：**@ 是寻址，交接是委托**。两者不互相替代。

## 3. 实现结构

### 3.1 新工具 `bot.delegate`

- 定义：`app/tools/bot-handoff.yaml`，risk=R1（需要确认卡），本地工具（像 `outer.*`，不走 HTTP）。
- 参数：`targetBot`（botId 或名字）、`task`（自包含任务书）、`sessionId`（回流目标，缺省取当前会话）。
- 执行：`app/bot_handoff.py`，由主图 `execute_node` 识别 `bot.delegate` 后本地调用，不经子 Agent 闸门。

### 3.2 执行流程

1. **解析目标 Bot**：按 botId 精确匹配 → 名字匹配 → 失败给候选列表（不猜）。
2. **拼 B 的身份**：名字 + soul（长期人设）+ persona（职责）+ 绑定 agentId 的 system prompt（领域规则）。
3. **按 B 的模型生成**：`llm.chat(..., model_name=bot.model)`；没配就用全局默认。
4. **结果定向回流**：以 B 的 senderId/senderName 落库到 A 的会话（支持 thread_id），`bus.publish_message` 广播；主图再补一条「已交给 X」的说明。
5. **防循环**：B 的结果不解析 @、不触发 C；要再接力必须由人显式再派一次。

### 3.3 路由

`extract_bot_delegate_request`：
- 命中：「把任务交给 X：任务书」「让 X 做 Y」「派给 X…」。
- 不抢：「请 X 查一下 / 有哪些 / 是什么」等普通问句（仍走原领域规则，如 course.list）。
- 任务书太短 (<4 字) → clarify，要求写清目标 / 约束 / 输入。

## 4. 关键决策

| 决策 | 选择 | 理由 |
|---|---|---|
| 交接是 HTTP 工具还是本地工具 | 本地工具 | 交接是 agent 自己的协作行为，不对应 VTR 业务接口 |
| B 的执行方式 | 本地模型按 B 身份生成一段回答 | 与 OMB“独立 Agent CLI”不同：小雷的 Bot 本质是身份 + 子 Agent 绑定，没有独立进程；这是当前架构下的等价实现 |
| 风险级别 | R1（确认卡） | 派活是“对外委托”，要先给用户确认；写操作权限仍由 B 绑定的 agentId 决定 |
| 是否允许链式 | 不允许 | 防止烧钱与死循环，对齐 ADR D4 |
| 结果落库身份 | B 的 senderId/senderName | 前端据此渲染 B 的头像/名字，用户一眼看出是谁干的 |

## 5. 已验证（真机）

- **外循环逐节点**：调研 → 整理 → 结论，每节点 set/lock 回读 lockedCount/currentIndex 正确，最终 completed；修复了 `当前项是：X` 的冒号前缀 bug。
- **交接**：派「考试安排通知」给通知机器人 → 确认 → B 用本人身份生成（任务书没给时间地点时如实返回待确认项，不编造）→ 4 条消息里 B 以 bot-notify 身份落库，定向回流成功。
- **多 Bot 协作**：群 @ 两个 Bot → 按 @ 顺序两条回复，身份不串。
- 回归：1287 passed / 路由 225/225。

## 6. 已知边界与后续

1. B 的执行是「模型按身份生成回答」，不是独立 Agent 进程；若要真正的多进程/独立 CLI，需要另立架构。
2. 单聊 @ 另一个 Bot 目前仍只是文本；要让 @ 在单聊也能触发交接，需前端放开 mention 下拉 + 后端单聊也解析，可后续做。
3. 群里 @ 到不在群的 Bot 目前由 mention 错误事件提示「没找到」，可补一句「把它拉进群，或用 coordinate_bots」引导。
4. 交接结果目前只在 A 的会话里显示；若需要“任务完成主动叫醒 A 的会话”的通知形态，可用已有 bus 频道扩展。

## 7. 回滚方式

- 删除 `app/bot_handoff.py`、`app/tools/bot-handoff.yaml`、`tests/test_bot_handoff.py`；
- 撤销 `main_agent.py` 三处接入、`router.py` 的 delegate 规则、`outer-builder.yaml` 的 allow/example、`test_outer_loop.py` 的冒号回归；
- 不影响任何既有工具与 225 条路由语料。
