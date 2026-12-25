import { test } from 'node:test'
import assert from 'node:assert/strict'
import { drugContent } from '../src/utils/drugCopy.ts'

const row = { gene: 'DEMO', loci: [{ transcript: 'NM_000001.1', c: 'c.1A>G', p: 'p.K1R' }],
  status: 'approved', benefit: '示例甲\n示例乙', caution: '示例丙', analysis: '<img src=bad>',
  blocks: [{ drug: '示例甲', relation: 'A&B', clinical: '临床解析' }] }

test('Word table copy escapes HTML and preserves drug direction, paragraphs and alternate text', () => {
  const result = drugContent([row], 'all')
  assert.match(result.html, /<table/)
  assert.match(result.html, /示例甲<br>示例乙/)
  assert.match(result.html, /A&amp;B/)
  assert.ok(!result.html.includes('<img'))
  assert.ok(result.text.includes('示例甲、示例乙\t示例丙'))
  assert.ok(!drugContent([row], 'table').text.includes('A&B'))
  assert.ok(!drugContent([row], 'text').html.includes('<table'))
})
test('Word keeps a separate line for each regimen and retains combination partners and grades', () => {
  const lines = ['甲（C）', '甲+乙（C）', '丙（C）', '丙+甲（C）', '丁（C）']
  const result = drugContent([{ ...row, benefit: lines.join('\n'), caution: '戊（C）\n己+庚（C）' }], 'table')
  assert.ok(result.html.includes(lines.join('<br>') + '</td>'))
  assert.ok(result.html.includes('戊（C）<br>己+庚（C）</td>'))
  assert.ok(result.text.includes(lines.join('、') + '\t戊（C）、己+庚（C）'))
})
test('review-only cards cannot be included, caveats stay with project rules', () => {
  assert.throws(() => drugContent([{ ...row, status: 'pending' }], 'table'))
  assert.throws(() => drugContent([{ ...row, match: 'related' }], 'all'))
  assert.ok(drugContent([{ ...row, source: '项目规则', notice: '诊断条件待核对' }], 'table').text.includes('诊断条件待核对'))
})
