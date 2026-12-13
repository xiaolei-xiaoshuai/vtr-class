# vtr-class

VTR 虚拟教研室 + 独立教学智能体服务。目标是一个「全能教学智能体」：用户只和主 Agent 说话，课程、班级、作业、工作台模板等操作由主 Agent 拆解、确认、执行。

## 结构

| 目录 | 说明 |
|---|---|
| `virtual-teaching-room/vtr-backend` | Spring Boot 2.7 业务后端（JDK 17），端口 8080 |
| `virtual-teaching-room/vtr-frontend/virtual-teaching-frontend` | Vue 3 + Vite，端口 3000；`/chat`（群聊消息）、`/agent`（教师 / 学生共用外壳、按角色切换）代理到 8100 |
| `agent-service` | LangGraph + FastAPI 主 Agent，端口 8100 |

## 快速启动

```bash
# 一键启动（macOS）：读取 config/ai.env 里的 Key，再拉起 8080 / 8100 / 3000
./start-local-macos.sh

# 或者手动：
# 1. VTR 后端（必须 JDK 17，JDK 27 下 Lombok 会失效）
cd virtual-teaching-room/vtr-backend
JAVA_HOME=/Users/Admin/Library/Java/JavaVirtualMachines/jdk-17.0.20.1+1/Contents/Home \
  ./mvnw -o spring-boot:run

# 2. 智能体服务
cd agent-service
.venv/bin/uvicorn app.main:app --port 8100 --reload

# 3. 前端
cd virtual-teaching-room/vtr-frontend/virtual-teaching-frontend
npm run dev
```

登录：`demo-teacher@vtr.com` / `Padmin#2026Vtr`。

## 大模型（当前接的是 Agnes `agnes-2.5-flash`）

两个入口接的是**同一家模型**，但用法不同；agent-service 这边已经没有「规则/模板回复兜底」了：

| 入口 | 谁在调模型 | 模型负责什么 | 模型不可用时 |
|---|---|---|---|
| `/agent` 智能体 | agent-service `app/llm.py` | 回答所有非工具问题（概念、对比、平台能力咨询）；查课程 / 名单 / 成绩仍然走工具，不让模型编数据 | 直接回复「模型暂时不可用（原因），这句话我答不了」并给一条真能用的工具指令，页面标注「模型不可用」；不再退回任何硬编码帮助文案 |
| 课程页 AI 助教（`/api/ai/chat`） | VTR 后端 `KimiAiService` | 概念讲解、解题、课程文档问答、教研 Agent | 接口返回 503 并说明原因，不会假装回答 |

配置只放在 `config/ai.env`（**已 gitignore，不进版本库**），格式见 `config/ai.env.example`：

```bash
KIMI_API_KEY=...                              # 服务商 Key
KIMI_BASE_URL=https://apihub.agnes-ai.com/v1  # OpenAI 兼容端点
KIMI_MODEL=agnes-2.5-flash
KIMI_FALLBACK_MODELS=                         # 非 Moonshot 端点必须清空
AGENT_MODEL_API_BASE=https://apihub.agnes-ai.com/v1
AGENT_MODEL_API_KEY=...
AGENT_MODEL_NAME=agnes-2.5-flash
```

服务端会按端点自动识别服务商：`agnes-ai.com` 不发 Kimi 专属的 `thinking` / `reasoning_effort`，也不发 `$web_search` 内置工具（需要联网的问题会明确说「当前 Agnes 模型不支持联网搜索」），后备模型列表清空避免撞 404；Agnes 的 `reasoning_content` 也计入 `max_tokens`，所以正文额度按 2 倍预留。

**诚实边界**：

- 模型只负责「讲解 / 回答」，**不负责事实数据**。课程名、班级名单、成绩、作业提交数一律来自接口，模型编不出来；
- 页面会在回复下面标注这条是「由 agnes-2.5-flash 生成」「模型不可用」还是「工具/模板回复」；
- 能力咨询（「你能做什么」「这个平台怎么用」）也交给模型回答，能力清单和「明确没接的能力」一起写进系统提示词，不再硬编码回复；
- 模型不可用时**没有任何兜底文案**：只说明不可用 + 给一条工具指令，`done.answer.mode="unavailable"`、`usage.provider="none"`；
- token 数仍是本地字符估算（`method=estimate:char`），不是供应商账单；`provider/model` 字段是真实调用方；
- 聊天里机器人的「自动发言」仍然是固定模板，没有接模型；
- 换回 Kimi 只需改 `config/ai.env` 三行（`KIMI_BASE_URL` / `KIMI_MODEL` / 后备列表），不用改代码。

## 验证

```bash
cd agent-service
.venv/bin/python -m unittest discover -s tests -t . -p 'test_*.py'   # 1157 用例（61 个模块）
.venv/bin/python -m app.eval.runner                                   # 路由评测 225/225
.venv/bin/python -m app.eval.agent_eval                              # Planner 评测 40/40

cd virtual-teaching-room/vtr-backend
JAVA_HOME=/Users/Admin/Library/Java/JavaVirtualMachines/jdk-17.0.20.1+1/Contents/Home \
  ./mvnw -Dtest=KimiAiServiceRegressionTest test                      # 后端 AI 路由回归 32/32
```

能力边界：教师端课程 / 章节 / 课件可写；课程可归档（`course.archive`，R2）和恢复（`course.restore`，R2），归档 / 恢复都要求精确课程名，已归档课程走 `course.manage_list` 查找；VTR 教学班可查、可建（`class.create`）、可改名（`class.update`）、可加学生（`class.add_students`，姓名查 id 或学号透传）、可移除学生（`class.remove_student`，R3 两次确认 + 输入姓名）、可归档（`class.archive`）、可恢复（`class.restore`）；题库可查、可加题（`question.create`）、可改题（`question.update`，只覆盖你改的字段）、可删题（`question.delete`，R3）、可文档解析入库（`question.parse_document` / `question.import_document`）、可主观题批阅（`question.review_pending` / `question.review_attempt`）；教研活动可建 / 改 / 取消（R3）/ 归档，教研任务可建 / 认领 / 提交成果 / 归档（R3）；工作台班级可写；作业可查、可布置、可看提交情况、可人工批改、可改（部分字段）、可删（R3 两次确认 + 输入标题）、可批量给分（`assignment.batch_review`）、可催交（`assignment.remind`）；考试可查安排、详情、成绩统计，也能建草稿、从题库组卷、发布、改草稿（`exam.update`，PUT 整条覆盖）、删草稿（`exam.delete`，R3）；章节测验可建 / 改 / 发布 / 归档 / 删 / 主观题批阅（`quiz.*`）；论坛可发帖、评论、点赞、删帖（R3）、删评论（R3）、审核 / 置顶 / 取消置顶（ADMIN，`admin-builder`）；课程资源可审核（`ai-resource.review`）、可重建 RAG 索引（`ai-resource.reindex`）；通知可发布 / 修改 / 删除 / 上线 / 撤回 / 置顶（ADMIN，`admin-builder`）。上述 ADMIN 专属操作对教师账号会被 `tool_policy` 拦截（403 诚实提示）。学生端有独立的学习智能体：错题 / 学情 / 学习规划 / 题库自测 / 我的课程作业考试，全部只读；学生提交作业（`student.submit_assignment`）、开始 / 提交考试（`student.exam_start` + `exam_submit`，两步）已接。新增**外循环（Outer Loop）**通用工作流任务：跨回合逐项推进长期目标（出一套卷 / 一份教案 / 任意可拆成有序子项的事），由 `outer-builder` 子 Agent + 10 个 `outer.*` 本地工具驱动，逐项「找 → 选 → 调 → 锁」，群聊里 @ Bot 也能推进（见下方「外循环」节）。工具总数 **188**（对外 185，3 个 internal），`validate_configs().ok=true`（11 Agent）。对话入口有两个：`/chat` 是消息（真实账号好友 1:1 + 多个群 + 多个机器人 + 消息落库 + 多端实时同步），`/agent` 是智能体（教师管课程 / 班级 / 作业 / 考试 / 论坛 / 通知，学生管错题 / 自测 / 规划 / 提交）。

## 文档

- [`agent-service/README.md`](agent-service/README.md)：接口、SSE 事件、能力边界、测试
- [`Hermes执行记录-2026-11-16-教师工作台与VTR智能体融合方案.md`](Hermes执行记录-2026-11-16-教师工作台与VTR智能体融合方案.md)：逐轮落地记录与踩坑
- [`Hermes方案总览-2026-11-16.html`](Hermes方案总览-2026-11-16.html)：可离线打开的总览页
- `virtual-teaching-room/vtr-frontend/virtual-teaching-frontend/public/agent-flow.html`：执行流程回放（含跨域写 + 失败回滚场景）

## 消息（好友 / 群聊 / 机器人）

- 先列表、点进去才是聊天：入口 `/chat`，没选会话时只显示列表；首页欢迎页已删除，`/` 直接进 `/chat`。
- **好友是真实账号之间的关系**：点「＋ 好友」按昵称 / 邮箱 / 账号搜人（`GET /api/agent/directory`，代理 VTR 用户目录）→ 发申请 → 对方在「新的朋友」里同意 → 自动建 1:1 私聊。两边都能看到同一条消息，消息里没有机器人，不会触发教学 Agent。
- **群聊可拉真实学生**：建群后「成员 → 从教学班拉人」，把 VTR 教学班里的学生账号加进群；学生登录后能看到群和全部历史消息，也能发言。
- **机器人可以有多个**：默认「教学机器人（`bot-teaching`）+ 通知机器人（`bot-notify`）」，也可以自建机器人（名字 / 头像字 / 简介 / 人格提示词）。机器人可在当前会话「发话」，主动发一条站内消息。
- **群可以加多个机器人，机器人还能自动发言**：群主在「成员 → 加机器人进群」把自建机器人拉进来；「自动发言」按间隔让选中的机器人发一条**固定模板**消息（60 秒 – 24 小时，默认关闭），消息带「自动发言（模板）」标记，界面也明确写「不接大模型」。调度线程只在 agent-service 进程内每 15 秒检查一次，不是消息队列。
- 群头「发通知」由通知机器人发一条站内群消息：落库 + 广播，但**不是微信 / 短信 / App 推送**。
- 权限：群主可以改名 / 删除 / 拉人 / 移人；普通成员只能看消息、发消息、发通知。好友申请只有被申请人能同意。
- 消息持久化在 agent-service 的 SQLite（`agent_friend` + `agent_group` + `agent_message`），换设备 / 重新登录都能看到历史（用户键取自 JWT `sub`，如 `udemo-teacher@vtr.com`）；老会话首次出现在列表时会自动回填成单聊群。
- 新消息 / 好友申请通过 `GET /api/agent/channel/stream` 实时广播到所有在线标签页；这是**进程内 SSE 广播**，不是 Redis / RabbitMQ，消息本身已落库，重连后用 REST 历史补齐。
- 「人格提示词」在**默认机器人**上只是标签，没有接 LLM；但开了 **Bot 身份绑定**后，人格会被拼进 system prompt、在单聊里驱动教学 Agent 回答（`app/graph/bot_persona.py`），不再固定用「教学机器人」；「发话」内容由发起人填写，「自动发言」仍是模板轮换，都不假装会自主生成。
- **Bot 身份绑定 + @mention 路由 + 多 Bot 协作**：每个 Bot 可绑定一个教学 Agent（`agent_bot.agent_id`）、配工具白 / 黑名单（`tools_allow` / `tools_deny`）和 @ 提及名（`mention_name`）；群里 @ 某 Bot 才由它响应（一条消息可 @ 多个 Bot，依次应答、带防循环上限）。老库平滑升级，只 `ALTER TABLE ADD COLUMN` 不重建表。设计决策见 `docs/bot-mode/ADR-001-bot-mode-decisions.md`。
- 写操作在聊天里直接出确认卡；离开页面再回来，未处理的确认卡会用 `GET /api/agent/groups/{id}/pending` 还原。
- 写操作 / 成绩统计的回复末尾带「👉 核对入口」站内链接（如 `/courseware?courseId=10`、`/assignments?courseId=10`、`/workbench`），点进去直接看结果，不用只听说“已经改好了”。链接只渲染站内路径；知识库原文里的外部链接不会变成可点击链接。

## 学生智能体（和老师共用外壳，各有一套子 Agent）

- 入口同样是 `/agent`（菜单名「智能体」），登录角色是 `STUDENT` 时页面自动切换成「学习智能体」：学生专属欢迎语、快捷问题、输入占位符；隐藏「运行统计」「使用画像」和附件上传（学生没有写课程 / 课件的入口）。
- 主 Agent 机制不变：仍然是「理解 → 拆解 → 派发 → 汇总」，只是 `route(message, role=STUDENT)` 只走学生规则，教师规则一条都不进；教师问「总结我最近的错题」只会得到教师帮助文案，不会命中学生 Agent。
- 两个学生子 Agent：
  - `student-diagnosis`（学习诊断）：`student.courses` / `student.study_report` / `student.mistakes` / `student.attempts` / `student.assignments` / `student.exams` / `student.exam_detail` / `student.questions`；
  - `student-practice`（学生自测）：`student.practice_paper`。
- 典型说法：「总结我最近的错题」「《数据结构演示课》我哪些章节比较薄弱」「根据我的错题给我做一个复习计划」「从《数据结构演示课》题库给我出 5 道自测题」「我加入了哪些课程 / 作业 / 考试」。
- 后端新增两个**只读**学生接口：`GET /api/learning-resources/study-report/me`（练习覆盖 / 最近一次正确率 / 薄弱章节 / 最近错题 / 建议）和 `GET /api/learning-resources/practice-paper/me`（从已发布题库抽客观题的临时自测卷）。
- **诚实边界**：自测卷是临时练习卷，只抽已发布客观题、不返回答案 / 解析，**不写考试表、不生成正式考试**；学情和错题只统计客观题的自动判分记录，主观题单独计「等待教师批改」，不计入正确率；学生智能体不能建课、布置作业、批改成绩或改题库，最终数据权限仍由 VTR 按学生本人身份裁决。

## 外循环（Outer Loop：跨回合逐项推进的长期任务）

> **命名边界（owner 2026-12-13）**：已无「自动 Loop」——凡旧称「自动 Loop / LOOP / ADR D7」的概念一律叫 **Bot 之间的多 Agent 协作机制**（群聊 @ Bot 派活 → 用自己身份执行 → 结果回流，人在回路、遇需人节点暂停交人；底层 `coordinate_bots` / `bot.delegate` 已实现，接力/暂停待设计，见 ADR D7）。本节标题里的「外循环工作台」是**实际功能名**（`/loop` + `outer.*` + 弹窗，目标 + 子项 + 人反馈的生成→看→改→定稿工作流），不是「自动 Loop」，继续保留；git 分支 `feature/outer-loop*` 为历史事实，不改。

一个任务 = 一个长期目标（出一套卷 / 写一份教案 / 任何能拆成有序子项、逐项推进的事），包含多个**有序子项**；每个子项内固定节奏 `search → pick → adjust → lock`，锁了才进下一项，全锁完任务 `completed`。这是「外循环设计讨论稿 v2」落地成的通用工作流框架，不绑死在出卷 / 教案上。

- **本地执行，不走 HTTP**：`outer.*` 工具的状态（`outer_task` / `outer_item` / `outer_round` 三张表）在 agent 自己的 SQLite 里，是「agent 的记忆」而非 VTR 业务数据。主图 `execute_node` 遇到 `outer.*` 直接调 `app/outer_loop.py`，不调 `call_tool`（yaml 里的 `path` 只是占位）。
- **第 11 个子 Agent `outer-builder`（外循环任务助手）**：10 个工具 —— `outer.task_start`（建任务，kind 自由、items 可自定义子项）/ `task_status`（看进度）/ `task_pause` / `task_resume`、`outer.item_search`（收候选）/ `item_set`（直接给当前项写内容，通用任务不依赖题库）/ `item_pick`（选一个候选）/ `item_adjust`（记调整意见，轮次 +1）/ `item_lock`（锁定并进下一项）/ `item_go`（回头改第 N 项）。角色 TEACHER / ADMIN / SUPER_ADMIN。
- **kind 是自由标签，不是枚举**：默认 `GENERIC`；`EXAM_PAPER` / `LESSON_PLAN` 只是「没给自定义子项」时的快捷模板 —— 教案自动生成「导入 / 新授 / 练习 / 小结 / 作业」5 项，出卷按题数生成 N 项。也可以直接给 `items`（列表，或顿号 / 逗号分隔字符串，最多 50 项）自定义子项名，比如「开始一个任务：调研、整理、结论」。
- **逐项收集只走本校题库 + 导入文档**：`outer.item_search` 关联课程后从本校题库取候选；没关联课程就如实提示「没有题源，先关联课程 / 导文档」，**不伪造题目**；不定时、不爬虫、不自动发布。
- **路由只认强信号，不抢现有域**：「开始出一套《X》…」/「写一份教案」/「开始一个任务：A、B、C」/「新建任务」起任务，「找一道…的题」/「用第 2 个候选」/「这题太难，换简单点的」/「定了，下一题」/「回头改第 N 题」/「暂停这个任务」推子项。225 条路由语料守住，不抢题库 / 课程 / 考试 / 公告域。
- **群聊里 @ Bot 也能推进**：在群里 @ 一个绑定了教学 Agent 的 Bot（如「@教学机器人 找一道题」），路由吃的是**剥掉 @ 前缀后的纯文本**（mention 信息仍留在 `mention_payload`，Bot 知道自己被 @ 了），所以不会把整句当题库查询误路由；每步 SSE 的 meta 带 `botId` / `botName`，写操作仍走 R2 确认卡。
- **诚实边界**：已锁定项不能悄悄改，要显式「回头改第 N 项」；任何写操作仍走确认卡、不自动发布试卷；候选为空 / 没关联课程 / 任务不存在都要说清楚，不假装完成。

## 当前边界

- 写操作全部确认：R1/R2 一次，R3 两次 + 输入名称（名称按解析出的真实标题 / 姓名校验，输入对不上直接取消，不执行）；
- 跨域写支持「建课 + 章节 + 布置作业」，失败按逆序真实回滚；上传文件 / 模板草稿没有自动逆操作；
- 所有工具调用（只读批 / DAG / 扇出 / 确认后的写）统一走子 Agent：白名单、角色、scopes、`max_tokens`、`max_iterations` 真拦截，`GET /api/agent/tasks/{runId}` 可查每个子任务；
- 回滚动作也写任务记录（`DONE / FAILED / MANUAL`）；前端助手消息可点开「查看子任务」，运行统计弹窗含子任务汇总；
- **模型只做讲解，不做事实**：`/agent` 的自由问题全部交给模型，工具结果 / 名单 / 成绩仍由接口返回；模型不可用时只说「模型暂时不可用」，没有规则/模板兜底。课程页 AI 助教用同一家模型（当前 `agnes-2.5-flash`）。`workbench.*` 仍只产出「骨架 + 提示词」模板草稿，不调模型；token 成本是字符估算，不是供应商计费；
- 工作台班级有「全景」只读视图（`GET /api/workbench/classes/{id}/overview`：课表 / 值日 / 座位 / 成绩 / 作业 / 档案），
  但工作台里的课表 / 值日 / 座位 / 成绩仍**不能在对话里改**，要去工作台页面操作；
- 教师画像 / 使用报告：`/agent` 页「使用画像」按 `tool_call` 审计表聚合近 7 天运行数 / 调用数 / 活跃天数 / 确认通过率 / 常用能力；后端定时任务默认 24 小时为活跃用户生成报告（`AGENT_REPORT_ENABLED=0` 可关）。两段式路由 `PLANNER_MODE=hybrid` 时规则 miss 再让模型做意图分类，默认仍是 `rule`，行为不变。
- 确认卡影响面：`/agent` 和全局 Dock 的确认卡都会显示「会影响多少条数据」小字，覆盖批量给分 / 催交 / 发布章节测验 / 删帖 / 删公告 / 删考试 / 移出学生 7 类高风险写操作；老接口 `GET /api/agent/dry-run/{confirmId}` 仍保留（建作业 / 删课件 / 建课 / 加章节 / 建课件）；
- 全局悬浮入口已接主智能体：任意非 `/agent`、非 `/workbench` 页面左下角「主智能体」按钮直连 8100 的 `run/stream` + `confirm/stream`，可直接建课 / 布置作业 / 发布测验并在卡片里确认；右下角仍是课程 AI 助教（`/ai/*`），两条链路独立不混用；
- 外循环（`outer.*`）只管理「agent 自己的任务记忆」：子项收集只用本校题库 + 已导入文档，**不定时、不爬虫、不自动发布**；已锁定项要「回头改第 N 项」显式回改，任何写仍走确认卡；
- 未接：工作台课表 / 值日 / 座位 / 成绩写入（要去工作台页面操作）；`PLANNER_MODE=hybrid` 的模型意图分类需要先配置 `PLANNER_BASE_URL` / `PLANNER_MODEL`，未配置时保留规则 help。
