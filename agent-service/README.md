# VTR Agent Service

全能教学智能体的独立服务：**主 Agent 负责制**（Orchestrator-Worker）。

- 用户只和主 Agent 对话；子 Agent 只执行、只回结构化 `TaskResult`，禁止互相调用。
- 每个业务域是一份 YAML（`app/agents/*.yaml`），新增域不改代码。
- 工具是任务级能力（`app/tools/*.yaml`），JWT 原样透传给 VTR，权限最终由 VTR 裁决。
- 写操作一律走确认：R1/R2 一次，R3 两次 + 输入名称；失败时按逆序真实回滚（内部补偿工具不暴露给路由）。
- 本机 SQLite 存待确认动作、运行记录、token 估算、执行进度与脱敏检查点；业务数据全在 VTR。

## 启动

```bash
cd agent-service
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn app.main:app --port 8100 --reload
```

### 本地模型（oMLX / Gemma 4）

当前 agent-service 用本机 oMLX 的 OpenAI 兼容接口（2026-12-09 实测接入）：

```bash
AGENT_MODEL_API_BASE=http://127.0.0.1:8199/v1 \
AGENT_MODEL_API_KEY=omlx-local \
AGENT_MODEL_NAME=gemma-4-26B-A4B-it-QAT-MLX-4bit \
nohup .venv/bin/python -m uvicorn app.main:app --port 8100 > /tmp/agent-8100.log 2>&1 &
```

- oMLX 进程 `omlx-server`（PID 29490 起），`GET http://127.0.0.1:8199/v1/models` 可见 4 个模型，默认即上面那个；`GET /health` 显示 `default_model` 与显存占用
- 实测：`Gemma 4` 首 token 0.24s / 总 0.62s；agent 端一次自由问答 8.77s，`answer.mode=model`、`model=gemma-4-26B-A4B-it-QAT-MLX-4bit`
- 工具类指令仍走规则路由（0.09s），不耗模型；写操作确认卡正常；外循环通用任务在本地模型下跑通 3/3
- 切回云端模型：把三个环境变量换成 `https://apihub.agnes-ai.com/v1` / 原 key / `agnes-2.5-flash` 再重启

前端 Vite 已配置 `/agent` → `http://127.0.0.1:8100`。

## 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health` | 健康检查 |
| GET | `/api/agent/tools` | 已注册工具（调试用） |
| GET | `/api/agent/agents` | 子 Agent 配置自检：白名单 / 角色 / scopes / 预算 / 迭代上限 / 漂移检查 |
| POST | `/api/agent/run/stream` | 一次运行，SSE |
| POST | `/api/agent/confirm/stream` | 确认/取消挂起的写操作，SSE；R3 需两次调用（`stage=FIRST` → `stage=SECOND` + `confirmName`） |
| GET | `/api/agent/audit/{runId}` | P2：工具调用级审计，谁、哪次确认、参数、结果、谁确认 |
| GET | `/api/agent/dry-run/{confirmId}` | P2：写操作影响面预览（只读，不发请求） |
| GET | `/api/agent/stats?days=7` | 运行统计 + token 估算 + 子 Agent 任务汇总（`subTasks`；按字符估算，不是供应商计费） |
| GET | `/api/agent/usage/{runId}` | 单次运行的 token 估算用量 |
| GET | `/api/agent/profile?days=30` | A4：当前用户使用画像（审计聚合 + 可读报告） |
| POST | `/api/agent/profile/report?days=7` | A4：立即生成并保存一份使用报告 |
| GET | `/api/agent/profile/reports?limit=10` | A4：历史使用报告（定时任务生成的也在这里） |
| GET | `/api/agent/tasks/{runId}` | P7：这次运行里每个子 Agent 任务（agent / 工具 / 成功失败超时 / 耗时 / 估算 token） |
| GET | `/api/agent/eval` | 路由评测回归，跑 `evals/router_cases.json`（225 条） |
| GET | `/api/agent/eval/plan` | Planner 级评测，跑 `evals/agent_cases.json`（40 条），不依赖 VTR / 模型 |
| GET | `/api/agent/checkpoints/{runId}` | 这次运行的检查点历史（已脱敏，不含 JWT / 回调） |
| GET | `/api/agent/runs/resumable` | 没跑完的多步写操作（可断点恢复） |
| POST | `/api/agent/resume/{runId}/stream` | 从上次成功的一步继续，只续跑剩余步骤，SSE |
| GET | `/api/agent/groups` | 群 / 单聊列表（按最后消息倒序，带成员、最后一条消息、发送者） |
| POST | `/api/agent/groups` | 建群：群名 + 是否拉「通知机器人」（默认拉） |
| PATCH | `/api/agent/groups/{id}` | 群改名（只能改自己的群） |
| DELETE | `/api/agent/groups/{id}` | 删群（连同该群的聊天记录） |
| POST | `/api/agent/groups/{id}/notify` | 通知机器人发一条站内群消息（落库 + 广播） |
| GET | `/api/agent/groups/{id}/messages` | 群消息历史（按时间正序，带 `senderId / senderName / senderType`） |
| GET | `/api/agent/groups/{id}/pending` | 该群还没处理的确认卡（重进聊天页时还原） |
| POST | `/api/agent/groups/{id}/messages` | 纯真人 1:1 会话发消息（只落库 + 广播，不触发教学 Agent；有机器人的会话返回 409） |
| GET | `/api/agent/directory?keyword=` | 用户目录搜索（加好友用，代理 VTR `/api/users/directory`） |
| GET | `/api/agent/friends` | 好友列表 + 收到的申请 + 我发出的申请 |
| POST | `/api/agent/friends/request` | 发起好友申请（对方此前申请过我则直接互相通过） |
| POST | `/api/agent/friends/requests/{peerId}/accept` | 同意好友申请（自动建 1:1 私聊） |
| POST | `/api/agent/friends/requests/{peerId}/reject` | 忽略好友申请 |
| POST | `/api/agent/friends/{peerId}/chat` | 打开好友私聊（必要时补建，幂等） |
| DELETE | `/api/agent/friends/{peerId}` | 删好友，同时删 1:1 会话和消息 |
| GET / POST | `/api/agent/bots` | 机器人 roster：默认教学 / 通知机器人，可自建 |
| PATCH / DELETE | `/api/agent/bots/{botId}` | 改 / 删自建机器人（默认两个不能删） |
| POST | `/api/agent/bots/{botId}/proactive` | 机器人主动往好友 / 群发一条站内消息 |
| GET / POST | `/api/agent/groups/{id}/bots` | 群里的机器人 / 还能拉进群的机器人；群主可把自建机器人拉进群 |
| DELETE | `/api/agent/groups/{id}/bots/{botId}` | 群主把机器人移出群（教学机器人是问答入口，409 拒绝） |
| GET / PUT | `/api/agent/groups/{id}/auto-speak` | 读 / 写自动发言（默认关闭；群主专属；模板，不接 LLM） |
| POST | `/api/agent/auto-speak/tick` | 手动触发一次到期检查（验收用，不用等 15 秒轮询） |
| GET | `/api/agent/channel/stream` | 用户级 SSE 频道：新消息 / 好友申请实时广播到所有在线端 |
| GET | `/api/agent/sessions*` | 老接口兼容：`sessionId` 与 `groupId` 同值 |

请求头必须带 `Authorization: Bearer <VTR JWT>`。

`POST /api/agent/run/stream` 还接受可选 `attachments`（最多 3 个）：

```json
{ "sessionId": "web-1", "message": "上传到《操作系统原理》",
  "attachments": [{ "fileName": "第5章.pdf", "fileType": "application/pdf", "contentBase64": "JVBERi0x..." }] }
```

文件落盘到 `DATA_DIR/attachments/<uuid>.<ext>`（≤10MB，扩展名与 VTR 上传白名单一致），
动作参数只带 `filePath`；SSE 的 `plan/interrupt/tool_start` 会把它过滤掉。

### SSE 事件

```
meta                       runId / sessionId
route                      命中哪个工具、置信度、原因
gather                     只读预查（课程列表等）
plan                       步骤 + 风险等级（DAG 时带 dag 字段）
dispatch                   派发简报（DAG 时 merge="dag"）
tool_start / tool_result   单发执行
verified                   写后回读校验
interrupt                  等待确认（confirmId / action / style）
dag_start                  任务图节点 + 边 + 并发上限
dag_expand                 运行中长出新节点（动态扇出）
node_start                 某节点发车
node_retry                 可重试失败后重试一次
node_done / artifact       节点完成 + 产物登记
node_blocked               节点失败或被上游阻断
dag_done                   ok / done / blocked / ms
compensation_start         多步写失败，开始逆序回滚（count / failedStep）
compensation_done          单步回滚结果（ok / label / manual / reason）
token_start / token        流式回复
cancelled                  用户取消
done                       status / runId
error                      可读错误
```

## 任务图（只读 DAG）

`app/graph/dag.py` 是调度内核：只发"依赖全部完成"的节点，最多 3 个并发；任一节点失败会递归阻断整棵下游；
写操作（risk != R0）不允许进图。两类图：

1. **静态扇出**：一句话要好几件只读结果（详情 / 章节 / 课件）→ `course.detail ∥ chapter.list ∥ courseware.list → compose`。
2. **动态扇出**：`所有课程/每门课` + `章节/课件` → 先跑 `course.list`，回来后再按课程数长出节点（最多 8 门）。

节点可带 `expand` 回调；跑完用产物生成新节点。可重试错误（`ToolError.retryable`）自动重试一次，再失败才阻断。

整张图有 60s 总预算（`budget_ms`，可传 `None` 关闭）：超预算后不再发新节点，剩余节点 `node_blocked` 并写明原因；
已经在跑的那一批照常收尾，产物保留。`dag_start` / `dag_done` 都带 `budgetMs`。
不做单节点超时——线程池里的 httpx 调用没法安全掐断，那种"超时"是假的。

## 当前能力（课程域 + 班级/学生只读 + 教学班写入 + 题库写入 + 教研活动 / 教研任务写入 + 作业域 + 考试域 + 论坛 / 课程资源 + 学生只读域 + 工作台 24 模板）

- 只读（学生本人，角色 `STUDENT` 专属）：`student.courses` / `student.study_report` / `student.mistakes` / `student.attempts` / `student.assignments` / `student.exams` / `student.exam_detail` / `student.questions`
- 只读（学生自测）：`student.practice_paper` —— 从某门课已发布题库抽客观题，生成个人临时练习卷，默认 5 题 / 最多 20 题；`focus=weak` 时优先抽本人做错过的题；**不返回答案 / 解析，不写考试表，不生成正式考试**

- 只读（课程）：`course.list` / `course.detail` / `chapter.list` / `courseware.list` / `course.manage_list`（含已归档，按 `status` 过滤）
- 只读（班级 / 学生）：`class.list` / `class.detail` / `class.students` / `student.list`
- 班级名 → `classId`：子串匹配 + 「课程 1 班」压平年级装饰 + 「N 班 · 年级 M 班」第一段精确匹配 + 「一班 → 1 班」中文数字；对不上时允许用课程名找班；多个候选列名单让用户说全，不做编辑距离
- 写入（课程）：`course.archive`（R2，归档；默认课程列表里看不到，学生端不再显示）、`course.restore`（R2，恢复）；两者都在 `/api/courses/manage` 里按**精确课程名**解析（归档查 `ACTIVE`，恢复查 `ARCHIVED`），相近名只列候选不猜；写后回读 `course.manage_list` 的 `status` 确认
- 写入（教学班）：`class.create`（R2，建班）、`class.update`（R2，改班名 / 年级；body `className` 是新名字）、`class.add_students`（R2，姓名查 id 或学号透传）、`class.remove_student`（R3，两次确认 + 输入学生姓名）、`class.archive`（R2，归档；ACTIVE 列表里看不到，学生关系保留）、`class.restore`（R2，恢复；从 `status=ARCHIVED` 列表解析）；执行后回读 `class.list` / `class.students` 确认，失败时说明「已提交但回读没对上」
- 写入（题库）：`question.create`（R2，题目名 / 题干 / 参考答案必填，落库即 `PUBLISHED`）、`question.update`（R2，后端全量覆盖 → 用旧题预填，只覆盖你改的字段）、`question.delete`（R3，软删除，两次确认 + 输入题目名）、`question.list`（R0，题库列表）；审核 / 发布 / 归档是 `ADMIN` only；文档解析入库走附件上传（`question.parse_document` / `question.import_document`，需要 PDF / DOCX / TXT / MD）
- 写入（教研活动）：`activity.create`（R2，标题 / 内容 / 类型 / 时间必填）、`activity.update`（R2，只改明说的字段）、`activity.cancel`（R3，两次确认 + 输入活动标题）、`activity.archive`（R2）、`activity.list` / `activity.detail`（R0）；置顶 / 审核是 `ADMIN` only，明说没接
- 写入（教研任务）：`research.create`（R2，标题 / 描述 / 类型必填）、`research.claim`（R2）、`research.submit`（R2，成果进 `SUBMITTED`）、`research.archive`（R3，两次确认 + 输入任务名）、`research.list`（R0）；审核提交要课程组负责人 + contributionId，明说没接
- 写入（论坛）：`forum.create_post`（R2，标题 / 正文必填，风控自动判定）；`forum.list_posts`（R0，可按关键词 / 类型 / 课程过滤）。发帖后**回读** `forum.list_posts` 拿 `auditStatus`，再按 `APPROVED`（已发布）/ `PENDING`（待审核）/ `REJECTED`（被拦下）/ 回读未命中（状态未知）四种情况如实说；审核 / 置顶 / 取消置顶、帖子与评论审核列表是 `ADMIN` only，走 `admin-builder`（`forum.posts_list` / `forum.comments_list`）；删帖 / 删评论是「管理员或作者」，R3 二次确认
- 写入（课程资源）：`ai-resource.upload`（R2，multipart，支持对话附件；后端抽文本 → 切块 → 进 RAG，`PENDING_REVIEW` 时提示「审核通过前学生检索不到」）、`ai-resource.list`（R0）；课程按「点名 → 会话记忆 → 反问」三级解析；审核 / 重建索引是 `ADMIN` only
- 只读（作业）：`assignment.list` / `assignment.detail`（教师端管理视图，可按课程过滤；列表在回复里按班级过滤是客户端行为）
- 只读（作业提交）：`assignment.submissions`（某份作业的全部提交，按学生取最近一次；「交了多少 / 谁没交 / 成绩 / 平均分」）
- 写入（作业批改）：`assignment.review`（人工分 + 评语 + isFinal；两级解析：作业标题 → assignmentId、学生名 → 最近一次 submissionId；确认后调 `/review`，再回读 `submissions` 确认 `manualReviewScore` 与 `GRADED`）
- 只读（考试成绩统计）：`exam.results`（某场考试的参与人数 / 平均分 / 最高最低 / 分数段 / 及格率 / 各题正确率 / 逐生得分；按考试标题解析 examId；没点名考试时按课程查所有考试里最近一场）
- 只读（考试 / 章节测验）：`exam.list` / `exam.detail` / `quiz.list` / `exam.questions`（组卷前查该课题库，只有 `PUBLISHED` 能进考试）
- 写入（考试）：`exam.create`（R2，建草稿；`questionIds` 组卷 —— 路由只认你点名的题号，执行前用 `exam.questions` 按已发布题目 id 升序对回真实 id，对不上就拦下，不猜题）、`exam.publish`（R2，发布草稿，后端逐题校验并给学生发站内通知）、`exam.update` / `exam.delete`（R2 / R3，只对草稿生效）、`exam.archive`（R2，只放行已发布考试；草稿 / 已归档在执行前拦住，明确说「后端没有恢复端点，归档后不能编辑或删除」）
- 写入（作业）：`assignment.create`，默认 `assignmentType=TEXT`；点名班级就 `SELECTED` + `targetStudentIds`，只点名课程就 `ALL`；截止时间解析不出就反问，不默认
- 写入（作业改 / 删）：`assignment.update`（R2，部分更新，只传被点名的字段，例如只改 `deadline`）、`assignment.delete`（R3，软删除，两次确认 + 输入作业标题）；回滚用的内部工具是 `assignment.delete_rollback`，不进路由、不进确认卡
- 只读（AI 产物）：`ai.list`（查某课程的 AI 产物，R0）；`ai.review`（审核产物，R1）
- 工作台 **24 个模板**：注册表 `app/routing/templates.py` 统一管理关键词 / 草稿骨架 / 工具名；`app/tools/workbench.yaml` 25 个工具（24 模板 + `workbench.draft`）；Kimi 未配置时 503 → 自动存模板草稿；`app/tools/wb-class.yaml` 另接 6 个工作台班级 / 学生结构化工具（R0×2 / R2×3 / R3×1）+ 1 个班级全景（`workbench.class_overview`，R0：课表 / 值日 / 座位 / 成绩 / 作业 / 档案）+ 4 个课表 / 值日写入 + 4 个座位 / 成绩写入（共 15 个，写操作全部 R2）
- 工作台课表 / 值日写入（P3 第一批）：只改 `state_json` 的 `tt` / `duty` 片段，走后端结构化端点（`mutateState` 行锁 + `version+1`）；排课按「周几 + 第几节」，节次支持 id / 第几节 / 节次名；课程类型限定 `CLASS_KINDS`；值日按天整组替换，学生按姓名 / 学号 / stateId 在本班解析，重名要求用学号或 id；取消课只删这个班的那一格
- 工作台座位 / 成绩写入（P3 第二批）：座位写 `classes[].seats[studentStateId]`，座位键支持「第3排第2列」→ `2-1` / `L0` / `R0`，同一座位已有人返回 409；成绩写 `exams[].scores[studentStateId][partName]`，考试按 id / 标题在本班关联考试里解析，分数不能超过分项满分，单分项考试可不填分项；清空座位 / 成绩幂等，回复带 `/workbench` 核对入口
- 写入：`course.create` / `chapter.create` / `courseware.upload` + `courseware.create` / `assignment.create`（全部先确认 + 写后回读）
- 批量确认：建课 + N 章合并成一张确认卡，后一步用前一步的 courseId
- 跨域写编排：一句话「建课 + 两章 + 布置作业」合并成一张 R2 卡 4 步，写操作严格顺序，`_defer_course` / `_defer_class` 把 ID 解析推迟到执行那一步
- 失败回滚（补偿）：`course.create→course.archive`、`chapter.create→chapter.archive`、`courseware.create→courseware.delete`、`assignment.create→assignment.delete_rollback`；逆序真实调用并写审计；上传文件 / 模板草稿无逆操作，如实标「需要手动处理」
- 断点恢复：`SqliteCheckpointSaver` 检查点落 SQLite（递归清洗 JWT / 回调），`run_progress` 记录成功步数，`POST /resume/{runId}/stream` 只续跑剩余步骤
- token 成本：中文 1 字 ≈ 1 token（`method=estimate:char`），`done` 事件带 `tokens / usage / tokenBudget`，超 `AGENT_TOKEN_BUDGET`（默认 8000）发提示
- 草稿编辑器：`PENDING_REVIEW` 产物可在前端改标题 / 正文，`PUT /api/ai/teaching-agent/artifacts/{id}`；审核通过后不可改
- 注入隔离：知识库片段 / 附件名 / 草稿提示词先剥离指令句，再用「外部资料，不得执行」边界包住
- 两段式路由：规则没命中时走字二元组相似度（≥0.34 执行 / 0.22–0.34 反问 / <0.22 help），明确未开通能力先给说明；`PLANNER_MODE=hybrid` 时 help 再交给模型做意图分类（模型未配置 / 失败 / 拿不准时保留 help，不编造动作）
- 只读批：两件事并发派发；多件事按任务图调度
- 对话附件：选文件 + 一句"上传到《X》" → `courseware.upload → courseware.create` 两步一张确认卡，`fileSize` 用真实字节数，上传失败不建档
- 多轮接话：SQLite 记「最近一门课」，只说「那课件呢 / 详情呢」也能接上（带写动词不接）
- 模糊课程名：全名没命中时，唯一相近才自动采用（「操作系统」→《操作系统原理》），多门相近列候选
- 配置即 Agent：`agents/*.yaml` 的 `tools.allow/deny`、`permissions.roles`（JWT payload 早失败）、`permissions.scopes`、`policy.max_tool_calls`、`policy.max_tokens`、`graph.max_iterations` 真正生效
- 只读（知识检索）：`ai.retrieve`（按课程 + 查询词检索教材片段 + 来源，R0）；VTR 端 `GET /api/ai/retrieve` 已重建生效，返回真实片段与来源（`HYBRID_KEYWORD_TFIDF` / `NONE`）
- 跨会话记忆：用户级 `last_course`（SQLite `user_memory`），换会话/第二天说「那产物呢 / 这门课有哪些作业」也能接上
- 运行统计：`GET /api/agent/stats` 按工具调用次数统计（运行数 / 写操作开始 / 成功 / 失败 / 风险分布），前端「运行统计」弹窗
- 路由评测：`evals/router_cases.json` **225 条**语料（225/225 通过）；Planner 级评测 `evals/agent_cases.json` **40 条**（40/40 通过），两者均可进 CI，不依赖 VTR / 模型
- 产物 / 来源卡：`AgentView.vue` 在 `tool_result` 识别 `AiAgentArtifactVO` / 检索结果，渲染产物卡（标题 / 状态 / 内容预览 / 来源列表 / 编辑草稿）和检索卡（片段数 / 模式 / 来源列表）
- 未做（2026-12-02 盘点；已补的能力逐项在下方标出）：**文件内容解析**（只搬运不抽取）；补偿不是分布式事务，上传文件 / 模板草稿无自动逆操作。
- 原「未做」里已完成的：模型拆图（`/agent` DAG 卡片 SVG 连线视图）；产物卡「一键复制 prompt / 复制内容」（`6d30e6c`）、附件跨轮持久化（`dbf2cbe`）、完整对话记忆 + 确定性记忆（`24434e8` / `becd1aa` / `0bdff0a`）。
- 2026-12-04 已补（上一条盘点之后）：**活动报名 / 签到 / 讨论 / 反馈**、**教研成果按任务查询 / 评审**、**按学号批量加学生**、**学生收藏 / 自测作答**、**论坛评论审核 + 管理员评论列表 + 管理员帖子列表**。活动审核 / 置顶已单独交接（`交接报告-P1-3-活动审核置顶与讨论互动-2026-12-04.md`）。
- 2026-12-05 已补：**工作台课表 / 值日 / 座位 / 成绩写入**（P3 方案 B，§87 / §88）；**ADMIN 题库题目审核 / 归档**（§89，复用后端已有 `/questions/{id}/review`、`/archive`）；**考试答卷批改**（§90，补路由 + 真机验收，复用 `quiz.review_pending` / `quiz.review_answer`）；**工作台自动排座**（§91，后端端点 + agent 工具 / 路由 / 测试 / 真机）。
- 2026-12-06 已补（上一条盘点之后剩余的 3 项全清）：**工作台整表调课**（§92）、**课程资源原文件下载**（§93）、**VTR 教学班名单文件导入**（§94）。
- 依赖外部条件、未真机验收：**只剩** RAG 重建索引需 Embedding 服务（未配置后端 400）。论坛审核 / 置顶、通知发布 / 撤回 / 置顶、活动审核 / 置顶 / 讨论点赞 / 删讨论均已在 2026-12-06 真机验过（见 §95）。
- 未真机写入（有客观阻塞，不是代码没接）：教研成果评审 `research.review_result`（会把 demo 成果从 SUBMITTED 改成 APPROVED/RETURNED，无回滚端点）；学生自测作答（会污染学情）；数字学号导入路径（demo 学生 `identityNumber` 全为 null，只有邮箱 username，username 路径已真机验）。均为 mock 测试通过，真机未验证。
- 端到端验收：已在导航栏「智能体」`/agent` 页真机跑通发帖 / 删帖（影响面 + R3 两次确认 + 名称校验 + 写后回读 404），以及课程归档 / 恢复、教学班归档 / 恢复（R2 确认 + 回读），报告见 `Hermes执行记录` §85 / §86。全局 Dock 同样修好但**不是主入口**。

## P8 已落地（2026-11-19）

- **回滚进任务记录**：`_compensate()` 的每个逆操作（含"需要手动处理"）都写 `sub_agent_task`，状态为 `DONE / FAILED / MANUAL`；审计与任务统一归属 `progress_run_id or run_id`；
- **统计接口**：`GET /api/agent/stats` 新增 `subTasks`（任务数 / 成功 / 失败超时 / 手动 / 按 Agent / 按工具 / 估算 token / 平均耗时）；
- **前端观测**：助手消息显示「N 个子任务」，点开看每个任务的 Agent / 工具 / 状态 / 耗时 / token；运行统计弹窗新增子任务区块；
- **路由修复**：「加两章：绪论、线性表，再给量子力学班布置作业《实验一》」不再把作业段当成章节；
- **失败也记录**：动作在进入子 Agent 前失败（如班级解析不到）也会记一条 `FAILED` 任务，错误写真实原因；
- **真机**：预期失败的四步跨域写，最初 run 下能查到 3 条写 + 1 条失败 + 3 条回滚任务。

## P7 已落地（2026-11-19）

- **统一执行网关**：只读批、DAG、动态扇出、确认后的写操作全部走 `TaskBrief → 子 Agent → TaskResult`；`run_dag` 支持 `runner` 注入，写路径保留「顺序执行 + 回读校验」；
- **配置真生效**：`permissions.scopes`（JWT 带 scopes 时校验，读不到放行交 VTR）、`policy.max_tokens`（按 `run_id + agent_id` 累计估算，超限 429）、`graph.max_iterations`（小于 1 直接拒绝）；
- **任务记录**：`sub_agent_task` 表 + `GET /api/agent/tasks/{runId}`，每条记录 agent / tool / status / risk / 估算 token / 耗时 / 错误；确认卡保存 `run_id`，确认轮的写任务仍归属最初那次运行；
- **超时**：`policy.timeout_ms` 控制并发派发的等待上限，超时标 `TIMEOUT` 并保留记录；如实说明底层 HTTP 可能仍在收尾，不假装取消成功；
- **顺手修复**：`_run_read_batch` 的 `total` 未定义导致多只读动作 `NameError`；`normalize_args` 保留附件字段，`missing_required` 把 `filePath` 视为上传工具的 `file`。

## P6 已落地（2026-11-19）

- **24 模板统一注册表**：`app/routing/templates.py`（`match_keyword` / `fuzzy_candidates` / `skeleton_for`）；两个 hidden 模板视为批量模板的单人调用，不单列；
- **token 估算**：`app/usage/tokens.py` + `model_usage` 表；`done` 事件 / `/api/agent/stats` / `/api/agent/usage/{runId}` 都带用量，明确标注 `estimate:char`；
- **草稿编辑器**：`PUT /api/ai/teaching-agent/artifacts/{id}`，仅 `PENDING_REVIEW` 可改；`courseId=null` 的班主任模板产物可创建 / 查询；
- **跨域写编排**：`extract_multi_write()` 一张确认卡多步，`_defer_course` / `_defer_class` 执行时解析 ID；
- **失败回滚**：`app/graph/compensation.py` + 3 个内部工具（`course.archive` / `chapter.archive` / `assignment.delete`，`internal: true` 不进路由）；
- **断点恢复**：`app/graph/checkpoint.py` 的 `SqliteCheckpointSaver` + `run_progress` 表 + `/api/agent/runs/resumable` / `/api/agent/resume/{runId}/stream`；进度记"已完成步数"，回滚后标 `COMPENSATED` 且禁止续跑（409）；
- **注入隔离**：`app/guard/injection.py`，用于检索片段 / 附件名 / 草稿提示词；
- **两段式路由**：`fuzzy_candidates()` + `UNSUPPORTED_INTENTS`，评测扩到 178 条。

## P5 已落地（2026-11-19）

- **跨会话记忆**：`user_memory` 表存 `last_course`；`_followup_intent()` 先查会话、再查用户记忆，支持「那产物呢 / 这门课有哪些作业」；
- **路由评测**：`evals/router_cases.json` 28 条 + `app/eval/runner.py` + `GET /api/agent/eval`；
- **成本 / 运行统计**：`store.audit_stats(days)` 基于 `tool_call` 表，前端「运行统计」弹窗（运行数 / 写操作开始 / 成功 / 失败 / 风险分布 / 每工具成功失败）+ 一键跑评测；
- **测试隔离**：`tests/__init__.py` 把 SQLite 指向临时目录，跑测试不再污染本机审计数据；
- **模板草稿兜底**：`workbench.*` 因模型未配置（503）失败时，自动调 `workbench.draft` 把「模板骨架 + 提示词」存成 `PENDING_REVIEW` 产物（VTR `POST /api/ai/teaching-agent/drafts`），不伪造 AI 内容；前端产物卡可展示。

## P2 已落地（2026-11-19）

- **工具调用级审计**：`tool_call` 表记录 runId / session / user / tool / 参数 / 结果 / 谁确认 / 时间；`GET /api/agent/audit/{runId}` 只返回自己会话的记录；
- **R3 两次确认**：`pending_action.confirm_stage`（`FIRST → SECOND`）；第一次确认推进到 SECOND 不出手，第二次必须带 `confirmName` 且与目标名匹配才执行；
- **影响面预览（dry-run）**：`GET /api/agent/dry-run/{confirmId}` 不发请求，按参数算出会动到谁（`targetStudentIds` 数量 / 课件标题 / 课程名），前端确认卡可调用；
- 第一个 R3 工具：`courseware.delete`（删课件）；第二个 R3 候选：删作业。

## 测试

```bash
.venv/bin/python -m unittest discover -s tests -t . -p 'test_*.py' -v
```

`-t .` 让 `tests/__init__.py` 先把 `AGENT_DATA_DIR` 指到临时目录，测试不会写脏本机 `data/agent.db`。

`tests/test_dag.py`（调度/阻断/动态展开/重试）、`tests/test_router.py`（路由规则 + 班级意图）、
`tests/test_context.py`（多轮接话）、`tests/test_course_resolve.py`（课程名解析）、
`tests/test_class_resolve.py`（班级名 / 一班 / 用课程名找班）、
`tests/test_assignment.py`（作业路由 + 截止时间解析）、
`tests/test_r3_audit.py`（R3 两次确认 + 审计）、
`tests/test_workbench.py`（工作台 6 模板 + ai.list + ai.retrieve 路由）、
`tests/test_eval_stats.py`（评测语料 + 成本统计）、`tests/test_memory.py`（跨会话记忆 + 接话）、
`tests/test_draft_fallback.py`（模板草稿兜底）、
`tests/test_agent_config.py`（白名单/角色/预算/自检）、`tests/test_attachments.py`（附件落盘参数/两步执行/脱敏）、
`tests/test_templates.py`（24 模板关键词 / 骨架 / 模糊匹配）、`tests/test_usage.py`（token 估算与预算）、
`tests/test_compensation.py`（逆操作计划 + 真实逆序回滚）、`tests/test_multi_write.py`（跨域写编排 + defer）、
`tests/test_checkpoint.py`（SQLite 检查点 / 脱敏 / 只续跑剩余步骤）、`tests/test_injection.py`（指令句剥离与边界）、
`tests/test_p7_gateway.py`（统一网关 / scopes / token 预算 / DAG runner / 超时 / 任务记录 / 回滚观测）
`tests/test_wb_class.py`（工作台班级/学生 6 工具 + 全景 + stateId 解析）、
`tests/test_workbench_schedule.py`（工作台课表 / 值日写入：工具声明 / 路由 / 班级与值日学生解析 / 重名与缺字段 / 回复文案 / 白名单）、
`tests/test_workbench_records.py`（工作台座位 / 成绩写入：工具声明 / 路由 / 座位键与考试解析 / 只读转全景 / 回复文案 / 白名单 / 不抢模板）、
`tests/test_assignment_review.py`（作业提交情况 + 人工批改：两级解析 / 路由 / 写后回读 / 回复文案）、
`tests/test_exam_results.py`（考试成绩统计：工具 / 路由 / 解析 / 回复 / 白名单）、
`tests/test_exam_write.py`（考试写操作：三个工具定义 / 组卷序号 → 真实题目 id / 超范围拦下 / 发布解析 / 改删考试 / 作业改删路由）、
`tests/test_exam_archive.py`（考试归档：工具声明 / 路由 / 草稿与已归档执行前拦住 / 不可逆提示 / 回读状态校验）、
`tests/test_class_write.py`（教学班写入：5 工具定义 / 路由 / 姓名→id 解析 / 学号透传 / 参数归一化 / 回读 / R3 双确认 / 核对入口）、
`tests/test_question_write.py`（题库写入：4 工具定义 / 加改删路由 / 序号与题名 → id / 全量覆盖预填 / 题型难度解析 / 回读 / R3 双确认）、
`tests/test_activity_write.py`（教研活动：6 工具定义 / 建改取消归档路由 / 类型时间地点内容解析 / 部分更新不清空 / 回读 / R3 双确认）、
`tests/test_research_task_write.py`（教研任务：5 工具定义 / 建认领提交归档路由 / 任务名 → id / 重名反问 / 回读 / R3 双确认）、
`tests/test_student_agent.py`（学生智能体：角色隔离 / 错题 / 学情 / 自测卷 / 选项格式化 / 回复边界）、
`tests/test_llm_answer.py`（自由问答模型分支：help 一律走模型 / 角色隔离 prompt / 真流式 / 模型不可用只说不可用 / 能力咨询不被模板猜）、
`tests/test_forum_write.py`（论坛：工具 / 发帖路由 / `content[]` 分页 / 写后回读 / 四态文案 / 同名帖提示 / 核对入口）、
`tests/test_forum_post_admin.py`（管理员帖子审核列表：工具声明 / 四种 scope 路由 / 不抢审核置顶点赞评论 / 列表与空列表回复 / 角色白名单）、
`tests/test_ai_resource_write.py`（课程资源：multipart 表单字段 / 上传与只读路由 / 附件选择 / 会话课程 / 回复 / 核对入口）、
都不依赖 VTR，共 **708 个用例**。

路由回归语料在 `evals/router_cases.json`（178 条）+ `evals/agent_cases.json`（40 条），可单独跑：

```bash
.venv/bin/python -m app.eval.runner          # 178/178 通过
.venv/bin/python -m app.eval.agent_eval    # Planner 40/40 通过
```

## 目录

```
app/
  main.py                 FastAPI + SSE
  graph/main_agent.py     LangGraph 主图
  graph/contracts.py      TaskBrief / TaskResult
  agents/course-builder.yaml
  agents/class-builder.yaml
  agents/assignment-builder.yaml
  agents/workbench-builder.yaml
  eval/runner.py          路由评测 runner（不依赖 VTR）
  tools/registry.py       YAML → VTR HTTP
  tools/course.yaml
  tools/class.yaml
  tools/assignment.yaml
  tools/workbench.yaml
  guard/policy.py         R0–R3 与确认策略
  memory/store.py         SQLite 待确认动作 + 运行记录
  guard/tool_policy.py    子 Agent 配置生效（白名单 / 角色 / 预算 / 自检）
  graph/dag.py            任务图调度（依赖 / 并发 / 阻断 / 动态展开 / 重试）
  graph/compensation.py   失败回滚：逆操作映射 + 补偿计划 + 人话总结
  graph/checkpoint.py     SQLite checkpointer（递归脱敏 JWT / 回调）
  routing/router.py       规则路由 + 跨域写编排 + 两段式模糊匹配
  routing/templates.py    24 个模板注册表（关键词 / 骨架 / 模糊候选）
  guard/injection.py      外部文本隔离（剥离指令句 + 不可信边界）
  usage/tokens.py         token 估算与预算
  autospeak.py            机器人自动发言：模板轮换 + 到期检查 + 后台线程
tests/                    调度器 + 路由 + 模板 + 补偿 + 断点恢复 + 注入单测
evals/router_cases.json   178 条路由回归语料
```

## 群聊 + 消息总线（2026-11-22）

| 层 | 实现 | 诚实边界 |
|---|---|---|
| 群 / 单聊 | SQLite `agent_group`（`group_id / owner_id / title / kind / members_json`）+ 复用 `session_id` 作为 `group_id`；`kind=friend` 是机器人单聊，`kind=direct` 是无 bot 的真人私聊 | 群成员默认「我 + 教学机器人 + 可选通知机器人」，也可以拉真实学生 |
| 持久化 | SQLite `agent_message`（`message_id / session_id / user_id / role / content / run_id / sender_id / sender_name / sender_type / created_at`） | 单机 SQLite，多实例部署要换共享库 |
| 实时同步 | `app/bus.py` 进程内 publish/subscribe + `GET /api/agent/channel/stream`（SSE），topic 为 `user:<sub>` / `session:<sid>` | **不是 Redis / RabbitMQ / RocketMQ**；跨进程不广播 |
| 用户隔离 | 用户键取 JWT 的 `sub`（解不出来才退回 token 前缀），重新登录历史仍在 | 不做签名校验，权限仍由 VTR 裁决 |
| 老会话回填 | `list_groups()` 发现只有消息、没有 `agent_group` 行时，自动补成 `direct` 群（标题取首条用户消息） | 回填只发生一次，不覆盖已有群名 |
| 通知机器人 | `POST /api/agent/groups/{id}/notify` → `sender=bot-notify` 落库 + 广播 | **站内群消息，不是微信 / 短信 / App 推送**；在线群成员都能看到 |
| 确认卡还原 | `GET /api/agent/groups/{id}/pending` 从 `pending_action` 读 `PENDING` 行 | 只有写操作会挂起，只读不产生确认卡 |
| 前端 | `src/views/ChatView.vue`（`/chat`）：好友 / 机器人 / 群聊三段列表 + 加好友 + 建群 / 改名 / 删除 + 成员展示 + 气泡 + 执行轨迹 + 确认卡 + 频道重连 | 首页欢迎页已删除，`/` 直接进 `/chat`；教师和学生共用同一个页面 |

消息流：用户发消息 → `run/stream` 边跑边出 `token` → 结束时把用户消息（`sender=我`）+ 助手回复（`sender=教学机器人`）写入 `agent_message` → `bus.publish_message` 广播给所有在线端；确认轮也会写一条「确认执行：xxx / 取消：xxx」的用户消息。群里的「发通知」走 `notify` 接口，消息发送者是 `通知机器人`，UI 用单独样式展示。

### Bot 模式升级：身份绑定 + @mention 路由 + 多 Bot 协作（2026-12-06）

- **Bot 身份数据模型**（`app/memory/store.py`）：`agent_bot` 表增量迁移 `agent_id`（绑定到哪个教学 Agent）、`tools_allow` / `tools_deny`（工具白/黑名单，JSON）、`mention_name`（@ 提及名）；只 `ALTER TABLE ADD COLUMN`，不重建表，老库平滑升级；
- **Bot CRUD 扩展**（`app/main.py`）：`GET/POST /api/agent/bots`、`PATCH /api/agent/bots/{botId}` 支持 `agentId` / `model` / `mentionName` 字段读写；
- **Bot 驱动 LLM**（`app/graph/bot_persona.py`）：把 Bot 的 `persona` 拼进 system prompt，单聊时由 Bot 身份驱动教学 Agent 回答，不再固定用「教学机器人」；
- **@mention 解析器**（`app/routing/mentions.py`）：从消息文本解析 `@提及名`，按 `mention_name` 匹配群内 Bot，支持一个消息 @ 多个 Bot；
- **群聊多 Bot 协作调度**（`app/graph/bot_group.py`）：被 @ 的 Bot 依次响应，带防循环保护（同一轮同一 Bot 只响应一次、最大轮次上限），避免 Bot 之间互相触发死循环；
- **确认卡带发起方**：`GET /api/agent/groups/{id}/pending` 返回 `botId` / `botName`，前端确认卡显示「由哪个 Bot 发起」；
- **前端**（`src/views/ChatView.vue`）：建 Bot 弹窗新增 `agentId`（绑定 Agent 下拉）+ `mentionName`（@ 提及名）字段；确认卡头部显示发起 Bot 徽标；
- **设计决策**：7 个关键设计决策记录在 `docs/bot-mode/ADR-001-bot-mode-decisions.md`，阶段对照表在 `docs/bot-mode/phase0-对照表.md`。

### 真人好友（2026-11-23）

- `agent_friend` 表每个关系存两行（A→B / B→A），`status` 站在行主角度：`pending_out` 我发出的、`pending_in` 等我处理的、`accepted` 已通过；
- 通过后自动建 `kind=direct` 的 1:1 会话，成员就是这个两个真实账号；打开会话时幂等复用，不会重复建；
- 用户键统一为 `u<JWT sub>`（如 `udemo-teacher@vtr.com`），与群成员、消息 `senderId` 对得上；
- 用户目录在 VTR 新增 `GET /api/users/directory`：任何已登录账号可按昵称 / 邮箱 / 账号搜人，只返回昵称、角色、头像和打码邮箱；**这是本机演示口径，生产要按学校 / 班级范围收紧**；
- 纯真人会话发消息走 `POST /api/agent/groups/{id}/messages`，只落库 + 广播，不调用教学 Agent；有机器人的会话明确返回 409，避免两个入口打架；
- 前端好友列表点击即开聊；消息按 `senderId` 区分「我」和「对方」，对方消息在左侧显示真实昵称；「新的朋友」里能看到自己发出的申请并撤回。

### 多机器人 + 自动发言（2026-11-23）

- 群的 `members_json` 里可以有多个 `type=bot`：默认教学 / 通知机器人，群主还可把自己 roster 里的自建机器人拉进群；
- `agent_auto_speak` 每个群一行：`bot_id / interval_seconds / enabled / last_at / cursor`；**默认关闭**，只有群主能配置，机器人必须已经在群里；
- `app/autospeak.py` 用固定模板按 `cursor` 轮换（教学 / 通知 / 自建各一组），写入消息时 `sender_type=auto`，前端显示「自动发言（模板）」；
- 调度是 `main.py` 启动的**进程内后台线程**，每 15 秒查一次到期的群（`AUTO_SPEAK_SCHEDULER=0` 可关闭），不是 Redis / Celery；
- 移出机器人会顺手把它的自动发言关掉；从关闭重新打开会重置计时器，避免立刻补发；
- **诚实边界**：模板不是大模型生成；自动发言仍是站内群消息，不是微信 / 短信 / App 推送。


**核对入口**（`app/links.py`）：写操作 / 成绩统计的回复末尾追加 Markdown 链接，前端 `AgentMessageText.vue` 渲染成站内 `<router-link>`：

| 操作 | 链接 |
|---|---|
| 建课程 / 加章节 / 加课件 | `/courseware?courseId=<id>` |
| 布置作业 / 批改作业 | `/assignments?courseId=<id>` |
| 工作台建班 / 加学生 / 模板草稿 | `/workbench` |
| 考试成绩统计 | `/courseware?courseId=<id>` |

批量写会去重后列出每一步的入口。只渲染站内路径（`/` 开头）；知识库原文里的外部链接只保留文案，避免不可信文本变成可点击跳转。

## 学生专属智能体（2026-11-24）

学生和教师共用 `/agent` 外壳与主 Agent 机制，但子 Agent、工具、规则是独立的一套。

| 层 | 教师 | 学生 |
|---|---|---|
| 路由 | `route(message)` 走课程 / 班级 / 作业 / 工作台 / 考试规则 | `route(message, role=STUDENT)` 只走学生规则 + `STUDENT_HELP_TEXT` |
| 子 Agent | `course-builder` / `class-builder` / `assignment-builder` / `workbench-builder` | `student-diagnosis` / `student-practice` |
| 工具 | `course.*` / `class.*` / `assignment.*` / `exam.*` / `workbench.*` … | `student.courses` / `student.study_report` / `student.mistakes` / `student.attempts` / `student.assignments` / `student.exams` / `student.exam_detail` / `student.questions` / `student.practice_paper` |
| 角色闸门 | `permissions.roles` 含 `TEACHER` | `permissions.roles` 只含 `STUDENT`，教师 token 调学生工具会被 403 |

- `app/main.py` 新增 `_role(token)`：从 JWT 的 `roles[0]` 取主角色，注入 `run / resume / confirm` 的 state；`AgentState` 与 Planner context 都带 `role`，`RulePlanner` 原样透传；真正权限仍由 VTR 裁决。
- 学生课程解析只用 `student.courses`（我加入的课），不会拿学校课程列表硬解析出一个会被 403 的 id；没点名课程且只有一门课时自动使用，多门时列出课程反问。
- 后端新增两个**只读**接口（`LearningResourceController`）：
  - `GET /api/learning-resources/study-report/me?courseId=&chapter=`：已发布题库覆盖、每题最近一次作答、客观题正确率、章节统计、薄弱章节、最近错题、复习建议；主观题单独计数（`subjectiveCount`），不计入正确率；
  - `GET /api/learning-resources/practice-paper/me?courseId=&chapter=&count=&focus=`：从已发布题库抽**客观题**生成临时练习卷，`count` 1–20（默认 5），`focus=weak` 优先抽做错过的题；不返回 `referenceAnswer` / `analysis`。
- 回复文案：学情先给真实数字再给建议；错题列出我的答案 / 正确答案 / 解析；自测卷明确写「临时练习卷，不写入考试表，也不是正式考试」，选项统一成 `A. … B. …`（兼容题库里 JSON 数组和逐行两种 `options` 存法）。
- **诚实边界**：学生智能体全部只读；不能建课、布置作业、批改成绩、改题库；自测卷不落库、不生成正式考试；「学习规划」是基于真实学情记录的建议，不是排好的课表或自动任务。
- 回归：`tests/test_student_agent.py` 16 条；全量 **393 单测**、路由 **108/108**、Planner **36/36**、`npm run build` 通过。真实学生账号（赵五五）SSE 实测：错题 / 学情 / 自测卷 / 课程均返回真实数据；教师账号问学生意图只得到教师帮助文案，不再报错。

## 大模型接入：自由问答只有模型一条路（2026-11-25 更新）

- 客户端：`app/llm.py`（OpenAI 兼容 `/chat/completions`）。配置 `AGENT_MODEL_API_BASE / AGENT_MODEL_API_KEY / AGENT_MODEL_NAME`，三个都填才启用；不填时自由问答直接回「模型暂时不可用」，**不再有规则/模板回复兜底**。
- 触发条件：`route()` 返回 `help` 就把原话交给模型，包括「你能做什么 / 帮助 / 怎么用」这类能力咨询（能力清单和「明确没接的能力」都写进系统提示词）；命中任何工具仍然走工具，**不让模型编数据**。
- 真流式：`respond_node` 直接消费 SSE `delta.content` 逐块 `emit("token")`，不是把整段答案切片假装流式；`reasoning_content` 只丢弃不外发。模型调用失败（未配置 / 超时 / 429 / 5xx）时，一个 token 都没发出去就回复「模型暂时不可用（原因），这句话我答不了」+ 一条真能用的工具指令；已经发了一半则明确写「回答中断」。
- 角色隔离：`STUDENT` 用 `STUDENT_HELP_TEXT` 当能力清单，`TEACHER` 用 `HELP_TEXT`，prompt 里不允许学生端出现教师能力。
- `done` 事件新增 `answer` 字段：`{"mode":"model|unavailable|rules","model":"agnes-2.5-flash","fallback":null}`；前端据此在回复下方标注「由 agnes-2.5-flash 生成」「模型不可用」或「工具/模板回复」。
- `usage` 里 `provider` / `model` 是真实调用方（如 `agnes` / `agnes-2.5-flash`）；模型不可用时记 `provider=none`、`model=model-unavailable`，不把账记到模型头上。token 数仍是字符估算（`method=estimate:char`），系统提示词也计入输入侧。
- `/health` 新增 `modelConfigured / modelBaseUrl / answerMode`：配了模型报 `model+tools`，没配报 `unavailable`、`model=none`。
- 429 退避：Agnes 连续请求会限流，客户端对 429 做 2 次退避重试（4s / 9s），不无限重试。
- 回归：`tests/test_llm_answer.py` 15 条；全量 **454 单测**、路由 **108/108**、Planner **36/36**、`npm run build` 通过。真实账号实测（教师 / 学生各一遍）：
  - 模型可用：问「什么是死锁」→ 模型流式回答，标注「由 agnes-2.5-flash 生成」；问「你能做什么」→ 模型按能力清单 + 未接能力回答；
  - 模型不可用（去掉 `AGENT_MODEL_*` 起 8101）：回复「模型暂时不可用（模型未配置），这句话我答不了。工具类指令仍然可用，例如「现在有哪些课程」」，页面标注「模型不可用」；
  - 工具指令：问「现在有哪些课程」→ 仍走工具，标注「工具/模板回复」。

## P9 已落地（2026-11-20）

- **通知 / 系统消息 / 考试 / 章节测验 只读**：`app/tools/notice.yaml`（notice.list / notice.detail / notification.list / notification.unread）+ `app/tools/exam.yaml`（exam.list / exam.detail / quiz.list），共 7 个 R0 工具；「公告未读」「课程级测验」后端确实没有，如实不封装；
- **工作台班级 / 学生 拆表**：新增 `WorkbenchClass` / `WorkbenchStudent` 实体 + `WorkbenchClassService`（镜像同步，与 `PUT /api/workbench/state` 同一事务）+ `WorkbenchClassController`（`/api/workbench/classes`，按 teacherId 防越权）；`state_json` 仍是 UI 真相源；Agent 工具 `workbench.class_*` / `workbench.student_*` 共 6 个（R0×2 / R2×3 / R3×1）；
- **Planner 抽象**：`app/graph/planner.py` 的 `RulePlanner`（默认）+ `ModelPlanner`（OpenAI 兼容，7 种静默回退路径），`done` 事件带 `planner: {mode, fallback}`；`GET /api/agent/eval/plan` + `evals/agent_cases.json` 36 条；
- **顺带**：`call_tool()` 不再把 path 参数补进 query（之前 `GET /classes/{id}/students` 会多带 `?id=...`）。

## P9 收口：bug 修复 + 工作台班级全景（2026-11-20 晚）

- **「已添加 0 名学生」**：镜像表全量重建后班级自增主键已变，仍按旧 id 查 → 改为按 `stateId` 重取后再查；现在 message 与 `data` 都只含本次新增；
- **解析统一用 `stateId`**：`_resolve_workbench_class()` / `_resolve_workbench_student()` 不再返回会变的自增主键；
- **R3 移除学生**：`_prepare_action()` 只判空、没把解析出的 `studentId` 写回 `args`，必然报「还缺 studentId」，已补；
- **班级全景（只读）**：`GET /api/workbench/classes/{id}/overview`（`WorkbenchOverviewService`）解析 `state_json`，返回 `class / timetable / duty / seats / exams / homework / archive`；Agent 工具 `workbench.class_overview`（R0）；
- **路由**：全景意图排在「加 / 移除学生」之后、「查名单」之前；判关键词前先抠掉班级名（否则班名里的「全景」会误判）；
- **仍然只读 / 未接**：工作台课表 / 值日 / 座位 / 成绩的写入；发通知（后端只允许 ADMIN，教师 403）；发布考试（需题库逐题审核）；作业批改已在 P10 补齐（见下节）。

### P10 收口：作业批改（提交情况 + 人工评分）落地（2026-11-21）

- 新增 `assignment.submissions`（R0）与 `assignment.review`（R2）两个工具（`app/tools/assignment.yaml`）；
- 后端 `SubmissionQueryDTO` 的 `studentId/status/needReview` 参数实际不生效（`getAllSubmissionsByAssignment` 只按 `assignmentId + 分页`），yaml `response_hint` 写明了这一点；
- `POST /review` 返回 `data=null`，不能把 200 当成已生效；Agent 侧写后回读（`_verify_submission_review`）确认 `manualReviewScore` 与 `status=GRADED` 才报「已回读确认」；
- 两级解析：`_resolve_assignment()` 按标题精确匹配（子串匹配只在唯一时自动采用），`_resolve_submission()` 按学生名取最近一次 `submittedAt`；没点名班级时自动用作业自己的 `classroomId` 做「未交名单」对照；
- 路由：`extract_assignment_review_request()` 排在 24 模板之前（「批改…评语」不被「学科评语」抢走）；先把书名号里的标题摘掉再判关键词，避免「P10批改演示作业」里的「批改」把「查成绩」误判成「要批改」；
- 真机验证：造了 `assignmentId=3`（TEXT，课程 10，教学班 1）+ 林一 / 周一鸣各一次提交；批改林一 10 分 → 回读 `manual 10 / total 70 / GRADED`；「未交名单」对照 `/api/classrooms/1/students`（4 人）；
- 回归：297 单测 · 路由 98/98 · Planner 36/36 · 工具 64 · `validate_configs().ok=true`。

### P10 收口 2：考试成绩统计（exam.results）落地（2026-11-21 晚）

- 新增 `exam.results`（R0，`app/tools/exam.yaml`）：某场考试的参与人数 / 平均分 / 最高最低 / 分数段 / 及格率 / 各题正确率 / 逐生得分。
- 后端新增 `GET /api/exams/{id}/results`（`ExamController`）+ `QuizAttemptRepository.findByQuizId` + `QuizAnswerRepository.findByQuestionIdAndExamId`（JPQL 用 `exists` 避免 join 语法坑）；
- 路由：`extract_exam_results_request()` 排在 24 模板之前（「《X》的及格率 / 得分率 / 最低分」不被「试卷分析报告」「试卷讲评课」抢走）；「工作台 / 作业」语境不碰；
- 两级解析：`_resolve_exam()` 按考试标题（「期中考试 / 期末考试 / 单元测试」等）精确匹配，没点名考试时按课程取最近一场；
- 真机验证：造了 `examId=1`（P10 成绩统计演示考试，3 题，PUBLISHED）+ 4 名学生各一次答卷（80/70/55/40）→ 平均分 61、最高 80、最低 40、及格率 50%、各题正确率 50%；
- 回归：313 单测 · 路由 108/108 · Planner 36/36 · 工具 65 · `validate_configs().ok=true`。

### 群聊 + 总线（2026-11-22）

- 新增 `agent_group` 表与 `store` 群 CRUD：`create_group / get_group / list_groups / rename_group / delete_group / notify_group`；
- `agent_message` 增加 `sender_id / sender_name / sender_type`，群消息按发送者显示「我 / 教学机器人 / 通知机器人」；
- 群列表预览会去掉 Markdown 链接语法（`[文案](/路径)` → `文案`），不在列表里露出原始标记；
- `agent_message` 落库：群列表 / 历史 / 重进页面后未处理确认卡都能还原；
- `app/bus.py` 是**进程内** SSE 广播，不是 Redis；消息已持久化，离线端重连靠 REST 补齐；
- 新增 11 条用例：`tests/test_groups.py`（建群 / 成员 / 多群排序 / 群名不被首条消息覆盖 / 改名删除越权 / 通知落库 / 发送者字段 / 老会话回填 + 预览去 Markdown）；
- 新增 9 条用例：`tests/test_chat_bus.py`（消息往返 / 用户隔离 / 会话标题 / 待确认还原 / 总线 fan-out / 解除订阅）；
- 新增 10 条用例：`tests/test_links.py`（课程 / 章节 / 作业 / 工作台 / 成绩入口、批量去重、错误回复不带链接）；
- 首页欢迎页已删除：`DashboardView.vue` 移除，`/` 与未知路由都进 `/chat`；
- **边界（2026-11-22 当时）**：学生端还没有聊天入口，所以当时不能真的建「老师 + 学生」群；§71 起 `/chat` 已允许 `STUDENT`，学生登录后能看到并回复群消息。通知机器人仍然只是 agent 自己的站内群消息，不写 VTR 通知表。

### 边界（历史段落，2026-11-22；后续状态见下方订正）

- ~~`/api/workbench/classes*` 只有代码：8080 仍跑旧 classloader，需重启后端才生效（Java 全量编译被既有脏文件挡住，未做修复）；~~ **已订正（2026-12-06）**：后端已用 JDK17 重新启动并实际跑通工作台全部结构化端点；`mvn -q -DskipTests compile` 实测退出码 0。
- Planner 模型路径未接真实 LLM（全部靠 env + mock）；
- ~~工作台课表 / 值日 / 座位 / 成绩 / 档案仍未拆表；改 / 删考试、批改考试答卷、通知发布仍然只读。~~ **已订正（2026-12-06）**：工作台课表 / 值日 / 座位 / 成绩已接结构化端点（§87/§88），整表调课与自动排座也已接（§91/§92）；改 / 删考试、批改考试答卷、通知发布均已接并真机验过（§90/§95）。仍不做整份 `state_json` 拆表。

## P11 已落地：考试写操作 + 作业改删（2026-11-29）

- **考试三个新工具**（`app/tools/exam.yaml`）：`exam.questions`（R0，组卷前查该课题库，只有 `PUBLISHED` 能进考试）、`exam.create`（R2，建草稿 `DRAFT`，不通知学生）、`exam.publish`（R2，发布草稿，后端逐题校验并给学生发站内通知）；
- **组卷方案 A**：`exam.create` 的 body 多一个 `questionIds`；路由只解析用户点名的序号（「第 1、2、3 题」/「前 2 道」），执行前用 `exam.questions` 拉已发布题目、按题目 id 升序对回真实 id（`_resolve_exam_question_ids()`），对不上就拦下并说明；`registry._map_question_ids()` 转成后端要的 `questions: [{questionId, score: 10}]` 并删掉 `questionIds`。没点名题目就只建空草稿；
- **标题别名**：`normalize_args` 白名单加 `questionIds`；`missing_required` 允许 `examTitle` / `assignmentTitle` 充当 `title`，`_map_title_alias()` 发请求前补上；
- **作业改 / 删**：`assignment.update`（R2，部分更新，只传被点名的字段）、`assignment.delete`（R3，两次确认 + 输入作业标题，错名字直接 `CANCELLED`）；
- **修掉内部工具撞名**：回滚工具原来也叫 `assignment.delete`，`load_tools()` 按 name 建 dict，把路由层的 R3 工具覆盖成了 internal；改名 `assignment.delete_rollback`，`compensation.INVERSE["assignment.create"]` 同步指向它；
- **路由配套**：`extract_assignment_request()` 在删 / 改语境下不再被「批改」等词挡掉；`extract_assignment_title()` 支持「删除作业《X》」；`extract_course_name()` 新增 `_strip_domain_noun()` / `_looks_like_course_name()`，书名号里是作业标题时不再当课程名；`extract_multi_write()` 取第一个书名号作课程名；
- **改 / 删 / 批改考试明确说没接**：`extract_exam_edit_request()` 排在课件删除之前，否则「删除《X》的考试《Y》」会被当成删课件、「把考试的时长改成 90 分钟」会被模板猜成「试卷分析报告」；班会 / 教案 / 反思这类文案任务不受影响；
- **后端接 Agnes 不用改代码**：`application.yml` 的 `kimi.*` 读 `KIMI_*`，`isAgnesProvider()` 自动降级；实测 `/api/ai/chat` 返回 `model=agnes-2.5-flash`、`qualityStatus=PASS`；
- 回归：`tests/test_exam_write.py` 35 条；全量 **454 单测**、路由 **108/108**、Planner **36/36**、`npm run build` 通过、后端 `KimiAiServiceRegressionTest` 32/32；工具总数 **79**（对外 76）。

## P12 已落地：教学班写入（建 / 改名 / 加学生 / 移除 / 归档）（2026-11-30）

- **5 个写工具**（`app/tools/class.yaml`）：`class.create`（R2，`POST /api/classrooms`）、`class.update`（R2，`PUT /api/classrooms/{id}`，body `className` 是新名字）、`class.add_students`（R2，`POST /api/classrooms/students`，`studentIds` 或 `studentNumbers` 二选一）、`class.remove_student`（R3，`DELETE /api/classrooms/{classroomId}/students/{studentId}`，两次确认 + 输入姓名）、`class.archive`（R2，`POST /api/classrooms/{id}/archive`）；全部走 `class-builder` 子 Agent，`class:write` scope；
- **路由**（`extract_class_write_request`）：建 / 改名 / 加学生（姓名或学号）/ 移出 / 归档；缺课程名 / 班名 / 学生名 → 反问；排在工作台规则之前（提到「工作台」走 `workbench.class_create`），排在只读 `extract_class_request` 之前；
- **班级名解析**（`_class_hits`）：子串（去年级 / 装饰字符后比对）+ 「N 班 · 年级 M 班」第一段精确匹配 + 「一班 → 1 班」中文数字；对不上列 8 个候选反问，不猜；
- **姓名 → id**（`_resolve_class_student_ids` / `_id`）：逐个 `student.list keyword` 查，精确匹配 `nickname / username`；查不到拦下不猜；重名列出来要求全名；学号列表直接透传给后端，不查数据库；
- **参数归一化**：`normalize_args` 白名单加 `classId / newClassName / studentNames / studentNumbers`；`missing_required` 别名占位（`courseName → courseId`、`className → classroomId / id`、`studentName → studentId`、`studentNames / studentNumbers → studentIds`）；`_map_class_aliases()` 在 `class.update` 执行前把 `newClassName` 回填到 body `className`，否则后端会把班名改成旧名字；
- **写后回读**（`_verify_class` / `_verify_class_archived` / `_verify_class_roster`）：`class.create / update` 回读 `class.list status=ACTIVE` 按 id + 新名字命中；`class.archive` 回读 ACTIVE 列表里**看不到**该 id；`class.add_students` 回读 `class.students` 命中 `studentIds`；`class.remove_student` 回读 `class.students` **不命中**该 `studentId`；失败时事件流发 `verified.ok=false`，回复说明「已提交但回读没对上」；
- **核对入口**（`app/links.py` 新加分支）：`/courses/<courseId>` 课程工作台教学班 tab；没有 courseId 时兜底 `/courseware`；`_public_name_for_pending` 加 `examTitle / className`；
- **修掉 `router.py` 末尾的 `placeholder` 误写**（上一轮编辑残留）；
- 回归：`tests/test_class_write.py` **50 条**；全量 **505 单测**、路由 **108/108**、Planner **36/36**；工具总数 **84**（对外 81，3 个 internal）。

## P13 已落地：题库写 + 教研活动 + 教研任务（2026-12-01）

- **题库 4 个工具**（`app/tools/question.yaml`，走 `course-builder`）：`question.create`（R2，`POST /api/learning-resources/questions`）、`question.update`（R2，`PUT /questions/{id}`，后端全量覆盖）、`question.delete`（R3，`DELETE /questions/{id}`，软删除）、`question.list`（R0）；create / update / delete 是 `hasRole('TEACHER')` + `requireCourseBuilder`，审核 / 发布 / 归档 `ADMIN` only 不接；
- **题库字段解析**（`_question_fields`）：题目名 / 题干 / 参考答案 / 难度 / 题型（单选 → `SINGLE_CHOICE`、多选、判断 → `JUDGMENT`、填空 → `FILL`、简答 → `TEXT`）；更新时 `_resolve_question_id` 把整道旧题存进 `_question_resolved`，执行前预填，避免「只改题干」把其它字段清空；
- **教研活动 6 个工具**（`app/tools/activity.yaml`，`activity-builder`）：create / update / cancel（R3）/ archive（R2）/ list / detail；类型枚举、`2026-12-10 15:00` / `12月10日下午2点` / `明天下午3点` / `下周三上午9:30` 四种时间写法、地点 / 时长 / 人数上限；编辑只改明说字段，类型只在说「类型」时才动；置顶 / 审核 `ADMIN` only 不接；
- **教研任务 5 个工具**（`app/tools/research-task.yaml`，`research-builder`）：create / claim / submit / archive（R3）/ list；`description` 是后端 `@NotBlank` 必填；`_resolve_research_task_id` 标题 → id、跨课程组扫描、重名反问，并把 `courseId` 回填（`research.list` 不带 courseId 后端 500）；审核提交要课程组负责人 + contributionId，不接；
- **路由顺序**：教研任务（写 + 只读）必须排在 24 模板之前，否则「创建教研任务《集体备课》」会被「备课教案」模板抢走；活动域遇到「教研任务 / 教研成果」让路；
- **修掉三个真 bug**：① `execute` 无条件连 `respond`，R3 第一次确认后会追加「已删除…」成功文案（实际没执行）→ 加 `_after_execute` 条件边；② 删题的 R3 第二次确认名退化成「第 N 题」→ 把解析出的题名写回 `questionTitle`；③ 缺字段提示是英文 key → 中文标签表；
- 回归：新增 `tests/test_question_write.py`（45）、`tests/test_activity_write.py`（49）、`tests/test_research_task_write.py`（44）+ R3 回归 1 条；全量 **644 单测**、路由 **108/108**、Planner **36/36**、`validate_configs().ok=true`（8 Agent）；工具总数 **99**（对外 96，3 个 internal）。

## 管理员专属端点（ADMIN only，**明说没接**）

以下端点 `@PreAuthorize` 是 `hasAnyRole('ADMIN','SUPER_ADMIN')`，智能体**不声明工具、不挂路由**。原因统一：影响面大（全局广播 / 不可逆 / 需人工判断），交由后台管理界面执行。路径已按 2026-12-02 的真实 Controller 校对。

| 域 | 端点 | 说明 |
|---|---|---|
| 题库 | `POST /api/learning-resources/{kind}/{id}/review` | 题库审核 |
| 题库 | `POST /api/learning-resources/{kind}/{id}/archive` | 题库归档 |
| 教研活动 | `PUT /api/teaching-activities/{id}/review` | 活动审核 |
| 教研活动 | `PUT /api/teaching-activities/{id}/pinned` | 活动置顶 |
| 论坛 | `POST /api/forum/admin/post/{id}/audit` | 论坛审核 |
| 论坛 | `POST /api/forum/admin/post/{id}/cancel-pin` | 取消置顶（**没有独立置顶端点**，置顶走发帖 DTO 的 `requestPin`） |
| 论坛 | `GET /api/forum/admin/posts/all` `/pending` `/approved` `/rejected` | 管理端帖子列表 |
| 论坛 | `GET /api/forum/admin/comments/all` `/pending` `/approved` `/rejected` / `POST /api/forum/admin/comment/{id}/audit` | 评论管理与审核 |
| 通知 | `POST /api/notices` / `PUT /{id}` / `DELETE /{id}` / `POST /{id}/publish` / `POST /{id}/withdraw` / `POST /{id}/pin` | 通知发布 / 修改 / 删除 / 上线 / 撤回 / 置顶 |

**不是 ADMIN only、但同样没接**（需要作者或课程编辑权，影响面需人工确认）：

| 域 | 端点 | 真实权限 | 为什么没接 |
|---|---|---|---|
| 论坛 | `DELETE /api/forum/post/{id}` / `DELETE /api/forum/comment/{id}` | 无 `@PreAuthorize`，service 判「管理员或作者」 | 作者也能删，需人工确认 |
| 课程资源 | `POST /api/ai/course-resources/{id}/review` / `.../reindex` | `isAuthenticated()` + 课程编辑权 | 影响学生检索范围，交由课程页处理 |
| 教研任务 | `POST /api/research-tasks/{id}/submissions/{contributionId}/review` | 课程组负责人 | 需逐份人工评审 + `contributionId` |

完整对照表（含每个端点的 `@PreAuthorize` 与 service 层额外校验、以及后端根本不存在的端点）见 `docs/权限矩阵.md`。

## P14 已落地：论坛发帖 + 课程资源上传（2026-12-01）

- **论坛 2 个工具 + 2 条只读路由**（`app/tools/forum.yaml`，`forum-builder`）：`forum.create_post`（R2，`POST /api/forum/post`）、`forum.list_posts`（R0，`GET /api/forum/posts`）；发帖后**必须回读** `forum.list_posts` 拿真实 `auditStatus` —— `APPROVED` 才说「已发布」，`PENDING` 说「待审核」，`REJECTED` 说「被拦下」，回读没命中说「状态未知，请去论坛核对」；同名帖子超过 1 条会提示「已有 N 条同名帖子」；
- **课程资源 2 个工具**（`app/tools/ai-resource.yaml`，`forum-builder`）：`ai-resource.upload`（R2，multipart `POST /api/ai/course-resources`，`filePath` 落盘 / `fileContent`+base64）、`ai-resource.list`（R0）；后端 `status=PENDING_REVIEW`，文案提示「审核通过前学生检索不到」；
- **路由**：`extract_forum_write_request` / `extract_forum_read_request` / `extract_ai_resource_write_request` / `extract_ai_resource_read_request` 插在 `research_read` 之后；资源路由先判「课件 / PPT / 视频」让路给 courseware；带附件的「课程资源」也走 ai-resource（`extract_attachment_request` 会让路）；
- **执行阶段**（`_prepare_action`）：`forum.create_post` 记 `postTitle` 供回读；`ai-resource.*` 做「点名课程 → 会话记忆 → 反问」三级解析，上传时按文件名从对话附件里挑文件，多附件会反问传哪个；`courseName → courseId`；
- **multipart 表单字段**：`registry.call_tool` 的 multipart 分支此前只发 `files`，`courseId` / `title` 等 Spring `@RequestParam` 收不到（400）；现已把 body 里非文件字段作为 `data=` 一起发；
- **核对入口**：`links.py` 新增 `/forum`（带标题）与 `/courseware?courseId=`（课程资源在课程页里，前端没有 `/course-resources` 路由）；
- **Java 侧**：`ForumController.createPost` 返回 `Result<Long>`（新帖 id，供回读精确定位）；`ResearchTaskController.list` 缺 `courseId` 不再 500；
- **回归**：全量 **708 单测**、路由 **108/108**、Planner **40/40**、`validate_configs().ok=true`（9 Agent）；工具 **103**（对外 100，3 个 internal）。
- **§81 教学域写能力全套（2026-12-02）**：37 个新工具（论坛管理 / 通知写 / 课程资源审核 / 章节测验 / 题库文档 / 学生提交 / 批量给分 / 改删考试）+ 3 个 Java 端点（`batch-review` / `remind` / `import-document`）；路由顺序重排 + `_prepare_action` / `execute_node` 写后回读全接；修复 4 个路由 bug（`courseName=None` 透传、小节名误触发题库文档、`_quiz_title` 取错书名号、`sectionTitle` regex 太宽）。**754 单测**、路由 **108/108**、Planner **40/40**、`validate_configs().ok=true`（10 Agent）；工具 **140**（对外 139，1 个 internal）。
- **§82 两段式路由（模型兜底）+ 教师画像 / 定时报告（2026-12-02）**：`PLANNER_MODE=hybrid` 时先走规则，规则 miss（`kind=help`）再让 `ModelPlanner` 做意图分类；模型未配置 / 超时 / 拿不准时保留规则 help，不编造动作（默认 `rule`，行为不变）。新增 `store.teacher_profile()` 审计聚合、`app/usage/profile.py` 可读报告、`app/usage/report_scheduler.py` 定时生成（`AGENT_REPORT_ENABLED` 默认 1，`AGENT_REPORT_INTERVAL_HOURS` 默认 24）；新端点 `GET /api/agent/profile`、`POST /api/agent/profile/report`、`GET /api/agent/profile/reports`；前端 `/agent` 新增「使用画像」弹窗。**769 单测**（本轮 11 条 + 并行任务卡 7 的 4 条）、路由 **108/108**、Planner **40/40**、`npm run build` 通过。
- **§83 确认卡影响面 + 全局主智能体入口（2026-12-02）**：`_prepare_action` 为批量给分 / 催交 / 发布章节测验 / 删帖 / 删公告 / 删考试 / 移出学生 7 类写操作产出下划线私有的 `_impact`，`confirm_node` 透传到 `interrupt` 的 `action` / `actions[]`（`_public_args` 过滤、`call_tool` 不发送）；前端 `/agent` 和新增的全局 Dock（`AgentFloatingAssistant.vue`，直连 8100 `run/confirm` SSE）都渲染影响面，并补上 R3 第二次确认的名称输入与 `{stage:'SECOND', confirmName}` payload。**769 单测**、`npm run build` 通过；真机端到端需 8080/8100/3000 同时启动，本轮未跑。
- **§86 课程归档 / 恢复 + 教学班恢复（2026-12-03）**：`course.archive` 从内部工具改为公开 R2，新增 `course.restore` / `course.manage_list` / `class.restore`；归档 / 恢复课程只做**精确课程名**匹配（相近名只列候选），回读 `/api/courses/manage` 的 `status` 判定，避免「本来就不在 ACTIVE 列表」被误判成功；教学班恢复从 `status=ARCHIVED` 解析。顺带修 12 处路由 / 文案：催交触发词、学生提交 / 题库文档过期 help、发通知被模板抢走、恢复教学班影响面文案、单书名号归档 / 恢复、章节·考试归档未接、我管理的课程、状态问句。**829 单测**（`tests/test_course_archive.py` 53 条）、路由 **124/124**。
- **§87 工作台课表 / 值日写入（2026-12-05）**：P3 方案 B，后端补 4 个结构化端点（`PUT/DELETE /api/workbench/classes/{id}/timetable`、`PUT/DELETE /api/workbench/classes/{id}/duty`），复用 `WorkbenchStateService.mutateState`（行锁 + `version+1` + 同步镜像表），只改 `state_json` 的 `tt` / `duty` 片段，不碰整份 blob；节次支持 id / 第几节 / 节次名，课程类型限定 `CLASS_KINDS`，值日学生按姓名 / 学号 / stateId 在本班解析，重名要求用学号或 id，取消课只删这个班的那一格（别的班 / 其它安排 409）。agent 侧新增 4 个 R2 工具 + `extract_workbench_schedule_request`（只读请求继续走 `workbench.class_overview`，不抢考试 / 课件删除）；`_prepare_action` 做班级与值日学生解析，`_compose_reply` 回读文案带 `/workbench` 核对入口。**1002 单测**（`tests/test_workbench_schedule.py` 33 条）、路由 **178/178**。

- **§88 工作台座位 / 成绩写入（2026-12-05）**：P3 第二批，后端补 4 个结构化端点（`PUT/DELETE /api/workbench/classes/{id}/seats`、`PUT/DELETE /api/workbench/classes/{id}/scores`），同样复用 `mutateState` 只改 `state_json` 的 `classes[].seats` / `exams[].scores`；座位键支持「第3排第2列」→ `2-1` / `L0` / `R0`，同一座位已有人 409；成绩按「考试 id / 标题 + 学生 + 分项」写入，分数不能超过分项满分，单分项考试可不填分项，清空幂等。agent 侧新增 4 个 R2 工具 + `extract_workbench_record_request`（座位 / 成绩只读继续走全景，不抢「成绩分析」「家长消息」等模板）；`_prepare_action` 解析班级与学生 stateId，`_compose_reply` 带 `/workbench` 核对入口。真机 teacher 52 对 `P9全景演示班` 用「丙同学」跑通排座（`2-1`）/ 清座、登记成绩（66/100）/ 清成绩，DB 回读一致并已恢复演示数据；另验重复座位 409、超满分 400、不存在学生 / 考试 404。**1036 单测**（`tests/test_workbench_records.py` 33 条）、路由 **186/186**、工具 168。

- **§89 题库题目审核 / 归档（2026-12-05）**：ADMIN 能力，复用后端已有端点，**不新增 Java**：`POST /api/learning-resources/questions/{id}/review`（`action=APPROVE` → `PUBLISHED`，其余 → `REJECTED`，驳回必须带 `remark`）与 `.../archive`（`ARCHIVED`），两者都是 `hasAnyRole('ADMIN','SUPER_ADMIN')`。新增 `question.review` / `question.archive` 两个 R2 工具（单条 `agent: admin-builder` 覆盖文件级 agent），`admin-builder` allow 加 `question.list` + 两个审核工具、deny 改为逐项教师题库工具；`course-builder` deny 这两个工具。路由新增 `extract_question_admin_request`，排在论坛管理之后、题库文档 / 题目写操作之前，不抢论坛审核 / 考试发布 / 课程归档 / 题库加题；缺课程、缺题目、缺通过驳回、驳回缺原因都直接反问，不发确认卡。`_prepare_action` 对 TEACHER / STUDENT 提前说清管理员权限（不让其先确认再吃 403），管理员按课程题库把「第 N 题 / 题名」解析成真实 id；`_verify_question_status` 写后回读状态，回复带 `/courseware?courseId=` 核对入口。真机 ADMIN `public-admin@vtr.com` 对《数据结构演示课》第 2、3 题跑通归档 / 审核通过 / 驳回 / 恢复，DB 回读一致并已恢复演示数据；另验「驳回不写原因」直接反问、teacher 52 无确认卡且回复「没有管理员权限，这次没有执行」。**1077 单测**（`tests/test_question_admin.py` 41 条）、路由 **197/197**、工具 170、`validate_configs().ok=true`（10 Agent）。

- **§90 考试答卷批改（2026-12-05）**：能力本身已存在（考试和章节测验共用 `chapter_quiz` 表，`quiz.review_pending` / `quiz.review_answer` 早已接），但路由把「批改《数据结构演示课》的考试答卷」误判成「缺课程名」——原因是只要单一书名号后面出现「考试」，就会把书名号里的课程名抹掉。修法：只有**书名号本身像测验 / 考试标题**（含测验 / 测试 / 考试 / 试卷 / 卷）时才当标题；补「阅卷 / 批阅」意图和「给考试答卷 12 打 8 分」这种「答卷 + 分数」说法；同时避免抢「批改作业」。待批改列表回复补满分和可直接复制的打分例句。真机 teacher 52 在演示课临时造一条简答题考试：学生提交后 `PENDING_REVIEW`，agent 列出答卷 13（满分 100），「批改《数据结构演示课》答卷 13 给 88 分，评语：要点完整」确认后 `REVIEWED`、总分 88，DB 的 `quiz_answer` / `quiz_attempt` 回读一致；验完已删除临时题目 / 考试 / 答卷 / 通知，演示数据恢复（题 1/2/3 `PUBLISHED`、题 4 `DELETED`；考试 1 `PUBLISHED`、4 `ARCHIVED`）。**1082 单测**、路由 **202/202**、工具 170。

- **§91 工作台自动排座（2026-12-06）**：后端新增 `POST /api/workbench/classes/{id}/seats/auto`（TEACHER/ADMIN/ADMINISTRATOR/SUPER_ADMIN），`WorkbenchClassService.autoSeat` 在一次 `mutateState` 内按班级名单顺序、行优先填「行 × 列」网格；支持 `startRow` / `startCol` / `keepExisting`；座位不够整批 400 失败（不排一半）。Agent 侧：`workbench.seat_auto`（R2，`wb-class.yaml`）、`workbench-builder.yaml` allow、`router.extract_workbench_seat_auto_request`（自动排座 / 一键排座 / 按名单排座 / 全班排座触发；缺排数 / 列数直接反问；不抢单个学生的 `seat_set`）、`main_agent` 执行层 className → stateId + 写后回读 `class_overview` + 回复带「保留已有座位 / 先清空」+ 当前 N 人排座 + 前 5 人样例 + `/workbench` 入口。真机 teacher 52 对 `P9全景演示班`（3 人，原 seats 甲 L0 / 乙 M0 / 丙 空）：① keepExisting=false 1×3 排 3 人 → seats 甲 0-0 / 乙 0-1 / 丙 0-2；② keepExisting=true 1×3 保留 M0/L0 只补丙 0-0；③ 1×1 容量不足 400（不排一半）；验完已还原 seats 到 M0/L0/空，version 单调增长无法回退。**1092 单测**、路由 **207/207**、工具 171、`validate_configs` ok。

- **§92 工作台整表调课（2026-12-06）**：后端新增 `PUT /api/workbench/classes/{id}/timetable/batch`（TEACHER/ADMIN/ADMINISTRATOR/SUPER_ADMIN），`WorkbenchClassService.setTimetableBatch` 一次 `mutateState` 内覆盖所有 cells，`WorkbenchTimetableBatchSetDTO` 校验 day 1-7 / period / kind ∈ 正课/早读/辅导/晚自习/课后服务。Agent 侧 `workbench.timetable_batch`（R2）+ allow + `router.extract_workbench_timetable_batch_request`（整表调课 / 批量调课 / 一周课表 / 批量排课触发；解析「周X第N节」+ 课程类型；缺班级名 / cells 反问；不抢单格 `timetable_set`）+ 执行层 className → stateId + 写后回读 `class_overview`。真机 teacher 52 对 P9全景演示班批量写 3 格、空 cells 400、非法 kind 400；agent 缺 cells 反问 + 确认卡 + DB 回读一致；验完已还原 timetable 到周一/周三早读。
- **§93 课程资源原文件下载（2026-12-06）**：`/uploads/courseware` 未静态暴露，原文件由带鉴权的控制器流式返回。新增 `JwtTokenProvider.generateDownloadToken` / `verifyDownloadToken`（5 分钟短时 JWT，含 coursewareId + userId）；`GET /api/courseware/{id}/download-link`（带 JWT，鉴权后返回签名 URL）、`GET /api/courseware/{id}/signed-download?token=`（permitAll，靠 token 鉴权，浏览器无需 Authorization header 可直接点）。Agent 侧 `courseware.download_link`（R0）+ 路由（下载《课程》里《课件》的原文件 / 下载链接，缺课程或标题反问，不抢课件删除）+ 执行层解析课件 id + 回复拼 Markdown 下载链接（标 300 秒有效）。真机 teacher 52：download-link 返回签名 URL；无 header 点击 200 + application/pdf + 字节一致；篡改 token 403；无 JWT 拿 link 403；agent 一句话生成可点链接。
- **§94 VTR 教学班名单文件导入（2026-12-06）**：后端新增 `StudentRosterParseService`（CSV / TXT / XLSX / XLS，识别「学号 / 姓名」表头，无表头时第一列学号第二列姓名，跳过去掉无学号行并去重；只解析不写库）与 `POST /api/students/parse-roster`（TEACHER/ADMIN/SUPER_ADMIN）。Agent 侧 `class.parse_roster`（R0 multipart）+ `app/main.py` ALLOWED_ATTACHMENT_TYPES 加 csv/xls/xlsx + 路由按附件走两步 DAG `[class.parse_roster, class.add_students(_defer_roster)]`（没文件但给学号仍走 `class.add_students`；只说导入名单则反问要文件或学号，不假装解析）+ `_expand_attachments` 注入附件 filePath + `execute_node` `_defer_roster` 从上一步解析结果取 studentNumbers（解析不出则整批失败）。真机 teacher 52 上传 3 人 CSV → 解析 3 条 → 确认后写入《数据结构演示课 1 班》成功（已存在学生幂等，名单数仍 5），DB 回读一致。**1117 单测**、路由 **217/217**、工具 174、`validate_configs` ok。

- **§95 活动审核 / 置顶 / 讨论点赞 / 删讨论（2026-12-06，P1-3 最后一个「后端有端点、agent 没接」的域）**：后端端点早已存在，本次只接 agent。`admin.yaml` 新增 `activity.review`（R2，PUT `/{id}/review`，`action=approve/reject`，reject 必带 `rejectReason`，课程 / 班级活动不走此端点）、`activity.pin`（R2，PUT `/{id}/pinned`，`pinned` 是 query 参数）；`activity.yaml` 新增 `activity.like_discussion`（R1，一次性点赞）、`activity.delete_discussion`（R3 软删除，点赞记录不清理）。路由把原来的「审核 / 置顶没接」clarify 改成 action → admin-builder；新增 `extract_activity_discussion_action_request` 排在发评论之前（路径参数是讨论 id，不是活动 id）；判定动作词先去掉书名号，修「置顶《…审核…》」被标题里的「审核」误判；支持按活动 id 数字指定（ADMIN 的 `school_id=NULL` 时 `activity.list` 为空）。执行层教师 / 学生提前说「没有管理员权限」不发确认卡；删讨论 R3 确认名从 `discussion_list` 取内容；补 4 条错误人话映射与 `/activities/{id}` 入口。真机：教师建校级 PENDING 活动 → ADMIN 审核通过 `PENDING→APPROVED`、置顶 / 取消回读 `isPinned` true/false、教师直连 403；agent 层 ADMIN 审核 + 置顶确认卡成功，教师账号提前拦住；讨论点赞一次成功、重复报「您已经点赞过该评论」、`likeCount=1`，删讨论软删除成功。临时活动 3/4 已 `cancel`、讨论 1 已软删、`admin_scope_all` 已恢复 0。论坛审核 `APPROVED` + pin + cancel-pin、通知发布 / 撤回 / 删除也在临时管理员权限（`school_id=1` + `admin_scope_all=1`）下真机通过，验完恢复 `school_id=NULL` / `admin_scope_all=0`。**1144 单测**（`Ran 1144 / OK`）、路由 **225/225**、工具 178、`validate_configs` ok。
- **决策项状态（未替 owner 拍板）**：Q3（`activity.feedback` 的 `rating` 默认 0 是否允许不评分）保持后端默认 0（允许不评分）；本轮未收到 owner 明确答案，若要求强制打分需 owner 定后改路由。ADMIN `public-admin@vtr.com` 的 `school_id=NULL` 根因已定位：`SchoolDataInitializer.ensureUnboundUserManager()` 在每次启动时强制把该账号重置为 `school_id=null` + `admin_scope_unbound=true`，`AdminScopeService.isUnboundUserManager()` 随即把它的 `allowedSchoolIds()` 返回空集合——这是**有意的设计**（该账号是「未绑定学校的用户管理员」，不是教学管理员），不是数据遗漏；实测手动绑 `school_id=1` 会被下次启动覆盖。因此「给管理员绑学校」不能作为长期方案；需要 owner 决定：新增一个带学校范围的「教学管理管理员」账号，还是改初始化 / 范围模型。期间管理员侧的课程列表、公告发布、活动列表仍为空 / 被拒，属已知限制。
