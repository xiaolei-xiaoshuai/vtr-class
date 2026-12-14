<script setup>
import { computed, nextTick, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { getToken } from '@/utils/auth'
import { useAuthStore } from '@/stores/auth'
import AgentMessageText from '@/components/AgentMessageText.vue'

const authStore = useAuthStore()
const router = useRouter()
const isStudent = computed(() => authStore.isStudent)

const messages = ref([])
const bots = ref([])
const selectedBotId = ref('')
const selectedBot = computed(() => bots.value.find((b) => b.botId === selectedBotId.value) || null)
const draft = ref('')
const sending = ref(false)
const listRef = ref(null)
const fileInput = ref(null)
const attached = ref([])
const attachError = ref('')
const sessionId = ref(`web-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`)
const groups = ref([])
const pendingCounts = ref({})
const sideSearch = ref('')
const sideSearchOpen = ref(false)
const sideOnlyPending = ref(false)
const threadsByBot = ref({})
const activeThreadId = ref('')
// 外循环 v2 工作台
const outerBoard = ref(null)
const outerRecent = ref([])
const outerBoardOpen = ref(false)
const outerBusy = ref(false)
const outerFeedback = ref('')
const outerEngine = ref(null)
const outerEnginePolling = ref(false)
const outerRunning = ref(false)
const outerShowDetail = ref(false)
const outerReply = ref('')
// 方案 A「一步一屏」：由后端状态推导当前阶段（setup/auto/confirm/done）
const outerPhase = computed(() => {
  const e = outerEngine.value
  // 引擎自己在跑（后端 engine_running）就一直停在「自动完成」，别因为轮询断了退回开始页
  if (outerRunning.value || outerEnginePolling.value || e?.running) return 'auto'
  const reason = e?.exitReason || ''
  if (reason === 'all_done' || outerBoard.value?.status === 'completed') return 'done'
  if (reason === 'need_human') return 'ask'
  if (reason === 'waiting_for_user') return 'confirm'
  if (reason === 'stuck' || reason === 'max_rounds_reached' || reason === 'wall_cap_reached') return 'confirm'
  return 'setup'
})
const createOpen = ref(false)
const createKind = ref('bot')
const editingBotId = ref('')
const createTab = ref('identity')
const createForm = reactive({
  name: '', avatar: '', desc: '', persona: '',
  agentId: 'course-builder', mentionName: '', groupTitle: '',
  // OpenMausBot 对齐：身份/灵魂/能力/协作字段
  soul: '', color: 'brand', activity: 'idle',
  pinned: false, peers: '', memoryEnabled: false, mainThreadId: '',
  model: '', toolsAllow: '', toolsDeny: ''
})
const botTabs = [
  { id: 'identity', label: '身份' },
  { id: 'soul', label: '灵魂' },
  { id: 'skill', label: '能力' },
  { id: 'access', label: '协作' }
]
const activityOptions = ['idle', 'working', 'waiting-on-you', 'no-signal', 'dead', 'parked.computer']
const colorOptions = ['brand', 'blue', 'green', 'orange', 'purple', 'red']
function splitList(v) {
  return String(v || '').split(/[,，、\s]+/).map(s => s.trim()).filter(Boolean)
}

// @mention：单聊里也能 @ 到任意 Bot（不限于当前选中的）
const mentionOpen = ref(false)
const mentionQuery = ref('')
const mentionIndex = ref(0)
const draftRef = ref(null)
const mentionCandidates = computed(() => {
  const q = mentionQuery.value.trim().toLowerCase()
  return bots.value.filter((b) => {
    const name = String(b.mentionName || b.name || '').toLowerCase()
    return !q || name.includes(q)
  }).slice(0, 8)
})
function onDraftInput() {
  const caret = draftRef.value?.selectionStart ?? draft.value.length
  const before = draft.value.slice(0, caret)
  const match = /[＠@]([^\s＠@]*)$/.exec(before)
  if (!match) { mentionOpen.value = false; return }
  mentionQuery.value = match[1]
  mentionIndex.value = 0
  mentionOpen.value = mentionCandidates.value.length > 0
}
function insertMention(bot) {
  const name = String(bot.mentionName || bot.name || '').trim()
  if (!name) return
  const caret = draftRef.value?.selectionStart ?? draft.value.length
  const before = draft.value.slice(0, caret)
  const match = /[＠@]([^\s＠@]*)$/.exec(before)
  const start = match ? match.index : caret
  draft.value = draft.value.slice(0, start) + '@' + name + ' ' + draft.value.slice(caret)
  mentionOpen.value = false
  mentionQuery.value = ''
  nextTick(() => {
    draftRef.value?.focus()
    const pos = start + name.length + 2
    draftRef.value?.setSelectionRange(pos, pos)
  })
}
function onDraftKeydown(event) {
  if (mentionOpen.value && mentionCandidates.value.length) {
    if (event.key === 'ArrowDown') { event.preventDefault(); mentionIndex.value = (mentionIndex.value + 1) % mentionCandidates.value.length; return }
    if (event.key === 'ArrowUp') { event.preventDefault(); mentionIndex.value = (mentionIndex.value - 1 + mentionCandidates.value.length) % mentionCandidates.value.length; return }
    if (event.key === 'Escape') { event.preventDefault(); mentionOpen.value = false; return }
    if (event.key === 'Enter') { event.preventDefault(); insertMention(mentionCandidates.value[mentionIndex.value] || mentionCandidates.value[0]); return }
  }
  if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); send() }
}

const filteredGroups = computed(() => {
  let list = groups.value
  if (sideOnlyPending.value) list = list.filter((g) => pendingCounts.value[g.groupId])
  const q = sideSearch.value.trim().toLowerCase()
  if (q) list = list.filter((g) => `${g.title} ${g.lastMessage}`.toLowerCase().includes(q))
  return list
})
const filteredBots = computed(() => {
  const q = sideSearch.value.trim().toLowerCase()
  if (!q) return bots.value
  return bots.value.filter((b) => `${b.name} ${b.desc || ''} ${b.persona || ''}`.toLowerCase().includes(q))
})
const pinnedGroups = computed(() => groups.value.filter((g) => g.pinned))
const pinnedBots = computed(() => bots.value.filter((b) => b.pinned))

function activityLabel(a) {
  return {
    working: '工作中', 'waiting-on-you': '等待你', idle: '空闲',
    'no-signal': '无信号', dead: '已停止', 'parked.computer': '已暂停'
  }[a] || a || '空闲'
}
function activityDot(a) {
  return { working: '●', 'waiting-on-you': '◐', idle: '○', 'no-signal': '◌', dead: '×', 'parked.computer': '⊘' }[a] || '○'
}

async function loadThreads() {
  const next = {}
  try {
    // 不传 sessionId：后端按 owner 返回全部线程，刷新页面也不会丢
    const d = await apiGet('/agent-api/api/agent/threads')
    for (const th of d.threads || []) {
      if (!th.botId) continue
      ;(next[th.botId] ||= []).push(th)
    }
  } catch (error) { /* 线程为空时静默 */ }
  threadsByBot.value = next
}

async function markAgentRead(sid) {
  if (!sid) return
  try {
    await apiPost('/agent-api/api/agent/mark-read', { sessionId: sid })
    await Promise.all([loadGroups(), loadBots()])
  } catch (error) { /* 未读清除失败不影响阅读 */ }
}

async function addThread(bot) {
  try {
    const r = await apiPost('/agent-api/api/agent/threads', {
      sessionId: sessionId.value, botId: bot.botId, title: `${bot.name} 的新线程`
    })
    await loadThreads()
    showToast(`线程「${r.thread?.title || '新线程'}」已创建`)
  } catch (error) { showToast(error?.message || '创建线程失败') }
}

async function openThread(bot, thread) {
  selectedBotId.value = bot.botId
  // 线程可能属于别的会话：切到它自己的会话，保证发送与读历史落在一起
  if (thread.sessionId) sessionId.value = thread.sessionId
  activeThreadId.value = thread.threadId
  await loadHistory(sessionId.value)
  await markAgentRead(sessionId.value)
  showToast(`已切到线程「${thread.title || '未命名'}」`)
}

async function togglePinBot(bot) {
  try {
    await apiSend('PATCH', `/agent-api/api/agent/bots/${encodeURIComponent(bot.botId)}`, { pinned: !bot.pinned })
    await loadBots()
  } catch (error) { showToast(error?.message || '置顶失败') }
}

async function togglePinGroup(g) {
  try {
    await apiSend('POST', `/agent-api/api/agent/groups/${encodeURIComponent(g.groupId)}/pin`, { pinned: !g.pinned })
    await loadGroups()
  } catch (error) { showToast(error?.message || '置顶失败') }
}

function openCreate(kind, bot = null) {
  createKind.value = kind
  editingBotId.value = bot?.botId || ''
  createForm.name = bot?.name || ''
  createForm.avatar = bot?.avatar || ''
  createForm.desc = bot?.desc || ''
  createForm.persona = bot?.persona || ''
  createForm.agentId = bot?.agentId || 'course-builder'
  createForm.mentionName = bot?.mentionName || ''
  createForm.groupTitle = ''
  createForm.soul = bot?.soul || ''
  createForm.color = bot?.color || 'brand'
  createForm.activity = bot?.activity || 'idle'
  createForm.pinned = !!bot?.pinned
  createForm.peers = (bot?.peers || []).join(', ')
  createForm.memoryEnabled = !!bot?.memoryEnabled
  createForm.mainThreadId = bot?.mainThreadId || ''
  createForm.model = bot?.model || ''
  createForm.toolsAllow = (bot?.toolsAllow || []).join(', ')
  createForm.toolsDeny = (bot?.toolsDeny || []).join(', ')
  createTab.value = 'identity'
  createOpen.value = true
}

async function submitCreate() {
  try {
    if (createKind.value === 'bot') {
      const name = createForm.name.trim()
      if (!name) { showToast('给 Bot 起个名字'); return }
      const payload = {
        name,
        avatar: createForm.avatar.trim(),
        desc: createForm.desc.trim(),
        persona: createForm.persona.trim(),
        agentId: createForm.agentId,
        mentionName: createForm.mentionName.trim(),
        soul: createForm.soul.trim(),
        color: createForm.color,
        activity: createForm.activity,
        pinned: createForm.pinned,
        peers: splitList(createForm.peers),
        memoryEnabled: createForm.memoryEnabled,
        mainThreadId: createForm.mainThreadId.trim(),
        model: createForm.model.trim(),
        toolsAllow: splitList(createForm.toolsAllow),
        toolsDeny: splitList(createForm.toolsDeny)
      }
      if (editingBotId.value) {
        await apiSend('PATCH', `/agent-api/api/agent/bots/${encodeURIComponent(editingBotId.value)}`, payload)
        showToast(`机器人「${name}」已更新`)
      } else {
        await apiPost('/agent-api/api/agent/bots', payload)
        showToast(`机器人「${name}」已创建`)
      }
      await loadBots()
    } else {
      const title = createForm.groupTitle.trim()
      if (!title) { showToast('给群聊起个名字'); return }
      const d = await apiPost('/agent-api/api/agent/groups', { title, kind: 'group' })
      await loadGroups()
      const g = d.group
      if (g) await openSession(g)
      showToast(`群聊「${title}」已创建`)
    }
    createOpen.value = false
  } catch (error) {
    showToast(error?.message || '创建失败')
  }
}

async function loadPendingCounts() {
  const next = {}
  await Promise.all(groups.value.map(async (g) => {
    try {
      const d = await apiGet(`/agent-api/api/agent/groups/${encodeURIComponent(g.groupId)}/pending`)
      next[g.groupId] = (d.confirmations || []).length
    } catch (error) {
      next[g.groupId] = 0
    }
  }))
  pendingCounts.value = next
}

const draftEditor = reactive({ visible: false, id: null, title: '', content: '', saving: false, error: '' })
const toast = ref('')
let toastTimer = null
const statsVisible = ref(false)
const statsLoading = ref(false)
const stats = ref(null)
const profileVisible = ref(false)
const profileLoading = ref(false)
const profile = ref(null)
const taskVisible = ref(false)
const taskLoading = ref(false)
const taskRunId = ref('')
const taskData = ref(null)
const evalLoading = ref(false)
const evalReport = ref(null)

// 与 VTR /api/upload/courseware 的白名单一致；超出就当场拒绝，不浪费一次请求
const ATTACH_ACCEPT = '.pdf,.ppt,.pptx,.doc,.docx,.jpg,.jpeg,.png,.gif,.mp4,.webm,.ogg,.mov,.m4v,.zip,.rar,.txt,.md'
const ATTACH_EXTENSIONS = ATTACH_ACCEPT.split(',').map((item) => item.slice(1))
const ATTACH_MAX_BYTES = 10 * 1024 * 1024
const ATTACH_MAX_COUNT = 3

const TEACHER_QUICK = [
  '现在有哪些课程',
  '我有哪些教学班',
  '数据结构演示课那个班的学生名单',
  '我布置了哪些作业',
  '在《数据结构演示课》的 1 班布置作业《实验一》，下周五截止',
  '帮我写《数据结构演示课》的教案',
  '《数据结构演示课》下有哪些 AI 产物',
  '检索《数据结构演示课》里关于二叉树的讲解',
  '帮我建一门《数据结构》',
  '在数据结构下面加一章：二叉树',
  '把《操作系统原理》的详情、章节、课件一起看，汇总给我'
]

const STUDENT_QUICK = [
  '总结我最近的错题',
  '《数据结构演示课》我哪些章节比较薄弱',
  '根据我的错题给我做一个复习计划',
  '从《数据结构演示课》题库给我出 5 道自测题',
  '我加入了哪些课程',
  '我有哪些作业',
  '我有哪些考试'
]

const QUICK = computed(() => (isStudent.value ? STUDENT_QUICK : TEACHER_QUICK))
const agentTitle = computed(() => selectedBot.value?.name || (isStudent.value ? '学习智能体' : '教学智能体'))
const agentAvatar = computed(() => {
  const b = selectedBot.value
  return b?.avatar || b?.name?.charAt(0) || (isStudent.value ? '学' : 'AI')
})
const agentTone = computed(() => selectedBot.value?.color || 'brand')
const agentSubtitle = computed(() => {
  if (selectedBot.value) return selectedBot.value.desc || `Bot · ${selectedBot.value.agentId || '自定义智能体'}`
  return isStudent.value
    ? '只服务你本人：错题总结、薄弱章节、学习规划、题库自测。'
    : '主 Agent 负责理解与派发，子 Agent 只执行；写操作一律先确认。'
})
const agentBadge = computed(() =>
  isStudent.value ? '错题 · 学情 · 规划 · 自测｜只读，不改考试' : '课程 · 班级 · 作业 · 备课｜写操作先确认'
)
const agentGreeting = computed(() => {
  const b = selectedBot.value
  if (b) return b.persona || `我是${b.name}，有什么可以帮你？`
  return isStudent.value
    ? '我是你的学习智能体。可以帮你总结最近错题、看薄弱章节、按错题做学习规划，或从课程题库给自己出一套自测题。自测卷是临时练习，不会写进考试表。'
    : '我是这个平台的教学智能体。现在开通了课程域、班级/学生域（只读）、作业域（查 + 布置 TEXT 作业）、备课模板（教案/课件/分层作业/反思/评语/总结）和课程知识库检索。所有写操作都会先给你一张确认卡。'
})
const inputPlaceholder = computed(() => {
  if (isStudent.value) return '说一句话就行，例如：总结我最近的错题'
  return attached.value.length
    ? '附件已选好，再说一句挂到哪门课，例如：上传到《操作系统原理》'
    : '说一句话就行，例如：帮我建一门《数据结构》'
})

function pushMessage(role, text = '') {
  const item = reactive({ role, text, cards: [], done: false })
  messages.value.push(item)
  scrollToBottom()
  return item
}

function scrollToBottom() {
  nextTick(() => {
    if (listRef.value) listRef.value.scrollTop = listRef.value.scrollHeight
  })
}

function showToast(text) {
  toast.value = text
  if (toastTimer) clearTimeout(toastTimer)
  toastTimer = setTimeout(() => (toast.value = ''), 2600)
}

function openDraftEditor(card) {
  draftEditor.visible = true
  draftEditor.id = card.id
  draftEditor.title = card.title || ''
  draftEditor.content = card.content || ''
  draftEditor.error = ''
}

async function saveDraft() {
  if (draftEditor.saving) return
  if (!draftEditor.content.trim()) {
    draftEditor.error = '内容不能为空'
    return
  }
  draftEditor.saving = true
  draftEditor.error = ''
  try {
    const response = await fetch(`/api/ai/teaching-agent/artifacts/${draftEditor.id}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${getToken()}` },
      body: JSON.stringify({ title: draftEditor.title, content: draftEditor.content })
    })
    const payload = await response.json().catch(() => ({}))
    if (!response.ok || payload.code !== 200) {
      throw new Error(payload.message || `保存失败（${response.status}）`)
    }
    draftEditor.visible = false
    showToast('草稿已保存，状态仍是待审核')
  } catch (error) {
    draftEditor.error = error?.message || '保存失败'
  } finally {
    draftEditor.saving = false
  }
}

async function apiSend(method, path, body) {
  const response = await fetch(path, {
    method,
    headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${getToken()}` },
    body: body === undefined ? undefined : JSON.stringify(body)
  })
  if (!response.ok) {
    const d = await response.json().catch(() => ({}))
    throw new Error(d.detail || d.message || `请求失败（${response.status}）`)
  }
  return response.json()
}

async function openRecentOuter() {
  try {
    const d = await apiGet('/agent-api/api/agent/outer/recent')
    if (d.board?.taskId) {
      outerBoard.value = d.board
      outerRecent.value = d.recent || []
      outerBoardOpen.value = true
      localStorage.setItem('vtr.outer.lastTask', d.board.taskId)
      await loadOuterEngine()
    } else showToast('还没有外循环任务，输入 /loop 开始')
  } catch (error) { showToast('外循环任务打不开，稍后再试') }
}

async function switchOuterTask(taskId) {
  if (!taskId || taskId === outerBoard.value?.taskId) return
  try {
    const d = await apiGet(`/agent-api/api/agent/outer/board?taskId=${encodeURIComponent(taskId)}`)
    if (d.board) {
      outerBoard.value = d.board
      outerShowDetail.value = false
      localStorage.setItem('vtr.outer.lastTask', taskId)
      await loadOuterEngine()
    }
  } catch (error) { showToast(error?.message || '这个任务打不开') }
}
async function loadOuterBoard() {
  if (!outerBoard.value?.taskId) return
  try {
    const d = await apiGet(`/agent-api/api/agent/outer/board?taskId=${encodeURIComponent(outerBoard.value.taskId)}`)
    if (d.board) outerBoard.value = d.board
  } catch (error) { /* 静默 */ }
  await loadOuterEngine()
}
async function outerSubmitFeedback() {
  if (!outerBoard.value?.taskId || !outerFeedback.value.trim() || outerBusy.value) return
  outerBusy.value = true
  try {
    await apiPost('/agent-api/api/agent/outer/action', {
      taskId: outerBoard.value.taskId, action: 'revise', feedback: outerFeedback.value.trim()
    })
    outerFeedback.value = ''
    showToast('已收到意见，正在按意见逐项改到达标…')
    await pollOuterEngine()
    const reason = outerEngine.value?.exitReason || ''
    showToast(
      reason === 'need_human' ? '系统又有一个问题需要你定'
        : reason === 'waiting_for_user' || reason === 'all_done' ? '已按意见改完，请再看结果'
        : reason === 'max_rounds_reached' ? '改到迭代上限仍未完全达标，已停下交给你'
        : '本轮已结束，请查看结果'
    )
  } catch (error) { showToast(error?.message || '修改失败') } finally { outerBusy.value = false }
}
async function outerSubmitFeedbackFromDetail() {
  await outerSubmitFeedback()
  await loadOuterEngine()
  await loadOuterBoard()
}
async function outerSubmitFinal() {
  if (!outerBoard.value?.taskId || outerBusy.value) return
  outerBusy.value = true
  try {
    const d = await apiPost('/agent-api/api/agent/outer/action', {
      taskId: outerBoard.value.taskId, action: 'submit'
    })
    if (d.board) outerBoard.value = d.board
    const landing = d.result?.landing
    showToast(d.board?.status === 'completed' ? '已定稿，任务完成' : '已提交，请等待完成')
    if (d.board?.status === 'completed') {
      outerBoardOpen.value = false
      const version = d.board?.version ?? outerBoard.value?.version ?? 0
      let msg = `外循环任务《${outerBoard.value?.title || ''}》已定稿（第 ${version} 版）。`
      if (landing?.landed) {
        msg += `\n${landing.landingNote}`
        if (landing.landingType === 'EXAM_DRAFT') msg += ' [去核对考试草稿](/exams)'
        if (landing.businessPath) msg += ` [打开${landing.businessLabel || '课程资源'}](${landing.businessPath})`
      } else if (landing?.landingNote) {
        msg += `\n${landing.landingNote}`
      }
      const message = pushMessage('assistant', msg)
      // 产物卡：定稿后正文在这里能直接打开/复制，不再只留一句会消失的 toast
      if (landing?.landed && landing.artifactId) {
        message.cards.push({
          type: 'artifact',
          id: landing.artifactId,
          title: landing.artifactTitle || outerBoard.value?.title || 'AI 产物',
          status: landing.artifactStatus || 'PENDING_REVIEW',
          content: landing.content || '',
          businessPath: landing.businessPath || '',
          businessLabel: landing.businessLabel || '',
          sources: []
        })
      }
      message.text += '\n[查看我的 AI 产物](/artifacts)'
      message.done = true
    }
  } catch (error) { showToast(error?.message || '提交失败') } finally { outerBusy.value = false }
}
async function loadOuterEngine() {
  if (!outerBoard.value?.taskId) return
  try {
    const d = await apiGet(`/agent-api/api/agent/outer/engine?taskId=${encodeURIComponent(outerBoard.value.taskId)}`)
    if (d) outerEngine.value = d
  } catch (error) { /* 引擎状态非关键，失败静默 */ }
}

async function pollOuterEngine() {
  outerEnginePolling.value = true
  let lastDone = -1
  try {
    // 不再硬停 240 秒：读完由引擎熄灯/退出原因决定，慢模型可以一直等到跑完
    for (let i = 0; i < 1800; i++) {
      await new Promise((resolve) => setTimeout(resolve, 2000))
      await loadOuterEngine()
      const engine = outerEngine.value || {}
      const reason = engine.exitReason || ''
      const items = engine.items || []
      const done = items.filter((it) => it.done).length
      if (done !== lastDone && items.length) {
        // 只在完成项变化时提示，避免每秒刷一条
        showToast(`外循环中… 已完成 ${done}/${items.length} 项（第 ${engine.currentStage || 1}/${engine.totalStages || 1} 阶段）`)
        lastDone = done
      }
      if (reason && reason !== 'active' && !engine.running) break
      if (!engine.running && !reason && i > 3) break
    }
  } finally {
    outerEnginePolling.value = false
  }
  await loadOuterEngine()
  await loadOuterBoard()
}

// 内循环中断：回答模型提出的问题（方案 / 权限），回复会注入下一轮提示词并续跑
async function outerReplyToHuman() {
  if (!outerBoard.value?.taskId || !outerReply.value.trim() || outerBusy.value) return
  outerBusy.value = true
  const reply = outerReply.value.trim()
  try {
    await apiPost('/agent-api/api/agent/outer/action', {
      taskId: outerBoard.value.taskId, action: 'reply', reply
    })
    outerReply.value = ''
    showToast('已收到你的回答，系统带着它继续跑…')
    await loadOuterEngine()
    await pollOuterEngine()
    const reason = outerEngine.value?.exitReason || ''
    showToast(
      reason === 'need_human' ? '系统又有一个问题需要你定'
        : reason === 'waiting_for_user' || reason === 'all_done' ? '产物已就绪，请核对'
        : reason === 'stuck' ? '有子项卡住，已停下交给你'
        : '本轮已结束'
    )
  } catch (error) { showToast(error?.message || '提交回答失败') } finally { outerBusy.value = false }
}

async function outerRunEngine() {
  if (!outerBoard.value?.taskId || outerRunning.value) return
  outerRunning.value = true
  try {
    await apiPost('/agent-api/api/agent/outer/action', {
      taskId: outerBoard.value.taskId, action: 'run'
    })
    showToast('外循环已启动：自动迭代到达标，写操作会停下来等你确认')
    await pollOuterEngine()
    const reason = outerEngine.value?.exitReason || ''
    showToast(
      reason === 'waiting_for_user' ? '产物达标，请核对后点「定稿」'
        : reason === 'stuck' ? '有子项卡住，已停下交给你处理'
        : reason === 'need_human' ? '系统有个问题需要你定'
        : reason === 'max_rounds_reached' ? '已达迭代上限，已停下交给你'
        : reason === 'wall_cap_reached' ? '已达时间上限，已停下'
        : '本轮已结束，可再点「开始自动完成」继续'
    )
  } catch (error) { showToast(error?.message || '引擎启动失败') } finally { outerRunning.value = false }
}

async function apiGet(path) {
  const response = await fetch(path, {
    headers: { Authorization: `Bearer ${getToken()}` }
  })
  if (!response.ok) throw new Error(`请求失败（${response.status}）`)
  return response.json()
}

async function apiPost(path, body) {
  return apiSend('POST', path, body || {})
}

function timeLabel(ts) {
  if (!ts) return ''
  const d = new Date(ts * 1000)
  const mins = Math.floor((Date.now() - d.getTime()) / 60000)
  if (mins < 1) return '现在'
  if (mins < 60) return `${mins}分钟`
  if (mins < 1440) return `${Math.floor(mins / 60)}小时`
  return `${Math.floor(mins / 1440)}天`
}

const chatGroups = computed(() => groups.value.filter((g) => g.kind === 'group'))
const botChats = computed(() => groups.value.filter((g) => g.kind !== 'group'))

async function loadGroups() {
  try {
    const d = await apiGet('/agent-api/api/agent/groups')
    groups.value = d.groups || []
    await loadPendingCounts()
  } catch (error) {
    groups.value = []
  }
}

async function loadHistory(sid) {
  try {
    const suffix = activeThreadId.value ? `?threadId=${encodeURIComponent(activeThreadId.value)}` : ''
    const d = await apiGet(`/agent-api/api/agent/groups/${encodeURIComponent(sid)}/messages${suffix}`)
    messages.value = (d.messages || []).map((m) => ({
      role: m.role === 'user' ? 'user' : 'assistant',
      text: m.content || '',
      cards: [],
      done: true
    }))
    scrollToBottom()
  } catch (error) {
    messages.value = []
  }
}

async function deleteBot(bot) {
  if (bot.botId === 'bot-teaching' || bot.botId === 'bot-notify') {
    showToast('默认机器人不能删')
    return
  }
  if (!window.confirm(`删除机器人「${bot.name}」？`)) return
  try {
    await apiSend('DELETE', `/agent-api/api/agent/bots/${encodeURIComponent(bot.botId)}`)
    await loadBots()
    if (selectedBotId.value === bot.botId) resetMainAgent()
    showToast(`机器人「${bot.name}」已删除`)
  } catch (error) {
    showToast(error?.message || '删除失败')
  }
}

function resetMainAgent() {
  selectedBotId.value = ''
  sessionId.value = `web-${Date.now()}`
  messages.value = []
  pushMessage('assistant', agentGreeting.value)
}

async function openSession(group) {
  sessionId.value = group.sessionId || group.groupId
  activeThreadId.value = ''
  selectedBotId.value = ''
  await loadHistory(sessionId.value)
  await markAgentRead(sessionId.value)
}

async function openBotMainChat(bot) {
  let g = botChats.value.find((item) => (item.members || []).some(
    (m) => (m.id || m.botId) === bot.botId
  ))
  if (!g) {
    try {
      const d = await apiPost('/agent-api/api/agent/friends', { botId: bot.botId })
      g = d.group
      await loadGroups()
    } catch (error) {
      showToast(error?.message || '打开主聊天失败')
      return
    }
  }
  sessionId.value = g.sessionId || g.groupId
  selectedBotId.value = bot.botId
  activeThreadId.value = ''
  await loadHistory(sessionId.value)
  await markAgentRead(sessionId.value)
}

async function loadBots() {
  try {
    const data = await apiGet('/agent-api/api/agent/bots')
    bots.value = data.bots || []
  } catch (error) {
    bots.value = []
  }
}

function switchBot(botId) {
  if (selectedBotId.value === botId) return
  selectedBotId.value = botId
  messages.value = []
  pushMessage('assistant', agentGreeting.value)
}

async function copyArtifact(card, mode) {
  const text = mode === 'prompt'
    ? `请以《${card.title || '这份产物'}》为题，按以下内容继续完善：\n${card.content || ''}`
    : String(card.content || '')
  if (!text.trim()) { showToast('没有可复制的内容'); return }
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
    } else {
      const ta = document.createElement('textarea')
      ta.value = text
      document.body.appendChild(ta)
      ta.select()
      document.execCommand('copy')
      document.body.removeChild(ta)
    }
    showToast(mode === 'prompt' ? 'prompt 已复制' : '内容已复制')
  } catch (error) {
    showToast('浏览器不允许复制，请手动选中')
  }
}

async function openStats() {
  statsVisible.value = true
  await loadStats()
}

async function openProfile() {
  profileVisible.value = true
  profileLoading.value = true
  try {
    profile.value = await apiGet('/agent-api/api/agent/profile?days=7')
  } catch (error) {
    profile.value = { error: error?.message || '网络错误' }
  } finally {
    profileLoading.value = false
  }
}

async function openTasks(message) {
  if (!message?.runId) return
  taskRunId.value = message.runId
  taskData.value = null
  taskVisible.value = true
  taskLoading.value = true
  try {
    taskData.value = await apiGet(`/agent-api/api/agent/tasks/${message.runId}`)
  } catch (error) {
    taskData.value = { error: error?.message || '网络错误' }
  } finally {
    taskLoading.value = false
  }
}

function taskStatusLabel(status) {
  return (
    {
      DONE: '完成',
      FAILED: '失败',
      TIMEOUT: '超时',
      NEEDS_CONFIRM: '待确认',
      PARTIAL: '部分完成',
      MANUAL: '需手动处理'
    }[status] || status
  )
}

async function loadStats() {
  statsLoading.value = true
  try {
    stats.value = await apiGet('/agent-api/api/agent/stats?days=7')
  } catch (error) {
    stats.value = { error: error?.message || '网络错误' }
  } finally {
    statsLoading.value = false
  }
}

async function runEval() {
  evalLoading.value = true
  try {
    evalReport.value = await apiGet('/agent-api/api/agent/eval')
  } catch (error) {
    evalReport.value = { error: error?.message || '网络错误' }
  } finally {
    evalLoading.value = false
  }
}

function statsRows(byTool) {
  if (!byTool) return []
  return Object.entries(byTool)
    .map(([tool, value]) => ({ tool, ok: value.ok || 0, failed: value.failed || 0 }))
    .sort((a, b) => b.ok + b.failed - (a.ok + a.failed))
}

async function send() {
  const text = draft.value.trim()
  const files = attached.value.slice()
  if ((!text && !files.length) || sending.value) return
  const message = text || '上传课件'
  pushMessage('user', files.length ? `${message}\n📎 ${files.map((file) => file.fileName).join('、')}` : message)
  draft.value = ''
  attached.value = []
  attachError.value = ''

  let payloadFiles = []
  try {
    payloadFiles = await readAttachments(files)
  } catch (error) {
    pushMessage('assistant', `附件读取失败：${error?.message || '未知错误'}`).done = true
    attached.value = files
    return
  }
  await run('/agent-api/api/agent/run/stream', {
    sessionId: sessionId.value, message, attachments: payloadFiles,
    botId: selectedBotId.value, threadId: activeThreadId.value
  }, { restoreFiles: files })
}

function pickFiles() {
  fileInput.value?.click()
}

function onFilesPicked(event) {
  const files = Array.from(event.target.files || [])
  event.target.value = ''
  attachError.value = ''
  for (const file of files) {
    if (attached.value.length >= ATTACH_MAX_COUNT) {
      attachError.value = `最多同时带 ${ATTACH_MAX_COUNT} 个文件`
      break
    }
    const ext = (file.name.split('.').pop() || '').toLowerCase()
    if (!ATTACH_EXTENSIONS.includes(ext)) {
      attachError.value = `不支持 ${ext || '无扩展名'} 文件，只收 PDF / PPT / Word / 图片 / 视频 / 压缩包 / 文本`
      continue
    }
    if (file.size > ATTACH_MAX_BYTES) {
      attachError.value = `${file.name} 超过 10MB`
      continue
    }
    attached.value.push({
      fileName: file.name,
      fileType: file.type || 'application/octet-stream',
      fileSize: file.size,
      raw: file
    })
  }
}

function removeAttached(index) {
  attached.value.splice(index, 1)
  if (!attached.value.length) attachError.value = ''
}

function prettySize(bytes) {
  if (!bytes) return '0 B'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`
}

function readAsBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result || '').split(',')[1] || '')
    reader.onerror = () => reject(reader.error || new Error('读取文件失败'))
    reader.readAsDataURL(file)
  })
}

async function readAttachments(files) {
  const items = []
  for (const file of files) {
    items.push({
      fileName: file.fileName,
      fileType: file.fileType,
      contentBase64: await readAsBase64(file.raw)
    })
  }
  return items
}

async function run(url, payload, options = {}) {
  const target = pushMessage('assistant')
  sending.value = true
  try {
    const response = await fetch(url, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${getToken()}`
      },
      body: JSON.stringify(payload)
    })
    if (!response.ok || !response.body) {
      target.text = `请求失败（${response.status}）。请确认 agent-service 已启动在本机 8100 端口。`
      target.done = true
      return
    }
    const reader = response.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''
    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      let cut = buffer.indexOf('\n\n')
      while (cut >= 0) {
        handleChunk(buffer.slice(0, cut), target)
        buffer = buffer.slice(cut + 2)
        cut = buffer.indexOf('\n\n')
      }
    }
  } catch (error) {
    target.cards.push({ type: 'error', text: error?.message || '网络错误' })
    target.done = true
  } finally {
    sending.value = false
    target.done = true
    // 附件没送出去（例如只说了"上传课件"、没说课程名）：把文件放回输入框，别让用户重选
    if (options.restoreFiles?.length && target.clarified && !attached.value.length) {
      attached.value = options.restoreFiles
    }
    scrollToBottom()
  }
}

function findDagCard(target) {
  return [...target.cards].reverse().find((item) => item.type === 'dag' && item.running)
}

function handleChunk(chunk, target) {
  const lines = chunk.split('\n')
  const event = lines.find((line) => line.startsWith('event: '))?.slice(7) || 'message'
  const raw = lines
    .filter((line) => line.startsWith('data: '))
    .map((line) => line.slice(6))
    .join('\n')
  let data = {}
  try {
    data = raw ? JSON.parse(raw) : {}
  } catch (error) {
    data = {}
  }

  if (event === 'meta') {
    target.runId = data.runId || ''
  } else if (event === 'plan') {
    target.cards.push({ type: 'plan', steps: data.steps || [], risk: data.risk, riskLabel: data.riskLabel })
  } else if (event === 'route') {
    if (data.kind === 'clarify') target.clarified = true
  } else if (event === 'gather') {
    if (!data.ok) target.cards.push({ type: 'warn', text: data.message || '预查失败' })
    else if (data.matched) {
      const label =
        data.tool === 'class.list'
          ? '班级名'
          : data.tool === 'exam.list'
            ? '考试名'
            : data.tool === 'assignment.list'
              ? '作业名'
              : '课程名'
      const requested = data.requested ? `${data.requested} → ` : ''
      target.cards.push({
        type: 'note',
        text: `${label}按相近匹配：${requested}《${data.matched}》`
      })
    }
  } else if (event === 'tool_start') {
    target.cards.push({ type: 'tool', name: data.tool, args: data.args, state: 'running' })
  } else if (event === 'tool_result') {
    const card = [...target.cards].reverse().find((item) => item.type === 'tool' && item.name === data.tool && item.state === 'running')
    if (card) {
      card.state = data.ok ? 'ok' : 'failed'
      card.message = data.message
    }
    // P4：产物卡 + 来源卡（workbench.* / ai.list / ai.review / ai.retrieve）
    if (data.ok && data.data && typeof data.data === 'object') {
      const d = data.data
      // 外循环任务创建/生成/修改 → 自动打开工作台弹窗
      if (d.taskId && (d.created || d.generated || d.version) && (data.tool || '').startsWith('outer.')) {
        outerBoard.value = { taskId: d.taskId, title: d.title || '外循环任务', mode: d.mode || 'STEP', strategy: d.strategy || '', items: d.items || [], version: d.version || 0 }
        outerBoardOpen.value = true
        nextTick(() => loadOuterBoard())
      }
      const isArtifact = d.id && (d.content || d.title) && (d.tool?.startsWith('workbench.') || data.tool?.startsWith('workbench.') || data.tool === 'ai.list' || data.tool === 'ai.review')
      const isRetrieve = data.tool === 'ai.retrieve' && (d.chunkCount || d.sources)
      if (isArtifact) {
        target.cards.push({
          type: 'artifact',
          id: d.id,
          title: d.title || 'AI 产物',
          status: d.status || '',
          content: d.content || '',
          hasEvidence: d.hasEvidence,
          sources: d.sources || []
        })
      } else if (isRetrieve) {
        target.cards.push({
          type: 'retrieve',
          chunkCount: d.chunkCount || 0,
          retrievalMode: d.retrievalMode || 'NONE',
          sources: d.sources || [],
          content: d.content || ''
        })
      }
    }
  } else if (event === 'verified') {
    const card = [...target.cards].reverse().find((item) => item.type === 'tool' && item.state === 'ok')
    if (card) card.verified = data.ok
  } else if (event === 'dispatch') {
    const briefs = data.briefs || []
    if (briefs.length > 1) {
      target.cards.push({ type: 'dispatch', briefs, merged: data.merge === 'single-confirm-card', mode: data.merge || '' })
    }
  } else if (event === 'dag_start') {
    target.cards.push({
      type: 'dag',
      nodes: (data.nodes || []).map((node) => ({ ...node, state: 'waiting', summary: '', ms: null })),
      maxParallel: data.maxParallel || 1,
      running: true,
      ok: null,
      elapsed: null,
      blockedCount: 0
    })
  } else if (event === 'node_start' || event === 'node_done' || event === 'node_blocked') {
    const card = findDagCard(target)
    const node = card?.nodes.find((item) => item.id === data.nodeId)
    if (card && node) {
      if (event === 'node_start') node.state = 'running'
      if (event === 'node_done') {
        node.state = 'done'
        node.summary = data.summary || ''
        node.ms = data.ms
      }
      if (event === 'node_blocked') {
        node.state = 'blocked'
        node.summary = data.reason || ''
        card.blockedCount = card.nodes.filter((item) => item.state === 'blocked').length
      }
    }
  } else if (event === 'dag_expand') {
    const card = findDagCard(target)
    if (card) {
      ;(data.nodes || []).forEach((node) => {
        if (!card.nodes.some((item) => item.id === node.id)) {
          card.nodes.push({ ...node, state: 'waiting', summary: '' })
        }
      })
      card.expandedTo = card.nodes.length
    }
  } else if (event === 'node_retry') {
    const card = findDagCard(target)
    const node = card?.nodes.find((item) => item.id === data.nodeId)
    if (node) {
      node.state = 'running'
      node.summary = `第 ${data.attempt} 次重试：${data.reason || ''}`
    }
  } else if (event === 'artifact') {
    const card = findDagCard(target)
    const node = card?.nodes.find((item) => item.id === data.nodeId)
    if (node) node.bytes = data.bytes
  } else if (event === 'dag_done') {
    const card = findDagCard(target)
    if (card) {
      card.running = false
      card.ok = data.ok
      card.elapsed = data.ms
      card.doneCount = data.done
    }
  } else if (event === 'interrupt') {
    const actions = data.actions && data.actions.length ? data.actions : [data.action]
    target.cards.push({
      type: 'confirm',
      confirmId: data.confirmId,
      action: data.action,
      actions,
      count: data.count || actions.length,
      risk: data.risk,
      riskLabel: data.riskLabel,
      // R3 第二次确认：stage=SECOND 时必须输入目标名称
      stage: data.stage || null,
      message: data.message || '',
      requireName: !!data.require_name,
      confirmName: '',
      decided: null,
      busy: false
    })
  } else if (event === 'compensation_start') {
    target.cards.push({
      type: 'compensation',
      state: 'running',
      count: data.count || 0,
      failedStep: data.failedStep,
      items: []
    })
  } else if (event === 'compensation_done') {
    const card = [...target.cards].reverse().find((item) => item.type === 'compensation')
    if (card) {
      card.items.push({
        ok: data.ok === true,
        label: data.label || data.tool || '这一步',
        manual: !!data.manual,
        message: data.message || '',
        reason: data.reason || ''
      })
      if (card.items.length >= card.count) card.state = 'done'
    }
  } else if (event === 'token') {
    target.text += data.text || ''
  } else if (event === 'sub_task') {
    target.subTasks = (target.subTasks || 0) + 1
  } else if (event === 'note') {
    // 例如「模型暂时不可用，这条回复用的是规则说明」/ token 超预算提示
    target.cards.push({ type: 'note', text: data.message || '' })
  } else if (event === 'done') {
    if (data.tokens) target.tokens = data.tokens
    // 这条回复到底是大模型写的还是规则拼的，如实标出来，不靠动画假装能力
    if (data.answer) target.answer = data.answer
  } else if (event === 'cancelled') {
    target.cards.push({ type: 'warn', text: '已取消，没有写入任何数据。' })
  } else if (event === 'error') {
    target.cards.push({ type: 'error', text: data.message || '执行失败' })
  }
  scrollToBottom()
}

async function decide(card, approved) {
  if (card.busy || card.decided) return
  if (approved && card.stage === 'SECOND' && !(card.confirmName || '').trim()) {
    showToast('请输入要操作的对象名称，再确认')
    return
  }
  card.busy = true
  pushMessage('user', approved ? '确认执行' : '取消')
  const payload = { sessionId: sessionId.value, confirmId: card.confirmId, approved, threadId: activeThreadId.value }
  if (approved && card.stage === 'SECOND') {
    payload.stage = 'SECOND'
    payload.confirmName = (card.confirmName || '').trim()
  }
  await run('/agent-api/api/agent/confirm/stream', payload)
  card.decided = approved ? 'approved' : 'rejected'
  card.busy = false
}

// 来源字段 VTR 侧是 documentName / chapter / heading / chunkIndex，早期接口用 title / name / chunkId
function sourceLabel(src, index = 0) {
  if (!src || typeof src !== 'object') return `片段${index + 1}`
  const doc = src.documentName || src.title || src.name || '课程资源'
  const bits = [doc]
  if (src.chapter) bits.push(`章节：${src.chapter}`)
  if (src.heading) bits.push(`小节：${src.heading}`)
  const chunk = src.chunkIndex ?? src.chunkId
  if (chunk !== undefined && chunk !== null) bits.push(`片段 ${chunk}`)
  return bits.join('；')
}

function statusLabel(status) {
  const map = { PENDING_REVIEW: '待审核', APPROVED: '已通过', USED: '已使用', REJECTED: '已打回' }
  return status ? (map[status] || status) : ''
}

function prettyArgs(args) {
  if (!args) return ''
  return Object.entries(args)
    .filter(([, value]) => value !== null && value !== '')
    .map(([key, value]) => `${key}: ${value}`)
    .join(' · ')
}

function dagPos(card, index) {
  const perRow = 3
  return { x: 12 + (index % perRow) * 196, y: 12 + Math.floor(index / perRow) * 70 }
}

function dagViewBox(card) {
  const rows = Math.max(1, Math.ceil((card.nodes || []).length / 3))
  return `0 0 620 ${12 + rows * 70}`
}

function dagEdges(card) {
  const nodes = card.nodes || []
  const edges = []
  nodes.forEach((node, to) => {
    ;(node.deps || []).forEach((dep) => {
      const from = nodes.findIndex((n) => n.id === dep || n.id === String(dep))
      if (from < 0) return
      const a = dagPos(card, from)
      const b = dagPos(card, to)
      edges.push({
        key: `${dep}-${node.id}`,
        x1: a.x + 176, y1: a.y + 23,
        x2: b.x, y2: b.y + 23,
      })
    })
  })
  return edges
}

function stateLabel(state) {
  return { waiting: '等待', running: '运行中', done: '完成', blocked: '阻断', failed: '失败' }[state] || state || ''
}

onMounted(async () => {
  await Promise.all([loadBots(), loadGroups()])
  await loadThreads()
  if (!messages.value.length) pushMessage('assistant', agentGreeting.value)
})
</script>

<template>
  <div class="agent-page">
    <aside class="agent-sidebar">
      <div class="agent-side-head">
        <strong>Bots</strong>
        <span class="agent-side-actions">
          <button type="button" title="搜索" @click="sideSearchOpen = !sideSearchOpen">⌕</button>
          <button type="button" title="只看需要你的" :class="{ active: sideOnlyPending }" @click="sideOnlyPending = !sideOnlyPending">⚑</button>
          <button type="button" title="外循环工作台" @click="openRecentOuter">↻</button>
          <button type="button" title="新建 Bot / 群聊" @click="openCreate('bot')">＋</button>
        </span>
      </div>
      <input
        v-if="sideSearchOpen"
        v-model="sideSearch"
        class="agent-side-search"
        placeholder="搜索群聊 / Bot"
      />

      <div v-if="pinnedGroups.length || pinnedBots.length" class="agent-side-section">
        <div class="agent-side-title">📌 置顶</div>
        <button v-for="g in pinnedGroups" :key="'pg' + g.groupId" type="button" class="agent-side-item" @click="openSession(g)">
          <span class="side-avatar">📌</span>
          <span class="side-body"><b>{{ g.title }}</b><small>{{ g.lastMessage }}</small></span>
        </button>
        <button v-for="b in pinnedBots" :key="'pb' + b.botId" type="button" class="agent-side-item" @click="openBotMainChat(b)">
          <span class="side-avatar">{{ b.avatar || b.name?.charAt(0) }}</span>
          <span class="side-body"><b>{{ b.name }}</b><small>{{ b.soul || b.desc || '智能体' }}</small></span>
          <span class="side-activity" :class="b.activity">{{ activityLabel(b.activity) }}</span>
        </button>
      </div>

      <div class="agent-side-section">
        <div class="agent-side-title">群聊</div>
        <button
          v-for="g in filteredGroups.filter(x => x.kind === 'group')"
          :key="g.groupId"
          type="button"
          class="agent-side-item"
          :class="{ 'has-unread': g.unread > 0 }"
          @click="openSession(g)"
        >
          <span class="side-avatar">{{ g.pinned ? '📌' : (g.title?.charAt(0) || '群') }}</span>
          <span class="side-body">
            <b>{{ g.title }}</b>
            <small>{{ g.lastMessage || '（还没有消息）' }}</small>
          </span>
          <span v-if="g.unread" class="side-unread">{{ g.unread }}</span>
          <span v-else class="side-time">{{ timeLabel(g.lastAt) }}</span>
          <span v-if="pendingCounts[g.groupId]" class="side-pending">{{ pendingCounts[g.groupId] }} 个需要你</span>
        </button>
        <div v-if="!filteredGroups.some(x => x.kind === 'group')" class="agent-side-empty">
          还没有群聊，点 ＋ 新建
        </div>
      </div>

      <div class="agent-side-section">
        <div class="agent-side-title">Bots</div>
        <div v-for="bot in filteredBots" :key="bot.botId" class="agent-side-bot">
          <button
            type="button"
            class="agent-side-item"
            :class="{ 'has-unread': bot.unread > 0 }"
            @click="openBotMainChat(bot)"
          >
            <span class="side-avatar" :class="'tone-' + (bot.color || 'brand')">{{ bot.avatar || bot.name?.charAt(0) || 'Bot' }}</span>
            <span class="side-body">
              <b>{{ bot.name }}{{ bot.pinned ? ' 📌' : '' }}</b>
              <small>{{ bot.soul || bot.desc || bot.persona || '自定义智能体' }}</small>
            </span>
            <span class="side-activity" :class="bot.activity" :title="activityLabel(bot.activity)">{{ activityDot(bot.activity) }}</span>
            <span v-if="bot.unread" class="side-unread">{{ bot.unread }}</span>
            <span class="side-bot-ops">
              <button type="button" title="编辑" @click.stop="openCreate('bot', bot)">✎</button>
              <button type="button" title="删除" @click.stop="deleteBot(bot)">×</button>
            </span>
          </button>
          <div v-if="threadsByBot[bot.botId]?.length" class="agent-thread-list">
            <button
              v-for="th in threadsByBot[bot.botId]"
              :key="th.threadId"
              type="button"
              class="agent-thread-item"
              @click="openThread(bot, th)"
            >
              <span>{{ th.pinned ? '📌' : '↳' }}</span>
              <span>{{ th.title || '未命名线程' }}</span>
              <span class="agent-thread-status" :class="th.status">{{ th.status === 'waiting-on-you' ? '需要你' : '' }}</span>
            </button>
          </div>
          <button type="button" class="agent-side-sub" @click="addThread(bot)">＋ 新线程</button>
          <button type="button" class="agent-side-sub" @click="openBotMainChat(bot)">
            <span class="side-home">⌂</span> 主聊天
            <span v-if="botChats.some(g => (g.members || []).some(m => (m.id || m.botId) === bot.botId) && pendingCounts[g.groupId])" class="side-pending">
              {{ botChats.filter(g => (g.members || []).some(m => (m.id || m.botId) === bot.botId)).reduce((n, g) => n + (pendingCounts[g.groupId] || 0), 0) }} 个需要你
            </span>
          </button>
        </div>
      </div>
    </aside>

    <div v-if="createOpen" class="agent-create-mask" @click.self="createOpen = false">
      <div class="agent-create-modal">
        <h3>{{ editingBotId ? 'Bot 设置' : (createKind === 'bot' ? '新建 Bot（智能体）' : '新建群聊') }}</h3>
        <template v-if="createKind === 'bot'">
          <div class="agent-create-tabs">
            <button v-for="t in botTabs" :key="t.id" type="button" :class="{ active: createTab === t.id }" @click="createTab = t.id">{{ t.label }}</button>
          </div>
          <div class="agent-create-body">
            <template v-if="createTab === 'identity'">
              <label>名字 <input v-model="createForm.name" maxlength="30" placeholder="例如：备课助手" /></label>
              <label>@名 <input v-model="createForm.mentionName" maxlength="20" placeholder="留空则用名字" /></label>
              <label>头像字 <input v-model="createForm.avatar" maxlength="4" placeholder="一个字/emoji，可空" /></label>
              <label>说明 <input v-model="createForm.desc" maxlength="80" placeholder="一句话说明它能做什么" /></label>
            </template>
            <template v-else-if="createTab === 'soul'">
              <label>Soul / 长期人设 <textarea v-model="createForm.soul" rows="3" maxlength="2000" placeholder="跨会话稳定的性格与边界，例如：耐心、先确认再动手" /></label>
              <label>系统提示词 / 人设 <textarea v-model="createForm.persona" rows="4" maxlength="2000" placeholder="你是……，回答时……" /></label>
              <label>当前状态
                <select v-model="createForm.activity">
                  <option v-for="a in activityOptions" :key="a" :value="a">{{ activityLabel(a) }}</option>
                </select>
              </label>
              <label>头像色系
                <select v-model="createForm.color">
                  <option v-for="c in colorOptions" :key="c" :value="c">{{ c }}</option>
                </select>
              </label>
            </template>
            <template v-else-if="createTab === 'skill'">
              <label>绑定子 Agent
                <select v-model="createForm.agentId">
                  <option v-for="a in ['course-builder','class-builder','assignment-builder','admin-builder','activity-builder','forum-builder','research-builder','workbench-builder','outer-builder']" :key="a" :value="a">{{ a }}</option>
                </select>
              </label>
              <label>模型（留空用默认） <input v-model="createForm.model" maxlength="80" placeholder="例如：gemma-4-26B-A4B-it-QAT-MLX-4bit" /></label>
              <label>允许工具（逗号分隔） <input v-model="createForm.toolsAllow" placeholder="例如：course.list, assignment.create" /></label>
              <label>禁用工具（逗号分隔） <input v-model="createForm.toolsDeny" placeholder="例如：exam.publish" /></label>
            </template>
            <template v-else>
              <label class="agent-create-check"><input type="checkbox" v-model="createForm.pinned" /> 侧栏置顶</label>
              <label>协作 Bot（ID，逗号分隔） <input v-model="createForm.peers" placeholder="例如：bot-teaching, bot-notify" /></label>
              <label class="agent-create-check"><input type="checkbox" v-model="createForm.memoryEnabled" /> 启用长期记忆</label>
              <label>主线程 ID（留空自动） <input v-model="createForm.mainThreadId" maxlength="100" placeholder="例如：th_main" /></label>
            </template>
          </div>
        </template>
        <template v-else>
          <label>群名 <input v-model="createForm.groupTitle" maxlength="40" placeholder="例如：教研组" /></label>
        </template>
        <div class="agent-create-actions">
          <button type="button" @click="createOpen = false">取消</button>
          <button type="button" class="primary" @click="submitCreate">{{ editingBotId ? '保存' : '创建' }}</button>
          <button v-if="createKind === 'bot' && !editingBotId" type="button" @click="openCreate('group')">改为建群</button>
        </div>
      </div>
    </div>

    <div class="agent-shell">
      <header class="agent-head">
        <div class="agent-avatar side-avatar" :class="'tone-' + agentTone">{{ agentAvatar }}</div>
        <div class="agent-head-text">
          <strong>{{ agentTitle }}</strong>
          <span>{{ agentSubtitle }}</span>
        </div>
        <div v-if="bots.length || chatGroups.length" class="agent-bot-switcher">
          <button
            type="button"
            title="主智能体"
            :class="{ active: !selectedBotId }"
            @click="resetMainAgent"
          >AI</button>
          <button
            v-for="bot in bots"
            :key="bot.botId"
            type="button"
            :title="bot.name"
            :class="{ active: selectedBotId === bot.botId }"
            @click="openBotMainChat(bot)"
          >{{ bot.avatar || bot.name?.charAt(0) }}</button>
        </div>
        <button v-if="!isStudent" class="stats-btn" type="button" @click="openStats">运行统计</button>
        <button v-if="!isStudent" class="stats-btn" type="button" @click="openProfile" style="margin-left: 8px">使用画像</button>
        <span class="agent-badge">{{ agentBadge }}</span>
      </header>

      <div ref="listRef" class="agent-list">
        <div v-for="(message, index) in messages" :key="index" class="agent-row" :class="message.role">
          <div class="bubble">
            <p v-if="message.text" class="bubble-text"><AgentMessageText :content="message.text" /></p>

            <template v-for="(card, cardIndex) in message.cards" :key="cardIndex">
              <div v-if="card.type === 'plan'" class="card plan">
                <div class="card-head">
                  <b>执行计划</b>
                  <span class="risk" :class="card.risk?.toLowerCase()">{{ card.riskLabel }} · {{ card.risk }}</span>
                </div>
                <ol>
                  <li v-for="step in card.steps" :key="step.id">
                    <span v-if="step.agentName" class="step-agent">{{ step.agentName }}</span>
                    {{ step.title }}
                    <em v-if="step.risk !== 'R0'">需要确认</em>
                  </li>
                </ol>
              </div>

              <div v-else-if="card.type === 'tool'" class="card tool">
                <div class="card-head">
                  <b>{{ card.name }}</b>
                  <span class="state" :class="card.state">
                    {{ card.state === 'running' ? '执行中' : card.state === 'ok' ? '完成' : '失败' }}
                  </span>
                </div>
                <p v-if="prettyArgs(card.args)" class="muted">{{ prettyArgs(card.args) }}</p>
                <p v-if="card.message" class="muted">{{ card.message }}</p>
                <p v-if="card.verified" class="ok-text">已回读校验：数据确实写进去了</p>
              </div>

              <div v-else-if="card.type === 'dispatch'" class="card dispatch">
                <div class="card-head">
                  <b>主 Agent 拆成 {{ card.briefs.length }} 个子任务</b>
                  <span class="state">{{ card.mode === 'dag' ? '按依赖图派发' : card.merged ? '合并为一次确认' : '分别确认' }}</span>
                </div>
                <p v-for="brief in card.briefs" :key="brief.task_id" class="muted">
                  · {{ brief.tool || brief.goal }} → {{ brief.agent || 'course-builder' }}
                  <template v-if="brief.deps && brief.deps.length">（等 {{ brief.deps.join('、') }}）</template>
                </p>
              </div>

              <div v-else-if="card.type === 'dag'" class="card dag">
                <div class="card-head">
                  <b>任务图 · {{ card.nodes.length }} 个节点</b>
                  <span class="state" :class="card.running ? 'running' : card.ok ? 'ok' : 'failed'">
                    <template v-if="card.running">调度中 · 并发上限 {{ card.maxParallel }}</template>
                    <template v-else-if="card.ok">{{ card.elapsed }} ms · {{ card.doneCount }} 个完成</template>
                    <template v-else>被阻断 · {{ card.blockedCount }} 个节点没跑</template>
                  </span>
                </div>
                <div class="dag-flow">
                  <svg :viewBox="dagViewBox(card)" class="dag-svg" preserveAspectRatio="xMinYMin meet">
                    <defs>
                      <marker id="dag-arrow" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto">
                        <path d="M0,0 L8,4 L0,8 z" fill="#9aa6b8" />
                      </marker>
                    </defs>
                    <line
                      v-for="edge in dagEdges(card)"
                      :key="edge.key"
                      :x1="edge.x1" :y1="edge.y1" :x2="edge.x2" :y2="edge.y2"
                      stroke="#9aa6b8" stroke-width="1.5" marker-end="url(#dag-arrow)"
                    />
                    <g v-for="(node, i) in card.nodes" :key="'g' + node.id" :transform="`translate(${dagPos(card, i).x},${dagPos(card, i).y})`">
                      <rect class="dag-box" :class="node.state" width="176" height="46" rx="8" />
                      <text x="10" y="19" class="dag-box-title">{{ node.id }} · {{ node.tool }}</text>
                      <text x="10" y="36" class="dag-box-sub">{{ stateLabel(node.state) }}</text>
                    </g>
                  </svg>
                </div>
                <div class="dag-nodes">
                  <div
                    v-for="node in card.nodes"
                    :key="node.id"
                    class="dag-node"
                    :class="node.state"
                  >
                    <div class="dag-node-head">
                      <b>{{ node.id }}</b>
                      <span>{{ node.tool }}</span>
                    </div>
                    <p class="dag-goal">{{ node.goal }}</p>
                    <p class="dag-dep">依赖 {{ node.deps.length ? node.deps.join(' · ') : '—' }}</p>
                    <p v-if="node.summary" class="dag-sum" :class="node.state">{{ node.summary }}</p>
                    <span class="dag-state">
                      <template v-if="node.state === 'waiting'">等待</template>
                      <template v-else-if="node.state === 'running'">运行中</template>
                      <template v-else-if="node.state === 'done'">{{ node.ms }} ms</template>
                      <template v-else>阻断</template>
                    </span>
                  </div>
                </div>
              </div>

              <div v-else-if="card.type === 'confirm'" class="card confirm">
                <div class="card-head">
                  <b>需要你确认{{ card.count > 1 ? `（共 ${card.count} 步）` : '' }}</b>
                  <span class="risk" :class="card.risk?.toLowerCase()">{{ card.riskLabel }} · {{ card.risk }}</span>
                </div>
                <template v-if="card.count > 1">
                  <p v-for="(act, index) in card.actions" :key="index" class="muted">
                    {{ index + 1 }}. <span v-if="act.agentName" class="step-agent">{{ act.agentName }}</span>{{ act.title || act.tool }}：{{ prettyArgs(act.args) }}
                  </p>
                  <template v-for="(act, index) in card.actions" :key="`impact-${index}`">
                    <p v-if="act.impact" class="muted impact-tip">
                      {{ index + 1 }}. {{ act.impact }}
                    </p>
                  </template>
                </template>
                <p v-else class="muted">
                  <span v-if="card.action?.agentName" class="step-agent">{{ card.action.agentName }}</span>{{ prettyArgs(card.action?.args) }}
                </p>
                <p v-if="card.action?.impact" class="muted impact-tip">{{ card.action.impact }}</p>
                <p v-if="card.stage === 'SECOND' && card.message" class="muted">{{ card.message }}</p>
                <el-input
                  v-if="!card.decided && card.stage === 'SECOND'"
                  v-model="card.confirmName"
                  size="small"
                  placeholder="请输入要操作的对象名称，再点确认"
                  style="margin-bottom: 8px"
                />
                <div v-if="card.decided" class="decided">
                  {{ card.decided === 'approved' ? '已确认执行' : '已取消' }}
                </div>
                <div v-else class="confirm-actions">
                  <el-button size="small" type="primary" :loading="card.busy" @click="decide(card, true)">确认执行</el-button>
                  <el-button size="small" plain :disabled="card.busy" @click="decide(card, false)">取消</el-button>
                </div>
              </div>

              <div v-else-if="card.type === 'artifact'" class="card artifact">
                <div class="card-head">
                  <b>产物 · {{ card.title }}</b>
                  <span class="risk" :class="card.status?.toLowerCase()">{{ statusLabel(card.status) }}</span>
                </div>
                <p class="muted preview">{{ card.content?.slice(0, 200) }}{{ card.content?.length > 200 ? '……' : '' }}</p>
                <div class="artifact-actions">
                  <el-button size="mini" plain @click="copyArtifact(card, 'prompt')">复制 prompt</el-button>
                  <el-button size="mini" plain @click="copyArtifact(card, 'content')">复制内容</el-button>
                  <el-button
                    v-if="card.businessPath"
                    size="mini"
                    type="success"
                    plain
                    @click="router.push(card.businessPath)"
                  >打开{{ card.businessLabel || '课程资源' }}</el-button>
                </div>
                <div class="artifact-meta muted">
                  <span>ID {{ card.id }}</span>
                  <span v-if="card.hasEvidence !== undefined">检索依据：{{ card.hasEvidence ? '有' : '无' }}</span>
                  <el-button
                    v-if="card.status === 'PENDING_REVIEW'"
                    size="mini"
                    type="text"
                    @click="openDraftEditor(card)"
                  >编辑草稿</el-button>
                </div>
                <div v-if="card.sources?.length" class="sources">
                  <b class="muted">来源（{{ card.sources.length }}）</b>
                  <ul>
                    <li v-for="(src, srcIndex) in card.sources" :key="srcIndex" class="muted">
                      {{ sourceLabel(src, srcIndex) }}
                    </li>
                  </ul>
                </div>
              </div>

              <div v-else-if="card.type === 'retrieve'" class="card retrieve">
                <div class="card-head">
                  <b>检索 · {{ card.chunkCount }} 个片段</b>
                  <span class="muted">模式 {{ card.retrievalMode }}</span>
                </div>
                <p class="muted preview">{{ card.content?.slice(0, 200) }}{{ card.content?.length > 200 ? '……' : '' }}</p>
                <p v-if="!card.sources?.length" class="muted preview">没有命中片段：课程知识库里可能还没有审核通过的资料。</p>
                <div v-if="card.sources?.length" class="sources">
                  <b class="muted">来源（{{ card.sources.length }}）</b>
                  <ul>
                    <li v-for="(src, srcIndex) in card.sources" :key="srcIndex" class="muted">
                      {{ sourceLabel(src, srcIndex) }}
                    </li>
                  </ul>
                </div>
              </div>

              <div v-else-if="card.type === 'compensation'" class="card compensation">
                <div class="card-head">
                  <b>失败回滚{{ card.state === 'running' ? '中' : '' }}</b>
                  <span class="muted">第 {{ card.failedStep }} 步失败 · 逆序撤销已写入的步骤</span>
                </div>
                <ul class="comp-list">
                  <li v-for="(item, index) in card.items" :key="index">
                    <span class="comp-label">{{ item.label }}</span>
                    <span v-if="item.ok" class="comp-ok">已撤销</span>
                    <span v-else-if="item.manual" class="comp-manual">需手动处理：{{ item.reason }}</span>
                    <span v-else class="comp-failed">回滚失败：{{ item.message }}</span>
                  </li>
                </ul>
                <p v-if="!card.items.length" class="muted">正在按逆序撤销…</p>
              </div>

              <div v-else-if="card.type === 'warn'" class="card warn">{{ card.text }}</div>
              <div v-else-if="card.type === 'note'" class="card note">{{ card.text }}</div>
              <div v-else-if="card.type === 'error'" class="card error">{{ card.text }}</div>
            </template>

            <span v-if="message.role === 'assistant' && message.tokens" class="msg-usage muted">
              <template v-if="message.answer?.mode === 'model'">由 {{ message.answer.model }} 生成 · </template>
              <template v-else-if="message.answer?.mode === 'unavailable'">模型不可用 · </template>
              <template v-else>工具/模板回复 · </template>
              约 {{ message.tokens }} tokens（估算）<template v-if="message.subTasks"> · {{ message.subTasks }} 个子任务</template>
            </span>
            <button
              v-if="message.role === 'assistant' && message.runId && message.subTasks"
              class="link-btn"
              type="button"
              @click="openTasks(message)"
            >
              查看子任务
            </button>
            <span v-if="message.role === 'assistant' && !message.done && !message.text && !message.cards.length" class="typing">…</span>
          </div>
        </div>
      </div>

      <footer class="agent-input">
        <div class="quick">
          <button v-for="item in QUICK" :key="item" type="button" @click="draft = item">{{ item }}</button>
        </div>
        <div v-if="attached.length || attachError" class="attach-row">
          <span v-for="(file, index) in attached" :key="`${file.fileName}-${index}`" class="attach-chip">
            📎 {{ file.fileName }} · {{ prettySize(file.fileSize) }}
            <button type="button" :title="`移除 ${file.fileName}`" @click="removeAttached(index)">×</button>
          </span>
          <span v-if="attachError" class="attach-error">{{ attachError }}</span>
        </div>
        <div class="input-row">
          <button
            v-if="!isStudent"
            type="button"
            class="attach-btn"
            title="添加附件（PDF / PPT / Word / 图片 / 视频 / 压缩包 / 文本，≤10MB）"
            @click="pickFiles"
          >
            📎
          </button>
          <input
            v-if="!isStudent"
            ref="fileInput"
            type="file"
            multiple
            hidden
            :accept="ATTACH_ACCEPT"
            @change="onFilesPicked"
          />
          <div class="agent-mention-wrap">
            <textarea
              ref="draftRef"
              v-model="draft"
              rows="2"
              :placeholder="inputPlaceholder + '（输入 @ 提及机器人）'"
              @input="onDraftInput"
              @keydown="onDraftKeydown"
            />
            <div v-if="mentionOpen && mentionCandidates.length" class="agent-mention-menu">
              <div
                v-for="(bot, index) in mentionCandidates"
                :key="bot.botId"
                class="agent-mention-item"
                :class="{ active: index === mentionIndex }"
                @mousedown.prevent="insertMention(bot)"
              >
                <span class="agent-mention-avatar">{{ bot.avatar || String(bot.name || '?').charAt(0) }}</span>
                <span class="agent-mention-name">{{ bot.mentionName || bot.name }}</span>
                <span v-if="bot.desc" class="agent-mention-desc">{{ bot.desc }}</span>
              </div>
            </div>
          </div>
          <el-button type="primary" :loading="sending" @click="send">发送</el-button>
        </div>
      </footer>
    </div>

    <el-dialog v-model="statsVisible" title="运行统计（近 7 天）" width="640px">
      <div v-if="statsLoading" class="stats-loading">读取中…</div>
      <template v-else-if="stats && !stats.error">
        <div class="stats-grid">
          <div class="stats-cell"><b>{{ stats.runs }}</b><span>运行次数</span></div>
          <div class="stats-cell"><b>{{ stats.attempts }}</b><span>写操作开始</span></div>
          <div class="stats-cell"><b>{{ stats.ok }}</b><span>成功</span></div>
          <div class="stats-cell"><b>{{ stats.failed }}</b><span>失败</span></div>
        </div>
        <p class="stats-note">{{ stats.note }}；风险分布：<span v-for="(count, risk) in stats.byRisk" :key="risk" class="risk-chip">{{ risk }} {{ count }}</span></p>

        <div v-if="stats.tokens" class="stats-tokens">
          <div class="stats-tokens-head">
            <b>token 用量</b>
            <span class="muted">{{ stats.tokens.estimated ? '估算值' : '供应商计费' }} · {{ stats.tokens.method }}</span>
          </div>
          <div class="stats-grid">
            <div class="stats-cell"><b>{{ stats.tokens.totalTokens }}</b><span>总 tokens</span></div>
            <div class="stats-cell"><b>{{ stats.tokens.promptTokens }}</b><span>输入</span></div>
            <div class="stats-cell"><b>{{ stats.tokens.completionTokens }}</b><span>输出</span></div>
            <div class="stats-cell"><b>{{ stats.tokens.avgTokens }}</b><span>每次平均</span></div>
          </div>
          <p class="stats-note">
            预算 {{ stats.tokenBudget }} tokens/次；{{ stats.tokens.note }}。
            <template v-if="stats.tokens.topRuns?.length">
              最费 token 的 run：<code>{{ stats.tokens.topRuns[0].runId }}</code>（{{ stats.tokens.topRuns[0].tokens }}）
            </template>
          </p>
        </div>
        <div v-if="stats.subTasks" class="stats-tokens">
          <div class="stats-tokens-head">
            <b>子 Agent 任务</b>
            <span class="muted">{{ stats.subTasks.note }}</span>
          </div>
          <div class="stats-grid">
            <div class="stats-cell"><b>{{ stats.subTasks.total }}</b><span>任务数</span></div>
            <div class="stats-cell"><b>{{ stats.subTasks.done }}</b><span>成功</span></div>
            <div class="stats-cell"><b>{{ stats.subTasks.failed }}</b><span>失败/超时</span></div>
            <div class="stats-cell"><b>{{ stats.subTasks.tokens }}</b><span>估算 tokens</span></div>
          </div>
          <p class="stats-note">
            平均 {{ stats.subTasks.avgMs }} ms/任务；
            <span v-for="(row, agent) in stats.subTasks.byAgent" :key="agent" class="risk-chip">
              {{ agent }} {{ row.count }} 个<template v-if="row.failed">（{{ row.failed }} 失败）</template>
            </span>
          </p>
        </div>

        <table class="stats-table">
          <thead>
            <tr><th>工具</th><th>成功</th><th>失败</th></tr>
          </thead>
          <tbody>
            <tr v-for="row in statsRows(stats.byTool)" :key="row.tool">
              <td><code>{{ row.tool }}</code></td>
              <td>{{ row.ok }}</td>
              <td :class="{ bad: row.failed > 0 }">{{ row.failed }}</td>
            </tr>
          </tbody>
        </table>
      </template>
      <div v-else class="stats-loading">{{ stats?.error || '没有数据' }}</div>

      <div class="stats-eval">
        <el-button size="small" :loading="evalLoading" @click="runEval">跑一遍路由评测</el-button>
        <span v-if="evalReport && !evalReport.error" class="muted">
          {{ evalReport.passed }}/{{ evalReport.total }} 通过<template v-if="evalReport.failed">，{{ evalReport.failed }} 失败</template>
        </span>
        <span v-else-if="evalReport?.error" class="muted">{{ evalReport.error }}</span>
        <span v-else class="muted">语料在 agent-service/evals/router_cases.json</span>
      </div>
    </el-dialog>

    <el-dialog v-model="profileVisible" title="使用画像（近 7 天）" width="640px">
      <div v-if="profileLoading" class="stats-loading">读取中…</div>
      <template v-else-if="profile && !profile.error">
        <div class="stats-grid">
          <div class="stats-cell"><b>{{ profile.runs }}</b><span>运行次数</span></div>
          <div class="stats-cell"><b>{{ profile.calls }}</b><span>工具调用</span></div>
          <div class="stats-cell"><b>{{ profile.activeDays }}</b><span>活跃天数</span></div>
          <div class="stats-cell">
            <b>{{ profile.confirmRate == null ? '—' : Math.round(profile.confirmRate * 100) + '%' }}</b>
            <span>确认通过率</span>
          </div>
        </div>
        <pre class="stats-report">{{ profile.report }}</pre>
      </template>
      <div v-else class="stats-loading">{{ profile?.error || '没有数据' }}</div>
    </el-dialog>

    <el-dialog v-model="taskVisible" title="子 Agent 任务" width="760px">
      <div v-if="taskLoading" class="stats-loading">读取中…</div>
      <template v-else-if="taskData && !taskData.error">
        <p class="stats-note">
          run <code>{{ taskData.runId }}</code>：{{ taskData.count }} 个子任务，约
          {{ taskData.tokens.totalTokens }} tokens（{{ taskData.tokens.method }}）。
        </p>
        <table class="stats-table">
          <thead>
            <tr><th>子 Agent</th><th>工具</th><th>状态</th><th>耗时</th><th>tokens</th><th>说明</th></tr>
          </thead>
          <tbody>
            <tr v-for="task in taskData.tasks" :key="task.taskId">
              <td><code>{{ task.agentId }}</code></td>
              <td><code>{{ task.tool }}</code></td>
              <td :class="{ bad: ['FAILED', 'TIMEOUT'].includes(task.status) }">{{ taskStatusLabel(task.status) }}</td>
              <td>{{ task.ms }} ms</td>
              <td>{{ task.totalTokens }}</td>
              <td class="task-error">{{ task.error || task.goal }}</td>
            </tr>
          </tbody>
        </table>
        <p v-if="!taskData.tasks.length" class="muted">这次运行没有子任务记录（例如只做了一次规则回复）。</p>
      </template>
      <div v-else class="stats-loading">{{ taskData?.error || '没有数据' }}</div>
    </el-dialog>

    <el-dialog v-model="draftEditor.visible" title="编辑草稿" width="720px">
      <p class="muted draft-hint">
        这是模板草稿：保存后仍是「待审核」，不会自动通过；审核通过后就不能再改。
      </p>
      <input v-model="draftEditor.title" class="draft-title" placeholder="标题" />
      <textarea v-model="draftEditor.content" class="draft-content" rows="16" placeholder="正文" />
      <p v-if="draftEditor.error" class="draft-error">{{ draftEditor.error }}</p>
      <template #footer>
        <el-button @click="draftEditor.visible = false">取消</el-button>
        <el-button type="primary" :loading="draftEditor.saving" @click="saveDraft">保存</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="outerBoardOpen" width="min(1100px, 94vw)" class="outer-board-dialog" :close-on-click-modal="false">
      <template #header>
        <div class="outer-board-head">
          <strong>外循环工作台 · {{ outerBoard?.title || '任务' }}</strong>
          <span class="outer-board-meta">
            模式 {{ outerBoard?.mode === 'BATCH' ? '批处理生成' : '逐项跟随' }} · 第 {{ outerBoard?.version || 0 }} 版
          </span>
          <select v-if="outerRecent.length > 1" class="ob-recent-select" :value="outerBoard?.taskId" @change="switchOuterTask($event.target.value)">
            <option v-for="t in outerRecent" :key="t.taskId" :value="t.taskId">
              {{ t.title }}（{{ t.status === 'completed' ? '已定稿' : t.status === 'active' ? '进行中' : '已暂停' }}）
            </option>
          </select>
        </div>
      </template>
      <div v-if="outerBoard" class="outer-board">
        <!-- 方案 A：一步一屏 —— 顶部四步进度条 -->
        <div class="ob-steps">
          <div class="ob-step" :class="{ on: outerPhase === 'setup', done: ['auto','confirm','done'].includes(outerPhase) }"><span class="ob-num">1</span><span>设定目标</span></div>
          <div class="ob-step" :class="{ on: outerPhase === 'auto', done: ['confirm','done'].includes(outerPhase) }"><span class="ob-num">2</span><span>自动完成</span></div>
          <div class="ob-step" :class="{ on: outerPhase === 'confirm' || outerPhase === 'ask', done: outerPhase === 'done' }"><span class="ob-num">3</span><span>你确认 / 改</span></div>
          <div class="ob-step" :class="{ on: outerPhase === 'done' }"><span class="ob-num">4</span><span>定稿</span></div>
        </div>

        <!-- 每屏一个主动作 -->
        <div class="ob-hero">
          <template v-if="outerPhase === 'setup'">
            <div class="ob-icon">📋</div>
            <h2>任务已就绪</h2>
            <p>系统已把「{{ outerBoard.title }}」拆成 {{ (outerBoard.items || []).length }} 个子项。点下面按钮，系统会自动逐项生成、校验、修正，达标后喊你确认。</p>
            <div class="ob-actions"><el-button type="primary" :loading="outerRunning" @click="outerRunEngine">▶ 开始自动完成</el-button></div>
          </template>
          <template v-else-if="outerPhase === 'auto'">
            <div class="ob-icon"><span class="ob-spin"></span></div>
            <h2>系统正在工作</h2>
            <p>正在自动逐项生成与校验，你不用做任何事。已完成 {{ (outerEngine?.items || []).filter(i => i.done).length }}/{{ (outerEngine?.items || []).length }} 项（第 {{ outerEngine?.currentStage || 1 }}/{{ outerEngine?.totalStages || 1 }} 阶段），跑完会通知你。</p>
            <div class="ob-actions"><el-button disabled>运行中，请稍候…</el-button></div>
          </template>
          <template v-else-if="outerPhase === 'ask'">
            <div class="ob-icon">🤔</div>
            <h2>系统需要你定一下</h2>
            <p>模型做到一半，遇到需要你拍板的地方（方案选择 / 权限确认）：</p>
            <div class="ob-question">{{ outerEngine?.pendingQuestion || '（模型没有写清问题，可以展开细节看当前结果）' }}</div>
            <textarea v-model="outerReply" rows="3" class="ob-ask-input"
                      placeholder="例如：就按简单版做，发布前再问我确认" />
            <div class="ob-actions">
              <el-button type="primary" :loading="outerBusy" :disabled="!outerReply.trim()"
                         @click="outerReplyToHuman">回答并继续</el-button>
              <el-button @click="outerShowDetail = true">先看看细节</el-button>
            </div>
          </template>
          <template v-else-if="outerPhase === 'confirm'">
            <div class="ob-icon">👀</div>
            <h2>轮到你了：看一眼、点个头</h2>
            <p v-if="outerEngine?.exitReason === 'stuck' || outerEngine?.exitReason === 'max_rounds_reached' || outerEngine?.exitReason === 'wall_cap_reached'">
              有子项到达上限仍未达标，已停下交给你。展开「查看细节」看看，可直接定稿或给意见再跑一轮。
            </p>
            <p v-else>已生成并自动校验，下面「查看细节」里有结果和校验提示。没问题就定稿，想改就直接写意见。</p>
            <div class="ob-actions">
              <el-button type="success" :loading="outerBusy" @click="outerSubmitFinal">✓ 看好了，定稿</el-button>
              <el-button @click="outerShowDetail = true">✎ 我提点意见</el-button>
            </div>
          </template>
          <template v-else>
            <div class="ob-icon">🎉</div>
            <h2>已定稿并保存</h2>
            <p v-if="outerBoard?.landing?.businessPath">
              已放到{{ outerBoard.landing.businessCourse ? `《${outerBoard.landing.businessCourse}》→ ` : '' }}{{ outerBoard.landing.businessLabel || outerBoard.landing.resourceLabel || '课程' }}<template v-if="outerBoard.landing.fileName">（{{ outerBoard.landing.fileName }}）</template>，可直接在课程里打开；同时保留在「AI 产物」待审核。
            </p>
            <p v-else-if="outerBoard?.landing?.landingNote">{{ outerBoard.landing.landingNote }}</p>
            <p v-else>产物已存为待审草稿，核对后可直接使用。你可以关闭这个窗口。</p>
            <div class="ob-actions">
              <a v-if="outerBoard?.landing?.businessPath" :href="outerBoard.landing.businessPath" target="_blank" rel="noopener" class="ob-open-link">打开{{ outerBoard.landing.businessLabel || '课程资源' }}</a>
              <el-button @click="outerBoardOpen = false">关闭</el-button>
            </div>
          </template>
        </div>

        <!-- 细节默认折叠 -->
        <details class="ob-detail" :open="outerShowDetail" @toggle="outerShowDetail = $event.target.open">
          <summary>查看细节（子项 · 结果 · 校验 · 意见）—— 一般不用点</summary>
          <div class="ob-detail-grid">
            <div>
              <div class="outer-board-section-title">子项（{{ (outerBoard.items || []).length }}）</div>
              <div v-for="item in (outerBoard.items || [])" :key="'i'+item.seq" class="outer-item-row"
                   :class="{ locked: item.status === 'locked', done: item.done }">
                <span class="outer-item-seq">{{ item.done ? '✅' : (item.status === 'locked' ? '🔒' : '▶') }}</span>
                <span class="outer-item-label">{{ item.label }}</span>
                <span class="outer-item-stage">阶段{{ item.stage || 1 }}</span>
                <span class="outer-item-ver">{{ item.done ? '达标' : `迭代 ${item.roundNo || 0}/${outerEngine?.maxRounds || outerBoard.maxRounds || 5}` }}</span>
              </div>
            </div>
            <div>
              <div class="outer-board-section-title">结果预览 · 第 {{ outerBoard.version || 0 }} 版</div>
              <div class="outer-result">
                <div v-for="item in (outerBoard.items || [])" :key="'r'+item.seq" class="outer-result-item">
                  <b>{{ item.seq + 1 }}. {{ item.label }} <span v-if="item.feedbackCount" class="outer-fb-count">已按意见改 {{ item.feedbackCount }} 次</span></b>
                  <pre>{{ item.content || item.generated || item.picked || '（还没生成）' }}</pre>
                  <div v-if="item.validation?.warns?.length" class="outer-validation">
                    <span v-for="(w, wi) in item.validation.warns" :key="wi" class="outer-warn">⚠ {{ w }}</span>
                  </div>
                </div>
              </div>
            </div>
          </div>
          <div class="outer-feedback" style="margin-top:12px">
            <div class="outer-board-section-title">你的意见（写完点下面「按意见改一轮」）</div>
            <textarea v-model="outerFeedback" rows="3" class="outer-feedback-input" placeholder="例如：第 3 题换成更基础的，其余保留" />
            <div style="display:flex;gap:8px;margin-top:8px;justify-content:flex-end">
              <el-button type="primary" :loading="outerBusy" :disabled="!outerFeedback.trim()" @click="outerSubmitFeedbackFromDetail">按意见改一轮</el-button>
            </div>
          </div>
        </details>
      </div>
      <template #footer>
        <el-button @click="outerBoardOpen = false">关闭</el-button>
      </template>
    </el-dialog>

    <transition name="toast">
      <div v-if="toast" class="toast">{{ toast }}</div>
    </transition>
  </div>
</template>

<style scoped>
.agent-page {
  display: flex;
  gap: 14px;
  height: calc(100vh - 150px);
  min-height: 560px;
}

.agent-sidebar {
  width: 286px;
  flex: none;
  overflow-y: auto;
  border-radius: 18px;
  border: 1px solid rgba(140, 165, 228, 0.2);
  background: #fff;
  padding: 12px 10px;
}

.agent-side-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 4px 8px 12px;
}
.agent-side-actions { display: flex; gap: 2px; }
.agent-side-actions button {
  border: 0;
  background: transparent;
  color: #7b8494;
  font-size: 15px;
  cursor: pointer;
  padding: 2px 5px;
  border-radius: 6px;
}
.agent-side-actions button:hover,
.agent-side-actions button.active { background: #eaf0fb; color: #1f5cbf; }

.agent-side-search {
  width: calc(100% - 16px);
  margin: 0 8px 10px;
  padding: 6px 9px;
  border: 1px solid #d8dfeb;
  border-radius: 8px;
  font-size: 12px;
}

.agent-create-mask {
  position: fixed;
  inset: 0;
  z-index: 100;
  display: grid;
  place-items: center;
  background: rgba(20, 28, 45, 0.4);
}
.agent-create-modal {
  width: 520px;
  max-width: 92vw;
  max-height: 88vh;
  overflow-y: auto;
  padding: 20px;
  border-radius: 16px;
  background: #fff;
  box-shadow: 0 20px 60px rgba(0,0,0,0.2);
}
.agent-create-modal h3 { margin: 0 0 14px; font-size: 16px; }
.agent-create-modal label { display: block; margin-bottom: 10px; font-size: 12px; color: #63708a; }
.agent-create-modal input,
.agent-create-modal textarea,
.agent-create-modal select {
  display: block;
  width: 100%;
  margin-top: 4px;
  padding: 8px 10px;
  border: 1px solid #d8dfeb;
  border-radius: 8px;
  font-size: 13px;
  font-family: inherit;
}
.agent-create-tabs { display: flex; gap: 6px; margin-bottom: 12px; border-bottom: 1px solid #e6ebf3; }
.agent-create-tabs button {
  padding: 7px 12px;
  border: 0;
  border-bottom: 2px solid transparent;
  background: transparent;
  color: #7b8494;
  font-size: 13px;
  cursor: pointer;
}
.agent-create-tabs button.active { color: #1f5cbf; border-bottom-color: #1f5cbf; font-weight: 700; }
.agent-create-body { min-height: 190px; }
.agent-create-modal label.agent-create-check {
  display: flex;
  align-items: center;
  gap: 8px;
}
.agent-create-modal label.agent-create-check input { width: auto; margin: 0; }
.agent-create-actions { display: flex; gap: 8px; justify-content: flex-end; margin-top: 16px; }
.agent-create-actions button {
  padding: 7px 14px;
  border: 1px solid #d8dfeb;
  border-radius: 8px;
  background: #fff;
  cursor: pointer;
  font-size: 13px;
}
.agent-create-actions button.primary { background: #1f5cbf; color: #fff; border-color: #1f5cbf; }

.agent-side-section { margin-bottom: 14px; }
.agent-side-title {
  padding: 6px 8px;
  font-size: 12px;
  color: #8a93a3;
  font-weight: 700;
}
.agent-side-empty { padding: 10px 8px; font-size: 12px; color: #a3aab7; }

.agent-side-item {
  display: flex;
  align-items: center;
  gap: 9px;
  width: 100%;
  padding: 8px;
  border: 0;
  border-radius: 10px;
  background: transparent;
  text-align: left;
  cursor: pointer;
}
.agent-side-item:hover { background: #f2f5fb; }

.side-avatar {
  flex: none;
  width: 30px;
  height: 30px;
  border-radius: 9px;
  display: grid;
  place-items: center;
  background: linear-gradient(135deg, #1f5cbf, #6f4bd8);
  color: #fff;
  font-size: 12px;
  font-weight: 700;
}
.side-avatar.tone-brand { background: linear-gradient(135deg, #1f5cbf, #6f4bd8); }
.side-avatar.tone-blue { background: linear-gradient(135deg, #2a7fd4, #4fb3e8); }
.side-avatar.tone-green { background: linear-gradient(135deg, #1f9d63, #5cc98f); }
.side-avatar.tone-orange { background: linear-gradient(135deg, #e08619, #f0b64e); }
.side-avatar.tone-purple { background: linear-gradient(135deg, #7b46c7, #b07ae6); }
.side-avatar.tone-red { background: linear-gradient(135deg, #cf4a4a, #ef8484); }
.side-body { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.side-body b { font-size: 13px; color: #263042; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.side-body small { font-size: 11px; color: #8a93a3; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.side-time { flex: none; font-size: 11px; color: #a3aab7; }
.side-pending {
  flex: none;
  margin-left: 4px;
  padding: 1px 6px;
  border-radius: 8px;
  background: #fff3d6;
  color: #a86b00;
  font-size: 10px;
}

.side-activity { flex: none; font-size: 11px; color: #7b8494; }
.side-activity.working { color: #2e9b5b; }
.side-activity.waiting-on-you { color: #e08b00; }
.side-unread {
  flex: none; min-width: 18px; height: 18px; padding: 0 5px;
  border-radius: 9px; background: #1f5cbf; color: #fff;
  font-size: 10px; display: grid; place-items: center;
}
.agent-side-item.has-unread b { font-weight: 800; }
.agent-thread-list { margin: 0 0 6px 44px; }
.agent-thread-item {
  display: flex; gap: 6px; width: 100%; padding: 3px 0;
  border: 0; background: transparent; text-align: left;
  font-size: 11px; color: #63708a; cursor: pointer;
}
.agent-thread-item:hover { color: #1f5cbf; }
.agent-thread-status { margin-left: auto; color: #e08b00; font-size: 10px; }

.side-bot-ops { flex: none; display: flex; gap: 2px; opacity: 0.6; }
.agent-side-item:hover .side-bot-ops { opacity: 1; }
.side-bot-ops button {
  border: 0; background: transparent; color: #7b8494;
  font-size: 15px; cursor: pointer; padding: 2px 4px; border-radius: 5px;
}
.side-bot-ops button:hover { background: #f2f5fb; color: #1f5cbf; }

.agent-side-bot { margin-bottom: 3px; }
.agent-side-sub {
  display: block;
  margin: 0 0 6px 44px;
  padding: 2px 0;
  border: 0;
  background: transparent;
  color: #63708a;
  font-size: 11px;
  cursor: pointer;
}
.agent-side-sub:hover { color: #1f5cbf; }
.side-home { font-size: 13px; }

.agent-shell {
  display: flex;
  flex-direction: column;
  height: 100%;
  border-radius: 20px;
  overflow: hidden;
  background: #fff;
  border: 1px solid rgba(140, 165, 228, 0.2);
  box-shadow: 0 12px 30px rgba(102, 132, 204, 0.08);
}

.agent-head {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 14px 20px;
  border-bottom: 1px solid rgba(140, 165, 228, 0.16);
  background: #fbfcff;
}

.agent-bot-switcher {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-left: auto;
  padding-right: 10px;
}

.agent-bot-switcher button {
  width: 30px;
  height: 30px;
  border-radius: 9px;
  border: 1px solid #d8dfeb;
  background: #fff;
  color: #4a5568;
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
}

.agent-bot-switcher button.active {
  background: #1f5cbf;
  color: #fff;
  border-color: #1f5cbf;
}

.agent-avatar {
  width: 38px;
  height: 38px;
  border-radius: 12px;
  display: grid;
  place-items: center;
  color: #fff;
  font-weight: 800;
  font-size: 13px;
  background: linear-gradient(135deg, #1f5cbf, #6f4bd8);
}

.agent-head-text strong {
  display: block;
  font-size: 15px;
  color: #1f2a44;
}

.agent-head-text span {
  display: block;
  font-size: 12px;
  color: #6b7590;
  margin-top: 2px;
}

.msg-usage {
  display: block;
  margin-top: 4px;
  font-size: 11.5px;
}

.link-btn {
  margin-top: 4px;
  padding: 0;
  border: none;
  background: none;
  color: #2f6fed;
  font-size: 11.5px;
  cursor: pointer;
}

.link-btn:hover {
  text-decoration: underline;
}

.task-error {
  max-width: 240px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.stats-tokens {
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px dashed #e6ebf4;
}

.stats-tokens-head {
  display: flex;
  align-items: baseline;
  gap: 8px;
  margin-bottom: 8px;
  font-size: 13px;
}

.draft-hint {
  margin: 0 0 10px;
  font-size: 12.5px;
}

.draft-title {
  width: 100%;
  box-sizing: border-box;
  padding: 8px 10px;
  border: 1px solid #d7e0ef;
  border-radius: 8px;
  font-size: 14px;
  margin-bottom: 8px;
}

.draft-content {
  width: 100%;
  box-sizing: border-box;
  padding: 10px;
  border: 1px solid #d7e0ef;
  border-radius: 8px;
  font-size: 13px;
  line-height: 1.7;
  font-family: inherit;
  resize: vertical;
}

.draft-error {
  margin: 8px 0 0;
  font-size: 12.5px;
  color: #c0392b;
}

.toast {
  position: fixed;
  left: 50%;
  bottom: 42px;
  transform: translateX(-50%);
  background: #1f2b45;
  color: #fff;
  font-size: 13px;
  padding: 8px 16px;
  border-radius: 999px;
  box-shadow: 0 8px 24px rgba(31, 43, 69, 0.24);
  z-index: 3000;
}

.toast-enter-active,
.toast-leave-active {
  transition: opacity 0.2s ease;
}

.toast-enter-from,
.toast-leave-to {
  opacity: 0;
}

.stats-btn {
  margin-left: auto;
  font-size: 12px;
  color: #33415c;
  background: #fff;
  border: 1px solid #d7e0ef;
  border-radius: 999px;
  padding: 5px 12px;
  cursor: pointer;
}

.stats-btn:hover {
  border-color: #9bb8e8;
  color: #1f5cbf;
}

.stats-grid {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 10px;
}

.stats-cell {
  background: #f7f9fd;
  border: 1px solid #e8eef8;
  border-radius: 10px;
  padding: 12px;
  text-align: center;
}

.stats-cell b {
  display: block;
  font-size: 20px;
  color: #1f2b45;
}

.stats-cell span {
  font-size: 12px;
  color: #6b7590;
}

.stats-note {
  margin: 12px 0;
  font-size: 12px;
  color: #6b7590;
}

.risk-chip {
  display: inline-block;
  margin-left: 6px;
  padding: 1px 8px;
  border-radius: 999px;
  background: #eef2f9;
}

.step-agent {
  display: inline-block;
  margin-right: 6px;
  padding: 0 7px;
  border-radius: 6px;
  font-size: 11px;
  line-height: 18px;
  color: #2f6fed;
  background: #eaf1ff;
  font-style: normal;
}

.stats-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}

.stats-table th,
.stats-table td {
  text-align: left;
  padding: 6px 8px;
  border-bottom: 1px solid #eef1f6;
}

.stats-table td.bad {
  color: #c0392b;
}

.stats-eval {
  margin-top: 14px;
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 12.5px;
}

.stats-loading {
  padding: 12px 0;
  color: #6b7590;
  font-size: 13px;
}

.stats-report {
  margin-top: 14px;
  padding: 12px 14px;
  max-height: 320px;
  overflow: auto;
  border-radius: 10px;
  background: #f6f8fc;
  color: #2b3350;
  font-size: 12.5px;
  line-height: 1.7;
  white-space: pre-wrap;
  word-break: break-word;
}

.agent-badge {
  margin-left: auto;
  font-size: 11px;
  color: #1f5cbf;
  background: #eaf1ff;
  border-radius: 999px;
  padding: 4px 10px;
}

.agent-list {
  flex: 1;
  overflow-y: auto;
  padding: 20px;
  background: #f7f9fd;
}

.agent-row {
  display: flex;
  margin-bottom: 14px;
}

.agent-row.user {
  justify-content: flex-end;
}

.bubble {
  max-width: 76%;
  min-width: 120px;
}

.agent-row.user .bubble {
  background: #1f5cbf;
  color: #fff;
  border-radius: 16px 16px 4px 16px;
  padding: 10px 14px;
}

.agent-row.assistant .bubble {
  background: #fff;
  border: 1px solid rgba(140, 165, 228, 0.18);
  border-radius: 16px 16px 16px 4px;
  padding: 14px 16px;
}

.bubble-text {
  margin: 0;
  white-space: pre-wrap;
  line-height: 1.75;
  font-size: 14px;
}

.agent-row.user .bubble-text {
  font-size: 13.5px;
}

.card {
  margin-top: 10px;
  border-radius: 12px;
  border: 1px solid rgba(140, 165, 228, 0.2);
  padding: 10px 12px;
  background: #fbfcff;
  font-size: 13px;
}

.card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.card-head b {
  font-size: 13px;
  color: #1f2a44;
}

.risk {
  font-size: 11px;
  border-radius: 999px;
  padding: 2px 8px;
  background: #eef2fb;
  color: #6b7590;
}

.risk.r2 {
  background: #fff4e5;
  color: #b45309;
}

.risk.r3 {
  background: #fdecec;
  color: #b91c1c;
}

.card ol {
  margin: 8px 0 0;
  padding-left: 18px;
  color: #3f4a63;
}

.card ol li {
  margin: 3px 0;
}

.card ol em {
  font-style: normal;
  margin-left: 6px;
  font-size: 11px;
  color: #b45309;
}

.card.confirm {
  border-color: #f0c987;
  background: #fffaf1;
}

.card.dispatch {
  border-color: #cdd9f2;
  background: #f7f9ff;
}

.card.dag {
  border-color: #cdd9f2;
  background: #f7f9ff;
}

.dag-flow { margin-bottom: 10px; overflow-x: auto; }
.dag-svg { width: 100%; min-width: 480px; height: auto; }
.dag-box { fill: #fff; stroke: #cbd3e1; stroke-width: 1.5; }
.dag-box.running { fill: #eaf2ff; stroke: #1f5cbf; }
.dag-box.done { fill: #eafaf0; stroke: #2e9b5b; }
.dag-box.blocked, .dag-box.failed { fill: #fff0f0; stroke: #d95757; }
.dag-box-title { font-size: 11px; fill: #263042; font-weight: 700; }
.dag-box-sub { font-size: 10px; fill: #7b8494; }

.dag-nodes {
  margin-top: 9px;
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(150px, 1fr));
  gap: 8px;
}

.dag-node {
  position: relative;
  border: 1px solid #dbe3f4;
  border-radius: 10px;
  padding: 8px 10px 22px;
  background: #fff;
  opacity: 0.55;
  transition: opacity 0.2s, border-color 0.2s, background 0.2s;
}

.dag-node-head {
  display: flex;
  align-items: baseline;
  gap: 6px;
}

.dag-node-head b {
  font-size: 10.5px;
  letter-spacing: 0.4px;
  color: #8d99b3;
  font-family: ui-monospace, Menlo, monospace;
}

.dag-node-head span {
  font-size: 11.5px;
  color: #3f4a63;
}

.dag-node .dag-goal {
  margin: 4px 0 0;
  font-size: 11.5px;
  color: #55607a;
}

.dag-node .dag-dep {
  margin: 2px 0 0;
  font-size: 10.5px;
  color: #8d99b3;
}

.dag-node .dag-sum {
  margin: 4px 0 0;
  font-size: 11px;
  color: #55607a;
}

.dag-node .dag-sum.blocked {
  color: #b91c1c;
}

.dag-state {
  position: absolute;
  right: 9px;
  bottom: 6px;
  font-size: 10px;
  color: #a9b3c9;
}

.dag-node.ready {
  opacity: 1;
  border-color: #c9d9f3;
}

.dag-node.running {
  opacity: 1;
  border-color: #9dc0f7;
  background: #f0f6ff;
  box-shadow: 0 6px 16px rgba(31, 92, 191, 0.12);
}

.dag-node.running .dag-state {
  color: #1f5cbf;
}

.dag-node.done {
  opacity: 1;
  border-color: #a9dfbe;
  background: #f3fcf6;
}

.dag-node.done .dag-state {
  color: #157347;
}

.dag-node.blocked {
  opacity: 1;
  border-color: #f2c9c9;
  background: #fdf2f2;
  border-style: dashed;
}

.dag-node.blocked .dag-state {
  color: #b91c1c;
}

.confirm-actions {
  margin-top: 10px;
  display: flex;
  gap: 8px;
}

.decided {
  margin-top: 8px;
  font-size: 12px;
  color: #6b7590;
}

.muted {
  margin: 6px 0 0;
  font-size: 12px;
  color: #6b7590;
  word-break: break-all;
}

.impact-tip {
  margin: 6px 0 0;
  font-size: 12px;
  color: #b45309;
}

.ok-text {
  margin: 6px 0 0;
  font-size: 12px;
  color: #0f766e;
}

.card.warn {
  background: #fff8ec;
  border-color: #f2d3a0;
  color: #92400e;
}

.card.compensation {
  background: #fdf6f0;
  border-color: #f0c9a8;
  color: #7c3f10;
}
.card.compensation .comp-list {
  margin: 8px 0 0;
  padding-left: 18px;
}
.card.compensation .comp-list li {
  margin: 4px 0;
}
.card.compensation .comp-label {
  font-weight: 600;
  margin-right: 8px;
}
.card.compensation .comp-ok {
  color: #15803d;
}
.card.compensation .comp-manual {
  color: #b45309;
}
.card.compensation .comp-failed {
  color: #b91c1c;
}

.card.note {
  background: #f4f7fc;
  border-color: #dbe3f0;
  color: #475569;
}

.card.artifact,
.card.retrieve {
  background: #f7f9fc;
  border: 1px solid #dbe7f6;
}
.card.artifact .preview,
.card.retrieve .preview {
  margin: 8px 0 4px;
  max-height: 120px;
  overflow: hidden;
  white-space: pre-wrap;
}
.artifact-actions { display: flex; gap: 6px; margin: 6px 0; }
.card .artifact-meta {
  display: flex;
  gap: 12px;
  font-size: 12px;
}
.card .sources {
  margin-top: 10px;
  padding: 8px 10px;
  background: #fff;
  border: 1px solid #eceff3;
  border-radius: 8px;
  font-size: 12.5px;
}
.card .sources ul {
  margin: 6px 0 0;
  padding-left: 18px;
}

.card.error {
  background: #fdf0f0;
  border-color: #f3c4c4;
  color: #b91c1c;
}

.state {
  font-size: 11px;
  border-radius: 999px;
  padding: 2px 8px;
  background: #eef2fb;
  color: #6b7590;
}

.state.ok {
  background: #e7f7f3;
  color: #0f766e;
}

.state.failed {
  background: #fdecec;
  color: #b91c1c;
}

.typing {
  display: inline-block;
  color: #9aa4bb;
}

.agent-input {
  border-top: 1px solid rgba(140, 165, 228, 0.16);
  padding: 12px 16px 16px;
  background: #fff;
}

.quick {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 10px;
}

.quick button {
  border: 1px solid rgba(140, 165, 228, 0.28);
  background: #f6f8fd;
  color: #4b5568;
  border-radius: 999px;
  padding: 4px 12px;
  font-size: 12px;
  cursor: pointer;
}

.quick button:hover {
  border-color: #1f5cbf;
  color: #1f5cbf;
}

.input-row {
  display: flex;
  gap: 10px;
  align-items: flex-end;
}

.attach-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  margin-bottom: 8px;
}

.attach-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  border: 1px solid rgba(31, 92, 191, 0.24);
  background: #f2f6fd;
  color: #33415c;
  border-radius: 8px;
  padding: 4px 8px;
  font-size: 12px;
}

.attach-chip button {
  border: none;
  background: transparent;
  color: #7a879e;
  font-size: 14px;
  line-height: 1;
  cursor: pointer;
  padding: 0 2px;
}

.attach-chip button:hover {
  color: #c0392b;
}

.attach-error {
  color: #c0392b;
  font-size: 12px;
}

.attach-btn {
  flex: none;
  width: 44px;
  height: 44px;
  border: 1px solid rgba(140, 165, 228, 0.34);
  border-radius: 12px;
  background: #f6f8fd;
  font-size: 18px;
  line-height: 1;
  cursor: pointer;
}

.attach-btn:hover {
  border-color: #1f5cbf;
  background: #eef3fc;
}

.agent-mention-wrap { flex: 1; position: relative; min-width: 0; display: flex; }
.agent-mention-menu {
  position: absolute;
  bottom: calc(100% + 6px);
  left: 0;
  right: 0;
  z-index: 30;
  max-height: 230px;
  overflow-y: auto;
  padding: 6px;
  border: 1px solid #dfe5ee;
  border-radius: 10px;
  background: #fff;
  box-shadow: 0 10px 26px rgba(30, 50, 90, 0.14);
}
.agent-mention-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 7px 9px;
  border-radius: 7px;
  font-size: 12px;
  cursor: pointer;
}
.agent-mention-item.active,
.agent-mention-item:hover { background: #eaf1ff; }
.agent-mention-avatar {
  flex: none; width: 22px; height: 22px; border-radius: 50%;
  display: grid; place-items: center; background: #3b7bff; color: #fff; font-size: 11px;
}
.agent-mention-name { font-weight: 600; color: #263042; }
.agent-mention-desc { color: #98a2b5; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

.outer-board-head { display: flex; align-items: baseline; gap: 12px; }
.outer-board-head strong { font-size: 16px; color: #1f2a44; }
.outer-board-meta { font-size: 11px; color: #8a93a3; }
.ob-recent-select { margin-left: auto; max-width: min(320px, 46vw); font-size: 12px; padding: 4px 8px; border: 1px solid #dfe4ec; border-radius: 8px; background: #fff; color: #3d4657; }
.ob-open-link { display: inline-flex; align-items: center; padding: 8px 16px; border-radius: 8px; background: #2f6fed; color: #fff; font-size: 14px; text-decoration: none; }
.ob-open-link:hover { background: #2259c7; }
.outer-board { display: flex; flex-direction: column; gap: 0; min-height: 340px; }
.outer-board-left, .outer-board-right { min-width: 0; }
.outer-board-section-title { font-size: 12px; color: #63708a; font-weight: 700; margin-bottom: 8px; }
.outer-hint-inline { font-weight: 400; color: #9aa3b5; font-size: 11px; margin-left: 8px; }
.outer-fb-count { font-weight: 400; color: #2e9b5b; font-size: 10px; margin-left: 6px; }
.outer-validation { display: flex; flex-wrap: wrap; gap: 4px 10px; margin-top: 6px; }
.outer-warn { font-size: 11px; color: #b26a00; background: #fff7e6; border: 1px solid #ffe0a3; border-radius: 4px; padding: 2px 7px; }
.outer-validation-note { margin-top: 6px; font-size: 11px; color: #9aa3b5; }
.outer-engine-bar { display: flex; align-items: center; flex-wrap: wrap; gap: 8px 12px; padding: 8px 12px; margin-bottom: 10px; background: #f0f6ff; border: 1px solid #d6e4ff; border-radius: 8px; }
.outer-engine-title { font-size: 12px; font-weight: 700; color: #1f5cbf; }
.outer-engine-meta { font-size: 11px; color: #63708a; flex: 1; }
.outer-exit-running { color: #1f5cbf; font-weight: 700; }
.outer-exit-waiting_for_user { color: #b26a00; font-weight: 700; }
.outer-exit-all_done { color: #2e9b5b; font-weight: 700; }
.outer-exit-stuck, .outer-exit-max_rounds_reached, .outer-exit-wall_cap_reached { color: #c0392b; font-weight: 700; }
.outer-item-stage { font-size: 10px; color: #7b5cc4; background: #f0ebff; border-radius: 4px; padding: 1px 5px; margin-left: 6px; }
/* 方案 A：一步一屏 */
.ob-steps { display: flex; gap: 0; margin: 4px 0 20px; }
.ob-step { flex: 1; text-align: center; position: relative; font-size: 12px; color: #9aa3b5; white-space: nowrap; }
.ob-step .ob-num { width: 28px; height: 28px; border-radius: 50%; background: #eef2f8; border: 2px solid #dbe3ef;
  display: inline-flex; align-items: center; justify-content: center; font-weight: 700; margin-bottom: 4px; color: #9aa3b5; }
.ob-step::after { content: ""; position: absolute; top: 13px; left: calc(50% + 18px); width: calc(100% - 36px); height: 2px; background: #e3e9f2; }
.ob-step:last-child::after { display: none; }
.ob-step.done .ob-num { background: #16a34a; border-color: #16a34a; color: #fff; }
.ob-step.done::after { background: #16a34a; }
.ob-step.on { color: #2563eb; font-weight: 700; }
.ob-step.on .ob-num { background: #2563eb; border-color: #2563eb; color: #fff; }
.ob-hero { text-align: center; padding: 14px 10px 22px; }
.ob-hero .ob-icon { font-size: 38px; line-height: 1; }
.ob-hero h2 { font-size: 19px; margin: 10px 0 6px; }
.ob-hero p { color: #63708a; font-size: 13px; margin: 0 auto; max-width: 480px; }
.ob-actions { display: flex; gap: 10px; justify-content: center; flex-wrap: wrap; margin-top: 18px; }
.ob-question { max-width: 520px; margin: 10px auto 0; padding: 12px 14px; text-align: left; font-size: 13px;
  line-height: 1.6; color: #1f3a68; background: #f2f7ff; border: 1px solid #d6e4ff; border-radius: 10px; }
.ob-ask-input { display: block; width: min(520px, 100%); box-sizing: border-box; margin: 12px auto 0; padding: 9px 11px;
  border: 1px solid #dfe5ee; border-radius: 9px; font-family: inherit; font-size: 12px; resize: vertical; }
.ob-spin { display: inline-block; width: 28px; height: 28px; border: 3px solid #cfe0ff; border-top-color: #2563eb;
  border-radius: 50%; animation: obspin 1s linear infinite; }
@keyframes obspin { to { transform: rotate(360deg); } }
.ob-detail { border-top: 1px dashed #e3e9f2; padding-top: 12px; margin-top: 4px; }
.ob-detail summary { cursor: pointer; font-size: 12px; color: #8a96aa; }
.ob-detail-grid { display: grid; grid-template-columns: 1fr 1.4fr; gap: 14px; margin-top: 12px; }
.ob-detail-grid .outer-item-row.done { background: #f0faf3; }
.outer-item-row { display: flex; align-items: center; gap: 8px; padding: 7px 9px; border-radius: 8px; background: #f7f9fc; margin-bottom: 4px; font-size: 12px; }
.outer-item-row.locked { background: #eaf6ee; }
.outer-item-seq { flex: none; }
.outer-item-label { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: #263042; }
.outer-item-ver { flex: none; color: #9aa3b5; font-size: 10px; }
.outer-result { max-height: 300px; overflow-y: auto; border: 1px solid #e6ebf3; border-radius: 10px; padding: 10px; background: #fff; }
.outer-result-item { margin-bottom: 12px; }
.outer-result-item b { font-size: 12px; color: #1f5cbf; }
.outer-result-item pre { margin: 4px 0 0; white-space: pre-wrap; word-break: break-word; font-family: inherit; font-size: 12px; line-height: 1.6; color: #37425a; }
.outer-generate-bar { display: flex; gap: 8px; margin-top: 10px; }
.outer-strategy { flex: 1; min-width: 0; padding: 7px 10px; border: 1px solid #dfe5ee; border-radius: 8px; font-size: 12px; }
.outer-feedback { margin-top: 16px; padding-top: 12px; border-top: 1px solid #eef0f5; }
.outer-feedback-input { width: 100%; box-sizing: border-box; padding: 9px 11px; border: 1px solid #dfe5ee; border-radius: 9px; font-family: inherit; font-size: 12px; resize: vertical; }
.outer-quick { display: flex; gap: 6px; margin-top: 7px; }
.outer-quick button { padding: 4px 10px; border: 1px solid #dfe5ee; border-radius: 999px; background: #f7f9fc; color: #5a6580; font-size: 11px; cursor: pointer; }
.outer-quick button:hover { background: #eaf1ff; color: #1f5cbf; }

.input-row textarea {
  flex: 1;
  resize: none;
  border: 1px solid rgba(140, 165, 228, 0.3);
  border-radius: 12px;
  padding: 10px 12px;
  font: inherit;
  font-size: 14px;
  line-height: 1.6;
  outline: none;
}

.input-row textarea:focus {
  border-color: #1f5cbf;
}

@media (max-width: 720px) {
  .agent-page {
    height: auto;
    min-height: 70vh;
  }

  .bubble {
    max-width: 92%;
  }
}
</style>
