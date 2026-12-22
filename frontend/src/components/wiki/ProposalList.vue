<script setup lang="ts">
import { defineAsyncComponent, ref } from 'vue'
import { Button as TButton, Dialog as TDialog, Input as TInput } from 'tdesign-vue-next'
import { CheckCircleIcon } from 'tdesign-icons-vue-next'
import { ApiError, errorMessage } from '../../api/client'
import { reviewProposal, type Proposal, type WikiEntry } from '../../api/wiki'
const ProposalDiff = defineAsyncComponent(() => import('./ProposalDiff.vue'))
const props = defineProps<{ items: Proposal[]; entries: WikiEntry[]; editable: boolean }>()
const emit = defineEmits<{ refresh: [] }>()
const selected = ref<Proposal>(),
  note = ref(''),
  busy = ref(false),
  error = ref(''),
  stale = ref(false)
const labels = { pending: '待审批', approved: '已通过', rejected: '已拒绝', stale: '已过期' }
const title = (p: Proposal) =>
  props.entries.find((e) => e.public_id === p.wiki_public_id)?.title || '百科提案'
function open(p: Proposal) {
  selected.value = p
  note.value = ''
  error.value = ''
  stale.value = false
}
function close() {
  if (busy.value) return
  selected.value = undefined
  if (stale.value) emit('refresh')
}
async function review(action: 'approve' | 'reject') {
  const p = selected.value
  if (!p || busy.value || stale.value || !props.editable || p.status !== 'pending') return
  busy.value = true
  error.value = ''
  try {
    await reviewProposal(p.public_id, action, {
      base_revision_id: p.base_revision_id,
      review_note: note.value.trim(),
    })
    selected.value = undefined
    emit('refresh')
  } catch (e) {
    stale.value = e instanceof ApiError && e.status === 409 && e.code === 'PROPOSAL_STALE_CAS'
    error.value = stale.value ? '提案已过期。关闭后将重新读取最新提案。' : errorMessage(e)
  } finally {
    busy.value = false
  }
}
</script>
<template>
  <div v-if="!items.length" class="empty panel">
    <span class="empty-badge"><CheckCircleIcon /></span>
    <h2>暂无冲突提案</h2>
  </div>
  <div v-else class="panel gov-list">
    <button v-for="p in items" :key="p.public_id" class="gov-row" @click="open(p)">
      <strong>{{ title(p) }}</strong><span>{{ labels[p.status] }} · 查看差异</span>
    </button>
  </div>
  <t-dialog
    v-if="selected"
    :visible="true"
    :header="title(selected) + ' · 提案差异'"
    width="min(740px, 96vw)"
    :footer="false"
    dialog-class-name="gov-dialog"
    @close="close"
  >
    <div class="stack">
      <ProposalDiff :patch="selected.diff_md" />
      <template v-if="editable && selected.status === 'pending' && !stale">
        <div class="field">
          <span>审批备注</span>
          <t-input v-model="note" placeholder="选填" />
        </div>
        <div class="gov-actions">
          <t-button variant="outline" :disabled="busy" @click="review('reject')">拒绝提案</t-button>
          <t-button :loading="busy" :disabled="!selected.diff_md" @click="review('approve')"
            >通过提案</t-button
          >
        </div>
      </template>
      <p v-if="error" class="error-banner" role="alert">{{ error }}</p>
    </div>
  </t-dialog>
</template>
