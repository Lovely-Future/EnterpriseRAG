import { ref } from 'vue'

type Theme = 'light' | 'dark'
const key = 'anchorkb.theme'
function savedTheme(): Theme {
  try {
    return localStorage.getItem(key) === 'light' ? 'light' : 'dark'
  } catch {
    return 'dark'
  }
}
export const theme = ref<Theme>(savedTheme())
function apply(value: Theme) {
  theme.value = value
  document.documentElement.dataset.theme = value
  document.documentElement.setAttribute('theme-mode', value)
}
apply(theme.value)
export function toggleTheme() {
  apply(theme.value === 'dark' ? 'light' : 'dark')
  try {
    localStorage.setItem(key, theme.value)
  } catch {
    /* Keep the choice for this session. */
  }
}
window.addEventListener('storage', (event) => {
  if (event.key === key) apply(savedTheme())
})
export function ink(name: string) {
  return getComputedStyle(document.documentElement)
    .getPropertyValue('--' + name)
    .trim()
}
