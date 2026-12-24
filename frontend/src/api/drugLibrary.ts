import client from './client'

const root = '/knowledge/drugs'
export type DrugScope = { panel_id: string; diagnosis: string }
export interface DrugRecord extends DrugScope {
  id: string
  version: number
  status: string
  match?: 'related' | 'exact'
  source?: string
  sources?: string[]
  conflicts?: string[]
  notice?: string
  dx_verified?: boolean
  gene: string
  loci: { transcript: string; c: string; p: string }[]
  benefit: string
  caution: string
  analysis: string
  blocks: { drug: string; relation: string; clinical: string }[]
  reason?: string
}
export interface ImportResult { index: number; error?: string; added: number; duplicate: number; skipped: number; conflict: number }
type List = { items: DrugRecord[]; total: number; missing?: number[] }
export const drugLibrary = {
  async diagnoses(panel_id: string): Promise<string[]> {
    return (await client.get(root + '/diagnoses', { params: { panel_id } })).data
  },
  async lookup(scope: DrugScope, query: string): Promise<List> {
    return (await client.post(root + '/lookup', { ...scope, query })).data
  },
  async reviewList(scope: DrugScope, status: string, page: number, gene: string): Promise<List> {
    return (await client.get(root + '/queue', { params: { ...scope, status, page, gene } })).data
  },
  async decide(row: DrugRecord, status: string, reason: string, verified: boolean) {
    return client.post(root + '/review/' + row.id, { version: row.version, status, reason, verified })
  },
  async upload(scope: DrugScope, files: File[]): Promise<ImportResult[]> {
    const form = new FormData()
    for (const [key, value] of Object.entries(scope)) form.append(key, value)
    for (const file of files) form.append('files', file)
    return (await client.post(root + '/import', form, { timeout: 240000 })).data
  },
  async download(panel_id: string) {
    const { data } = await client.get(root + '/export', { params: { panel_id }, responseType: 'blob' })
    const a = document.createElement('a')
    a.download = '药物库_' + panel_id + '.csv'
    a.href = URL.createObjectURL(data)
    a.click()
    setTimeout(() => URL.revokeObjectURL(a.href), 10000)
  },
}
