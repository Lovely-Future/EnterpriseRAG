import { defineStore } from 'pinia'
import { ref } from 'vue'
import type { components } from '../types/api'

type Token = components['schemas']['Token']
export const useAuth = defineStore('auth', () => {
  const key = 'anchorkb.session'
  const session = ref<Token | null>(null)
  try {
    const saved = JSON.parse(sessionStorage.getItem(key) || 'null')
    if (saved?.access_token && saved.user?.public_id) session.value = saved
  } catch {
    sessionStorage.removeItem(key)
  }
  function set(value: Token | null) {
    const prevId = session.value?.user?.public_id
    session.value = value
    if (value) sessionStorage.setItem(key, JSON.stringify(value))
    else {
      sessionStorage.removeItem(key)
      if (prevId) sessionStorage.removeItem(`anchorkb.chat.sessions.${prevId}`)
    }
  }
  return { session, set }
})
