import { createRouter, createWebHistory } from 'vue-router'
import { session } from '../stores/session.js'

export const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  routes: [
    { path: '/login', name: 'login', component: () => import('../views/AuthView.vue'),
      props: { register: false }, meta: { public: true } },
    { path: '/register', name: 'register', component: () => import('../views/AuthView.vue'),
      props: { register: true }, meta: { public: true } },
    { path: '/', component: () => import('../components/WorkspaceLayout.vue'), children: [
      { path: '', name: 'workbench', component: () => import('../views/WorkbenchView.vue') },
      { path: 'conversations/:id', name: 'conversation', component: () => import('../views/WorkbenchView.vue') },
      { path: 'assets', name: 'assets', component: () => import('../views/AssetView.vue') },
      { path: 'knowledge', name: 'knowledge', component: () => import('../views/KnowledgeView.vue') },
    ] },
    { path: '/:pathMatch(.*)*', redirect: '/' },
  ],
})

router.beforeEach((to) => {
  if (!to.meta.public && !session.token) return { name: 'login' }
  if (to.meta.public && session.token) return { name: 'workbench' }
})
