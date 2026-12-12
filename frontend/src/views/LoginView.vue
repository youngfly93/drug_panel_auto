<template>
  <main class="login-page">
    <section class="identity">
      <div class="brand">
        <img src="@/assets/panel.svg" width="40" height="40" alt=""/>Panel Report
      </div>
      <div class="identity-text">
        <span class="eyebrow">GENOMICS &nbsp; / &nbsp; REPORTING</span>
        <h1>基因组 Panel<br />自动化报告系统</h1>
      </div>
      <HelixArt />
      <div class="axis" aria-hidden="true">A <i/> T <i/> G <i/> C</div>
    </section>
    <section class="login-panel" aria-label="登录">
      <div class="login-card" v-if="!checkingSession">
        <h2>登录工作台</h2>
        <p>请输入您的系统账号和密码</p>
        <el-form @submit.prevent="handleLogin" label-position="top" size="large">
          <el-form-item label="用户名">
            <el-input v-model="username" placeholder="请输入用户名" :prefix-icon="User"
              name="username" autocomplete="username" />
          </el-form-item>
          <el-form-item label="密码">
            <el-input v-model="password" type="password" placeholder="请输入密码" show-password
              :prefix-icon="Lock" name="password" autocomplete="current-password" />
          </el-form-item>
          <el-button type="primary" native-type="submit" :loading="loading">
            登录 <el-icon><Right /></el-icon>
          </el-button>
        </el-form>
        <small><el-icon><Lock /></el-icon>含患者信息，请在使用后退出登录</small>
      </div>
      <p v-else role="status">正在检查登录状态…</p>
    </section>
  </main>
</template>

<script setup lang="ts">
import { User, Lock, Right } from '@element-plus/icons-vue'
import HelixArt from '@/components/common/HelixArt.vue'
import { onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import { ElMessage } from 'element-plus'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()

const username = ref('')
const password = ref('')
const loading = ref(false)
const checkingSession = ref(true)

function resolveSafeRedirect(): string {
  const raw = Array.isArray(route.query.redirect) ? route.query.redirect[0] : route.query.redirect
  if (typeof raw === 'string' && raw.startsWith('/') && !raw.startsWith('//') && !raw.startsWith('/login')) {
    return raw
  }
  return '/'
}

onMounted(async () => {
  const me = await authStore.fetchUser({ silent: true })
  if (me || authStore.authDisabled) {
    await router.replace(resolveSafeRedirect())
    return
  }
  checkingSession.value = false
  if (route.query.expired === '1') {
    ElMessage.warning('登录状态已过期，请重新登录')
  }
})

async function handleLogin() {
  if (!username.value || !password.value) {
    ElMessage.warning('请输入用户名和密码')
    return
  }
  loading.value = true
  try {
    await authStore.login(username.value, password.value)
    ElMessage.success('登录成功')
    await router.push(resolveSafeRedirect())
  } catch (err: any) {
    ElMessage.error(err.response?.data?.detail || '登录失败')
  } finally {
    loading.value = false
  }
}
</script>

<style scoped src="./login.css"></style>
