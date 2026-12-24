<template>
  <details v-if="summary.reviewed_drug_matches?.length" class="source-alert">
    <summary>已审核历史药物资料 · {{ summary.reviewed_drug_matches.length }} 组</summary>
    <p>已核对项目、诊断和整组位点。涉及本例的用药适用性仍需报告组复核。</p>
    <DrugExtract v-for="row in summary.reviewed_drug_matches" :key="row.id" :row="row" copy>
      <span>{{ row.in_word ? '匹配现有药物，补入解析' : '仅供复核，未改变报告结论' }}</span>
    </DrugExtract>
  </details>
  <section v-if="diagnosis && diagnosis.state !== 'consistent'" class="source-alert" role="alert">
    <strong>{{ diagnosis.state === 'missing' ? '临床诊断未填写' : '临床诊断来源不一致' }}</strong>
    <div>临床信息「{{ diagnosis.clinical || '未填写' }}」</div>
    <div v-if="diagnosis.ngs?.length">主 Excel「{{ diagnosis.ngs.join('、') }}」</div>
    <div v-if="diagnosis.ihc">送样表第 {{ diagnosis.sheet }} 张表第 {{ diagnosis.row }} 行「{{ diagnosis.ihc }}」</div>
    <small>请根据原始病理资料核对后重新预览。系统保留原值，不自动替换诊断。</small>
  </section>
  <section v-if="cnvWarning" class="source-alert" role="alert">
    <strong>{{ cnvWarning }}</strong>
    <small>请核对原始导出表和检测范围。待核对的项目不能按“未见变异”处理。</small>
  </section>
  <details v-if="issues.length || records.length || gaps.length || summary.ihc" class="source-review">
    <summary>
      核对来源
      <span v-if="issues.length"> · 历史知识 {{ issues.length }} 项（{{ isolated ? '已隔离' : '保留原文' }}）</span>
      <span v-if="records.length"> · CNV {{ records.length }} 个基因</span>
      <span v-if="gaps.length"> · 靶药规则未匹配 {{ gaps.length }} 个位点</span>
      <span v-if="sourcedGaps">（其中 {{ sourcedGaps }} 个有待审来源）</span>
      <span v-if="summary.ihc"> · PD-L1 {{ summary.ihc.result }}</span>
    </summary>
    <p v-if="summary.ihc">
      {{ summary.ihc.row ? '送样表第 ' + summary.ihc.sheet + ' 张表第 ' + summary.ihc.row + ' 行'
        : summary.ihc.source === 'form' ? '手填结果' : '未提供免疫组化结果' }}
      · 抗体 {{ summary.ihc.clone }} · TPS {{ summary.ihc.tps }} · CPS {{ summary.ihc.cps }}
      <small v-if="summary.ihc.source === 'ihc_workbook'">
        沿用送样表原始判定。请核对检测平台、评分方法和判定标准。
      </small>
    </p>
    <ul v-if="gaps.length">
      <li v-for="gap in gaps" :key="gap.gene + gap.variant_site + gap.transcript">
        <strong>{{ gap.gene }} {{ gap.variant_site }}</strong>
        {{ gap.transcript }} · {{ gap.gene_class }}位点已检出，未匹配可用靶药规则，药物栏显示“--”。
        <small v-for="item in gap.review_sources" :key="item.review_id || item.source + item.citation">
          <strong v-if="item.review">{{ reviewStates[item.review.status] || '证据待复核' }}</strong>
          {{ item.source }} · {{ item.candidate }}（仅供来源复核，未计入药物相关位点）。
          {{ item.reason }}
          <a v-if="/^https:\/\/(pubmed\.ncbi\.nlm\.nih\.gov|dailymed\.nlm\.nih\.gov)\//.test(item.url)"
             :href="item.url" target="_blank" rel="noopener noreferrer">{{ item.citation }}</a>
          <span v-for="check in item.review?.checks" :key="check.field" class="review-check">
            {{ check.label }}（{{ check.state }}）
          </span>
        </small>
      </li>
    </ul>
    <ul v-if="issues.length">
      <li v-for="item in issues" :key="item.issue_id">
        <strong>{{ item.gene }} · {{ fields[item.field] || item.field }}</strong>
        <span>{{ item.reason === 'source_scope' ? '来自肠癌专属列' : item.matched_terms.join('、') }}</span>
        <small v-if="!item.sources.length">未定位到来源，请核对原文</small>
        <small v-for="source in item.sources" :key="source.file + source.location">
          {{ source.match === 'selected' ? '来源' : '候选来源' }} {{ source.file }} · {{ source.location }}
        </small>
      </li>
    </ul>
    <ul v-if="records.length">
      <li v-for="row in records" :key="row.gene">
        <strong>{{ row.gene }}</strong> {{ states[row.state || ''] || '来源记录待核对' }}
        <small v-for="(entry, index) in row.records" :key="index">
          Cnv {{ entry.row ? '第 ' + entry.row + ' 行' : '未标行号' }} · {{ entry.field || '未提供状态' }}
          <span v-if="entry.kind"> · {{ states[entry.kind] || '待核对' }}</span>
        </small>
      </li>
    </ul>
  </details>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import DrugExtract from './DrugExtract.vue'
import type { ReportSummary } from '@/api/report'

const props = defineProps<{ summary: ReportSummary }>()
const fields: Record<string, string> = {
  intro: '基因简介', mutation_analysis: '变异解析', mutation_narrative: '变异解析',
  fixed_domain_text: '结构域', relation: '药物关联', clinical: '临床解析',
}
const states: Record<string, string> = {
  missing_sheet: '未提供 Cnv 表', unavailable: '工作表不可用', empty: '仅有表头',
  no_match: '未列出该基因', conflict: '状态冲突', unknown: '状态待解释',
  amp: '扩增', gain: '增益', loss: '缺失', neutral: '中性',
}
const reviewStates: Record<string, string> = {
  context_pending: '适用条件待核对', secondary_review_required: '待独立医学复核',
  other_cancer: '其他癌种研究', insufficient_variant_evidence: '位点证据不足',
}
const diagnosis = computed(() => props.summary.diagnosis_review)
const cnvWarning = computed(() => {
  const cnv = props.summary.cnv_sources
  if (cnv?.conflict_genes?.length) return 'CNV 来源冲突 · ' + cnv.conflict_genes.join('、')
  if (cnv?.state === 'empty') return 'CNV 工作表仅有表头'
  if (['missing_sheet', 'unavailable'].includes(cnv?.state || '')) return 'CNV 工作表缺失或不可用'
  return ''
})
const gaps = computed(() => props.summary.targeted_evidence_gaps || [])
const sourcedGaps = computed(() => gaps.value.filter(gap => gap.review_sources?.length).length)
const isolated = computed(() => props.summary.knowledge_review?.action === 'suppress_unsafe_fields')
const issues = computed(() => {
  const rows = props.summary.knowledge_review?.rows || []
  return [...new Map(rows.map(item => [item.issue_id, item])).values()]
})
const records = computed(() => {
  const cnv = props.summary.cnv_sources
  return (cnv?.review_genes || []).map(gene => ({ gene, ...cnv?.genes?.[gene] }))
})
</script>

<style scoped>
.source-alert {
  margin: 10px 0;
  padding: 10px 14px;
  border-left: 3px solid var(--el-color-warning);
  background: var(--el-color-warning-light-9);
  color: var(--el-text-color-primary);
  font-size: 14px;
  line-height: 1.7;
  overflow-wrap: anywhere;
}
.review-check { display: inline-block; margin-right: 8px; font-weight: 500; }
.source-review {
  margin: 12px 0;
  padding: 10px 14px;
  border: 1px solid var(--el-border-color);
  border-radius: 6px;
  font-size: 14px;
  line-height: 1.7;
  overflow-wrap: anywhere;
}
summary { cursor: pointer; font-weight: 600; }
li + li { margin-top: 6px; }
strong { margin-right: 8px; }
small { display: block; color: var(--el-text-color-regular); font-size: 13px; }
</style>
