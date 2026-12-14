import { createApp } from 'vue'
import { ElButton, ElDialog, ElInput } from 'element-plus'
import 'element-plus/dist/index.css'
import App from './App.vue'
import { router } from './router/index.js'
import './styles.css'

const app = createApp(App)
for (const component of [ElButton, ElDialog, ElInput]) {
  app.component(component.name, component)
}
app.use(router).mount('#app')
