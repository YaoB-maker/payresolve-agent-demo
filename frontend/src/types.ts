export type UnknownRecord = Record<string, unknown>

export type Role =
  | 'operator'
  | 'risk'
  | 'release'
  | 'audit'
  | 'finance'
  | 'admin'
  | string

export interface User {
  id?: string
  email: string
  name?: string
  display_name?: string
  role: Role
}

export interface Session {
  user: User
  role: Role
}

export interface HealthResponse {
  status?: string
  ok?: boolean
  version?: string
  model?: string
  demo_model?: string
  mode?: string
  checks?: UnknownRecord
  [key: string]: unknown
}

export interface Scenario {
  key: string
  title: string
  description?: string
  industry?: string
  category?: string
  status?: string
  case_id?: string
  expected_decision?: string
  tags?: string[]
  [key: string]: unknown
}

export interface CaseSummary {
  id: string
  title: string
  summary?: string
  status: string
  customer_name?: string
  customer_email?: string
  currency?: string
  amount_minor?: number
  amount?: number | string
  priority?: string
  risk_level?: string
  intent?: string
  scenario_key?: string
  trace_id?: string
  created_at?: string
  updated_at?: string
  [key: string]: unknown
}

export interface CaseDetail extends CaseSummary {
  messages: UnknownRecord[]
  evidence: UnknownRecord[]
  policies: UnknownRecord[]
  plan: UnknownRecord[]
  agents: UnknownRecord[]
  approval: UnknownRecord | null
  timeline: UnknownRecord[]
  memories: UnknownRecord[]
  proposal: UnknownRecord | null
  draft_reply: string
  raw: UnknownRecord
}

export function isRecord(value: unknown): value is UnknownRecord {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

export function asRecord(value: unknown): UnknownRecord {
  return isRecord(value) ? value : {}
}

export function firstDefined(...values: unknown[]): unknown {
  return values.find((value) => value !== undefined && value !== null)
}

export function asString(value: unknown, fallback = ''): string {
  if (typeof value === 'string') return value
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  return fallback
}

export function asNumber(value: unknown, fallback = 0): number {
  if (typeof value === 'number' && Number.isFinite(value)) return value
  if (typeof value === 'string' && value.trim() !== '') {
    const parsed = Number(value)
    if (Number.isFinite(parsed)) return parsed
  }
  return fallback
}

export function asBoolean(value: unknown, fallback = false): boolean {
  if (typeof value === 'boolean') return value
  if (value === 'true') return true
  if (value === 'false') return false
  return fallback
}

export function unwrapObject(payload: unknown, keys: string[] = []): UnknownRecord {
  if (!isRecord(payload)) return {}
  for (const key of keys) {
    if (isRecord(payload[key])) return payload[key] as UnknownRecord
  }
  if (isRecord(payload.data)) return unwrapObject(payload.data, keys)
  if (isRecord(payload.result)) return unwrapObject(payload.result, keys)
  return payload
}

export function unwrapList<T = UnknownRecord>(
  payload: unknown,
  keys: string[] = ['items', 'data', 'results', 'records'],
): T[] {
  if (Array.isArray(payload)) return payload as T[]
  if (!isRecord(payload)) return []
  for (const key of keys) {
    if (Array.isArray(payload[key])) return payload[key] as T[]
  }
  for (const container of ['data', 'result']) {
    const nested = payload[container]
    if (Array.isArray(nested)) return nested as T[]
    if (isRecord(nested)) {
      for (const key of keys) {
        if (Array.isArray(nested[key])) return nested[key] as T[]
      }
    }
  }
  return []
}

export function normalizeUser(payload: unknown, fallbackEmail = ''): Session {
  const raw = unwrapObject(payload, ['user'])
  const userRecord = isRecord(raw.user) ? raw.user : raw
  const role = asString(
    firstDefined(userRecord.role, raw.role, userRecord.roles && Array.isArray(userRecord.roles) ? userRecord.roles[0] : undefined),
    'audit',
  )
  const email = asString(
    firstDefined(userRecord.email, raw.email, userRecord.username, raw.username),
    fallbackEmail,
  )
  const user: User = {
    id: asString(firstDefined(userRecord.id, userRecord.user_id, raw.user_id)) || undefined,
    email,
    name: asString(firstDefined(userRecord.name, userRecord.display_name, raw.name, raw.display_name)) || undefined,
    display_name: asString(firstDefined(userRecord.display_name, userRecord.name)) || undefined,
    role,
  }
  return { user, role }
}

export function normalizeScenario(raw: unknown, index = 0): Scenario {
  const item = asRecord(raw)
  const key = asString(firstDefined(item.key, item.id, item.scenario_key, item.slug), `scenario-${index + 1}`)
  return {
    ...item,
    key,
    title: asString(firstDefined(item.title, item.name, item.label), key),
    description: asString(firstDefined(item.description, item.summary)) || undefined,
    industry: asString(firstDefined(item.industry, item.category, item.group)) || undefined,
    category: asString(firstDefined(item.category, item.industry)) || undefined,
    status: asString(item.status) || undefined,
    case_id: asString(firstDefined(item.case_id, item.last_case_id, item.active_case_id)) || undefined,
    expected_decision: asString(firstDefined(item.expected_decision, item.expected_outcome)) || undefined,
    tags: Array.isArray(item.tags) ? item.tags.map((tag) => asString(tag)).filter(Boolean) : undefined,
  }
}

export function normalizeCaseSummary(raw: unknown, index = 0): CaseSummary {
  const item = asRecord(raw)
  return {
    ...item,
    id: asString(firstDefined(item.id, item.case_id, item.caseId), `case-${index + 1}`),
    title: asString(firstDefined(item.title, item.subject, item.name, item.scenario_title, item.intent), '未命名案例'),
    summary: asString(firstDefined(item.summary, item.description, item.request)) || undefined,
    status: asString(firstDefined(item.status, item.state), 'NEW'),
    customer_name: asString(firstDefined(item.customer_name, asRecord(item.customer).name, asRecord(item.customer).display_name)) || undefined,
    customer_email: asString(firstDefined(item.customer_email, asRecord(item.customer).email, asRecord(item.customer).customer_email)) || undefined,
    currency: asString(firstDefined(item.currency, asRecord(item.order).currency, asRecord(item.payment).currency)) || undefined,
    amount_minor:
      typeof item.amount_minor === 'number'
        ? item.amount_minor
        : typeof item.amount_cents === 'number'
          ? item.amount_cents
          : undefined,
    amount: (item.amount ?? asRecord(item.order).amount) as number | string | undefined,
    priority: asString(item.priority) || undefined,
    risk_level: asString(firstDefined(item.risk_level, item.risk, asRecord(item.risk_check).level)) || undefined,
    intent: asString(firstDefined(item.intent, item.classification, asRecord(item.analysis).intent)) || undefined,
    scenario_key: asString(firstDefined(item.scenario_key, item.scenario)) || undefined,
    trace_id: asString(firstDefined(item.trace_id, item.last_trace_id, asRecord(item.trace).id)) || undefined,
    created_at: asString(firstDefined(item.created_at, item.created)) || undefined,
    updated_at: asString(firstDefined(item.updated_at, item.updated)) || undefined,
  }
}

function firstArray(record: UnknownRecord, keys: string[], fallbackKeys: string[] = []): UnknownRecord[] {
  const toRecords = (value: unknown[]) => value.map((entry) => (isRecord(entry) ? entry : { content: asString(entry) }))
  for (const key of keys) {
    const value = record[key]
    if (Array.isArray(value)) return toRecords(value)
    if (isRecord(value)) {
      for (const nestedKey of ['items', 'steps', 'entries', 'records', 'events', 'messages', 'runs']) {
        if (Array.isArray(value[nestedKey])) return toRecords(value[nestedKey])
      }
    }
  }
  for (const nestedKey of fallbackKeys) {
    const nested = asRecord(record[nestedKey])
    for (const key of keys) {
      const value = nested[key]
      if (Array.isArray(value)) return toRecords(value)
      if (isRecord(value)) {
        for (const innerKey of ['items', 'steps', 'entries', 'records', 'events', 'messages', 'runs']) {
          if (Array.isArray(value[innerKey])) return toRecords(value[innerKey])
        }
      }
    }
  }
  return []
}

export function normalizeCaseDetail(payload: unknown): CaseDetail {
  const raw = unwrapObject(payload, ['case'])
  const summary = normalizeCaseSummary(raw)
  const nested = asRecord(raw.context)
  const evidence = firstArray(raw, ['evidence', 'facts', 'evidence_items'], ['context', 'analysis', 'result'])
  const policies = firstArray(raw, ['policies', 'citations', 'policy_citations', 'references'], ['analysis', 'result', 'context'])
  const plan = firstArray(raw, ['plan', 'steps', 'execution_plan', 'plan_steps'], ['agent', 'workflow', 'result'])
  const agents = firstArray(raw, ['agents', 'agent_runs', 'delegations'], ['agent', 'workflow', 'multi_agent', 'result'])
  const timeline = firstArray(raw, ['timeline', 'events', 'state_transitions', 'audit'], ['history', 'result'])
  const messages = firstArray(raw, ['messages', 'conversation', 'dialog'], ['chat', 'result'])
  const memories = firstArray(raw, ['memories', 'long_term_memories', 'preferences', 'memory'], ['context', 'result'])
  const approvalCandidate = firstDefined(raw.approval, raw.approval_request, raw.pending_approval, nested.approval)
  const approval = isRecord(approvalCandidate)
    ? approvalCandidate
    : typeof approvalCandidate === 'string' && approvalCandidate
      ? { status: approvalCandidate }
      : null
  const proposalCandidate = firstDefined(raw.proposal, raw.decision, raw.structured_output, nested.proposal, raw.analysis)
  const proposal = isRecord(proposalCandidate) ? proposalCandidate : null
  const draftReply = asString(
    firstDefined(
      raw.draft_reply,
      raw.customer_reply,
      raw.reply_draft,
      approval?.customer_reply,
      proposal?.customer_reply,
      proposal?.reply,
      proposal?.draft_reply,
    ),
  )

  return {
    ...summary,
    messages,
    evidence,
    policies,
    plan,
    agents,
    approval,
    timeline,
    memories,
    proposal,
    draft_reply: draftReply,
    raw,
  }
}

export function normalizeEvaluation(raw: unknown): UnknownRecord {
  return unwrapObject(raw, ['evaluation', 'latest', 'report'])
}

export const ROLE_META: Record<string, { label: string; description: string; email: string }> = {
  operator: {
    label: '运营专员',
    description: '处理案例、回复客户并批准阈值内退款',
    email: 'operator@payresolve.local',
  },
  risk: {
    label: '风控财务',
    description: '复核高风险动作、审批与对账差异',
    email: 'risk@payresolve.local',
  },
  release: {
    label: '发布管理员',
    description: '管理渠道配置、金丝雀、回滚与故障演练',
    email: 'release@payresolve.local',
  },
  audit: {
    label: '审计查看者',
    description: '只读查看证据、追踪、评测和发布记录',
    email: 'audit@payresolve.local',
  },
}

export const DEMO_ACCOUNTS = Object.entries(ROLE_META).map(([role, meta]) => ({
  role,
  ...meta,
}))
