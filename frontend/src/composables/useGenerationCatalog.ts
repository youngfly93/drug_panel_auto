import { computed, ref } from 'vue'
import client from '@/api/client'
import { availablePanels, type GenerationPanel } from '@/utils/generationCatalog'

export function useGenerationCatalog() {
  const panels = ref<GenerationPanel[]>([])
  const loading = ref(false)
  const error = ref('')
  const available = computed(() =>
    availablePanels(panels.value, String(import.meta.env.VITE_DISABLED_PROJECT_TYPES || '')),
  )

  async function load() {
    if (loading.value) return
    loading.value = true
    error.value = ''
    try {
      const { data } = await client.get('/reports/catalog')
      if (!data.success || !Array.isArray(data.data)) throw new Error()
      panels.value = data.data
    } catch {
      panels.value = []
      error.value = '项目与模板目录加载失败，请重试。'
    } finally {
      loading.value = false
    }
  }

  void load()
  return { panels, available, loading, error, load }
}
