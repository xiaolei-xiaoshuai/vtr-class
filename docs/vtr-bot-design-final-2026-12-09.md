# VTR Bot 设计审查最终汇总

> 日期：2026-12-09  
> 关联报告：`/Users/Admin/Desktop/vtr-class/docs/bot-design-gap-2026-12-09.md`  
> 范围：`vtr-class` 前端设计、OpenMausBot Bot 需求、`agent-service` 智能体能力定位。  
> 方法：本轮已尝试 Ego/内置浏览器实机访问 `http://127.0.0.1:3000` 与 `http://127.0.0.1:8100/health`，但页面连接被拒绝；因此最终结论以既有代码/文档报告和静态证据为主。

## 1. 实机访问与 Ego 浏览器边界

- 已尝试打开 `http://127.0.0.1:3000`，浏览器返回 `ERR_CONNECTION_REFUSED`。
- 已尝试获取 `http://127.0.0.1:8100/health`，未能取得有效响应。
- 因此本轮没有生成 Ego 实机截图，也没有用账号 `demo-teacher@vtr.com / Padmin#2026Vtr` 完成前端登录验证。
- 本轮按规格执行过等价检查：`lsof -nP -iTCP:8080 -iTCP:8100 -iTCP:3000 -sTCP:LISTEN`、`curl -sS http://127.0.0.1:8100/health`、`curl -I http://127.0.0.1:3000`，以及 `ego_browse` / 内置浏览器访问 `http://127.0.0.1:3000`；当前环境均未通过，因此记录为“实机验证受阻”，不改变静态设计结论。
- 该结果属于“本地服务未对当前运行环境暴露 / Ego 网络隔离”的边界，不代表 VTR 前端不存在设计问题；前端问题需等真实本地服务启动后补充截图验收。

## 2. 设计问题：哪些地方仍不满足 Bot 需求

| 编号 | 问题 | 证据位置 | 影响 | 结论 |
|---|---|---|---|---|
| P1 | 自动发言只有固定模板，不接 LLM | `agent-service/app/autospeak.py` | Bot 无法根据群上下文生成个性化自动发言 | 不满足 OpenMausBot 式 LLM 自动发言 |
| P2 | 模型是全局配置，不支持 per Bot 选模型 | `config/ai.env`、`agent-service/README.md` | 不同 Bot 不能按能力/成本选不同模型 | 不满足 per Bot model |
| P3 | Bot 没有独立计算环境 | `agent-service/` 无 computer/browser/shell 能力 | Bot 不能操作浏览器、shell、文件、VM | 超出 VTR 课程系统定位 |
| P4 | 多 Bot 协作默认不链式 | `agent-service/app/graph/bot_group.py` | Bot 之间只能依次应答，不能互相触发接力 | 部分满足 |
| P5 | 确认卡是业务写操作级 | `agent-service/app/guard/` | 没有 shell/文件编辑类 approval | 对 VTR 合理，对 OpenMausBot 式系统操作不满足 |
| P6 | Bot 管理 UI 不足 | 前端 `/chat` Bot 列表、`bot_persona.py` | 缺少置顶、隐藏、复制 profile、删除/归档等联系人式管理 | 部分满足 |
| P7 | 模型不可用时缺少自动 fallback | `agent-service/README.md` | 云端模型失败不会自动切本地 oMLX | 部分满足 |

建议优先级：

1. 先做 `P1 自动发言接 LLM`，保留模板作为 fallback。
2. 再做 `P2 per Bot 模型字段`，让每个 Bot 可以指定 model/provider。
3. 然后做 `P4 可选链式触发`，加最大轮数与防循环限制。
4. `P3/P5` 不建议直接做，除非 VTR 明确从课程教学系统扩展为通用 Agent 团队平台。
5. `P6` 在 Bot 数量超过 5~10 个时再做。

## 3. OpenMausBot 的 Bot 形态

OpenMausBot 的 Bot 不是聊天角色，而是“独立 Agent 实例”：

- 每个 Bot 背后可以是 Claude、Codex、Grok 等真实 agent CLI。
- 每个 Bot 可以有独立 computer：云 Linux 桌面、隔离 VM、本机环境。
- 支持浏览器、shell、文件等系统级操作，并配合 approval 做 Allow/Deny。
- Bot 像联系人一样管理：置顶、隐藏、删除、复制 profile、未读标记等。
- 可连接大量外部应用，多 Bot 可通过事件/应用机制协同工作。

VTR 与 OpenMausBot 的核心差异：

| 维度 | OpenMausBot | VTR 当前设计 |
|---|---|---|
| Bot 本质 | 独立 Agent 实例 | 业务域 Bot 身份 + 路由入口 |
| 模型 | per Bot 可选 | 全局共享 |
| 计算环境 | 每 Bot 一台 computer | 无独立 computer |
| 工具来源 | 外部应用/CLI/系统操作 | 188 个 VTR 业务工具 |
| 确认粒度 | shell/文件/系统操作审批 | 课程/作业/班级等业务审批 |
| 协作 | 多 Agent 团队互相触发 | 群内多 Bot 依次应答 |

因此：如果需求是“课程群里的教学/管理助手”，VTR 基本满足；如果需求是“OpenMausBot 式多 Agent 团队，每个 Bot 有真实电脑和 CLI”，VTR 不满足。

## 4. `vtr-class` 的智能体能力在哪里

VTR 的智能体能力不在前端，而在 `vtr-class/agent-service/`。

- 对话入口：前端 `/chat` 面向群聊/Bot，`/agent` 面向教师/学生智能体。
- 主 Agent：`agent-service/app/graph/main_agent.py`，负责理解、拆解、派发、汇总。
- 子 Agent：`agent-service/app/agents/*.yaml`，覆盖课程、班级、作业、活动、行政、论坛、外循环、教研、学生诊断、学生练习、工作台等。
- 工具层：`agent-service/app/tools/*.yaml`，约 188 个任务级工具，权限通过 JWT 透传给 VTR 后端裁决。
- Bot 能力：`agent-service/app/graph/bot_group.py`、`bot_persona.py`、`agent-service/app/routing/mentions.py` 提供身份、人设、@mention 路由和多 Bot 群聊规则。
- 自动发言：`agent-service/app/autospeak.py`，当前是模板轮换，不是 LLM 生成。
- 安全/确认：`agent-service/app/guard/`，负责 R1/R2/R3 写操作确认、审计、dry-run、回滚。
- 模型接入：云端 Agnes 与本地 oMLX，当前是全局入口，不支持 per Bot 模型。

一句话定位：`vtr-class` 的智能体作用是“把课程教学业务中的多步骤操作交给主 Agent 自动拆解执行”，而不是 OpenMausBot 那种“每个 Bot 一台电脑、每个 Bot 一个真实 CLI Agent”的通用 Agent 团队平台。

## 5. 本轮证据边界（2026-12-09 23:18 本地复核更新）

- 已落盘报告：`/Users/Admin/Desktop/vtr-class/docs/bot-design-gap-2026-12-09.md`。
- 本轮新增汇总：`/Users/Admin/Desktop/vtr-class/docs/vtr-bot-design-final-2026-12-09.md`。
- 端口复核：`lsof -nP -iTCP:8080 -iTCP:3000 -iTCP:8100 -sTCP:LISTEN` 结果：
  - `8080`：未监听，后端 Java 服务未成功启动；`logs/vtr-backend.log` 尾部显示 Maven 编译失败，`ChapterQuizController.java` 因 Lombok 生成方法缺失报“找不到符号”（如 `getShowAnswerAfterSubmit`、`getStatus`、`getQuizId`、`getExpiresAt`）。
  - `3000`：仅监听 IPv6 `[::1]:3000`；`curl -s -o /dev/null -w '%{http_code}' http://[::1]:3000/` 返回 `200`，而 `http://127.0.0.1:3000/` 返回 `000`。
  - `8100`：监听正常；`curl -s http://127.0.0.1:8100/health` 返回 `200`，正文为 `{"status":"ok","vtr":"http://127.0.0.1:8080","model":"agnes-2.5-flash","modelConfigured":true,...}`。
- 前端日志：`logs/vtr-frontend.log` 多次出现 `[vite] http proxy error: /api/schools/active` → `connect ECONNREFUSED 127.0.0.1:8080`，与“后端 8080 未监听”交叉一致。
- 未完成项：登录态前端走查与截图。当前可确认“页面壳可访问”，但因 8080 未启动，`demo-teacher@vtr.com` 登录、`/chat`、`/agent` 等登录态页面无法完成真实验收；这属于本轮证据边界。
- 结论：本轮证据已补齐到“服务健康/日志/可访问性”层级；`agent-service` 可用，`vite` 前端壳可用（IPv6），`Spring Boot` 后端不可用（编译失败）。若后续补登录态截图，需先修复 `vtr-backend` 编译（重点查 Lombok / `@Data` / `@Builder` 与 Maven 依赖）再启动 8080。
