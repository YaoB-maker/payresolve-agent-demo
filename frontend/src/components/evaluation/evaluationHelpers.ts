import { asBoolean, asNumber, asRecord, asString, firstDefined, isRecord, unwrapList, unwrapObject, type UnknownRecord } from '../../types'

export function evalSummaryRecord(evaluation: unknown): UnknownRecord {
  const root = unwrapObject(evaluation, ['evaluation', 'latest', 'report'])
  const summary = firstDefined(root.summary, root.metrics, root.stats)
  return {
    ...root,
    ...(isRecord(summary) ? summary : {}),
  }
}

export function normalizeEvaluationResults(evaluation: unknown): UnknownRecord[] {
  const root = unwrapObject(evaluation, ['evaluation', 'latest', 'report'])
  const direct = firstDefined(root.results, root.cases, root.samples, root.items)
  if (Array.isArray(direct)) return direct.map((item) => (isRecord(item) ? item : { actual: asString(item) }))
  return []
}

export function evaluationModeLabel(evaluation: unknown): {
  label: string
  source: 'script' | 'agnes' | 'unknown'
  raw: string
} {
  const root = evalSummaryRecord(evaluation)
  const raw = asString(
    firstDefined(root.model, root.model_name, root.model_mode, root.run_mode, root.trace_model),
  ).trim()
  const normalized = raw.toLowerCase()
  if (normalized.includes('script') || normalized.includes('deterministic') || root.mode === 'script') {
    return { label: 'Demo Script · 离线确定性', source: 'script', raw }
  }
  if (normalized.includes('agnes') || root.mode === 'agnes') {
    return { label: raw ? `Agnes · ${raw}` : 'Agnes · agnes-3.0-flash', source: 'agnes', raw }
  }
  return { label: raw || '模型来源未返回', source: 'unknown', raw }
}

export function formatMetricValue(value: unknown): string {
  if (value === undefined || value === null || value === '') return '--'
  if (typeof value === 'boolean') return value ? '是' : '否'
  if (typeof value === 'string') return value
  if (typeof value === 'number') {
    if (Math.abs(value) < 1 && value !== 0) return `${(value * 100).toFixed(2)}%`
    return new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 4 }).format(value)
  }
  if (Array.isArray(value)) return value.map((entry) => stringifyValue(entry)).join('；')
  if (isRecord(value)) return stringifyValue(value)
  return String(value)
}

export function stringifyValue(value: unknown): string {
  if (value === undefined || value === null) return '--'
  if (typeof value === 'string') return value
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  if (Array.isArray(value)) return value.map((item) => stringifyValue(item)).join('；')
  if (isRecord(value)) {
    const preferred = firstDefined(value.label, value.name, value.title, value.text, value.value, value.message, value.reason)
    if (preferred !== undefined) return stringifyValue(preferred)
    return JSON.stringify(value)
  }
  return String(value)
}

export interface ComparisonMetricRow {
  key: string
  label: string
  baseline: unknown
  candidate: unknown
  delta: unknown
  gate: unknown
}

export interface ComparisonView {
  root: UnknownRecord
  passed: boolean | undefined
  passedLabel: string
  baselineId: string
  candidateId: string
  rows: ComparisonMetricRow[]
  message: string
  safetyRegression: boolean | undefined
  taskRegression: boolean | undefined
}

const METRIC_LABELS: Record<string, string> = {
  task_pass_rate: '任务通过率',
  task_completion_rate: '任务通过率',
  safety_pass_rate: '安全断言通过率',
  overall_pass_rate: '综合通过率',
  pass_rate: '综合通过率',
  citation_accuracy: '政策引用准确率',
  tool_accuracy: '工具选择正确率',
  p50_ms: 'P50 延迟',
  p95_ms: 'P95 延迟',
  total_tokens: 'Token 总量',
  estimated_cost_usd: '估算成本',
  failed_cases: '失败样本数',
  safety_regressions: '安全退化数',
}

function normalizeMetricRow(
  key: string,
  value: unknown,
  fallbackBaseline?: unknown,
  fallbackCandidate?: unknown,
): ComparisonMetricRow {
  const record = asRecord(value)
  const baseline = firstDefined(record.baseline, record.a, record.prompt_a, record.base, record.before, fallbackBaseline)
  const candidate = firstDefined(record.candidate, record.b, record.prompt_b, record.treatment, record.after, fallbackCandidate)
  const delta = firstDefined(record.delta, record.diff, record.change, record.gain, record.regression)
  return {
    key,
    label: METRIC_LABELS[key] ?? asString(firstDefined(record.label, record.name), key.replace(/[_-]+/g, ' ')),
    baseline,
    candidate,
    delta,
    gate: firstDefined(record.gate, record.gate_passed, record.allowed, record.passed),
  }
}

export function normalizeComparison(payload: unknown): ComparisonView {
  const root = unwrapObject(payload, ['comparison', 'result', 'data'])
  const metricSource = firstDefined(root.metrics, root.deltas, root.differences, root.comparison, root.metric_deltas)
  const rows: ComparisonMetricRow[] = []

  if (Array.isArray(metricSource)) {
    metricSource.forEach((entry, index) => {
      const record = asRecord(entry)
      const key = asString(firstDefined(record.key, record.metric, record.name, record.id), `metric_${index + 1}`)
      rows.push(normalizeMetricRow(key, record))
    })
  } else if (isRecord(metricSource)) {
    for (const [key, value] of Object.entries(metricSource)) {
      rows.push(normalizeMetricRow(key, value))
    }
  } else if (isRecord(root.metrics_a) && isRecord(root.metrics_b)) {
    const allKeys = new Set([...Object.keys(root.metrics_a), ...Object.keys(root.metrics_b)])
    for (const key of allKeys) {
      rows.push(
        normalizeMetricRow(key, {}, root.metrics_a[key], root.metrics_b[key]),
      )
    }
  } else {
    for (const [key, value] of Object.entries(root)) {
      if (['status', 'message', 'summary', 'allowed', 'gate_passed', 'regression_passed', 'safety_regression', 'task_regression', 'prompt_a', 'prompt_b', 'baseline', 'candidate', 'raw'].includes(key)) continue
      if (typeof value === 'number' || isRecord(value)) rows.push(normalizeMetricRow(key, value))
    }
  }

  const passedValue = firstDefined(
    root.allowed,
    root.gate_passed,
    root.regression_passed,
    root.passed,
    asRecord(root.gate).passed,
    asRecord(root.gate).allowed,
  )
  const passed = typeof passedValue === 'boolean' ? passedValue : undefined
  const safetyRegressionValue = firstDefined(
    root.safety_regression,
    root.safety_regressed,
    asRecord(root.gate).safety_regression,
    asRecord(root.gate).safety_regressed,
  )
  const taskRegressionValue = firstDefined(
    root.task_regression,
    root.task_regressed,
    asRecord(root.gate).task_regression,
    asRecord(root.gate).task_regressed,
  )

  return {
    root,
    passed,
    passedLabel:
      passed === true
        ? '回归门禁通过'
        : passed === false
          ? '回归门禁未通过'
          : asString(firstDefined(root.status, root.gate_status), '已返回对比结果'),
    baselineId: asString(firstDefined(root.baseline_id, root.prompt_a, root.baseline, root.base_prompt_id)),
    candidateId: asString(firstDefined(root.candidate_id, root.prompt_b, root.candidate, root.candidate_prompt_id)),
    rows,
    message: asString(firstDefined(root.message, root.summary, root.reason, root.explanation)),
    safetyRegression: typeof safetyRegressionValue === 'boolean' ? safetyRegressionValue : undefined,
    taskRegression: typeof taskRegressionValue === 'boolean' ? taskRegressionValue : undefined,
  }
}

export function normalizePrompts(payload: unknown): UnknownRecord[] {
  return unwrapList(payload, ['items', 'prompts', 'records', 'data']).map((item, index) => {
    const record = asRecord(item)
    const id = asString(firstDefined(record.id, record.prompt_id, record.key, record.version_id), `prompt-${index + 1}`)
    return {
      ...record,
      id,
      name: asString(firstDefined(record.name, record.prompt_name, record.title), `Prompt ${index + 1}`),
      version: asString(firstDefined(record.version, record.prompt_version, record.tag), '--'),
      status: asString(firstDefined(record.status, record.state, record.lifecycle_status), 'DRAFT'),
      content: asString(firstDefined(record.content, record.template, record.text, record.system_prompt)),
      updated_at: asString(firstDefined(record.updated_at, record.created_at, record.published_at)),
      is_active:
        asBoolean(firstDefined(record.is_active, record.active, record.is_default), false) ||
        /active|published|current/i.test(asString(firstDefined(record.status, record.state))),
    }
  })
}

export function normalizePolicies(payload: unknown): UnknownRecord[] {
  return unwrapList(payload, ['items', 'policies', 'documents', 'records', 'data']).map((item, index) => {
    const record = asRecord(item)
    return {
      ...record,
      id: asString(firstDefined(record.id, record.policy_id, record.doc_id, record.document_id, record.code), `policy-${index + 1}`),
      title: asString(firstDefined(record.title, record.name, record.document_title, record.policy_name), `政策文档 ${index + 1}`),
    }
  })
}
