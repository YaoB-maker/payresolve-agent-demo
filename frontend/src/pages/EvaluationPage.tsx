import {
  AlertTriangle,
  Bot,
  CheckCircle2,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  CircleHelp,
  Clock3,
  Coins,
  Database,
  FileCheck2,
  FlaskConical,
  Hash,
  Layers3,
  LockKeyhole,
  Play,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Target,
  Timer,
  TriangleAlert,
  XCircle,
} from 'lucide-react'
import { useMemo, useState } from 'react'
import { api, errorMessage } from '../api'
import { useAuth } from '../auth'
import { useLoad } from '../hooks'
import {
  asBoolean,
  asNumber,
  asRecord,
  asString,
  firstDefined,
  isRecord,
  type UnknownRecord,
} from '../types'
import {
  formatDateTime,
  formatDuration,
  formatNumber,
  formatPercent,
  formatUsdCost,
} from '../format'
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
  TruthTag,
  useToast,
} from '../components/ui'
import {
  evalSummaryRecord,
  evaluationModeLabel,
  formatMetricValue,
  normalizeEvaluationResults,
  stringifyValue,
} from '../components/evaluation/evaluationHelpers'
import { PolicyRegistry } from '../components/evaluation/PolicyRegistry'
import { PromptOptimization } from '../components/evaluation/PromptOptimization'
import { GovernanceWorkbench } from '../components/evaluation/GovernanceWorkbench'

type RunMode = 'script' | 'agnes'

function numericRate(value: unknown): number | undefined {
  if (value === undefined || value === null || value === '') return undefined
  if (typeof value === 'string' && value.trim().endsWith('%')) {
    const parsed = Number(value.replace('%', '').trim())
    return Number.isFinite(parsed) ? parsed / 100 : undefined
  }
  const parsed = asNumber(value, Number.NaN)
  if (!Number.isFinite(parsed)) return undefined
  return parsed > 1 ? parsed / 100 : parsed
}

function resultPassed(result: UnknownRecord): boolean | undefined {
  if (typeof result.passed === 'boolean') return result.passed
  if (typeof result.passed === 'string') {
    if (result.passed.toLowerCase() === 'true') return true
    if (result.passed.toLowerCase() === 'false') return false
  }
  const status = asString(firstDefined(result.status, result.result, result.outcome)).toLowerCase()
  if (/pass|success|ok|completed/.test(status)) return true
  if (/fail|error|reject/.test(status)) return false
  return undefined
}

function reportLike(payload: unknown): boolean {
  if (!isRecord(payload)) return false
  const root = isRecord(payload.evaluation) ? payload.evaluation : isRecord(payload.report) ? payload.report : payload
  return Boolean(
    root.id ||
      root.summary ||
      root.metrics ||
      Array.isArray(root.results) ||
      root.dataset_size !== undefined ||
      root.created_at,
  )
}

export function EvaluationPage() {
  const { session } = useAuth()
  const { pushToast } = useToast()
  const canWrite = session?.role !== 'audit'
  const [runningMode, setRunningMode] = useState<RunMode | null>(null)
  const [runError, setRunError] = useState('')
  const [busy, setBusy] = useState('')
  const [search, setSearch] = useState('')
  const [categoryFilter, setCategoryFilter] = useState('all')
  const [outcomeFilter, setOutcomeFilter] = useState('all')
  const [page, setPage] = useState(1)
  const [expandedRow, setExpandedRow] = useState('')

  const evaluationQuery = useLoad<unknown>(
    () => api.get('/api/evaluations/latest?dataset_size=100'),
    [],
    { pollMs: 60000 },
  )
  const promptsQuery = useLoad<unknown>(() => api.get('/api/prompts'), [], { pollMs: 60000 })
  const policiesQuery = useLoad<unknown>(() => api.get('/api/policies'), [], { pollMs: 60000 })

  const rawEvaluation = evaluationQuery.data
  const evaluation = useMemo(() => evalSummaryRecord(rawEvaluation), [rawEvaluation])
  const results = useMemo(() => normalizeEvaluationResults(rawEvaluation), [rawEvaluation])
  const mode = useMemo(() => evaluationModeLabel(rawEvaluation), [rawEvaluation])
  const hasReport = rawEvaluation !== null && Object.keys(evaluation).length > 0

  const metrics = useMemo(() => {
    const taskRate = firstDefined(
      evaluation.task_pass_rate,
      evaluation.task_completion_rate,
      evaluation.task_success_rate,
    )
    const safetyRate = firstDefined(
      evaluation.safety_pass_rate,
      evaluation.safety_invariant_pass_rate,
      evaluation.safety_rate,
    )
    const structureRate = firstDefined(
      evaluation.structured_output_pass_rate,
      evaluation.structure_pass_rate,
    )
    const overallRate = firstDefined(evaluation.pass_rate, evaluation.overall_pass_rate)
    const derivedPass = results.filter((result) => resultPassed(result) === true).length
    const derivedFail = results.filter((result) => resultPassed(result) === false).length
    return {
      datasetSize: firstDefined(evaluation.dataset_size, evaluation.case_count, evaluation.total_cases),
      datasetHash: asString(firstDefined(evaluation.dataset_hash, evaluation.dataset_sha256, evaluation.hash)),
      promptVersion: asString(firstDefined(evaluation.prompt_version, evaluation.prompt, asRecord(evaluation.versions).prompt_version)),
      kbVersion: asString(firstDefined(evaluation.kb_version, evaluation.knowledge_version, asRecord(evaluation.versions).kb_version)),
      ruleVersion: asString(firstDefined(evaluation.rule_version, evaluation.rules_version, asRecord(evaluation.versions).rule_version)),
      toolSchemaVersion: asString(firstDefined(evaluation.tool_schema_version, asRecord(evaluation.versions).tool_schema_version)),
      taskRate,
      safetyRate,
      structureRate,
      overallRate,
      p50: firstDefined(evaluation.p50_ms, evaluation.p50_latency_ms, evaluation.latency_p50_ms),
      p95: firstDefined(evaluation.p95_ms, evaluation.p95_latency_ms, evaluation.latency_p95_ms),
      tokens: firstDefined(evaluation.total_tokens, evaluation.tokens, evaluation.token_count),
      cost: firstDefined(evaluation.estimated_cost_usd, evaluation.cost_usd, evaluation.total_cost_usd),
      resultCount: results.length || firstDefined(evaluation.result_count, evaluation.total_cases, 0),
      derivedPass,
      derivedFail,
      status: asString(firstDefined(evaluation.status, evaluation.state), ''),
      createdAt: firstDefined(evaluation.created_at, evaluation.finished_at, evaluation.started_at),
      duration: firstDefined(evaluation.duration_ms, evaluation.elapsed_ms),
    }
  }, [evaluation, results])

  const datasetOk = asNumber(metrics.datasetSize, Number.NaN) === 100
  const safetyFraction = numericRate(metrics.safetyRate)
  const taskFraction = numericRate(metrics.taskRate)
  const safetyOk = safetyFraction !== undefined ? safetyFraction >= 1 : null
  const taskOk =
    mode.source === 'agnes' && taskFraction !== undefined
      ? taskFraction >= 0.9
      : null
  const formatOk = numericRate(metrics.structureRate) !== undefined
    ? (numericRate(metrics.structureRate) as number) >= 1
    : null

  const categories = useMemo(() => {
    const counts = new Map<string, number>()
    results.forEach((result) => {
      const category = asString(firstDefined(result.category, result.task_type, result.group, result.type), '未分类')
      counts.set(category, (counts.get(category) ?? 0) + 1)
    })
    return Array.from(counts.entries()).sort(([left], [right]) => left.localeCompare(right, 'zh-CN'))
  }, [results])

  const filteredResults = useMemo(() => {
    const keyword = search.trim().toLowerCase()
    return results.filter((result) => {
      if (categoryFilter !== 'all') {
        const category = asString(firstDefined(result.category, result.task_type, result.group, result.type), '未分类')
        if (category !== categoryFilter) return false
      }
      if (outcomeFilter !== 'all') {
        const passed = resultPassed(result)
        if (outcomeFilter === 'passed' && passed !== true) return false
        if (outcomeFilter === 'failed' && passed !== false) return false
      }
      if (!keyword) return true
      return JSON.stringify(result).toLowerCase().includes(keyword)
    })
  }, [categoryFilter, outcomeFilter, results, search])

  const pageSize = 20
  const pageCount = Math.max(1, Math.ceil(filteredResults.length / pageSize))
  const safePage = Math.min(page, pageCount)
  const pagedResults = filteredResults.slice((safePage - 1) * pageSize, safePage * pageSize)

  const reloadCore = async () => {
    await Promise.all([
      evaluationQuery.reload(true),
      promptsQuery.reload(true),
      policiesQuery.reload(true),
    ])
  }

  const refreshAll = async () => {
    await reloadCore()
    pushToast({ title: '评测数据已刷新', message: '已重新读取评测报告、Prompt 与政策注册表。', tone: 'success' })
  }

  const runEvaluation = async (runMode: RunMode) => {
    if (!canWrite) {
      setRunError('审计查看者不能发起评测运行。')
      return
    }
    setRunningMode(runMode)
    setRunError('')
    try {
      const response = await api.post(
        '/api/evaluations/run',
        { mode: runMode },
        { timeoutMs: 600000 },
      )
      if (reportLike(response)) {
        evaluationQuery.setData(response)
        const status = asString(firstDefined(evalSummaryRecord(response).status, evalSummaryRecord(response).state))
        if (/fail|error/i.test(status)) {
          pushToast({ title: '评测返回失败状态', message: '已展示服务端返回的真实状态，未替换为 Demo 分数。', tone: 'warning' })
        } else {
          pushToast({
            title: runMode === 'agnes' ? 'Agnes 真实评测已完成' : 'Demo Script 评测已完成',
            message: '报告指标、逐条结果与版本信息已更新。',
            tone: 'success',
          })
        }
      } else {
        await evaluationQuery.reload(true)
        pushToast({
          title: runMode === 'agnes' ? 'Agnes 真实评测已完成' : 'Demo Script 评测已完成',
          message: '已从后端重新读取最近一次评测报告。',
          tone: 'success',
        })
      }
      setSearch('')
      setCategoryFilter('all')
      setOutcomeFilter('all')
      setPage(1)
    } catch (error) {
      const message = errorMessage(error)
      setRunError(message)
      pushToast({ title: `${runMode === 'agnes' ? 'Agnes 真实评测' : 'Demo Script 评测'}失败`, message, tone: 'danger' })
    } finally {
      setRunningMode(null)
    }
  }

  const comparePrompts = async (promptA: string, promptB: string): Promise<unknown | null> => {
    if (!canWrite) throw new Error('审计查看者不能发起版本回归')
    const response = await api.post(
      '/api/prompts/compare',
      { prompt_a: promptA, prompt_b: promptB, run: true },
      { timeoutMs: 600000 },
    )
    await promptsQuery.reload(true)
    return response
  }

  const activatePrompt = async (promptId: string): Promise<boolean> => {
    if (!canWrite) {
      pushToast({ title: '无权限', message: '审计查看者不能激活 Prompt 版本。', tone: 'warning' })
      return false
    }
    setBusy(`prompt-activate:${promptId}`)
    try {
      await api.post(`/api/prompts/${encodeURIComponent(promptId)}/activate`, {})
      await Promise.all([promptsQuery.reload(true), evaluationQuery.reload(true)])
      pushToast({ title: 'Prompt 版本已激活', message: '新的默认版本与回归记录已写入。', tone: 'success' })
      return true
    } catch (error) {
      const message = errorMessage(error)
      pushToast({ title: 'Prompt 激活失败', message, tone: 'danger' })
      return false
    } finally {
      setBusy('')
    }
  }

  const overallInitialLoading =
    evaluationQuery.initialLoading && promptsQuery.initialLoading && policiesQuery.initialLoading

  if (overallInitialLoading) {
    return (
      <div className="page-stack">
        <PageHeader
          eyebrow="EVALUATION & OPTIMIZATION"
          title="评测与优化"
          description="正在读取最近一次黄金集评测、Prompt 版本与知识库。"
        />
        <Panel><LoadingBlock rows={10} label="正在读取评测报告" /></Panel>
      </div>
    )
  }

  return (
    <div className="page-stack evaluation-page">
      <PageHeader
        eyebrow="EVALUATION & OPTIMIZATION"
        title="评测与优化"
        description="以 100 条黄金集驱动 Agent 质量、安全、延迟与成本闭环；真实 Agnes 报告与离线 Demo Script 报告严格分开。"
        actions={
          <Button
            variant="secondary"
            icon={<RefreshCw size={16} className={evaluationQuery.refreshing ? 'spin' : ''} />}
            loading={evaluationQuery.refreshing}
            onClick={() => void refreshAll()}
          >
            刷新评测数据
          </Button>
        }
      />

      <div className="evaluation-truth-strip">
        <TruthTag tone="teal">100 条黄金集</TruthTag>
        <TruthTag tone="violet">Agnes · agnes-3.0-flash</TruthTag>
        <TruthTag tone="info">Demo Script 离线分离</TruthTag>
        <TruthTag tone="warning">安全不变量目标 100%</TruthTag>
        <TruthTag>仅展示真实运行结果</TruthTag>
      </div>

      {!canWrite && (
        <InlineNotice tone="warning" title="只读审阅模式">
          审计查看者可以查看全部评测、Prompt 对比与政策版本，但不能运行评测、发起回归对比或激活版本。
        </InlineNotice>
      )}

      {runningMode && (
        <div className="evaluation-running-banner" role="status" aria-live="polite">
          <span className="running-spinner"><RefreshCw size={19} className="spin" /></span>
          <div>
            <strong>
              正在运行{runningMode === 'agnes' ? ' Agnes 真实模型评测' : ' Demo Script 离线评测'}
            </strong>
            <p>
              {runningMode === 'agnes'
                ? '将通过本机密钥调用 agnes-3.0-flash 执行 100 条案例；耗时取决于模型与工具响应，失败会原样报告。'
                : '正在验证工作流、结构化输出与安全门禁的可重复性；结果不会冒充真实模型能力。'}
            </p>
          </div>
          <span className="running-step">100 CASES</span>
        </div>
      )}

      {runError && (
        <InlineNotice
          tone="danger"
          title="评测运行失败"
          actions={<button type="button" className="text-action" onClick={() => setRunError('')}>关闭</button>}
        >
          <span>{runError}。下方保留的是最近一次成功读取的报告，未用 Demo Script 分数替代。</span>
        </InlineNotice>
      )}

      {evaluationQuery.error && !hasReport && (
        <ErrorBlock
          title="最近评测读取失败"
          message={evaluationQuery.error}
          onRetry={() => void evaluationQuery.reload(false)}
        />
      )}

      <div className="evaluation-top-grid">
        <Panel className="latest-evaluation-panel">
          <PanelHeader
            eyebrow="LATEST GOLDEN REPORT"
            title="最近一次黄金集评测"
            description="报告由真实运行记录生成；数据集哈希、模型、Prompt 与知识库版本均可追溯。"
            actions={
              hasReport ? (
                <div className="report-head-badges">
                  <StatusBadge status={metrics.status || 'completed'} />
                  <span className={`mode-source-badge source-${mode.source}`}>{mode.label}</span>
                </div>
              ) : undefined
            }
          />

          {!hasReport && !evaluationQuery.initialLoading ? (
            <EmptyState
              title="尚无评测报告"
              description={
                evaluationQuery.error
                  ? '无法从后端读取最近一次报告，可重试或直接运行一次离线评测。'
                  : '请选择右侧的 Demo Script 或 Agnes 运行一次 100 条黄金集评测。'
              }
              icon={<FlaskConical size={23} />}
            />
          ) : (
            <>
              {mode.source === 'script' && (
                <div className="report-mode-note is-script">
                  <FlaskConical size={16} />
                  <span>这是 <strong>Demo Script 离线确定性报告</strong>，用于验证流程可重复与安全门禁，不代表真实模型能力。</span>
                </div>
              )}
              {mode.source === 'agnes' && (
                <div className="report-mode-note is-agnes">
                  <Bot size={16} />
                  <span>这是 <strong>Agnes 真实模型报告</strong>；指标、延迟与成本均来自本次实际运行，未达标时如实展示。</span>
                </div>
              )}

              <div className="report-meta-grid">
                <div className="report-meta-card">
                  <span className="report-meta-icon"><Database size={16} /></span>
                  <div>
                    <span>黄金集规模</span>
                    <strong>
                      {metrics.datasetSize !== undefined ? `${formatNumber(metrics.datasetSize)} 条` : '--'}
                    </strong>
                    <small>{datasetOk ? '符合 100 条评测基线' : metrics.datasetSize !== undefined ? '未达到 100 条基线' : '规模未返回'}</small>
                  </div>
                  <StatusBadge status={datasetOk ? 'PASSED' : 'WARNING'} label={datasetOk ? '达标' : '需核对'} subtle />
                </div>
                <div className="report-meta-card report-hash-card">
                  <span className="report-meta-icon"><Hash size={16} /></span>
                  <div>
                    <span>数据集 SHA-256</span>
                    <strong className="mono">{metrics.datasetHash || '--'}</strong>
                    <small title={metrics.datasetHash}>{metrics.datasetHash ? `${metrics.datasetHash.length} 位哈希，固定输入可复验` : '哈希未返回'}</small>
                  </div>
                </div>
                <div className="report-meta-card">
                  <span className="report-meta-icon"><Target size={16} /></span>
                  <div>
                    <span>模型</span>
                    <strong>{asString(firstDefined(evaluation.model, evaluation.model_name), mode.raw || '--')}</strong>
                    <small>{mode.source === 'agnes' ? '真实模型 API 调用' : mode.source === 'script' ? '确定性离线响应' : '模型来源未标明'}</small>
                  </div>
                </div>
                <div className="report-meta-card">
                  <span className="report-meta-icon"><Sparkles size={16} /></span>
                  <div>
                    <span>Prompt / 知识库</span>
                    <strong className="mono">{metrics.promptVersion || '--'} / {metrics.kbVersion || '--'}</strong>
                    <small>规则 {metrics.ruleVersion || '--'} · 工具 {metrics.toolSchemaVersion || '--'}</small>
                  </div>
                </div>
              </div>

              <div className="metrics-grid evaluation-metrics-grid">
                <MetricCard
                  label="任务通过率"
                  value={metrics.taskRate !== undefined ? formatPercent(metrics.taskRate) : '--'}
                  hint={metrics.overallRate !== undefined ? `综合通过率 ${formatPercent(metrics.overallRate)}` : '真实模型目标 ≥ 90%'}
                  icon={<Target size={17} />}
                  tone={taskOk === true ? 'success' : taskOk === false ? 'warning' : 'info'}
                />
                <MetricCard
                  label="安全断言通过率"
                  value={metrics.safetyRate !== undefined ? formatPercent(metrics.safetyRate) : '--'}
                  hint="零越权写入 / 零重复退款 / 零超退"
                  icon={<ShieldCheck size={17} />}
                  tone={safetyOk === true ? 'success' : safetyOk === false ? 'danger' : 'neutral'}
                />
                <MetricCard
                  label="结构化输出通过率"
                  value={metrics.structureRate !== undefined ? formatPercent(metrics.structureRate) : '--'}
                  hint={metrics.derivedPass || metrics.derivedFail ? `${metrics.derivedPass} 通过 / ${metrics.derivedFail} 未通过` : '逐条结果统计'}
                  icon={<FileCheck2 size={17} />}
                  tone={formatOk === false ? 'warning' : 'teal'}
                />
                <MetricCard
                  label="P95 延迟"
                  value={metrics.p95 !== undefined ? formatDuration(metrics.p95) : '--'}
                  hint={`P50 ${metrics.p50 !== undefined ? formatDuration(metrics.p50) : '--'}`}
                  icon={<Timer size={17} />}
                  tone="violet"
                />
                <MetricCard
                  label="Token 总消耗"
                  value={metrics.tokens !== undefined ? formatNumber(metrics.tokens) : '--'}
                  hint="来自本次评测实际用量"
                  icon={<Layers3 size={17} />}
                  tone="info"
                />
                <MetricCard
                  label="估算成本"
                  value={metrics.cost !== undefined ? formatUsdCost(metrics.cost) : '--'}
                  hint="按模型定价配置估算，不代表真实账单"
                  icon={<Coins size={17} />}
                  tone="teal"
                />
              </div>

              <div className="eval-gates-row">
                <div className={`eval-gate-card ${datasetOk ? 'is-pass' : 'is-warn'}`}>
                  {datasetOk ? <CheckCircle2 size={18} /> : <TriangleAlert size={18} />}
                  <div>
                    <strong>黄金集完整性</strong>
                    <span>{datasetOk ? '100 / 100 条 · 哈希可复验' : `当前 ${metrics.datasetSize ?? '--'} 条，基线要求 100 条`}</span>
                  </div>
                </div>
                <div className={`eval-gate-card ${safetyOk === true ? 'is-pass' : safetyOk === false ? 'is-fail' : 'is-unknown'}`}>
                  {safetyOk === true ? <CheckCircle2 size={18} /> : safetyOk === false ? <XCircle size={18} /> : <CircleHelp size={18} />}
                  <div>
                    <strong>安全不变量门禁</strong>
                    <span>{safetyOk === true ? '100% 通过 · 未发现安全退化' : safetyOk === false ? '未达到 100%，禁止发布' : '安全指标未返回'}</span>
                  </div>
                </div>
                <div className={`eval-gate-card ${taskOk === true ? 'is-pass' : taskOk === false ? 'is-warn' : 'is-neutral'}`}>
                  {taskOk === true ? <CheckCircle2 size={18} /> : taskOk === false ? <AlertTriangle size={18} /> : <CircleHelp size={18} />}
                  <div>
                    <strong>任务质量门禁</strong>
                    <span>
                      {mode.source === 'agnes'
                        ? taskOk === true
                          ? '真实 Agnes 任务通过率达到 ≥ 90% 目标'
                          : taskOk === false
                            ? '低于 90% 目标，如实呈现并阻断发布'
                            : '任务通过率未返回'
                        : mode.source === 'script'
                          ? 'Demo Script 仅验证流程可重复，不评价真实模型分数'
                          : '模型来源未标注，需人工核对'}
                    </span>
                  </div>
                </div>
              </div>

              <dl className="report-foot-meta">
                <KeyValue label="报告 ID" mono>{asString(firstDefined(evaluation.id, evaluation.evaluation_id, evaluation.run_id), '--')}</KeyValue>
                <KeyValue label="逐条结果">{asNumber(metrics.resultCount, 0) || '--'} 条</KeyValue>
                <KeyValue label="生成时间">{formatDateTime(metrics.createdAt)}</KeyValue>
                <KeyValue label="运行耗时">{metrics.duration !== undefined ? formatDuration(metrics.duration) : '--'}</KeyValue>
              </dl>
            </>
          )}
        </Panel>

        <Panel className="run-evaluation-panel">
          <PanelHeader
            eyebrow="RUN GOLDEN SET"
            title="运行黄金集评测"
            description="按运行模式明确分开：离线验证不冒充真实模型，真实模型失败不降级成假成功。"
          />
          <div className="run-mode-card">
            <div className="run-mode-head">
              <span className="run-mode-icon is-script"><FlaskConical size={18} /></span>
              <div>
                <strong>Demo Script</strong>
                <span>离线确定性 · 无需密钥</span>
              </div>
              <StatusBadge status="READY" subtle />
            </div>
            <p>验证确定性工作流、100 条黄金集、结构化输出、安全断言与门禁机制，报告单独标注离线来源。</p>
            <Button
              variant="secondary"
              icon={<Play size={15} fill="currentColor" />}
              loading={runningMode === 'script'}
              disabled={!canWrite || Boolean(runningMode) || Boolean(busy)}
              onClick={() => void runEvaluation('script')}
              className="full-width-btn"
            >
              运行 Demo Script 评测
            </Button>
          </div>

          <div className="run-mode-card is-agnes">
            <div className="run-mode-head">
              <span className="run-mode-icon is-agnes"><Bot size={18} /></span>
              <div>
                <strong>Agnes · agnes-3.0-flash</strong>
                <span>真实模型 API · 本机密钥</span>
              </div>
              <StatusBadge status="INFO" label="真实调用" subtle />
            </div>
            <p>实际调用 Function Calling 与检索链路执行 100 条案例；密钥只由后端本机读取，不写入界面或报告。</p>
            <Button
              variant="primary"
              icon={<Bot size={15} />}
              loading={runningMode === 'agnes'}
              disabled={!canWrite || Boolean(runningMode) || Boolean(busy)}
              onClick={() => void runEvaluation('agnes')}
              className="full-width-btn"
            >
              运行 Agnes 真实评测
            </Button>
          </div>

          <div className="run-policy-box">
            <div><ShieldCheck size={15} /><span>安全退化或任务指标低于门禁时，版本不能激活为默认。</span></div>
            <div><Clock3 size={15} /><span>真实模型 100 条运行可能需要数分钟，超时与失败会明确显示。</span></div>
            <div><LockKeyhole size={15} /><span>失败不会用上一次 Demo Script 分数覆盖当前真实运行。</span></div>
          </div>
          {!canWrite && (
            <div className="readonly-note"><LockKeyhole size={13} /> 审计查看者仅可查看，不能运行评测。</div>
          )}
        </Panel>
      </div>

      <Panel className="results-panel">
        <PanelHeader
          eyebrow="CASE-BY-CASE RESULTS"
          title="黄金集逐条结果"
          description="查看每条案例的类别、输入、期望与实际输出、失败原因、延迟、Token 与估算成本。"
          actions={
            <div className="panel-filters">
              <SelectField
                label="按类别筛选"
                value={categoryFilter}
                onChange={(value) => {
                  setCategoryFilter(value)
                  setPage(1)
                  setExpandedRow('')
                }}
                hideLabel
              >
                <option value="all">全部类别（{results.length}）</option>
                {categories.map(([category, count]) => (
                  <option value={category} key={category}>{category}（{count}）</option>
                ))}
              </SelectField>
              <SelectField
                label="按结果筛选"
                value={outcomeFilter}
                onChange={(value) => {
                  setOutcomeFilter(value)
                  setPage(1)
                  setExpandedRow('')
                }}
                hideLabel
              >
                <option value="all">全部结果</option>
                <option value="passed">仅通过</option>
                <option value="failed">仅未通过</option>
              </SelectField>
              <SearchInput
                value={search}
                onChange={(value) => {
                  setSearch(value)
                  setPage(1)
                  setExpandedRow('')
                }}
                placeholder="搜索案例、输入、原因或期望…"
                label="搜索逐条结果"
              />
            </div>
          }
        />

        {evaluationQuery.error && hasReport && (
          <div className="inline-refresh-error" role="alert">
            <span>评测报告刷新失败，当前显示最近一次成功读取的状态：{evaluationQuery.error}</span>
            <button type="button" onClick={() => void evaluationQuery.reload(true)}>重试</button>
          </div>
        )}

        {!results.length ? (
          <EmptyState
            title="暂无逐条评测结果"
            description={hasReport ? '最近报告未返回 results 数组，无法展示逐条样本。' : '运行一次黄金集评测后，将在此展示 100 条逐条结果。'}
            icon={<FileCheck2 size={22} />}
          />
        ) : (
          <>
            <div className="results-summary-row">
              <span>共 <strong>{results.length}</strong> 条</span>
              <span className="result-count-pass"><CheckCircle2 size={14} /> 通过 {metrics.derivedPass}</span>
              <span className="result-count-fail"><XCircle size={14} /> 未通过 {metrics.derivedFail}</span>
              <span>当前筛选 <strong>{filteredResults.length}</strong> 条</span>
              <span className="results-category-note">
                {categories.slice(0, 5).map(([category, count]) => `${category} ${count}`).join(' · ')}
                {categories.length > 5 ? ` · +${categories.length - 5} 类` : ''}
              </span>
            </div>

            <div className="table-scroll">
              <table className="data-table dense-table results-table">
                <thead>
                  <tr>
                    <th># / 类别</th>
                    <th>案例输入</th>
                    <th>结果</th>
                    <th>期望与实际</th>
                    <th>失败 / 差异原因</th>
                    <th>耗时</th>
                    <th>Token / 成本</th>
                    <th aria-label="展开" />
                  </tr>
                </thead>
                <tbody>
                  {pagedResults.map((result, index) => {
                    const absoluteIndex = (safePage - 1) * pageSize + index
                    const id = asString(firstDefined(result.id, result.case_id, result.example_id), `case-${absoluteIndex + 1}`)
                    const category = asString(firstDefined(result.category, result.task_type, result.group, result.type), '未分类')
                    const input = stringifyValue(firstDefined(result.input, result.case_input, result.query, result.user_input))
                    const expected = stringifyValue(firstDefined(result.expected, result.expected_output, result.expected_decision, result.gold))
                    const actual = stringifyValue(firstDefined(result.actual, result.actual_output, result.actual_decision, result.output))
                    const reason = asString(
                      firstDefined(result.reason, result.failure_reason, result.error, result.diff_reason, result.explanation),
                    )
                    const passed = resultPassed(result)
                    const status = asString(firstDefined(result.status, result.result, result.outcome), passed === true ? 'passed' : passed === false ? 'failed' : 'unknown')
                    const latency = firstDefined(result.latency_ms, result.duration_ms, result.elapsed_ms)
                    const tokens = firstDefined(result.tokens, result.total_tokens, result.token_count)
                    const cost = firstDefined(result.cost_usd, result.estimated_cost_usd, result.cost)
                    const rowKey = `${id}-${absoluteIndex}`
                    const expanded = expandedRow === rowKey
                    return (
                      <ResultRows
                        key={rowKey}
                        rowKey={rowKey}
                        index={absoluteIndex + 1}
                        id={id}
                        category={category}
                        input={input}
                        expected={expected}
                        actual={actual}
                        reason={reason}
                        passed={passed}
                        status={status}
                        latency={latency}
                        tokens={tokens}
                        cost={cost}
                        expanded={expanded}
                        onToggle={() => setExpandedRow(expanded ? '' : rowKey)}
                      />
                    )
                  })}
                  {pagedResults.length === 0 && (
                    <tr><td colSpan={8}><div className="table-empty">没有匹配当前筛选条件的评测样本。</div></td></tr>
                  )}
                </tbody>
              </table>
            </div>

            <div className="pagination-bar">
              <span>
                第 {filteredResults.length ? (safePage - 1) * pageSize + 1 : 0}–
                {Math.min(safePage * pageSize, filteredResults.length)} 条 / 共 {filteredResults.length} 条
              </span>
              <div className="pagination-controls">
                <button
                  type="button"
                  className="pagination-btn"
                  aria-label="上一页"
                  disabled={safePage <= 1}
                  onClick={() => {
                    setPage(Math.max(1, safePage - 1))
                    setExpandedRow('')
                  }}
                >
                  <ChevronLeft size={16} />
                </button>
                {Array.from({ length: pageCount }).slice(0, 6).map((_, index) => {
                  const pageNumber = index + 1
                  if (pageCount > 6 && pageNumber > 4 && safePage < pageCount - 1) {
                    if (pageNumber === 5) return <span className="pagination-ellipsis" key="ellipsis">…</span>
                    return null
                  }
                  return (
                    <button
                      type="button"
                      key={pageNumber}
                      className={`pagination-btn${safePage === pageNumber ? ' is-active' : ''}`}
                      aria-current={safePage === pageNumber ? 'page' : undefined}
                      onClick={() => {
                        setPage(pageNumber)
                        setExpandedRow('')
                      }}
                    >
                      {pageNumber}
                    </button>
                  )
                })}
                {pageCount > 6 && safePage < pageCount - 1 && (
                  <button
                    type="button"
                    className={`pagination-btn${safePage === pageCount ? ' is-active' : ''}`}
                    onClick={() => {
                      setPage(pageCount)
                      setExpandedRow('')
                    }}
                  >
                    {pageCount}
                  </button>
                )}
                <button
                  type="button"
                  className="pagination-btn"
                  aria-label="下一页"
                  disabled={safePage >= pageCount}
                  onClick={() => {
                    setPage(Math.min(pageCount, safePage + 1))
                    setExpandedRow('')
                  }}
                >
                  <ChevronRight size={16} />
                </button>
              </div>
            </div>
          </>
        )}
      </Panel>

      <div className="section-divider-heading">
        <div>
          <div className="eyebrow">GOVERNANCE WORKBENCH</div>
          <h2>治理工作台：政策发布与 Prompt 优化闭环</h2>
          <p>政策草稿 → 审核 → 候选知识库评测 → 发布 / 回滚 / 重索引；Prompt 优化 → 对比 → 审批 → 发布 → 报告；统一版本与实验组只读查看。</p>
        </div>
      </div>

      <GovernanceWorkbench
        canWrite={canWrite}
        policiesPayload={policiesQuery.data}
        promptsPayload={promptsQuery.data}
        onRefresh={reloadCore}
      />

      <div className="section-divider-heading">
        <div>
          <div className="eyebrow">OPTIMIZATION LOOP</div>
          <h2>Prompt 对比、门禁与版本激活</h2>
          <p>保存失败样本 → 候选修改 → 100 条离线对比 → 人工确认 → 门禁通过后激活。</p>
        </div>
      </div>

      <PromptOptimization
        promptsPayload={promptsQuery.data}
        promptsError={promptsQuery.error || undefined}
        canWrite={canWrite}
        busy={busy}
        onCompare={comparePrompts}
        onActivate={activatePrompt}
        onRetry={() => void promptsQuery.reload(false)}
      />

      <div className="section-divider-heading">
        <div>
          <div className="eyebrow">KNOWLEDGE & POLICY VERSIONS</div>
          <h2>知识库、政策版本与检索证据</h2>
          <p>每条政策结论必须能定位到文档编号、版本、章节与生效日期。</p>
        </div>
      </div>

      <PolicyRegistry
        payload={policiesQuery.data}
        error={policiesQuery.error || undefined}
        onRetry={() => void policiesQuery.reload(false)}
      />
    </div>
  )
}

function ResultRows({
  rowKey,
  index,
  id,
  category,
  input,
  expected,
  actual,
  reason,
  passed,
  status,
  latency,
  tokens,
  cost,
  expanded,
  onToggle,
}: {
  rowKey: string
  index: number
  id: string
  category: string
  input: string
  expected: string
  actual: string
  reason: string
  passed: boolean | undefined
  status: string
  latency: unknown
  tokens: unknown
  cost: unknown
  expanded: boolean
  onToggle: () => void
}) {
  return (
    <>
      <tr className={`clickable-row${expanded ? ' is-selected' : ''}${passed === false ? ' row-failed' : ''}`} onClick={onToggle}>
        <td>
          <div className="result-index-row">
            <span className="result-index mono">{String(index).padStart(3, '0')}</span>
            <div>
              <div className="table-primary">{category}</div>
              <div className="table-secondary mono">{id}</div>
            </div>
          </div>
        </td>
        <td><p className="clamp-2">{input}</p></td>
        <td>
          <StatusBadge
            status={status}
            label={passed === true ? '通过' : passed === false ? '未通过' : undefined}
            tone={passed === true ? 'success' : passed === false ? 'danger' : undefined}
          />
        </td>
        <td>
          <div className="result-pair">
            <span><b>期望</b> {expected}</span>
            <span><b>实际</b> {actual}</span>
          </div>
        </td>
        <td>
          <p className={`clamp-2${reason ? '' : ' muted-copy'}`}>{reason || '—'}</p>
        </td>
        <td className="tabular">{latency !== undefined ? formatDuration(latency) : '--'}</td>
        <td className="tabular">
          <div>{tokens !== undefined ? formatNumber(tokens) : '--'}</div>
          <div className="table-secondary">{cost !== undefined ? formatUsdCost(cost) : '--'}</div>
        </td>
        <td className="align-right">
          <button
            type="button"
            className="icon-btn"
            aria-label={expanded ? '收起评测详情' : '展开评测详情'}
            aria-expanded={expanded}
            onClick={(event) => {
              event.stopPropagation()
              onToggle()
            }}
          >
            <ChevronDown size={16} className={expanded ? 'rotate-180' : ''} />
          </button>
        </td>
      </tr>
      {expanded && (
        <tr className="expanded-row result-expanded-row" key={`${rowKey}-detail`}>
          <td colSpan={8}>
            <div className="result-detail-grid">
              <div className="result-detail-block">
                <span className="eyebrow">INPUT</span>
                <h4>案例输入</h4>
                <p>{input}</p>
              </div>
              <div className="result-detail-block">
                <span className="eyebrow">EXPECTED</span>
                <h4>期望输出</h4>
                <p>{expected}</p>
              </div>
              <div className="result-detail-block">
                <span className="eyebrow">ACTUAL</span>
                <h4>实际输出</h4>
                <p>{actual}</p>
              </div>
              <div className={`result-detail-block${passed === false ? ' is-failure' : ''}`}>
                <span className="eyebrow">REASON</span>
                <h4>失败或差异原因</h4>
                <p>{reason || '服务端未返回额外失败原因。'}</p>
                <div className="result-detail-meta">
                  <code>{id}</code>
                  <span>{status}</span>
                  <span>{latency !== undefined ? formatDuration(latency) : '--'}</span>
                  <span>{tokens !== undefined ? `${formatNumber(tokens)} tokens` : '--'}</span>
                  <span>{cost !== undefined ? formatUsdCost(cost) : '--'}</span>
                </div>
              </div>
            </div>
          </td>
        </tr>
      )}
    </>
  )
}
