<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import PageHero from '@/components/PageHero.vue'
import { aiApi, courseApi } from '@/api'
import { getToken } from '@/utils/auth'

const route = useRoute()
const router = useRouter()

const loading = ref(true)
const failed = ref('')
const artifacts = ref([])
const keyword = ref('')
const statusFilter = ref('ALL')

const editor = reactive({ visible: false, id: null, title: '', content: '', saving: false })
const publish = reactive({
  visible: false,
  item: null,
  courseId: null,
  courses: [],
  loading: false,
  result: null
})

const STATUS_LABEL = { PENDING_REVIEW: '待审核', APPROVED: '已通过', REJECTED: '已打回', USED: '已使用' }
const TASK_LABEL = {
  LESSON_PLAN: '教案', EXAM_PAPER: '试卷', PPT: '课件', HOMEWORK: '作业', GENERIC: '通用'
}

const filtered = computed(() => {
  const kw = keyword.value.trim()
  return artifacts.value.filter((item) => {
    if (statusFilter.value !== 'ALL' && item.status !== statusFilter.value) return false
    return !kw || String(item.title || '').includes(kw)
  })
})

const counts = computed(() => {
  const map = { ALL: artifacts.value.length, PENDING_REVIEW: 0, APPROVED: 0, REJECTED: 0 }
  for (const item of artifacts.value) {
    if (map[item.status] !== undefined) map[item.status] += 1
  }
  return map
})

function statusLabel(status) {
  return STATUS_LABEL[status] || status || '—'
}

function taskLabel(taskType) {
  return TASK_LABEL[taskType] || taskType || '通用'
}

function timeText(value) {
  if (!value) return ''
  return String(value).replace('T', ' ').slice(0, 16)
}

function preview(text) {
  const plain = String(text || '').replace(/\s+/g, ' ').trim()
  return plain.slice(0, 120) + (plain.length > 120 ? '……' : '')
}

async function load() {
  loading.value = true
  failed.value = ''
  try {
    const list = await aiApi.agentArtifacts()
    artifacts.value = Array.isArray(list) ? list : []
  } catch (error) {
    failed.value = error?.message || '加载失败'
  } finally {
    loading.value = false
  }
}

function openEditor(item) {
  editor.visible = true
  editor.id = item.id
  editor.title = item.title || ''
  editor.content = item.content || ''
  editor.saving = false
  if (String(route.query.id || '') !== String(item.id)) {
    router.replace({ path: '/artifacts', query: { ...route.query, id: item.id } })
  }
}

function closeEditor() {
  editor.visible = false
  if (route.query.id) {
    const query = { ...route.query }
    delete query.id
    router.replace({ path: '/artifacts', query })
  }
}

async function save() {
  if (editor.saving) return
  if (!editor.content.trim()) {
    ElMessage.warning('内容不能为空')
    return
  }
  editor.saving = true
  try {
    await aiApi.updateAgentArtifact(editor.id, { title: editor.title, content: editor.content })
    ElMessage.success('已保存')
    closeEditor()
    await load()
  } catch (error) {
    ElMessage.error(error?.message || '保存失败')
  } finally {
    editor.saving = false
  }
}

async function review(item, action) {
  const verb = action === 'APPROVE' ? '通过' : '打回'
  let remark = ''
  if (action !== 'APPROVE') {
    try {
      const input = await ElMessageBox.prompt(`打回《${item.title}》的理由（可留空）`, '打回产物', {
        inputPlaceholder: '例如：结论缺少数据支撑',
        confirmButtonText: '打回'
      })
      remark = input.value || ''
    } catch (error) {
      return
    }
  }
  try {
    await aiApi.reviewAgentArtifact(item.id, action, remark)
    ElMessage.success(`已${verb}`)
    await load()
  } catch (error) {
    ElMessage.error(error?.message || `${verb}失败`)
  }
}

async function copyContent(item) {
  try {
    await navigator.clipboard.writeText(item.content || '')
    ElMessage.success('已复制正文')
  } catch (error) {
    ElMessage.error('复制失败，请打开正文手动复制')
  }
}

function looksLikeCourseFile(item) {
  const text = `${item?.title || ''} ${item?.taskType || ''}`
  return /PPT|课件|幻灯片|演示文稿|教案|备课|教学设计|TEACHING_OUTLINE|LESSON_PLAN/i.test(text)
}

async function openPublish(item) {
  publish.item = item
  publish.result = null
  publish.courseId = item.courseId ? Number(item.courseId) : null
  publish.visible = true
  if (!publish.courses.length) {
    try {
      const data = await courseApi.list()
      publish.courses = Array.isArray(data) ? data : (data?.list || [])
    } catch (error) {
      publish.courses = []
    }
  }
}

async function doPublish() {
  if (!publish.item || publish.loading) return
  publish.loading = true
  try {
    const response = await fetch('/agent-api/api/agent/artifacts/publish', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${getToken()}` },
      body: JSON.stringify({ artifactId: publish.item.id, courseId: publish.courseId || undefined })
    })
    const data = await response.json().catch(() => ({}))
    if (!response.ok) throw new Error(data?.detail || '归档失败')
    publish.result = data
    ElMessage.success('已放到课程')
  } catch (error) {
    ElMessage.error(error?.message || '归档失败')
  } finally {
    publish.loading = false
  }
}

function openPublished() {
  if (publish.result?.path) {
    publish.visible = false
    router.push(publish.result.path)
  }
}

onMounted(async () => {
  await load()
  const wanted = String(route.query.id || '')
  if (wanted) {
    const hit = artifacts.value.find((item) => String(item.id) === wanted)
    if (hit) openEditor(hit)
  }
})
</script>

<template>
  <div class="page-stack">
    <PageHero
      title="AI 产物"
      description="智能体生成的教案、试卷与通用产物草稿都在这里：可查看、编辑、审核通过或打回。"
    />

    <section class="artifact-toolbar">
      <div class="filters">
        <button
          v-for="tab in [
            { key: 'ALL', label: '全部' },
            { key: 'PENDING_REVIEW', label: '待审核' },
            { key: 'APPROVED', label: '已通过' },
            { key: 'REJECTED', label: '已打回' }
          ]"
          :key="tab.key"
          type="button"
          class="filter-chip"
          :class="{ active: statusFilter === tab.key }"
          @click="statusFilter = tab.key"
        >
          {{ tab.label }}<span class="count">{{ counts[tab.key] || 0 }}</span>
        </button>
      </div>
      <div class="toolbar-right">
        <input v-model="keyword" class="search" type="search" placeholder="按标题搜索" />
        <el-button plain @click="load">刷新</el-button>
      </div>
    </section>

    <p v-if="failed" class="state error">{{ failed }}</p>
    <p v-else-if="loading" class="state">正在加载……</p>
    <p v-else-if="!filtered.length" class="state">
      这里还没有产物。在「智能体」里用 /loop 跑一个任务，定稿后就会出现在这里。
    </p>

    <section v-else class="artifact-list">
      <article v-for="item in filtered" :key="item.id" class="artifact-item">
        <header class="item-head">
          <div class="item-title">
            <strong>{{ item.title }}</strong>
            <span class="item-id">ID {{ item.id }}</span>
          </div>
          <div class="item-tags">
            <span class="tag type">{{ taskLabel(item.taskType) }}</span>
            <span class="tag status" :class="String(item.status || '').toLowerCase()">
              {{ statusLabel(item.status) }}
            </span>
          </div>
        </header>

        <p class="item-preview">{{ preview(item.content) }}</p>

        <footer class="item-foot">
          <span class="meta">
            {{ timeText(item.createdAt) }}
            <template v-if="item.courseId"> · 课程 {{ item.courseId }}</template>
          </span>
          <span class="actions">
            <el-button size="small" plain @click="openEditor(item)">打开</el-button>
            <el-button size="small" plain @click="copyContent(item)">复制正文</el-button>
            <el-button
              v-if="looksLikeCourseFile(item)"
              size="small"
              plain
              type="success"
              @click="openPublish(item)"
            >放到课程</el-button>
            <el-button
              v-if="item.status === 'PENDING_REVIEW'"
              size="small"
              type="primary"
              @click="review(item, 'APPROVE')"
            >通过</el-button>
            <el-button
              v-if="item.status === 'PENDING_REVIEW'"
              size="small"
              type="danger"
              plain
              @click="review(item, 'REJECT')"
            >打回</el-button>
          </span>
        </footer>
      </article>
    </section>

    <el-dialog
      v-model="editor.visible"
      :title="`产物 · ${editor.title || ''}`"
      width="760px"
      @close="closeEditor"
    >
      <input v-model="editor.title" class="draft-title" placeholder="标题" />
      <textarea v-model="editor.content" class="draft-content" rows="18" placeholder="正文" />
      <template #footer>
        <el-button @click="closeEditor">关闭</el-button>
        <el-button type="primary" :loading="editor.saving" @click="save">保存改动</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="publish.visible" title="放到课程" width="520px">
      <template v-if="!publish.result">
        <p class="publish-hint">
          会把《{{ publish.item?.title }}》生成真实文件（PPT → 教学课件，教案 → 教案），放到所选课程里；
          可见性设为「仅教师」，不会直接通知学生。
        </p>
        <el-select v-model="publish.courseId" placeholder="选择课程" style="width: 100%">
          <el-option
            v-for="course in publish.courses"
            :key="course.id"
            :label="course.courseName || course.name"
            :value="course.id"
          />
        </el-select>
      </template>
      <template v-else>
        <p class="publish-ok">已放到《{{ publish.result.courseName || '课程' }}》→ {{ publish.result.resourceLabel }}</p>
        <p class="publish-meta">文件名：{{ publish.result.fileName }}</p>
      </template>
      <template #footer>
        <template v-if="!publish.result">
          <el-button @click="publish.visible = false">取消</el-button>
          <el-button type="primary" :loading="publish.loading" :disabled="!publish.courseId" @click="doPublish">开始归档</el-button>
        </template>
        <template v-else>
          <el-button @click="publish.visible = false">关闭</el-button>
          <el-button type="primary" @click="openPublished">打开看看</el-button>
        </template>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.artifact-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.filters {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.filter-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 14px;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: var(--bg-panel);
  color: var(--text-muted);
  cursor: pointer;
  font-size: 14px;
}

.filter-chip.active {
  border-color: var(--brand, #2f6b4f);
  color: var(--brand, #2f6b4f);
  font-weight: 600;
}

.filter-chip .count {
  font-size: 12px;
  opacity: 0.7;
}

.toolbar-right {
  display: flex;
  align-items: center;
  gap: 10px;
}

.search {
  width: 220px;
  padding: 7px 12px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: var(--bg-panel);
  color: var(--text-main);
}

.state {
  padding: 26px;
  border: 1px dashed var(--line);
  border-radius: 8px;
  color: var(--text-muted);
  text-align: center;
}

.state.error {
  color: #b42318;
}

.artifact-list {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.artifact-item {
  padding: 18px 20px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--bg-panel);
  box-shadow: var(--shadow-soft);
}

.item-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}

.item-title {
  display: flex;
  align-items: baseline;
  gap: 10px;
  min-width: 0;
}

.item-title strong {
  font-size: 16px;
  color: var(--text-main);
}

.item-id {
  font-size: 12px;
  color: var(--text-muted);
}

.item-tags {
  display: flex;
  gap: 6px;
  flex-shrink: 0;
}

.tag {
  font-size: 12px;
  padding: 2px 8px;
  border-radius: 999px;
  border: 1px solid var(--line);
  color: var(--text-muted);
}

.tag.status.pending_review {
  border-color: #d9a441;
  color: #a06a10;
}

.tag.status.approved {
  border-color: #2f6b4f;
  color: #2f6b4f;
}

.tag.status.rejected {
  border-color: #b42318;
  color: #b42318;
}

.item-preview {
  margin: 10px 0 14px;
  color: var(--text-muted);
  line-height: 1.65;
  font-size: 14px;
}

.item-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.meta {
  font-size: 12px;
  color: var(--text-muted);
}

.actions {
  display: flex;
  gap: 8px;
}

.draft-title {
  width: 100%;
  padding: 8px 12px;
  border: 1px solid var(--line);
  border-radius: 6px;
  font-size: 15px;
  margin-bottom: 10px;
}

.draft-content {
  width: 100%;
  padding: 12px;
  border: 1px solid var(--line);
  border-radius: 6px;
  font-family: inherit;
  line-height: 1.7;
  resize: vertical;
}

.publish-hint {
  color: var(--text-muted);
  line-height: 1.7;
  margin: 0 0 14px;
}

.publish-ok {
  font-size: 15px;
  font-weight: 600;
  color: var(--brand, #2f6b4f);
  margin: 0 0 8px;
}

.publish-meta {
  font-size: 13px;
  color: var(--text-muted);
  word-break: break-all;
}
</style>
