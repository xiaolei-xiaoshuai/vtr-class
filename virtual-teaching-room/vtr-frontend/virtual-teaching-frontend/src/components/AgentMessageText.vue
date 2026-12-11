<script setup>
import { computed } from 'vue'

const props = defineProps({
  content: { type: String, default: '' }
})

// 只认 Markdown 链接语法 [文案](路径)；路径必须是站内 / 开头或 http(s)，其余原样显示
const LINK_RE = /\[([^\]]+)\]\(([^)\s]+)\)/g

const segments = computed(() => {
  const text = props.content || ''
  const out = []
  let last = 0
  let match
  LINK_RE.lastIndex = 0
  while ((match = LINK_RE.exec(text))) {
    const [, label, href] = match
    if (!href.startsWith('/')) {
      // 外部链接不渲染成可点击（知识库原文是不可信文本，避免钓鱼跳转），只保留文案
      if (match.index > last) out.push({ type: 'text', text: text.slice(last, match.index) })
      out.push({ type: 'text', text: label })
      last = match.index + match[0].length
      continue
    }
    if (match.index > last) out.push({ type: 'text', text: text.slice(last, match.index) })
    out.push({ type: 'link', text: label, href })
    last = match.index + match[0].length
  }
  if (last < text.length) out.push({ type: 'text', text: text.slice(last) })
  return out
})
</script>

<template>
  <template v-for="(seg, index) in segments" :key="index">
    <router-link v-if="seg.type === 'link'" :to="seg.href" class="agent-md-link">
      {{ seg.text }}
    </router-link>
    <span v-else>{{ seg.text }}</span>
  </template>
</template>

<style>
.agent-md-link {
  color: #2f6b4f;
  font-weight: 600;
  text-decoration: underline;
  text-underline-offset: 2px;
  cursor: pointer;
}

.agent-md-link:hover {
  color: #1d4a35;
}
</style>
