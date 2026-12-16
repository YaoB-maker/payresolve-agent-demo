import {
  AlertTriangle,
  ArrowLeftRight,
  CheckCircle2,
  Diff,
  FileCode2,
  FlaskConical,
  GitCompareArrows,
  LockKeyhole,
  Play,
  RefreshCw,
  Rocket,
  Search,
  ShieldAlert,
  ShieldCheck,
  XCircle,
} from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import { asString, firstDefined, type UnknownRecord } from '../../types'
import { formatDateTime, formatDuration, formatPercent, formatUsdCost } from '../../format'
import {
  Button,
  ConfirmDialog,
  Disclosure,
  EmptyState,
  ErrorBlock,
  KeyValue,
  Panel,
  PanelHeader,
  SearchInput,
  SelectField,
  StatusBadge,
} from '../ui'
import {
  formatMetricValue,
  normalizeComparison,
  normalizePrompts,
  type ComparisonMetricRow,
  type ComparisonView,
} from './evaluationHelpers'

function promptId(prompt: UnknownRecord): string {
  return asString(firstDefined(prompt.id, prompt.prompt_id, prompt.key))
}

function promptDisplay(prompt: UnknownRecord): string {
  const name = asString(firstDefined(prompt.name, prompt.prompt_name), 'Prompt')
  const version = asString(firstDefined(prompt.version, prompt.prompt_version), '--')
  const active = prompt.is_active === true ? ' · 当前默认' : ''
  return `${name} · v${version.replace(/^v/i, '')}${active}`
}

function metricDelta(metric: ComparisonMetricRow): string {
  if (metric.delta === undefined || metric.delta === null || metric.delta === '') return '--'
  const numeric = Number(metric.delta)
  if (typeof metric.delta === 'number' && Number.isFinite(numeric)) {
    if (Math.abs(numeric) < 1 && /rate|accuracy|pass/i.test(metric.key)) {
      const sign = numeric > 0 ? '+' : ''
      return `${sign}${(numeric * 100).toFixed(2)} pp`
    }
    if (/_ms$/.test(metric.key)) {
      const sign = numeric > 0 ? '+' : ''
      return `${sign}${formatDuration(numeric)}`
    }
    if (/cost|usd/.test(metric.key)) {
      const sign = numeric > 0 ? '+' : ''
      return `${sign}$${Math.abs(numeric).toFixed(4)}`
    }
    return `${numeric > 0 ? '+' : ''}${new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 }).format(numeric)}`
  }
  return formatMetricValue(metric.delta)
}

function metricValue(metric: ComparisonMetricRow, value: unknown): string {
  if (typeof value === 'number') {
    if (/rate|accuracy|pass/i.test(metric.key)) return formatPercent(value)
    if (/_ms$/.test(metric.key)) return formatDuration(value)
    if (/cost|usd/i.test(metric.key)) return formatUsdCost(value)
    return new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 }).format(value)
  }
  return formatMetricValue(value)
}

function deltaDirection(metric: ComparisonMetricRow): 'good' | 'bad' | 'neutral' {
  if (typeof metric.delta !== 'number' || metric.delta === 0) return 'neutral'
  const higherIsBetter = /pass|accuracy|success|score/i.test(metric.key)
  const lowerIsBetter = /_ms$|token|cost|fail|regression|error/i.test(metric.key)
  if (higherIsBetter) return metric.delta > 0 ? 'good' : 'bad'
  if (lowerIsBetter) return metric.delta < 0 ? 'good' : 'bad'
  return 'neutral'
}

export function PromptOptimization({
  promptsPayload,
  promptsError,
  canWrite,
  busy,
  onCompare,
  onActivate,
  onRetry,
}: {
  promptsPayload: unknown
  promptsError?: string
  canWrite: boolean
  busy: string
  onCompare: (promptA: string, promptB: string) => Promise<unknown | null>
  onActivate: (promptId: string) => Promise<boolean>
  onRetry: () => void
}) {
  const prompts = useMemo(() => normalizePrompts(promptsPayload), [promptsPayload])
  const [baselineId, setBaselineId] = useState('')
  const [candidateId, setCandidateId] = useState('')
  const [search, setSearch] = useState('')
  const [comparison, setComparison] = useState<ComparisonView | null>(null)
  const [compareError, setCompareError] = useState('')
  const [comparing, setComparing] = useState(false)
  const [activateTarget, setActivateTarget] = useState<UnknownRecord | null>(null)

  useEffect(() => {
    if (!prompts.length) return
    const ids = prompts.map(promptId)
    if (!ids.includes(baselineId)) {
      const active = prompts.find((prompt) => prompt.is_active) ?? prompts[0]
      setBaselineId(promptId(active))
    }
    if (!ids.includes(candidateId)) {
      const activeId = promptId(prompts.find((prompt) => prompt.is_active) ?? prompts[0])
      const firstDifferent = prompts.find((prompt) => promptId(prompt) !== activeId) ?? prompts[0]
      setCandidateId(promptId(firstDifferent))
    }
  }, [prompts, baselineId, candidateId])

  const filteredPrompts = useMemo(() => {
    const keyword = search.trim().toLowerCase()
    if (!keyword) return prompts
    return prompts.filter((prompt) => JSON.stringify(prompt).toLowerCase().includes(keyword))
  }, [prompts, search])

  const baseline = prompts.find((prompt) => promptId(prompt) === baselineId)
  const candidate = prompts.find((prompt) => promptId(prompt) === candidateId)
  const activateId = activateTarget ? promptId(activateTarget) : ''
  const activating = Boolean(activateTarget && busy === `prompt-activate:${activateId}`)

  const runCompare = async () => {
    if (!baselineId || !candidateId || baselineId === candidateId) {
      setCompareError('请选择两个不同的 Prompt 版本进行对比。')
      return
    }
    setComparing(true)
    setCompareError('')
    setComparison(null)
    try {
      const response = await onCompare(baselineId, candidateId)
      if (response) setComparison(normalizeComparison(response))
    } catch (error) {
      setCompareError(error instanceof Error ? error.message : 'Prompt 回归对比失败')
    } finally {
      setComparing(false)
    }
  }

  const confirmActivate = async () => {
    if (!activateTarget) return
    const succeeded = await onActivate(activateId)
    if (succeeded) setActivateTarget(null)
  }

  return (
    <div className="evaluation-two-col">
      <Panel>
        <PanelHeader
          eyebrow="PROMPT REGISTRY"
          title="Prompt 版本注册表"
          description="版本变更必须通过 100 条黄金集回归；出现安全退化或低于任务门禁时不能成为默认版本。"
          actions={
            <SearchInput
              value={search}
              onChange={setSearch}
              placeholder="搜索 Prompt 名称、版本或状态…"
              label="搜索 Prompt"
            />
          }
        />
        {promptsError && <ErrorBlock title="Prompt 列表读取失败" message={promptsError} onRetry={onRetry} />}
        {!prompts.length && !promptsError ? (
          <EmptyState
            title="暂无 Prompt 版本"
            description="初始化 Prompt 注册表后，可在此对比并激活版本。"
            icon={<FileCode2 size={22} />}
          />
        ) : (
          <div className="prompt-list">
            {filteredPrompts.map((prompt, index) => {
              const id = promptId(prompt)
              const active = prompt.is_active === true
              const content = asString(firstDefined(prompt.content, prompt.template, prompt.text))
              const status = asString(firstDefined(prompt.status, prompt.state), 'DRAFT')
              return (
                <article className={`prompt-card${active ? ' is-active' : ''}`} key={id || `prompt-${index}`}>
                  <div className="prompt-card-head">
                    <div className="prompt-identity">
                      <span className="prompt-icon"><FileCode2 size={16} /></span>
                      <div>
                        <strong>{asString(firstDefined(prompt.name, prompt.prompt_name), 'Prompt')}</strong>
                        <span>
                          <code>{id}</code>
                          <span>v{asString(firstDefined(prompt.version, prompt.prompt_version), '--').replace(/^v/i, '')}</span>
                        </span>
                      </div>
                    </div>
                    <StatusBadge status={active ? 'ACTIVE' : status} label={active ? '当前默认' : undefined} subtle />
                  </div>
                  <div className="prompt-card-meta">
                    <span>更新 {formatDateTime(firstDefined(prompt.updated_at, prompt.created_at, prompt.published_at))}</span>
                    {asString(prompt.owner) && <span>负责人 {asString(prompt.owner)}</span>}
                    {asString(prompt.gate_status) && <StatusBadge status={asString(prompt.gate_status)} subtle />}
                  </div>
                  {content && (
                    <Disclosure summary="查看 Prompt 内容">
                      <pre className="code-preview">{content}</pre>
                    </Disclosure>
                  )}
                  <div className="prompt-card-actions">
                    <Button
                      variant="ghost"
                      size="sm"
                      icon={<Diff size={14} />}
                      onClick={() => {
                        if (active) {
                          setBaselineId(id)
                        } else {
                          setCandidateId(id)
                        }
                      }}
                    >
                      {active ? '设为基线' : '设为候选'}
                    </Button>
                    <Button
                      variant={active ? 'secondary' : 'primary'}
                      size="sm"
                      icon={active ? <CheckCircle2 size={14} /> : <Rocket size={14} />}
                      disabled={active || !canWrite || Boolean(busy)}
                      loading={activating && activateId === id}
                      onClick={() => setActivateTarget(prompt)}
                      title={!canWrite ? '审计查看者不能激活 Prompt' : undefined}
                    >
                      {active ? '当前默认版本' : '通过回归后激活'}
                    </Button>
                  </div>
                </article>
              )
            })}
            {filteredPrompts.length === 0 && <div className="table-empty">没有匹配当前搜索条件的 Prompt 版本。</div>}
          </div>
        )}
        {!canWrite && (
          <div className="readonly-note"><LockKeyhole size={13} /> 审计查看者可以查看版本与回归结果，但不能激活 Prompt。</div>
        )}
      </Panel>

      <Panel>
        <PanelHeader
          eyebrow="A/B REGRESSION GATE"
          title="Prompt 版本对比"
          description="选择基线版本与候选版本，运行完整黄金集回归并查看质量、安全、延迟与成本变化。"
          actions={<span className="mini-chip"><FlaskConical size={12} /> run: true</span>}
        />
        {!prompts.length ? (
          <EmptyState
            title="需要至少两个版本"
            description="后端返回 Prompt 版本后才能运行回归对比。"
            icon={<GitCompareArrows size={22} />}
          />
        ) : (
          <>
            <div className="compare-selectors">
              <SelectField label="基线版本 A" value={baselineId} onChange={setBaselineId}>
                {prompts.map((prompt) => (
                  <option value={promptId(prompt)} key={`a-${promptId(prompt)}`}>{promptDisplay(prompt)}</option>
                ))}
              </SelectField>
              <span className="compare-swap"><ArrowLeftRight size={17} /></span>
              <SelectField label="候选版本 B" value={candidateId} onChange={setCandidateId}>
                {prompts.map((prompt) => (
                  <option value={promptId(prompt)} key={`b-${promptId(prompt)}`}>{promptDisplay(prompt)}</option>
                ))}
              </SelectField>
            </div>
            {baselineId === candidateId && (
              <div className="inline-notice tone-warning">
                <AlertTriangle size={16} />
                <div>基线与候选选择了同一版本，请选择两个不同版本。</div>
              </div>
            )}
            <div className="compare-run-row">
              <div>
                <strong>完整 100 条黄金集回归</strong>
                <p>对比会实际调用所选模型与 Prompt；结果和门禁结论以服务端返回为准。</p>
              </div>
              <Button
                variant="primary"
                icon={<Play size={15} fill="currentColor" />}
                loading={comparing}
                disabled={!canWrite || !baselineId || !candidateId || baselineId === candidateId || Boolean(busy)}
                onClick={() => void runCompare()}
                title={!canWrite ? '审计查看者不能发起版本回归' : undefined}
              >
                运行回归对比
              </Button>
            </div>

            {compareError && (
              <div className="action-error-banner" role="alert">
                <XCircle size={16} />
                <div>
                  <strong>回归对比失败</strong>
                  <p>{compareError}</p>
                </div>
              </div>
            )}

            {comparing && (
              <div className="comparison-running" role="status">
                <span className="loading-orbit"><RefreshCw size={18} className="spin" /></span>
                <div>
                  <strong>正在运行 100 条黄金集回归</strong>
                  <p>等待后端完成评测与安全门禁判断，期间不会使用假数据填充结果。</p>
                </div>
              </div>
            )}

            {comparison && !comparing && (
              <div className="comparison-result">
                <div className={`comparison-gate ${comparison.passed === true ? 'is-pass' : comparison.passed === false ? 'is-fail' : 'is-unknown'}`}>
                  <span className="comparison-gate-icon">
                    {comparison.passed === true ? (
                      <ShieldCheck size={22} />
                    ) : comparison.passed === false ? (
                      <ShieldAlert size={22} />
                    ) : (
                      <GitCompareArrows size={22} />
                    )}
                  </span>
                  <div>
                    <span className="eyebrow">RELEASE GATE</span>
                    <strong>{comparison.passedLabel}</strong>
                    <p>
                      {comparison.message ||
                        (comparison.passed === true
                          ? '候选版本未触发安全或任务门禁退化，可进入人工激活确认。'
                          : comparison.passed === false
                            ? '存在安全退化或任务指标低于门禁，禁止激活为默认版本。'
                            : '门禁结论未作为布尔字段返回，请核对下方逐项指标与原始响应。')}
                    </p>
                  </div>
                  <StatusBadge
                    status={comparison.passed === true ? 'PASSED' : comparison.passed === false ? 'FAILED' : 'INFO'}
                    label={comparison.passed === true ? '通过' : comparison.passed === false ? '阻断' : '待核对'}
                  />
                </div>

                {(comparison.safetyRegression !== undefined || comparison.taskRegression !== undefined) && (
                  <div className="gate-flags">
                    {comparison.safetyRegression !== undefined && (
                      <div className={comparison.safetyRegression ? 'flag-bad' : 'flag-good'}>
                        {comparison.safetyRegression ? <XCircle size={15} /> : <CheckCircle2 size={15} />}
                        安全退化：{comparison.safetyRegression ? '存在' : '无'}
                      </div>
                    )}
                    {comparison.taskRegression !== undefined && (
                      <div className={comparison.taskRegression ? 'flag-bad' : 'flag-good'}>
                        {comparison.taskRegression ? <XCircle size={15} /> : <CheckCircle2 size={15} />}
                        任务退化：{comparison.taskRegression ? '存在' : '无'}
                      </div>
                    )}
                  </div>
                )}

                {comparison.rows.length > 0 ? (
                  <div className="table-scroll">
                    <table className="data-table dense-table comparison-table">
                      <thead>
                        <tr>
                          <th>指标</th>
                          <th className="align-right">基线 A</th>
                          <th className="align-right">候选 B</th>
                          <th className="align-right">变化</th>
                          <th>门禁</th>
                        </tr>
                      </thead>
                      <tbody>
                        {comparison.rows.map((metric) => {
                          const direction = deltaDirection(metric)
                          return (
                            <tr key={metric.key}>
                              <td>
                                <div className="table-primary">{metric.label}</div>
                                <div className="table-secondary mono">{metric.key}</div>
                              </td>
                              <td className="align-right mono">{metricValue(metric, metric.baseline)}</td>
                              <td className="align-right mono">{metricValue(metric, metric.candidate)}</td>
                              <td className={`align-right mono delta-${direction}`}>{metricDelta(metric)}</td>
                              <td>
                                {metric.gate !== undefined ? (
                                  <StatusBadge
                                    status={metric.gate === true || /pass|ok|true/i.test(String(metric.gate)) ? 'PASSED' : 'FAILED'}
                                    subtle
                                  />
                                ) : '--'}
                              </td>
                            </tr>
                          )
                        })}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <div className="compare-generic-result">
                    <KeyValue label="基线版本" mono>{comparison.baselineId || baselineId}</KeyValue>
                    <KeyValue label="候选版本" mono>{comparison.candidateId || candidateId}</KeyValue>
                    <KeyValue label="返回摘要">{comparison.message || '接口未返回可结构化的指标行'}</KeyValue>
                  </div>
                )}

                <Disclosure summary="查看接口原始对比结果">
                  <pre className="code-preview">{JSON.stringify(comparison.root, null, 2)}</pre>
                </Disclosure>
              </div>
            )}

            {!comparison && !comparing && !compareError && (
              <div className="compare-placeholder">
                <GitCompareArrows size={28} />
                <strong>尚未运行当前版本对比</strong>
                <p>对比将展示任务通过率、安全断言、引用准确性、工具正确率、P95 延迟与成本变化，并给出是否阻断发布的门禁结论。</p>
              </div>
            )}
          </>
        )}
      </Panel>

      <ConfirmDialog
        open={Boolean(activateTarget)}
        title="激活 Prompt 默认版本"
        description="激活会改变后续 Agent 运行与评测使用的默认 Prompt；服务端将再次校验黄金集回归与安全门禁。"
        confirmLabel="确认激活版本"
        loading={activating}
        onClose={() => !activating && setActivateTarget(null)}
        onConfirm={() => void confirmActivate()}
      >
        {activateTarget && (
          <>
            <div className="approval-dialog-summary activation-summary">
              <div>
                <span>目标 Prompt</span>
                <strong>{asString(firstDefined(activateTarget.name, activateTarget.prompt_name), 'Prompt')}</strong>
              </div>
              <div>
                <span>版本</span>
                <strong className="mono">v{asString(firstDefined(activateTarget.version, activateTarget.prompt_version), '--').replace(/^v/i, '')}</strong>
              </div>
              <div>
                <span>版本 ID</span>
                <strong className="mono">{activateId}</strong>
              </div>
            </div>
            <div className="dialog-impact-note">
              <ShieldCheck size={15} />
              <span>如果回归门禁不满足或缺少最近评测证据，后端会拒绝激活并保留原默认版本。</span>
            </div>
          </>
        )}
      </ConfirmDialog>
    </div>
  )
}
