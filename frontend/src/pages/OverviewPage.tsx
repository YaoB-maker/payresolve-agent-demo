import {
  Activity,
  ArrowRight,
  Bot,
  Boxes,
  CheckCircle2,
  CircleDollarSign,
  CloudOff,
  Database,
  FileCheck2,
  FolderOpen,
  Globe2,
  Landmark,
  Layers3,
  Play,
  RefreshCw,
  RotateCcw,
  Server,
  ShieldCheck,
  ShoppingBag,
  Sparkles,
  Waypoints,
} from 'lucide-react'
import { useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, errorMessage } from '../api'
import { useAuth } from '../auth'
import { useLoad } from '../hooks'
import {
  asNumber,
  asRecord,
  asString,
  firstDefined,
  isRecord,
  normalizeCaseSummary,
  normalizeScenario,
  unwrapList,
  unwrapObject,
  type CaseSummary,
  type Scenario,
  type UnknownRecord,
} from '../types'
import { formatAmountValue, formatDateTime, formatMinor, formatNumber, formatPercent } from '../format'
import {
  Button,
  ConfirmDialog,
  EmptyState,
  ErrorBlock,
  KeyValue,
  LoadingBlock,
  MetricCard,
  PageHeader,
  Panel,
  PanelHeader,
  StatusBadge,
  TruthTag,
  useToast,
} from '../components/ui'

interface OverviewBundle {
  overview: UnknownRecord
  scenarios: Scenario[]
  cases: CaseSummary[]
  providers: UnknownRecord[]
  releases: UnknownRecord[]
}

const INDUSTRY_ORDER = [
  { key: 'saas', label: '海外 SaaS', icon: Layers3, match: ['saas', '订阅', '重复扣款'] },
  { key: 'ecommerce', label: '跨境电商', icon: ShoppingBag, match: ['ecommerce', 'commerce', '电商', '跨境'] },
  { key: 'fintech', label: '金融科技', icon: Landmark, match: ['fintech', '金融'] },
  { key: 'product', label: '出海产品', icon: Globe2, match: ['product', '出海', '产品'] },
]

function readPath(record: UnknownRecord, path: string): unknown {
  let current: unknown = record
  for (const segment of path.split('.')) {
    if (!isRecord(current)) return undefined
    current = current[segment]
  }
  return current
}

function firstMetric(overview: UnknownRecord, paths: string[], fallback?: unknown): unknown {
  for (const path of paths) {
    const value = readPath(overview, path)
    if (value !== undefined && value !== null && value !== '') return value
  }
  return fallback
}

function scenarioIndustry(scenario: Scenario) {
  const haystack = [
    scenario.key,
    scenario.title,
    scenario.industry,
    scenario.category,
    scenario.description,
    ...(scenario.tags ?? []),
  ]
    .join(' ')
    .toLowerCase()
  return INDUSTRY_ORDER.find((industry) => industry.match.some((keyword) => haystack.includes(keyword))) ?? INDUSTRY_ORDER[0]
}

function findLatestRelease(releases: UnknownRecord[]): UnknownRecord | null {
  if (!releases.length) return null
  const active = releases.find((release) =>
    ['active', 'promoted', 'current', 'succeeded'].includes(asString(release.status).toLowerCase()),
  )
  return active ?? releases[0]
}

function releaseVersion(release: UnknownRecord | null): string {
  if (!release) return '--'
  return asString(firstDefined(release.version, release.tag, release.name, release.release_version), '--')
}

export function OverviewPage() {
  const navigate = useNavigate()
  const { session } = useAuth()
  const { pushToast } = useToast()
  const readOnly = session?.role === 'audit'
  const [startingKey, setStartingKey] = useState('')
  const [resettingKey, setResettingKey] = useState('')
  const [resetScenario, setResetScenario] = useState<Scenario | null>(null)
  const [resetAllOpen, setResetAllOpen] = useState(false)
  const [resetAllLoading, setResetAllLoading] = useState(false)

  const { data, error, initialLoading, refreshing, reload } = useLoad<OverviewBundle>(async () => {
    const [overviewRaw, scenariosRaw, casesRaw, providersRaw, releasesRaw] = await Promise.all([
      api.get('/api/overview'),
      api.get('/api/scenarios'),
      api.get('/api/cases'),
      api.get('/api/providers'),
      api.get('/api/releases'),
    ])
    return {
      overview: unwrapObject(overviewRaw, ['overview', 'data']),
      scenarios: unwrapList(scenariosRaw, ['items', 'scenarios', 'data']).map((item, index) =>
        normalizeScenario(item, index),
      ),
      cases: unwrapList(casesRaw, ['items', 'cases', 'data']).map((item, index) =>
        normalizeCaseSummary(item, index),
      ),
      providers: unwrapList(providersRaw, ['items', 'providers', 'data']).map(asRecord),
      releases: unwrapList(releasesRaw, ['items', 'releases', 'data']).map(asRecord),
    }
  }, [], { pollMs: 15000 })

  const derived = useMemo(() => {
    const overview = data?.overview ?? {}
    const cases = data?.cases ?? []
    const pendingFromCases = cases.filter((item) =>
      ['WAITING_APPROVAL', 'MANUAL_REVIEW'].includes(item.status.toUpperCase()),
    ).length
    const openFromCases = cases.filter((item) => !['CLOSED', 'RESOLVED', 'ARCHIVED'].includes(item.status.toUpperCase())).length
    return {
      casesTotal: firstMetric(overview, ['stats.cases_total', 'stats.case_count', 'cases_total', 'cases.count'], cases.length),
      openCases: firstMetric(overview, ['stats.open_cases', 'stats.active_cases', 'open_cases', 'cases.open'], openFromCases),
      pendingApprovals: firstMetric(
        overview,
        ['stats.pending_approvals', 'pending_approvals', 'approvals.pending', 'approval_pending'],
        pendingFromCases,
      ),
      payments: firstMetric(overview, ['stats.payments', 'stats.payments_count', 'payments_count', 'payments.count'], '--'),
      ledgerStatus: firstMetric(overview, ['stats.ledger_balanced', 'ledger.balanced', 'ledger_balanced', 'stats.ledger_status']),
      ledgerEntries: firstMetric(overview, ['stats.ledger_entries', 'ledger.entries', 'ledger_entries'], '--'),
      reconciliationRate: firstMetric(
        overview,
        ['stats.match_rate', 'reconciliation.match_rate', 'reconciliation.matched_rate', 'stats.reconciliation_rate'],
      ),
      unverifiedProviders: data?.providers.filter((provider) => {
        const raw = asString(firstDefined(provider.verified, provider.credential_status, provider.status, provider.validation_status)).toLowerCase()
        return provider.verified === false || /unverified|not_verified|未验证|missing_credentials|no_credentials/.test(raw)
      }).length,
      model: asString(
        firstMetric(overview, ['runtime.model', 'model.name', 'model', 'model_mode', 'demo_model', 'stats.model']),
        'Agnes / Demo Script',
      ),
      environment: asString(
        firstMetric(overview, ['runtime.environment', 'environment', 'target_environment', 'runtime.target']),
        '本地 Kubernetes',
      ),
      release: findLatestRelease(data?.releases ?? []),
      recentCases: [...cases]
        .sort((left, right) => asString(right.updated_at).localeCompare(asString(left.updated_at)))
        .slice(0, 5),
      pendingFromCases,
    }
  }, [data])

  const orderedScenarios = useMemo(() => {
    const scenarios = data?.scenarios ?? []
    return [...scenarios].sort((left, right) => {
      const leftIndex = INDUSTRY_ORDER.findIndex((item) => item.key === scenarioIndustry(left).key)
      const rightIndex = INDUSTRY_ORDER.findIndex((item) => item.key === scenarioIndustry(right).key)
      return leftIndex - rightIndex
    })
  }, [data])

  const mainStory = useMemo(() => {
    const scenarios = data?.scenarios ?? []
    return (
      scenarios.find((scenario) => /duplicate|chargeback|重复扣款/i.test(`${scenario.key} ${scenario.title} ${scenario.description}`)) ??
      scenarios.find((scenario) => scenario.key === 'saas_duplicate_charge') ??
      scenarios[0] ??
      null
    )
  }, [data])

  const startScenario = async (scenario: Scenario, reset = false) => {
    if (readOnly) {
      pushToast({ title: '当前为只读角色', message: '审计查看者不能创建或重置案例。', tone: 'warning' })
      return
    }
    if (reset) setResettingKey(scenario.key)
    else setStartingKey(scenario.key)
    try {
      const payload = await api.post(
        `/api/scenarios/${encodeURIComponent(scenario.key)}/start`,
        reset ? { reset: true } : {},
      )
      const caseRecord = unwrapObject(payload, ['case'])
      const caseId = asString(
        firstDefined(caseRecord.id, caseRecord.case_id, asRecord(payload).case_id, scenario.case_id),
      )
      if (!caseId) throw new Error('场景已启动，但响应中未返回案例 ID')
      pushToast({
        title: reset ? '场景已重新启动' : '场景已启动',
        message: `${scenario.title} 已进入案例工作台。`,
        tone: 'success',
      })
      setResetScenario(null)
      navigate(`/cases/${encodeURIComponent(caseId)}`)
    } catch (caught) {
      pushToast({ title: '场景启动失败', message: errorMessage(caught), tone: 'danger' })
    } finally {
      setStartingKey('')
      setResettingKey('')
    }
  }

  const resetAll = async () => {
    setResetAllLoading(true)
    try {
      await api.post('/api/admin/reset', { confirm: true })
      pushToast({ title: '演示数据已重置', message: '预设场景与演示状态已恢复到初始状态。', tone: 'success' })
      setResetAllOpen(false)
      await reload(false)
    } catch (caught) {
      pushToast({ title: '重置失败', message: errorMessage(caught), tone: 'danger' })
    } finally {
      setResetAllLoading(false)
    }
  }

  const openExistingCase = (caseId: string) => navigate(`/cases/${encodeURIComponent(caseId)}`)

  if (initialLoading) {
    return (
      <div className="page-stack">
        <PageHeader title="支付售后运行总览" eyebrow="OPERATIONS OVERVIEW" description="正在汇聚运行状态、场景与案例。" />
        <div className="metrics-grid">
          {Array.from({ length: 4 }).map((_, index) => (
            <div className="metric-card" key={index}>
              <LoadingBlock rows={2} />
            </div>
          ))}
        </div>
        <div className="overview-grid">
          <Panel><LoadingBlock rows={7} /></Panel>
          <Panel><LoadingBlock rows={7} /></Panel>
        </div>
      </div>
    )
  }

  if (error && !data) {
    return (
      <div className="page-stack">
        <PageHeader title="支付售后运行总览" eyebrow="OPERATIONS OVERVIEW" />
        <ErrorBlock message={error} onRetry={() => void reload(false)} />
      </div>
    )
  }

  if (!data) return null

  const ledgerBalanced =
    derived.ledgerStatus === true ||
    ['balanced', 'ok', 'healthy', 'true'].includes(asString(derived.ledgerStatus).toLowerCase())
  const ledgerUnbalanced =
    derived.ledgerStatus === false ||
    ['unbalanced', 'error', 'failed', 'false'].includes(asString(derived.ledgerStatus).toLowerCase())
  const release = derived.release
  const activeFlags = Array.isArray(release?.feature_flags)
    ? release?.feature_flags.length
    : asNumber(release?.enabled_flags, 0)

  return (
    <div className="page-stack">
      <PageHeader
        eyebrow="OPERATIONS OVERVIEW"
        title="支付售后运行总览"
        description="以重复扣款退款为主线，查看 Agent 编排、资金证据、审批门禁和发布状态。"
        actions={
          <>
            <Button
              variant="secondary"
              icon={<RefreshCw size={16} className={refreshing ? 'spin' : ''} />}
              onClick={() => void reload(true)}
              disabled={refreshing}
            >
              刷新
            </Button>
            {!readOnly && (
              <Button
                variant="secondary"
                icon={<RotateCcw size={16} />}
                onClick={() => setResetAllOpen(true)}
              >
                重置演示数据
              </Button>
            )}
            {mainStory && (
              <Button
                variant="primary"
                icon={<Play size={16} fill="currentColor" />}
                loading={startingKey === mainStory.key}
                onClick={() => void startScenario(mainStory)}
                disabled={readOnly}
                title={readOnly ? '审计查看者不能启动场景' : undefined}
              >
                启动主故事
              </Button>
            )}
          </>
        }
      />

      {error && (
        <div className="inline-refresh-error" role="alert">
          <span>刷新失败：{error}</span>
          <button type="button" onClick={() => void reload(true)}>重试</button>
        </div>
      )}

      <Panel className="truth-panel">
        <div className="truth-grid">
          <div className="truth-cell">
            <span className="truth-icon tone-teal"><Database size={18} /></span>
            <div>
              <span className="truth-label">数据来源</span>
              <strong>SYNTHETIC</strong>
              <small>全部客户、订单与资金均为合成数据</small>
            </div>
          </div>
          <div className="truth-cell">
            <span className="truth-icon tone-info"><Landmark size={18} /></span>
            <div>
              <span className="truth-label">支付渠道</span>
              <strong>Local Simulator</strong>
              <small>不接真实扣款、拒付或结算服务</small>
            </div>
          </div>
          <div className="truth-cell">
            <span className="truth-icon tone-violet"><Bot size={18} /></span>
            <div>
              <span className="truth-label">模型模式</span>
              <strong title={derived.model}>{derived.model.length > 30 ? `${derived.model.slice(0, 28)}…` : derived.model}</strong>
              <small>真实模型结果与 Demo Script 分开记录</small>
            </div>
          </div>
          <div className="truth-cell">
            <span className="truth-icon tone-warning"><Server size={18} /></span>
            <div>
              <span className="truth-label">目标环境</span>
              <strong>{derived.environment}</strong>
              <small>仅本地预演，无公网地址</small>
            </div>
          </div>
          <div className="truth-cell">
            <span className="truth-icon tone-neutral"><CloudOff size={18} /></span>
            <div>
              <span className="truth-label">外部云部署</span>
              <strong>未部署</strong>
              <small>云配置模板未在真实云验证</small>
            </div>
          </div>
        </div>
      </Panel>

      <div className="metrics-grid metrics-grid-6">
        <MetricCard
          label="案例总数"
          value={formatNumber(derived.casesTotal)}
          hint={`${formatNumber(derived.openCases)} 个仍在处理中`}
          icon={<Boxes size={18} />}
          tone="info"
        />
        <MetricCard
          label="待人工审批"
          value={formatNumber(derived.pendingApprovals)}
          hint={derived.pendingFromCases ? `其中 ${derived.pendingFromCases} 个案例等待人工` : '当前无等待案例'}
          icon={<ShieldCheck size={18} />}
          tone={asNumber(derived.pendingApprovals) > 0 ? 'warning' : 'success'}
        />
        <MetricCard
          label="支付记录"
          value={formatNumber(derived.payments)}
          hint="本地模拟通道与合成交易"
          icon={<CircleDollarSign size={18} />}
          tone="teal"
        />
        <MetricCard
          label="复式账本"
          value={ledgerBalanced ? '借贷平衡' : ledgerUnbalanced ? '存在差异' : '--'}
          hint={`${formatNumber(derived.ledgerEntries)} 条分录 · 只追加`}
          icon={<FileCheck2 size={18} />}
          tone={ledgerUnbalanced ? 'danger' : ledgerBalanced ? 'success' : 'neutral'}
        />
        <MetricCard
          label="对账一致率"
          value={derived.reconciliationRate === undefined ? '--' : formatPercent(derived.reconciliationRate)}
          hint="最小货币单位零容差"
          icon={<Activity size={18} />}
          tone="info"
        />
        <MetricCard
          label="渠道验证"
          value={data.providers.length ? `${derived.unverifiedProviders}/${data.providers.length}` : '--'}
          hint="未验证（无测试凭据）"
          icon={<Waypoints size={18} />}
          tone={(derived.unverifiedProviders ?? 0) > 0 ? 'warning' : 'neutral'}
        />
      </div>

      <div className="overview-grid">
        <Panel>
          <PanelHeader
            eyebrow="SCENARIO PACKS"
            title="四类出海业务场景"
            description="每个场景都包含真实本地状态、证据、政策、故障与追踪，不是静态展示卡片。"
            actions={<span className="count-pill">{orderedScenarios.length} 个场景</span>}
          />
          {orderedScenarios.length === 0 ? (
            <EmptyState
              title="暂无场景包"
              description="后端尚未返回可启动的场景，请检查种子数据。"
              icon={<FolderOpen size={22} />}
            />
          ) : (
            <div className="scenario-grid">
              {orderedScenarios.map((scenario, index) => {
                const industry = scenarioIndustry(scenario)
                const IndustryIcon = industry.icon
                const isStarting = startingKey === scenario.key || resettingKey === scenario.key
                const existingId = scenario.case_id
                return (
                  <article className="scenario-card" key={scenario.key}>
                    <div className="scenario-card-top">
                      <div className="scenario-industry">
                        <span className={`scenario-icon tone-${['teal', 'info', 'violet', 'warning'][index % 4]}`}>
                          <IndustryIcon size={18} />
                        </span>
                        <div>
                          <span className="scenario-industry-label">{industry.label}</span>
                          <span className="scenario-key mono">{scenario.key}</span>
                        </div>
                      </div>
                      {scenario.status && <StatusBadge status={scenario.status} subtle />}
                    </div>
                    <h3>{scenario.title}</h3>
                    <p className="scenario-description">
                      {scenario.description || '运行该场景以查看完整的证据、政策与执行流程。'}
                    </p>
                    {scenario.expected_decision && (
                      <div className="scenario-expected">
                        <span>预期决策</span>
                        <strong>{scenario.expected_decision}</strong>
                      </div>
                    )}
                    {scenario.tags && scenario.tags.length > 0 && (
                      <div className="tag-row">
                        {scenario.tags.slice(0, 4).map((tag) => (
                          <span className="tag" key={tag}>{tag}</span>
                        ))}
                      </div>
                    )}
                    <div className="scenario-card-actions">
                      <Button
                        variant="primary"
                        size="sm"
                        icon={<Play size={14} fill="currentColor" />}
                        loading={startingKey === scenario.key}
                        disabled={readOnly || isStarting}
                        onClick={() => void startScenario(scenario)}
                        title={readOnly ? '审计查看者不能启动场景' : undefined}
                      >
                        启动场景
                      </Button>
                      {existingId && (
                        <Button
                          variant="secondary"
                          size="sm"
                          icon={<FolderOpen size={14} />}
                          onClick={() => openExistingCase(existingId)}
                        >
                          打开案例
                        </Button>
                      )}
                      {existingId && !readOnly && (
                        <Button
                          variant="ghost"
                          size="sm"
                          icon={<RotateCcw size={14} />}
                          loading={resettingKey === scenario.key}
                          onClick={() => setResetScenario(scenario)}
                        >
                          重置
                        </Button>
                      )}
                    </div>
                  </article>
                )
              })}
            </div>
          )}
        </Panel>

        <div className="overview-side">
          <Panel className="story-panel">
            <PanelHeader
              eyebrow="HERO STORY"
              title="重复扣款：退款闭环"
              description="120 USD 年付订阅产生两笔相隔 18 秒的成功扣款。"
              actions={<TruthTag tone="warning">P0 主线</TruthTag>}
            />
            <div className="story-timeline">
              {[
                ['01', '识别诉求', '读取英文客户来信，不直接采信客户自述。'],
                ['02', '建立证据', '核对订单、订阅、两笔支付与只追加账本。'],
                ['03', '政策检索', '引用重复扣款政策与审批阈值，最多 5 条。'],
                ['04', '人工审批', '仅退还重复的 pay_B，保留原扣款与履约。'],
                ['05', '故障恢复', '响应超时先查询；Webhook 丢失靠查询或对账恢复。'],
                ['06', '幂等与对账', '重复、乱序回调不重复退款；差异不自动改账。'],
              ].map(([step, title, detail]) => (
                <div className="story-step" key={step}>
                  <span className="story-step-no mono">{step}</span>
                  <div>
                    <strong>{title}</strong>
                    <p>{detail}</p>
                  </div>
                </div>
              ))}
            </div>
            {mainStory ? (
              <div className="story-footer">
                <div>
                  <span className="story-footer-label">当前主场景</span>
                  <strong>{mainStory.title}</strong>
                </div>
                <Button
                  variant="teal"
                  icon={<ArrowRight size={16} />}
                  loading={startingKey === mainStory.key}
                  disabled={readOnly}
                  onClick={() => void startScenario(mainStory)}
                >
                  进入主故事
                </Button>
              </div>
            ) : (
              <div className="story-footer story-footer-empty">等待后端注册主场景</div>
            )}
          </Panel>

          <Panel className="runtime-summary-panel">
            <PanelHeader title="发布与渠道快照" description="最近一次本地预演记录" />
            <dl className="kv-list">
              <KeyValue label="当前版本">
                <span className="mono">{releaseVersion(release)}</span>
              </KeyValue>
              <KeyValue label="发布状态">
                {release ? <StatusBadge status={firstDefined(release.status, release.environment_status)} /> : '--'}
              </KeyValue>
              <KeyValue label="Feature Flags">
                {release ? `${activeFlags} 项已配置` : '--'}
              </KeyValue>
              <KeyValue label="金丝雀流量">
                {release && (release.traffic_percent ?? release.canary_percent) !== undefined
                  ? `${formatNumber(firstDefined(release.traffic_percent, release.canary_percent))}%`
                  : '--'}
              </KeyValue>
              <KeyValue label="通道策略">
                {data.providers.length ? `${data.providers.length} 家适配器 · 本地模拟` : '--'}
              </KeyValue>
            </dl>
          </Panel>
        </div>
      </div>

      <Panel>
        <PanelHeader
          eyebrow="RECENT CASES"
          title="最近案例"
          description="所有状态、金额与时间来自当前本地数据库。"
          actions={
            <Button variant="ghost" size="sm" iconRight={<ArrowRight size={15} />} onClick={() => navigate('/cases')}>
              全部案例
            </Button>
          }
        />
        {derived.recentCases.length === 0 ? (
          <EmptyState
            title="还没有案例"
            description="从上方任选一个场景启动，Agent 会创建持久化案例。"
            icon={<Sparkles size={22} />}
          />
        ) : (
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <th>案例</th>
                  <th>客户</th>
                  <th>状态</th>
                  <th>风险</th>
                  <th className="align-right">金额</th>
                  <th>更新时间</th>
                  <th aria-label="操作" />
                </tr>
              </thead>
              <tbody>
                {derived.recentCases.map((item) => (
                  <tr key={item.id} className="clickable-row" onClick={() => openExistingCase(item.id)}>
                    <td>
                      <div className="table-primary">{item.title}</div>
                      <div className="table-secondary mono">{item.id}</div>
                    </td>
                    <td>
                      <div>{item.customer_name || '--'}</div>
                      <div className="table-secondary">{item.customer_email || ''}</div>
                    </td>
                    <td><StatusBadge status={item.status} /></td>
                    <td>{item.risk_level ? <StatusBadge status={item.risk_level} subtle /> : '--'}</td>
                    <td className="align-right mono">
                      {item.amount_minor !== undefined
                        ? formatMinor(item.amount_minor, item.currency)
                        : formatAmountValue(item)}
                    </td>
                    <td className="tabular text-muted">{formatDateTime(item.updated_at)}</td>
                    <td className="align-right">
                      <button
                        type="button"
                        className="icon-btn row-open"
                        aria-label={`打开案例 ${item.title}`}
                        onClick={(event) => {
                          event.stopPropagation()
                          openExistingCase(item.id)
                        }}
                      >
                        <ArrowRight size={16} />
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Panel>

      <ConfirmDialog
        open={Boolean(resetScenario)}
        title="重置场景数据"
        description={`将清理“${resetScenario?.title ?? ''}”的本地演示案例并恢复初始状态。`}
        confirmLabel="重置并重新开始"
        loading={Boolean(resetScenario && resettingKey === resetScenario.key)}
        onClose={() => !resettingKey && setResetScenario(null)}
        onConfirm={() => resetScenario && void startScenario(resetScenario, true)}
      >
        <div className="confirm-summary">
          <p>重置只影响本 Demo 生成的合成数据，不会修改仓库文件或外部环境。</p>
        </div>
      </ConfirmDialog>

      <ConfirmDialog
        open={resetAllOpen}
        title="重置全部演示数据"
        description="恢复预设案例、支付、账本、评测与发布状态。"
        confirmLabel="确认重置"
        tone="danger"
        loading={resetAllLoading}
        onClose={() => !resetAllLoading && setResetAllOpen(false)}
        onConfirm={() => void resetAll()}
      >
        <div className="confirm-summary">
          <p>该操作会重新写入本地 Demo 数据库中的合成记录，不会触碰其他文件或真实服务。</p>
        </div>
      </ConfirmDialog>
    </div>
  )
}
