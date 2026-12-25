<template>
  <main class="workbench">
    <header class="bar">
      <div><h1>药物关联与解析</h1><p>按项目和诊断查找位点，复核后复制到 Word。</p></div>
      <el-button :loading="exporting" @click="download"><el-icon><Download /></el-icon>导出项目药物库</el-button>
    </header>
    <section class="paper">
      <div class="context">
        <label>检测项目
          <el-select v-model="panel" filterable :disabled="busy" aria-label="检测项目" @change="resetPanel">
            <el-option v-for="p in panels" :key="p.panel_id" :label="p.display_name" :value="p.panel_id" />
          </el-select>
        </label>
        <label>临床诊断
          <el-select v-model="dx" :disabled="busy" aria-label="临床诊断" placeholder="选择与原报告一致的诊断" @change="reset">
            <el-option v-for="d in diagnoses" :key="d" :label="d" :value="d" />
          </el-select>
        </label>
      </div>
      <el-tabs v-model="tab" @tab-change="reset">
        <el-tab-pane name="find" label="生成药物表与解析">
          <label for="variants">检出基因或位点</label>
          <el-input id="variants" v-model="query" type="textarea" :rows="4" :maxlength="12000" :disabled="busy"
            placeholder="每行输入一个位点，也可只输入基因名查阅资料" @input="clearRows" />
          <div class="bar hint">
            <span>例如 <button class="example" @click="example">EGFR NM_005228.5 c.2582T&gt;A p.L861Q</button></span>
            <el-button type="primary" :disabled="!dx || !query.trim()" :loading="busy" @click="run">查找关联并生成</el-button>
          </div>
        </el-tab-pane>
        <el-tab-pane name="import" label="批量提取">
          <p>同一批文件须属于相同项目和诊断。仅提取可识别的药物表和解析，不保存原件。每批最多 10 份 DOCX，单份不超过 40 MB，合计不超过 120 MB。</p>
          <div class="drop">
            <el-icon :size="28"><UploadFilled /></el-icon>
            <strong>{{ files.length ? '已选择 ' + files.length + ' 份报告' : '点击选择或拖入历史报告' }}</strong>
            <input :key="uploadKey" aria-label="选择历史报告" type="file" multiple accept=".docx" :disabled="busy" @change="choose">
          </div>
          <div class="bar hint">
            <span>仅上传已获授权的脱敏终稿。带草稿或评审标识的文件会被拒绝。新条目须经知识库管理员审核。</span>
            <el-button type="primary" :loading="busy" :disabled="!files.length || !dx" @click="upload">提取并送审</el-button>
          </div>
          <p v-for="r in receipts" :key="r.index" class="receipt" :class="{ warn: r.error || r.skipped || r.conflict }">
            第 {{ r.index }} 份 · {{ r.error || ('新增 ' + r.added + ' · 重复 ' + r.duplicate + ' · 其中有冲突 ' + r.conflict) }}
            <span v-if="r.skipped"> · 跳过 {{ r.skipped }} 行，请检查位点格式和脱敏情况</span>
          </p>
        </el-tab-pane>
        <el-tab-pane v-if="manager" name="review" label="入库审核">
          <div class="bar filters">
            <el-select v-model="status" aria-label="审核状态" @change="refreshList">
              <el-option v-for="(label, key) in states" :key="key" :value="key" :label="label" />
            </el-select>
            <el-input v-model="gene" placeholder="按基因筛选" clearable maxlength="40" @keyup.enter="refreshList" @clear="refreshList" />
            <el-button type="primary" :loading="busy" :disabled="!dx" @click="refreshList">查询</el-button>
          </div>
        </el-tab-pane>
      </el-tabs>
    </section>
    <el-alert v-if="error" type="error" :title="error" :closable="false" />
    <template v-if="loaded && tab!=='import'">
      <div class="bar results">
        <h2>{{ tab==='find' ? '检索结果' : '审核记录' }} · {{ total }}</h2>
        <el-button v-if="selected.length" type="primary" @click="copySelected">合并复制 {{ selected.length }} 条</el-button>
      </div>
      <p v-if="missing.length" class="warn">第 {{ missing.join('、') }} 行未找到同范围条目，请核对位点或补充历史报告。</p>
      <p v-if="tab==='find' && total>100">仅显示前 100 条，请补充具体位点。</p>
      <el-empty v-if="!rows.length" :image-size="64" :description="tab==='find' ? '暂无匹配的项目规则或已审核资料' : '当前筛选条件下没有记录'" />
      <DrugExtract v-for="row in rows" :key="row.id" :row="row" :copy="tab==='find' && row.match==='exact'">
        <template v-if="tab==='find'">
          <el-checkbox v-if="row.match==='exact'" v-model="selected" :value="row.id">选中</el-checkbox>
        </template>
        <el-button v-else plain @click="open(row)">审核及记录</el-button>
      </DrugExtract>
      <el-pagination v-if="tab==='review' && total>20" v-model:current-page="page" :page-size="20" :total="total" layout="prev,pager,next" @current-change="run" />
    </template>
    <el-dialog v-model="showReview" title="审核历史条目" width="min(760px,94vw)" destroy-on-close>
      <template v-if="active">
        <strong>{{ active.panel_id }} · {{ active.diagnosis }}</strong>
        <DrugExtract :row="active" />
        <el-input v-model="reason" class="reason" type="textarea" :rows="2" placeholder="填写审核依据或退回原因，不含患者信息" maxlength="300" />
        <el-checkbox v-if="active.status==='pending'" v-model="verified">已核对脱敏、诊断、位点组合、药物方向和证据原文</el-checkbox>
        <p v-if="reviewError" class="warn">{{ reviewError }}</p>
      </template>
      <template #footer>
        <el-button @click="showReview=false">取消</el-button>
        <template v-if="active?.status==='pending'">
          <el-button :disabled="!ready" @click="decide('rejected')">驳回</el-button>
          <el-button type="primary" :disabled="!ready || !verified" @click="decide('approved')">审核通过</el-button>
        </template>
        <el-button v-else-if="active?.status==='approved'" type="danger" :disabled="!ready" @click="decide('revoked')">撤销使用</el-button>
        <el-button v-else :disabled="!ready" @click="decide('pending')">重新送审</el-button>
      </template>
    </el-dialog>
    <el-dialog v-model="showCopy" title="请全选后复制" width="min(700px,94vw)">
      <el-input readonly type="textarea" :rows="14" :model-value="manual" />
    </el-dialog>
  </main>
</template>
<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { Download, UploadFilled } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { isAxiosError } from 'axios'
import DrugExtract from '@/components/DrugExtract.vue'
import { knowledgeApi, type PanelKnowledgeSummary } from '@/api/knowledge'
import { drugLibrary, type DrugRecord, type ImportResult } from '@/api/drugLibrary'
import { copyDrugs, drugContent, loci } from '@/utils/drugCopy'
import { useAuthStore } from '@/stores/auth'

const auth = useAuthStore()
const manager = computed(() => ['admin','knowledge_manager'].includes(auth.user?.role || ''))
const panels = ref<PanelKnowledgeSummary[]>([])
const panel = ref('lung_588_pdl1')
const diagnoses = ref<string[]>([])
const dx = ref('')
const scope = computed(() => ({ panel_id: panel.value, diagnosis: dx.value }))
const tab = ref('find')
const status = ref('pending')
const states = { pending: '待审核', approved: '已通过', rejected: '已驳回', revoked: '已撤销', all: '全部状态' }
const gene = ref('')
const error = ref('')
const busy = ref(false)
const exporting = ref(false)
const query = ref('')
const rows = ref<DrugRecord[]>([])
const selected = ref<string[]>([])
const missing = ref<number[]>([])
const files = ref<File[]>([])
const uploadKey = ref(0)
const receipts = ref<ImportResult[]>([])
const page = ref(1)
const loaded = ref(false)
const total = ref(0)
const active = ref<DrugRecord>()
const showReview = ref(false)
const reason = ref('')
const verified = ref(false)
const reviewError = ref('')
const showCopy = ref(false)
const manual = ref('')
const ready = computed(() => reason.value.trim().length >= 3 && !busy.value)
let request = 0
function message(e: unknown) {
  const detail = isAxiosError(e) && e.response?.data?.detail
  return typeof detail === 'string' ? detail : '操作未完成，请检查输入或稍后重试'
}
function clearRows() {
  rows.value = []; selected.value = []; missing.value = []; loaded.value = false; error.value = ''
}
function reset() {
  request++; busy.value = false; clearRows(); files.value = []; receipts.value = []; uploadKey.value++; page.value = 1
  if (tab.value === 'review' && dx.value) void run()
}
async function resetPanel() {
  dx.value = ''; diagnoses.value = []; reset()
  const id = panel.value
  try {
    const data = await drugLibrary.diagnoses(id)
    if (panel.value === id) diagnoses.value = data
  } catch (e) { error.value = message(e) }
}
onMounted(async () => {
  try { panels.value = (await knowledgeApi.getPanels()).panels; await resetPanel() }
  catch (e) { error.value = message(e) }
})
function example() { query.value = 'EGFR NM_005228.5 c.2582T>A p.L861Q'; clearRows() }
function refreshList() { page.value = 1; void run() }
async function run() {
  if (!dx.value) return
  const id = ++request
  clearRows(); busy.value = true
  try {
    const data = tab.value === 'review' ? await drugLibrary.reviewList(scope.value,status.value,page.value,gene.value.trim()) : await drugLibrary.lookup(scope.value,query.value)
    if (id !== request) return
    rows.value = data.items; total.value = data.total; missing.value = data.missing || []; loaded.value = true
  } catch (e) { if (id === request) error.value = message(e) }
  finally { if (id === request) busy.value = false }
}
function choose(e: Event) {
  files.value = Array.from((e.target as HTMLInputElement).files || [])
  error.value = ''; receipts.value = []
}
async function upload() {
  if (files.value.length > 10 || files.value.some(f => !/\.docx$/i.test(f.name) || f.size > 40*1024*1024)
    || files.value.reduce((a,f) => a + f.size,0) > 120*1024*1024) {
    error.value = '请检查文件类型、数量及大小'; return
  }
  const id = ++request
  busy.value = true; error.value = ''
  try {
    const data = await drugLibrary.upload(scope.value,files.value)
    if (request === id) { receipts.value = data; files.value = []; uploadKey.value++ }
  } catch (e) { if (id === request) error.value = message(e) }
  finally { if (id === request) busy.value = false }
}
function open(row: DrugRecord) {
  active.value = row; reason.value = ''; verified.value = false; reviewError.value = ''; showReview.value = true
}
async function decide(next: string) {
  if (!active.value) return
  busy.value = true
  try {
    await drugLibrary.decide(active.value,next,reason.value,verified.value)
    showReview.value = false; ElMessage.success('已保存审核决定'); await run()
  } catch (e) { reviewError.value = message(e) }
  finally { busy.value = false }
}
async function download() {
  exporting.value = true; error.value = ''
  try { await drugLibrary.download(panel.value) }
  catch (e) { error.value = message(e) }
  finally { exporting.value = false }
}
async function copySelected() {
  const chosen = rows.value.filter(r => selected.value.includes(r.id))
  const keys = chosen.flatMap(r => loci(r).split('\n'))
  if (new Set(keys).size !== keys.length) { ElMessage.warning('同一位点有多个来源，请对照后只选一个版本'); return }
  const content = drugContent(chosen,'all')
  try { ElMessage.success(await copyDrugs(content)) }
  catch { manual.value = content.text; showCopy.value = true }
}
</script>
<style scoped>
.workbench{max-width:1100px;margin:auto;padding:10px 0 44px;color:#163949}
.bar{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:12px}
h1,h2,p{margin:0}
h1{font-size:25px;letter-spacing:.03em}
h2{font-size:18px}
p,.hint{color:#566e80;font-size:14px;line-height:1.7;margin-top:7px}
.paper{background:#fff;border:1px solid #dbe5ec;border-radius:14px;padding:24px;margin:22px 0;box-shadow:0 5px 18px #28416305}
.context{display:grid;grid-template-columns:1.5fr 1fr;gap:20px;margin-bottom:18px}
label{font-size:14px;font-weight:600;display:block;margin-bottom:10px}
.el-select,.reason,.results,.el-pagination{margin-top:12px}
.hint{margin-top:16px;font-size:13px}
.example{cursor:pointer;font:13px ui-monospace,monospace;border:0;border-bottom:1px dashed #87babc;color:#0b737d;background:none;text-align:left}
.drop{display:flex;align-items:center;justify-content:center;gap:10px;border:1px dashed #8bafb9;background:#f6fbfb;min-height:110px;position:relative;border-radius:9px;margin-top:12px;color:#176d78}
.drop input{position:absolute;inset:0;width:100%;height:100%;opacity:0;cursor:pointer}
.drop:focus-within{outline:2px solid #007a85}
.filters{flex-wrap:nowrap}
.filters .el-select{max-width:180px;margin-top:0}
.warn{color:#a05210}
.receipt{padding:6px 12px;background:#f5f8fb;border-radius:4px}
@media(max-width:650px){.paper{padding:14px}.context{grid-template-columns:1fr;gap:4px}.hint .el-button{width:100%}.filters{flex-wrap:wrap}}
</style>
