<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { authApi, schoolApi } from '@/api'
import { useAuthStore } from '@/stores/auth'

const router = useRouter()
const route = useRoute()
const authStore = useAuthStore()

const loading = ref(false)
const resetLoading = ref(false)
const schools = ref([])
const sendingCode = ref(false)
const loginMode = ref('PASSWORD')
const countdown = ref(0)
let timer = null

const passwordForm = reactive({ account: '', password: '', schoolCode: '' })
const resetForm = reactive({ channel: 'EMAIL', target: '', code: '', newPassword: '', confirmPassword: '' })
const resetTargetLabel = computed(() => '邮箱')
const resetTargetPlaceholder = computed(() => '请输入邮箱')

function startCountdown(seconds = 60) {
  countdown.value = seconds
  window.clearInterval(timer)
  timer = window.setInterval(() => {
    countdown.value -= 1
    if (countdown.value <= 0) {
      window.clearInterval(timer)
      timer = null
    }
  }, 1000)
}

async function sendResetCode() {
  if (sendingCode.value || countdown.value > 0) return
  if (!resetForm.target.trim()) {
    ElMessage.warning(`请输入${resetTargetLabel.value}`)
    return
  }
  sendingCode.value = true
  try {
    const result = await authApi.sendCode({ channel: resetForm.channel, target: resetForm.target, scene: 'RESET_PASSWORD' })
    startCountdown(result?.cooldownSeconds || 60)
    ElMessage.success('验证码已发送，请注意查收')
  } finally {
    sendingCode.value = false
  }
}

async function submitPassword() {
  if (!passwordForm.account.trim() || !passwordForm.password) {
    ElMessage.warning('请输入账号和密码')
    return
  }
  loading.value = true
  try {
    await authStore.login({
      username: passwordForm.account.trim(),
      password: passwordForm.password,
      schoolCode: passwordForm.schoolCode || null
    })
    ElMessage.success('登录成功')
    goAfterLogin()
  } finally {
    loading.value = false
  }
}

async function resetPassword() {
  if (!resetForm.target.trim() || !resetForm.code.trim()) {
    ElMessage.warning(`请输入${resetTargetLabel.value}和验证码`)
    return
  }
  if (resetForm.newPassword.length < 6 || resetForm.newPassword.length > 20) {
    ElMessage.warning('新密码长度需要为6-20位')
    return
  }
  if (resetForm.newPassword !== resetForm.confirmPassword) {
    ElMessage.warning('两次输入的新密码不一致')
    return
  }
  resetLoading.value = true
  try {
    await authApi.resetPasswordByCode({ ...resetForm })
    Object.assign(resetForm, { target: '', code: '', newPassword: '', confirmPassword: '' })
    loginMode.value = 'PASSWORD'
    ElMessage.success('密码重置成功，请使用邮箱和新密码登录')
  } finally {
    resetLoading.value = false
  }
}

function goAfterLogin() {
  if (authStore.user?.identityStatus !== 'VERIFIED') {
    router.push('/profile')
    return
  }
  router.push(route.query.redirect || '/chat')
}

onMounted(async () => {
  schools.value = await schoolApi.active()
})
onBeforeUnmount(() => window.clearInterval(timer))
</script>

<template>
  <main class="login-page">
    <div class="login-card">
      <h1 class="login-title">虚拟教研室</h1>
      <p class="login-subtitle">{{ loginMode === 'PASSWORD' ? '账号登录' : '重置密码' }}</p>

      <form v-if="loginMode === 'PASSWORD'" class="login-form" @submit.prevent="submitPassword">
        <label class="login-field">
          <span>账号</span>
          <input v-model="passwordForm.account" name="account" autocomplete="username" placeholder="邮箱 / 学号 / 工号" />
        </label>
        <label class="login-field">
          <span>密码</span>
          <input v-model="passwordForm.password" name="password" type="password" autocomplete="current-password" placeholder="请输入密码" />
        </label>
        <label class="login-field">
          <span>学校 <small>（用学号/工号登录时选择）</small></span>
          <select v-model="passwordForm.schoolCode" name="school">
            <option value="">不选择学校</option>
            <option v-for="school in schools" :key="school.id" :value="school.code">{{ school.name }}</option>
          </select>
        </label>
        <button class="login-submit" type="submit" :disabled="loading">{{ loading ? '登录中…' : '登录' }}</button>
        <div class="login-links">
          <button type="button" @click="router.push('/register')">注册账号</button>
          <button type="button" @click="loginMode = 'RESET'">忘记密码？</button>
        </div>
      </form>

      <form v-else class="login-form" @submit.prevent="resetPassword">
        <label class="login-field">
          <span>{{ resetTargetLabel }}</span>
          <input v-model="resetForm.target" name="reset-target" autocomplete="email" :placeholder="resetTargetPlaceholder" />
        </label>
        <label class="login-field">
          <span>验证码</span>
          <div class="login-code-row">
            <input v-model="resetForm.code" name="code" inputmode="numeric" placeholder="请输入验证码" />
            <button type="button" :disabled="sendingCode || countdown > 0" @click="sendResetCode">
              {{ countdown > 0 ? `${countdown}s` : '获取验证码' }}
            </button>
          </div>
        </label>
        <label class="login-field">
          <span>新密码</span>
          <input v-model="resetForm.newPassword" name="new-password" type="password" autocomplete="new-password" placeholder="6-20 位" />
        </label>
        <label class="login-field">
          <span>确认新密码</span>
          <input v-model="resetForm.confirmPassword" name="confirm-password" type="password" autocomplete="new-password" placeholder="再输入一次" />
        </label>
        <button class="login-submit" type="submit" :disabled="resetLoading">{{ resetLoading ? '重置中…' : '重置密码' }}</button>
        <div class="login-links login-links-single">
          <button type="button" @click="loginMode = 'PASSWORD'">返回登录</button>
        </div>
      </form>
    </div>
  </main>
</template>

<style scoped>
:global(html), :global(body), :global(#app) { min-height: 100%; }
:global(body) { margin: 0; }

.login-page {
  min-height: 100vh;
  display: grid;
  place-items: center;
  padding: 24px;
  background: #f5f7fb;
  font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif;
}
.login-card {
  width: min(380px, 100%);
  padding: 32px;
  box-sizing: border-box;
  border: 1px solid #e6eaf2;
  border-radius: 12px;
  background: #fff;
  box-shadow: 0 8px 24px rgba(30, 50, 90, 0.06);
}
.login-title { margin: 0; font-size: 22px; color: #1f2a44; text-align: center; }
.login-subtitle { margin: 6px 0 24px; font-size: 13px; color: #8b95a7; text-align: center; }
.login-form { display: block; }
.login-field { display: block; margin-bottom: 16px; }
.login-field > span { display: block; margin-bottom: 6px; font-size: 12px; color: #5a6580; }
.login-field > span small { color: #a0a9b8; font-size: 11px; }
.login-field input,
.login-field select {
  width: 100%;
  height: 38px;
  box-sizing: border-box;
  padding: 0 11px;
  border: 1px solid #dfe5ee;
  border-radius: 8px;
  outline: none;
  background: #fff;
  color: #263042;
  font-family: inherit;
  font-size: 13px;
}
.login-field input::placeholder { color: #afb7c5; }
.login-field input:focus,
.login-field select:focus { border-color: #7ba3ef; box-shadow: 0 0 0 3px rgba(59, 123, 255, 0.1); }
.login-code-row { display: flex; gap: 8px; }
.login-code-row input { flex: 1; min-width: 0; }
.login-code-row button {
  flex: none;
  padding: 0 12px;
  border: 1px solid #dfe5ee;
  border-radius: 8px;
  background: #f7f9fc;
  color: #3a6fc4;
  font-size: 12px;
  cursor: pointer;
}
.login-code-row button:disabled { opacity: 0.5; cursor: not-allowed; }
.login-submit {
  width: 100%;
  height: 40px;
  margin-top: 8px;
  border: 0;
  border-radius: 8px;
  background: #3b7bff;
  color: #fff;
  font-size: 14px;
  cursor: pointer;
}
.login-submit:disabled { opacity: 0.6; cursor: not-allowed; }
.login-links { display: flex; justify-content: space-between; margin-top: 14px; }
.login-links-single { justify-content: flex-end; }
.login-links button {
  padding: 0;
  border: 0;
  background: transparent;
  color: #5a7fc4;
  font-size: 12px;
  cursor: pointer;
}
.login-links button:hover { color: #2f5fc4; text-decoration: underline; }
</style>
