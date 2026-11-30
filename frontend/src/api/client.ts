import axios from 'axios'

const client = axios.create({
  baseURL: '/api/v1',
  // 上传/识别是一次同步请求内串行完成读表、类型识别、患者富集等多步，
  // 冷启动或外部富集抖动时可能接近半分钟。30s 一刀切会让报告组上传偶发
  // "timeout of 30000ms exceeded"。放宽到 90s 覆盖这些慢路径（后端富集另有
  // 硬超时+不阻断兜底，见 inspect_excel）。
  timeout: 90000,
})

// Attach JWT token from localStorage
client.interceptors.request.use((config) => {
  const token = localStorage.getItem('token')
  if (token) {
    config.headers.Authorization = `Bearer ${token}`
  }
  return config
})

// Handle 401 → redirect to login while preserving the current in-app path
let redirectingToLogin = false

client.interceptors.response.use(
  (res) => res,
  (err) => {
    const skipRedirect = err.config?.headers?.['X-Skip-Auth-Redirect'] === '1'
    if (err.response?.status === 401 && !skipRedirect) {
      localStorage.removeItem('token')
      const currentPath = `${window.location.pathname}${window.location.search}`
      if (!redirectingToLogin && window.location.pathname !== '/login') {
        redirectingToLogin = true
        const query = new URLSearchParams({ expired: '1' })
        if (currentPath && currentPath !== '/' && currentPath.startsWith('/')) {
          query.set('redirect', currentPath)
        }
        window.location.href = `/login?${query.toString()}`
      }
    }
    return Promise.reject(err)
  },
)

export default client
