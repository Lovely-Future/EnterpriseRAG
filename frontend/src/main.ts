import { createApp } from 'vue'
import { createPinia } from 'pinia'
import './stores/theme'
import { router } from './router'
import Shell from './layouts/Workspace.vue'
import 'tdesign-vue-next/es/style/index.css'
import './styles/workspace.css'
import './styles/observatory.css'
const app = createApp(Shell).use(createPinia()).use(router)
router.isReady().then(() => app.mount('#app'))
