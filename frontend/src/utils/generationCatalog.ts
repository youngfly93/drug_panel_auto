export interface GenerationPanel {
  id: string
  name: string
  status: string
  available: boolean
  batch_enabled: boolean
  review_only: boolean
  reason: string
  default_template: string | null
  templates: { id: string; label: string; status: string; version: string }[]
}

export function isReviewPanel(panel?: GenerationPanel) {
  return !!panel && (panel.review_only || ['draft', 'pilot'].includes(panel.status))
}

export function availablePanels(panels: GenerationPanel[], disabled: string) {
  const blocked = new Set(disabled.toLowerCase().split(/[,;\s]+/))
  return panels.filter((panel) => panel.available && !blocked.has(panel.id.toLowerCase())
    && (panel.status === 'legacy' || panel.templates.some((t) => t.status !== 'deprecated' && t.id === panel.default_template)))
}

export function projectOption(panel: GenerationPanel) {
  const status = panel.status === 'pilot' ? '（试用评审）' : isReviewPanel(panel) ? '（评审草稿）' : ''
  return { value: panel.id, label: panel.name + status }
}

export function templateChoices(panel?: GenerationPanel) {
  if (!panel?.available) return []
  return panel.templates
    .filter((t) => t.status !== 'deprecated')
    .map((t) => ({ value: t.id, label: t.label }))
    .sort((a, b) => Number(b.value === panel.default_template) - Number(a.value === panel.default_template))
}
