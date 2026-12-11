<script setup>
// 主智能体（agent-service 8100）的全局悬浮入口：
// 让「建课程 / 布置作业 / 发布章节测验」这类走工具链的操作，在任意 VTR 页面都能唤起，
// 而不只是进 /agent 页。SSE 解析与卡片渲染逻辑对齐 AgentView.vue（确认卡可在悬浮窗里直接点），
// 不复用 aiApi 那套课程 AI 助教的接口，两者是两条独立链路。
import { computed, h, nextTick, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { Close, FullScreen, Minus, Right } from '@element-plus/icons-vue'
import { useAuthStore } from '@/stores/auth'
import { getToken } from '@/utils/auth'
import AgentMessageText from '@/components/AgentMessageText.vue'

const authStore = useAuthStore()
const isStudent = computed(() => authStore.isStudent)

const expanded = ref(false)
const fullScreen = ref(false)
const sending = ref(false)
const messages = ref([])
const draft = ref('')
const agentSidebarOpen = ref(false)
const listRef = ref(null)
const workspaceListRef = ref(null)
const inputRef = ref(null)
const workspaceInputRef = ref(null)
let activeController = null
let previousBodyOverflow = ''

// 主智能体这边独立的会话 ID（区别于课程 AI 助手的 conversationId），
// 同一悬浮窗内的多轮问答都挂在这一个 sessionId 下，点「新建对话」才换新。
const sessionId = ref(`dock-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`)

const TEACHER_QUICK = [
  '现在有哪些课程',
  '在《数据结构》发布章节测验《X》',
  '帮我建一门《数据结构》',
  '我布置了哪些作业'
]
const STUDENT_QUICK = [
  '总结我最近的错题',
  '我有哪些作业',
  '根据我的错题给我做一个复习计划'
]
const quickPrompts = computed(() => (isStudent.value ? STUDENT_QUICK : TEACHER_QUICK))

function pushMessage(role, text = '') {
  const item = reactive({ role, text, cards: [], done: false, runId: '' })
  messages.value.push(item)
  scrollToBottom()
  return item
}

function scrollToBottom() {
  nextTick(() => {
    for (const element of [listRef.value, workspaceListRef.value]) {
      if (element) element.scrollTop = element.scrollHeight
    }
  })
}

async function stream(url, payload) {
  const target = pushMessage('assistant')
  sending.value = true
  const controller = new AbortController()
  activeController = controller
  try {
    const response = await fetch(url, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${getToken()}`
      },
      body: JSON.stringify(payload),
      signal: controller.signal
    })
    if (!response.ok || !response.body) {
      target.cards.push({ type: 'error', text: `请求失败（${response.status}）。请确认 agent-service 已启动在本机 8100 端口。` })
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
    if (error?.name === 'AbortError') {
      target.cards.push({ type: 'note', text: '已停止本次回答。' })
    } else {
      target.cards.push({ type: 'error', text: error?.message || '网络错误' })
    }
  } finally {
    if (activeController === controller) activeController = null
    sending.value = false
    target.done = true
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
  } catch {
    data = {}
  }

  if (event === 'meta') {
    target.runId = data.runId || ''
  } else if (event === 'plan') {
    target.cards.push({ type: 'plan', steps: data.steps || [], risk: data.risk, riskLabel: data.riskLabel })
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
              : data.tool === 'quiz.list'
                ? '章节测验'
                : '课程名'
      const requested = data.requested ? `${data.requested} → ` : ''
      target.cards.push({ type: 'note', text: `${label}按相近匹配：${requested}《${data.matched}》` })
    }
  } else if (event === 'tool_start') {
    target.cards.push({ type: 'tool', name: data.tool, args: data.args, state: 'running' })
  } else if (event === 'tool_result') {
    const card = [...target.cards].reverse().find((item) => item.type === 'tool' && item.name === data.tool && item.state === 'running')
    if (card) {
      card.state = data.ok ? 'ok' : 'failed'
      card.message = data.message
    }
    if (data.ok && data.data && typeof data.data === 'object') {
      const d = data.data
      if (d.id && (d.content || d.title)) {
        target.cards.push({
          type: 'artifact',
          id: d.id,
          title: d.title || 'AI 产物',
          status: d.status || '',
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
      error: '',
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
  } else if (event === 'note') {
    target.cards.push({ type: 'note', text: data.message || '' })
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
    card.error = '请输入要操作的对象名称，再确认'
    return
  }
  card.error = ''
  card.busy = true
  pushMessage('user', approved ? '确认执行' : '取消')
  const payload = { sessionId: sessionId.value, confirmId: card.confirmId, approved }
  if (approved && card.stage === 'SECOND') {
    payload.stage = 'SECOND'
    payload.confirmName = (card.confirmName || '').trim()
  }
  await stream('/agent-api/api/agent/confirm/stream', payload)
  card.decided = approved ? 'approved' : 'rejected'
  card.busy = false
}

async function sendMessage() {
  const text = draft.value.trim()
  if (!text || sending.value) return
  if (!authStore.isLoggedIn) {
    pushMessage('assistant', '请先登录，再使用主智能体。').done = true
    return
  }
  pushMessage('user', text)
  draft.value = ''
  await stream('/agent-api/api/agent/run/stream', { sessionId: sessionId.value, message: text })
}

function stopGenerating() {
  if (!activeController) return
  activeController.abort()
}

function toggleAssistant() {
  if (expanded.value && sending.value) return
  expanded.value = !expanded.value
  if (expanded.value) {
    if (!messages.value.length) {
      pushMessage('assistant', isStudent.value
        ? '你好，我是主智能体。可以帮你总结错题、做学习规划，或从课程题库给自己出一套自测题。'
        : '你好，我是主智能体。可以直接让我建课程、布置作业、发章节测验，写操作会先出确认卡。')
    }
    nextTick(() => inputRef.value?.focus())
  }
}

function openFullScreen() {
  if (!messages.value.length) {
    pushMessage('assistant', isStudent.value
      ? '你好，我是主智能体。可以帮你总结错题、做学习规划，或从课程题库给自己出一套自测题。'
      : '你好，我是主智能体。可以直接让我建课程、布置作业、发章节测验，写操作会先出确认卡。')
  }
  fullScreen.value = true
  expanded.value = false
  nextTick(() => workspaceInputRef.value?.focus())
}

function closeFullScreen() {
  fullScreen.value = false
  agentSidebarOpen.value = false
  expanded.value = true
  nextTick(() => inputRef.value?.focus())
}

function clearConversation() {
  if (sending.value) return
  sessionId.value = `dock-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`
  messages.value = []
  nextTick(() => inputRef.value?.focus())
}

function handleInputKeydown(event) {
  if (event.key === 'Enter' && !event.shiftKey) {
    event.preventDefault()
    sendMessage()
  }
}

function prettyArgs(args) {
  if (!args) return ''
  return Object.entries(args)
    .filter(([, value]) => value !== null && value !== '')
    .map(([key, value]) => `${key}: ${value}`)
    .join(' · ')
}

function statusLabel(status) {
  const map = { PENDING_REVIEW: '待审核', APPROVED: '已通过', USED: '已使用', REJECTED: '已打回' }
  return status ? (map[status] || status) : ''
}

function goAgentPage() {
  window.location.assign('/agent')
}

// 卡片渲染统一用 h() 函数，供悬浮窗 / 全屏工作台共用同一段逻辑，不重复写模板。
// 返回的 VNode 数组直接作为子节点交给父级 <template> 渲染，Vue 会按数组里每个元素的 key 做补丁。
// Vue 3 的 <component :is> 只接受组件定义，不接受 VNode 数组；
// 这里用一个函数式组件把 cardNodes() 返回的 VNode 数组渲染出来。
const AgentCards = (props) => cardNodes(props.cards)
AgentCards.props = { cards: { type: Array, default: () => [] } }

function cardNodes(cards) {
  if (!cards?.length) return []
  return cards.map((card, index) => {
    switch (card.type) {
      case 'plan':
        return h('div', { class: 'agent-dock-card plan', key: index }, [
          h('div', { class: 'agent-dock-card-head' }, [
            h('b', '执行计划'),
            card.risk ? h('span', { class: `agent-dock-risk ${card.risk?.toLowerCase()}` }, `${card.riskLabel || ''} · ${card.risk}`) : null
          ]),
          h('ol', card.steps.map((step, i) => h('li', { key: i }, [
            step.agentName ? h('span', { class: 'agent-dock-step-agent' }, step.agentName) : null,
            step.title,
            step.risk !== 'R0' ? h('em', '需要确认') : null
          ])))
        ])
      case 'tool':
        return h('div', { class: 'agent-dock-card tool', key: index }, [
          h('div', { class: 'agent-dock-card-head' }, [
            h('b', card.name),
            h('span', { class: `agent-dock-state ${card.state}` }, card.state === 'running' ? '执行中' : card.state === 'ok' ? '完成' : '失败')
          ]),
          card.args ? h('p', { class: 'agent-dock-muted' }, prettyArgs(card.args)) : null,
          card.message ? h('p', { class: 'agent-dock-muted' }, card.message) : null,
          card.verified ? h('p', { class: 'agent-dock-ok-text' }, '已回读校验：数据确实写进去了') : null
        ])
      case 'confirm': {
        const children = [
          h('div', { class: 'agent-dock-card-head' }, [
            h('b', `需要你确认${card.count > 1 ? `（共 ${card.count} 步）` : ''}`),
            card.risk ? h('span', { class: `agent-dock-risk ${card.risk?.toLowerCase()}` }, `${card.riskLabel || ''} · ${card.risk}`) : null
          ])
        ]
        if (card.count > 1) {
          card.actions.forEach((act, i) => {
            children.push(h('p', { class: 'agent-dock-muted', key: `a${i}` }, `${i + 1}. ${act.agentName ? `[${act.agentName}] ` : ''}${act.title || act.tool}：${prettyArgs(act.args)}`))
            if (act.impact) children.push(h('p', { class: 'agent-dock-impact', key: `ai${i}` }, `${i + 1}. ${act.impact}`))
          })
        } else {
          children.push(h('p', { class: 'agent-dock-muted' }, `${card.action?.agentName ? `[${card.action.agentName}] ` : ''}${prettyArgs(card.action?.args)}`))
          if (card.action?.impact) children.push(h('p', { class: 'agent-dock-impact' }, card.action.impact))
        }
        if (card.stage === 'SECOND' && card.message) {
          children.push(h('p', { class: 'agent-dock-muted' }, card.message))
        }
        if (!card.decided && card.stage === 'SECOND') {
          children.push(h('input', {
            class: 'agent-dock-name-input',
            value: card.confirmName || '',
            placeholder: '请输入要操作的对象名称，再点确认',
            onInput: (event) => {
              card.confirmName = event.target.value
              card.error = ''
            }
          }))
        }
        if (card.error) children.push(h('p', { class: 'agent-dock-error-text' }, card.error))
        children.push(card.decided
          ? h('div', { class: 'agent-dock-decided' }, card.decided === 'approved' ? '已确认执行' : '已取消')
          : h('div', { class: 'agent-dock-confirm-actions' }, [
            h('button', {
              type: 'button',
              class: 'agent-dock-confirm-btn primary',
              disabled: card.busy,
              onClick: () => decide(card, true)
            }, card.busy ? '执行中…' : '确认执行'),
            h('button', {
              type: 'button',
              class: 'agent-dock-confirm-btn',
              disabled: card.busy,
              onClick: () => decide(card, false)
            }, '取消')
          ]))
        return h('div', { class: 'agent-dock-card confirm', key: index }, children)
      }
      case 'dag':
        return h('div', { class: 'agent-dock-card dag', key: index }, [
          h('div', { class: 'agent-dock-card-head' }, [
            h('b', `任务图 · ${card.nodes.length} 个节点`),
            h('span', { class: `agent-dock-state ${card.running ? 'running' : card.ok ? 'ok' : 'failed'}` },
              card.running ? `调度中 · 并发上限 ${card.maxParallel}` : card.ok ? `${card.elapsed} ms · ${card.doneCount} 个完成` : `被阻断 · ${card.blockedCount} 个节点没跑`)
          ]),
          h('div', { class: 'agent-dock-dag-nodes' }, card.nodes.map((node) =>
            h('div', { class: `agent-dock-dag-node ${node.state}`, key: node.id }, [
              h('div', { class: 'agent-dock-dag-node-head' }, [h('b', node.id), h('span', node.tool)]),
              node.goal ? h('p', { class: 'agent-dock-dag-node-goal' }, node.goal) : null,
              node.summary ? h('p', { class: 'agent-dock-dag-node-goal' }, node.summary) : null,
              h('span', { class: 'agent-dock-dag-node-state' },
                node.state === 'waiting' ? '等待' : node.state === 'running' ? '运行中' : node.state === 'done' ? `${node.ms} ms` : '阻断')
            ])
          ))
        ])
      case 'artifact':
        return h('div', { class: 'agent-dock-card artifact', key: index }, [
          h('div', { class: 'agent-dock-card-head' }, [
            h('b', `产物 · ${card.title}`),
            card.status ? h('span', { class: 'agent-dock-risk' }, statusLabel(card.status)) : null
          ]),
          card.content ? h('p', { class: 'agent-dock-preview' }, card.content.slice(0, 200) + (card.content.length > 200 ? '……' : '')) : null
        ])
      case 'dispatch':
        return h('div', { class: 'agent-dock-card dispatch', key: index }, [
          h('div', { class: 'agent-dock-card-head' }, [
            h('b', `主 Agent 拆成 ${card.briefs.length} 个子任务`),
            h('span', { class: 'agent-dock-state' }, card.mode === 'dag' ? '按依赖图派发' : card.merged ? '合并为一次确认' : '分别确认')
          ]),
          card.briefs.map((brief, i) => h('p', { class: 'agent-dock-muted', key: i }, `· ${brief.tool || brief.goal} → ${brief.agent || 'course-builder'}`))
        ])
      case 'compensation':
        return h('div', { class: 'agent-dock-card compensation', key: index }, [
          h('div', { class: 'agent-dock-card-head' }, [
            h('b', `失败回滚${card.state === 'running' ? '中' : ''}`),
            h('span', { class: 'agent-dock-muted' }, `第 ${card.failedStep} 步失败 · 逆序撤销已写入的步骤`)
          ]),
          card.items.length
            ? h('ul', { class: 'agent-dock-comp-list' }, card.items.map((item, i) =>
              h('li', { key: i }, [
                h('span', { class: 'agent-dock-comp-label' }, item.label),
                item.ok
                  ? h('span', { class: 'agent-dock-comp-ok' }, '已撤销')
                  : item.manual
                    ? h('span', { class: 'agent-dock-comp-manual' }, `需手动处理：${item.reason}`)
                    : h('span', { class: 'agent-dock-comp-failed' }, `回滚失败：${item.message}`)
              ])
            ))
            : h('p', { class: 'agent-dock-muted' }, '正在按逆序撤销…')
        ])
      case 'warn':
        return h('div', { class: 'agent-dock-card warn', key: index }, card.text)
      case 'note':
        return h('div', { class: 'agent-dock-card note', key: index }, card.text)
      case 'error':
        return h('div', { class: 'agent-dock-card error', key: index }, card.text)
      default:
        return null
    }
  })
}

watch(fullScreen, (value) => {
  if (value) {
    previousBodyOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    scrollToBottom()
  } else {
    document.body.style.overflow = previousBodyOverflow
  }
})

onBeforeUnmount(() => {
  activeController?.abort()
  document.body.style.overflow = previousBodyOverflow
})
</script>

<template>
  <div class="agent-dock">
    <transition name="agent-dock-panel">
      <section v-if="expanded" class="agent-dock-panel" aria-label="主智能体对话窗口">
        <header class="agent-dock-header">
          <div class="agent-dock-identity">
            <div class="agent-dock-avatar">AI</div>
            <div>
              <strong>主智能体</strong>
              <span><i />在线 · 写操作先出确认卡</span>
            </div>
          </div>
          <div class="agent-dock-header-actions">
            <button type="button" title="进入全屏工作台" aria-label="进入全屏工作台" @click="openFullScreen"><FullScreen /></button>
            <button type="button" title="新建对话" aria-label="新建对话" :disabled="sending" @click="clearConversation"><Minus /></button>
            <button type="button" title="收起窗口" aria-label="收起窗口" :disabled="sending" @click="toggleAssistant"><Close /></button>
          </div>
        </header>

        <div ref="listRef" class="agent-dock-list" aria-live="polite">
          <div
            v-for="(message, index) in messages"
            :key="index"
            class="agent-dock-row"
            :class="message.role"
          >
            <div class="agent-dock-bubble">
              <p v-if="message.text" class="agent-dock-text"><AgentMessageText :content="message.text" /></p>
              <AgentCards :cards="message.cards" />
            </div>
          </div>
          <div v-if="!messages.some((message) => message.role === 'user')" class="agent-dock-quick">
            <button v-for="prompt in quickPrompts" :key="prompt" type="button" @click="draft = prompt">{{ prompt }}</button>
          </div>
        </div>

        <footer class="agent-dock-composer">
          <el-input
            ref="inputRef"
            v-model="draft"
            type="textarea"
            :rows="2"
            resize="none"
            placeholder="说一句话就行，例如：在《数据结构》发布章节测验《X》"
            :disabled="sending"
            @keydown="handleInputKeydown"
          />
          <div class="agent-dock-composer-bottom">
            <el-button v-if="sending" type="danger" size="small" @click="stopGenerating">停止</el-button>
            <el-button v-else type="primary" size="small" :disabled="!draft.trim()" @click="sendMessage">发送</el-button>
            <button type="button" class="agent-dock-goto" title="进入 /agent 完整页面" @click="goAgentPage">
              完整页面<Right />
            </button>
          </div>
        </footer>
      </section>
    </transition>

    <button
      type="button"
      class="agent-dock-trigger"
      :aria-label="expanded ? '收起主智能体' : '打开主智能体'"
      :disabled="sending"
      @click="toggleAssistant"
    >
      <template v-if="!expanded">
        <span class="agent-dock-trigger-icon">AI</span>
        <span class="agent-dock-trigger-label">主智能体</span>
      </template>
      <template v-else>
        <Close class="agent-dock-trigger-close" />
      </template>
    </button>

    <Teleport to="body">
      <transition name="agent-dock-fade">
        <div v-if="fullScreen" class="agent-dock-workspace" aria-label="主智能体全屏工作台">
          <aside class="agent-dock-workspace-sidebar" :class="{ open: agentSidebarOpen }">
            <div class="agent-dock-brand">
              <span class="agent-dock-brand-icon">AI</span>
              <div>
                <strong>主智能体工作台</strong>
                <small>agent-service · 8100</small>
              </div>
            </div>
            <button class="agent-dock-new" type="button" :disabled="sending" @click="clearConversation">
              <Minus />
              <span>新对话</span>
            </button>
            <div class="agent-dock-sidebar-footer">
              <span class="agent-dock-user-avatar">{{ (authStore.user?.nickname || authStore.user?.username || 'U').slice(0, 1).toUpperCase() }}</span>
              <span>
                <strong>{{ authStore.user?.nickname || authStore.user?.username || '当前用户' }}</strong>
                <small>主智能体会话</small>
              </span>
            </div>
          </aside>

          <button v-if="agentSidebarOpen" class="agent-dock-workspace-mask" type="button" aria-label="关闭侧栏" @click="agentSidebarOpen = false" />

          <main class="agent-dock-workspace-main">
            <header class="agent-dock-workspace-header">
              <button class="agent-dock-mobile-menu" type="button" aria-label="打开侧栏" @click="agentSidebarOpen = true">
                <span /><span /><span />
              </button>
              <div class="agent-dock-workspace-title">
                <span class="agent-dock-online" />
                <div>
                  <strong>主智能体</strong>
                  <small>agent-service · 8100</small>
                </div>
              </div>
              <button class="agent-dock-return" type="button" :disabled="sending" @click="closeFullScreen">
                <Right style="transform: rotate(180deg)" />
                <span>返回悬浮窗</span>
              </button>
            </header>

            <section ref="workspaceListRef" class="agent-dock-workspace-conversation" aria-live="polite">
              <div v-for="(message, index) in messages" :key="`ws-${index}`" class="agent-dock-row" :class="message.role">
                <div class="agent-dock-bubble">
                  <p v-if="message.text" class="agent-dock-text"><AgentMessageText :content="message.text" /></p>
                  <AgentCards :cards="message.cards" />
                </div>
              </div>
            </section>

            <footer class="agent-dock-workspace-composer">
              <el-input
                ref="workspaceInputRef"
                v-model="draft"
                type="textarea"
                :rows="2"
                resize="none"
                placeholder="说一句话就行，例如：帮我建一门《数据结构》"
                :disabled="sending"
                @keydown="handleInputKeydown"
              />
              <div class="agent-dock-workspace-composer-actions">
                <el-button v-if="sending" type="danger" size="small" @click="stopGenerating">停止</el-button>
                <el-button v-else type="primary" size="small" :disabled="!draft.trim()" @click="sendMessage">发送</el-button>
              </div>
            </footer>
          </main>
        </div>
      </transition>
    </Teleport>
  </div>
</template>

<style scoped>
.agent-dock {
  position: fixed;
  left: 24px;
  bottom: 24px;
  z-index: 1201;
  font-family: inherit;
}

.agent-dock-trigger {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 14px;
  border: 1px solid rgba(31, 92, 191, 0.28);
  border-radius: 999px;
  background: #fff;
  color: #1f5cbf;
  box-shadow: 0 8px 22px rgba(31, 92, 191, 0.16);
  cursor: pointer;
  font: inherit;
  font-size: 13px;
  font-weight: 600;
  transition: transform .18s ease;
}

.agent-dock-trigger:hover:not(:disabled) {
  transform: translateY(-2px);
}

.agent-dock-trigger:disabled {
  cursor: not-allowed;
  opacity: .55;
}

.agent-dock-trigger-icon {
  display: grid;
  width: 24px;
  height: 24px;
  place-items: center;
  border-radius: 50%;
  background: linear-gradient(135deg, #1f5cbf, #6f4bd8);
  color: #fff;
  font-size: 11px;
  font-weight: 800;
}

.agent-dock-trigger-label { white-space: nowrap; }

.agent-dock-trigger-close {
  width: 18px;
  height: 18px;
  color: #1f5cbf;
}

.agent-dock-panel {
  display: flex;
  flex-direction: column;
  width: min(390px, calc(100vw - 48px));
  height: min(560px, calc(100vh - 112px));
  margin-bottom: 14px;
  overflow: hidden;
  border: 1px solid rgba(140, 165, 228, 0.28);
  border-radius: 20px;
  background: #fbfcff;
  box-shadow: 0 24px 55px rgba(31, 43, 69, 0.18);
}

.agent-dock-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 14px 16px;
  background: #f6f8fd;
  border-bottom: 1px solid rgba(140, 165, 228, 0.16);
}

.agent-dock-identity { display: flex; align-items: center; gap: 10px; }

.agent-dock-avatar {
  display: grid;
  width: 36px;
  height: 36px;
  place-items: center;
  border-radius: 11px;
  background: linear-gradient(135deg, #1f5cbf, #6f4bd8);
  color: #fff;
  font-size: 12px;
  font-weight: 800;
}

.agent-dock-identity strong, .agent-dock-identity span { display: block; }
.agent-dock-identity strong { color: #1f2a44; font-size: 14px; }
.agent-dock-identity span { margin-top: 3px; color: #6b7590; font-size: 11px; }
.agent-dock-identity i {
  display: inline-block;
  width: 6px;
  height: 6px;
  margin-right: 4px;
  border-radius: 50%;
  background: #23b681;
}

.agent-dock-header-actions { display: flex; gap: 3px; }
.agent-dock-header-actions button {
  display: grid;
  width: 28px;
  height: 28px;
  place-items: center;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: #8796b3;
  cursor: pointer;
}
.agent-dock-header-actions button:hover:not(:disabled) { background: #e9eefb; color: #1f5cbf; }
.agent-dock-header-actions button:disabled { cursor: not-allowed; opacity: .45; }
.agent-dock-header-actions svg { width: 16px; height: 16px; }

.agent-dock-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 14px;
}

.agent-dock-row { display: flex; }
.agent-dock-row.user { justify-content: flex-end; }

.agent-dock-bubble {
  max-width: 92%;
  border-radius: 14px;
  padding: 10px 12px;
  font-size: 13px;
  line-height: 1.6;
}

.agent-dock-row.user .agent-dock-bubble {
  background: #1f5cbf;
  color: #fff;
  border-radius: 14px 14px 4px 14px;
}

.agent-dock-row.assistant .agent-dock-bubble {
  background: #fff;
  border: 1px solid rgba(140, 165, 228, 0.18);
  border-radius: 14px 14px 14px 4px;
}

.agent-dock-text {
  margin: 0;
  white-space: pre-wrap;
  word-break: break-word;
}

.agent-dock-quick {
  display: flex;
  flex-wrap: wrap;
  gap: 7px;
  padding: 0 2px;
}

.agent-dock-quick button {
  padding: 5px 10px;
  border: 1px solid rgba(140, 165, 228, 0.28);
  border-radius: 999px;
  background: #f6f8fd;
  color: #4b5568;
  cursor: pointer;
  font: inherit;
  font-size: 11px;
}

.agent-dock-quick button:hover { border-color: #1f5cbf; color: #1f5cbf; }

.agent-dock-composer {
  padding: 10px 14px 12px;
  border-top: 1px solid rgba(140, 165, 228, 0.16);
  background: #fff;
}

.agent-dock-composer :deep(.el-textarea__inner) {
  padding: 9px 10px;
  border-color: rgba(140, 165, 228, 0.3);
  border-radius: 11px;
  box-shadow: none;
  font-size: 13px;
}

.agent-dock-composer :deep(.el-textarea__inner:focus) {
  border-color: #1f5cbf;
  box-shadow: 0 0 0 3px rgba(31, 92, 191, 0.12);
}

.agent-dock-composer-bottom {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 8px;
}

.agent-dock-goto {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 0;
  border: 0;
  background: transparent;
  color: #6b7590;
  cursor: pointer;
  font: inherit;
  font-size: 11px;
}

.agent-dock-goto:hover { color: #1f5cbf; }
.agent-dock-goto svg { width: 13px; height: 13px; }

.agent-dock-panel-enter-active,
.agent-dock-panel-leave-active {
  transform-origin: bottom left;
  transition: opacity .2s ease, transform .2s ease;
}

.agent-dock-panel-enter-from,
.agent-dock-panel-leave-to {
  transform: translateY(12px);
  opacity: 0;
}

.agent-dock-workspace {
  position: fixed;
  inset: 0;
  z-index: 3001;
  display: flex;
  overflow: hidden;
  background: #f7f9fd;
}

.agent-dock-workspace-sidebar {
  position: relative;
  z-index: 2;
  display: flex;
  width: 280px;
  flex: 0 0 280px;
  flex-direction: column;
  min-height: 0;
  border-right: 1px solid #e5e9f2;
  background: #fff;
}

.agent-dock-brand {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 20px 18px 14px;
}

.agent-dock-brand-icon {
  display: grid;
  width: 40px;
  height: 40px;
  flex: 0 0 auto;
  place-items: center;
  border-radius: 13px;
  background: linear-gradient(135deg, #1f5cbf, #6f4bd8);
  color: #fff;
  font-size: 14px;
  font-weight: 800;
}

.agent-dock-brand strong, .agent-dock-brand small { display: block; }
.agent-dock-brand strong { color: #1f2a44; font-size: 14px; }
.agent-dock-brand small { margin-top: 2px; color: #93a0b6; font-size: 10px; }

.agent-dock-new {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  margin: 4px 16px 14px;
  padding: 10px 14px;
  border: 0;
  border-radius: 12px;
  background: linear-gradient(135deg, #1f5cbf, #6f4bd8);
  color: #fff;
  cursor: pointer;
  font: inherit;
  font-size: 13px;
  font-weight: 700;
}

.agent-dock-new:disabled { cursor: not-allowed; opacity: .55; }
.agent-dock-new svg { width: 16px; height: 16px; }

.agent-dock-sidebar-footer {
  margin-top: auto;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 14px 16px;
  border-top: 1px solid #e8ebf2;
}

.agent-dock-user-avatar {
  display: grid;
  width: 34px;
  height: 34px;
  flex: 0 0 34px;
  place-items: center;
  border-radius: 50%;
  background: #e9f1ff;
  color: #5571bb;
  font-size: 13px;
  font-weight: 800;
}

.agent-dock-sidebar-footer > span:last-child { min-width: 0; }
.agent-dock-sidebar-footer strong,
.agent-dock-sidebar-footer small { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.agent-dock-sidebar-footer strong { color: #3c4f70; font-size: 12px; }
.agent-dock-sidebar-footer small { margin-top: 2px; color: #96a2b7; font-size: 9px; }

.agent-dock-workspace-main {
  display: flex;
  min-width: 0;
  flex: 1;
  flex-direction: column;
  background: #fbfcfe;
}

.agent-dock-workspace-header {
  position: relative;
  z-index: 1;
  display: flex;
  height: 64px;
  flex: 0 0 64px;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 0 22px;
  border-bottom: 1px solid #e6eaf1;
  background: rgba(255, 255, 255, 0.9);
}

.agent-dock-workspace-title { display: flex; align-items: center; gap: 10px; min-width: 0; }
.agent-dock-workspace-title strong, .agent-dock-workspace-title small { display: block; }
.agent-dock-workspace-title strong { color: #1f2a44; font-size: 14px; }
.agent-dock-workspace-title small { margin-top: 2px; color: #8997ac; font-size: 10px; }
.agent-dock-online { width: 8px; height: 8px; border-radius: 50%; background: #26bd83; box-shadow: 0 0 0 3px #e9faf3; }

.agent-dock-return {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  padding: 8px 11px;
  border: 1px solid #dfe5f0;
  border-radius: 9px;
  background: #fff;
  color: #607395;
  cursor: pointer;
  font: inherit;
  font-size: 11px;
}

.agent-dock-return:hover:not(:disabled) { border-color: #aabbea; background: #f5f7ff; color: #4c64b4; }
.agent-dock-return:disabled { cursor: not-allowed; opacity: .5; }
.agent-dock-return svg { width: 15px; height: 15px; }

.agent-dock-mobile-menu { display: none; width: 36px; height: 36px; flex-direction: column; gap: 3px; padding: 0; border: 0; background: transparent; cursor: pointer; color: #607395; }
.agent-dock-mobile-menu span { width: 15px; height: 1.5px; border-radius: 2px; background: currentColor; }

.agent-dock-workspace-mask { display: none; }

.agent-dock-workspace-conversation {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 18px 22px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.agent-dock-workspace-conversation .agent-dock-bubble {
  max-width: 100%;
  font-size: 14px;
  padding: 12px 14px;
}

.agent-dock-workspace-composer {
  position: sticky;
  bottom: 0;
  padding: 12px 22px;
  background: linear-gradient(180deg, rgba(251, 252, 254, 0), #fbfcfe 30%);
}

.agent-dock-workspace-composer :deep(.el-textarea__inner) {
  padding: 9px 10px;
  border-color: rgba(140, 165, 228, 0.3);
  border-radius: 11px;
  box-shadow: none;
  font-size: 14px;
}

.agent-dock-workspace-composer-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 8px;
}

.agent-dock-fade-enter-active,
.agent-dock-fade-leave-active { transition: opacity .2s ease; }
.agent-dock-fade-enter-from,
.agent-dock-fade-leave-to { opacity: 0; }

@media (max-width: 860px) {
  .agent-dock-workspace-sidebar {
    position: absolute;
    inset: 0 auto 0 0;
    width: min(280px, calc(100vw - 54px));
    transform: translateX(-102%);
    transition: transform .2s ease;
  }

  .agent-dock-workspace-sidebar.open { transform: translateX(0); }
  .agent-dock-mobile-menu { display: inline-flex; }
  .agent-dock-workspace-mask {
    position: absolute;
    inset: 0;
    z-index: 1;
    display: block;
    border: 0;
    background: rgba(24, 37, 66, 0.32);
  }
}

.agent-dock-card {
  border-radius: 12px;
  border: 1px solid rgba(140, 165, 228, 0.2);
  padding: 9px 11px;
  background: #fbfcff;
  font-size: 12.5px;
  margin-top: 8px;
}

.agent-dock-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.agent-dock-card-head b { font-size: 12.5px; color: #1f2a44; }

.agent-dock-risk {
  font-size: 10.5px;
  border-radius: 999px;
  padding: 2px 8px;
  background: #eef2fb;
  color: #6b7590;
}
.agent-dock-risk.r2 { background: #fff4e5; color: #b45309; }
.agent-dock-risk.r3 { background: #fdecec; color: #b91c1c; }

.agent-dock-card ol {
  margin: 6px 0 0;
  padding-left: 16px;
  color: #3f4a63;
}

.agent-dock-card ol li { margin: 2px 0; font-size: 12px; }

.agent-dock-card ol em {
  font-style: normal;
  margin-left: 6px;
  font-size: 10.5px;
  color: #b45309;
}

.agent-dock-step-agent {
  display: inline-block;
  margin-right: 5px;
  padding: 0 6px;
  border-radius: 6px;
  font-size: 10px;
  color: #2f6fed;
  background: #eaf1ff;
  font-style: normal;
}

.agent-dock-state {
  font-size: 10.5px;
  border-radius: 999px;
  padding: 2px 8px;
  background: #eef2fb;
  color: #6b7590;
}
.agent-dock-state.ok { background: #e7f7f3; color: #0f766e; }
.agent-dock-state.failed { background: #fdecec; color: #b91c1c; }
.agent-dock-state.running { background: #eaf1ff; color: #1f5cbf; }

.agent-dock-muted {
  margin: 5px 0 0;
  font-size: 11.5px;
  color: #6b7590;
  word-break: break-all;
}

.agent-dock-ok-text {
  margin: 5px 0 0;
  font-size: 11px;
  color: #0f766e;
}

.agent-dock-card.confirm {
  border-color: #f0c987;
  background: #fffaf1;
}

.agent-dock-confirm-actions {
  margin-top: 8px;
  display: flex;
  gap: 8px;
}

.agent-dock-confirm-btn {
  padding: 5px 14px;
  border-radius: 999px;
  border: 1px solid rgba(140, 165, 228, 0.3);
  background: #fff;
  color: #3f4a63;
  cursor: pointer;
  font: inherit;
  font-size: 11.5px;
}

.agent-dock-confirm-btn.primary {
  border-color: #1f5cbf;
  background: #1f5cbf;
  color: #fff;
}

.agent-dock-confirm-btn.primary:hover:not(:disabled) { background: #1a4ea3; }
.agent-dock-confirm-btn:hover:not(:disabled) { border-color: #9bb8e8; color: #1f5cbf; }
.agent-dock-confirm-btn:disabled { cursor: not-allowed; opacity: .55; }

.agent-dock-decided {
  margin-top: 6px;
  font-size: 11.5px;
  color: #6b7590;
}

.agent-dock-impact {
  margin: 4px 0 0;
  font-size: 11.5px;
  color: #b45309;
}

.agent-dock-name-input {
  margin-top: 8px;
  width: 100%;
  box-sizing: border-box;
  padding: 6px 10px;
  border-radius: 8px;
  border: 1px solid rgba(140, 165, 228, 0.4);
  font-size: 12.5px;
  outline: none;
}

.agent-dock-name-input:focus {
  border-color: #6f8fd8;
}

.agent-dock-error-text {
  margin: 6px 0 0;
  font-size: 11.5px;
  color: #c0392b;
}

.agent-dock-card.dag,
.agent-dock-card.dispatch {
  border-color: #cdd9f2;
  background: #f7f9ff;
}

.agent-dock-dag-nodes {
  margin-top: 8px;
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(130px, 1fr));
  gap: 7px;
}

.agent-dock-dag-node {
  position: relative;
  border: 1px solid #dbe3f4;
  border-radius: 10px;
  padding: 7px 9px 20px;
  background: #fff;
  opacity: 0.55;
  transition: opacity 0.2s, border-color 0.2s, background 0.2s;
}

.agent-dock-dag-node-head {
  display: flex;
  align-items: baseline;
  gap: 6px;
}

.agent-dock-dag-node-head b {
  font-size: 10px;
  letter-spacing: 0.4px;
  color: #8d99b3;
  font-family: ui-monospace, Menlo, monospace;
}

.agent-dock-dag-node-head span {
  font-size: 11px;
  color: #3f4a63;
}

.agent-dock-dag-node-goal {
  margin: 3px 0 0;
  font-size: 11px;
  color: #55607a;
}

.agent-dock-dag-node-state {
  position: absolute;
  right: 8px;
  bottom: 5px;
  font-size: 9.5px;
  color: #a9b3c9;
}

.agent-dock-dag-node.running {
  opacity: 1;
  border-color: #9dc0f7;
  background: #f0f6ff;
}

.agent-dock-dag-node.running .agent-dock-dag-node-state {
  color: #1f5cbf;
}

.agent-dock-dag-node.done {
  opacity: 1;
  border-color: #a9dfbe;
  background: #f3fcf6;
}

.agent-dock-dag-node.done .agent-dock-dag-node-state {
  color: #157347;
}

.agent-dock-dag-node.blocked {
  opacity: 1;
  border-color: #f2c9c9;
  background: #fdf2f2;
  border-style: dashed;
}

.agent-dock-dag-node.blocked .agent-dock-dag-node-state {
  color: #b91c1c;
}

.agent-dock-card.artifact {
  background: #f7f9fc;
  border: 1px solid #dbe7f6;
}

.agent-dock-preview {
  margin: 6px 0 0;
  max-height: 100px;
  overflow: hidden;
  white-space: pre-wrap;
  font-size: 11px;
  color: #55607a;
}

.agent-dock-card.compensation {
  background: #fdf6f0;
  border-color: #f0c9a8;
  color: #7c3f10;
}
.agent-dock-comp-list {
  margin: 6px 0 0;
  padding-left: 16px;
}
.agent-dock-comp-list li {
  margin: 3px 0;
  font-size: 11px;
}
.agent-dock-comp-label {
  font-weight: 600;
  margin-right: 6px;
}
.agent-dock-comp-ok {
  color: #15803d;
}
.agent-dock-comp-manual {
  color: #b45309;
}
.agent-dock-comp-failed {
  color: #b91c1c;
}

.agent-dock-card.warn {
  background: #fff8ec;
  border-color: #f2d3a0;
  color: #92400e;
}

.agent-dock-card.note {
  background: #f4f7fc;
  border-color: #dbe3f0;
  color: #475569;
}

.agent-dock-card.error {
  background: #fdf0f0;
  border-color: #f3c4c4;
  color: #b91c1c;
}
</style>
