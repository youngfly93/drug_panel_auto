<template>
  <article class="extract">
    <header>
      <div><b>{{ row.gene }}</b><span class="chip">{{ row.source || '历史报告' }}</span>
        <span v-if="row.match === 'related'" class="hold">仅供查阅，需补全整组位点和转录本</span>
        <span v-else-if="row.match === 'exact'" class="chip">位点完整匹配</span>
        <span v-else>{{ status[row.status] || row.status }}</span>
      </div>
      <slot />
    </header>
    <div class="locus">{{ loci(row) }}</div>
    <p v-if="row.notice" class="hold">{{ row.notice }}。供报告组核对，适用性和证据仍需复核。</p>
    <p v-if="row.dx_verified === false || row.loci.some(l => !l.transcript)" class="hold">原文缺少诊断或转录本，仅用于人工查阅。</p>
    <div class="pair">
      <div><strong>潜在获益及证据等级</strong><div class="content">{{ row.benefit || '—' }}</div></div>
      <div><strong>耐药或慎用及证据等级</strong><div class="content">{{ row.caution || '—' }}</div></div>
    </div>
    <details v-if="row.analysis || row.blocks.length">
      <summary>查看变异解析和药物原文（{{ row.blocks.length }} 组）</summary>
      <p v-if="row.analysis">{{ row.analysis }}</p>
      <section v-for="(b,i) in row.blocks" :key="i"><b>{{ b.drug }}</b>
        <p v-if="b.relation">{{ b.relation }}</p><p v-if="b.clinical">{{ b.clinical }}</p>
      </section>
    </details>
    <p v-else class="muted">未找到同位点解析</p>
    <p v-if="row.sources" class="muted">条目 {{ row.id.slice(0,12) }} · 来源 {{ row.sources.join('、') }}</p>
    <p v-if="row.conflicts?.length" class="hold">同一组位点另有版本 {{ row.conflicts.join('、') }}，请对照后保留一个。</p>
    <p v-if="row.reason">上次审核依据 · {{ row.reason }}</p>
    <div v-if="copy" class="actions">
      <el-button size="small" @click="copyRow('table')">复制药物表</el-button>
      <el-button size="small" :disabled="!row.analysis && !row.blocks.length" @click="copyRow('text')">复制解析</el-button>
      <el-button size="small" type="primary" plain @click="copyRow('all')">表格和解析一起复制</el-button>
    </div>
    <el-dialog v-model="manual" title="浏览器未授权剪贴板，请全选后复制" append-to-body>
      <el-input readonly type="textarea" :rows="12" :model-value="fallback" />
    </el-dialog>
  </article>
</template>
<script setup lang="ts">
import { ref } from 'vue'
import { ElMessage } from 'element-plus'
import type { DrugRecord } from '@/api/drugLibrary'
import { copyDrugs, drugContent, loci } from '../utils/drugCopy'
const props = defineProps<{ row: DrugRecord; copy?: boolean }>()
const status: Record<string, string> = { pending: '待审核', approved: '审核通过', rejected: '已驳回', revoked: '已撤销' }
const manual = ref(false)
const fallback = ref('')
async function copyRow(part: 'table' | 'text' | 'all') {
  const content = drugContent([props.row], part)
  try { ElMessage.success(await copyDrugs(content)) }
  catch { fallback.value = content.text; manual.value = true }
}
</script>
<style scoped>
.extract{padding:18px 20px;border-radius:12px;border:1px solid #dbe5ec;margin-top:14px;color:#203b4c;background:#fff;font-size:14px;overflow-wrap:anywhere}
header,header>div,.actions{display:flex;flex-wrap:wrap;align-items:center;gap:10px}
header{justify-content:space-between}
header b{font-size:19px}
.chip{font-size:12px;background:#eaf5f5;padding:4px 8px;border-radius:5px;color:#0e6870}
.hold{color:#925414;font-size:13px}
.locus{font:14px/1.7 ui-monospace,monospace;margin:12px 0;white-space:pre-line}
.pair{display:grid;grid-template-columns:1fr 1fr;gap:1px;background:#dde8ec;border:1px solid #dde8ec;border-radius:8px;overflow:hidden}
.pair>div{background:#fafcfd;padding:12px;min-width:0}
strong,.muted{font-size:13px;color:#526b7b}
.content,p{white-space:pre-line;line-height:1.75;margin:8px 0 0}
.content{max-height:176px;overflow:auto}
summary{color:#006873;padding:16px 0;cursor:pointer;font-weight:600}
details section,.actions{margin-top:12px}
.actions .el-button{margin:0}
@media(max-width:620px){.pair{grid-template-columns:1fr}.extract{padding:12px}}
</style>
