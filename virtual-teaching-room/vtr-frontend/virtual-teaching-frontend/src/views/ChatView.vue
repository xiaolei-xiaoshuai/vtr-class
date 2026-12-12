<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { ElMessageBox } from 'element-plus'
import { getToken } from '@/utils/auth'
import AgentMessageText from '@/components/AgentMessageText.vue'

const API = '/agent-api'

const groups = ref([])
const bots = ref([])
const activeGroupId = ref('')
const messages = ref([])
const confirmCards = ref([])
const draft = ref('')
const draftRef = ref(null)
const mentionOpen = ref(false)
const mentionQuery = ref('')
const mentionIndex = ref(0)
const busy = ref(false)
const streaming = reactive({ active: false, text: '', plan: null, steps: [], error: '' })
const listRef = ref(null)
const toast = ref('')
const createOpen = ref(false)
const createForm = reactive({ title: '', withNotifyBot: true })
const notifyOpen = ref(false)
const notifyText = ref('')
const notifyBusy = ref(false)
const memberOpen = ref(false)
const candidates = ref([])
const membersLoading = ref(false)
const groupBots = reactive({ inGroup: [], available: [] })
const autoSpeakOpen = ref(false)
const autoSpeakBusy = ref(false)
const autoForm = reactive({ enabled: false, botId: 'bot-teaching', intervalSeconds: 600 })
const botOpen = ref(false)
const botForm = reactive({ name: '', avatar: '', desc: '', persona: '', agentId: 'course-builder', mentionName: '' })
const proactiveOpen = ref(false)
const proactiveBot = ref('bot-teaching')
const proactiveText = ref('')
const proactiveBusy = ref(false)
const friends = ref([])
const friendRequests = ref([])
const outgoingRequests = ref([])
const friendOpen = ref(false)
const friendTab = ref('search')
const friendKeyword = ref('')
const directory = ref([])
const directoryLoading = ref(false)
const friendBusy = ref(false)
let toastTimer = null
let channelAbort = null
let channelRetry = null
let stepsSeq = 0

const QUICK = [
  '现在有哪些课程',
  '我有哪些教学班',
  '《数据结构演示课》的考试成绩统计',
  '帮我写《数据结构演示课》的教案'
]

const TOOL_LABELS = {
  'course.list': '查询课程',
  'course.detail': '课程详情',
  'course.create': '新建课程',
  'chapter.list': '查询章节目录',
  'chapter.create': '新建章节',
  'courseware.list': '查询课件',
  'courseware.create': '上传课件',
  'courseware.delete': '删除课件',
  'class.list': '查询教学班',
  'class.students': '查询学生名单',
  'student.list': '查询学生',
  'assignment.list': '查询作业',
  'assignment.submissions': '查询提交记录',
  'assignment.review': '批改作业',
  'assignment.create': '布置作业',
  'exam.list': '查询考试',
  'exam.results': '考试成绩统计',
  'notice.list': '查询通知',
  'workbench.class_create': '建班',
  'workbench.class_list': '班级列表',
  'workbench.student_create': '添加学生',
  'workbench.student_list': '学生列表',
  'workbench.draft': '生成模板草稿',
  'ai.retrieve': '知识库检索',
  'ai.list': 'AI 产物列表',
  'ai.review': 'AI 产物审核'
}

const activeGroup = computed(() => groups.value.find((item) => item.groupId === activeGroupId.value) || null)
function groupBotId(item) {
  const bot = (item.members || []).find((m) => m.type === 'bot')
  return bot?.id || bot?.botId || ''
}

// 机器人 1:1：按 botId 去重，一个机器人只显示一行（微信式联系人）
const botGroups = computed(() => {
  const latest = new Map()
  for (const g of groups.value) {
    if (g.kind === 'group') continue
    const key = groupBotId(g)
    if (!key) continue
    const prev = latest.get(key)
    if (!prev || (g.lastAt || g.updatedAt || 0) > (prev.lastAt || prev.updatedAt || 0)) {
      latest.set(key, g)
    }
  }
  return [...latest.values()]
})
function botSessionName(item) {
  return bots.value.find((b) => b.botId === groupBotId(item))?.name || item.title || '机器人'
}
// 真人 1:1：没有 bot 的 direct 会话
const friendGroups = computed(() =>
  groups.value.filter((g) => (g.kind === 'friend' || g.kind === 'direct') && !(g.members || []).some((m) => m.type === 'bot'))
)
const chatGroups = computed(() => groups.value.filter((g) => g.kind === 'group'))

// IM 风格：侧栏会话搜索
const sessionSearch = ref('')
function sessionMatch(...parts) {
  const q = sessionSearch.value.trim().toLowerCase()
  if (!q) return true
  return parts.some((p) => String(p || '').toLowerCase().includes(q))
}
const shownFriends = computed(() => friends.value.filter((f) => sessionMatch(f.peerName, f.peerRole)))
const shownFriendGroups = computed(() => friendGroups.value.filter((g) => sessionMatch(g.title, g.lastMessage)))
// 已有会话的 Bot 由会话行展示，不再重复显示「点击开聊」定义行
const shownBots = computed(() => bots.value.filter(
  (b) => sessionMatch(b.name, b.desc) && !botGroups.value.some((g) => groupBotId(g) === b.botId)
))
const shownBotGroups = computed(() => botGroups.value.filter((g) => sessionMatch(g.title, g.lastMessage)))
const shownChatGroups = computed(() => chatGroups.value.filter((g) => sessionMatch(g.title, g.lastMessage)))
const botAvatars = computed(() => {
  const map = {}
  for (const b of bots.value) map[b.botId] = b.avatar
  return map
})
const activeKind = computed(() => activeGroup.value?.kind || 'direct')
const activeMembers = computed(() => activeGroup.value?.members || [{ id: '__owner__', name: '我' }, { id: 'bot-teaching', name: '教学机器人' }])
const memberNames = computed(() => activeMembers.value.map((item) => item.name).join('、'))
const canNotify = computed(() => activeMembers.value.some((item) => item.id === 'bot-notify'))
const hasBot = computed(() => activeMembers.value.some((item) => item.type === 'bot'))
function peerOf(group) {
  // 1:1 会话里「对方」= 不是我的那个真人（群主 / 成员都算）
  return (group?.members || []).find(
    (m) => (m.id || m.userId) && (m.id || m.userId) !== userKey.value && m.type !== 'bot'
  ) || null
}
const activePeer = computed(() => (isHumanDirect.value ? peerOf(activeGroup.value) : null))
// 两个真人之间的 1:1 会话：发消息只落库 + 广播，不叫教学机器人
const isHumanDirect = computed(() =>
  !!activeGroup.value &&
  activeGroup.value.kind !== 'group' &&
  !(activeGroup.value.members || []).some((m) => m.type === 'bot')
)
const activeTitle = computed(() => activePeer.value?.name || activeGroup.value?.title || '新对话')
function _decodeJwtSub(token) {
  if (!token) return ''
  try {
    const payload = token.split('.')[1]
    // base64url → standard base64
    let b64 = payload.replace(/-/g, '+').replace(/_/g, '/')
    b64 += '=='.slice(0, (4 - (b64.length % 4)) % 4)
    const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0))
    const data = JSON.parse(new TextDecoder().decode(bytes))
    const sub = data.sub || data.userId || data.id || ''
    return sub ? `u${sub}` : ''
  } catch (e) {
    return ''
  }
}

const userKey = computed(() => _decodeJwtSub(getToken()))
const isOwner = computed(() => activeGroup.value ? activeGroup.value.ownerId === userKey.value : false)
const realMembers = computed(() => activeMembers.value.filter((m) => m.type === 'member' || m.type === 'owner'))
const headAvatarClass = computed(() => {
  if (isGroup.value) return 'group'
  // friend / direct: show the bot's avatar
  const botId = activeGroup.value?.members?.find((m) => m.type === 'bot')?.id
  return botId ? 'bot' : 'bot'
})
const headAvatarText = computed(() => {
  if (isGroup.value) return '群'
  if (activePeer.value) return activePeer.value.name?.charAt(0) || '友'
  const botMember = activeGroup.value?.members?.find((m) => m.type === 'bot')
  if (botMember) {
    const bot = bots.value.find((b) => b.botId === botMember.id)
    if (bot) return bot.avatar || bot.name?.charAt(0) || 'AI'
    return botMember.name?.charAt(0) || 'AI'
  }
  return 'AI'
})
const isGroup = computed(() => activeKind.value === 'group')
const showWelcome = computed(() => !messages.value.length && !streaming.active && !confirmCards.value.length)

function toolLabel(tool) {
  return TOOL_LABELS[tool] || tool || '调用工具'
}

function showToast(text) {
  toast.value = text
  if (toastTimer) clearTimeout(toastTimer)
  toastTimer = setTimeout(() => (toast.value = ''), 2600)
}

function timeLabel(ts) {
  if (!ts) return ''
  const date = new Date(ts * 1000)
  const now = new Date()
  const sameDay = date.toDateString() === now.toDateString()
  const hm = `${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`
  if (sameDay) return hm
  return `${date.getMonth() + 1}/${date.getDate()} ${hm}`
}

function scrollToBottom() {
  nextTick(() => {
    if (listRef.value) listRef.value.scrollTop = listRef.value.scrollHeight
  })
}

// ---------------- @mention 下拉（群聊 + 单聊）----------------
const mentionCandidates = computed(() => {
  const q = mentionQuery.value.trim().toLowerCase()
  // 群聊只在群成员里 @；单聊（跟我私聊的机器人）可以从全部 Bot 里 @
  const pool = isGroup.value ? (groupBots.inGroup || []) : (bots.value || [])
  return pool.filter((bot) => {
    const name = String(bot.mentionName || bot.name || '').toLowerCase()
    return !q || name.includes(q)
  }).slice(0, 8)
})

function onDraftInput() {
  const caret = draftRef.value?.selectionStart ?? draft.value.length
  const before = draft.value.slice(0, caret)
  const match = /[＠@]([^\s＠@]*)$/.exec(before)
  if (!match) {
    mentionOpen.value = false
    return
  }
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
  const end = caret
  draft.value = draft.value.slice(0, start) + '@' + name + ' ' + draft.value.slice(end)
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
    if (event.key === 'ArrowDown') {
      event.preventDefault()
      mentionIndex.value = (mentionIndex.value + 1) % mentionCandidates.value.length
      return
    }
    if (event.key === 'ArrowUp') {
      event.preventDefault()
      mentionIndex.value = (mentionIndex.value - 1 + mentionCandidates.value.length) % mentionCandidates.value.length
      return
    }
    if (event.key === 'Escape') {
      event.preventDefault()
      mentionOpen.value = false
      return
    }
    if (event.key === 'Enter') {
      event.preventDefault()
      insertMention(mentionCandidates.value[mentionIndex.value] || mentionCandidates.value[0])
      return
    }
  }
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault()
    send()
  }
}

function authHeaders() {
  return { Authorization: `Bearer ${getToken()}` }
}

async function apiGet(path) {
  const response = await fetch(`${API}${path}`, { headers: authHeaders() })
  if (!response.ok) throw new Error(`请求失败（${response.status}）`)
  return response.json()
}

async function apiSend(method, path, body) {
  const response = await fetch(`${API}${path}`, {
    method,
    headers: { 'Content-Type': 'application/json', ...authHeaders() },
    body: body === undefined ? undefined : JSON.stringify(body)
  })
  if (!response.ok) {
    let detail = ''
    try {
      detail = (await response.json())?.detail || ''
    } catch (error) {
      detail = ''
    }
    throw new Error(detail || `请求失败（${response.status}）`)
  }
  return response.json()
}

function handleUnauthorized(response) {
  if (response.status === 401) {
    showToast('登录状态过期，请重新登录后再试')
    return true
  }
  return false
}

async function loadGroups() {
  try {
    const data = await apiGet('/api/agent/groups')
    groups.value = data.groups || []
  } catch (error) {
    if (error?.message) showToast(error.message)
  }
}

async function loadActive() {
  if (!activeGroupId.value) {
    messages.value = []
    confirmCards.value = []
    return
  }
  try {
    const [history, pending] = await Promise.all([
      apiGet(`/api/agent/groups/${encodeURIComponent(activeGroupId.value)}/messages`),
      apiGet(`/api/agent/groups/${encodeURIComponent(activeGroupId.value)}/pending`)
    ])
    messages.value = history.messages || []
    confirmCards.value = (pending.confirmations || []).map((card) => ({
      ...card,
      decided: null,
      busy: false,
      riskLabel: card.risk === 'R3' ? '高风险' : card.risk === 'R2' ? '需确认' : '普通'
    }))
  } catch (error) {
    showToast(error?.message || '加载群消息失败')
  }
  // 群 Bot 列表只在这里/成员弹窗加载；进群时加载，@ 下拉才会有候选
  await loadGroupBots()
  scrollToBottom()
}

function resetActiveState() {
  messages.value = []
  confirmCards.value = []
  streaming.active = false
  streaming.text = ''
  streaming.steps = []
  streaming.plan = null
  streaming.error = ''
  draft.value = ''
}

async function openGroup(groupId) {
  if (busy.value) {
    showToast('正在执行上一条任务，稍等一下')
    return
  }
  if (groupId === activeGroupId.value) return
  activeGroupId.value = groupId
  resetActiveState()
  await loadActive()
}

function newDirect() {
  if (busy.value) {
    showToast('正在执行上一条任务，稍等一下')
    return
  }
  activeGroupId.value = ''
  resetActiveState()
}

function openCreateGroup() {
  if (busy.value) {
    showToast('正在执行上一条任务，稍等一下')
    return
  }
  createForm.title = ''
  createForm.withNotifyBot = true
  createOpen.value = true
}

async function createGroup() {
  const title = createForm.title.trim()
  if (!title) return
  try {
    const data = await apiSend('POST', '/api/agent/groups', {
      title,
      kind: 'group',
      withNotifyBot: createForm.withNotifyBot
    })
    createOpen.value = false
    await loadGroups()
    activeGroupId.value = data.group.groupId
    resetActiveState()
    showToast(`群聊《${data.group.title}》已创建`)
  } catch (error) {
    showToast(error?.message || '建群失败')
  }
}

async function renameActive() {
  if (!activeGroup.value) return
  try {
    const { value } = await ElMessageBox.prompt('群名称最多 40 个字。', '重命名群聊', {
      inputValue: activeGroup.value.title,
      confirmButtonText: '保存',
      cancelButtonText: '取消',
      inputValidator: (text) => Boolean(String(text || '').trim()) || '群名称不能为空'
    })
    await apiSend('PATCH', `/api/agent/groups/${encodeURIComponent(activeGroupId.value)}`, {
      title: String(value).trim()
    })
    await loadGroups()
    showToast('群名称已更新')
  } catch (error) {
    if (error === 'cancel' || error === 'close') return
    showToast(error?.message || '改名失败')
  }
}

async function removeActive() {
  if (!activeGroup.value) return
  const group = activeGroup.value
  // 真人 1:1：删的是好友关系，不是群
  if (isHumanDirect.value && activePeer.value) {
    const peer = activePeer.value
    const peerId = peer.id || peer.userId
    try {
      await ElMessageBox.confirm(
        `删除好友「${peer.name}」？你们的 1:1 会话和聊天记录会一起删掉。`,
        '删除好友',
        { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' }
      )
      await apiSend('DELETE', `/api/agent/friends/${encodeURIComponent(peerId)}`)
      activeGroupId.value = ''
      resetActiveState()
      await loadFriends()
      await loadGroups()
      showToast('好友已删除')
    } catch (error) {
      if (error === 'cancel' || error === 'close') return
      showToast(error?.message || '删除好友失败')
    }
    return
  }
  try {
    await ElMessageBox.confirm(
      `删除群聊《${group.title}》？群里的聊天记录会一起删掉。`,
      '删除群聊',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' }
    )
    await apiSend('DELETE', `/api/agent/groups/${encodeURIComponent(group.groupId)}`)
    activeGroupId.value = ''
    resetActiveState()
    await loadGroups()
    if (groups.value.length) {
      activeGroupId.value = groups.value[0].groupId
      await loadActive()
    }
    showToast('群聊已删除')
  } catch (error) {
    if (error === 'cancel' || error === 'close') return
    showToast(error?.message || '删除失败')
  }
}

function openNotify() {
  if (!activeGroupId.value) {
    showToast('先在左侧选一个群')
    return
  }
  notifyText.value = ''
  notifyOpen.value = true
}

async function sendNotify() {
  const text = notifyText.value.trim()
  if (!text || !activeGroupId.value || notifyBusy.value) return
  notifyBusy.value = true
  try {
    await apiSend('POST', `/api/agent/groups/${encodeURIComponent(activeGroupId.value)}/notify`, { message: text })
    notifyOpen.value = false
    notifyText.value = ''
    showToast('通知机器人已发到群里（站内消息）')
    await loadActive()
    await loadGroups()
  } catch (error) {
    showToast(error?.message || '发送通知失败')
  } finally {
    notifyBusy.value = false
  }
}

function quick(text) {
  draft.value = text
  send()
}

function pushLocal(role, content) {
  messages.value.push({
    messageId: `local_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
    role,
    content,
    senderId: role === 'user' ? (userKey.value || '__owner__') : 'bot-teaching',
    senderName: role === 'user' ? '我' : '教学机器人',
    senderType: role === 'user' ? 'user' : 'bot',
    createdAt: Date.now() / 1000
  })
  scrollToBottom()
}

function resetStreaming() {
  streaming.active = true
  streaming.text = ''
  streaming.plan = null
  streaming.steps = []
  streaming.error = ''
  stepsSeq = 0
}

async function send() {
  const text = draft.value.trim()
  if (!text || busy.value) return
  draft.value = ''
  pushLocal('user', text)
  // 真人 1:1 会话：只落库 + 广播，不触发教学机器人
  if (isHumanDirect.value) {
    busy.value = true
    try {
      await apiSend('POST', `/api/agent/groups/${encodeURIComponent(activeGroupId.value)}/messages`, { message: text })
    } catch (error) {
      showToast(error?.message || '发送失败')
    } finally {
      busy.value = false
      await loadGroups()
      await loadActive()
    }
    return
  }
  resetStreaming()
  busy.value = true
  scrollToBottom()
  try {
    await streamPost('/api/agent/run/stream', { sessionId: activeGroupId.value, message: text, context: {} })
  } finally {
    busy.value = false
    streaming.active = false
    await loadGroups()
    await loadActive()
  }
}

async function streamPost(path, payload) {
  let response
  try {
    response = await fetch(`${API}${path}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...authHeaders() },
      body: JSON.stringify(payload)
    })
  } catch (error) {
    streaming.error = `连不上 agent-service（8100）：${error?.message || '网络错误'}`
    return
  }
  if (!response.ok || !response.body) {
    if (!handleUnauthorized(response)) {
      streaming.error = `请求失败（${response.status}），请确认 agent-service 已启动在 8100 端口`
    }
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
      handleChunk(buffer.slice(0, cut))
      buffer = buffer.slice(cut + 2)
      cut = buffer.indexOf('\n\n')
    }
  }
}

function handleChunk(chunk) {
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
    if (!activeGroupId.value && data.sessionId) {
      activeGroupId.value = data.sessionId
      loadGroups()
    }
  } else if (event === 'mentionErrors') {
    // @ 错人时后端仍会继续跑主流程，但前端必须把「没找到 / 有歧义」显示出来，
    // 否则用户只看到默认 Bot 的一段无关回复，以为 @ 生效了。
    const lines = (data.errors || []).map((item) => {
      const name = item.mention || ''
      const candidates = (item.candidates || []).join(' / ')
      if (item.reason === 'ambiguous') {
        return `「${name}」这个名字对应多个机器人${candidates ? `（${candidates}）` : ''}，请说全一点。`
      }
      return `没有找到名为「${name}」的机器人${candidates ? `，你是想找 ${candidates} 吗？` : ''}。`
    })
    if (lines.length) streaming.error = lines.join('\n')
    scrollToBottom()
  } else if (event === 'plan') {
    streaming.plan = {
      steps: data.steps || [],
      risk: data.risk,
      label: data.riskLabel || data.risk || '执行'
    }
  } else if (event === 'tool_start') {
    streaming.steps.push({
      id: ++stepsSeq,
      tool: data.tool,
      label: toolLabel(data.tool),
      state: 'running',
      started: performance.now(),
      ms: null
    })
    scrollToBottom()
  } else if (event === 'tool_result') {
    const step = [...streaming.steps].reverse().find((item) => item.state === 'running' && item.tool === data.tool)
    if (step) {
      step.state = data.ok ? 'ok' : 'failed'
      step.ms = Math.max(1, Math.round(performance.now() - step.started))
      step.message = data.message || ''
    }
    scrollToBottom()
  } else if (event === 'gather') {
    if (data.matched) {
      streaming.steps.push({
        id: ++stepsSeq,
        tool: data.tool,
        label: `按相近匹配定位到《${data.matched}》`,
        state: 'ok',
        ms: 0
      })
    }
  } else if (event === 'interrupt') {
    const actions = data.actions && data.actions.length ? data.actions : [data.action]
    confirmCards.value.push({
      confirmId: data.confirmId,
      actions,
      count: data.count || actions.length,
      risk: data.risk,
      riskLabel: data.riskLabel || data.risk,
      decided: null,
      busy: false
    })
    scrollToBottom()
  } else if (event === 'token') {
    streaming.text += data.text || ''
    scrollToBottom()
  } else if (event === 'error') {
    streaming.error = data.message || '执行失败'
  }
}

async function decide(card, approved) {
  if (card.busy || card.decided) return
  card.busy = true
  pushLocal('user', approved ? '确认执行' : '取消')
  confirmCards.value = confirmCards.value.filter((item) => item.confirmId !== card.confirmId)
  resetStreaming()
  busy.value = true
  try {
    await streamPost('/api/agent/confirm/stream', {
      sessionId: activeGroupId.value,
      confirmId: card.confirmId,
      approved
    })
  } finally {
    busy.value = false
    streaming.active = false
    await loadGroups()
    await loadActive()
  }
}

function prettyArgs(args) {
  if (!args) return ''
  return Object.entries(args)
    .filter(([, value]) => value !== null && value !== '' && !Array.isArray(value))
    .slice(0, 4)
    .map(([key, value]) => `${key}: ${value}`)
    .join(' · ')
}

// ---------------- 群消息展示 ----------------
// 真人会话里 role 都是 user：靠 senderId 区分「我」和「别人」
function isMine(item) {
  if (item.role !== 'user') return false
  const sid = item.senderId || ''
  if (!sid || sid === '__owner__') return true
  return sid === userKey.value
}

function rowClass(item) {
  return isMine(item) ? 'user' : 'assistant'
}

// senderName is now resolved via resolveSenderName (added above)

function isNotice(item) {
  return item.senderId === 'bot-notify' || item.senderType === 'announcer'
}

function avatarClass(item) {
  if (isMine(item)) return 'me'
  return isNotice(item) ? 'notify' : 'bot'
}

function avatarText(item) {
  if (isMine(item)) return '我'
  if (isNotice(item)) return '通'
  if (item.role === 'user') return (resolveSenderName(item) || '友').charAt(0)
  const bot = bots.value.find((b) => b.botId === item.senderId)
  return bot?.avatar || item.senderName?.charAt(0) || 'AI'
}

// 群成员头像：机器人的头像从 roster 取，别再统一显示「教」
function memberAvatar(m) {
  if (m.type === 'owner') return '我'
  if (m.type === 'member') return (m.name || '?').charAt(0)
  if (m.type === 'bot') {
    const bot = bots.value.find((b) => b.botId === (m.id || m.userId))
    if (bot) return bot.avatar || bot.name?.charAt(0) || 'AI'
    return m.id === 'bot-notify' ? '通' : '教'
  }
  return (m.name || '?').charAt(0)
}

function bubbleClass(item) {
  return [isMine(item) ? 'user' : 'assistant', isNotice(item) ? 'notice' : '']
}

function showSender(item) {
  return (isGroup.value || isHumanDirect.value) && !isMine(item)
}

// ---------------- 成员管理 ----------------
function openMembers() {
  if (!activeGroupId.value) {
    showToast('先选一个群')
    return
  }
  if (!isOwner.value) {
    showToast('只有群主可以管理成员')
    return
  }
  membersLoading.value = true
  memberOpen.value = true
  loadCandidates()
  loadGroupBots()
}

async function loadCandidates() {
  try {
    const data = await apiGet(`/api/agent/groups/${encodeURIComponent(activeGroupId.value)}/candidates`)
    candidates.value = data.candidates || []
  } catch (error) {
    showToast(error?.message || '加载候选成员失败')
  } finally {
    membersLoading.value = false
  }
}

async function addCandidate(item) {
  try {
    await apiSend('POST', `/api/agent/groups/${encodeURIComponent(activeGroupId.value)}/members`, {
      members: [{ userId: item.userId, name: item.name, role: item.role || 'STUDENT' }]
    })
    await loadGroups()
    showToast(`${item.name} 已加入群`)
    loadCandidates()
  } catch (error) {
    showToast(error?.message || '拉人失败')
  }
}

async function loadGroupBots() {
  try {
    const data = await apiGet(`/api/agent/groups/${encodeURIComponent(activeGroupId.value)}/bots`)
    groupBots.inGroup = data.inGroup || []
    groupBots.available = data.available || []
  } catch (error) {
    showToast(error?.message || '加载群机器人失败')
  }
}

async function addGroupBot(bot) {
  try {
    await apiSend('POST', `/api/agent/groups/${encodeURIComponent(activeGroupId.value)}/bots`, {
      botId: bot.botId
    })
    await loadGroups()
    await loadBots()
    await loadGroupBots()
    showToast(`机器人「${bot.name}」已进群`)
  } catch (error) {
    showToast(error?.message || '机器人进群失败')
  }
}

async function removeGroupBot(member) {
  if (member.id === 'bot-teaching') {
    showToast('教学机器人是群问答入口，不能移出')
    return
  }
  try {
    await ElMessageBox.confirm(`把机器人「${member.name}」移出群？`, '移出机器人', {
      type: 'warning', confirmButtonText: '移出', cancelButtonText: '取消'
    })
    await apiSend('DELETE', `/api/agent/groups/${encodeURIComponent(activeGroupId.value)}/bots/${encodeURIComponent(member.id)}`)
    await loadGroups()
    await loadGroupBots()
    showToast(`机器人「${member.name}」已移出群`)
  } catch (error) {
    if (error === 'cancel' || error === 'close') return
    showToast(error?.message || '移出机器人失败')
  }
}

async function removeMember(item) {
  const userKey = item.id || item.userId
  if (item.type === 'bot') return
  if (item.type === 'owner') {
    showToast('群主不能移出群')
    return
  }
  try {
    await ElMessageBox.confirm(`把「${item.name}」移出群？`, '移出成员', {
      type: 'warning', confirmButtonText: '移出', cancelButtonText: '取消'
    })
    await apiSend('DELETE', `/api/agent/groups/${encodeURIComponent(activeGroupId.value)}/members/${encodeURIComponent(userKey)}`)
    await loadGroups()
    showToast(`${item.name} 已移出群`)
    loadCandidates()
  } catch (error) {
    if (error === 'cancel' || error === 'close') return
    showToast(error?.message || '移出失败')
  }
}

// 消息里的 senderId → 显示名（优先从群成员列表取）
function resolveSenderName(item) {
  if (item.role === 'user') {
    // 群聊 / 私聊：从成员列表找 senderId 对应的真实名字
    if (item.senderId) {
      const hit = activeMembers.value.find((m) => (m.id || m.userId) === item.senderId)
      if (hit) return hit.name
    }
    return isMine(item) ? '我' : (item.senderName || '好友')
  }
  return item.senderName || '教学机器人'
}

// ---------------- 机器人 / 好友 ----------------
async function loadBots() {
  try {
    const data = await apiGet('/api/agent/bots')
    bots.value = data.bots || []
  } catch (error) {
    if (error?.message) showToast(error.message)
  }
}

// ---------------- 真人好友：搜索 / 申请 / 通过 / 开聊 ----------------
async function loadFriends() {
  try {
    const data = await apiGet('/api/agent/friends')
    friends.value = data.friends || []
    friendRequests.value = data.incoming || []
    outgoingRequests.value = data.outgoing || []
  } catch (error) {
    if (error?.message) showToast(error.message)
  }
}

function openFriendDialog(tab = 'search') {
  friendTab.value = tab
  friendOpen.value = true
  loadFriends()
  if (tab === 'search' && !directory.value.length) searchUsers()
}

async function searchUsers() {
  directoryLoading.value = true
  try {
    const keyword = encodeURIComponent(friendKeyword.value.trim())
    const data = await apiGet(`/api/agent/directory?keyword=${keyword}`)
    directory.value = data.users || []
  } catch (error) {
    showToast(error?.message || '搜索用户失败')
  } finally {
    directoryLoading.value = false
  }
}

async function requestFriend(user) {
  if (friendBusy.value) return
  friendBusy.value = true
  try {
    const data = await apiSend('POST', '/api/agent/friends/request', {
      userId: user.userId,
      nickname: user.nickname || '',
      role: user.role || '',
      avatar: user.avatar || ''
    })
    showToast(data.friend?.message || '好友申请已发出')
    await loadFriends()
  } catch (error) {
    showToast(error?.message || '发送好友申请失败')
  } finally {
    friendBusy.value = false
  }
}

async function respondFriend(peerId, accept) {
  if (friendBusy.value) return
  friendBusy.value = true
  try {
    await apiSend('POST', `/api/agent/friends/requests/${encodeURIComponent(peerId)}/${accept ? 'accept' : 'reject'}`)
    showToast(accept ? '已通过好友申请' : '已忽略好友申请')
    await loadFriends()
    if (accept) await loadGroups()
  } catch (error) {
    showToast(error?.message || '处理好友申请失败')
  } finally {
    friendBusy.value = false
  }
}

async function withdrawFriend(peerId) {
  if (friendBusy.value) return
  friendBusy.value = true
  try {
    await apiSend('DELETE', `/api/agent/friends/${encodeURIComponent(peerId)}`)
    showToast('好友申请已撤回')
    await loadFriends()
  } catch (error) {
    showToast(error?.message || '撤回好友申请失败')
  } finally {
    friendBusy.value = false
  }
}

async function openFriendChat(friend) {
  if (busy.value) { showToast('正在执行上一条任务，稍等一下'); return }
  try {
    const data = await apiSend('POST', `/api/agent/friends/${encodeURIComponent(friend.peerId)}/chat`)
    activeGroupId.value = data.group.groupId
    resetActiveState()
    await loadGroups()
    await loadActive()
  } catch (error) {
    showToast(error?.message || '打开好友会话失败')
  }
}

function roleLabel(role) {
  return { TEACHER: '老师', STUDENT: '学生', ADMIN: '管理员', SUPER_ADMIN: '管理员' }[role] || '用户'
}

function friendStatusLabel(status) {
  return { accepted: '已是好友', pending_in: '待我处理', pending_out: '等待对方通过' }[status] || ''
}

function openCreateFriend(botId) {
  if (busy.value) { showToast('正在执行上一条任务，稍等一下'); return }
  apiSend('POST', '/api/agent/friends', { botId })
    .then(async (data) => {
      activeGroupId.value = data.group.groupId
      resetActiveState()
      await loadGroups()
      await loadActive()
      showToast(`已和「${data.group.title}」开聊`)
    })
    .catch((e) => showToast(e?.message || '建好友会话失败'))
}

function openBotModal() {
  botForm.name = ''
  botForm.avatar = ''
  botForm.desc = ''
  botForm.persona = ''
  botForm.agentId = 'course-builder'
  botForm.mentionName = ''
  botOpen.value = true
}

async function createBot() {
  const name = botForm.name.trim()
  if (!name) return
  try {
    await apiSend('POST', '/api/agent/bots', {
      name,
      avatar: botForm.avatar.trim(),
      desc: botForm.desc.trim(),
      persona: botForm.persona.trim(),
      agentId: botForm.agentId.trim() || 'course-builder',
      mentionName: botForm.mentionName.trim()
    })
    botOpen.value = false
    await loadBots()
    showToast(`机器人「${name}」已创建`)
  } catch (error) {
    showToast(error?.message || '创建机器人失败')
  }
}

// ---------------- 机器人主动发话 ----------------
function openProactive(botId) {
  if (!activeGroupId.value) { showToast('先选一个群或好友'); return }
  proactiveBot.value = botId || 'bot-teaching'
  proactiveText.value = ''
  proactiveOpen.value = true
}

async function sendProactive() {
  const text = proactiveText.value.trim()
  if (!text || !activeGroupId.value || proactiveBusy.value) return
  proactiveBusy.value = true
  try {
    await apiSend('POST', `/api/agent/bots/${encodeURIComponent(proactiveBot.value)}/proactive`, {
      botId: proactiveBot.value,
      sessionId: activeGroupId.value,
      // 让 Bot 按自己的人设生成这句话，而不是把调用方文本原样贴出去
      message: text,
      prompt: text
    })
    proactiveOpen.value = false
    proactiveText.value = ''
    showToast('机器人已按人设生成并发话')
    await loadActive()
    await loadGroups()
  } catch (error) {
    showToast(error?.message || '发话失败')
  } finally {
    proactiveBusy.value = false
  }
}

// ---------------- 机器人自动发言（模板） ----------------
async function openAutoSpeak() {
  if (!activeGroupId.value) { showToast('先选一个群'); return }
  if (!isOwner.value) { showToast('只有群主可以配置自动发言'); return }
  try {
    const data = await apiGet(`/api/agent/groups/${encodeURIComponent(activeGroupId.value)}/auto-speak`)
    const item = data.autoSpeak || {}
    autoForm.enabled = !!item.enabled
    autoForm.botId = item.botId || 'bot-teaching'
    autoForm.intervalSeconds = item.intervalSeconds || 600
    autoSpeakOpen.value = true
  } catch (error) {
    showToast(error?.message || '读取自动发言设置失败')
  }
}

async function saveAutoSpeak() {
  if (!activeGroupId.value || autoSpeakBusy.value) return
  autoSpeakBusy.value = true
  try {
    await apiSend('PUT', `/api/agent/groups/${encodeURIComponent(activeGroupId.value)}/auto-speak`, {
      enabled: autoForm.enabled,
      botId: autoForm.botId,
      intervalSeconds: Number(autoForm.intervalSeconds) || 600
    })
    showToast(autoForm.enabled ? '自动发言已开启（模板，不是 LLM）' : '自动发言已关闭')
    autoSpeakOpen.value = false
  } catch (error) {
    showToast(error?.message || '保存自动发言设置失败')
  } finally {
    autoSpeakBusy.value = false
  }
}

async function tickAutoSpeak() {
  if (autoSpeakBusy.value) return
  autoSpeakBusy.value = true
  try {
    const data = await apiSend('POST', '/api/agent/auto-speak/tick')
    if (data.started === false) {
      showToast('上一次检查还在进行中，请稍后再看')
      return
    }
    showToast('已触发检查，模型生成中，请稍等…')
    // 异步轮询结果：本地模型生成较慢，不阻塞点击
    let done = false
    for (let i = 0; i < 30 && !done; i++) {
      await new Promise((resolve) => setTimeout(resolve, 1000))
      const r = await apiGet('/api/agent/auto-speak/tick-result')
      if (!r.running) {
        done = true
        const sent = r.sent || []
        showToast(sent.length ? `已触发 ${sent.length} 条自动发言` : (r.error ? `检查失败：${r.error}` : '暂时没有到期的自动发言'))
      }
    }
    if (!done) showToast('模型生成较慢，结果请在消息列表查看')
    autoSpeakOpen.value = false
    await loadActive()
    await loadGroups()
  } catch (error) {
    showToast(error?.message || '触发失败')
  } finally {
    autoSpeakBusy.value = false
  }
}

// ---------------- 消息总线：用户级 SSE 频道 ----------------
async function startChannel() {
  if (!getToken()) return
  channelAbort = new AbortController()
  try {
    const response = await fetch(`${API}/api/agent/channel/stream`, {
      headers: authHeaders(),
      signal: channelAbort.signal
    })
    if (!response.ok || !response.body) throw new Error(`频道不可用（${response.status}）`)
    const reader = response.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''
    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      let cut = buffer.indexOf('\n\n')
      while (cut >= 0) {
        onChannelChunk(buffer.slice(0, cut))
        buffer = buffer.slice(cut + 2)
        cut = buffer.indexOf('\n\n')
      }
    }
  } catch (error) {
    if (error?.name === 'AbortError') return
    channelRetry = setTimeout(startChannel, 4000)
    return
  }
  // 服务端关闭后重连
  channelRetry = setTimeout(startChannel, 3000)
}

function onChannelChunk(chunk) {
  const lines = chunk.split('\n')
  if (lines.every((line) => line.startsWith(':'))) return
  const event = lines.find((line) => line.startsWith('event: '))?.slice(7) || 'message'
  const raw = lines
    .filter((line) => line.startsWith('data: '))
    .map((line) => line.slice(6))
    .join('\n')
  if (!raw) return
  let data = {}
  try {
    data = JSON.parse(raw)
  } catch (error) {
    return
  }
  if (event === 'friend_request' || event === 'friend_accepted') {
    loadFriends()
    if (event === 'friend_request') showToast('收到一条新的好友申请')
    return
  }
  if (event !== 'message') return
  loadGroups()
  // 自己发的消息由 run 流负责渲染；这里只处理其它标签页 / 端产生的消息
  if (busy.value) return
  if (data.sessionId && data.sessionId === activeGroupId.value) {
    if (!messages.value.some((item) => item.messageId === data.messageId)) {
      messages.value.push({
        messageId: data.messageId,
        role: data.role,
        content: data.content,
        senderId: data.senderId,
        senderName: data.senderName,
        senderType: data.senderType,
        createdAt: data.createdAt
      })
      scrollToBottom()
    }
  }
}

onMounted(async () => {
  await loadBots()
  await loadFriends()
  await loadGroups()
  await loadActive()
  startChannel()
})

onBeforeUnmount(() => {
  if (channelRetry) clearTimeout(channelRetry)
  if (channelAbort) channelAbort.abort()
  if (toastTimer) clearTimeout(toastTimer)
})
</script>

<template>
  <div class="chat-page" :class="{ 'chat-detail': activeGroupId }">
    <aside class="chat-sidebar">
      <div class="chat-sidebar-head">
        <div class="chat-brand">
          <span class="chat-brand-mark">塾</span>
          <span>消息</span>
        </div>
        <div class="chat-new-group">
          <button class="chat-new" :disabled="busy" @click="openFriendDialog('search')">＋ 好友</button>
          <button class="chat-new" :disabled="busy" @click="openCreateGroup()">＋ 群聊</button>
        </div>
      </div>
      <div class="chat-sidebar-search">
        <input v-model="sessionSearch" type="search" placeholder="搜索会话" aria-label="搜索会话" />
      </div>

      <div class="chat-session-list">
        <div class="chat-section">
          <div class="chat-section-head">
            <span>好友</span>
            <button class="chat-section-add" :disabled="busy" @click="openFriendDialog('requests')">
              新的朋友<span v-if="friendRequests.length" class="chat-badge">{{ friendRequests.length }}</span>
            </button>
          </div>
          <button
            v-for="f in shownFriends"
            :key="f.peerId"
            class="chat-session"
            @click="openFriendChat(f)"
          >
            <span class="chat-avatar bot">
              <img v-if="f.peerAvatar" :src="f.peerAvatar" alt="" />
              <template v-else>{{ (f.peerName || '?').charAt(0) }}</template>
            </span>
            <span class="chat-session-main">
              <span class="chat-session-top">
                <b>{{ f.peerName }}</b>
                <em>{{ roleLabel(f.peerRole) }}</em>
              </span>
              <span class="chat-session-last">{{ friendStatusLabel(f.status) }} · 点开私聊</span>
            </span>
          </button>
          <button
            v-for="item in shownFriendGroups"
            v-show="!friends.some((f) => f.groupId === item.groupId)"
            :key="item.groupId"
            class="chat-session"
            @click="openGroup(item.groupId)"
          >
            <span class="chat-avatar bot">{{ (peerOf(item)?.name || '友').charAt(0) }}</span>
            <span class="chat-session-main">
              <span class="chat-session-top">
                <b>{{ peerOf(item)?.name || item.title }}</b>
                <em>{{ timeLabel(item.lastAt) }}</em>
              </span>
              <span class="chat-session-last">{{ item.lastMessage || '还没有消息' }}</span>
            </span>
          </button>
          <p v-if="!friends.length && !friendGroups.length" class="chat-sidebar-empty">还没有好友。点「＋ 好友」按昵称 / 邮箱 / 账号找人。</p>
        </div>

        <div class="chat-section">
          <div class="chat-section-head">
            <span>机器人</span>
            <button class="chat-section-add" :disabled="busy" @click="openBotModal()">＋ 机器人</button>
          </div>
          <button
            v-for="bot in shownBots"
            :key="bot.botId"
            class="chat-session chat-session-bot"
            @click="openCreateFriend(bot.botId)"
          >
            <span class="chat-avatar bot">{{ bot.avatar || bot.name?.charAt(0) }}</span>
            <span class="chat-session-main">
              <span class="chat-session-top">
                <b>{{ bot.name }}</b>
                <em>机器人</em>
              </span>
              <span class="chat-session-last">{{ bot.desc || '点击开聊' }}</span>
            </span>
          </button>
          <button
            v-for="item in shownBotGroups"
            :key="item.groupId"
            class="chat-session"
            :class="{ active: item.groupId === activeGroupId }"
            @click="openGroup(item.groupId)"
          >
            <span class="chat-avatar bot">{{ botAvatars[(item.members || []).find((m) => m.type === 'bot')?.id] || 'AI' }}</span>
            <span class="chat-session-main">
              <span class="chat-session-top">
                <b>{{ botSessionName(item) }}</b>
                <em>{{ timeLabel(item.lastAt) }}</em>
              </span>
              <span class="chat-session-last">{{ item.lastMessage || '还没有消息' }}</span>
            </span>
          </button>
        </div>

        <div class="chat-section">
          <div class="chat-section-head">
            <span>群聊</span>
            <button class="chat-section-add" :disabled="busy" @click="openCreateGroup()">＋ 建群</button>
          </div>
          <button
            v-for="item in shownChatGroups"
            :key="item.groupId"
            class="chat-session"
            :class="{ active: item.groupId === activeGroupId }"
            @click="openGroup(item.groupId)"
          >
            <span class="chat-avatar group">群</span>
            <span class="chat-session-main">
              <span class="chat-session-top">
                <b>{{ item.title }}</b>
                <em>{{ timeLabel(item.lastAt) }}</em>
              </span>
              <span class="chat-session-last">
                <template v-if="item.lastSender">{{ item.lastSender }}：</template>{{ item.lastMessage }}
              </span>
            </span>
          </button>
          <p v-if="!chatGroups.length" class="chat-sidebar-empty">还没有群聊，点「＋ 建群」开始。</p>
        </div>
      </div>

    </aside>

    <section class="chat-main">
      <header class="chat-head">
        <div class="chat-head-left">
          <button class="chat-back" @click="newDirect()">← 返回</button>
          <span class="chat-avatar" :class="headAvatarClass">{{ headAvatarText }}</span>
          <div class="chat-head-text">
            <strong>{{ activeTitle }}</strong>
            <span class="chat-head-sub">
              <template v-if="busy">正在执行…</template>
              <template v-else-if="confirmCards.length">有待确认的写操作</template>
              <template v-else-if="isGroup">
            <span class="chat-member-avatars">
              <span v-for="m in realMembers" :key="m.id || m.userId" class="chat-mini-avatar" :class="m.type" :title="m.name">{{ memberAvatar(m) }}</span>
              <span v-if="realMembers.length > 3" class="chat-mini-more">+{{ realMembers.length - 3 }}</span>
            </span>
            {{ activeMembers.length }} 位成员
          </template>
              <template v-else-if="isHumanDirect">{{ activePeer?.role ? `${roleLabel(activePeer.role)} · ` : '' }}好友私聊（无机器人）</template>
              <template v-else>在线 · 教学智能体</template>
            </span>
          </div>
        </div>
        <div class="chat-head-actions">
          <button v-if="activeGroupId && isGroup && isOwner" class="chat-head-btn" :disabled="busy" @click="openMembers">成员</button>
          <button v-if="activeGroupId && isGroup && isOwner" class="chat-head-btn" :disabled="busy" @click="openAutoSpeak">自动发言</button>
          <button v-if="activeGroupId && isGroup && isOwner" class="chat-head-btn" :disabled="busy" @click="renameActive">改名</button>
          <button v-if="activeGroupId && isOwner" class="chat-head-btn danger" :disabled="busy" @click="removeActive">删除</button>
          <button v-if="activeGroupId && canNotify" class="chat-head-btn primary" :disabled="busy" @click="openNotify">发通知</button>
          <button v-if="activeGroupId && hasBot" class="chat-head-btn" :disabled="busy" @click="openProactive()">发话</button>
        </div>
      </header>

      <div ref="listRef" class="chat-messages">
        <div v-if="showWelcome" class="chat-welcome">
          <div class="chat-welcome-avatar" :class="{ group: isGroup }">{{ isGroup ? '群' : (activePeer ? (activePeer.name || '友').charAt(0) : 'AI') }}</div>
          <h2>{{ activeGroupId ? activeTitle : '教学智能体' }}</h2>
          <p v-if="isGroup">
            群成员：{{ memberNames }}。直接提问由教学机器人回复；「发通知」由通知机器人发一条站内消息。
          </p>
          <p v-else-if="isHumanDirect">
            你们已经是好友，直接发消息就好。这个 1:1 会话里没有机器人，消息只会在你们两个人之间同步。
          </p>
          <p v-else>课程、班级、作业、成绩，都可以直接说出来。查数据立即执行，写数据先给确认卡。</p>
          <div v-if="!isHumanDirect" class="chat-quick">
            <button v-for="item in QUICK" :key="item" @click="quick(item)">{{ item }}</button>
          </div>
        </div>

        <div v-for="item in messages" :key="item.messageId" class="chat-row" :class="rowClass(item)">
          <span v-if="!isMine(item)" class="chat-avatar" :class="avatarClass(item)">{{ avatarText(item) }}</span>
          <div class="chat-stack">
            <span v-if="showSender(item)" class="chat-sender">
              {{ resolveSenderName(item) }}
              <em v-if="item.senderType === 'auto'" class="chat-auto-tag">自动发言{{ String(item.content || '').startsWith('自动发言：') ? '（模型生成）' : '（模板）' }}</em>
            </span>
            <div class="chat-bubble" :class="bubbleClass(item)">
              <AgentMessageText :content="item.content" />
            </div>
          </div>
          <span v-if="isMine(item)" class="chat-avatar me">我</span>
        </div>

        <div v-if="streaming.active" class="chat-row assistant">
          <span class="chat-avatar bot">教</span>
          <div class="chat-stack">
            <span v-if="isGroup" class="chat-sender">教学机器人</span>
            <div v-if="streaming.plan" class="chat-plan">
              执行计划 · {{ streaming.plan.label }}
              <span v-if="streaming.plan.steps?.length"> · {{ streaming.plan.steps.length }} 步</span>
            </div>
            <div v-if="streaming.steps.length" class="chat-steps">
              <div v-for="step in streaming.steps" :key="step.id" class="chat-step" :class="step.state">
                <span class="chat-step-dot"></span>
                <span class="chat-step-name">{{ step.label }}</span>
                <span v-if="step.ms" class="chat-step-ms">{{ step.ms }} ms</span>
                <span v-else-if="step.state === 'running'" class="chat-step-ms">运行中…</span>
              </div>
            </div>
            <div v-if="streaming.text" class="chat-bubble assistant">
              <AgentMessageText :content="streaming.text" />
            </div>
            <div v-else-if="!streaming.error" class="chat-bubble assistant typing">
              <span></span><span></span><span></span>
            </div>
            <div v-if="streaming.error" class="chat-error">{{ streaming.error }}</div>
          </div>
        </div>

        <div v-for="card in confirmCards" :key="card.confirmId" class="chat-confirm">
          <div class="chat-confirm-head">
            <b>需要你确认{{ card.count > 1 ? `（共 ${card.count} 步）` : '' }}</b>
            <span v-if="card.botName" class="chat-bot-sender">由「{{ card.botName }}」发起</span>
            <span class="chat-risk" :class="String(card.risk).toLowerCase()">{{ card.riskLabel }} · {{ card.risk }}</span>
          </div>
          <p v-for="(act, index) in card.actions" :key="index" class="chat-confirm-line">
            <template v-if="card.count > 1">{{ index + 1 }}. </template>
            <span v-if="act.agentName" class="chat-agent-chip">{{ act.agentName }}</span>
            {{ act.title || toolLabel(act.tool) }}：{{ prettyArgs(act.args) || act.tool }}
          </p>
          <div class="chat-confirm-actions">
            <button class="chat-btn primary" :disabled="card.busy" @click="decide(card, true)">确认执行</button>
            <button class="chat-btn" :disabled="card.busy" @click="decide(card, false)">取消</button>
          </div>
        </div>
      </div>

      <footer class="chat-composer">
        <div class="chat-mention-wrap">
          <textarea
            ref="draftRef"
            v-model="draft"
            rows="1"
            :placeholder="`发消息到「${activeTitle}」…（输入 @ 提及机器人；Enter 发送，Shift+Enter 换行）`"
            :disabled="busy"
            @input="onDraftInput"
            @keydown="onDraftKeydown"
          ></textarea>
          <div v-if="mentionOpen && mentionCandidates.length" class="chat-mention-menu">
            <div
              v-for="(bot, index) in mentionCandidates"
              :key="bot.botId || bot.id"
              class="chat-mention-item"
              :class="{ active: index === mentionIndex }"
              @mousedown.prevent="insertMention(bot)"
            >
              <span class="chat-mention-avatar">{{ bot.avatar || String(bot.name || '?').charAt(0) }}</span>
              <span class="chat-mention-name">{{ bot.mentionName || bot.name }}</span>
              <span v-if="bot.desc" class="chat-mention-desc">{{ bot.desc }}</span>
            </div>
          </div>
        </div>
        <button class="chat-send" :disabled="busy || !draft.trim()" @click="send">
          {{ busy ? '执行中' : '发送' }}
        </button>
      </footer>
    </section>

    <div v-if="createOpen" class="chat-modal-mask" @click.self="createOpen = false">
      <div class="chat-modal">
        <h3>新建群聊</h3>
        <label class="chat-field">
          <span>群名称</span>
          <input
            v-model="createForm.title"
            maxlength="40"
            placeholder="例如：高一(1)班 教学群"
            @keydown.enter="createGroup"
          />
        </label>
        <label class="chat-check">
          <input v-model="createForm.withNotifyBot" type="checkbox" />
          <span>把「通知机器人」拉进群（用来发站内通知）</span>
        </label>
        <p class="chat-modal-note">
          成员：我 + 教学机器人{{ createForm.withNotifyBot ? ' + 通知机器人' : '' }}。
          学生端还没有聊天入口，暂时只能拉机器人进来。
        </p>
        <div class="chat-modal-actions">
          <button class="chat-btn" @click="createOpen = false">取消</button>
          <button class="chat-btn primary" :disabled="!createForm.title.trim()" @click="createGroup">创建群聊</button>
        </div>
      </div>
    </div>


    <div v-if="memberOpen" class="chat-modal-mask" @click.self="memberOpen = false">
      <div class="chat-modal member-modal">
        <h3>群成员</h3>
        <div class="chat-member-list">
          <div v-for="m in activeMembers" :key="m.id || m.userId" class="chat-member-row" :class="{ bot: m.type === 'bot', owner: m.type === 'owner' }">
            <span class="chat-member-avatar" :class="m.type">{{ memberAvatar(m) }}</span>
            <span class="chat-member-name">{{ m.name }}</span>
            <span class="chat-member-role">{{ m.type === 'owner' ? '群主' : m.type === 'bot' ? '机器人' : m.role || '成员' }}</span>
            <button v-if="isOwner && m.type === 'member'" class="chat-member-remove" @click="removeMember(m)">移出</button>
            <button v-if="isOwner && m.type === 'bot' && m.id !== 'bot-teaching'" class="chat-member-remove" @click="removeGroupBot(m)">移出</button>
          </div>
        </div>
        <div v-if="isOwner" class="chat-candidate-section">
          <h4>拉人进群</h4>
          <p v-if="membersLoading" class="chat-candidate-hint">加载中…</p>
          <p v-else-if="!candidates.length" class="chat-candidate-hint">没有可拉的学生（你还没有教学班里的学生）</p>
          <div v-for="c in candidates" :key="c.userId" class="chat-candidate-row">
            <span class="chat-candidate-name">{{ c.name }}</span>
            <span class="chat-candidate-class">{{ c.classroomName }}</span>
            <button class="chat-member-add" @click="addCandidate(c)">拉进群</button>
          </div>
        </div>
        <div v-if="isOwner" class="chat-candidate-section">
          <h4>加机器人进群</h4>
          <p v-if="!groupBots.available.length" class="chat-candidate-hint">你的机器人都在群里了，点左侧「＋ 机器人」可以再建几个。</p>
          <div v-for="b in groupBots.available" :key="b.botId" class="chat-candidate-row">
            <span class="chat-candidate-name">{{ b.avatar || b.name?.charAt(0) }} {{ b.name }}</span>
            <span class="chat-candidate-class">{{ b.desc || '机器人' }}</span>
            <button class="chat-member-add" @click="addGroupBot(b)">加进群</button>
          </div>
        </div>
        <div class="chat-modal-actions">
          <button class="chat-btn" @click="memberOpen = false">关闭</button>
        </div>
      </div>
    </div>

    <div v-if="notifyOpen" class="chat-modal-mask" @click.self="!notifyBusy && (notifyOpen = false)">
      <div class="chat-modal">
        <h3>通知机器人发通知</h3>
        <textarea
          v-model="notifyText"
          class="chat-modal-textarea"
          rows="4"
          maxlength="2000"
          placeholder="例如：明天上午 9 点交实验一，迟交扣 10 分。"
        ></textarea>
        <p class="chat-modal-note">
          这是群里的<b>站内消息</b>：会落库 + 广播给在线的端，但<b>不是微信 / 短信 / App 推送</b>。
          群里的学生账号登录后能在自己的消息页看到这条通知。
        </p>
        <div class="chat-modal-actions">
          <button class="chat-btn" :disabled="notifyBusy" @click="notifyOpen = false">取消</button>
          <button class="chat-btn primary" :disabled="notifyBusy || !notifyText.trim()" @click="sendNotify">
            {{ notifyBusy ? '发送中…' : '发到群里' }}
          </button>
        </div>
      </div>
    </div>


    <div v-if="botOpen" class="chat-modal-mask bot-modal" @click.self="botOpen = false">
      <div class="chat-modal">
        <h3>新建机器人</h3>
        <div class="chat-bot-fields">
          <label>
            <span>名字（最多 20 字）</span>
            <input v-model="botForm.name" maxlength="20" placeholder="例如：备课助手" />
          </label>
          <label>
            <span>头像字（1-2 个，可空）</span>
            <input v-model="botForm.avatar" maxlength="2" placeholder="例如：备" />
          </label>
          <label>
            <span>简介</span>
            <input v-model="botForm.desc" maxlength="120" placeholder="一句话说明它能干什么" />
          </label>
          <label>
            <span>人格提示词</span>
            <textarea v-model="botForm.persona" maxlength="500" placeholder="描述这个机器人的说话风格 / 擅长领域"></textarea>
          </label>
          <label>
            <span>绑定 Agent（决定它能调哪些工具）</span>
            <select v-model="botForm.agentId">
              <option value="course-builder">课程构建 Agent</option>
              <option value="workbench-builder">教学助手 Agent</option>
              <option value="grading">成绩 Agent</option>
              <option value="assistant">通用助手</option>
            </select>
          </label>
          <label>
            <span>@ 名字（群里被 @ 时用，可空则用名字）</span>
            <input v-model="botForm.mentionName" maxlength="20" placeholder="例如：备课" />
          </label>
        </div>
        <p class="chat-modal-note">
          这是「机器人 roster」：建好后出现在左侧「好友」区，点它就能开 1:1 会话。
          人格提示词会拼进 system prompt 驱动 LLM；群聊里 @ 它的名字即可让它发言。
        </p>
        <div class="chat-modal-actions">
          <button class="chat-btn" @click="botOpen = false">取消</button>
          <button class="chat-btn primary" :disabled="!botForm.name.trim()" @click="createBot">创建</button>
        </div>
      </div>
    </div>

    <div v-if="proactiveOpen" class="chat-modal-mask" @click.self="!proactiveBusy && (proactiveOpen = false)">
      <div class="chat-modal">
        <h3>让机器人主动发话</h3>
        <div class="chat-bot-fields">
          <label>
            <span>选哪个机器人</span>
            <select v-model="proactiveBot">
              <option v-for="b in bots" :key="b.botId" :value="b.botId">{{ b.name }}</option>
            </select>
          </label>
          <label>
            <span>发什么</span>
            <textarea v-model="proactiveText" rows="3" maxlength="2000" placeholder="直接写内容，或者后续接 LLM 自动生成"></textarea>
          </label>
        </div>
        <p class="chat-modal-note">
          机器人会<b>主动</b>往当前会话发一条站内消息（不等你提问）。
          内容是直接写的，不是 LLM 生成——接模型前不假装。
        </p>
        <div class="chat-modal-actions">
          <button class="chat-btn" :disabled="proactiveBusy" @click="proactiveOpen = false">取消</button>
          <button class="chat-btn primary" :disabled="proactiveBusy || !proactiveText.trim()" @click="sendProactive">
            {{ proactiveBusy ? '发送中…' : '发话' }}
          </button>
        </div>
      </div>
    </div>

    <div v-if="autoSpeakOpen" class="chat-modal-mask" @click.self="!autoSpeakBusy && (autoSpeakOpen = false)">
      <div class="chat-modal">
        <h3>机器人自动发言（模板）</h3>
        <label class="chat-switch-row">
          <input type="checkbox" v-model="autoForm.enabled" />
          <span>开启自动发言</span>
        </label>
        <div class="chat-bot-fields">
          <label>
            <span>哪个机器人发</span>
            <select v-model="autoForm.botId">
              <option
                v-for="m in activeMembers.filter((x) => x.type === 'bot')"
                :key="m.id || m.userId"
                :value="m.id || m.userId"
              >{{ m.name }}</option>
            </select>
          </label>
          <label>
            <span>间隔（秒，60–86400）</span>
            <input v-model.number="autoForm.intervalSeconds" type="number" min="60" max="86400" />
          </label>
        </div>
        <p class="chat-modal-note">
          默认关闭；开启后每 {{ Math.max(1, Math.round((autoForm.intervalSeconds || 600) / 60)) }} 分钟由选中的机器人发一条<b>固定模板</b>，
          消息带「自动发言（模板）」标记。内容<b>不接大模型</b>，也不是微信 / 短信推送；只有群主能配置。
          刚开启时要等一个间隔才会发第一条。
        </p>
        <div class="chat-modal-actions">
          <button class="chat-btn" :disabled="autoSpeakBusy" @click="tickAutoSpeak">手动检查到期</button>
          <button class="chat-btn" :disabled="autoSpeakBusy" @click="autoSpeakOpen = false">取消</button>
          <button class="chat-btn primary" :disabled="autoSpeakBusy" @click="saveAutoSpeak">
            {{ autoSpeakBusy ? '保存中…' : '保存' }}
          </button>
        </div>
      </div>
    </div>

    <div v-if="friendOpen" class="chat-modal-mask" @click.self="friendOpen = false">
      <div class="chat-modal friend-modal">
        <h3>添加好友</h3>
        <div class="chat-tabs">
          <button :class="{ active: friendTab === 'search' }" @click="friendTab = 'search'">搜人</button>
          <button :class="{ active: friendTab === 'requests' }" @click="friendTab = 'requests'">
            新的朋友<span v-if="friendRequests.length" class="chat-badge">{{ friendRequests.length }}</span>
          </button>
        </div>

        <template v-if="friendTab === 'search'">
          <div class="chat-friend-search">
            <input
              v-model="friendKeyword"
              maxlength="60"
              placeholder="昵称 / 邮箱 / 账号"
              @keyup.enter="searchUsers"
            />
            <button class="chat-btn primary" :disabled="directoryLoading" @click="searchUsers">
              {{ directoryLoading ? '搜索中…' : '搜索' }}
            </button>
          </div>
          <div class="chat-friend-list">
            <div v-for="u in directory" :key="u.userId" class="chat-friend-row">
              <span class="chat-avatar bot">{{ (u.nickname || '?').charAt(0) }}</span>
              <span class="chat-friend-main">
                <b>{{ u.nickname }}</b>
                <small>{{ roleLabel(u.role) }} · {{ u.emailMasked }}</small>
              </span>
              <button class="chat-btn" :disabled="friendBusy" @click="requestFriend(u)">加好友</button>
            </div>
            <p v-if="!directory.length" class="chat-modal-note">没有搜到人。换个昵称或邮箱再试；只显示活跃账号。</p>
          </div>
          <p v-if="outgoingRequests.length" class="chat-modal-note">
            已发出 {{ outgoingRequests.length }} 条申请：{{ outgoingRequests.map((r) => r.peerName).join('、') }}
          </p>
          <p class="chat-modal-note">
            好友是<b>真实账号之间</b>的关系：对方登录后会在「新的朋友」看到申请，通过后两个人的消息记录互通。
            这是本机站内好友，不是微信好友。
          </p>
        </template>

        <template v-else>
          <div class="chat-friend-list">
            <div v-for="r in friendRequests" :key="r.peerId" class="chat-friend-row">
              <span class="chat-avatar bot">{{ (r.peerName || '?').charAt(0) }}</span>
              <span class="chat-friend-main">
                <b>{{ r.peerName }}</b>
                <small>{{ roleLabel(r.peerRole) }} 想加你为好友</small>
              </span>
              <button class="chat-btn primary" :disabled="friendBusy" @click="respondFriend(r.peerId, true)">同意</button>
              <button class="chat-btn" :disabled="friendBusy" @click="respondFriend(r.peerId, false)">忽略</button>
            </div>
            <div v-for="r in outgoingRequests" :key="r.peerId" class="chat-friend-row">
              <span class="chat-avatar bot">{{ (r.peerName || '?').charAt(0) }}</span>
              <span class="chat-friend-main">
                <b>{{ r.peerName }}</b>
                <small>我发出的申请 · 等待对方通过</small>
              </span>
              <button class="chat-btn" :disabled="friendBusy" @click="withdrawFriend(r.peerId)">撤回</button>
            </div>
            <p v-if="!friendRequests.length && !outgoingRequests.length" class="chat-modal-note">暂时没有新的好友申请。</p>
          </div>
          <p class="chat-modal-note">通过后会自动建一个 1:1 会话，双方都能看到并回复；还没通过的申请可以撤回。</p>
        </template>

        <div class="chat-modal-actions">
          <button class="chat-btn" @click="friendOpen = false">关闭</button>
        </div>
      </div>
    </div>
    <transition name="chat-toast">
      <div v-if="toast" class="chat-toast">{{ toast }}</div>
    </transition>
  </div>
</template>

<style scoped>
.chat-page {
  display: grid;
  grid-template-columns: 292px minmax(0, 1fr);
  height: calc(100vh - 132px);
  min-height: 520px;
  border: 1px solid var(--line);
  border-radius: 18px;
  overflow: hidden;
  background: #fbf9f4;
  box-shadow: var(--shadow-soft);
}

/* 两级布局：没选会话时只显示列表；选了会话后只显示聊天区 */
.chat-page:not(.chat-detail) {
  grid-template-columns: minmax(0, 1fr);
}

.chat-page:not(.chat-detail) .chat-main {
  display: none;
}

.chat-page:not(.chat-detail) .chat-sidebar {
  width: 100%;
  max-width: 760px;
  margin: 0 auto;
  border-right: 0;
}

.chat-page.chat-detail .chat-sidebar {
  display: none;
}

.chat-page.chat-detail {
  grid-template-columns: 1fr;
}

.chat-back {
  display: none;
  align-items: center;
  gap: 4px;
  padding: 5px 10px;
  border: 1px solid var(--line-strong);
  border-radius: 8px;
  background: #fffdf8;
  color: var(--text-main);
  font-size: 12px;
  cursor: pointer;
}

.chat-detail .chat-back {
  display: flex;
}

.chat-detail .chat-head-hint {
  display: none;
}

.chat-sidebar {
  display: flex;
  flex-direction: column;
  min-height: 0;
  background: #f2eee4;
  border-right: 1px solid var(--line);
}

.chat-sidebar-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 16px;
  border-bottom: 1px solid var(--line);
}

.chat-brand {
  display: flex;
  align-items: center;
  gap: 8px;
  font-weight: 700;
  letter-spacing: 0.04em;
}

.chat-brand-mark {
  display: grid;
  place-items: center;
  width: 28px;
  height: 28px;
  border-radius: 9px;
  background: var(--brand);
  color: #f7f4ec;
  font-size: 14px;
}

.chat-new-group {
  display: flex;
  gap: 6px;
}

.chat-new {
  padding: 6px 10px;
  border: 1px solid var(--line-strong);
  border-radius: 999px;
  background: #fffdf8;
  color: var(--text-main);
  font-size: 12px;
  white-space: nowrap;
  cursor: pointer;
}

.chat-new:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.chat-session-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 8px;
}

.chat-session {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  padding: 10px;
  border: 0;
  border-radius: 10px;
  background: transparent;
  text-align: left;
  cursor: pointer;
}

.chat-session:hover {
  background: rgba(255, 255, 255, 0.7);
}

.chat-session.active {
  background: #e3ece4;
}

.chat-session-main {
  min-width: 0;
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.chat-session-top {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
}

.chat-session-top b {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-main);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.chat-session-top em {
  flex: none;
  font-style: normal;
  font-size: 11px;
  color: var(--text-soft);
}

.chat-session-last {
  font-size: 12px;
  color: var(--text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.chat-sidebar-empty {
  padding: 24px 12px;
  font-size: 12px;
  color: var(--text-soft);
  text-align: center;
}

.chat-bus-note {
  padding: 10px 14px;
  border-top: 1px solid var(--line);
  font-size: 11px;
  line-height: 1.5;
  color: var(--text-soft);
}

.chat-avatar {
  flex: none;
  display: grid;
  place-items: center;
  width: 34px;
  height: 34px;
  border-radius: 10px;
  font-size: 12px;
  font-weight: 700;
}

.chat-avatar.bot {
  background: linear-gradient(135deg, #39544a, #20332c);
  color: #f4efe4;
}

.chat-avatar.group {
  background: linear-gradient(135deg, #5a6f96, #394a68);
  color: #f2f4f8;
}

.chat-avatar.notify {
  background: linear-gradient(135deg, #c2892f, #96631c);
  color: #fdf6e8;
}

.chat-avatar.me {
  background: #e7dcc8;
  color: #4a3d2c;
}

.chat-main {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  background:
    radial-gradient(circle at 88% 6%, rgba(97, 123, 93, 0.05), transparent 32%),
    #fbf9f4;
}

.chat-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 20px;
  border-bottom: 1px solid var(--line);
  background: rgba(255, 255, 255, 0.72);
}

.chat-head-left {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.chat-head-text {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.chat-head-text strong {
  font-size: 14px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.chat-head-sub {
  font-size: 11px;
  color: var(--text-soft);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.chat-head-actions {
  flex: none;
  display: flex;
  gap: 6px;
}

.chat-head-btn {
  padding: 5px 10px;
  border: 1px solid var(--line-strong);
  border-radius: 8px;
  background: #fffdf8;
  color: var(--text-main);
  font-size: 11px;
  cursor: pointer;
}

.chat-head-btn.primary {
  border-color: var(--brand);
  background: var(--brand);
  color: #f7f4ec;
}

.chat-head-btn.danger {
  color: #8c352f;
  border-color: #dcc3be;
}

.chat-head-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.chat-messages {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 22px 24px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.chat-welcome {
  margin: auto;
  max-width: 560px;
  text-align: center;
}

.chat-welcome-avatar {
  display: grid;
  place-items: center;
  width: 62px;
  height: 62px;
  margin: 0 auto 14px;
  border-radius: 18px;
  background: linear-gradient(135deg, #39544a, #20332c);
  color: #f4efe4;
  font-size: 20px;
  font-weight: 700;
}

.chat-welcome-avatar.group {
  background: linear-gradient(135deg, #5a6f96, #394a68);
}

.chat-welcome h2 {
  margin: 0 0 8px;
  font-size: 20px;
}

.chat-welcome p {
  margin: 0 0 18px;
  font-size: 13px;
  line-height: 1.7;
  color: var(--text-muted);
}

.chat-quick {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
}

.chat-quick button {
  padding: 8px 14px;
  border: 1px solid var(--line-strong);
  border-radius: 999px;
  background: #fffdf8;
  font-size: 12px;
  color: var(--text-main);
  cursor: pointer;
}

.chat-quick button:hover {
  background: #eef3ec;
}

.chat-row {
  display: flex;
  align-items: flex-start;
  gap: 10px;
}

.chat-row.user {
  justify-content: flex-end;
}

.chat-stack {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-width: min(78%, 720px);
  min-width: 0;
}

.chat-sender {
  align-self: flex-start;
  font-size: 11px;
  color: var(--text-soft);
}

.chat-auto-tag {
  margin-left: 6px;
  padding: 1px 6px;
  border-radius: 999px;
  background: #efe7d8;
  color: #7a6646;
  font-style: normal;
  font-size: 10px;
}

.chat-switch-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 4px 0 14px;
  font-size: 13px;
  color: var(--text-main);
  cursor: pointer;
}

.chat-switch-row input {
  width: 16px;
  height: 16px;
  accent-color: var(--brand);
}

.chat-row.user .chat-stack {
  align-items: flex-end;
}

.chat-bubble {
  max-width: 100%;
  padding: 10px 14px;
  border-radius: 14px;
  font-size: 13.5px;
  line-height: 1.75;
  white-space: pre-wrap;
  word-break: break-word;
}

.chat-bubble.assistant {
  background: #ffffff;
  border: 1px solid var(--line);
  border-top-left-radius: 4px;
  color: var(--text-main);
  box-shadow: 0 4px 14px rgba(91, 71, 42, 0.05);
}

.chat-bubble.assistant.notice {
  background: #fdf4e2;
  border-color: #e6d2a8;
  border-left: 3px solid #c2892f;
}

.chat-bubble.user {
  background: #dfeedd;
  border-top-right-radius: 4px;
  color: #22372c;
}

.chat-bubble.typing {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 14px 16px;
}

.chat-bubble.typing span {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--text-soft);
  animation: chat-blink 1.1s infinite ease-in-out;
}

.chat-bubble.typing span:nth-child(2) {
  animation-delay: 0.18s;
}

.chat-bubble.typing span:nth-child(3) {
  animation-delay: 0.36s;
}

@keyframes chat-blink {
  0%, 80%, 100% { opacity: 0.3; transform: translateY(0); }
  40% { opacity: 1; transform: translateY(-2px); }
}

.chat-plan {
  align-self: flex-start;
  padding: 4px 10px;
  border-radius: 999px;
  background: #efe9dc;
  font-size: 11px;
  color: var(--text-muted);
}

.chat-steps {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 8px 12px;
  border: 1px dashed var(--line-strong);
  border-radius: 10px;
  background: rgba(255, 255, 255, 0.55);
}

.chat-step {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: var(--text-muted);
}

.chat-step-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--line-strong);
}

.chat-step.running .chat-step-dot {
  background: #c2892f;
  animation: chat-blink 1s infinite;
}

.chat-step.ok .chat-step-dot {
  background: var(--success);
}

.chat-step.failed .chat-step-dot {
  background: var(--danger);
}

.chat-step-name {
  color: var(--text-main);
}

.chat-step-ms {
  margin-left: auto;
  font-size: 11px;
  color: var(--text-soft);
}

.chat-error {
  padding: 8px 12px;
  border-radius: 10px;
  background: #f7e7e4;
  color: #8c352f;
  font-size: 12px;
  line-height: 1.6;
}

.chat-confirm {
  align-self: flex-start;
  width: min(78%, 620px);
  margin-left: 44px;
  padding: 14px 16px;
  border: 1px solid #d8c9ad;
  border-radius: 12px;
  background: #fffdf6;
  box-shadow: 0 6px 18px rgba(91, 71, 42, 0.08);
}

.chat-confirm-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 8px;
  font-size: 13px;
}

.chat-bot-sender {
  margin-left: auto;
  margin-right: 8px;
  padding: 2px 8px;
  border-radius: 999px;
  background: #e8eef7;
  font-size: 11px;
  color: #35507a;
  white-space: nowrap;
}

.chat-risk {
  padding: 2px 8px;
  border-radius: 999px;
  background: #efe9dc;
  font-size: 11px;
  color: var(--text-muted);
}

.chat-risk.r3 {
  background: #f7e7e4;
  color: #8c352f;
}

.chat-confirm-line {
  margin: 4px 0;
  font-size: 12.5px;
  line-height: 1.6;
  color: var(--text-muted);
}

.chat-agent-chip {
  display: inline-block;
  margin-right: 6px;
  padding: 1px 7px;
  border-radius: 999px;
  background: #e3ece4;
  color: #33513f;
  font-size: 11px;
}

.chat-confirm-actions {
  display: flex;
  gap: 8px;
  margin-top: 10px;
}

.chat-btn {
  padding: 7px 14px;
  border: 1px solid var(--line-strong);
  border-radius: 8px;
  background: #fff;
  font-size: 12px;
  cursor: pointer;
}

.chat-btn.primary {
  border-color: var(--brand);
  background: var(--brand);
  color: #f7f4ec;
}

.chat-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.chat-composer {
  display: flex;
  align-items: flex-end;
  gap: 10px;
  padding: 14px 20px;
  border-top: 1px solid var(--line);
  background: rgba(255, 255, 255, 0.82);
}

.chat-mention-wrap {
  flex: 1;
  position: relative;
  min-width: 0;
}

.chat-mention-wrap textarea {
  width: 100%;
  box-sizing: border-box;
}

.chat-mention-menu {
  position: absolute;
  bottom: calc(100% + 6px);
  left: 0;
  right: 0;
  z-index: 30;
  max-height: 240px;
  overflow-y: auto;
  padding: 6px;
  border: 1px solid var(--line-strong);
  border-radius: 10px;
  background: #fffdf8;
  box-shadow: 0 8px 24px rgba(40, 50, 40, 0.14);
}

.chat-mention-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 7px 9px;
  border-radius: 7px;
  cursor: pointer;
  font-size: 13px;
}

.chat-mention-item.active,
.chat-mention-item:hover {
  background: rgba(97, 123, 93, 0.12);
}

.chat-mention-avatar {
  flex: none;
  width: 22px;
  height: 22px;
  display: grid;
  place-items: center;
  border-radius: 50%;
  background: var(--brand);
  color: #f7f4ec;
  font-size: 12px;
}

.chat-mention-name { font-weight: 600; }
.chat-mention-desc { color: #7c8378; font-size: 12px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

.chat-composer textarea {
  flex: 1;
  max-height: 120px;
  min-height: 42px;
  padding: 11px 14px;
  border: 1px solid var(--line-strong);
  border-radius: 10px;
  background: #fffdf8;
  font-family: inherit;
  font-size: 13.5px;
  line-height: 1.5;
  resize: vertical;
  outline: none;
}

.chat-composer textarea:focus {
  border-color: #93a89a;
  box-shadow: 0 0 0 3px rgba(97, 123, 93, 0.12);
}

.chat-send {
  flex: none;
  padding: 11px 20px;
  border: 0;
  border-radius: 10px;
  background: var(--brand);
  color: #f7f4ec;
  font-size: 13px;
  cursor: pointer;
}

.chat-send:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.chat-modal-mask {
  position: fixed;
  inset: 0;
  z-index: 60;
  display: grid;
  place-items: center;
  padding: 20px;
  background: rgba(32, 42, 36, 0.38);
  backdrop-filter: blur(2px);
}

.chat-modal {
  width: min(440px, 100%);
  padding: 20px 22px;
  border: 1px solid var(--line);
  border-radius: 16px;
  background: #fffdf8;
  box-shadow: 0 24px 60px rgba(32, 42, 36, 0.18);
}

.chat-modal h3 {
  margin: 0 0 14px;
  font-size: 16px;
}

.chat-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-bottom: 12px;
  font-size: 12px;
  color: var(--text-muted);
}

.chat-field input,
.chat-modal-textarea {
  width: 100%;
  padding: 10px 12px;
  border: 1px solid var(--line-strong);
  border-radius: 10px;
  background: #fff;
  font-family: inherit;
  font-size: 13.5px;
  line-height: 1.5;
  outline: none;
}

.chat-field input:focus,
.chat-modal-textarea:focus {
  border-color: #93a89a;
  box-shadow: 0 0 0 3px rgba(97, 123, 93, 0.12);
}

.chat-modal-textarea {
  resize: vertical;
}

.chat-check {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  margin-bottom: 10px;
  font-size: 12.5px;
  line-height: 1.6;
  color: var(--text-main);
}

.chat-check input {
  margin-top: 3px;
}

.chat-modal-note {
  margin: 0 0 14px;
  padding: 9px 11px;
  border-radius: 9px;
  background: #f2eee4;
  font-size: 11.5px;
  line-height: 1.65;
  color: var(--text-muted);
}

.chat-modal-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}

.chat-toast {
  position: fixed;
  left: 50%;
  bottom: 42px;
  transform: translateX(-50%);
  padding: 9px 16px;
  border-radius: 999px;
  background: rgba(44, 62, 54, 0.92);
  color: #f7f4ec;
  font-size: 12px;
  z-index: 40;
}

.chat-toast-enter-active,
.chat-toast-leave-active {
  transition: opacity 0.2s ease;
}

.chat-toast-enter-from,
.chat-toast-leave-to {
  opacity: 0;
}

@media (max-width: 900px) {
  .chat-page {
    grid-template-columns: 1fr;
    height: auto;
    min-height: calc(100vh - 160px);
  }

  .chat-sidebar {
    max-height: 220px;
    border-right: 0;
    border-bottom: 1px solid var(--line);
  }

  .chat-messages {
    padding: 16px;
    min-height: 50vh;
  }

  .chat-stack,
  .chat-confirm {
    max-width: 88%;
  }

  .chat-confirm {
    margin-left: 0;
  }
}

.chat-modal.member-modal {
  width: min(480px, 100%);
}

.chat-member-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 200px;
  overflow-y: auto;
  margin-bottom: 14px;
}

.chat-member-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 8px;
  border-radius: 8px;
  background: #f7f4ec;
}

.chat-member-avatar {
  flex: none;
  display: grid;
  place-items: center;
  width: 28px;
  height: 28px;
  border-radius: 8px;
  font-size: 11px;
  font-weight: 700;
  background: linear-gradient(135deg, #39544a, #20332c);
  color: #f4efe4;
}

.chat-member-avatar.bot {
  background: linear-gradient(135deg, #5a6f96, #394a68);
}

.chat-member-avatar.owner {
  background: #e7dcc8;
  color: #4a3d2c;
}

.chat-member-name {
  flex: 1;
  font-size: 13px;
  font-weight: 500;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.chat-member-role {
  font-size: 10px;
  color: var(--text-soft);
}

.chat-member-remove,
.chat-member-add {
  flex: none;
  padding: 3px 8px;
  border: 1px solid var(--line-strong);
  border-radius: 6px;
  background: #fff;
  font-size: 11px;
  color: var(--text-muted);
  cursor: pointer;
}

.chat-member-remove:hover {
  border-color: #dcc3be;
  color: #8c352f;
}

.chat-member-add:hover {
  border-color: var(--brand);
  color: var(--brand);
}

.chat-candidate-section {
  border-top: 1px solid var(--line);
  padding-top: 12px;
  margin-bottom: 12px;
}

.chat-candidate-section h4 {
  margin: 0 0 8px;
  font-size: 12px;
  color: var(--text-muted);
}

.chat-candidate-hint {
  margin: 0;
  font-size: 12px;
  color: var(--text-soft);
}

.chat-candidate-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 5px 8px;
  border-radius: 7px;
  background: rgba(255, 255, 255, 0.6);
}

.chat-candidate-name {
  flex: 1;
  font-size: 12.5px;
  font-weight: 500;
}

.chat-candidate-class {
  font-size: 10px;
  color: var(--text-soft);
  max-width: 120px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}


.chat-member-avatars {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  margin-right: 6px;
}

.chat-mini-avatar {
  display: grid;
  place-items: center;
  width: 18px;
  height: 18px;
  border-radius: 50%;
  font-size: 9px;
  font-weight: 700;
  background: linear-gradient(135deg, #39544a, #20332c);
  color: #f4efe4;
  border: 1.5px solid #fbf9f4;
}

.chat-mini-avatar.bot {
  background: linear-gradient(135deg, #5a6f96, #394a68);
}

.chat-mini-avatar.owner {
  background: #e7dcc8;
  color: #4a3d2c;
}

.chat-mini-more {
  font-size: 10px;
  color: var(--text-soft);
  margin-left: 2px;
}


.chat-section {
  padding: 6px 0;
}

.chat-section + .chat-section {
  border-top: 1px solid var(--line);
}

.chat-section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 4px 12px 6px;
  font-size: 11px;
  font-weight: 600;
  color: var(--text-soft);
  letter-spacing: 0.04em;
}

.chat-section-add {
  padding: 2px 8px;
  border: 1px solid var(--line-strong);
  border-radius: 999px;
  background: #fffdf8;
  color: var(--text-muted);
  font-size: 11px;
  cursor: pointer;
}

.chat-section-add:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.chat-session-bot {
  opacity: 0.92;
}

.chat-modal.bot-modal {
  width: min(460px, 100%);
}

.chat-bot-fields {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin-bottom: 14px;
}

.chat-bot-fields label {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 11.5px;
  color: var(--text-muted);
}

.chat-bot-fields input,
.chat-bot-fields textarea {
  padding: 8px 10px;
  border: 1px solid var(--line-strong);
  border-radius: 8px;
  background: #fff;
  font-family: inherit;
  font-size: 13px;
  outline: none;
}

.chat-bot-fields input:focus,
.chat-bot-fields textarea:focus {
  border-color: #93a89a;
  box-shadow: 0 0 0 3px rgba(97, 123, 93, 0.12);
}

.chat-bot-fields textarea {
  resize: vertical;
  min-height: 60px;
}


.chat-badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 16px;
  height: 16px;
  margin-left: 4px;
  padding: 0 4px;
  border-radius: 999px;
  background: #c25b4a;
  color: #fff;
  font-size: 10px;
  font-weight: 600;
}

.chat-avatar img {
  width: 100%;
  height: 100%;
  border-radius: inherit;
  object-fit: cover;
}

.friend-modal {
  width: min(520px, 100%);
}

.chat-tabs {
  display: flex;
  gap: 6px;
  margin-bottom: 12px;
}

.chat-tabs button {
  padding: 5px 12px;
  border: 1px solid var(--line-strong);
  border-radius: 999px;
  background: #fffdf8;
  color: var(--text-muted);
  font-size: 12px;
  cursor: pointer;
}

.chat-tabs button.active {
  border-color: #93a89a;
  background: #eef3ec;
  color: var(--text);
  font-weight: 600;
}

.chat-friend-search {
  display: flex;
  gap: 8px;
  margin-bottom: 10px;
}

.chat-friend-search input {
  flex: 1;
  padding: 8px 10px;
  border: 1px solid var(--line-strong);
  border-radius: 8px;
  background: #fff;
  font-family: inherit;
  font-size: 13px;
  outline: none;
}

.chat-friend-search input:focus {
  border-color: #93a89a;
  box-shadow: 0 0 0 3px rgba(97, 123, 93, 0.12);
}

.chat-friend-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 280px;
  overflow-y: auto;
  margin-bottom: 8px;
}

.chat-friend-row {
  display: flex;
  align-items: center;
  gap: 9px;
  padding: 7px 8px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: #fffdf8;
}

.chat-friend-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.chat-friend-main b {
  font-size: 13px;
  font-weight: 600;
}

.chat-friend-main small {
  font-size: 11px;
  color: var(--text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.chat-friend-row .chat-btn {
  padding: 4px 10px;
  font-size: 11.5px;
  white-space: nowrap;
}

/* ============================================================
   IM 风格覆盖：窄会话列表 + 宽聊天区 + 气泡对话（浅色）
   放在文件末尾，覆盖上面的旧主题；不改任何功能逻辑。
   ============================================================ */
.chat-page,
.chat-page.chat-detail,
.chat-page:not(.chat-detail) {
  grid-template-columns: 268px minmax(0, 1fr);
  height: calc(100vh - 132px);
  min-height: 560px;
  border: 1px solid #e8ecf3;
  border-radius: 16px;
  background: #fff;
  box-shadow: 0 10px 30px rgba(30, 50, 90, 0.07);
}
.chat-page:not(.chat-detail) .chat-main { display: flex; }
.chat-page:not(.chat-detail) .chat-sidebar,
.chat-page.chat-detail .chat-sidebar {
  width: auto;
  max-width: none;
  margin: 0;
  display: flex;
  border-right: 1px solid #edf0f5;
}
.chat-back { display: none !important; }

/* --- 侧栏 --- */
.chat-sidebar { background: #fff; }
.chat-sidebar-head {
  padding: 14px 14px 10px;
  gap: 8px;
  border-bottom: 0;
}
.chat-brand { font-size: 15px; color: #1f2a44; }
.chat-brand-mark {
  width: 30px; height: 30px;
  border-radius: 9px;
  background: linear-gradient(135deg, #3b7bff, #1f5cbf);
  color: #fff; font-size: 14px;
  box-shadow: 0 4px 10px rgba(31, 92, 191, 0.22);
}
.chat-new-group { gap: 5px; }
.chat-new,
.chat-section-add {
  padding: 5px 9px;
  border: 1px solid #dfe7f5;
  border-radius: 8px;
  background: #f5f8ff;
  color: #3a6fc4;
  font-size: 11px;
}
.chat-new:hover,
.chat-section-add:hover { background: #e8f0ff; }
.chat-sidebar-search { padding: 0 14px 10px; }
.chat-sidebar-search input {
  width: 100%;
  height: 32px;
  box-sizing: border-box;
  padding: 0 11px;
  border: 1px solid #e6ebf3;
  border-radius: 9px;
  background: #f7f9fc;
  font-size: 12px;
  font-family: inherit;
  color: #263042;
  outline: none;
}
.chat-sidebar-search input:focus {
  border-color: #9dbdf0;
  box-shadow: 0 0 0 3px rgba(59, 123, 255, 0.1);
  background: #fff;
}
.chat-session-list { padding: 2px 8px 10px; }
.chat-section { margin-bottom: 6px; }
.chat-section-head {
  padding: 10px 8px 5px;
  font-size: 11px;
  font-weight: 700;
  color: #98a2b5;
  letter-spacing: 0.04em;
}
.chat-section-add {
  padding: 2px 7px;
  border-radius: 6px;
  font-size: 10px;
  background: transparent;
  border-color: transparent;
  color: #8090a8;
}
.chat-session {
  gap: 10px;
  margin: 1px 0;
  padding: 9px 10px;
  border-radius: 10px;
  transition: background 0.12s ease;
}
.chat-session:hover { background: #f4f7fc; }
.chat-session.active {
  background: #eaf1ff;
  box-shadow: inset 3px 0 0 #3b7bff;
}
.chat-session-top b { font-size: 12.5px; color: #263042; }
.chat-session-top em { font-size: 10.5px; color: #9aa4b6; }
.chat-session-last { font-size: 11.5px; color: #8b95a7; }
.chat-sidebar-empty { padding: 16px 10px; font-size: 11px; color: #a0a9b8; }
.chat-badge {
  min-width: 16px; height: 16px; padding: 0 4px;
  border-radius: 9px; background: #e5534b; color: #fff;
  font-size: 10px; display: inline-grid; place-items: center;
}
.chat-bus-note {
  padding: 9px 14px;
  font-size: 10px;
  color: #a3abb9;
  background: #fafbfd;
  border-top: 1px solid #f0f2f6;
}

/* --- 头像：IM 圆形 --- */
.chat-avatar {
  width: 38px; height: 38px;
  border-radius: 50%;
  font-size: 12px;
}
.chat-avatar.bot { background: linear-gradient(135deg, #4f8bf7, #2f5fc4); color: #fff; }
.chat-avatar.group { background: linear-gradient(135deg, #6d86ad, #415a83); color: #fff; }
.chat-avatar.notify { background: linear-gradient(135deg, #e9a642, #c7801c); color: #fff; }
.chat-avatar.me { background: #dce9ff; color: #24509b; }
.chat-mini-avatar { border-radius: 50%; }
.chat-mini-more { border-radius: 9px; }

/* --- 聊天区 --- */
.chat-main {
  background: #f7f9fc;
  background-image: radial-gradient(circle at 92% 4%, rgba(59, 123, 255, 0.05), transparent 30%);
}
.chat-head {
  padding: 12px 20px;
  background: #fff;
  border-bottom: 1px solid #edf0f5;
}
.chat-head-text strong { font-size: 14.5px; color: #1f2a44; }
.chat-head-sub { font-size: 11px; color: #8b95a7; }
.chat-head-btn {
  padding: 5px 11px;
  border: 1px solid #e3e8f1;
  border-radius: 8px;
  background: #fff;
  color: #5a6580;
  font-size: 11px;
}
.chat-head-btn:hover { background: #f4f7fc; color: #2f5fc4; }
.chat-head-btn.primary {
  border-color: #3b7bff;
  background: #3b7bff;
  color: #fff;
}
.chat-head-btn.danger { color: #c0483f; border-color: #f0d4d1; }

.chat-messages { padding: 22px 28px; gap: 16px; }
.chat-welcome-avatar {
  width: 60px; height: 60px;
  border-radius: 50%;
  background: linear-gradient(135deg, #4f8bf7, #2f5fc4);
  color: #fff;
}
.chat-welcome-avatar.group { background: linear-gradient(135deg, #6d86ad, #415a83); }
.chat-welcome h2 { font-size: 19px; color: #1f2a44; }
.chat-welcome p { font-size: 12.5px; color: #8791a5; }
.chat-quick button {
  padding: 7px 13px;
  border: 1px solid #e3e8f1;
  border-radius: 999px;
  background: #fff;
  color: #5a6580;
  font-size: 11.5px;
  box-shadow: 0 1px 3px rgba(30, 50, 90, 0.04);
}
.chat-quick button:hover { background: #eef4ff; border-color: #c9d9f5; color: #2f5fc4; }

/* --- 气泡 --- */
.chat-stack { max-width: min(76%, 720px); }
.chat-sender { font-size: 10.5px; color: #98a2b5; }
.chat-auto-tag {
  background: #e8f0ff; color: #3a6fc4; font-size: 10px;
}
.chat-bubble {
  padding: 10px 14px;
  border-radius: 14px;
  font-size: 13.5px;
  line-height: 1.7;
  box-shadow: 0 2px 8px rgba(30, 50, 90, 0.05);
}
.chat-bubble.assistant {
  background: #fff;
  border: 1px solid #e8ecf3;
  border-top-left-radius: 5px;
  color: #2b3448;
}
.chat-bubble.assistant.notice {
  background: #fff8ea;
  border-color: #f0dfbd;
  border-left: 3px solid #e0a53a;
}
.chat-bubble.user {
  background: #dceaff;
  border: 1px solid #cfe0fb;
  border-top-right-radius: 5px;
  color: #1c3c70;
  box-shadow: none;
}
.chat-bubble.typing span { background: #6f8fc9; }
.chat-plan {
  background: #e8f0ff;
  color: #3a6fc4;
  font-size: 10.5px;
}
.chat-steps {
  border: 1px solid #e6ebf3;
  border-radius: 10px;
  background: #fff;
}
.chat-step { font-size: 11.5px; color: #8791a5; }
.chat-error { background: #fdecea; color: #b8413a; border: 1px solid #f5d5d1; font-size: 11.5px; }

/* --- 确认卡 --- */
.chat-confirm {
  width: min(76%, 620px);
  margin-left: 48px;
  padding: 14px 16px;
  border: 1px solid #e6ebf3;
  border-left: 3px solid #e8a33a;
  border-radius: 12px;
  background: #fff;
  box-shadow: 0 6px 18px rgba(30, 50, 90, 0.08);
}
.chat-confirm-head { font-size: 13px; color: #263042; }
.chat-bot-sender { background: #eaf1ff; color: #3a6fc4; }
.chat-confirm-line { font-size: 12px; color: #5a6580; }
.chat-agent-chip { background: #f0f4fb; color: #5a6580; }

/* --- 输入区 --- */
.chat-composer {
  padding: 14px 20px;
  background: #fff;
  border-top: 1px solid #edf0f5;
}
.chat-composer textarea {
  min-height: 42px;
  padding: 11px 14px;
  border: 1px solid #dfe5ee;
  border-radius: 12px;
  background: #f9fbff;
  font-size: 13.5px;
}
.chat-composer textarea:focus {
  border-color: #9dbdf0;
  box-shadow: 0 0 0 3px rgba(59, 123, 255, 0.1);
}
.chat-send {
  padding: 11px 20px;
  border-radius: 12px;
  background: #3b7bff;
  color: #fff;
  font-size: 13px;
  box-shadow: 0 4px 12px rgba(59, 123, 255, 0.25);
}
.chat-send:disabled { box-shadow: none; }
.chat-mention-menu {
  border-color: #e3e8f1;
  border-radius: 10px;
  background: #fff;
  box-shadow: 0 10px 26px rgba(30, 50, 90, 0.14);
}
.chat-mention-item.active,
.chat-mention-item:hover { background: #eaf1ff; }
.chat-mention-avatar { background: #3b7bff; color: #fff; }
.chat-mention-desc { color: #98a2b5; }

/* --- 按钮 / 弹窗 / 提示 --- */
.chat-btn {
  border-color: #dfe5ee;
  border-radius: 8px;
  background: #fff;
  color: #5a6580;
  font-size: 12px;
}
.chat-btn.primary {
  border-color: #3b7bff;
  background: #3b7bff;
  color: #fff;
}
.chat-modal-mask { background: rgba(24, 34, 58, 0.36); }
.chat-modal {
  border-color: #e8ecf3;
  border-radius: 16px;
  background: #fff;
  box-shadow: 0 24px 60px rgba(24, 34, 58, 0.2);
}
.chat-modal h3 { color: #1f2a44; }
.chat-tabs button.active { color: #2f5fc4; }
.chat-toast {
  border-radius: 10px;
  background: rgba(31, 42, 68, 0.92);
  color: #fff;
}

@media (max-width: 900px) {
  .chat-page,
  .chat-page.chat-detail,
  .chat-page:not(.chat-detail) {
    grid-template-columns: 1fr;
    height: auto;
    min-height: calc(100vh - 160px);
  }
  .chat-page.chat-detail .chat-sidebar { display: none; }
  .chat-page.chat-detail .chat-back { display: inline-flex !important; }
  .chat-sidebar { border-right: 0; border-bottom: 1px solid #edf0f5; max-height: 300px; }
  .chat-messages { padding: 16px; min-height: 50vh; }
  .chat-stack, .chat-confirm { max-width: 88%; }
  .chat-confirm { margin-left: 0; }
}
</style>
