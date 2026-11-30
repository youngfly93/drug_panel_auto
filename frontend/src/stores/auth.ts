import { defineStore } from 'pinia'
import { ref } from 'vue'
import { authApi, type UserInfo } from '@/api/auth'

export const useAuthStore = defineStore('auth', () => {
  const token = ref<string | null>(localStorage.getItem('token'))
  const user = ref<UserInfo | null>(null)
  const authDisabled = ref(false)

  async function login(username: string, password: string) {
    const t = await authApi.login(username, password)
    token.value = t
    localStorage.setItem('token', t)
    await fetchUser()
  }

  async function fetchUser(options: { silent?: boolean } = {}) {
    try {
      const me = await authApi.getMe(options)
      user.value = me
      authDisabled.value = Boolean(me.auth_disabled)
      if (authDisabled.value && token.value) {
        token.value = null
        localStorage.removeItem('token')
      }
      return me
    } catch {
      authDisabled.value = false
      if (token.value) {
        logout()
      } else {
        user.value = null
      }
      return null
    }
  }

  function logout() {
    token.value = null
    user.value = null
    authDisabled.value = false
    localStorage.removeItem('token')
  }

  return { token, user, authDisabled, login, fetchUser, logout }
})
