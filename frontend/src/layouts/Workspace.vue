<script setup lang="ts">
import { ref, watch, onMounted, onBeforeUnmount } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { Button as TButton, Drawer as TDrawer } from 'tdesign-vue-next'
import { MenuIcon } from 'tdesign-icons-vue-next'
import { useAuth } from '../stores/auth'
import WorkspaceNav from './WorkspaceNav.vue'
import Brand from './Brand.vue'
const auth = useAuth(),
  router = useRouter(),
  route = useRoute()
const drawer = ref(false)
const desktop = window.matchMedia('(min-width: 768px)')
function closeDrawer() {
  drawer.value = false
}
onMounted(() => desktop.addEventListener('change', closeDrawer))
onBeforeUnmount(() => desktop.removeEventListener('change', closeDrawer))
watch(() => route.fullPath, closeDrawer)
watch(
  () => auth.session,
  (session) => {
    if (!session) {
      closeDrawer()
      if (route.name !== 'login') router.replace({ name: 'login' })
    }
  },
)
</script>
<template>
  <main v-if="route.name === 'login'"><RouterView /></main>
  <div v-else-if="auth.session" class="workbench">
    <aside class="sidebar"><WorkspaceNav /></aside>
    <header class="mobile-bar">
      <Brand />
      <t-button
        variant="outline"
        theme="default"
        aria-label="打开导航"
        :aria-expanded="drawer"
        @click="drawer = true"
      >
        <template #icon><MenuIcon /></template>
      </t-button>
    </header>
    <t-drawer
      v-model:visible="drawer"
      placement="left"
      size="min(280px, 85vw)"
      header="导航"
      :close-btn="true"
      :footer="false"
      destroy-on-close
    >
      <WorkspaceNav @navigate="closeDrawer" />
    </t-drawer>
    <main class="workspace">
      <div class="workspace-inner">
        <RouterView :key="route.fullPath + auth.session.user.public_id" />
      </div>
    </main>
  </div>
  <div v-else class="boot" role="status">正在加载工作台…</div>
</template>
