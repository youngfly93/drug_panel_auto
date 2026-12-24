import type { DrugRecord } from '../api/drugLibrary'

function escape(value: string) {
  return value.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('\n', '<br>')
}

export function loci(row: DrugRecord) {
  return row.loci.map(l => [row.gene, l.transcript, l.c, l.p].filter(Boolean).join(' ')).join('\n')
}

export function drugContent(rows: DrugRecord[], part: 'table' | 'text' | 'all') {
  const matrix = [['基因', '转录本及位点', '潜在获益药物（证据等级）', '耐药或慎用药物（证据等级）']]
  const paragraphs: string[] = []
  const alerts = new Set<string>()
  for (const row of rows) {
    if (row.match === 'related' || (!row.source && row.status !== 'approved')) throw new Error('请选择完整匹配的可用条目')
    const sites = row.loci.map(l => [l.transcript, l.c, l.p].filter(Boolean).join('，')).join('\n')
    matrix.push([row.gene, sites, row.benefit || '--', row.caution || '--'])
    if (row.notice) alerts.add(row.gene + ' 项目规则待复核，' + row.notice)
    if (row.analysis || row.blocks.length) paragraphs.push(loci(row))
    if (row.analysis) paragraphs.push('基因变异解析', row.analysis)
    for (const b of row.blocks) {
      paragraphs.push(b.drug)
      if (b.relation) paragraphs.push('基因变异与药物关联分析', b.relation)
      if (b.clinical) paragraphs.push('药物疗效临床解析', b.clinical)
    }
  }
  const html: string[] = []
  const plain: string[] = []
  const add = (s: string) => {
    html.push('<p>' + escape(s) + '</p>')
    plain.push(s)
  }
  alerts.forEach(add)
  if (part !== 'text') {
    html.push('<table style="border-collapse:collapse" border="1">' + matrix.map((r, i) =>
      '<tr>' + r.map(v => '<td style="padding:5pt;border:1px solid #577481;' + (i ? '' : 'font-weight:bold;background:#e9f3f5') + '">' + escape(v) + '</td>').join('') + '</tr>').join('') + '</table>')
    plain.push(matrix.map(r => r.map(s => s.replaceAll('\n', '、')).join('\t')).join('\n'))
  }
  if (part !== 'table') paragraphs.forEach(add)
  return { html: html.join(''), text: plain.join('\n') }
}

export async function copyDrugs(value: { html: string; text: string }) {
  if (navigator.clipboard?.write && typeof ClipboardItem !== 'undefined') {
    try {
      await navigator.clipboard.write([new ClipboardItem({
        'text/html': new Blob([value.html], { type: 'text/html' }),
        'text/plain': new Blob([value.text], { type: 'text/plain' }),
      })])
      return '已复制，可粘贴至 Word'
    } catch { /* Some browsers allow plain text only. */ }
  }
  await navigator.clipboard.writeText(value.text)
  return '浏览器仅允许复制纯文本，表格已用制表符分列'
}
