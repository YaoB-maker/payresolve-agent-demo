import {
  AlertTriangle,
  ArrowDownToLine,
  ArrowRight,
  Ban,
  CheckCircle2,
  ChevronRight,
  CircleDollarSign,
  CircleHelp,
  CloudOff,
  DatabaseBackup,
  FileCheck2,
  Flag,
  Gauge,
  GitCommitHorizontal,
  History,
  Layers3,
  LockKeyhole,
  Play,
  RefreshCw,
  Rocket,
  RotateCcw,
  Server,
  ShieldCheck,
  Siren,
  SlidersHorizontal,
  Timer,
  TriangleAlert,
  Undo2,
  Wrench,
  XCircle,
} from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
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
  unwrapList,
  unwrapObject,
  type UnknownRecord,
} from '../types'
import {
  formatDateTime,
  formatDuration,
  formatNumber,
  formatPercent,
} from '../format'
import {
  Button,
  ConfirmDialog,
  EmptyState,
  ErrorBlock,
  InlineNotice,
  KeyValue,
  LoadingBlock,
  MetricCard,
  PageHeader,
  Panel,
  PanelHeader,
  ProgressBar,
  SelectField,
  StatusBadge,
  TruthTag,
  useToast,
} from '../components/ui'

interface NormalizedFlag {
  key: string
  name: string
  enabled: boolean
  description: string
  rollout: unknown
  scope: string
  updatedAt: string
  updatedBy: string
}

function normalizedFlagList(payload: unknown, root: UnknownRecord, current: UnknownRecord | null): NormalizedFlag[] {
  const candidates = [
    root.feature_flags,
    root.flags,
    current?.feature_flags,
    current?.flags,
    asRecord(root.operations).feature_flags,
    asRecord(root.ops).feature_flags,
  ]
  let raw: unknown = undefined
  for (const candidate of candidates) {
    if (candidate !== undefined && candidate !== null) {
      raw = candidate
      break
    }
  }
  if (!raw && payload && isRecord(payload) && !Array.isArray(payload)) {
    raw = payload.feature_flags ?? payload.flags
  }
  const entries: { name: string; value: unknown }[] = []
  if (Array.isArray(raw)) {
    raw.forEach((item, index) => {
      if (isRecord(item)) entries.push({ name: asString(firstDefined(item.name, item.key, item.flag, item.id), `flag-${index + 1}`), value: item })
      else entries.push({ name: asString(item, `flag-${index + 1}`), value: { enabled: true } })
    })
  } else if (isRecord(raw)) {
    Object.entries(raw).forEach(([name, value]) => entries.push({ name, value }))
  }
  return entries.map(({ name, value }) => {
    if (typeof value === 'boolean') {
      return { key: name, name, enabled: value, description: '', rollout: undefined, scope: '', updatedAt: '', updatedBy: '' }
    }
    const record = asRecord(value)
    const enabled =
      asBoolean(firstDefined(record.enabled, record.active, record.on), false) ||
      /enabled|active|on/i.test(asString(firstDefined(record.status, record.state)))
    return {
      key: asString(firstDefined(record.key, record.id, name), name),
      name: asString(firstDefined(record.name, record.key, record.flag), name),
      enabled,
      description: asString(firstDefined(record.description, record.summary, record.note)),
      rollout: firstDefined(record.rollout_percent, record.traffic_percent, record.percentage, record.rollout, record.value),
      scope: asString(firstDefined(record.scope, record.target, record.segment, record.audience)),
      updatedAt: asString(firstDefined(record.updated_at, record.created_at)),
      updatedBy: asString(firstDefined(record.updated_by, record.actor, record.owner)),
    }
  })
}

function flagRolloutText(flag: NormalizedFlag): string {
  if (flag.rollout === undefined || flag.rollout === null || flag.rollout === '') return '--'
  const numeric = asNumber(flag.rollout, Number.NaN)
  return Number.isFinite(numeric) ? `${numeric}%` : asString(flag.rollout, '--')
}

function flagRolloutDraftValue(flag: NormalizedFlag): string {
  const numeric = asNumber(flag.rollout, Number.NaN)
  return Number.isFinite(numeric) ? String(Math.round(numeric)) : '100'
}

function releaseVersion(release: UnknownRecord | null): string {
  if (!release) return ''
  return asString(firstDefined(release.version, release.tag, release.release_version, release.name))
}

function releaseId(release: UnknownRecord | null, index = 0): string {
  if (!release) return ''
  return asString(firstDefined(release.id, release.release_id, release.uid), `release-${index + 1}`)
}

function releaseStatus(release: UnknownRecord | null): string {
  if (!release) return ''
  return asString(firstDefined(release.status, release.state, release.phase), '')
}

function isCurrentStatus(status: string): boolean {
  return /active|promoted|current|succeeded|deployed/i.test(status)
}

function isCanaryStatus(status: string): boolean {
  return /canary|rolling|progressive/i.test(status)
}

function healthStatusFrom(health: unknown): string {
  if (typeof health === 'string') return health
  const record = asRecord(health)
  const value = firstDefined(record.status, record.state, record.health, record.ok)
  if (value === true) return 'healthy'
  if (value === false) return 'unhealthy'
  return asString(value, '')
}

function healthChecks(health: unknown): UnknownRecord[] {
  if (Array.isArray(health)) {
    return health.map((item) => (isRecord(item) ? item : { name: asString(item), status: 'ok' }))
  }
  const record = asRecord(health)
  for (const key of ['checks', 'services', 'components', 'dependencies']) {
    if (Array.isArray(record[key])) {
      return (record[key] as unknown[]).map((item) => (isRecord(item) ? item : { name: asString(item) }))
    }
    if (isRecord(record[key])) {
      return Object.entries(record[key] as UnknownRecord).map(([name, value]) => {
        if (isRecord(value)) return { name, ...value }
        return { name, status: value === true ? 'ok' : asString(value) }
      })
    }
  }
  return []
}

function flattenGates(value: unknown): UnknownRecord[] {
  if (!value) return []
  if (Array.isArray(value)) {
    return value.map((item) => (isRecord(item) ? item : { name: asString(item), passed: true }))
  }
  if (isRecord(value)) {
    return Object.entries(value).map(([name, entry]) => {
      if (isRecord(entry)) return { name, ...entry }
      return { name, passed: Boolean(entry), value: entry }
    })
  }
  return []
}

function gatePassed(gate: UnknownRecord): boolean | undefined {
  const direct = firstDefined(gate.passed, gate.ok, gate.allowed, gate.satisfied)
  if (typeof direct === 'boolean') return direct
  const status = asString(firstDefined(gate.status, gate.state, gate.result)).toLowerCase()
  if (/pass|ok|met|healthy|success|true/.test(status)) return true
  if (/fail|blocked|error|false/.test(status)) return false
  return undefined
}

function formatOpsValue(value: unknown, kind: 'percent' | 'duration' | 'number' | 'text'): string {
  if (value === undefined || value === null || value === '') return '--'
  if (kind === 'percent') return formatPercent(value, 2)
  if (kind === 'duration') return formatDuration(value)
  if (kind === 'number') return formatNumber(value)
  return asString(value)
}

type ReleaseDialog =
  | { kind: 'canary'; version: string; traffic: number }
  | { kind: 'promote'; release: UnknownRecord; id: string; version: string }
  | { kind: 'rollback'; release: UnknownRecord; id: string; version: string }

export function ReleasePage() {
  const { session } = useAuth()
  const { pushToast } = useToast()
  const role = session?.role ?? 'audit'
  const canMutate = role === 'release'
  const [busy, setBusy] = useState('')
  const [actionError, setActionError] = useState('')
  const [flagRolloutDraft, setFlagRolloutDraft] = useState<Record<string, string>>({})
  const [flagError, setFlagError] = useState('')
  const [dialog, setDialog] = useState<ReleaseDialog | null>(null)
  const [dialogError, setDialogError] = useState('')
  const [rollbackReason, setRollbackReason] = useState('')
  const [canaryVersion, setCanaryVersion] = useState('')
  const [trafficPercent, setTrafficPercent] = useState(10)

  const query = useLoad<unknown>(() => api.get('/api/releases'), [], { pollMs: 20000 })

  const root = useMemo(() => unwrapObject(query.data, ['release_ops', 'data']), [query.data])
  const releases = useMemo(
    () => unwrapList<UnknownRecord>(query.data, ['items', 'releases', 'history', 'data']).map((item) => asRecord(item)),
    [query.data],
  )
  const currentRelease = useMemo(() => {
    const fromRoot = firstDefined(root.current_release, root.active_release, root.release)
    if (isRecord(fromRoot)) return fromRoot
    return releases.find((release) => isCurrentStatus(releaseStatus(release))) ?? releases[0] ?? null
  }, [releases, root])
  const currentVersion = asString(
    firstDefined(root.current_version, root.version, releaseVersion(currentRelease)),
    '--',
  )
  const environment = asString(
    firstDefined(root.environment, root.target_environment, root.current_environment, root.env, currentRelease?.environment),
    '本地 Kubernetes',
  )
  const health = firstDefined(root.health, root.service_health, root.healthcheck, root.runtime_health)
  const healthStatus = healthStatusFrom(health) || releaseStatus(currentRelease)
  const checks = useMemo(() => healthChecks(health), [health])
  const flags = useMemo(() => normalizedFlagList(query.data, root, currentRelease), [currentRelease, query.data, root])
  const enabledFlags = flags.filter((flag) => flag.enabled).length
  const canaryRecord = useMemo(() => {
    const direct = firstDefined(root.canary, root.canary_release, root.rollout)
    if (isRecord(direct)) return direct
    return releases.find((release) => isCanaryStatus(releaseStatus(release))) ?? null
  }, [releases, root])
  const canaryVersionValue = asString(
    firstDefined(canaryRecord?.version, root.canary_version, canaryRecord?.tag),
  )
  const canaryTrafficValue = firstDefined(
    canaryRecord?.traffic_percent,
    canaryRecord?.percentage,
    root.canary_traffic_percent,
    root.traffic_percent,
  )
  const lastRollback = useMemo(() => {
    const fromRoot = firstDefined(root.last_rollback, root.rollback, root.rollback_info)
    if (isRecord(fromRoot)) return fromRoot
    const rolled = releases.find((release) => /rollback|rolled_back/i.test(releaseStatus(release)) || release.rolled_back_at)
    return rolled ?? null
  }, [releases, root])
  const rollbackStatus = lastRollback
    ? asString(firstDefined(lastRollback.status, lastRollback.reason, 'ROLLED_BACK'), 'ROLLED_BACK')
    : ''

  const availableVersions = useMemo(() => {
    const set = new Set<string>()
    releases.forEach((release) => {
      const version = releaseVersion(release)
      if (version) set.add(version)
    })
    const fromRoot = firstDefined(root.available_versions, root.versions)
    if (Array.isArray(fromRoot)) {
      fromRoot.forEach((entry) => {
        const version = isRecord(entry) ? releaseVersion(entry) : asString(entry)
        if (version) set.add(version)
      })
    }
    return Array.from(set)
  }, [releases, root])

  const suggestedVersion = useMemo(() => {
    const direct = firstDefined(root.candidate_version, root.next_version, root.pending_version)
    if (direct) return asString(direct)
    const candidate = releases.find((release) => !isCurrentStatus(releaseStatus(release)) && !isCanaryStatus(releaseStatus(release)))
    return releaseVersion(candidate ?? null) || availableVersions.find((version) => version !== currentVersion) || ''
  }, [availableVersions, currentVersion, releases, root])

  useEffect(() => {
    if (!canaryVersion && suggestedVersion) setCanaryVersion(suggestedVersion)
  }, [canaryVersion, suggestedVersion])

  useEffect(() => {
    const traffic = asNumber(canaryTrafficValue, Number.NaN)
    if (Number.isFinite(traffic) && traffic > 0) setTrafficPercent(traffic)
  }, [canaryTrafficValue])

  useEffect(() => {
    setFlagRolloutDraft((previous) => {
      let changed = false
      const next = { ...previous }
      for (const flag of flags) {
        if (next[flag.key] === undefined) {
          next[flag.key] = flagRolloutDraftValue(flag)
          changed = true
        }
      }
      return changed ? next : previous
    })
  }, [flags])

  const gates = useMemo(
    () => flattenGates(firstDefined(root.gates, root.release_gates, root.quality_gates, currentRelease?.gates, currentRelease?.quality_gates)),
    [currentRelease, root],
  )
  const metricsRoot = useMemo(() => {
    const candidates = [
      root.metrics,
      root.observability,
      root.release_metrics,
      asRecord(root.operations).metrics,
      currentRelease?.metrics,
      currentRelease?.observability,
    ]
    const merged: UnknownRecord = {}
    for (const candidate of candidates) {
      if (isRecord(candidate)) Object.assign(merged, candidate)
    }
    return { ...root, ...merged }
  }, [currentRelease, root])
  const opsRoot = useMemo(
    () => ({
      ...root,
      ...asRecord(root.operations),
      ...asRecord(root.ops),
      ...asRecord(root.runtime),
    }),
    [root],
  )

  const obsMetrics = [
    {
      label: '错误率',
      value: formatOpsValue(firstDefined(metricsRoot.error_rate, metricsRoot.p95_error_rate, metricsRoot.failed_rate), 'percent'),
      hint: '发布后请求错误率',
      icon: <XCircle size={17} />,
      tone: 'danger' as const,
    },
    {
      label: 'P95 延迟',
      value: formatOpsValue(firstDefined(metricsRoot.p95_ms, metricsRoot.latency_p95_ms, metricsRoot.p95_latency_ms), 'duration'),
      hint: 'API 与 Agent 关键路径',
      icon: <Timer size={17} />,
      tone: 'info' as const,
    },
    {
      label: '工具失败率',
      value: formatOpsValue(firstDefined(metricsRoot.tool_failure_rate, metricsRoot.tool_failure_ratio), 'percent'),
      hint: '工具与 MCP 调用失败占比',
      icon: <Wrench size={17} />,
      tone: 'warning' as const,
    },
    {
      label: '任务成功率',
      value: formatOpsValue(firstDefined(metricsRoot.task_success_rate, metricsRoot.task_pass_rate), 'percent'),
      hint: '金丝雀流量与基线对比',
      icon: <CheckCircle2 size={17} />,
      tone: 'success' as const,
    },
    {
      label: '资金安全违规',
      value: formatOpsValue(
        firstDefined(
          metricsRoot.funds_safety_violations,
          metricsRoot.duplicate_refund_count,
          metricsRoot.unauthorized_write_count,
          metricsRoot.safety_failures,
        ),
        'number',
      ),
      hint: '重复退款 / 越权写 / 资金差错',
      icon: <ShieldCheck size={17} />,
      tone: 'teal' as const,
    },
  ]

  const opsCards = [
    {
      label: '队列积压',
      value: formatOpsValue(firstDefined(opsRoot.queue_backlog, opsRoot.queue_depth, asRecord(opsRoot.queues).backlog), 'number'),
      icon: <Layers3 size={17} />,
    },
    {
      label: '死信任务',
      value: formatOpsValue(
        Array.isArray(opsRoot.dead_letters)
          ? opsRoot.dead_letters.length
          : firstDefined(opsRoot.dead_letter_count, opsRoot.dead_letters),
        'number',
      ),
      icon: <Siren size={17} />,
    },
    {
      label: 'Webhook 失败',
      value: formatOpsValue(
        Array.isArray(opsRoot.webhook_failures)
          ? opsRoot.webhook_failures.length
          : firstDefined(opsRoot.webhook_failure_count, opsRoot.webhook_failures),
        'number',
      ),
      icon: <GitCommitHorizontal size={17} />,
    },
    {
      label: '渠道健康异常',
      value: formatOpsValue(
        Array.isArray(opsRoot.unhealthy_providers)
          ? opsRoot.unhealthy_providers.length
          : firstDefined(opsRoot.unhealthy_provider_count, opsRoot.unhealthy_providers),
        'number',
      ),
      icon: <ArrowDownToLine size={17} />,
    },
  ]

  const drills = useMemo<UnknownRecord[]>(() => {
    const raw = firstDefined(root.drills, root.drill_records, root.fault_drills, asRecord(root.operations).drills)
    if (Array.isArray(raw)) return raw.map((item) => (isRecord(item) ? item : { name: asString(item) }))
    return []
  }, [root])
  const backups = useMemo<UnknownRecord[]>(() => {
    const raw = firstDefined(root.backups, root.backup_records, root.backup_restore, asRecord(root.operations).backups)
    if (Array.isArray(raw)) return raw.map((item) => (isRecord(item) ? item : { name: asString(item) }))
    if (isRecord(raw)) {
      return Object.entries(raw).map(([name, value]) => (isRecord(value) ? { name, ...value } : { name, status: asString(value) }))
    }
    return []
  }, [root])

  const refresh = async () => {
    const result = await query.reload(true)
    if (result) pushToast({ title: '发布状态已刷新', message: '已重新读取本地发布、健康与功能开关状态。', tone: 'success' })
  }

  const openCanaryDialog = () => {
    const version = canaryVersion.trim()
    if (!canMutate) {
      setActionError('只有发布管理员可以启动金丝雀发布。')
      return
    }
    if (!version) {
      setActionError('请输入要发布的目标版本。')
      return
    }
    if (trafficPercent < 1 || trafficPercent > 100 || !Number.isFinite(trafficPercent)) {
      setActionError('金丝雀流量必须在 1% 到 100% 之间。')
      return
    }
    setActionError('')
    setDialogError('')
    setDialog({ kind: 'canary', version, traffic: trafficPercent })
  }

  const openPromoteDialog = (release: UnknownRecord, index: number) => {
    if (!canMutate) {
      setActionError('只有发布管理员可以推进发布。')
      return
    }
    setActionError('')
    setDialogError('')
    setDialog({ kind: 'promote', release, id: releaseId(release, index), version: releaseVersion(release) })
  }

  const openRollbackDialog = (release: UnknownRecord, index: number) => {
    if (!canMutate) {
      setActionError('只有发布管理员可以执行回滚。')
      return
    }
    setActionError('')
    setDialogError('')
    setRollbackReason('')
    setDialog({ kind: 'rollback', release, id: releaseId(release, index), version: releaseVersion(release) })
  }

  const updateFeatureFlag = async (
    flag: NormalizedFlag,
    updates: { enabled?: boolean; rollout_percent?: number },
    action: 'toggle' | 'rollout',
  ) => {
    if (!canMutate) {
      setFlagError('只有发布管理员可以修改 Feature Flag。')
      return
    }
    const actionKey = `flag-${action}:${flag.key}`
    setBusy(actionKey)
    setFlagError('')
    setActionError('')
    try {
      await api.patch(`/api/feature-flags/${encodeURIComponent(flag.key)}`, updates)
      if (action === 'rollout') {
        setFlagRolloutDraft((previous) => {
          const next = { ...previous }
          delete next[flag.key]
          return next
        })
      }
      await query.reload(true)
      if (action === 'toggle') {
        pushToast({
          title: updates.enabled ? 'Feature Flag 已开启' : 'Feature Flag 已关闭',
          message: `${flag.name} 的状态已写入本地配置与审计记录。`,
          tone: 'success',
        })
      } else {
        pushToast({
          title: 'Feature Flag 放量已更新',
          message: `${flag.name} 放量调整为 ${updates.rollout_percent}%。`,
          tone: 'success',
        })
      }
    } catch (error) {
      const message = errorMessage(error)
      setFlagError(message)
      setActionError(message)
      pushToast({ title: 'Feature Flag 更新失败', message, tone: 'danger' })
    } finally {
      setBusy('')
    }
  }

  const saveFlagRollout = (flag: NormalizedFlag) => {
    const raw = (flagRolloutDraft[flag.key] ?? flagRolloutDraftValue(flag)).trim()
    const value = Number(raw)
    if (!raw || !Number.isInteger(value) || value < 0 || value > 100) {
      setFlagError('放量比例必须是 0 到 100 之间的整数。')
      return
    }
    void updateFeatureFlag(flag, { rollout_percent: value }, 'rollout')
  }

  const processPendingWebhooks = async () => {
    if (!canMutate) {
      setActionError('只有发布管理员可以处理 Webhook 队列。')
      return
    }
    setBusy('process-webhooks')
    setActionError('')
    try {
      const response = await api.post('/api/jobs/process-webhooks', {})
      const record = asRecord(response)
      const processed = asNumber(firstDefined(record.processed_count, record.processed), Number.NaN)
      await query.reload(true)
      pushToast({
        title: 'Webhook 队列处理完成',
        message: Number.isFinite(processed)
          ? `本次处理 ${processed} 条本地待处理事件；结果已写入本地队列与审计记录。`
          : '已触发本地 Webhook 队列处理并刷新运行状态。',
        tone: 'success',
      })
    } catch (error) {
      const message = errorMessage(error)
      setActionError(message)
      pushToast({ title: 'Webhook 队列处理失败', message, tone: 'danger' })
    } finally {
      setBusy('')
    }
  }

  const confirmDialog = async () => {
    if (!dialog) return
    if (dialog.kind === 'rollback' && !rollbackReason.trim()) {
      setDialogError('请填写回滚原因，便于审计与复盘。')
      return
    }
    setBusy(dialog.kind)
    setDialogError('')
    try {
      if (dialog.kind === 'canary') {
        await api.post('/api/releases/canary', {
          version: dialog.version,
          traffic_percent: dialog.traffic,
        })
        pushToast({ title: '本地金丝雀已启动', message: `${dialog.version} 接收 ${dialog.traffic}% 本地演练流量。`, tone: 'success' })
      } else if (dialog.kind === 'promote') {
        await api.post(`/api/releases/${encodeURIComponent(dialog.id)}/promote`, {})
        pushToast({ title: '发布已全量推进', message: `${dialog.version} 已标记为当前版本。`, tone: 'success' })
      } else {
        await api.post(`/api/releases/${encodeURIComponent(dialog.id)}/rollback`, {
          reason: rollbackReason.trim(),
        })
        pushToast({ title: '本地回滚已完成', message: `${dialog.version} 已回退并保留发布审计记录。`, tone: 'success' })
      }
      await query.reload(true)
      setDialog(null)
      setRollbackReason('')
    } catch (error) {
      const message = errorMessage(error)
      setDialogError(message)
      setActionError(message)
      pushToast({
        title: dialog.kind === 'canary' ? '金丝雀启动失败' : dialog.kind === 'promote' ? '发布推进失败' : '回滚失败',
        message,
        tone: 'danger',
      })
    } finally {
      setBusy('')
    }
  }

  if (query.initialLoading) {
    return (
      <div className="page-stack">
        <PageHeader
          eyebrow="RELEASE & LOCAL OPERATIONS"
          title="发布与运维"
          description="正在读取本地环境、健康状态、Feature Flag 与发布历史。"
        />
        <Panel><LoadingBlock rows={9} label="正在读取发布状态" /></Panel>
      </div>
    )
  }

  if (!query.data) {
    return (
      <div className="page-stack">
        <PageHeader eyebrow="RELEASE & LOCAL OPERATIONS" title="发布与运维" />
        <ErrorBlock message={query.error || '发布状态读取失败'} onRetry={() => void query.reload(false)} />
      </div>
    )
  }

  const dialogTitle =
    dialog?.kind === 'canary'
      ? '确认启动本地金丝雀发布'
      : dialog?.kind === 'promote'
        ? '确认推进为全量版本'
        : '确认执行本地回滚'
  const dialogDescription =
    dialog?.kind === 'canary'
      ? '仅在本地 Kubernetes / 本地服务预演分流，不创建公网地址，也不在真实云验证。'
      : dialog?.kind === 'promote'
        ? '全量发布只会更新本地预演环境与流量策略；门禁失败时后端将拒绝本次操作。'
        : '回滚会停止当前候选版本流量并恢复到上一个已验证版本，原因与操作者会写入发布审计。'

  return (
    <div className="page-stack release-page">
      <PageHeader
        eyebrow="RELEASE & LOCAL OPERATIONS"
        title="发布与运维"
        description="在本地预演 Feature Flag、金丝雀放量、全量推进与回滚，集中查看健康检查、队列积压与演练记录。"
        actions={
          <Button
            variant="secondary"
            icon={<RefreshCw size={16} className={query.refreshing ? 'spin' : ''} />}
            loading={query.refreshing}
            onClick={() => void refresh()}
          >
            刷新运行状态
          </Button>
        }
      />

      <div className="release-boundary-banner">
        <div className="boundary-icon"><CloudOff size={22} /></div>
        <div>
          <strong>本地预演，无公网地址，未在真实云验证</strong>
          <p>当前发布环境为本地 {environment} 预演；云部署配置只作为参数化模板做静态校验，不代表已上线或通过生产验收。</p>
        </div>
        <div className="release-boundary-tags">
          <TruthTag tone="warning">LOCAL REHEARSAL</TruthTag>
          <TruthTag tone="neutral">NO PUBLIC URL</TruthTag>
          <TruthTag tone="neutral">CLOUD UNVERIFIED</TruthTag>
        </div>
      </div>

      {!canMutate && (
        <InlineNotice tone={role === 'audit' ? 'warning' : 'info'} title={role === 'audit' ? '只读审阅模式' : '发布操作权限受限'}>
          {role === 'audit'
            ? '审计查看者可以查看环境、Feature Flag、发布历史与演练记录，但不能启动金丝雀、推进或回滚、修改 Feature Flag、执行 Webhook 队列或更新渠道健康度。'
            : '发布、金丝雀放量、回滚、Feature Flag 与 Webhook 队列由发布管理员执行；当前角色仅可查看发布证据。'}
        </InlineNotice>
      )}

      {actionError && (
        <InlineNotice
          tone="danger"
          title="发布操作未完成"
          actions={<button type="button" className="text-action" onClick={() => setActionError('')}>关闭</button>}
        >
          {actionError}
        </InlineNotice>
      )}

      <div className="metrics-grid metrics-grid-5">
        <MetricCard
          label="当前环境"
          value={environment}
          hint="本地预演 · 无公网入口"
          icon={<Server size={18} />}
          tone="info"
        />
        <MetricCard
          label="当前版本"
          value={<span className="mono">{currentVersion}</span>}
          hint={currentRelease ? `状态 ${releaseStatus(currentRelease) || '--'}` : '尚无当前发布'}
          icon={<Rocket size={18} />}
          tone="teal"
        />
        <MetricCard
          label="服务健康"
          value={healthStatus ? <StatusBadge status={healthStatus} /> : '--'}
          hint={checks.length ? `${checks.filter((check) => /ok|healthy|up|pass/i.test(asString(firstDefined(check.status, check.state, check.ok)))).length}/${checks.length} 项正常` : '健康检查明细未返回'}
          icon={<Gauge size={18} />}
          tone={/fail|error|unhealthy|down/i.test(healthStatus) ? 'danger' : healthStatus ? 'success' : 'neutral'}
        />
        <MetricCard
          label="金丝雀流量"
          value={canaryTrafficValue !== undefined ? `${formatNumber(canaryTrafficValue)}%` : '0%'}
          hint={canaryVersionValue ? `${canaryVersionValue} 正在预演分流` : '当前无金丝雀版本'}
          icon={<SlidersHorizontal size={18} />}
          tone={canaryVersionValue ? 'violet' : 'neutral'}
        />
        <MetricCard
          label="Feature Flags"
          value={`${enabledFlags}/${flags.length}`}
          hint={flags.length ? `${flags.length} 项已配置 · 服务端配置快照` : '开关配置未返回'}
          icon={<Flag size={18} />}
          tone="success"
        />
      </div>

      <div className="release-top-grid">
        <Panel className="release-state-panel">
          <PanelHeader
            eyebrow="CURRENT RELEASE"
            title="当前版本与本地流量"
            description="当前版本、金丝雀比例、回滚状态与运行检查均来自本地发布记录。"
            actions={<StatusBadge status={releaseStatus(currentRelease) || healthStatus || 'UNKNOWN'} />}
          />
          <div className="release-state-body">
            <div className="release-version-hero">
              <div className="version-artwork">
                <span>VERSION</span>
                <strong className="mono">{currentVersion}</strong>
                <small>{environment}</small>
              </div>
              <div className="release-progress-block">
                <div className="release-progress-head">
                  <div>
                    <span>金丝雀本地流量</span>
                    <strong>{canaryTrafficValue !== undefined ? `${formatNumber(canaryTrafficValue)}%` : '0%'}</strong>
                  </div>
                  <span className="mono">{canaryVersionValue || currentVersion}</span>
                </div>
                <ProgressBar
                  value={asNumber(canaryTrafficValue, 0)}
                  tone={canaryVersionValue ? 'violet' : 'neutral'}
                  label="本地金丝雀流量比例"
                />
                <div className="release-progress-scale">
                  <span>0%</span><span>25%</span><span>50%</span><span>75%</span><span>100%</span>
                </div>
                <div className="release-progress-note">
                  {canaryVersionValue
                    ? `候选版本 ${canaryVersionValue} 正在接收本地演练流量；可按指标推进或回滚。`
                    : '目前没有处于金丝雀阶段的版本；当前流量全部指向稳定版本。'}
                </div>
              </div>
            </div>

            <dl className="release-kv-grid">
              <KeyValue label="发布 ID" mono>{releaseId(currentRelease) || '--'}</KeyValue>
              <KeyValue label="当前版本来源">{currentRelease ? asString(firstDefined(currentRelease.git_sha, currentRelease.commit, currentRelease.image_tag), '本地构建') : '--'}</KeyValue>
              <KeyValue label="发布时间">{formatDateTime(firstDefined(currentRelease?.promoted_at, currentRelease?.deployed_at, currentRelease?.created_at, root.updated_at))}</KeyValue>
              <KeyValue label="回滚状态">
                {lastRollback ? (
                  <StatusBadge status="ROLLED_BACK" label="存在回滚记录" subtle />
                ) : (
                  <StatusBadge status="READY" label="未触发回滚" subtle />
                )}
              </KeyValue>
              <KeyValue label="健康检查">
                {checks.length ? `${checks.length} 项依赖` : healthStatus || '--'}
              </KeyValue>
              <KeyValue label="公网地址">无（不保留公网入口）</KeyValue>
            </dl>

            {lastRollback && (
              <div className="rollback-record">
                <div className="rollback-record-icon"><Undo2 size={18} /></div>
                <div>
                  <span className="eyebrow">LAST ROLLBACK</span>
                  <strong>
                    回滚记录 · {releaseVersion(lastRollback) || asString(lastRollback.to_version, '上一个稳定版本')}
                  </strong>
                  <p>
                    {asString(firstDefined(lastRollback.rollback_reason, lastRollback.reason, lastRollback.note, lastRollback.summary), '未返回回滚原因')}
                    {' · '}
                    {formatDateTime(firstDefined(lastRollback.rolled_back_at, lastRollback.created_at, lastRollback.at))}
                  </p>
                </div>
                <StatusBadge status="ROLLED_BACK" />
              </div>
            )}
          </div>
        </Panel>

        <Panel className="canary-panel">
          <PanelHeader
            eyebrow="CANARY CONTROL"
            title="启动本地金丝雀"
            description="按本地流量比例预演候选版本，观察错误、延迟、工具失败与资金安全指标。"
            actions={<span className="mini-chip"><CloudOff size={12} /> 本地预演</span>}
          />
          <div className="canary-form">
            <div className="field-group">
              <label htmlFor="canary-version">目标版本</label>
              <div className="input-with-icon">
                <GitCommitHorizontal size={16} />
                <input
                  id="canary-version"
                  list="release-version-options"
                  value={canaryVersion}
                  onChange={(event) => setCanaryVersion(event.target.value)}
                  placeholder="例如 v1.1.0-rc.1"
                  disabled={!canMutate}
                />
                <datalist id="release-version-options">
                  {availableVersions.map((version) => <option value={version} key={version} />)}
                </datalist>
              </div>
              <span className="field-help">
                {suggestedVersion ? `建议候选版本：${suggestedVersion}` : '输入新版本或从已有发布版本中选择。'}
              </span>
            </div>

            <div className="field-group">
              <div className="label-row">
                <label htmlFor="canary-traffic">本地流量比例</label>
                <span className="traffic-value mono">{trafficPercent}%</span>
              </div>
              <input
                id="canary-traffic-range"
                type="range"
                min={1}
                max={100}
                step={1}
                value={trafficPercent}
                onChange={(event) => setTrafficPercent(Number(event.target.value))}
                disabled={!canMutate}
                className="traffic-range"
                aria-label="本地金丝雀流量比例"
              />
              <div className="traffic-input-row">
                <div className="traffic-presets">
                  {[5, 10, 25, 50].map((preset) => (
                    <button
                      type="button"
                      key={preset}
                      className={trafficPercent === preset ? 'is-active' : ''}
                      onClick={() => setTrafficPercent(preset)}
                      disabled={!canMutate}
                    >
                      {preset}%
                    </button>
                  ))}
                </div>
                <div className="number-input-wrap">
                  <input
                    id="canary-traffic"
                    type="number"
                    min={1}
                    max={100}
                    value={trafficPercent}
                    onChange={(event) => setTrafficPercent(Number(event.target.value))}
                    disabled={!canMutate}
                  />
                  <span>%</span>
                </div>
              </div>
            </div>

            <div className="canary-rule-box">
              <div><ShieldCheck size={15} /><span>发布门禁检查：错误率、P95、工具失败、任务成功率与资金安全。</span></div>
              <div><RotateCcw size={15} /><span>出现安全指标退化时停止放量并回退到上一个版本。</span></div>
              <div><LockKeyhole size={15} /><span>仅发布管理员可操作；每次放量与回滚都写入审计。</span></div>
            </div>

            <Button
              variant="primary"
              size="lg"
              icon={<Play size={16} fill="currentColor" />}
              disabled={!canMutate || Boolean(busy) || !canaryVersion.trim()}
              onClick={openCanaryDialog}
              className="full-width-btn"
            >
              启动本地金丝雀
            </Button>
            {!canMutate && (
              <div className="readonly-note"><LockKeyhole size={13} /> 当前角色不能启动或调整金丝雀发布。</div>
            )}
          </div>
        </Panel>
      </div>

      <div className="release-mid-grid">
        <Panel>
          <PanelHeader
            eyebrow="FEATURE FLAGS"
            title="Feature Flag 配置"
            description="当前生效的本地开关快照；发布管理员可切换开关并调整放量比例，变更会写入本地审计。"
            actions={<span className="count-pill">{enabledFlags} 开启 / {flags.length} 项</span>}
          />
          {flagError && <div className="flag-error field-error" role="alert">{flagError}</div>}
          {!flags.length ? (
            <EmptyState
              title="暂无 Feature Flag"
              description="后端尚未返回功能开关配置。"
              icon={<Flag size={22} />}
            />
          ) : (
            <div className="flag-list">
              {flags.map((flag) => (
                <div className={`flag-row${flag.enabled ? ' is-enabled' : ''}`} key={flag.key}>
                  <button
                    type="button"
                    role="switch"
                    aria-checked={flag.enabled}
                    aria-label={`${flag.name}：${flag.enabled ? '已开启，点击关闭' : '已关闭，点击开启'}`}
                    title={canMutate ? (flag.enabled ? '点击关闭开关' : '点击开启开关') : '仅发布管理员可修改'}
                    className={`flag-toggle ${flag.enabled ? 'is-on' : ''}`}
                    disabled={!canMutate || Boolean(busy)}
                    aria-busy={busy === `flag-toggle:${flag.key}` || undefined}
                    onClick={() => void updateFeatureFlag(flag, { enabled: !flag.enabled }, 'toggle')}
                  >
                    <span />
                  </button>
                  <div className="flag-main">
                    <div className="flag-name-row">
                      <strong className="mono">{flag.name}</strong>
                      <StatusBadge status={flag.enabled ? 'ACTIVE' : 'DISABLED'} label={flag.enabled ? '已开启' : '已关闭'} subtle />
                    </div>
                    {flag.description && <p>{flag.description}</p>}
                    <div className="flag-meta">
                      {flag.scope && <span><SlidersHorizontal size={12} /> {flag.scope}</span>}
                      {flag.rollout !== undefined && <span>放量 {flagRolloutText(flag)}</span>}
                      {flag.updatedBy && <span>操作者 {flag.updatedBy}</span>}
                      {flag.updatedAt && <span>{formatDateTime(flag.updatedAt)}</span>}
                    </div>
                    {canMutate && (
                      <div className="flag-control-row">
                        <div className="flag-rollout-control">
                          <input
                            type="range"
                            min={0}
                            max={100}
                            step={1}
                            value={asNumber(flagRolloutDraft[flag.key], 0)}
                            aria-label={`${flag.name} 放量比例滑块`}
                            disabled={Boolean(busy)}
                            onChange={(event) => {
                              setFlagRolloutDraft((previous) => ({
                                ...previous,
                                [flag.key]: event.target.value,
                              }))
                              setFlagError('')
                            }}
                          />
                          <div className="flag-rollout-number">
                            <input
                              type="number"
                              min={0}
                              max={100}
                              step={1}
                              value={flagRolloutDraft[flag.key] ?? flagRolloutDraftValue(flag)}
                              aria-label={`${flag.name} 放量比例`}
                              disabled={Boolean(busy)}
                              onChange={(event) => {
                                setFlagRolloutDraft((previous) => ({
                                  ...previous,
                                  [flag.key]: event.target.value,
                                }))
                                setFlagError('')
                              }}
                            />
                            <span>%</span>
                          </div>
                        </div>
                        <Button
                          size="sm"
                          variant="secondary"
                          icon={<SlidersHorizontal size={13} />}
                          loading={busy === `flag-rollout:${flag.key}`}
                          disabled={
                            !canMutate ||
                            (Boolean(busy) && busy !== `flag-rollout:${flag.key}`)
                          }
                          onClick={() => saveFlagRollout(flag)}
                        >
                          保存放量
                        </Button>
                      </div>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}
          {!canMutate && (
            <div className="readonly-note">
              <LockKeyhole size={13} /> 当前角色可查看 Feature Flag；切换开关与调整放量仅由发布管理员执行。
            </div>
          )}
        </Panel>

        <Panel>
          <PanelHeader
            eyebrow="RELEASE OBSERVABILITY"
            title="发布门禁与观测指标"
            description="比较候选版本与基线的错误率、延迟、工具失败、任务成功率与资金安全指标。"
            actions={gates.length ? <span className="count-pill">{gates.length} 个门禁</span> : undefined}
          />
          <div className="release-obs-grid">
            {obsMetrics.map((metric) => (
              <div className="release-obs-card" key={metric.label}>
                <span className={`release-obs-icon tone-${metric.tone}`}>{metric.icon}</span>
                <div>
                  <span>{metric.label}</span>
                  <strong className="mono">{metric.value}</strong>
                  <small>{metric.hint}</small>
                </div>
              </div>
            ))}
          </div>
          {gates.length > 0 && (
            <div className="release-gates-list">
              <div className="subsection-head compact-head">
                <h3><FileCheck2 size={15} /> 发布门禁判断</h3>
                <span className="count-pill">{gates.filter((gate) => gatePassed(gate) === true).length}/{gates.length} 通过</span>
              </div>
              {gates.map((gate, index) => {
                const passed = gatePassed(gate)
                const name = asString(firstDefined(gate.name, gate.label, gate.gate, gate.id), `门禁 ${index + 1}`)
                const threshold = firstDefined(gate.threshold, gate.limit, gate.expected)
                const actual = firstDefined(gate.actual, gate.value, gate.observed)
                return (
                  <div className="release-gate-row" key={`${name}-${index}`}>
                    {passed === true ? <CheckCircle2 size={16} /> : passed === false ? <XCircle size={16} /> : <CircleHelp size={16} />}
                    <div>
                      <strong>{name}</strong>
                      {(threshold !== undefined || actual !== undefined) && (
                        <span>实际 {asString(actual, '--')} / 阈值 {asString(threshold, '--')}</span>
                      )}
                    </div>
                    <StatusBadge
                      status={passed === true ? 'PASSED' : passed === false ? 'FAILED' : 'UNKNOWN'}
                      label={passed === true ? '通过' : passed === false ? '阻断' : '待确认'}
                      subtle
                    />
                  </div>
                )
              })}
            </div>
          )}
        </Panel>
      </div>

      <Panel>
        <PanelHeader
          eyebrow="RELEASE HISTORY"
          title="本地发布与回滚历史"
          description="每次金丝雀、全量推进与回滚均保留版本、流量、操作者、原因与时间。"
          actions={<span className="count-pill">{releases.length} 条记录</span>}
        />
        {!releases.length ? (
          <EmptyState
            title="暂无发布历史"
            description="启动一次本地金丝雀后，将在此保留完整发布与回滚记录。"
            icon={<History size={22} />}
          />
        ) : (
          <div className="table-scroll">
            <table className="data-table dense-table release-table">
              <thead>
                <tr>
                  <th>版本 / 发布 ID</th>
                  <th>环境</th>
                  <th>状态</th>
                  <th>流量</th>
                  <th>操作者</th>
                  <th>时间</th>
                  <th>原因 / 备注</th>
                  <th className="align-right">发布动作</th>
                </tr>
              </thead>
              <tbody>
                {releases.map((release, index) => {
                  const id = releaseId(release, index)
                  const version = releaseVersion(release) || '--'
                  const status = releaseStatus(release) || '--'
                  const traffic = firstDefined(release.traffic_percent, release.canary_percent, release.traffic)
                  const current = release === currentRelease || (isCurrentStatus(status) && !isCanaryStatus(status))
                  const canary = isCanaryStatus(status)
                  const rolledBack = /rollback|rolled_back/i.test(status) || Boolean(release.rolled_back_at)
                  const operator = asString(firstDefined(release.promoted_by, release.rolled_back_by, release.operator, release.created_by, release.actor), '--')
                  const reason = asString(firstDefined(release.rollback_reason, release.reason, release.note, release.rollback_note), '')
                  const timestamp = firstDefined(
                    release.rolled_back_at,
                    release.promoted_at,
                    release.deployed_at,
                    release.updated_at,
                    release.created_at,
                  )
                  return (
                    <tr key={`${id}-${index}`} className={current ? 'row-current-release' : ''}>
                      <td>
                        <div className="release-version-cell">
                          <span className={`release-dot${current ? ' is-current' : ''}${canary ? ' is-canary' : ''}${rolledBack ? ' is-rollback' : ''}`} />
                          <div>
                            <strong className="mono">{version}</strong>
                            <span className="mono">{id}</span>
                          </div>
                        </div>
                      </td>
                      <td>{asString(firstDefined(release.environment, root.environment), environment)}</td>
                      <td><StatusBadge status={status} /></td>
                      <td>
                        {traffic !== undefined ? (
                          <div className="table-traffic">
                            <span className="mono">{formatNumber(traffic)}%</span>
                            <ProgressBar value={asNumber(traffic, 0)} tone={canary ? 'violet' : 'teal'} label={`${version} 流量`} />
                          </div>
                        ) : '--'}
                      </td>
                      <td>{operator}</td>
                      <td className="tabular text-muted">{formatDateTime(timestamp)}</td>
                      <td>
                        <p className="clamp-2">{reason || '—'}</p>
                      </td>
                      <td className="align-right">
                        <div className="table-action-buttons">
                          {canary && (
                            <Button
                              variant="primary"
                              size="sm"
                              icon={<Rocket size={14} />}
                              disabled={!canMutate || Boolean(busy)}
                              onClick={() => openPromoteDialog(release, index)}
                            >
                              推进全量
                            </Button>
                          )}
                          {(current || canary) && !rolledBack && (
                            <Button
                              variant="danger-quiet"
                              size="sm"
                              icon={<Undo2 size={14} />}
                              disabled={!canMutate || Boolean(busy)}
                              onClick={() => openRollbackDialog(release, index)}
                            >
                              回滚
                            </Button>
                          )}
                          {!canary && (current || rolledBack) && (
                            <span className="mini-chip">{rolledBack ? '已回滚' : '当前版本'}</span>
                          )}
                        </div>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </Panel>

      <div className="release-bottom-grid">
        <Panel>
          <PanelHeader
            eyebrow="LOCAL OPERATIONS SNAPSHOT"
            title="队列、死信与 Webhook 健康"
            description="本地运行观测聚合；发布管理员可手动处理待投递 Webhook，未返回的字段显示 --。"
            actions={
              <Button
                variant="secondary"
                size="sm"
                icon={<GitCommitHorizontal size={14} />}
                loading={busy === 'process-webhooks'}
                disabled={
                  !canMutate ||
                  (Boolean(busy) && busy !== 'process-webhooks')
                }
                onClick={() => void processPendingWebhooks()}
              >
                处理待处理 Webhook
              </Button>
            }
          />
          <div className="ops-snapshot-grid">
            {opsCards.map((card) => (
              <div className="ops-snapshot-card" key={card.label}>
                <span className="ops-snapshot-icon">{card.icon}</span>
                <div>
                  <span>{card.label}</span>
                  <strong className="mono">{card.value}</strong>
                </div>
              </div>
            ))}
          </div>
          {checks.length > 0 && (
            <div className="health-checks-list">
              <div className="subsection-head compact-head">
                <h3><Server size={15} /> 服务健康检查</h3>
                <span className="count-pill">{checks.length} 项</span>
              </div>
              {checks.map((check, index) => {
                const name = asString(firstDefined(check.name, check.service, check.component, check.id), `检查 ${index + 1}`)
                const status = firstDefined(check.status, check.state, check.ok, 'ok')
                const latency = firstDefined(check.latency_ms, check.duration_ms)
                return (
                  <div className="health-check-row" key={`${name}-${index}`}>
                    <span className="health-check-dot" />
                    <strong>{name}</strong>
                    {latency !== undefined && <span className="mono">{formatDuration(latency)}</span>}
                    <StatusBadge status={status === true ? 'healthy' : status === false ? 'unhealthy' : status} subtle />
                  </div>
                )
              })}
            </div>
          )}
          {!canMutate && (
            <div className="readonly-note">
              <LockKeyhole size={13} /> 仅发布管理员可手动执行 Webhook 队列处理；当前角色保持只读。
            </div>
          )}
        </Panel>

        <Panel>
          <PanelHeader
            eyebrow="BACKUP & DRILL EVIDENCE"
            title="备份恢复与故障演练"
            description="记录发布失败回滚、数据库恢复与队列积压演练；只展示本地已验证证据。"
            actions={<span className="count-pill">{drills.length + backups.length} 条记录</span>}
          />
          {drills.length === 0 && backups.length === 0 ? (
            <EmptyState
              title="暂无演练记录"
              description="后端尚未返回备份恢复或故障演练记录；本地预演不会虚构验证通过。"
              icon={<DatabaseBackup size={22} />}
            />
          ) : (
            <div className="drill-list">
              {[...drills, ...backups].map((record, index) => {
                const name = asString(firstDefined(record.name, record.title, record.type, record.kind, record.id), `演练 ${index + 1}`)
                const status = firstDefined(record.status, record.result, record.state, 'completed')
                const detail = asString(firstDefined(record.summary, record.description, record.note, record.detail), '')
                const time = firstDefined(record.completed_at, record.created_at, record.at, record.timestamp)
                const operator = asString(record.operator)
                return (
                  <article className="drill-card" key={`${name}-${index}`}>
                    <span className="drill-icon"><DatabaseBackup size={16} /></span>
                    <div>
                      <div className="drill-head">
                        <strong>{name}</strong>
                        <StatusBadge status={status} subtle />
                      </div>
                      {detail && <p>{detail}</p>}
                      <div className="drill-meta">
                        {Boolean(time) && <span><Timer size={12} /> {formatDateTime(time)}</span>}
                        {operator && <span>执行 {operator}</span>}
                        {record.duration_ms !== undefined && <span>耗时 {formatDuration(record.duration_ms)}</span>}
                      </div>
                    </div>
                  </article>
                )
              })}
            </div>
          )}
        </Panel>
      </div>

      <ConfirmDialog
        open={dialog !== null}
        title={dialogTitle}
        description={dialogDescription}
        confirmLabel={
          dialog?.kind === 'canary' ? '确认启动金丝雀' : dialog?.kind === 'promote' ? '确认全量推进' : '确认回滚'
        }
        tone={dialog?.kind === 'rollback' ? 'danger' : 'primary'}
        loading={Boolean(busy)}
        onClose={() => {
          if (!busy) {
            setDialog(null)
            setDialogError('')
          }
        }}
        onConfirm={() => void confirmDialog()}
      >
        {dialog && (
          <>
            <div className="approval-dialog-summary release-dialog-summary">
              <div>
                <span>目标版本</span>
                <strong className="mono">{dialog.version}</strong>
              </div>
              <div>
                <span>发布动作</span>
                <strong>{dialog.kind === 'canary' ? '启动本地金丝雀' : dialog.kind === 'promote' ? '全量推进' : '回滚'}</strong>
              </div>
              <div>
                <span>目标环境</span>
                <strong>{environment}</strong>
              </div>
              {dialog.kind === 'canary' && (
                <div>
                  <span>流量比例</span>
                  <strong className="mono">{dialog.traffic}%</strong>
                </div>
              )}
            </div>

            {dialog.kind !== 'canary' && (
              <div className="dialog-release-id">
                发布 ID：<code>{dialog.id}</code>
              </div>
            )}

            {dialog.kind === 'rollback' && (
              <div className="field-group">
                <label htmlFor="rollback-reason">回滚原因（必填）</label>
                <textarea
                  id="rollback-reason"
                  rows={3}
                  value={rollbackReason}
                  onChange={(event) => {
                    setRollbackReason(event.target.value)
                    setDialogError('')
                  }}
                  placeholder="说明触发回滚的指标异常、错误或人工决策依据…"
                  aria-invalid={Boolean(dialogError)}
                />
              </div>
            )}

            {dialogError && (
              <div className="form-error" role="alert">{dialogError}</div>
            )}

            <div className="dialog-impact-note">
              {dialog.kind === 'rollback' ? <RotateCcw size={15} /> : <Rocket size={15} />}
              <span>
                {dialog.kind === 'rollback'
                  ? '回滚会停止候选版本流量并恢复上一个稳定版本，历史发布记录保持只读。'
                  : dialog.kind === 'promote'
                    ? '全量推进前请确认观测指标与发布门禁；服务端会强制执行门禁校验。'
                    : '本次分流仅作用于本地预演环境，不创建公网地址，也不代表真实云部署。'}
              </span>
            </div>
          </>
        )}
      </ConfirmDialog>
    </div>
  )
}
