// Planner-owned: every page is registered here; each view task owns src/views/<page>/.
import { createRouter, createWebHistory } from 'vue-router'
import { getToken } from '@/api/client'

export const routes = [
  { path: '/login', name: 'login', component: () => import('@/views/login/index.vue'), meta: { public: true } },
  { path: '/', name: 'dashboard', component: () => import('@/views/dashboard/index.vue') },
  { path: '/stocks/:code', name: 'stock', component: () => import('@/views/stock/index.vue'), props: true },
  { path: '/reports/:id', name: 'report', component: () => import('@/views/report/index.vue'), props: true },
  { path: '/graph', name: 'graph', component: () => import('@/views/graph/index.vue') },
  { path: '/briefs', name: 'briefs', component: () => import('@/views/briefs/index.vue') },
  { path: '/briefs/:id', name: 'brief', component: () => import('@/views/briefs/detail.vue'), props: true },
  { path: '/qa', name: 'qa', component: () => import('@/views/qa/index.vue') },
  { path: '/signals', name: 'signals', component: () => import('@/views/signals/index.vue') },
  { path: '/evals', name: 'evals', component: () => import('@/views/evals/index.vue') },
  { path: '/admin', name: 'admin', component: () => import('@/views/admin/index.vue') },
]

export const router = createRouter({ history: createWebHistory(), routes })

router.beforeEach((to) => {
  if (!to.meta.public && !getToken()) return { name: 'login', query: { next: to.fullPath } }
  return true
})
