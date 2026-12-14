<script setup>
import { onMounted, provide, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Aim, ArrowLeftBold, ArrowRightBold, ChatDotRound, Collection, Expand, Fold, Picture, Plus, SwitchButton } from '@element-plus/icons-vue'
import { api } from '../api/client.js'
import { session, signOut } from '../stores/session.js'
import BrandMark from './BrandMark.vue'

const router = useRouter()
const route = useRoute()
const conversations = ref([])
const navError = ref('')
const collapsed = ref(window.matchMedia('(max-width: 490px)').matches)
const page = ref(0)
const pageSize = 20

async function refresh() {
  try {
    conversations.value = await api.conversations({ limit: pageSize, offset: page.value * pageSize })
    if (page.value && !conversations.value.length) {
      page.value -= 1
      await refresh()
    }
    navError.value = ''
  } catch (error) { navError.value = error.message }
}

async function shiftPage(offset) {
  page.value += offset
  await refresh()
}

async function refreshLatest() {
  page.value = 0
  await refresh()
}

provide('refreshConversations', refreshLatest)
onMounted(async () => {
  try {
    session.user ||= await api.me()
    await refresh()
  } catch (error) { navError.value = error.message }
})
watch(() => session.token, (token) => { if (!token) router.replace({ name: 'login' }) })
</script>

<template>
  <div class="workspace" :class="{ 'sidebar-closed': collapsed }">
    <aside class="sidebar" aria-label="工作区导航">
      <div class="sidebar-top"><BrandMark /></div>
      <router-link class="nav-new" :to="{ name: 'workbench', query: { draft: Date.now() } }" @click="collapsed = false">
        <Plus aria-hidden="true" />新建会话
      </router-link>
      <nav class="primary-nav">
        <router-link :to="{ name: 'workbench' }" :class="{ selected: route.name === 'workbench' || route.name === 'conversation' }">
          <Aim aria-hidden="true" />工作台
        </router-link>
        <router-link :to="{ name: 'assets' }"><Picture aria-hidden="true" />图片资源</router-link>
        <router-link :to="{ name: 'knowledge' }"><Collection aria-hidden="true" />知识库</router-link>
      </nav>
      <section class="history-nav" aria-label="历史会话">
        <div class="history-heading">
          <h2>历史会话</h2>
          <div class="pager compact" v-if="page || conversations.length === pageSize">
            <button type="button" :disabled="!page" aria-label="上一页会话" @click="shiftPage(-1)"><ArrowLeftBold /></button>
            <button type="button" :disabled="conversations.length < pageSize" aria-label="下一页会话" @click="shiftPage(1)"><ArrowRightBold /></button>
          </div>
        </div>
        <p v-if="navError" class="error">{{ navError }}</p>
        <p v-else-if="!conversations.length" class="muted empty-nav">暂无会话</p>
        <router-link v-for="item in conversations" :key="item.conversation_id"
          :to="{ name: 'conversation', params: { id: item.conversation_id } }" :title="item.title">
          <ChatDotRound aria-hidden="true" /><span>{{ item.title }}</span>
        </router-link>
      </section>
      <div class="account">
        <span class="account-avatar">{{ session.user?.username?.[0]?.toUpperCase() || 'V' }}</span>
        <span class="account-name">{{ session.user?.username }}</span>
        <button type="button" title="退出登录" aria-label="退出登录" class="icon-button" @click="signOut"><SwitchButton /></button>
      </div>
    </aside>
    <section class="workspace-content">
      <header class="topbar">
        <button class="icon-button sidebar-toggle" type="button" aria-label="切换侧边栏" :aria-expanded="!collapsed"
          @click="collapsed = !collapsed"><Expand v-if="collapsed" /><Fold v-else /></button>
        <span class="path-home">工作区</span><span class="path-separator">/</span>
        <strong>{{ route.name === 'assets' ? '图片资源' : route.name === 'knowledge' ? '知识库' : 'AI 工作台' }}</strong>
      </header>
      <router-view />
    </section>
  </div>
</template>



