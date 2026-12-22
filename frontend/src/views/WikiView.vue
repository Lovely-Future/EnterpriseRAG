<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { Select as TSelect, Button as TButton } from 'tdesign-vue-next'
import { BookOpenIcon } from 'tdesign-icons-vue-next'
import { libraries, errorMessage, type Library } from '../api/client'
import WikiWorkspace from '../components/wiki/WikiWorkspace.vue'
const available = ref<Library[]>([])
const route = useRoute()
const selected = ref('')
const library = computed(() => available.value.find((k) => k.public_id === selected.value))
const loading = ref(true)
const error = ref('')
async function load() {
  loading.value = true
  error.value = ''
  try {
    available.value = (await libraries()).filter((k) => k.enable_wiki)
    selected.value = available.value.find(k => k.public_id === route.query.kb)?.public_id || available.value[0]?.public_id || ''
  } catch (e) {
    error.value = errorMessage(e)
  } finally {
    loading.value = false
  }
}
onMounted(load)
</script>
<template>
  <section class="page-shell governance">
    <header class="top-bar">
      <div class="top-bar-left"><h1>Wiki 百科</h1></div>
      <t-select
        v-if="available.length"
        v-model="selected"
        aria-label="选择知识库"
        class="wiki-kb-select"
        :options="available.map((k) => ({ value: k.public_id, label: k.name }))"
      />
    </header>
    <div class="page-body">
      <p v-if="loading" role="status">正在读取知识库…</p>
      <p v-else-if="error" class="error-banner" role="alert">
        {{ error }} <button class="link" @click="load">重试</button>
      </p>
      <WikiWorkspace v-else-if="library" :key="library.public_id" :library="library"
        :initial-page="route.query.kb === library.public_id && typeof route.query.page === 'string' ? route.query.page : ''"
        :reviews-first="route.query.tab === 'reviews' && route.query.kb === library.public_id" />
      <div v-else class="empty panel">
        <span class="empty-badge"><BookOpenIcon /></span>
        <h2>暂无已启用 Wiki 的知识库</h2>
        <t-button variant="outline" @click="load">刷新</t-button>
      </div>
    </div>
  </section>
</template>
