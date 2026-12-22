<script setup lang="ts">
import { computed, ref } from 'vue'
import {
  BookOpenIcon,
  ChartBarIcon,
  ChatIcon,
  DashboardIcon,
  FolderOpenIcon,
  LogoutIcon,
  MoonIcon,
  RelationIcon,
  SunnyIcon,
  UserCircleIcon,
} from 'tdesign-icons-vue-next'
import { login } from '../api/client'
import { theme, toggleTheme } from '../stores/theme'
import Brand from './Brand.vue'
import { useAuth } from '../stores/auth'

const auth = useAuth()
const emit = defineEmits<{ navigate: [] }>()
const switchingRole = ref(false)

const devRoles =
  import.meta.env.DEV &&
  import.meta.env.VITE_TEST_EMAIL &&
  import.meta.env.VITE_TEST_PASSWORD &&
  import.meta.env.VITE_VIEWER_EMAIL &&
  import.meta.env.VITE_VIEWER_PASSWORD
    ? {
        admin: {
          email: String(import.meta.env.VITE_TEST_EMAIL),
          password: String(import.meta.env.VITE_TEST_PASSWORD),
          label: '管理员视角',
        },
        viewer: {
          email: String(import.meta.env.VITE_VIEWER_EMAIL),
          password: String(import.meta.env.VITE_VIEWER_PASSWORD),
          label: '研发成员视角',
        },
      }
    : null

const nextRoleTarget = computed(() => {
  if (!devRoles || !auth.session) return null
  const cur = auth.session.user.email.toLowerCase()
  return cur === devRoles.viewer.email.toLowerCase() ? devRoles.admin : devRoles.viewer
})

async function switchDevRole() {
  const target = nextRoleTarget.value
  const startPid = auth.session?.user?.public_id
  if (!target || !startPid || switchingRole.value) return
  switchingRole.value = true
  try {
    const next = await login({ email: target.email, password: target.password })
    if (auth.session?.user?.public_id !== startPid) return
    auth.set(next)
    emit('navigate')
  } finally {
    switchingRole.value = false
  }
}
</script>
<template>
  <div class="nav-body">
    <div class="nav-brand">
      <Brand />
    </div>
    <nav aria-label="主导航" class="nav-section">
      <span class="nav-group-label">核心入口</span>
      <RouterLink to="/dashboard" class="nav-item" active-class="active" @click="emit('navigate')">
        <DashboardIcon /><span>工作台总览</span>
      </RouterLink>
      <RouterLink to="/chat" class="nav-item" active-class="active" @click="emit('navigate')">
        <ChatIcon /><span>智能问答</span>
      </RouterLink>

      <span class="nav-group-label">知识资产</span>
      <RouterLink
        to="/kbs"
        class="nav-item"
        :class="{ active: $route.name === 'libraries' || $route.name === 'documents' }"
        :aria-current="
          $route.name === 'libraries' ? 'page' : $route.name === 'documents' ? 'location' : undefined
        "
        @click="emit('navigate')"
      >
        <FolderOpenIcon />
        <span>知识库</span>
      </RouterLink>
      <RouterLink to="/graph" class="nav-item" active-class="active" @click="emit('navigate')">
        <RelationIcon /><span>知识图谱</span>
      </RouterLink>
      <RouterLink to="/wiki" class="nav-item" active-class="active" @click="emit('navigate')">
        <BookOpenIcon /><span>Wiki 百科</span>
      </RouterLink>

      <span class="nav-group-label">质量验证</span>
      <RouterLink to="/eval" class="nav-item" active-class="active" @click="emit('navigate')">
        <ChartBarIcon /><span>消融评测</span>
      </RouterLink>
    </nav>

    <div v-if="auth.session" class="user-area">
      <button
        type="button"
        class="theme-switch"
        @click="toggleTheme"
        :aria-label="theme === 'dark' ? '切换浅色主题' : '切换暗色主题'"
      >
        <component :is="theme === 'dark' ? MoonIcon : SunnyIcon" />
        {{ theme === 'dark' ? '暗黑观测台' : '浅色工作台' }}
        <span class="theme-track"><i /></span>
      </button>

      <div class="identity-row">
        <div class="identity">
          <span class="avatar" aria-hidden="true">
            {{ Array.from(auth.session.user.display_name.trim())[0]?.toUpperCase() || 'A' }}
          </span>
          <div class="identity-text">
            <strong>{{ auth.session.user.display_name }}</strong>
            <span class="identity-email">{{ auth.session.user.email }}</span>
          </div>
        </div>
        <button type="button" class="logout-icon-btn" title="退出登录" aria-label="退出登录" @click="auth.set(null)">
          <LogoutIcon />
        </button>
      </div>

      <button
        v-if="nextRoleTarget"
        type="button"
        class="role-switch-btn"
        :disabled="switchingRole"
        @click="switchDevRole"
      >
        <UserCircleIcon />
        <span>{{ switchingRole ? '切换身份中…' : '切换' + nextRoleTarget.label }}</span>
      </button>
    </div>
  </div>
</template>
<style scoped>
.identity-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}
.identity-row .identity {
  flex: 1;
  min-width: 0;
  padding: 0;
}
.logout-icon-btn {
  display: grid;
  place-items: center;
  width: 30px;
  height: 30px;
  border-radius: 7px;
  border: 1px solid var(--line);
  background: transparent;
  color: var(--muted);
  cursor: pointer;
  flex: none;
  transition: background 0.15s ease, color 0.15s ease, border-color 0.15s ease;
}
.logout-icon-btn:hover {
  background: var(--raised);
  border-color: var(--line-strong);
  color: var(--ink);
}
.role-switch-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  width: 100%;
  padding: 6px 10px;
  border-radius: 8px;
  border: 1px solid color-mix(in srgb, var(--indigo) 32%, var(--line));
  background: var(--indigo-soft);
  color: var(--indigo);
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
  transition: opacity 0.14s, border-color 0.14s;
}
.role-switch-btn:hover:not(:disabled) {
  border-color: var(--indigo);
}
.role-switch-btn:disabled {
  opacity: 0.6;
}
</style>
