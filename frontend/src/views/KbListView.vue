<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import {
  Button as TButton,
  Dialog as TDialog,
  Input as TInput,
  Select as TSelect,
  Switch as TSwitch,
} from 'tdesign-vue-next'
import {
  canManage,
  createLibrary,
  editLibrary,
  errorMessage,
  libraries,
  members,
  removeMember,
  roles,
  setMember,
} from '../api/client'
import {
  AddIcon,
  FolderOpenIcon,
  SearchIcon,
  SettingIcon,
  UsergroupIcon,
} from 'tdesign-icons-vue-next'
import type { Library, Role } from '../api/client'
import type { components } from '../types/api'
const memberRoleOptions = (['viewer', 'editor', 'admin'] as const).map(value => ({
  value,
  label: roles[value],
}))
const rows = ref<Library[]>([]),
  search = ref(''),
  loading = ref(true),
  error = ref('')
const matches = computed(() =>
  rows.value.filter((k) =>
    (k.name + ' ' + k.description).toLowerCase().includes(search.value.trim().toLowerCase()),
  ),
)
const selected = ref<Library>(),
  panel = ref<'' | 'edit' | 'members'>(''),
  busy = ref(false),
  feedback = ref('')
const form = reactive({ name: '', description: '', enable_graph: false, enable_wiki: false })
const people = ref<components['schemas']['MemberInfo'][]>([]),
  page = ref(1),
  total = ref(0)
const email = ref(''),
  role = ref<Role>('viewer')
const roleMenuOpen = ref(false)
const activeRoleIndex = ref(-1)
const roleOptions = computed(() => memberRoleOptions.map((option, index) => ({
  ...option,
  class: { 'member-role-active': index === activeRoleIndex.value },
})))
function handleRoleKeydown(event: KeyboardEvent) {
  if (event.key === 'Tab') roleMenuOpen.value = false
  if (busy.value || !['Enter', ' ', 'ArrowDown', 'ArrowUp'].includes(event.key)) return
  event.preventDefault()
  event.stopPropagation()
  if (!roleMenuOpen.value || activeRoleIndex.value < 0) {
    activeRoleIndex.value = memberRoleOptions.findIndex(option => option.value === role.value)
  }
  if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    const step = event.key === 'ArrowDown' ? 1 : -1
    const count = memberRoleOptions.length
    activeRoleIndex.value = (activeRoleIndex.value + step + count) % count
    roleMenuOpen.value = true
  } else if (roleMenuOpen.value) {
    role.value = memberRoleOptions[activeRoleIndex.value].value
    roleMenuOpen.value = false
  } else {
    roleMenuOpen.value = true
  }
}
async function refresh() {
  loading.value = true
  error.value = ''
  try {
    rows.value = await libraries()
  } catch (e) {
    rows.value = []
    error.value = errorMessage(e)
  } finally {
    loading.value = false
  }
}
onMounted(refresh)
function edit(k?: Library) {
  selected.value = k
  feedback.value = ''
  Object.assign(form, {
    name: k?.name || '',
    description: k?.description || '',
    enable_graph: !!k?.enable_graph,
    enable_wiki: !!k?.enable_wiki,
  })
  panel.value = 'edit'
}
async function save() {
  if (busy.value || !form.name.trim()) return
  busy.value = true
  feedback.value = ''
  try {
    const payload = { ...form, name: form.name.trim() }
    if (selected.value) await editLibrary(selected.value.public_id, payload)
    else await createLibrary(payload)
    panel.value = ''
    await refresh()
  } catch (e) {
    feedback.value = errorMessage(e)
  } finally {
    busy.value = false
  }
}
async function readPeople(n: number) {
  const data = await members(selected.value!.public_id, n)
  if (!data.items.length && n > 1) return readPeople(n - 1)
  people.value = data.items
  page.value = data.page
  total.value = data.total
}
async function memberAction(work: () => Promise<unknown>) {
  if (busy.value) return
  busy.value = true
  feedback.value = ''
  try {
    await work()
  } catch (e) {
    people.value = []
    feedback.value = errorMessage(e)
  } finally {
    busy.value = false
  }
}
function openMembers(k: Library) {
  selected.value = k
  people.value = []
  page.value = 1
  total.value = 0
  email.value = ''
  role.value = 'viewer'
  roleMenuOpen.value = false
  panel.value = 'members'
  memberAction(() => readPeople(1))
}
function editMember(member: components['schemas']['MemberInfo']) {
  email.value = member.email
  role.value = member.role
}
function writeMember() {
  memberAction(async () => {
    await setMember(selected.value!.public_id, { email: email.value.trim(), role: role.value })
    email.value = ''
    await refresh()
    selected.value = rows.value.find((k) => k.public_id === selected.value?.public_id)
    if (selected.value && canManage(selected.value.my_role)) await readPeople(1)
    else panel.value = ''
  })
}
const removingEmail = ref('')
function dropMember(target: string) {
  removingEmail.value = target
}
function confirmDropMember() {
  const target = removingEmail.value
  if (!target) return
  removingEmail.value = ''
  memberAction(async () => {
    await removeMember(selected.value!.public_id, target)
    await refresh()
    const k = rows.value.find((item) => item.public_id === selected.value?.public_id)
    if (k && canManage(k.my_role)) await readPeople(page.value)
    else panel.value = ''
  })
}
</script>
<template>
  <section class="page-shell">
    <header class="top-bar">
      <div class="top-bar-left">
        <h1>知识库</h1>
        <span class="count">{{ rows.length }}</span>
      </div>
      <div class="top-bar-right catalog-controls">
        <t-input
          v-model="search"
          class="kb-search"
          aria-label="搜索知识库"
          clearable
          placeholder="搜索库名或描述"
        >
          <template #prefix-icon><SearchIcon /></template>
        </t-input>
        <t-button theme="primary" @click="edit()">
          <template #icon><AddIcon /></template>
          新建知识库
        </t-button>
      </div>
    </header>
    <div class="page-body">
      <p v-if="loading" class="muted" role="status">正在读取知识库…</p>
      <div v-else-if="error" class="error-banner" role="alert">
        {{ error }}
        <button class="link" @click="refresh">重试</button>
      </div>
      <div v-else-if="!matches.length" class="empty panel">
        <span class="empty-badge"><FolderOpenIcon /></span>
        <h2>{{ search ? '没有匹配的知识库' : '还没有知识库' }}</h2>
        <p>{{ search ? '换一个关键词试试。' : '创建一个知识库，即可上传 PDF / Markdown / DOCX 并开启图谱与 Wiki。' }}</p>
        <t-button v-if="!search" theme="primary" @click="edit()">
          <template #icon><AddIcon /></template>
          新建知识库
        </t-button>
      </div>
      <div v-else class="catalog">
        <article v-for="k in matches" :key="k.public_id" class="library-card">
          <header>
            <span class="library-icon" :class="{ active: k.enable_graph || k.enable_wiki }">
              <FolderOpenIcon />
            </span>
            <div class="library-head-text">
              <RouterLink class="library-name" :title="k.name" :to="{ name: 'documents', params: { id: k.public_id } }">
                {{ k.name }}
              </RouterLink>
              <span class="library-meta-inline">{{ k.doc_count }} 篇文档</span>
            </div>
            <span class="role-pill" :class="k.my_role">{{ roles[k.my_role] }}</span>
          </header>
          <p v-if="k.description" class="description">{{ k.description }}</p>
          <footer>
            <div class="card-meta">
              <span class="cap-chip" :class="{ on: k.enable_graph }">
                <i class="cap-dot"></i>图谱 {{ k.enable_graph ? '已开启' : '未开启' }}
              </span>
              <span class="cap-chip" :class="{ on: k.enable_wiki }">
                <i class="cap-dot"></i>Wiki {{ k.enable_wiki ? '已开启' : '未开启' }}
              </span>
            </div>
            <div class="actions">
              <button
                v-if="canManage(k.my_role)"
                type="button"
                class="icon-btn"
                aria-label="成员"
                title="成员管理"
                @click="openMembers(k)"
              >
                <UsergroupIcon />
              </button>
              <button
                v-if="k.my_role === 'owner'"
                type="button"
                class="icon-btn"
                aria-label="设置"
                title="知识库设置"
                @click="edit(k)"
              >
                <SettingIcon />
              </button>
            </div>
          </footer>
        </article>
      </div>
    </div>
  </section>
  <t-dialog
    :visible="panel === 'edit'"
    :header="selected ? '知识库设置' : '新建知识库'"
    :footer="false"
    :close-on-overlay-click="false"
    @close="!busy && (panel = '')"
  >
    <form class="stack" @submit.prevent="save">
      <div class="field">
        <span>库名</span>
        <t-input v-model="form.name" required maxlength="200" />
      </div>
      <div class="field">
        <span>描述</span>
        <t-input v-model="form.description" />
      </div>
      <div class="switch">
        启用实体图谱
        <t-switch
          v-model="form.enable_graph"
          role="switch"
          tabindex="0"
          aria-label="启用实体图谱"
          :aria-checked="form.enable_graph"
          @keydown.space.prevent="form.enable_graph = !form.enable_graph"
        />
      </div>
      <div class="switch">
        启用 Wiki
        <t-switch
          v-model="form.enable_wiki"
          role="switch"
          tabindex="0"
          aria-label="启用 Wiki"
          :aria-checked="form.enable_wiki"
          @keydown.space.prevent="form.enable_wiki = !form.enable_wiki"
        />
      </div>
      <p v-if="feedback" class="error-banner" role="alert">{{ feedback }}</p>
      <t-button type="submit" :loading="busy">{{ selected ? '保存设置' : '创建知识库' }}</t-button>
    </form>
  </t-dialog>
  <t-dialog
    :visible="panel === 'members'"
    dialog-class-name="member-dialog"
    :header="'成员管理 · ' + (selected?.name || '')"
    :footer="false"
    :close-on-overlay-click="false"
    @close="!busy && (panel = '')"
  >
    <form class="stack" @submit.prevent="writeMember">
      <div class="field">
        <span>成员邮箱</span>
        <t-input v-model="email" placeholder="输入已注册账号的邮箱" required />
      </div>
      <div class="field" @keydown.capture="handleRoleKeydown">
        <span>角色</span>
        <t-select
          v-model="role"
          v-model:popup-visible="roleMenuOpen"
          aria-label="角色"
          :options="roleOptions"
          :disabled="busy"
          @popup-visible-change="activeRoleIndex = -1"
          :popup-props="{ overlayClassName: 'member-role-menu' }"
        />
      </div>
      <t-button type="submit" block :loading="busy">保存成员权限</t-button>
    </form>
    <p v-if="feedback" class="error-banner" role="alert">{{ feedback }}</p>
    <div v-if="people.length" class="member-list">
      <div v-for="p in people" :key="p.user_public_id" class="member">
        <div>
          <b>{{ p.display_name }}</b>
          · {{ roles[p.role] }}
          <small>{{ p.email }}</small>
        </div>
        <div v-if="p.role !== 'owner'" class="actions">
          <button class="link" :disabled="busy" @click="editMember(p)">编辑</button>
          <button class="link danger" :disabled="busy" @click="dropMember(p.email)">移除</button>
        </div>
      </div>
    </div>
    <nav v-if="total > 20" class="pager">
      <button :disabled="busy || page === 1" @click="memberAction(() => readPeople(page - 1))">
        上一页
      </button>
      {{ page }} / {{ Math.ceil(total / 20) }}
      <button :disabled="busy || page * 20 >= total" @click="memberAction(() => readPeople(page + 1))">
        下一页
      </button>
    </nav>
  </t-dialog>
  <t-dialog
    :visible="!!removingEmail"
    header="移出成员"
    :footer="false"
    :close-on-overlay-click="false"
    @close="!busy && (removingEmail = '')"
  >
    <div class="stack">
      <p>
        确认将 <b>{{ removingEmail }}</b> 移出知识库「{{ selected?.name }}」？移出后该成员将立即失去访问权限。
      </p>
      <div class="confirm-actions">
        <t-button variant="outline" theme="default" :disabled="busy" @click="removingEmail = ''">取消</t-button>
        <t-button theme="danger" :loading="busy" @click="confirmDropMember">确认移出</t-button>
      </div>
    </div>
  </t-dialog>
</template>

<style>
.t-dialog.member-dialog {
  padding-bottom: 16px;
}
.member-dialog .t-dialog__body,
.member-dialog .member:last-child {
  padding-bottom: 0;
}
.member-role-menu .t-select-option {
  border-radius: 6px;
}
.member-role-menu .t-select-option.t-is-selected {
  background: var(--accent-soft);
  color: var(--accent);
  font-weight: 600;
}
.member-role-menu .member-role-active {
  outline: 2px solid var(--accent);
  outline-offset: -2px;
}
.confirm-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 4px;
}
</style>
