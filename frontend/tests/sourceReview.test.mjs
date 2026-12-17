import assert from 'node:assert/strict'
import { after, before, test } from 'node:test'
import vue from '@vitejs/plugin-vue'
import { createServer } from 'vite'
import { h } from 'vue'
import { renderToString } from 'vue/server-renderer'

let server
let component
before(async () => {
  server = await createServer({
    configFile: false,
    plugins: [vue()],
    server: { middlewareMode: true, hmr: false, watch: null },
    optimizeDeps: { noDiscovery: true },
  })
  component = (await server.ssrLoadModule('/src/components/SourceReview.vue')).default
})
after(async () => server?.close())

const render = summary => renderToString(h(component, { summary }))

test('diagnosis and conflicting CNV sources stay visible before opening the details', async () => {
  const html = await render({
    diagnosis_review: {
      state: 'conflict', clinical: '甲', ihc: '乙', sheet: 2, row: 5, ngs: ['丙'],
    },
    cnv_sources: {
      state: 'mixed', conflict_genes: ['MET'], review_genes: ['MET'],
      genes: { MET: { state: 'conflict', records: [
        { field: 'Status', row: 4, kind: 'neutral' }, { field: 'Cnvkit', row: 4, kind: 'amp' },
      ] } },
    },
  })
  const [alerts, detail] = html.split('<details')
  for (const phrase of ['临床信息「甲」', '第 2 张表第 5 行「乙」', '主 Excel「丙」', 'CNV 来源冲突 · MET']) {
    assert.ok(alerts.includes(phrase))
  }
  assert.match(detail, /Status.*中性.*Cnvkit.*扩增/s)
})

test('review displays unresolved evidence separately from matches, and accepts older summaries', async () => {
  const html = await render({
    cnv_sources: { state: 'empty' },
    targeted_evidence_gaps: [{
      gene: 'DEMO', variant_site: 'test', gene_class: 'Ⅰ类',
      review_sources: [{
        source: '核对样例', candidate: '模拟', citation: '测试', url: '',
        review: { status: 'context_pending', checks: [
          { field: 'disease_extent', label: '疾病范围', state: '未确认' },
        ] },
      }],
    }],
  })
  assert.match(html, /仅有表头.*适用条件待核对.*未计入药物相关位点.*疾病范围（未确认）/s)
  assert.doesNotMatch(await render({}), /role="alert"/)
  assert.doesNotMatch(await render({
    diagnosis_review: { state: 'consistent' }, cnv_sources: { state: 'neutral' },
  }), /role="alert"/)
})
