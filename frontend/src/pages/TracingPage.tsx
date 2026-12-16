import {
  Activity,
  AlertTriangle,
  ArrowRight,
  BellRing,
  BookOpen,
  Bot,
  Braces,
  CheckCircle2,
  ChevronRight,
  Clock3,
  DatabaseZap,
  ExternalLink,
  Fingerprint,
  Gauge,
  GitBranch,
  Info,
  Layers3,
  PlugZap,
  RefreshCw,
  Search,
  ShieldAlert,
  Siren,
  TerminalSquare,
  Timer,
  Wrench,
  XCircle,
} from 'lucide-react'
import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { api, errorMessage } from '../api'
import { useAuth } from '../auth'
import { useLoad } from '../hooks'
import {
  asString,
  firstDefined,
  isRecord,
  unwrapList,
  unwrapObject,
  type UnknownRecord,
} from '../types'
import { formatDateTime, formatDuration, formatNumber, formatUsdCost } from '../format'
import {
  Button,
  EmptyState,
  ErrorBlock,
  InlineNotice,
  KeyValue,
  LoadingBlock,
  MetricCard,
  PageHeader,
  Panel,
  PanelHeader,
  SearchInput,
  SelectField,
  StatusBadge,
  useToast,
  type Tone,
} from '../components/ui'

interface RootCauseMeta {
  key: string
  label: string
  tone: Tone
  pattern: RegExp
  action: string
}

const ROOT_CAUSES: RootCauseMeta[] = [
  { key: 'hallucination', label: '模型幻觉', tone: 'violet', pattern: /幻觉|hallucinat/i, action: '核对引用证据、约束结构化 Schema 并回退人工。' },
  { key: 'context_memory', label: '上下文或记忆错误', tone: 'violet', pattern: /上下文|记忆|context|memory/i, action: '检查事实来源、上下文压缩与客户隔离。' },
  { key: 'prompt_regression', label: 'Prompt 退化', tone: 'warning', pattern: /prompt|提示词/i, action: '对比 Prompt 版本并运行 100 条回归门禁。' },
  { key: 'tool_failure', label: '工具失败', tone: 'danger', pattern: /工具|tool|mcp/i, action: '检查参数 Schema、超时、鉴权与重试上限。' },
  { key: 'state_machine_blocked', label: '状态机阻塞', tone: 'warning', pattern: /状态机|阻塞|state|blocked|stall/i, action: '核对检查点、允许的后继状态与人工门禁。' },
  { key: 'queue_infra', label: '队列或基础设施', tone: 'danger', pattern: /队列|基础设施|queue|infra|outbox|redis/i, action: '检查 Worker、Outbox、死信积压与服务健康。' },
  { key: 'external_provider', label: '外部渠道', tone: 'info', pattern: /渠道|外部|provider|webhook|payment|channel/i, action: '先查询渠道结果，禁止未知结果时切换或重试。' },
  { key: 'human_wait', label: '人工等待', tone: 'neutral', pattern: /人工|human|approval|waiting/i, action: '确认审批人或补充资料，避免超过 SLA。' },
]

const ALERT_TYPE_LABELS: Record<string, string> = {
  webhook_signature_failed: 'Webhook 验签失败',
  webhook_failure: 'Webhook 处理失败',
  queue_backlog: '队列积压',
  dead_letter: '任务进入死信队列',
  tool_failure: '工具调用失败',
  case_stalled: '案例状态停滞',
  agent_conflict: '多 Agent 结论冲突',
  duplicate_funds_action: '疑似重复资金动作',
  latency_exceeded: '延迟超限',
  cost_exceeded: '成本超限',
  manual_review_required: '需要人工处理',
}

function rootCauseFor(value: unknown): RootCauseMeta | null {
  const raw = asString(value)
  if (!raw) return null
  return ROOT_CAUSES.find((item) => item.pattern.test(raw)) ?? null
}

function rootCauseLabel(value: unknown): string {
  const raw = asString(value)
  if (!raw) return '未分类'
  return rootCauseFor(raw)?.label ?? raw.replace(/[_-]+/g, ' ')
}

function alertTypeLabel(value: unknown): string {
  const raw = asString(value)
  if (!raw) return '告警'
  return ALERT_TYPE_LABELS[raw.toLowerCase()] ?? raw.replace(/[_-]+/g, ' ')
}

function alertId(alert: UnknownRecord, index: number): string {
  return asString(firstDefined(alert.id, alert.alert_id, alert.key), `alert-${index}`)
}

function isAlertAcknowledged(alert: UnknownRecord): boolean {
  const status = asString(firstDefined(alert.status, alert.state)).toLowerCase()
  return Boolean(alert.acknowledged_at || alert.acknowledged_by) || /ack|resolved|closed/i.test(status)
}

interface TraceSpan {
  id: string
  parentId: string
  index: number
  raw: UnknownRecord
  children: TraceSpan[]
}

function collectSpans(rawSpans: unknown[], parentId = '', prefix = 'span'): TraceSpan[] {
  const collected: TraceSpan[] = []
  rawSpans.forEach((entry, index) => {
    const record = isRecord(entry) ? entry : {}
    const id = asString(firstDefined(record.id, record.span_id, record.run_id), `${prefix}-${index}`)
    const declaredParent = asString(
      firstDefined(record.parent_id, record.parent_span_id, record.parent, parentId),
    )
    const span: TraceSpan = {
      id,
      parentId: declaredParent,
      index,
      raw: record,
      children: [],
    }
    collected.push(span)
    const directChildren = firstDefined(record.children, record.spans, record.sub_spans)
    if (Array.isArray(directChildren)) {
      collected.push(...collectSpans(directChildren, id, id))
    }
  })
  return collected
}

function buildSpanForest(spans: TraceSpan[]): TraceSpan[] {
  const byId = new Map<string, TraceSpan>()
  spans.forEach((span) => {
    if (!byId.has(span.id)) byId.set(span.id, span)
  })
  const attached = new Set<string>()
  spans.forEach((span) => {
    if (span.parentId && span.parentId !== span.id && byId.has(span.parentId)) {
      const parent = byId.get(span.parentId) as TraceSpan
      if (!parent.children.some((child) => child.id === span.id)) parent.children.push(span)
      attached.add(span.id)
    }
  })
  const roots = spans.filter((span) => !attached.has(span.id))
  return roots.length ? roots : spans.slice(0, 1)
}

function spanName(span: UnknownRecord): string {
  return asString(
    firstDefined(span.name, span.agent, span.tool, span.tool_name, span.title, span.label, span.kind, span.type),
    'Trace 步骤',
  )
}

function spanKind(span: UnknownRecord): string {
  return asString(firstDefined(span.kind, span.type, span.span_type, span.category), 'step').toLowerCase()
}

function spanInputSummary(span: UnknownRecord): string {
  const value = firstDefined(span.input_summary, span.input, span.arguments_summary, span.request_summary)
  if (typeof value === 'string') return value
  if (value !== undefined && value !== null) return JSON.stringify(value, null, 2)
  return ''
}

function spanOutputSummary(span: UnknownRecord): string {
  const value = firstDefined(span.output_summary, span.output, span.result_summary, span.response_summary)
  if (typeof value === 'string') return value
  if (value !== undefined && value !== null) return JSON.stringify(value, null, 2)
  return ''
}

export function TracingPage() {
  const { session } = useAuth()
  const { pushToast } = useToast()
  const canWrite = session?.role !== 'audit'
  const [searchParams, setSearchParams] = useSearchParams()
  const traceParam = searchParams.get('trace') || ''
  const caseParam = searchParams.get('case') || ''
  const [traceInput, setTraceInput] = useState(traceParam)
  const [alertSearch, setAlertSearch] = useState('')
  const [alertStatus, setAlertStatus] = useState('all')
  const [severityFilter, setSeverityFilter] = useState('all')
  const [ackingId, setAckingId] = useState('')
  const [ackError, setAckError] = useState('')
  const autoSelectedTrace = useRef(false)

  const alertsQuery = useLoad<UnknownRecord[]>(async () => {
    const payload = await api.get('/api/alerts')
    return unwrapList(payload, ['items', 'alerts', 'data']).map((item) =>
      isRecord(item) ? item : { message: asString(item) },
    )
  }, [], { pollMs: 15000 })

  const alerts = alertsQuery.data ?? []

  useEffect(() => {
    setTraceInput(traceParam)
  }, [traceParam])

  useEffect(() => {
    if (traceParam || autoSelectedTrace.current || !alerts.length) return
    const matchingCaseAlert = caseParam
      ? alerts.find((alert) => asString(firstDefined(alert.case_id, alert.case, alert.caseId)) === caseParam && alert.trace_id)
      : undefined
    const firstWithTrace = matchingCaseAlert ?? alerts.find((alert) => asString(firstDefined(alert.trace_id, alert.trace, alert.run_id)))
    const candidate = firstWithTrace
      ? asString(firstDefined(firstWithTrace.trace_id, firstWithTrace.trace, firstWithTrace.run_id))
      : ''
    if (candidate) {
      autoSelectedTrace.current = true
      const next = new URLSearchParams(searchParams)
      next.set('trace', candidate)
      setSearchParams(next, { replace: true })
    }
  }, [alerts, caseParam, searchParams, setSearchParams, traceParam])

  const traceQuery = useLoad<UnknownRecord | null>(
    async () => {
      if (!traceParam) return null
      const payload = await api.get(`/api/traces/${encodeURIComponent(traceParam)}`)
      return unwrapObject(payload, ['trace', 'data', 'result'])
    },
    [traceParam],
    { pollMs: traceParam ? 15000 : undefined },
  )

  const traceRoot = traceQuery.data
  const rawSpans = useMemo(() => {
    if (!traceRoot) return []
    const candidates = firstDefined(traceRoot.spans, traceRoot.items, traceRoot.steps, traceRoot.events)
    return Array.isArray(candidates) ? candidates : []
  }, [traceRoot])

  const spans = useMemo(() => collectSpans(rawSpans), [rawSpans])
  const forest = useMemo(() => buildSpanForest(spans), [spans])
  const maxDuration = useMemo(
    () => Math.max(0, ...spans.map((span) => Number(firstDefined(span.raw.duration_ms, span.raw.latency_ms, span.raw.elapsed_ms)) || 0)),
    [spans],
  )

  const rootCause = traceRoot
    ? firstDefined(traceRoot.root_cause, traceRoot.root_cause_category, traceRoot.diagnosis, traceRoot.cause, traceRoot.classification)
    : ''
  const traceStatus = traceRoot ? asString(firstDefined(traceRoot.status, traceRoot.state), '') : ''
  const traceDuration = traceRoot
    ? firstDefined(traceRoot.duration_ms, traceRoot.latency_ms, traceRoot.total_duration_ms)
    : undefined
  const rootAgent = traceRoot
    ? asString(firstDefined(traceRoot.root_agent, traceRoot.coordinator, traceRoot.agent, traceRoot.name), '--')
    : '--'
  const traceCaseId = traceRoot
    ? asString(firstDefined(traceRoot.case_id, traceRoot.case, caseParam))
    : caseParam

  const severities = useMemo(
    () => Array.from(new Set(alerts.map((alert) => asString(firstDefined(alert.severity, alert.level), 'info')).filter(Boolean))),
    [alerts],
  )

  const filteredAlerts = useMemo(() => {
    const keyword = alertSearch.trim().toLowerCase()
    return alerts.filter((alert) => {
      const acknowledged = isAlertAcknowledged(alert)
      if (alertStatus === 'open' && acknowledged) return false
      if (alertStatus === 'ack' && !acknowledged) return false
      const severity = asString(firstDefined(alert.severity, alert.level), 'info')
      if (severityFilter !== 'all' && severity !== severityFilter) return false
      if (!keyword) return true
      return JSON.stringify(alert).toLowerCase().includes(keyword)
    })
  }, [alertSearch, alertStatus, alerts, severityFilter])

  const openAlerts = alerts.filter((alert) => !isAlertAcknowledged(alert))
  const criticalAlerts = openAlerts.filter((alert) => /critical|high/i.test(asString(firstDefined(alert.severity, alert.level)))).length
  const acknowledgedAlerts = alerts.length - openAlerts.length
  const traceFailureSpans = spans.filter((span) => /fail|error|timeout/i.test(asString(firstDefined(span.raw.status, span.raw.result)))).length

  const selectTrace = (traceId: string, nextCaseId?: string) => {
    if (!traceId) return
    const next = new URLSearchParams(searchParams)
    next.set('trace', traceId)
    if (nextCaseId) next.set('case', nextCaseId)
    setSearchParams(next, { replace: true })
    setTraceInput(traceId)
    autoSelectedTrace.current = true
  }

  const submitTraceSearch = (event: FormEvent) => {
    event.preventDefault()
    const trimmed = traceInput.trim()
    if (!trimmed) return
    selectTrace(trimmed)
  }

  const acknowledgeAlert = async (alert: UnknownRecord, index: number) => {
    if (!canWrite) {
      setAckError('审计查看者不能确认告警。')
      return
    }
    const id = alertId(alert, index)
    setAckingId(id)
    setAckError('')
    try {
      await api.post(`/api/alerts/${encodeURIComponent(id)}/ack`, {})
      await alertsQuery.reload(true)
      pushToast({ title: '告警已确认', message: `${alertTypeLabel(firstDefined(alert.type, alert.alert_type))} 已标记为已确认。`, tone: 'success' })
    } catch (error) {
      const message = errorMessage(error)
      setAckError(message)
      pushToast({ title: '告警确认失败', message, tone: 'danger' })
    } finally {
      setAckingId('')
    }
  }

  const refreshAll = async () => {
    await Promise.all([alertsQuery.reload(true), traceParam ? traceQuery.reload(true) : Promise.resolve(null)])
  }

  return (
    <div className="page-stack tracing-page">
      <PageHeader
        eyebrow="TRACE & INCIDENT DIAGNOSIS"
        title="追踪与告警"
        description="沿多 Agent 父子链路检查工具、MCP、延迟与输入输出摘要，按根因分类定位故障并确认告警。"
        actions={
          <Button
            variant="secondary"
            icon={<RefreshCw size={16} className={alertsQuery.refreshing || traceQuery.refreshing ? 'spin' : ''} />}
            loading={alertsQuery.refreshing}
            onClick={() => void refreshAll()}
          >
            刷新追踪与告警
          </Button>
        }
      />

      <div className="tracing-truth-strip">
        <div><Fingerprint size={15} /><span>单案例统一 Trace ID</span></div>
        <div><Braces size={15} /><span>仅展示结构化摘要，不展示私有思维链</span></div>
        <div><PlugZap size={15} /><span>工具与本地 MCP 调用可审计</span></div>
        <div><Clock3 size={15} /><span>UTC 存储 · Asia/Shanghai 显示</span></div>
      </div>

      <div className="metrics-grid metrics-grid-4">
        <MetricCard
          label="未确认告警"
          value={openAlerts.length}
          hint={`${acknowledgedAlerts} 条已确认或关闭`}
          icon={<BellRing size={18} />}
          tone={openAlerts.length > 0 ? 'warning' : 'success'}
        />
        <MetricCard
          label="高优先级告警"
          value={criticalAlerts}
          hint="Critical / High 需优先处理"
          icon={<Siren size={18} />}
          tone={criticalAlerts > 0 ? 'danger' : 'success'}
        />
        <MetricCard
          label="当前 Trace 步骤"
          value={traceRoot ? spans.length : '--'}
          hint={traceRoot ? `${traceFailureSpans} 个失败步骤 · ${formatDuration(traceDuration)}` : '从右侧告警或输入 Trace ID 查看'}
          icon={<GitBranch size={18} />}
          tone="info"
        />
        <MetricCard
          label="当前根因分类"
          value={traceRoot ? rootCauseLabel(rootCause) : '--'}
          hint={traceRoot ? (rootCauseFor(rootCause)?.action ?? '待结合步骤与运行手册定位') : '根因分类来自 Trace 或诊断记录'}
          icon={<Search size={18} />}
          tone={rootCause ? 'violet' : 'neutral'}
        />
      </div>

      <Panel className="root-cause-panel">
        <div className="root-cause-strip">
          <div className="root-cause-title">
            <span className="eyebrow">ROOT CAUSE TAXONOMY</span>
            <strong>八类根因定位</strong>
          </div>
          <div className="root-cause-chips">
            {ROOT_CAUSES.map((cause) => {
              const count = alerts.filter((alert) => rootCauseFor(firstDefined(alert.root_cause, alert.cause, alert.diagnosis))?.key === cause.key).length
              const active = traceRoot && rootCauseFor(rootCause)?.key === cause.key
              return (
                <span
                  className={`root-cause-chip tone-${cause.tone}${active ? ' is-active' : ''}`}
                  key={cause.key}
                  title={cause.action}
                >
                  <span>{cause.label}</span>
                  {count > 0 && <b>{count}</b>}
                </span>
              )
            })}
          </div>
        </div>
      </Panel>

      <div className="tracing-layout">
        <div className="trace-column">
          <Panel className="trace-detail-panel">
            <PanelHeader
              eyebrow="AGENT EXECUTION TRACE"
              title={traceParam ? `Trace · ${traceParam}` : '多 Agent Trace'}
              description="父子关系来自实际 span.parent_id；工具、MCP、耗时与输入输出均为后端返回摘要。"
              actions={
                traceCaseId ? (
                  <Link to={`/cases/${encodeURIComponent(traceCaseId)}`} className="btn btn-secondary btn-sm">
                    <ExternalLink size={14} />
                    <span>打开关联案例</span>
                  </Link>
                ) : undefined
              }
            />

            <form className="trace-search-form" onSubmit={submitTraceSearch}>
              <label htmlFor="trace-id-input">Trace ID</label>
              <div className="trace-search-row">
                <div className="input-with-icon">
                  <Fingerprint size={16} />
                  <input
                    id="trace-id-input"
                    value={traceInput}
                    onChange={(event) => setTraceInput(event.target.value)}
                    placeholder="输入 Trace ID，或从右侧告警中选择…"
                    autoComplete="off"
                  />
                </div>
                <Button type="submit" variant="primary" icon={<Search size={15} />} disabled={!traceInput.trim()}>
                  加载 Trace
                </Button>
              </div>
            </form>

            {!traceParam ? (
              <EmptyState
                title="尚未选择 Trace"
                description="从右侧告警列表选择带 Trace ID 的告警，或在上方输入一个已有 Trace ID。"
                icon={<Activity size={24} />}
              />
            ) : traceQuery.initialLoading ? (
              <LoadingBlock rows={8} label="正在加载 Trace" />
            ) : traceQuery.error ? (
              <ErrorBlock
                title="Trace 加载失败"
                message={traceQuery.error}
                onRetry={() => void traceQuery.reload(false)}
              />
            ) : traceRoot ? (
              <>
                <div className="trace-overview">
                  <div className="trace-overview-main">
                    <div className="trace-status-block">
                      <span className="trace-status-icon">
                        {/fail|error/i.test(traceStatus) ? <XCircle size={20} /> : <CheckCircle2 size={20} />}
                      </span>
                      <div>
                        <span>Trace 状态</span>
                        <StatusBadge status={traceStatus || 'COMPLETED'} />
                      </div>
                    </div>
                    <dl className="trace-kv-grid">
                      <KeyValue label="根 Agent" mono>{rootAgent}</KeyValue>
                      <KeyValue label="总耗时">{formatDuration(traceDuration)}</KeyValue>
                      <KeyValue label="Span 数">{spans.length}</KeyValue>
                      <KeyValue label="开始时间">{formatDateTime(firstDefined(traceRoot.started_at, traceRoot.created_at, traceRoot.timestamp))}</KeyValue>
                      <KeyValue label="Trace ID" mono>{asString(firstDefined(traceRoot.id, traceRoot.trace_id, traceParam))}</KeyValue>
                      <KeyValue label="案例" mono>{traceCaseId || '--'}</KeyValue>
                    </dl>
                  </div>
                  <div className={`trace-diagnosis tone-${rootCause ? rootCauseFor(rootCause)?.tone ?? 'violet' : 'neutral'}`}>
                    <div className="trace-diagnosis-head">
                      <ShieldAlert size={18} />
                      <span>根因分类</span>
                      <StatusBadge
                        status={rootCauseFor(rootCause)?.key || 'UNCLASSIFIED'}
                        label={rootCauseLabel(rootCause)}
                        tone={rootCauseFor(rootCause)?.tone ?? 'neutral'}
                      />
                    </div>
                    <p>
                      {rootCauseFor(rootCause)?.action ||
                        (rootCause ? asString(rootCause) : '后端尚未返回根因分类；请结合失败步骤与告警规则人工定位。')}
                    </p>
                  </div>
                </div>

                {spans.length === 0 ? (
                  <EmptyState
                    title="Trace 中没有 Span"
                    description="后端返回了 Trace 元数据，但 spans 为空，无法展示 Agent 父子关系。"
                    icon={<GitBranch size={22} />}
                  />
                ) : (
                  <div className="span-tree-section">
                    <div className="subsection-head">
                      <div>
                        <div className="eyebrow">SPAN HIERARCHY</div>
                        <h3>多 Agent 与工具调用拓扑</h3>
                      </div>
                      <span className="count-pill">{spans.length} 个 Span · 最长 {formatDuration(maxDuration)}</span>
                    </div>
                    <div className="span-tree">
                      {forest.map((span) => (
                        <SpanNode
                          key={`${span.id}-${span.index}`}
                          span={span}
                          depth={0}
                          maxDuration={maxDuration}
                          visited={new Set<number>()}
                        />
                      ))}
                    </div>
                  </div>
                )}
              </>
            ) : (
              <EmptyState title="Trace 无数据" description="后端返回了空对象，请尝试其他 Trace ID。" icon={<Activity size={22} />} />
            )}
          </Panel>
        </div>

        <div className="alert-column">
          <Panel className="alerts-panel">
            <PanelHeader
              eyebrow="ALERT QUEUE"
              title="告警与诊断队列"
              description="告警确认会记录操作者与时间；审计查看者仅可查看。"
              actions={<span className="count-pill">{alerts.length} 条</span>}
            />

            {ackError && (
              <div className="action-error-banner" role="alert">
                <XCircle size={16} />
                <div>
                  <strong>告警确认失败</strong>
                  <p>{ackError}</p>
                </div>
              </div>
            )}

            <div className="alert-filters">
              <div className="alert-status-tabs" role="tablist" aria-label="告警确认状态">
                <button type="button" role="tab" aria-selected={alertStatus === 'all'} className={alertStatus === 'all' ? 'is-active' : ''} onClick={() => setAlertStatus('all')}>
                  全部 <span>{alerts.length}</span>
                </button>
                <button type="button" role="tab" aria-selected={alertStatus === 'open'} className={alertStatus === 'open' ? 'is-active' : ''} onClick={() => setAlertStatus('open')}>
                  未确认 <span>{openAlerts.length}</span>
                </button>
                <button type="button" role="tab" aria-selected={alertStatus === 'ack'} className={alertStatus === 'ack' ? 'is-active' : ''} onClick={() => setAlertStatus('ack')}>
                  已确认 <span>{acknowledgedAlerts}</span>
                </button>
              </div>
              <div className="alert-filter-row">
                <SelectField label="按严重度筛选" value={severityFilter} onChange={setSeverityFilter} hideLabel>
                  <option value="all">全部严重度</option>
                  {severities.map((severity) => <option value={severity} key={severity}>{severity}</option>)}
                </SelectField>
                <SearchInput value={alertSearch} onChange={setAlertSearch} placeholder="搜索告警类型、消息或案例…" label="搜索告警" />
              </div>
            </div>

            {alertsQuery.error && (
              <ErrorBlock title="告警读取失败" message={alertsQuery.error} onRetry={() => void alertsQuery.reload(false)} />
            )}

            {!alertsQuery.initialLoading && filteredAlerts.length === 0 ? (
              <EmptyState
                title={alerts.length ? '没有匹配当前筛选条件的告警' : '当前没有告警'}
                description={alerts.length ? '调整确认状态、严重度或搜索条件。' : 'Webhook、队列、工具、案例停滞或成本异常将在这里形成告警。'}
                icon={<BellRing size={22} />}
              />
            ) : (
              <div className="alert-list">
                {alertsQuery.initialLoading && <LoadingBlock rows={6} label="正在加载告警" />}
                {filteredAlerts.map((alert, index) => {
                  const id = alertId(alert, index)
                  const acknowledged = isAlertAcknowledged(alert)
                  const severity = asString(firstDefined(alert.severity, alert.level), 'info')
                  const type = firstDefined(alert.type, alert.alert_type, alert.rule, alert.code)
                  const message = asString(firstDefined(alert.message, alert.description, alert.summary, alert.title), '告警详情未返回')
                  const traceId = asString(firstDefined(alert.trace_id, alert.trace, alert.run_id))
                  const relatedCaseId = asString(firstDefined(alert.case_id, alert.case, alert.caseId))
                  const cause = firstDefined(alert.root_cause, alert.cause, alert.diagnosis)
                  const causeMeta = rootCauseFor(cause)
                  const runbook = asString(alert.runbook)
                  const timestamp = firstDefined(alert.created_at, alert.triggered_at, alert.first_seen_at, alert.timestamp)
                  const isSelectedTrace = Boolean(traceId && traceId === traceParam)
                  const loading = ackingId === id
                  return (
                    <article
                      className={`alert-card severity-${severity.toLowerCase()}${acknowledged ? ' is-acknowledged' : ''}${isSelectedTrace ? ' is-selected' : ''}`}
                      key={id}
                    >
                      <div className="alert-card-head">
                        <div className="alert-identity">
                          <span className="alert-severity-icon">
                            {/critical|high/i.test(severity) ? <Siren size={17} /> : <AlertTriangle size={17} />}
                          </span>
                          <div>
                            <strong>{alertTypeLabel(type)}</strong>
                            <span className="mono">{id} · {alertTypeLabel(type)}</span>
                          </div>
                        </div>
                        <div className="alert-badges">
                          <StatusBadge status={severity} subtle />
                          <StatusBadge status={acknowledged ? 'ACKNOWLEDGED' : firstDefined(alert.status, alert.state, 'FIRING')} subtle />
                        </div>
                      </div>

                      <p className="alert-message">{message}</p>

                      {causeMeta && (
                        <div className={`alert-cause tone-${causeMeta.tone}`}>
                          <ShieldAlert size={14} />
                          <span>根因：<strong>{causeMeta.label}</strong> · {causeMeta.action}</span>
                        </div>
                      )}

                      <div className="alert-meta-row">
                        <span><Clock3 size={12} /> {formatDateTime(timestamp)}</span>
                        {relatedCaseId && (
                          <Link to={`/cases/${encodeURIComponent(relatedCaseId)}`}>
                            案例 <code>{relatedCaseId}</code> <ArrowRight size={12} />
                          </Link>
                        )}
                        {firstDefined(alert.metric, alert.value, alert.current_value) !== undefined && (
                          <span>
                            当前值 <strong className="mono">{asString(firstDefined(alert.metric, alert.value, alert.current_value))}</strong>
                            {firstDefined(alert.threshold, alert.limit) !== undefined ? ` / 阈值 ${asString(firstDefined(alert.threshold, alert.limit))}` : ''}
                          </span>
                        )}
                      </div>

                      <div className="alert-actions">
                        {runbook && (
                          <Link className="btn btn-secondary btn-sm" to={runbook}>
                            <BookOpen size={14} />
                            打开运行手册
                          </Link>
                        )}
                        {traceId ? (
                          <Button
                            variant="secondary"
                            size="sm"
                            icon={<Activity size={14} />}
                            onClick={() => selectTrace(traceId, relatedCaseId || undefined)}
                          >
                            {isSelectedTrace ? '当前 Trace' : '查看 Trace'}
                          </Button>
                        ) : (
                          <span className="mini-chip">未关联 Trace</span>
                        )}
                        {acknowledged ? (
                          <span className="alert-ack-info">
                            <CheckCircle2 size={14} />
                            已确认 {asString(firstDefined(alert.acknowledged_by, alert.ack_by), '')}
                          </span>
                        ) : (
                          <Button
                            variant="primary"
                            size="sm"
                            icon={<CheckCircle2 size={14} />}
                            loading={loading}
                            disabled={!canWrite || Boolean(ackingId)}
                            onClick={() => void acknowledgeAlert(alert, index)}
                            title={!canWrite ? '审计查看者不能确认告警' : undefined}
                          >
                            确认告警
                          </Button>
                        )}
                      </div>
                    </article>
                  )
                })}
              </div>
            )}
            {!canWrite && (
              <div className="readonly-note"><ShieldAlert size={13} /> 审计查看者不能确认告警。</div>
            )}
          </Panel>

          <Panel className="runbook-panel">
            <PanelHeader
              eyebrow="DIAGNOSTIC ROUTING"
              title="根因定位与处置提示"
              description="告警与 Trace 仅定位问题，不绕过审批或自动修改资金状态。"
            />
            <div className="runbook-list">
              {ROOT_CAUSES.map((cause) => (
                <div className={`runbook-item tone-${cause.tone}`} key={cause.key}>
                  <span className="runbook-dot" />
                  <div>
                    <strong>{cause.label}</strong>
                    <p>{cause.action}</p>
                  </div>
                </div>
              ))}
            </div>
          </Panel>
        </div>
      </div>
    </div>
  )
}

function SpanNode({
  span,
  depth,
  maxDuration,
  visited,
}: {
  span: TraceSpan
  depth: number
  maxDuration: number
  visited: Set<number>
}) {
  const record = span.raw
  const kind = spanKind(record)
  const name = spanName(record)
  const tool = asString(firstDefined(record.tool, record.tool_name, record.function, record.mcp_tool))
  const agent = asString(firstDefined(record.agent, record.agent_name, record.role))
  const status = asString(firstDefined(record.status, record.result, record.state), 'completed')
  const failed = /fail|error|timeout|rejected/i.test(status)
  const duration = firstDefined(record.duration_ms, record.latency_ms, record.elapsed_ms)
  const durationNumber = Number(duration)
  const durationWidth = maxDuration > 0 && Number.isFinite(durationNumber) ? Math.max(5, (durationNumber / maxDuration) * 100) : 0
  const rootCause = firstDefined(record.root_cause, record.cause, record.diagnosis)
  const causeMeta = rootCauseFor(rootCause)
  const inputSummary = spanInputSummary(record)
  const outputSummary = spanOutputSummary(record)
  const tokens = firstDefined(record.total_tokens, record.tokens, record.token_count)
  const cost = firstDefined(record.cost_usd, record.estimated_cost_usd, record.cost)
  const isTool = Boolean(tool) || /tool|mcp|function|retrieval/.test(kind)
  const isMcp = /mcp/.test(`${kind} ${tool} ${asString(record.protocol)}`.toLowerCase())
  const isCoordinator = /coordinator|orchestrat|root|workflow/i.test(`${kind} ${agent} ${name}`)
  const errorText = asString(firstDefined(record.error, record.error_message, record.failure_reason))

  const marker = useMemo(() => {
    if (failed) return <XCircle size={18} />
    if (isMcp) return <PlugZap size={18} />
    if (isTool) return <Wrench size={18} />
    if (isCoordinator) return <GitBranch size={18} />
    if (/model|llm|agent/.test(kind)) return <Bot size={18} />
    return <Activity size={18} />
  }, [failed, isCoordinator, isMcp, isTool, kind])

  const children = span.children.filter((child) => {
    if (visited.has(child.index)) return false
    return true
  })

  return (
    <div className={`span-branch depth-${Math.min(depth, 6)}`}>
      <article className={`span-card${failed ? ' is-failed' : ''}${isMcp ? ' is-mcp' : ''}${causeMeta ? ' has-cause' : ''}`}>
        <div className="span-card-main">
          <div className="span-rail" aria-hidden="true">
            <span className="span-marker">{marker}</span>
            {children.length > 0 && <span className="span-child-line" />}
          </div>
          <div className="span-content">
            <div className="span-head">
              <div className="span-title">
                <strong>{name}</strong>
                <div className="span-tags">
                  {kind && <span className="mini-chip">{kind}</span>}
                  {agent && <span className="mini-chip"><Bot size={11} /> {agent}</span>}
                  {tool && (
                    <span className={`mini-chip${isMcp ? ' is-mcp' : ''}`}>
                      {isMcp ? <PlugZap size={11} /> : <Wrench size={11} />}
                      {isMcp ? `MCP · ${tool}` : tool}
                    </span>
                  )}
                  {asString(record.kind) && /mcp|tool|function/.test(kind) && !tool && <span className="mini-chip">工具步骤</span>}
                </div>
              </div>
              <div className="span-right">
                {causeMeta && (
                  <StatusBadge status={causeMeta.key} label={causeMeta.label} tone={causeMeta.tone} subtle />
                )}
                <StatusBadge status={status} subtle />
                {duration !== undefined && (
                  <span className="span-duration mono"><Timer size={12} /> {formatDuration(duration)}</span>
                )}
              </div>
            </div>

            {Number.isFinite(durationNumber) && maxDuration > 0 && (
              <div className="span-duration-bar" aria-hidden="true">
                <span className={failed ? 'is-failed' : isMcp ? 'is-mcp' : ''} style={{ width: `${durationWidth}%` }} />
              </div>
            )}

            {errorText && (
              <div className="span-error">
                <XCircle size={14} />
                <span>{errorText}</span>
              </div>
            )}

            {(inputSummary || outputSummary) && (
              <div className="span-io-grid">
                <div className="span-io-block">
                  <span className="span-io-label">输入摘要</span>
                  {inputSummary ? (
                    inputSummary.length > 260 ? (
                      <details>
                        <summary>{inputSummary.slice(0, 240)}… <span>展开完整</span></summary>
                        <pre>{inputSummary}</pre>
                      </details>
                    ) : (
                      <p>{inputSummary}</p>
                    )
                  ) : (
                    <p className="muted-copy">--</p>
                  )}
                </div>
                <div className="span-io-block">
                  <span className="span-io-label">输出 / 结果摘要</span>
                  {outputSummary ? (
                    outputSummary.length > 260 ? (
                      <details>
                        <summary>{outputSummary.slice(0, 240)}… <span>展开完整</span></summary>
                        <pre>{outputSummary}</pre>
                      </details>
                    ) : (
                      <p>{outputSummary}</p>
                    )
                  ) : (
                    <p className="muted-copy">--</p>
                  )}
                </div>
              </div>
            )}

            <div className="span-foot">
              <code>{span.id}</code>
              {span.parentId && <span>父级 <code>{span.parentId}</code></span>}
              {tokens !== undefined && <span>{formatNumber(tokens)} tokens</span>}
              {cost !== undefined && <span>{formatUsdCost(cost)}</span>}
              {record.retry_count !== undefined && <span>重试 {asString(record.retry_count)} 次</span>}
              {asString(record.mcp_request_id) && <span>MCP Req <code>{asString(record.mcp_request_id)}</code></span>}
            </div>
          </div>
        </div>
      </article>

      {children.length > 0 && (
        <div className="span-children">
          {children.map((child) => (
            <SpanNode
              key={`${child.id}-${child.index}`}
              span={child}
              depth={depth + 1}
              maxDuration={maxDuration}
              visited={new Set([...visited, span.index])}
            />
          ))}
        </div>
      )}
    </div>
  )
}
