<template>
  <div class="app-layout" :class="{ compact: mini }" @keydown.esc="closeMenu">
    <div v-if="isMobile && sidebarOpen" class="sidebar-overlay" @click="closeMenu" />
    <aside id="navigation" class="sidebar" :class="{ open: sidebarOpen }" :inert="isMobile && !sidebarOpen">
      <router-link to="/" class="brand" aria-label="Panel Report 工作台" @click="closeMenu">
        <img src="@/assets/panel.svg" alt="" width="35" height="35" />
        <span v-if="!mini">Panel Report</span>
      </router-link>
      <nav aria-label="主导航">
        <section v-for="group in groups" :key="group.name">
          <p v-if="!mini">{{ group.name }}</p>
          <router-link v-for="item in group.items" :key="item.path" :to="item.path"
            :class="{ current: activeMenu === item.path }" :title="item.title"
            :aria-label="item.title" @click="closeMenu">
            <el-icon :size="19"><component :is="item.icon" /></el-icon>
            <span v-if="!mini">{{ item.title }}</span>
          </router-link>
        </section>
      </nav>
    </aside>
    <div class="app-body" :inert="isMobile && sidebarOpen">
      <header class="topbar">
        <button ref="toggle" class="menu-toggle" aria-controls="navigation"
          :aria-expanded="isMobile ? sidebarOpen : !mini" aria-label="切换导航" @click="toggleMenu">
          <el-icon :size="20"><component :is="mini || isMobile ? Expand : Fold" /></el-icon>
        </button>
        <el-breadcrumb separator="/">
          <el-breadcrumb-item :to="{ path: '/' }">工作台</el-breadcrumb-item>
          <el-breadcrumb-item v-if="currentTitle">{{ currentTitle }}</el-breadcrumb-item>
        </el-breadcrumb>
        <div class="user-info" v-if="authStore.user">
          <span class="avatar" aria-hidden="true">{{ displayName.slice(0,1).toUpperCase() }}</span>
          <span class="user-name">{{ displayName }}</span>
          <el-button v-if="!authStore.authDisabled" text @click="authStore.logout(); $router.push('/login')">
            <el-icon><SwitchButton /></el-icon>退出
          </el-button>
        </div>
      </header>
      <main class="main-content"><div class="content-width"><router-view /></div></main>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, onMounted, onUnmounted, nextTick } from 'vue'
import { useRoute } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import {
  Grid, DocumentAdd, User, Reading, Setting, List, Fold, Expand, Odometer,
  SwitchButton, Files, DataLine, FirstAidKit,
} from '@element-plus/icons-vue'

const route = useRoute()
const authStore = useAuthStore()
const collapsed = ref(false)
const sidebarOpen = ref(false)
const toggle = ref<HTMLButtonElement>()
const windowWidth = ref(window.innerWidth)
const isMobile = computed(() => windowWidth.value < 860)
const mini = computed(() => !isMobile.value && collapsed.value)
const displayName = computed(() => authStore.user?.display_name || authStore.user?.username || '')
const groups = computed(() => {
  const role = authStore.user?.role || ''
  const sections = [
    { name: '报告管理', items: [
      { path: '/', title: '工作台', icon: Grid },
      { path: '/generate', title: '生成报告', icon: DocumentAdd },
      { path: '/tasks', title: '任务队列', icon: List },
    ] },
    { name: '数据管理', items: [
      { path: '/patients', title: '患者信息', icon: User },
      { path: '/drug-workbench', title: '药物关联', icon: FirstAidKit },
      { path: '/knowledge', title: '知识库', icon: Reading },
      ...(['admin', 'reviewer', 'knowledge_manager'].includes(role)
        ? [{ path: '/references', title: '基准报告', icon: Files }] : []),
    ] },
  ]
  if (role === 'admin') sections.push({ name: '系统管理', items: [
    { path: '/config', title: '配置管理', icon: Setting },
    { path: '/ops', title: '生产状态', icon: Odometer },
    { path: '/load-test', title: '压测看板', icon: DataLine },
  ] })
  return sections
})
const activeMenu = computed(() => route.path.startsWith('/tasks/') ? '/tasks' : route.path)
const currentTitle = computed(() => {
  if (route.path.startsWith('/tasks/')) return '任务质控详情'
  if (route.path !== '/') return groups.value.flatMap(group => group.items).find(item => item.path === route.path)?.title
  return ''
})

function closeMenu() {
  if (!sidebarOpen.value) return
  sidebarOpen.value = false
  nextTick(() => toggle.value?.focus())
}
function toggleMenu() {
  if (!isMobile.value) {
    collapsed.value = !collapsed.value
    return
  }
  sidebarOpen.value = true
  nextTick(() => document.querySelector<HTMLElement>('#navigation .current')?.focus())
}
function onResize() {
  windowWidth.value = window.innerWidth
  if (!isMobile.value) sidebarOpen.value = false
}
onMounted(() => {
  window.addEventListener('resize', onResize)
  if (!authStore.user) void authStore.fetchUser({ silent: true })
})
onUnmounted(() => window.removeEventListener('resize', onResize))
</script>

<style scoped src="./layout.css"></style>
