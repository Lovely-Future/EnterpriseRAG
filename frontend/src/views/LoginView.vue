<script setup lang="ts">
import { ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { safeNextPath } from "../router";
import Brand from "../layouts/Brand.vue";
import {
  Alert as TAlert,
  Button as TButton,
  Input as TInput,
} from "tdesign-vue-next";
import { login, register, errorMessage } from "../api/client";
import { useAuth } from "../stores/auth";
const router = useRouter(),
  route = useRoute(),
  auth = useAuth();
const registering = ref(false),
  email = ref(""),
  password = ref(""),
  name = ref(""),
  error = ref(""),
  busy = ref(false);
const testAccount =
  import.meta.env.DEV &&
  import.meta.env.VITE_TEST_EMAIL &&
  import.meta.env.VITE_TEST_PASSWORD
    ? {
        email: import.meta.env.VITE_TEST_EMAIL,
        password: import.meta.env.VITE_TEST_PASSWORD,
      }
    : null;
const viewerAccount =
  import.meta.env.DEV &&
  import.meta.env.VITE_VIEWER_EMAIL &&
  import.meta.env.VITE_VIEWER_PASSWORD
    ? {
        email: import.meta.env.VITE_VIEWER_EMAIL,
        password: import.meta.env.VITE_VIEWER_PASSWORD,
      }
    : null;
function fillTestAccount() {
  if (!testAccount) return;
  email.value = testAccount.email;
  password.value = testAccount.password;
  error.value = "";
}
function fillViewerAccount() {
  if (!viewerAccount) return;
  email.value = viewerAccount.email;
  password.value = viewerAccount.password;
  error.value = "";
}
function switchMode() {
  registering.value = !registering.value;
  error.value = "";
  password.value = "";
}
async function submit() {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    const body = { email: email.value.trim(), password: password.value };
    auth.set(
      registering.value
        ? await register({ ...body, display_name: name.value.trim() })
        : await login(body),
    );
    await router.replace(safeNextPath(route.query.next) || "/dashboard");
  } catch (e) {
    error.value = errorMessage(e);
  } finally {
    busy.value = false;
  }
}
</script>
<template>
  <section class="auth-split">
    <aside class="auth-showcase" aria-hidden="true">
      <div class="showcase-grid"></div>
      <div class="showcase-glow"></div>
      <div class="showcase-inner">
        <div class="showcase-top">
          <Brand inverted />
        </div>

        <div class="showcase-center">
          <h2>每一句回答，都有迹可循。</h2>
          <p class="showcase-sub">混合检索 · 知识图谱 · 自维护 Wiki</p>
        </div>

        <p class="showcase-foot">© 2026 RAG · 企业级 AI 知识库</p>
      </div>
    </aside>

    <div class="auth-panel">
      <div class="auth-box">
        <div class="auth-mobile-brand"><Brand /></div>
        <div class="auth-heading">
          <h1>{{ registering ? "创建工作台账号" : "欢迎回来" }}</h1>
        </div>

        <div class="auth-modes" role="group" aria-label="账号操作">
          <button
            type="button"
            :aria-pressed="!registering"
            :disabled="busy"
            @click="registering && switchMode()"
          >
            登录
          </button>
          <button
            type="button"
            :aria-pressed="registering"
            :disabled="busy"
            @click="!registering && switchMode()"
          >
            注册
          </button>
        </div>

        <form class="auth-form" @submit.prevent="submit">
          <div v-if="registering" class="field">
            <span>显示名称</span>
            <t-input
              v-model="name"
              size="large"
              required
              maxlength="128"
              autocomplete="name"
              placeholder="例如：张工"
            />
          </div>
          <div class="field">
            <span>工作邮箱</span>
            <t-input
              v-model="email"
              size="large"
              type="text"
              inputmode="email"
              required
              autocomplete="email"
              placeholder="name@company.com"
            />
          </div>
          <div class="field">
            <span>密码</span>
            <t-input
              v-model="password"
              size="large"
              type="password"
              required
              :minlength="registering ? 8 : 1"
              :autocomplete="registering ? 'new-password' : 'current-password'"
              :placeholder="registering ? '至少 8 位字符' : '输入登录密码'"
            />
          </div>
          <t-alert v-if="error" theme="error" role="alert" :message="error" />
          <t-button
            block
            size="large"
            theme="primary"
            type="submit"
            :loading="busy"
            class="auth-submit"
          >
            {{ registering ? "注册并进入" : "登录工作台" }}
          </t-button>
          <div
            v-if="!registering && (testAccount || viewerAccount)"
            class="quick-accounts"
          >
            <span class="quick-accounts-label">快捷填充账号</span>
            <div class="test-account-row">
              <button
                v-if="testAccount"
                class="test-account-link"
                type="button"
                :disabled="busy"
                @click="fillTestAccount"
              >
                <i class="role-dot admin" aria-hidden="true"></i>
                <span>管理员账号</span>
              </button>
              <button
                v-if="viewerAccount"
                class="test-account-link"
                type="button"
                :disabled="busy"
                @click="fillViewerAccount"
              >
                <i class="role-dot viewer" aria-hidden="true"></i>
                <span>研发成员账号</span>
              </button>
            </div>
          </div>
        </form>
      </div>
    </div>
  </section>
</template>
<style scoped>
.quick-accounts {
  margin-top: 6px;
  padding-top: 14px;
  border-top: 1px solid var(--line-subtle);
  display: grid;
  gap: 8px;
}
.quick-accounts-label {
  font-size: 11.5px;
  color: var(--muted);
  text-align: center;
}
.test-account-row {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}
.test-account-link {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 7px;
  height: 36px;
  padding: 0 10px;
  border-radius: 9px;
  border: 1px solid var(--line);
  background: var(--raised);
  color: var(--secondary);
  font: inherit;
  font-size: 12.5px;
  font-weight: 550;
  cursor: pointer;
  transition:
    border-color 0.16s,
    color 0.16s,
    background 0.16s;
}
.test-account-link:hover:not(:disabled) {
  border-color: var(--line-strong);
  color: var(--ink);
  background: var(--surface);
}
.role-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  flex: none;
}
.role-dot.admin {
  background: var(--emerald);
}
.role-dot.viewer {
  background: var(--indigo);
}
</style>
