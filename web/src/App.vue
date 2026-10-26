<script setup lang="ts">
// Planner-owned layout: top navigation + router view. Pages live in src/views/<page>/.
import { onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import StockSearch from '@/components/shared/StockSearch.vue'
import { useAuth } from '@/stores/auth'

const auth = useAuth()
const route = useRoute()
const router = useRouter()
onMounted(() => auth.loadMe().catch(() => undefined))
function logout() {
  auth.logout()
  router.push({ name: 'login' })
}
</script>

<template>
  <el-container v-if="route.name !== 'login'" class="layout">
    <el-header class="header">
      <router-link to="/" class="brand">Cyron Consensus</router-link>
      <el-menu mode="horizontal" :router="true" :default-active="route.path" :ellipsis="false" class="menu">
        <el-menu-item index="/">看板</el-menu-item>
        <el-menu-item index="/briefs">晨报</el-menu-item>
        <el-menu-item index="/qa">问答</el-menu-item>
        <el-menu-item index="/graph">图谱</el-menu-item>
        <el-menu-item index="/signals">信号研究</el-menu-item>
        <el-menu-item v-if="auth.isAdmin" index="/evals">评测</el-menu-item>
        <el-menu-item v-if="auth.isAdmin" index="/admin">管理</el-menu-item>
      </el-menu>
      <StockSearch class="search" @select="(code: string) => router.push(`/stocks/${code}`)" />
      <span class="user">{{ auth.me?.display_name }}（{{ auth.me?.role }}）</span>
      <el-button link @click="logout">退出</el-button>
    </el-header>
    <el-main><router-view /></el-main>
  </el-container>
  <router-view v-else />
</template>

<style>
body { margin: 0; font-family: -apple-system, 'PingFang SC', 'Microsoft YaHei', sans-serif; background: #f5f6f8; }
.layout { min-height: 100vh; }
.header { display: flex; align-items: center; gap: 12px; background: #fff; border-bottom: 1px solid #e5e7eb; }
.brand { font-weight: 700; color: #1f2937; text-decoration: none; white-space: nowrap; }
.menu { flex: 1; border-bottom: none !important; }
.search { width: 220px; }
.user { color: #6b7280; font-size: 13px; white-space: nowrap; }
.up { color: #d93026; }
.down { color: #188038; }
</style>
