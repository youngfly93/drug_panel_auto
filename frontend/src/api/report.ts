import client from './client'

export interface GenerateRequest {
  upload_id?: string
  clinical_info: Record<string, any>
  project_type?: string | null
  project_name?: string | null
  template_name?: string | null
  expected_case_id?: string
  isolate_historical_knowledge?: boolean
  pdl1_workbook?: File
  strict_mode?: boolean
  template_contract_mode?: string
  reference_gate_mode?: 'available' | 'required'
  qa_visual_render?: 'none' | 'first' | 'all' | null
  qa_visual_render_required?: boolean | null
  qa_visual_render_dpi?: number | null
  qa_visual_render_timeout_seconds?: number | null
}

export interface GenerateResult {
  task_id: string
  success: boolean
  output_file: string | null
  output_filename?: string | null
  output_file_base64?: string | null
  field_provenance_file?: string | null
  qa_report_file?: string | null
  report_summary_file?: string | null
  qa_status?: string | null
  qa_issues?: Array<Record<string, any>>
  visual_render?: Record<string, any> | null
  template_identity?: Record<string, any> | null
  generation_id?: string | null
  stage_results?: Array<Record<string, any>>
  stage_results_file?: string | null
  diff_status?: string | null
  diff_gate_passed?: boolean | null
  diff_reference_id?: string | null
  diff_reference_name?: string | null
  diff_auto_ran?: boolean
  duration_seconds: number | null
  errors: string[]
  warnings: string[]
}

export interface BatchGenerateResult {
  task_id: string
  status: string
  total_files: number
  retry_files?: number
  idempotency_key?: string
  idempotent_replay?: boolean
  accept_duration_ms?: number
}

export interface TaskStatus {
  id: string
  task_type: string
  status: string
  project_type: string | null
  total_files: number
  completed_files: number
  failed_files: number
  cancelled_files?: number
  pending_files?: number
  running_files?: number
  status_counts?: Record<string, number>
  output_path: string | null
  field_provenance_file?: string | null
  qa_report_file?: string | null
  report_summary_file?: string | null
  qa_status?: string | null
  generation_id?: string | null
  stage_results_file?: string | null
  stage_results?: Array<Record<string, any>>
  diff_report_file?: string | null
  diff_markdown_file?: string | null
  diff_status?: string | null
  diff_gate_passed?: boolean | null
  diff_reference_id?: string | null
  diff_reference_name?: string | null
  created_at: string | null
  started_at?: string | null
  completed_at?: string | null
  duration_seconds: number | null
  errors: string[]
  warnings: string[]
}

export interface BatchResultItem {
  index: number
  excel_filename: string
  status: string
  output_path?: string | null
  output_filename?: string | null
  download_url?: string | null
  report_summary_file?: string | null
  qa_status?: string | null
  project_type?: string | null
  project_name?: string | null
  clinical_info?: Record<string, any>
  duration_seconds?: number | null
  errors: string[]
  warnings: string[]
  validation?: Record<string, any>
}

export interface BatchResults {
  task_id: string
  status: string
  total_files: number
  completed_files: number
  failed_files: number
  cancelled_files?: number
  pending_files?: number
  running_files?: number
  status_counts?: Record<string, number>
  output_root?: string | null
  items: BatchResultItem[]
  batch_report?: Record<string, any> | null
}

export interface QualityGateIssue {
  level: 'blocker' | 'warning' | 'info' | string
  code: string
  message: string
  scope?: string
}

export interface ReviewState {
  schema_version?: string
  task_id: string
  status: 'draft' | 'reviewed' | 'delivered' | 'rejected' | string
  status_label?: string
  updated_at?: string | null
  updated_by?: string | null
  note?: string | null
  history?: Array<Record<string, any>>
}

export interface OperationAuditItem {
  id: number
  action: string
  resource_type?: string | null
  resource_id?: string | null
  created_at?: string | null
  operator?: string | null
  details: Record<string, any>
}

export interface OperationAuditLog {
  task_id: string
  items: OperationAuditItem[]
}

export interface QualityGate {
  schema_version?: string
  task_id: string
  task_type: string
  status: 'PASS' | 'BLOCKED' | string
  passed: boolean
  generated_at?: string
  blockers: number
  warnings: number
  issues: QualityGateIssue[]
  metrics?: Record<string, any>
  diff?: Record<string, any>
  review?: ReviewState
}

export interface RenderedPage {
  filename: string
  url: string
}

export interface VisualRenderResult {
  requested: 'first' | 'all'
  status: 'PASS' | 'WARN' | 'FAIL' | string
  message: string
  rendered_pages: RenderedPage[]
  output_dir?: string | null
  error?: string | null
  stage?: string | null
  command?: string[]
  stdout_tail?: string
  stderr_tail?: string
}

export interface ReportSummary {
  reviewed_drug_matches?: Array<import('./drugLibrary').DrugRecord & { in_word: boolean }>
  diagnosis_review?: {
    state: 'consistent' | 'conflict' | 'missing'
    clinical: string
    ihc: string
    ngs?: string[]
    sheet: number
    row: number
  }
  targeted_evidence_gaps?: Array<{
    gene: string
    variant_site: string
    gene_class: string
    transcript?: string
    review_sources?: Array<{
      source: string
      candidate: string
      citation: string
      url: string
      reason: string
      review_id?: string
      review?: {
        status: string
        checks: { field: string; label: string; state: string }[]
      }
    }>
  }>
  ihc?: {
    tps?: string
    cps?: string
    result?: string
    clone?: string
    sheet?: number
    row?: number
    source?: 'ihc_workbook' | 'form' | 'missing'
  }
  knowledge_review?: {
    action?: 'warn_only' | 'suppress_unsafe_fields'
    issue_count?: number
    rows?: Array<{
      issue_id: string
      gene: string
      field: string
      reason: 'term' | 'source_scope'
      matched_terms: string[]
      sources: { file: string; location: string; match: string }[]
    }>
  }
  cnv_sources?: {
    state?: string
    review_genes?: string[]
    conflict_genes?: string[]
    genes?: Record<string, { state: string; records: {
      row: number | null; field: string | null; kind?: string
    }[] }>
  }
  case_result?: {
    id: string
    template_id?: string
    states?: Record<string, { state: string; source: string }>
  }
  schema_version?: string
  generation_id?: string | null
  project_type?: string | null
  project_name?: string | null
  output_file?: string | null
  generated_at?: string
  panel?: {
    status?: string | null
    template_status?: string | null
  }
  template?: {
    id?: string | null
    version?: string | null
    status?: string | null
    filename?: string | null
    sha256?: string | null
    is_default?: boolean
  }
  patient?: Record<string, any>
  biomarkers?: {
    tmb?: Record<string, any>
    msi?: Record<string, any>
    immune?: Record<string, any>
  }
  variants?: {
    total?: number | null
    drug_related?: number | null
    summary_count?: number | null
    by_class?: Record<string, number>
    key_rows?: Array<Record<string, any>>
    summary_rows?: Array<Record<string, any>>
  }
  drugs?: {
    targeted_count?: number | null
    targeted_status?: string | null
    chemotherapy_count?: number | null
    chemotherapy_status?: string | null
    targeted_rows?: Array<Record<string, any>>
    chemotherapy_rows?: Array<Record<string, any>>
  }
  qa?: {
    status?: string | null
    issue_count?: number
    errors?: number
    warnings?: number
  }
  manual_review?: string[]
}

export interface ReportDiffIssue {
  level: 'error' | 'warning' | string
  section?: string
  code: string
  message: string
}

export interface ReportDiffResult {
  status: 'PASS' | 'WARN' | 'FAIL' | string
  summary: {
    failures?: number
    warnings?: number
    text_similarity?: number | null
    table_count?: {
      reference?: number | null
      candidate?: number | null
    }
    total_reports?: number
    matched_references?: number
    pass?: number
    warn?: number
    fail?: number
    skip?: number
    blocked?: number
  }
  issues?: ReportDiffIssue[]
  sections?: Record<string, any>
  items?: Array<Record<string, any>>
  gate?: {
    fail_on: 'fail' | 'warn'
    passed: boolean
  }
  reference_report?: {
    id?: string
    panel_id?: string
    case_id?: string
    name?: string
    original_filename?: string
    active?: boolean
    source?: string
  }
  download_urls?: {
    json?: string
    markdown?: string
  }
}

export interface DownloadResult {
  filename: string
  bytes: number
  attempts: number
}

export interface DownloadProgress {
  receivedBytes: number
  expectedBytes: number | null
  percent: number | null
  attempt: number
  maxAttempts: number
  resumed: boolean
}

export interface DownloadOptions {
  fallbackFilename?: string
  timeoutMs?: number
  stallTimeoutMs?: number
  retries?: number
  retryDelayMs?: number
  onRetry?: (nextAttempt: number, maxAttempts: number, error: any) => void
  onProgress?: (progress: DownloadProgress) => void
}

function buildReportFileForm(file: File, req: Omit<GenerateRequest, 'upload_id'>): FormData {
  const form = new FormData()
  form.append('file', file)
  form.append('clinical_info', JSON.stringify(req.clinical_info || {}))
  if (req.project_type) form.append('project_type', req.project_type)
  if (req.project_name) form.append('project_name', req.project_name)
  if (req.template_name) form.append('template_name', req.template_name)
  if (req.pdl1_workbook) form.append('pdl1_workbook', req.pdl1_workbook)
  if (req.isolate_historical_knowledge) form.append('isolate_historical_knowledge', 'true')
  if (req.expected_case_id) form.append('expected_case_id', req.expected_case_id)
  if (req.strict_mode !== undefined) form.append('strict_mode', String(req.strict_mode))
  if (req.template_contract_mode) {
    form.append('template_contract_mode', req.template_contract_mode)
  }
  if (req.reference_gate_mode) {
    form.append('reference_gate_mode', req.reference_gate_mode)
  }
  if (req.qa_visual_render) form.append('qa_visual_render', req.qa_visual_render)
  if (req.qa_visual_render_required !== undefined && req.qa_visual_render_required !== null) {
    form.append('qa_visual_render_required', String(req.qa_visual_render_required))
  }
  if (req.qa_visual_render_dpi !== undefined && req.qa_visual_render_dpi !== null) {
    form.append('qa_visual_render_dpi', String(req.qa_visual_render_dpi))
  }
  if (
    req.qa_visual_render_timeout_seconds !== undefined
    && req.qa_visual_render_timeout_seconds !== null
  ) {
    form.append(
      'qa_visual_render_timeout_seconds',
      String(req.qa_visual_render_timeout_seconds),
    )
  }
  return form
}

function parseContentDispositionFilename(disposition: string, fallback: string): string {
  const filenameStar = disposition.match(/(?:^|;)\s*filename\*=([^;]+)/i)?.[1]
  if (filenameStar) {
    const raw = filenameStar.trim().replace(/^"|"$/g, '')
    const encoded = raw.includes("''") ? raw.split("''").slice(1).join("''") : raw
    try {
      return decodeURIComponent(encoded)
    } catch {
      return encoded || fallback
    }
  }

  const filename = disposition.match(/(?:^|;)\s*filename="?([^";]+)"?/i)?.[1]
  if (filename) {
    try {
      return decodeURIComponent(filename.trim())
    } catch {
      return filename.trim() || fallback
    }
  }

  return fallback
}

async function parseErrorPayload(data: any): Promise<string | null> {
  if (!data) return null
  if (typeof data === 'string') {
    try {
      const parsed = JSON.parse(data)
      return parsed.detail || parsed.error || parsed.message || data
    } catch {
      return data
    }
  }
  if (data instanceof Blob) {
    const text = await data.text()
    if (!text) return null
    try {
      const parsed = JSON.parse(text)
      return parsed.detail || parsed.error || parsed.message || text
    } catch {
      return text
    }
  }
  if (typeof data === 'object') {
    return data.detail || data.error || data.message || null
  }
  return null
}

async function buildApiErrorMessage(error: any, fallback: string): Promise<string> {
  const status = error?.response?.status
  const payloadMessage = await parseErrorPayload(error?.response?.data)
  if (payloadMessage) return payloadMessage
  if (status === 401) return '登录已过期，请重新登录'
  if (status === 404) return '报告文件不存在或已过期，请重新生成后下载'
  if (error?.code === 'ECONNABORTED') return '请求超时，请稍后重试'
  if (error?.message === 'Network Error') return '网络连接失败，请检查服务是否在线'
  return error?.message || fallback
}

function normalizeApiDownloadPath(path: string): string {
  const trimmed = path.trim()
  if (trimmed.startsWith('/api/v1/')) return trimmed.slice('/api/v1'.length)
  if (trimmed.startsWith('/')) return trimmed
  return `/${trimmed}`
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => window.setTimeout(resolve, ms))
}

function parsePositiveNumber(raw: string | null | undefined): number | null {
  if (!raw) return null
  const value = Number(raw)
  return Number.isFinite(value) && value > 0 ? value : null
}

function expectedDownloadBytes(headers: Headers): number | null {
  return (
    parsePositiveNumber(headers.get('x-reportgen-download-bytes'))
    || parsePositiveNumber(headers.get('content-length'))
  )
}

function contentRangeTotal(value: string | null): number | null {
  const total = value?.match(/\/(\d+)$/)?.[1]
  return parsePositiveNumber(total)
}

function isRetryableDownloadError(error: any): boolean {
  if (error?.retryable) return true
  const status = error?.response?.status || error?.status
  if (!status) return true
  return status === 408 || status === 425 || status === 429 || status >= 500
}

function saveBlob(blob: Blob, filename: string): void {
  const url = window.URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  link.remove()
  window.URL.revokeObjectURL(url)
}

async function buildFetchDownloadError(response: Response): Promise<Error> {
  let message = `下载失败：HTTP ${response.status}`
  try {
    const text = await response.text()
    if (text) {
      try {
        const parsed = JSON.parse(text)
        message = parsed.detail || parsed.error || parsed.message || text
      } catch {
        message = text
      }
    }
  } catch {
    // Keep the HTTP status fallback.
  }
  const error = new Error(message)
  ;(error as any).status = response.status
  return error
}

async function downloadBlobWithResume(
  apiPath: string,
  options: Required<Pick<DownloadOptions, 'fallbackFilename' | 'timeoutMs' | 'stallTimeoutMs' | 'retries' | 'retryDelayMs'>>,
  onRetry?: DownloadOptions['onRetry'],
  onProgress?: DownloadOptions['onProgress'],
): Promise<DownloadResult & { blob: Blob }> {
  const chunks: Uint8Array[] = []
  const basePath = String(client.defaults.baseURL || '/api/v1').replace(/\/$/, '')
  const fetchPath = `${basePath}${apiPath}`
  let receivedBytes = 0
  let expectedBytes: number | null = null
  let filename = options.fallbackFilename
  let contentType = 'application/octet-stream'
  let lastError: any = null
  const emitProgress = (attempt: number) => {
    onProgress?.({
      receivedBytes,
      expectedBytes,
      percent: expectedBytes ? Math.min(100, Math.round((receivedBytes / expectedBytes) * 100)) : null,
      attempt,
      maxAttempts: options.retries,
      resumed: receivedBytes > 0,
    })
  }

  for (let attempt = 1; attempt <= options.retries; attempt += 1) {
    const controller = new AbortController()
    let stallTimer: number | undefined
    let timeoutTimer: number | undefined
    const clearTimers = () => {
      if (stallTimer !== undefined) window.clearTimeout(stallTimer)
      if (timeoutTimer !== undefined) window.clearTimeout(timeoutTimer)
      stallTimer = undefined
      timeoutTimer = undefined
    }
    const refreshStallTimer = () => {
      if (stallTimer !== undefined) window.clearTimeout(stallTimer)
      stallTimer = window.setTimeout(() => controller.abort(), options.stallTimeoutMs)
    }

    try {
      refreshStallTimer()
      timeoutTimer = window.setTimeout(() => controller.abort(), options.timeoutMs)
      const headers = new Headers()
      const token = localStorage.getItem('token')
      if (token) headers.set('Authorization', `Bearer ${token}`)
      if (receivedBytes > 0) headers.set('Range', `bytes=${receivedBytes}-`)

      const response = await fetch(fetchPath, {
        headers,
        signal: controller.signal,
      })
      if (!response.ok) throw await buildFetchDownloadError(response)

      const disposition = response.headers.get('content-disposition') || ''
      filename = parseContentDispositionFilename(disposition, filename)
      contentType = response.headers.get('content-type') || contentType
      if (response.status === 206) {
        expectedBytes = (
          contentRangeTotal(response.headers.get('content-range'))
          || expectedDownloadBytes(response.headers)
          || expectedBytes
        )
      } else {
        if (receivedBytes > 0) {
          chunks.length = 0
          receivedBytes = 0
        }
        expectedBytes = expectedDownloadBytes(response.headers) || expectedBytes
      }

      if (!response.body) {
        const blob = await response.blob()
        const part = new Uint8Array(await blob.arrayBuffer())
        chunks.push(part)
        receivedBytes += part.byteLength
        refreshStallTimer()
        emitProgress(attempt)
      } else {
        const reader = response.body.getReader()
        while (true) {
          const { done, value } = await reader.read()
          if (done) break
          if (value?.byteLength) {
            chunks.push(value)
            receivedBytes += value.byteLength
            refreshStallTimer()
            emitProgress(attempt)
          }
        }
      }

      clearTimers()
      if (expectedBytes !== null && receivedBytes !== expectedBytes) {
        const error = new Error(
          `下载文件不完整：已收到 ${receivedBytes} 字节，应为 ${expectedBytes} 字节`,
        )
        ;(error as any).retryable = true
        throw error
      }

      return {
        filename,
        bytes: receivedBytes,
        attempts: attempt,
        blob: new Blob(chunks, { type: contentType }),
      }
    } catch (error: any) {
      clearTimers()
      lastError = error?.name === 'AbortError'
        ? new Error('下载连接长时间无进展，正在重试')
        : error
      ;(lastError as any).attempts = attempt
      if (error?.name === 'AbortError') {
        ;(lastError as any).retryable = true
      }
      if (attempt >= options.retries || !isRetryableDownloadError(lastError)) break
      onRetry?.(attempt + 1, options.retries, lastError)
      await sleep(options.retryDelayMs * attempt)
    }
  }

  throw lastError || new Error('报告下载失败')
}

export const reportApi = {
  async generate(req: GenerateRequest): Promise<GenerateResult> {
    const { data } = await client.post('/reports/generate', req)
    return data.data
  },

  async uploadFeedback(
    taskId: string,
    file: File | null,
    note: string,
    context: { section: string; actual: string; expected: string; file_index?: number },
  ): Promise<{ sample_id: string; filename: string; size: number }> {
    const form = new FormData()
    if (file) form.append('file', file)
    form.append('note', note)
    for (const [key, value] of Object.entries(context)) {
      if (value !== undefined) form.append(key, String(value))
    }
    const { data } = await client.post(`/reports/${taskId}/feedback`, form, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: 120000,
    })
    return data.data
  },

  buildFileForm(file: File, req: Omit<GenerateRequest, 'upload_id'>): FormData {
    return buildReportFileForm(file, req)
  },

  async previewFromFile(file: File, req: Omit<GenerateRequest, 'upload_id'>): Promise<ReportSummary> {
    const { data } = await client.post('/reports/preview-file', buildReportFileForm(file, req), {
      timeout: 120000,
    })
    return data.data
  },

  async generateFromFile(file: File, req: Omit<GenerateRequest, 'upload_id'>): Promise<GenerateResult> {
    const form = buildReportFileForm(file, req)
    const { data } = await client.post('/reports/generate-file', form, {
      timeout: 180000,
    })
    return data.data
  },

  async generateFromFileAsync(file: File, req: Omit<GenerateRequest, 'upload_id'>): Promise<GenerateResult> {
    const form = buildReportFileForm(file, req)
    const { data } = await client.post('/reports/generate-file-async', form)
    return data.data
  },

  async generateBatchFromFiles(
    files: File[],
    req: Omit<GenerateRequest, 'upload_id'>,
    idempotencyKey: string,
  ): Promise<BatchGenerateResult> {
    const form = new FormData()
    files.forEach((file) => form.append('files', file))
    form.append('clinical_info', JSON.stringify(req.clinical_info || {}))
    if (req.project_type) form.append('project_type', req.project_type)
    if (req.project_name) form.append('project_name', req.project_name)
    if (req.template_name) form.append('template_name', req.template_name)
    if (req.template_contract_mode) {
      form.append('template_contract_mode', req.template_contract_mode)
    }
    if (req.reference_gate_mode) {
      form.append('reference_gate_mode', req.reference_gate_mode)
    }
    const { data } = await client.post('/reports/batch-files', form, {
      headers: { 'Idempotency-Key': idempotencyKey },
      // Multipart 上传时间与服务端建档时间不同；服务端必须在接收后秒回。
      // 不再用浏览器固定 90s 去等后台富集或报告生成。
      timeout: 0,
    })
    return data.data
  },

  async getTaskStatus(taskId: string): Promise<TaskStatus> {
    const { data } = await client.get(`/reports/${taskId}`)
    return data.data
  },

  async getBatchResults(taskId: string): Promise<BatchResults> {
    const { data } = await client.get(`/reports/${taskId}/batch-results`)
    return data.data
  },

  async retryBatchFailed(taskId: string, includeCancelled = false): Promise<BatchGenerateResult> {
    const { data } = await client.post(`/reports/${taskId}/batch/retry-failed`, null, {
      params: { include_cancelled: includeCancelled },
    })
    return data.data
  },

  async cancelTask(taskId: string): Promise<void> {
    await client.delete(`/tasks/${taskId}`)
  },

  async getQualityGate(taskId: string): Promise<QualityGate> {
    const { data } = await client.get(`/reports/${taskId}/quality-gate`)
    return data.data
  },

  async getReviewState(taskId: string): Promise<ReviewState> {
    const { data } = await client.get(`/reports/${taskId}/review-state`)
    return data.data
  },

  async getAuditLog(taskId: string, limit = 50): Promise<OperationAuditLog> {
    const { data } = await client.get(`/reports/${taskId}/audit-log`, {
      params: { limit },
    })
    return data.data
  },

  async updateReviewState(
    taskId: string,
    req: {
      status: 'draft' | 'reviewed' | 'delivered' | 'rejected' | string
      note?: string | null
      override_gate?: boolean
      evidence_sha256?: string
    },
  ): Promise<ReviewState> {
    const { data } = await client.post(`/reports/${taskId}/review-state`, req)
    return data.data
  },

  async getQaReport(taskId: string): Promise<Record<string, any>> {
    const { data } = await client.get(`/reports/${taskId}/qa`)
    return data.data
  },

  async getReportSummary(taskId: string): Promise<ReportSummary> {
    const { data } = await client.get(`/reports/${taskId}/summary`)
    return data.data
  },

  async getFieldProvenance(taskId: string): Promise<Record<string, any>> {
    const { data } = await client.get(`/reports/${taskId}/field-provenance`)
    return data.data
  },

  async getStageResults(taskId: string): Promise<Record<string, any>> {
    const { data } = await client.get(`/reports/${taskId}/stage-results`)
    return data.data
  },

  async renderVisual(
    taskId: string,
    params: { mode?: 'first' | 'all'; dpi?: number; timeout_seconds?: number } = {},
  ): Promise<VisualRenderResult> {
    const { data } = await client.post(`/reports/${taskId}/visual-render`, null, { params })
    return data.data
  },

  async getVisualRenderPage(taskId: string, filename: string): Promise<Blob> {
    const { data } = await client.get(
      `/reports/${taskId}/visual-render/pages/${encodeURIComponent(filename)}`,
      { responseType: 'blob' },
    )
    return data
  },

  async compareReport(
    taskId: string,
    reference: File,
    params: { fail_on?: 'fail' | 'warn'; max_samples?: number } = {},
  ): Promise<ReportDiffResult> {
    const formData = new FormData()
    formData.append('reference', reference)
    const { data } = await client.post(`/reports/${taskId}/diff`, formData, {
      params,
      headers: { 'Content-Type': 'multipart/form-data' },
    })
    return data.data
  },

  async compareReportWithRegisteredReference(
    taskId: string,
    params: { fail_on?: 'fail' | 'warn'; max_samples?: number } = {},
  ): Promise<ReportDiffResult> {
    const { data } = await client.post(`/reports/${taskId}/diff/auto`, null, { params })
    return data.data
  },

  async compareBatchWithRegisteredReferences(
    taskId: string,
    params: { fail_on?: 'fail' | 'warn'; max_samples?: number } = {},
  ): Promise<ReportDiffResult> {
    const { data } = await client.post(`/reports/${taskId}/diff/batch/auto`, null, { params })
    return data.data
  },

  async getReportDiff(taskId: string): Promise<ReportDiffResult> {
    const { data } = await client.get(`/reports/${taskId}/diff`)
    return data.data
  },

  getDiffDownloadUrl(taskId: string, artifact: 'report_diff.json' | 'report_diff.md'): string {
    return `/api/v1/reports/${taskId}/diff/download/${artifact}`
  },

  getBatchDiffDownloadUrl(taskId: string, artifact: 'batch_report_diff.json' | 'batch_report_diff.md'): string {
    return `/api/v1/reports/${taskId}/diff/batch/download/${artifact}`
  },

  getBatchDiffItemDownloadUrl(
    taskId: string,
    itemKey: string,
    artifact: 'report_diff.json' | 'report_diff.md',
  ): string {
    return `/api/v1/reports/${taskId}/diff/batch/items/${encodeURIComponent(itemKey)}/download/${artifact}`
  },

  getDownloadUrl(taskId: string): string {
    return `/api/v1/reports/${taskId}/download`
  },

  getBatchDownloadUrl(taskId: string, qaPassOnly = false): string {
    return qaPassOnly
      ? `/api/v1/reports/${taskId}/batch/download?qa=pass`
      : `/api/v1/reports/${taskId}/batch/download`
  },

  getAuditPackageUrl(taskId: string, includeFailed = true): string {
    return includeFailed
      ? `/api/v1/reports/${taskId}/audit-package`
      : `/api/v1/reports/${taskId}/audit-package?include_failed=false`
  },

  async downloadUrl(path: string, options: DownloadOptions = {}): Promise<DownloadResult> {
    const fallbackFilename = options.fallbackFilename || 'report.docx'
    const retries = Math.max(1, options.retries ?? 3)
    const timeoutMs = options.timeoutMs ?? 180000
    const stallTimeoutMs = options.stallTimeoutMs ?? 45000
    const retryDelayMs = options.retryDelayMs ?? 1200
    const apiPath = normalizeApiDownloadPath(path)

    try {
      const result = await downloadBlobWithResume(
        apiPath,
        { fallbackFilename, timeoutMs, stallTimeoutMs, retries, retryDelayMs },
        options.onRetry,
        options.onProgress,
      )
      saveBlob(result.blob, result.filename)
      return {
        filename: result.filename,
        bytes: result.bytes,
        attempts: result.attempts,
      }
    } catch (error: any) {
      const message = await buildApiErrorMessage(error, '报告下载失败')
      const attempts = Math.max(1, Number(error?.attempts || 1))
      const suffix = attempts > 1 ? `（共尝试 ${attempts} 次）` : ''
      throw new Error(`${message}${suffix}`, { cause: error })
    }
  },

  async download(taskId: string, options: DownloadOptions = {}): Promise<DownloadResult> {
    return this.downloadUrl(`/reports/${taskId}/download`, {
      fallbackFilename: `${taskId}.docx`,
      ...options,
    })
  },

  async downloadBatchZip(
    taskId: string,
    qaPassOnly = false,
    options: DownloadOptions = {},
  ): Promise<DownloadResult> {
    return this.downloadUrl(this.getBatchDownloadUrl(taskId, qaPassOnly), {
      fallbackFilename: `${taskId}${qaPassOnly ? '_qa_pass' : ''}_reports.zip`,
      timeoutMs: 180000,
      stallTimeoutMs: 45000,
      retries: 5,
      ...options,
    })
  },

  async downloadAuditPackage(
    taskId: string,
    includeFailed = true,
    options: DownloadOptions = {},
  ): Promise<DownloadResult> {
    return this.downloadUrl(this.getAuditPackageUrl(taskId, includeFailed), {
      fallbackFilename: `${taskId}_audit_package.zip`,
      timeoutMs: 180000,
      stallTimeoutMs: 45000,
      retries: 5,
      ...options,
    })
  },

  downloadInline(result: GenerateResult): void {
    if (!result.output_file_base64) {
      throw new Error('报告内容不存在')
    }
    const binary = window.atob(result.output_file_base64)
    const bytes = new Uint8Array(binary.length)
    for (let i = 0; i < binary.length; i += 1) {
      bytes[i] = binary.charCodeAt(i)
    }
    const blob = new Blob([bytes], {
      type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    })
    saveBlob(blob, result.output_filename || `${result.task_id}.docx`)
  },
}
