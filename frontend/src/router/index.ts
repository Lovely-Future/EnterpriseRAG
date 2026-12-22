import { createRouter, createWebHistory } from 'vue-router'
import { useAuth } from '../stores/auth'

export function safeNextPath(next: unknown): string | null {
  if (typeof next !== 'string') return null
  if (!/^\/(?:dashboard|graph|kbs|chat|wiki|eval)(?:\/|\?|$)/.test(next) || next.startsWith('//')) return null
  return next
}

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', redirect: '/dashboard' },
    { path: '/dashboard', name: 'dashboard', meta: { title: '工作台' }, component: () => import('../views/DashboardView.vue') },
    { path: '/graph', name: 'graph', meta: { title: '知识图谱' }, component: () => import('../views/GraphView.vue') },
    {
      path: '/login',
      name: 'login',
      meta: { title: '登录' },
      component: () => import('../views/LoginView.vue'),
    },
    {
      path: '/kbs',
      name: 'libraries',
      meta: { title: '知识库' },
      component: () => import('../views/KbListView.vue'),
    },
    {
      path: '/chat',
      name: 'chat',
      meta: { title: '智能问答' },
      component: () => import('../views/ChatView.vue'),
    },
    {
      path: '/wiki',
      name: 'wiki',
      meta: { title: 'Wiki 百科' },
      component: () => import('../views/WikiView.vue'),
    },
    {
      path: '/eval',
      name: 'eval',
      meta: { title: '消融评测' },
      component: () => import('../views/EvalView.vue'),
    },
    {
      path: '/kbs/:id/documents',
      name: 'documents',
      meta: { title: '文档管理' },
      component: () => import('../views/DocManageView.vue'),
      props: true,
    },
    { path: '/:pathMatch(.*)*', redirect: '/dashboard' },
  ],
})
router.beforeEach((to, from) => {
  if (!useAuth().session && to.name !== 'login') return { name: 'login', query: { next: to.fullPath } }
  if (useAuth().session && to.name === 'login') return safeNextPath(to.query.next) || { name: 'dashboard' }
  const next = safeNextPath(from.query.next)
  if (useAuth().session && from.name === 'login' && next && next !== to.fullPath && to.name === 'dashboard')
    return next
})
router.afterEach((to) => {
  const title = typeof to.meta.title === 'string' ? to.meta.title : ''
  document.title = title ? `${title} · 企业级 AI 知识库` : '企业级 AI 知识库'
})
