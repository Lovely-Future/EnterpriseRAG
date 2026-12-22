<script setup lang="ts">
import { computed } from 'vue'
import { theme } from '../../stores/theme'
import { CodeDiff } from 'v-code-diff/vue3'
const props = defineProps<{ patch: string }>()
// Keep disjoint unified-diff hunks separate. Missing lines are not deletions.
const hunks = computed(() => {
  const result: { header: string; before: string[]; after: string[] }[] = []
  for (const line of props.patch.split('\n')) {
    if (line.startsWith('@@')) {
      result.push({ header: line, before: [], after: [] })
      continue
    }
    const hunk = result[result.length - 1]
    if (!hunk) continue
    if (' -'.includes(line[0])) hunk.before.push(line.slice(1))
    if (' +'.includes(line[0])) hunk.after.push(line.slice(1))
  }
  return result
})
</script>
<template>
  <div v-for="hunk in hunks" :key="hunk.header" class="wiki-diff">
    <CodeDiff
      :theme="theme"
      :old-string="hunk.before.join('\n')"
      :new-string="hunk.after.join('\n')"
      output-format="line-by-line"
      language="plaintext"
      hide-header
      hide-navigation
    />
  </div>
  <p v-if="!hunks.length" class="muted">当前没有可核对的原文差异。</p>
</template>
