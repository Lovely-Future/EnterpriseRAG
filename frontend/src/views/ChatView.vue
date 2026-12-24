<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import {
  Button as TButton,
  Drawer as TDrawer,
  MessagePlugin,
  Select as TSelect,
  Switch as TSwitch,
  Textarea as TTextarea,
} from 'tdesign-vue-next'
import {
  AddIcon,
  ChatIcon,
  CheckCircleIcon,
  ClearIcon,
  DeleteIcon,
  HistoryIcon,
  LayersIcon,
  SearchIcon,
  SendIcon,
} from 'tdesign-icons-vue-next'
import { errorMessage, libraries, type Library } from '../api/client'
import {
  buildSyncBody,
  createChatSession,
  deleteChatSession,
  getChatSession,
  listChatSessions,
  mapDetailToStored,
  putChatSession,
  quotaMessage,
  QUOTA_MESSAGE,
} from '../api/chatSessions'
import AnswerCard from '../components/chat/AnswerCard.vue'
import EvidencePane from '../components/chat/EvidencePane.vue'
import SourceDrawer from '../components/chat/SourceDrawer.vue'
import {
  ChatHttpError,
  compare,
  emptyAnswer,
  liveTrace,
  activeSessionKey,
  loadStoredSessions,
  migrationKey,
  modes,
  promptsForLibraries,
  query,
  saveStoredSessions,
  type Answer,
  type Citation,
  type Mode,
  type StoredSession,
  type StoredTurn,
} from '../components/chat/chat'
import { useAuth } from '../stores/auth'

const auth = useAuth()
const ownerPid = computed(() => auth.session?.user?.public_id)
let unmounted = false

const kbs = ref<Library[]>([]),
  selected = ref<string[]>([]),
  loading = ref(true),
  loadError = ref('')
const mode = ref<Mode>('agentic'),
  otherMode = ref<Mode>('naive'),
  paired = ref(false)

const sessions = ref<StoredSession[]>([]),
  activeSessionId = ref('')
const question = ref(''),
  busy = ref(false)
const focusedTurnId = ref<number>(),
  focusedAnswerIdx = ref(0),
  activeCite = ref<{ traceId: string; refNo: number }>()
const historyDrawer = ref(false),
  evidenceDrawer = ref(false)

const source = ref<{ answer: Answer; citation: Citation }>(),
  inlineSource = ref<{ answer: Answer; citation: Citation }>(),
  flow = ref<HTMLElement>(),
  follow = ref(true)

const kbOptions = computed(() => kbs.value.map((k) => ({ label: k.name, value: k.public_id })))
const selectedLibs = computed(() => kbs.value.filter((k) => selected.value.includes(k.public_id)))
const selectedDocTotal = computed(() => selectedLibs.value.reduce((sum, k) => sum + k.doc_count, 0))
const isRestrictedViewer = computed(
  () => kbs.value.length > 0 && kbs.value.every((k) => k.my_role === 'viewer'),
)
const suggestedPrompts = computed(() =>
  promptsForLibraries(selectedLibs.value, isRestrictedViewer.value),
)
const otherOptions = computed(() => modes.filter((m) => m.value !== mode.value))

const currentSession = computed(() => sessions.value.find((s) => s.id === activeSessionId.value))
const turns = computed(() => currentSession.value?.turns ?? [])
const hasDualTurn = computed(() => paired.value || turns.value.some((t) => t.answers.length === 2))
const hideDesktopEvidence = computed(() => paired.value)
const inlineSourceOpen = computed(() => !hideDesktopEvidence.value && !!inlineSource.value)

const focusedTurn = computed<StoredTurn | undefined>(() => {
  if (!turns.value.length) return undefined
  return turns.value.find((t) => t.id === focusedTurnId.value) ?? turns.value.at(-1)
})

const totalEvidenceCount = computed(() => {
  const ans = focusedTurn.value?.answers[focusedAnswerIdx.value] ?? focusedTurn.value?.answers[0]
  return ans?.chunks.length ?? 0
})

const pipelineSteps = [
  { no: '01', title: '权限门禁与混合召回', desc: '单层 KB 鉴权 + HNSW 向量与分词全文双路检索' },
  { no: '02', title: '图谱导航与原文水合', desc: 'Wiki/实体关系辅助定位，生成池仅注入活跃原始切片' },
  { no: '03', title: '有界生成与句级验引', desc: '逐句核验引用角标，证据不足时诚实拒答零编造' },
]

const followUpActions = [
  { label: '整理执行清单', suffix: '请基于上述内容整理一份分步核查与执行清单，并标注引用。' },
  { label: '查看限制与风险点', suffix: '请列出与该主题相关的限制条件、错误码或潜在风险点。' },
  { label: '对比配置与阈值', suffix: '请汇总涉及的关键配置参数、默认值或不同环境下的阈值差异。' },
]

let activeController: AbortController | undefined,
  verifyController: AbortController | undefined,
  turnSeq = Date.now(),
  syncingSession = false,
  syncTimer: ReturnType<typeof setTimeout> | undefined

function makeSession(kbPids: string[]): StoredSession {
  return reactive<StoredSession>({
    id: 'ses_' + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2, 6),
    title: '新对话',
    kbPids: [...kbPids],
    mode: mode.value,
    paired: paired.value,
    otherMode: otherMode.value,
    updatedAt: formatClock(new Date()),
    turns: [],
    serverBacked: false,
  })
}

function rehydrateSession(raw: StoredSession): StoredSession {
  return reactive<StoredSession>({
    ...raw,
    turns: raw.turns.map((t) =>
      reactive<StoredTurn>({
        ...t,
        verifying: false,
        verifyFailedTemporary: false,
        answers: t.answers.map((a) => reactive({ ...a })),
      }),
    ),
  })
}

function mergeDetailIntoSession(session: StoredSession, detail: ReturnType<typeof mapDetailToStored>) {
  const prevId = session.id
  session.id = detail.id
  session.title = detail.title
  session.kbPids = detail.kbPids
  session.mode = detail.mode
  session.paired = detail.paired
  session.otherMode = detail.otherMode
  session.updatedAt = detail.updatedAt
  session.revision = detail.revision
  session.serverBacked = true
  session.turns = detail.turns.map((t) =>
    reactive<StoredTurn>({
      ...t,
      verifying: false,
      verifyFailedTemporary: false,
      answers: t.answers.map((a) => reactive({ ...a })),
    }),
  )
  if (activeSessionId.value === prevId) {
    activeSessionId.value = session.id
    if (ownerPid.value) localStorage.setItem(activeSessionKey(ownerPid.value), session.id)
  }
}

async function syncSessionToServer(session: StoredSession) {
  if (busy.value || unmounted || !ownerPid.value) return
  const body = buildSyncBody(session)
  if (!body) return
  try {
    if (!session.serverBacked) {
      const created = await createChatSession(body)
      mergeDetailIntoSession(session, mapDetailToStored(created))
    } else if (session.revision != null) {
      const updated = await putChatSession(session.id, { ...body, revision: session.revision })
      mergeDetailIntoSession(session, mapDetailToStored(updated))
    }
  } catch (e) {
    const quota = quotaMessage(e)
    if (quota) {
      MessagePlugin.warning(quota)
      return
    }
    if (e instanceof ChatHttpError && e.status === 409 && session.serverBacked) {
      try {
        const fresh = await getChatSession(session.id)
        mergeDetailIntoSession(session, mapDetailToStored(fresh))
        MessagePlugin.info('会话已在其他窗口更新，已同步最新内容')
      } catch {
        MessagePlugin.error('会话同步失败，请稍后重试')
      }
      return
    }
    if (!(e instanceof ChatHttpError && e.status === 401)) {
      MessagePlugin.error(e instanceof Error ? e.message : '会话同步失败')
    }
  }
}

function scheduleSync(sessionId?: string) {
  if (syncTimer) clearTimeout(syncTimer)
  syncTimer = setTimeout(() => {
    const target = sessionId ? sessions.value.find((s) => s.id === sessionId) : currentSession.value
    if (target) void syncSessionToServer(target)
  }, 500)
}

function formatClock(d: Date): string {
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}

function persist() {
  if (unmounted || !ownerPid.value) return
  const nonEmpty = sessions.value.filter((s) => s.turns.length > 0)
  saveStoredSessions(ownerPid.value, nonEmpty)
  const cur = currentSession.value
  if (cur && buildSyncBody(cur) && !busy.value) scheduleSync(cur.id)
}

watch(mode, () => {
  if (otherMode.value === mode.value) otherMode.value = otherOptions.value[0].value
  if (currentSession.value && !syncingSession) {
    currentSession.value.mode = mode.value
    persist()
  }
})

watch(paired, (on, prev) => {
  if (!syncingSession && on && !prev && mode.value === 'agentic' && otherMode.value === 'naive') {
    mode.value = 'naive'
    otherMode.value = 'agentic'
  }
  if (on) inlineSource.value = undefined
})

watch([paired, otherMode], () => {
  if (currentSession.value && !syncingSession) {
    currentSession.value.paired = paired.value
    currentSession.value.otherMode = otherMode.value
    persist()
  }
})

watch(selected, (next) => {
  if (syncingSession) return
  source.value = undefined
  inlineSource.value = undefined
  activeCite.value = undefined
  if (!currentSession.value) return
  if (currentSession.value.turns.length === 0) {
    currentSession.value.kbPids = [...next]
    return
  }
  const same =
    next.length === currentSession.value.kbPids.length &&
    next.every((id) => currentSession.value!.kbPids.includes(id))
  if (!same) startNewSession(next)
})

async function verifySession(session: StoredSession) {
  if (session.id !== activeSessionId.value) return
  verifyController?.abort()
  const controller = new AbortController()
  verifyController = controller
  const targets = session.turns.filter((t) => t.answers.some((a) => a.complete && a.trace_id))
  if (!targets.length) return
  await Promise.all(
    targets.map(async (turn) => {
      turn.verifyFailedTemporary = false
      try {
        const traces = await Promise.all(
          turn.answers
            .filter((a) => a.complete && a.trace_id)
            .map(async (a) => ({ answer: a, trace: await liveTrace(a.trace_id, controller.signal) })),
        )
        if (controller.signal.aborted || session.id !== activeSessionId.value) return
        for (const { answer, trace } of traces) {
          answer.citations = trace.citations_json
          const locByChunk = new Map(trace.citations_json.map((c) => [c.chunk_id, c.loc_meta]))
          for (const ch of answer.chunks) {
            const freshLoc = locByChunk.get(ch.chunk_id)
            if (freshLoc) ch.loc_meta = freshLoc
          }
        }
        turn.verifyFailedTemporary = false
      } catch (e) {
        if (controller.signal.aborted || session.id !== activeSessionId.value) return
        if (e instanceof ChatHttpError && [401, 403, 404, 410].includes(e.status)) {
          turn.verifyFailedTemporary = false
          const clearedTraces = new Set(turn.answers.map((a) => a.trace_id))
          turn.answers = []
          turn.error = '引用源文档已变更或权限已调整，历史回答已清除'
          if (source.value && clearedTraces.has(source.value.answer.trace_id)) source.value = undefined
          if (inlineSource.value && clearedTraces.has(inlineSource.value.answer.trace_id))
            inlineSource.value = undefined
          persist()
        } else {
          turn.verifyFailedTemporary = true
        }
      }
    }),
  )
  if (!controller.signal.aborted && session.id === activeSessionId.value) persist()
}

function startNewSession(kbPids = selected.value) {
  if (busy.value) return
  source.value = undefined
  inlineSource.value = undefined
  activeCite.value = undefined
  historyDrawer.value = false
  const emptyExisting = sessions.value.find(
    (s) =>
      s.turns.length === 0 &&
      s.kbPids.length === kbPids.length &&
      s.kbPids.every((id) => kbPids.includes(id)),
  )
  if (emptyExisting) {
    activeSessionId.value = emptyExisting.id
    focusedTurnId.value = undefined
    focusedAnswerIdx.value = 0
    return
  }
  const fresh = makeSession(kbPids)
  sessions.value.unshift(fresh)
  activeSessionId.value = fresh.id
  focusedTurnId.value = undefined
  focusedAnswerIdx.value = 0
}

function selectSession(session: StoredSession) {
  if (busy.value || session.id === activeSessionId.value) {
    historyDrawer.value = false
    return
  }
  syncingSession = true
  activeSessionId.value = session.id
  if (ownerPid.value) localStorage.setItem(activeSessionKey(ownerPid.value), session.id)
  const validKbs = session.kbPids.filter((id) => kbs.value.some((k) => k.public_id === id))
  selected.value = validKbs.length ? validKbs : kbs.value.slice(0, 1).map((k) => k.public_id)
  mode.value = session.mode
  paired.value = session.paired
  otherMode.value = session.otherMode === session.mode ? otherOptions.value[0].value : session.otherMode
  source.value = undefined
  inlineSource.value = undefined
  activeCite.value = undefined
  focusedTurnId.value = session.turns.at(-1)?.id
  focusedAnswerIdx.value = 0
  historyDrawer.value = false
  nextTick(() => {
    syncingSession = false
  })
  void verifySession(session)
}

function removeSession(id: string) {
  if (busy.value) return
  const idx = sessions.value.findIndex((s) => s.id === id)
  if (idx < 0) return
  const removed = sessions.value[idx]
  sessions.value.splice(idx, 1)
  if (removed.serverBacked) void deleteChatSession(removed.id).catch(() => MessagePlugin.error('删除会话失败'))
  persist()
  if (activeSessionId.value === id) {
    if (sessions.value.length) selectSession(sessions.value[0])
    else startNewSession(selected.value)
  }
}

async function migrateLocalToServer(allowedIds: Set<string>, serverTotal: number) {
  const pid = ownerPid.value
  if (!pid || localStorage.getItem(migrationKey(pid))) return
  const local = loadStoredSessions(pid)
    .map((s) => ({
      ...s,
      kbPids: s.kbPids.filter((id) => allowedIds.has(id)),
    }))
    .filter((s) => s.kbPids.length > 0 && s.turns.length > 0)
  if (!local.length || serverTotal > 0) {
    localStorage.setItem(migrationKey(pid), '1')
    return
  }
  for (const raw of local) {
    const body = buildSyncBody(raw)
    if (!body) continue
    try {
      await createChatSession(body)
    } catch (e) {
      if (quotaMessage(e)) {
        MessagePlugin.warning(QUOTA_MESSAGE)
        break
      }
    }
  }
  localStorage.setItem(migrationKey(pid), '1')
}

async function loadLibraries() {
  loading.value = true
  loadError.value = ''
  try {
    kbs.value = await libraries()
    const allowedIds = new Set(kbs.value.map((k) => k.public_id))
    const defaultKbs = kbs.value.slice(0, 1).map((k) => k.public_id)
    let remote = await listChatSessions(true)
    await migrateLocalToServer(allowedIds, remote.total)
    remote = await listChatSessions(true)
    const restored = remote.items
      .map((d) => mapDetailToStored(d))
      .map((s) => ({
        ...s,
        kbPids: s.kbPids.filter((id) => allowedIds.has(id)),
      }))
      .filter((s) => s.kbPids.length > 0 && s.turns.length > 0)
      .map((s) => rehydrateSession(s))

    syncingSession = true
    selected.value = defaultKbs
    const fresh = makeSession(defaultKbs)
    sessions.value = [fresh, ...restored]
    const savedActive = ownerPid.value ? localStorage.getItem(activeSessionKey(ownerPid.value)) : null
    const pick =
      (savedActive && sessions.value.find((s) => s.id === savedActive)) ||
      restored[0] ||
      fresh
    activeSessionId.value = pick.id
    if (pick !== fresh) selectSession(pick)
    else {
      nextTick(() => {
        syncingSession = false
      })
    }
  } catch (e) {
    loadError.value = errorMessage(e)
  } finally {
    loading.value = false
  }
}

function handleViewportResize() {
  if (inlineSource.value && window.innerWidth < 1180) {
    source.value = inlineSource.value
    inlineSource.value = undefined
  }
}

onMounted(() => {
  window.addEventListener('resize', handleViewportResize)
  void loadLibraries()
})
onBeforeUnmount(() => {
  unmounted = true
  if (syncTimer) clearTimeout(syncTimer)
  window.removeEventListener('resize', handleViewportResize)
  activeController?.abort()
  verifyController?.abort()
})

function invalidate(turn: StoredTurn, message: string) {
  turn.answers = []
  turn.error = message
  source.value = undefined
  inlineSource.value = undefined
  persist()
}

function invalidateSource(message: string) {
  const targetTrace = source.value?.answer.trace_id || inlineSource.value?.answer.trace_id
  const turn = turns.value.find((t) => t.answers.some((a) => a.trace_id === targetTrace))
  if (turn) invalidate(turn, message)
}

function invalidateByTrace(traceId: string, message: string) {
  const turn = turns.value.find((t) => t.answers.some((a) => a.trace_id === traceId))
  if (turn) invalidate(turn, message)
}

function openCitation(
  answer: Answer,
  citation: Citation,
  turnId?: number,
  ansIdx = 0,
  forceDrawer = false,
) {
  if (turnId != null) focusedTurnId.value = turnId
  focusedAnswerIdx.value = ansIdx
  activeCite.value = { traceId: answer.trace_id, refNo: citation.ref_no }
  if (!forceDrawer && !hideDesktopEvidence.value && window.innerWidth >= 1180) {
    source.value = undefined
    inlineSource.value = { answer, citation }
  } else {
    source.value = { answer, citation }
  }
}

function focusCardEvidence(turnId: number, ansIdx: number) {
  focusedTurnId.value = turnId
  focusedAnswerIdx.value = ansIdx
  inlineSource.value = undefined
  if (hideDesktopEvidence.value || window.innerWidth < 1180) {
    evidenceDrawer.value = true
  }
}

function kbSummaryLabel(kbPids: string[]): string {
  const names = kbPids
    .map((id) => kbs.value.find((k) => k.public_id === id)?.name)
    .filter((n): n is string => !!n)
  if (!names.length) return '未选知识库'
  return names.length === 1 ? names[0] : `${names[0]} 等 ${names.length} 库`
}

async function askQuestion(rawText?: string) {
  const text = (rawText ?? question.value).trim()
  if (busy.value || !text || !selected.value.length) return
  if (!currentSession.value) startNewSession(selected.value)
  const session = currentSession.value!
  if (session.turns.length === 0) {
    session.title = text.length > 26 ? text.slice(0, 26) + '…' : text
    session.kbPids = [...selected.value]
  }
  const existingIdx = sessions.value.findIndex((s) => s.id === session.id)
  if (existingIdx > 0) {
    sessions.value.splice(existingIdx, 1)
    sessions.value.unshift(session)
  }
  session.updatedAt = formatClock(new Date())

  const turn = reactive<StoredTurn>({
    id: ++turnSeq,
    question: text,
    answers: [emptyAnswer(mode.value)],
    error: '',
    verifying: false,
  })
  if (paired.value) turn.answers.push(emptyAnswer(otherMode.value))
  session.turns.push(turn)
  focusedTurnId.value = turn.id
  focusedAnswerIdx.value = 0
  activeCite.value = undefined
  if (rawText === undefined) question.value = ''
  source.value = undefined
  inlineSource.value = undefined
  busy.value = true
  follow.value = true

  const controller = new AbortController()
  activeController = controller
  const body = { query: text, kb_pids: [...selected.value], strict_cite_check: true }
  try {
    if (paired.value) {
      turn.answers = await compare({ ...body, modes: [mode.value, otherMode.value] }, controller.signal)
    } else {
      await query({ ...body, mode: mode.value }, turn.answers[0], controller.signal)
    }
    session.updatedAt = formatClock(new Date())
    persist()
  } catch (e) {
    invalidate(turn, controller.signal.aborted ? '本次回答已停止' : errorMessage(e))
  } finally {
    busy.value = false
    activeController = undefined
  }
}

function askFollowUp(baseQuestion: string, suffix: string) {
  if (busy.value || !selected.value.length) return
  void askQuestion(`针对「${baseQuestion}」，${suffix}`)
}

function trackScroll() {
  const el = flow.value
  if (el) follow.value = el.scrollHeight - el.scrollTop - el.clientHeight < 72
}

watch(
  () =>
    turns.value
      .at(-1)
      ?.answers.map((a) => a.answer.length + Number(a.complete) + a.chunks.length)
      .join(':'),
  async () => {
    await nextTick()
    if (follow.value && flow.value) flow.value.scrollTop = flow.value.scrollHeight
  },
)

function clearTurns() {
  if (busy.value || !currentSession.value) return
  const session = currentSession.value
  if (session.serverBacked) {
    const sid = session.id
    void deleteChatSession(sid)
      .catch(() => MessagePlugin.error('清空会话失败'))
      .finally(() => {
        session.serverBacked = false
        session.revision = undefined
      })
  }
  session.turns = []
  session.title = '新对话'
  focusedTurnId.value = undefined
  focusedAnswerIdx.value = 0
  activeCite.value = undefined
  source.value = undefined
  inlineSource.value = undefined
  persist()
}

function sendOnEnter(_value: string | number, context: { e: KeyboardEvent }) {
  const e = context.e
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
    e.preventDefault()
    void askQuestion()
  }
}

function canShowFollowUps(turn: StoredTurn, isLast: boolean): boolean {
  if (!isLast || busy.value || turn.answers.length !== 1) return false
  const ans = turn.answers[0]
  return ans.complete && !ans.refused && ans.citations.length > 0
}
</script>
<template>
  <section class="page-shell chat-page" :class="{ 'dual-active': hideDesktopEvidence }">
    <header class="top-bar chat-bar">
      <div class="top-bar-left">
        <button
          type="button"
          class="aux-btn mobile-history-btn"
          aria-label="打开最近对话"
          @click="historyDrawer = true"
        >
          <HistoryIcon />
        </button>
        <h1>智能问答</h1>
        <span v-if="isRestrictedViewer" class="acl-scope-pill" title="当前身份仅授权以下知识库，未授权机密库已物理隔离">
          <i class="acl-dot"></i>受限视角 · 仅授权 {{ kbs.length }} 库
        </span>
        <span v-else-if="!loading && selected.length" class="service-pill">
          <i class="service-dot"></i>检索在线
        </span>
        <t-select
          v-model="selected"
          multiple
          :min-collapsed-num="1"
          :options="kbOptions"
          :loading="loading"
          :disabled="busy"
          class="kb-select"
          aria-label="选择知识库"
          placeholder="选择知识库"
        />
      </div>
      <div class="top-bar-right controls" :class="{ comparing: paired }">
        <t-select
          v-model="mode"
          :options="[...modes]"
          :disabled="busy"
          class="mode-select"
          aria-label="回答模式"
        />
        <div class="compare-switch">
          <t-switch v-model="paired" size="small" :disabled="busy" aria-label="双路对比" />
          <span>双路对比</span>
        </div>
        <t-select
          v-if="paired"
          v-model="otherMode"
          :options="otherOptions"
          :disabled="busy"
          class="mode-select"
          aria-label="对比模式"
        />
        <button
          type="button"
          class="aux-btn evidence-drawer-btn"
          :class="{ visible: hideDesktopEvidence, has: totalEvidenceCount > 0 }"
          aria-label="打开证据工作区"
          @click="evidenceDrawer = true"
        >
          <LayersIcon />
          <span>证据</span>
          <b v-if="totalEvidenceCount">{{ totalEvidenceCount }}</b>
        </button>
        <t-button
          v-if="turns.length"
          variant="outline"
          theme="default"
          :disabled="busy"
          @click="clearTurns"
        >
          <template #icon><ClearIcon /></template>
          清空对话
        </t-button>
        <t-button
          v-if="!paired"
          theme="primary"
          class="new-chat-top-btn"
          :disabled="busy"
          @click="startNewSession(selected)"
        >
          <template #icon><AddIcon /></template>
          新建对话
        </t-button>
      </div>
    </header>

    <div class="chat-workbench" :class="{ 'dual-mode': hideDesktopEvidence, 'source-open': inlineSourceOpen }">
      <aside class="session-rail" aria-label="最近对话">
        <div class="rail-head">
          <span>最近对话</span>
          <button
            type="button"
            class="rail-new-btn"
            :disabled="busy"
            @click="startNewSession(selected)"
          >
            <AddIcon />新建
          </button>
        </div>
        <div class="session-list">
          <div
            v-for="item in sessions"
            :key="item.id"
            class="session-item"
            :class="{ active: item.id === activeSessionId }"
          >
            <button type="button" class="session-select" @click="selectSession(item)">
              <strong :title="item.title">{{ item.title }}</strong>
              <small>
                <span>{{ kbSummaryLabel(item.kbPids) }}</span>
                <em>{{ item.turns.length ? item.turns.length + ' 轮 · ' + item.updatedAt : '待提问' }}</em>
              </small>
            </button>
            <button
              v-if="sessions.length > 1 || item.turns.length > 0"
              type="button"
              class="session-del"
              :aria-label="'删除对话 ' + item.title"
              :disabled="busy"
              @click.stop="removeSession(item.id)"
            >
              <DeleteIcon />
            </button>
          </div>
        </div>
        <footer class="rail-foot">
          <div>
            <span>已选知识库</span>
            <strong>{{ selected.length }}</strong>
          </div>
          <div>
            <span>可检索文档</span>
            <strong>{{ selectedDocTotal }}</strong>
          </div>
        </footer>
      </aside>

      <div class="chat-main">
        <div ref="flow" class="conversation" @scroll="trackScroll">
          <div class="thread" :class="{ wide: hasDualTurn }">
            <div v-if="loadError" class="error-banner" role="alert">
              {{ loadError }}
              <button class="link" @click="loadLibraries">重试</button>
            </div>

            <div v-if="!turns.length && !loadError" class="welcome-stage">
              <div class="welcome-hero">
                <span class="chat-icon"><ChatIcon /></span>
                <h2>向知识库提问</h2>
                <p v-if="!loading && !kbs.length">
                  先在
                  <RouterLink to="/kbs">知识库</RouterLink>
                  中添加文档，再从这里发起可溯源问答。
                </p>
                <p v-else>
                  选择一个典型场景问题或直接输入提问，每条结论均绑定活跃原文切片支持逐句核验。
                </p>
              </div>

              <div v-if="kbs.length" class="prompt-grid" aria-label="推荐问题示例">
                <button
                  v-for="item in suggestedPrompts"
                  :key="item.title"
                  type="button"
                  class="prompt-card"
                  :disabled="busy || !selected.length"
                  @click="askQuestion(item.title)"
                >
                  <span class="prompt-tag"><SearchIcon />{{ item.tag }}</span>
                  <strong>{{ item.title }}</strong>
                  <small>{{ item.hint }}</small>
                </button>
              </div>

              <ol v-if="kbs.length" class="rag-steps" aria-label="知识检索与验引阶段">
                <li v-for="step in pipelineSteps" :key="step.no">
                  <div class="step-top">
                    <span class="step-no">{{ step.no }}</span>
                    <strong>{{ step.title }}</strong>
                  </div>
                  <p>{{ step.desc }}</p>
                </li>
              </ol>
            </div>

            <section
              v-for="(turn, idx) in turns"
              :key="turn.id"
              class="turn"
              @click="focusedTurnId = turn.id"
            >
              <h2 class="question">{{ turn.question }}</h2>
              <p v-if="turn.error" class="turn-alert" role="alert">{{ turn.error }}</p>
              <p v-else-if="turn.verifyFailedTemporary" class="verifying-banner" role="status">
                <CheckCircleIcon />
                <span>引用权限核验暂时失败，当前展示为缓存内容</span>
                <button
                  v-if="currentSession"
                  type="button"
                  class="link"
                  @click.stop="verifySession(currentSession)"
                >
                  重试核验
                </button>
              </p>
              <template v-if="turn.answers.length">
                <div class="results" :class="{ paired: turn.answers.length === 2 }">
                  <AnswerCard
                    v-for="(a, aIdx) in turn.answers"
                    :key="a.mode"
                    :result="a"
                    :focused="focusedTurn?.id === turn.id && focusedAnswerIdx === aIdx"
                    :active-ref-no="activeCite?.traceId === a.trace_id ? activeCite.refNo : undefined"
                    @source="(citation) => openCitation(a, citation, turn.id, aIdx)"
                    @inspect="focusCardEvidence(turn.id, aIdx)"
                    @invalid="(message) => invalidate(turn, message)"
                  />
                </div>
                <div v-if="canShowFollowUps(turn, idx === turns.length - 1)" class="followup-bar">
                  <span>继续追问</span>
                  <button
                    v-for="act in followUpActions"
                    :key="act.label"
                    type="button"
                    class="followup-chip"
                    @click.stop="askFollowUp(turn.question, act.suffix)"
                  >
                    {{ act.label }}
                  </button>
                </div>
              </template>
            </section>
          </div>
        </div>

        <form class="composer" @submit.prevent="askQuestion()">
          <div class="compose-inner">
            <t-textarea
              v-model="question"
              class="composer-input"
              aria-label="问题"
              placeholder="输入问题，Enter 发送，Shift + Enter 换行"
              :maxlength="4000"
              :autosize="{ minRows: 2, maxRows: 5 }"
              @keydown="sendOnEnter"
            />
            <t-button
              v-if="busy"
              type="button"
              variant="outline"
              theme="default"
              class="send-btn"
              @click="activeController?.abort()"
            >
              停止
            </t-button>
            <t-button
              v-else
              type="submit"
              theme="primary"
              class="send-btn"
              :disabled="!question.trim() || !selected.length"
            >
              <template #icon><SendIcon /></template>
              发送
            </t-button>
          </div>
        </form>
      </div>

      <EvidencePane
        v-if="!hideDesktopEvidence"
        class="desktop-evidence"
        :question="focusedTurn?.question"
        :answers="focusedTurn?.answers ?? []"
        v-model:answer-index="focusedAnswerIdx"
        :doc-total="selectedDocTotal"
        :active-cite="activeCite"
        :inline-source="inlineSource"
        @open-source="({ answer, citation }) => openCitation(answer, citation, focusedTurn?.id, focusedAnswerIdx)"
        @expand-source="({ answer, citation }) => openCitation(answer, citation, focusedTurn?.id, focusedAnswerIdx, true)"
        @clear-source="inlineSource = undefined"
        @invalid="({ traceId, message }) => invalidateByTrace(traceId, message)"
      />
    </div>

    <t-drawer
      v-model:visible="historyDrawer"
      placement="left"
      size="min(300px, 86vw)"
      header="最近对话"
      :close-btn="true"
      :footer="false"
    >
      <div class="drawer-sessions">
        <t-button block theme="primary" :disabled="busy" @click="startNewSession(selected)">
          <template #icon><AddIcon /></template>新建对话
        </t-button>
        <div
          v-for="item in sessions"
          :key="item.id"
          class="session-item"
          :class="{ active: item.id === activeSessionId }"
        >
          <button type="button" class="session-select" @click="selectSession(item)">
            <strong>{{ item.title }}</strong>
            <small>
              <span>{{ kbSummaryLabel(item.kbPids) }}</span>
              <em>{{ item.turns.length ? item.turns.length + ' 轮 · ' + item.updatedAt : '待提问' }}</em>
            </small>
          </button>
          <button
            v-if="sessions.length > 1 || item.turns.length > 0"
            type="button"
            class="session-del"
            :aria-label="'删除对话 ' + item.title"
            :disabled="busy"
            @click.stop="removeSession(item.id)"
          >
            <DeleteIcon />
          </button>
        </div>
      </div>
    </t-drawer>

    <t-drawer
      v-model:visible="evidenceDrawer"
      placement="right"
      size="min(380px, 92vw)"
      :header="false"
      :close-btn="false"
      :footer="false"
    >
      <EvidencePane
        class="drawer-evidence-pane"
        closable
        :question="focusedTurn?.question"
        :answers="focusedTurn?.answers ?? []"
        v-model:answer-index="focusedAnswerIdx"
        :doc-total="selectedDocTotal"
        :active-cite="activeCite"
        @close="evidenceDrawer = false"
        @open-source="({ answer, citation }) => { evidenceDrawer = false; openCitation(answer, citation, focusedTurn?.id, focusedAnswerIdx) }"
        @invalid="({ traceId, message }) => { evidenceDrawer = false; invalidateByTrace(traceId, message) }"
      />
    </t-drawer>

    <SourceDrawer
      v-if="source"
      :key="source.answer.trace_id + ':' + source.citation.ref_no"
      :answer="source.answer"
      :citation="source.citation"
      @close="source = undefined"
      @invalid="invalidateSource"
    />
  </section>
</template>
<style scoped>
.chat-page {
  height: 100dvh;
  min-height: 0;
  overflow: hidden;
}
.chat-bar {
  flex-shrink: 0;
  padding: 0 20px;
}
.chat-bar .top-bar-left h1 {
  flex-shrink: 0;
}
.service-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 2px 9px;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 600;
  background: var(--emerald-soft);
  color: var(--emerald);
  border: 1px solid color-mix(in srgb, var(--emerald) 38%, transparent);
  white-space: nowrap;
}
.service-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--emerald);
}
.acl-scope-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 2px 9px;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 600;
  background: var(--indigo-soft);
  color: var(--indigo);
  border: 1px solid color-mix(in srgb, var(--indigo) 38%, transparent);
  white-space: nowrap;
}
.acl-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--indigo);
}
.kb-select {
  width: clamp(150px, 17vw, 270px);
}
.controls {
  gap: 8px;
  flex-wrap: wrap;
}
.mode-select {
  width: 134px;
}
.compare-switch {
  display: flex;
  align-items: center;
  gap: 6px;
  white-space: nowrap;
  font-size: 13px;
  color: var(--secondary);
}
.aux-btn {
  display: none;
  align-items: center;
  gap: 5px;
  height: 32px;
  padding: 0 10px;
  border-radius: 8px;
  border: 1px solid var(--line);
  background: var(--surface);
  color: var(--secondary);
  font-size: 12.5px;
  font-weight: 550;
}
.aux-btn:hover {
  background: var(--raised);
  color: var(--ink);
}
.aux-btn.has {
  border-color: color-mix(in srgb, var(--emerald) 42%, transparent);
  color: var(--emerald);
  background: var(--emerald-soft);
}
.aux-btn b {
  font-size: 11px;
  padding: 0 5px;
  border-radius: 999px;
  background: var(--surface);
}
.evidence-drawer-btn.visible {
  display: inline-flex;
}

/* 3-Column Workbench */
.chat-workbench {
  flex: 1;
  min-height: 0;
  display: grid;
  grid-template-columns: 224px minmax(0, 1fr) 312px;
  transition: grid-template-columns 0.18s ease;
}
.chat-workbench.source-open {
  grid-template-columns: 204px minmax(0, 1fr) clamp(410px, 37vw, 540px);
}
.chat-workbench.dual-mode {
  grid-template-columns: 212px minmax(0, 1fr);
}

/* Left Session Rail */
.session-rail {
  display: flex;
  flex-direction: column;
  min-height: 0;
  background: var(--rail);
  border-right: 1px solid var(--line);
}
.rail-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 13px 14px 10px;
  border-bottom: 1px solid var(--line-subtle);
}
.rail-head span {
  font-size: 12px;
  font-weight: 650;
  color: var(--secondary);
}
.rail-new-btn {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 3px 8px;
  border-radius: 6px;
  border: 1px solid var(--line);
  background: var(--surface);
  color: var(--ink);
  font-size: 12px;
  font-weight: 550;
}
.rail-new-btn:hover:not(:disabled) {
  border-color: var(--emerald);
  color: var(--emerald);
}
.session-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 8px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.session-item {
  position: relative;
  display: flex;
  align-items: center;
  border-radius: 9px;
  border: 1px solid transparent;
  transition: background 0.14s, border-color 0.14s;
}
.session-item:hover {
  background: var(--raised);
}
.session-item.active {
  background: var(--surface);
  border-color: color-mix(in srgb, var(--emerald) 38%, var(--line));
}
.session-select {
  flex: 1;
  min-width: 0;
  border: 0;
  background: transparent;
  padding: 9px 28px 9px 10px;
  text-align: left;
  display: grid;
  gap: 4px;
}
.session-select strong {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.session-select small {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  font-size: 11px;
  color: var(--muted);
}
.session-select small span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.session-select small em {
  font-style: normal;
  flex: none;
}
.session-del {
  position: absolute;
  right: 5px;
  top: 50%;
  transform: translateY(-50%);
  width: 22px;
  height: 22px;
  display: grid;
  place-items: center;
  border: 0;
  border-radius: 5px;
  background: transparent;
  color: var(--muted);
  opacity: 0;
  transition: opacity 0.14s, color 0.14s, background 0.14s;
}
.session-item:hover .session-del,
.session-item.active .session-del,
.session-del:focus-visible {
  opacity: 1;
}
@media (hover: none) {
  .session-del {
    opacity: 0.78;
  }
}
.session-del:hover:not(:disabled) {
  color: var(--rose);
  background: var(--rose-soft);
}
.rail-foot {
  padding: 10px 14px;
  border-top: 1px solid var(--line);
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
  background: var(--surface);
}
.rail-foot span {
  display: block;
  font-size: 11px;
  color: var(--muted);
}
.rail-foot strong {
  font-size: 15px;
  font-weight: 650;
  color: var(--ink);
}

/* Center Chat Stage */
.chat-main {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
}
.conversation {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 16px 24px;
  display: flex;
  flex-direction: column;
}
.thread,
.compose-inner {
  width: min(100%, 820px);
  margin: 0 auto;
}
.thread {
  flex: 1;
  display: flex;
  flex-direction: column;
}
.thread.wide {
  width: min(100%, 1120px);
}

/* Rich Empty State */
.welcome-stage {
  width: 100%;
  max-width: 720px;
  margin: auto;
  padding: 4px 0;
  display: grid;
  gap: 14px;
}
.welcome-hero {
  text-align: center;
  display: grid;
  justify-items: center;
  gap: 4px;
}
.welcome-hero h2 {
  font-size: 20px;
  font-weight: 680;
  letter-spacing: -0.02em;
  color: var(--ink);
  margin-top: 2px;
}
.welcome-hero p {
  font-size: 12.5px;
  color: var(--secondary);
  max-width: 520px;
  text-wrap: balance;
}
.welcome-hero a {
  color: var(--accent);
  font-weight: 600;
}
.chat-icon {
  display: inline-grid;
  place-items: center;
  width: 40px;
  height: 40px;
  border-radius: 11px;
  background: var(--emerald-soft);
  border: 1px solid color-mix(in srgb, var(--emerald) 38%, transparent);
  font-size: 20px;
  color: var(--emerald);
}
.prompt-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}
.prompt-card {
  padding: 11px 14px;
  border-radius: 11px;
  border: 1px solid var(--line);
  background: var(--surface);
  text-align: left;
  display: grid;
  gap: 5px;
  transition: border-color 0.15s, background 0.15s;
}
.prompt-card:hover:not(:disabled) {
  border-color: color-mix(in srgb, var(--emerald) 48%, var(--line-strong));
  background: var(--quiet);
}
.prompt-tag {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  width: fit-content;
  font-size: 11px;
  font-weight: 600;
  padding: 1px 7px;
  border-radius: 5px;
  background: var(--emerald-soft);
  color: var(--emerald);
}
.prompt-card strong {
  font-size: 13.5px;
  font-weight: 620;
  line-height: 1.45;
  color: var(--ink);
}
.prompt-card small {
  font-size: 11.5px;
  color: var(--muted);
}
.rag-steps {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
}
.rag-steps li {
  padding: 11px 13px;
  border-radius: 10px;
  background: var(--quiet);
  border: 1px solid var(--line-subtle);
  display: grid;
  gap: 4px;
}
.step-top {
  display: flex;
  align-items: center;
  gap: 6px;
}
.step-no {
  font-size: 10.5px;
  font-weight: 700;
  padding: 1px 5px;
  border-radius: 4px;
  background: var(--surface);
  border: 1px solid var(--line);
  color: var(--emerald);
}
.step-top strong {
  font-size: 12.5px;
  font-weight: 640;
  color: var(--ink);
}
.rag-steps p {
  font-size: 11.5px;
  line-height: 1.5;
  color: var(--muted);
}

/* Conversation Turns */
.turn {
  margin-bottom: 22px;
}
.question {
  width: fit-content;
  max-width: 90%;
  margin: 0 0 12px auto;
  font-size: 14.5px;
  font-weight: 560;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  padding: 10px 15px;
  border-radius: 12px;
  background: var(--raised);
  border: 1px solid var(--line);
  color: var(--ink);
}
.verifying-banner {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 12px 14px;
  border-radius: 10px;
  background: var(--quiet);
  border: 1px solid var(--line);
  color: var(--secondary);
  font-size: 13px;
}
.results {
  display: grid;
  gap: 14px;
}
.paired {
  grid-template-columns: repeat(2, minmax(0, 1fr));
}
.followup-bar {
  margin-top: 9px;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 7px;
}
.followup-bar span {
  font-size: 11.5px;
  color: var(--muted);
}
.followup-chip {
  padding: 3px 10px;
  border-radius: 999px;
  border: 1px solid var(--line);
  background: var(--surface);
  color: var(--secondary);
  font-size: 12px;
  font-weight: 500;
  transition: border-color 0.14s, color 0.14s, background 0.14s;
}
.followup-chip:hover {
  border-color: var(--emerald);
  color: var(--emerald);
  background: var(--emerald-soft);
}

/* Composer */
.composer {
  padding: 8px 24px 16px;
  flex-shrink: 0;
}
.compose-inner {
  display: flex;
  align-items: flex-end;
  gap: 12px;
  background: var(--surface);
  border: 1px solid var(--line-strong);
  border-radius: 14px;
  padding: 10px 12px 10px 16px;
  box-shadow: var(--shadow-sm);
  transition: border-color 0.16s ease;
}
.compose-inner:focus-within {
  border-color: var(--emerald);
}
.composer-input {
  flex: 1;
  min-width: 0;
}
.composer-input :deep(.t-textarea__inner) {
  max-height: 140px;
  resize: none;
  border: 0;
  box-shadow: none;
  outline: none;
  padding: 5px 0;
  background: transparent;
  color: var(--ink);
  font: inherit;
  line-height: 1.6;
}
.composer-input :deep(.t-textarea__inner::placeholder) {
  color: var(--muted);
}
.send-btn {
  height: 36px;
  border-radius: 9px;
  padding: 0 16px;
  flex-shrink: 0;
}
.send-btn:disabled {
  background: var(--raised) !important;
  border-color: var(--raised) !important;
  color: var(--muted) !important;
  opacity: 1 !important;
}
.turn-alert {
  padding: 12px 14px;
  background: var(--rose-soft);
  color: var(--rose);
  border: 1px solid color-mix(in srgb, var(--rose) 35%, transparent);
  border-radius: 8px;
  font-size: 13px;
}

.drawer-sessions {
  display: grid;
  gap: 8px;
}
.drawer-evidence-pane {
  border-left: 0;
}

@media (max-width: 1340px) {
  .chat-workbench.dual-mode,
  .chat-workbench.source-open {
    grid-template-columns: minmax(0, 1fr);
  }
  .chat-workbench.source-open {
    grid-template-columns: minmax(0, 1fr) clamp(380px, 42vw, 480px);
  }
  .chat-workbench.dual-mode .session-rail,
  .chat-workbench.source-open .session-rail {
    display: none;
  }
  .chat-page.dual-active .mobile-history-btn {
    display: inline-flex;
  }
  .service-pill {
    display: none;
  }
}

@media (max-width: 1179px) {
  .chat-workbench,
  .chat-workbench.dual-mode,
  .chat-workbench.source-open {
    grid-template-columns: minmax(0, 1fr);
  }
  .session-rail,
  .desktop-evidence,
  .service-pill,
  .new-chat-top-btn {
    display: none;
  }
  .mobile-history-btn,
  .evidence-drawer-btn {
    display: inline-flex;
  }
}

@media (max-width: 1050px) {
  .chat-bar {
    height: auto;
    min-height: 60px;
    gap: 8px;
    flex-wrap: wrap;
    padding-block: 10px;
  }
}

@media (max-width: 767px) {
  .chat-page {
    height: calc(100dvh - 60px);
  }
  .chat-bar {
    position: static;
    padding-inline: 14px;
  }
  .conversation {
    padding: 16px 14px;
  }
  .composer {
    padding: 8px 14px 14px;
  }
  .prompt-grid,
  .rag-steps,
  .paired {
    grid-template-columns: minmax(0, 1fr);
  }
  .chat-bar .top-bar-left,
  .controls {
    width: 100%;
  }
  .controls {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
  }
  .controls .mode-select {
    flex: 1;
    min-width: 120px;
  }
  .compare-switch {
    min-height: 32px;
  }
  .paired :deep(.answer-card) {
    padding: 12px;
  }
  .kb-select {
    flex: 1;
    min-width: 0;
  }
}
</style>
