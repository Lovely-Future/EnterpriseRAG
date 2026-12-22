<script setup lang="ts">
import { AnchorIcon } from 'tdesign-icons-vue-next'
defineProps<{ inverted?: boolean }>()
</script>
<template>
  <span class="brand" :class="{ 'brand-inverted': inverted }">
    <span class="brand-mark"><AnchorIcon aria-hidden="true" /></span>
    <span class="brand-name">企业级 AI 知识库</span>
  </span>
</template>
