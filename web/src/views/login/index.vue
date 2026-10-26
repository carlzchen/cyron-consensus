<script setup lang="ts">
// /login — 用户名密码登录（web/README.md login 行，US-01）。
// 成功跳 ?next=（仅接受站内路径）或 /；INVALID_CREDENTIALS / ACCOUNT_LOCKED / ACCOUNT_DISABLED 分别提示。
import { ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuth } from '@/stores/auth'
import { dt, errorMessage } from '@/components/shared/format'

const auth = useAuth()
const route = useRoute()
const router = useRouter()

const username = ref('')
const password = ref('')
const loading = ref(false)
const error = ref('')

/** Human-readable message for the three documented login failures; other errors go through errorMessage. */
function loginError(e: unknown): string {
  const err = e as { code?: string; details?: Record<string, unknown> }
  if (err?.code === 'ACCOUNT_LOCKED') {
    const until = err.details?.locked_until
    return typeof until === 'string' && until ? `账号已锁定，解锁时间：${dt(until)}` : '账号已锁定，请稍后重试'
  }
  if (err?.code === 'ACCOUNT_DISABLED') return '账号已停用，请联系管理员'
  if (err?.code === 'INVALID_CREDENTIALS') return '用户名或密码错误'
  return errorMessage(e)
}

/** Only same-origin paths are valid `next` targets (never `//host`). */
function nextTarget(): string {
  const next = route.query.next
  return typeof next === 'string' && next.startsWith('/') && !next.startsWith('//') ? next : '/'
}

async function submit(): Promise<void> {
  if (loading.value) return
  error.value = ''
  if (!username.value || !password.value) {
    error.value = '请输入用户名和密码'
    return
  }
  loading.value = true
  try {
    await auth.login(username.value, password.value)
    await router.push(nextTarget())
  } catch (e) {
    error.value = loginError(e)
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="login-page">
    <el-card class="login-card" shadow="always">
      <template #header>
        <div class="login-head">
          <h1 class="login-title">Cyron Consensus</h1>
          <p class="login-subtitle">卖方研究情报平台</p>
        </div>
      </template>
      <el-form label-position="top" @submit.prevent>
        <el-form-item label="用户名">
          <el-input
            v-model="username"
            class="field-username"
            autocomplete="username"
            placeholder="用户名"
            @keyup.enter="submit"
          />
        </el-form-item>
        <el-form-item label="密码">
          <el-input
            v-model="password"
            class="field-password"
            type="password"
            show-password
            autocomplete="current-password"
            placeholder="密码"
            @keyup.enter="submit"
          />
        </el-form-item>
        <el-alert v-if="error" class="login-error" type="error" :title="error" :closable="false" show-icon />
        <el-button class="login-submit" type="primary" :loading="loading" @click="submit">登录</el-button>
      </el-form>
    </el-card>
  </div>
</template>

<style scoped>
.login-page {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  background: #f5f6f8;
}
.login-card {
  width: 380px;
}
.login-head {
  text-align: center;
}
.login-title {
  margin: 0;
  font-size: 22px;
  color: #1f2937;
}
.login-subtitle {
  margin: 4px 0 0;
  color: #6b7280;
  font-size: 13px;
}
.login-error {
  margin-bottom: 12px;
}
.login-submit {
  width: 100%;
}
</style>
