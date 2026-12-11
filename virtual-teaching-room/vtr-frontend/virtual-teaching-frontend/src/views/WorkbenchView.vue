<script setup>
import { onBeforeUnmount, onMounted, ref } from 'vue'

const frame = ref(null)
const loading = ref(true)
const failed = ref(false)
let slowTimer = null

function onLoad() {
  loading.value = false
  clearTimeout(slowTimer)
}

function onError() {
  loading.value = false
  failed.value = true
  clearTimeout(slowTimer)
}

function reload() {
  failed.value = false
  loading.value = true
  if (frame.value) frame.value.src = frame.value.src
}

function openExternally() {
  window.open('/workbench/index.html', '_blank', 'noopener')
}

onMounted(() => {
  // iframe 一直不触发 load 时给出兜底提示，而不是永远显示转圈。
  slowTimer = window.setTimeout(() => {
    if (loading.value) loading.value = false
  }, 10000)
})

onBeforeUnmount(() => {
  clearTimeout(slowTimer)
})
</script>

<template>
  <div class="workbench-page">
    <div class="workbench-bar">
      <div class="workbench-title">
        <strong>教师工作台</strong>
        <span>班级、学生、课表、成绩、作业与 AI 备课，都在这里</span>
      </div>
      <div class="workbench-actions">
        <el-button size="small" plain @click="reload">重新载入</el-button>
        <el-button size="small" plain @click="openExternally">新窗口打开</el-button>
      </div>
    </div>

    <div class="workbench-frame">
      <iframe
        ref="frame"
        src="/workbench/index.html"
        title="教师工作台"
        allow="clipboard-read; clipboard-write"
        @load="onLoad"
        @error="onError"
      />
      <div v-if="loading" class="workbench-mask">
        <div class="workbench-spinner" />
        <p>正在载入工作台数据…</p>
      </div>
      <div v-if="failed" class="workbench-mask">
        <p>工作台加载失败，请检查网络后重试。</p>
        <el-button size="small" type="primary" @click="reload">重新载入</el-button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.workbench-page {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-height: calc(100vh - 150px);
}

.workbench-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 12px 18px;
  border-radius: 16px;
  background: #ffffff;
  border: 1px solid rgba(140, 165, 228, 0.18);
  box-shadow: 0 8px 22px rgba(102, 132, 204, 0.06);
}

.workbench-title strong {
  font-size: 16px;
  color: #1f2a44;
}

.workbench-title span {
  margin-left: 10px;
  font-size: 13px;
  color: #6b7590;
}

.workbench-actions {
  display: flex;
  gap: 8px;
  flex: 0 0 auto;
}

.workbench-frame {
  position: relative;
  flex: 1;
  min-height: 640px;
  border-radius: 18px;
  overflow: hidden;
  border: 1px solid rgba(140, 165, 228, 0.22);
  background: #f7f8fb;
  box-shadow: 0 12px 30px rgba(102, 132, 204, 0.08);
}

.workbench-frame iframe {
  display: block;
  width: 100%;
  height: 100%;
  min-height: 640px;
  border: 0;
}

.workbench-mask {
  position: absolute;
  inset: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 14px;
  background: rgba(247, 248, 251, 0.92);
  color: #4b5568;
  font-size: 14px;
}

.workbench-spinner {
  width: 30px;
  height: 30px;
  border-radius: 50%;
  border: 3px solid rgba(31, 92, 191, 0.18);
  border-top-color: #1f5cbf;
  animation: wb-spin 0.9s linear infinite;
}

@keyframes wb-spin {
  to {
    transform: rotate(360deg);
  }
}

@media (max-width: 720px) {
  .workbench-title span {
    display: none;
  }

  .workbench-frame,
  .workbench-frame iframe {
    min-height: 70vh;
  }
}
</style>
