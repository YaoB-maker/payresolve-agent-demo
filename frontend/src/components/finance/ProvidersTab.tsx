import {
  Activity,
  BadgeCheck,
  Check,
  CheckCircle2,
  CircleHelp,
  CloudOff,
  FileCheck2,
  FlaskConical,
  KeyRound,
  Layers3,
  Minus,
  RefreshCw,
  Send,
  ShieldAlert,
  ShieldCheck,
  Waypoints,
  XCircle,
} from 'lucide-react'
import { useMemo, useState, type FormEvent } from 'react'
import { asRecord, type UnknownRecord } from '../../types'
import { formatDateTime, formatPercent } from '../../format'
import {
  Button,
  EmptyState,
  ErrorBlock,
  KeyValue,
  MetricCard,
  Panel,
  PanelHeader,
  SelectField,
  StatusBadge,
} from '../ui'
import {
  capabilityState,
  extractMappedList,
  pickArray,
  pickBoolean,
  pickNumber,
  pickRecord,
  pickText,
  payloadRecord,
  providerLookupKey,
  stringifySummary,
} from './financeHelpers'

const EXTERNAL_PROVIDERS = [
  { key: 'stripe', name: 'Stripe' },
  { key: 'paypal', name: 'PayPal' },
  { key: 'adyen', name: 'Adyen' },
  { key: 'airwallex', name: 'Airwallex' },
  { key: 'checkout', name: 'Checkout.com' },
]

const CAPABILITIES = [
  { key: 'payment', label: '支付 / 授权捕获', names: ['payment', 'payments', 'authorize', 'capture', 'charge', 'query_supported'] },
  { key: 'refund', label: '退款', names: ['refund', 'refunds', 'create_refund', 'refund_supported'] },
  { key: 'partial_refund', label: '部分退款', names: ['partial_refund', 'partial_refunds'] },
  { key: 'subscription', label: '订阅 / 周期计费', names: ['subscription', 'subscriptions', 'billing', 'recurring', 'subscriptions_supported'] },
  { key: 'webhook', label: 'Webhook 验签', names: ['webhook', 'webhooks', 'webhook_verification', 'webhook_supported'] },
  { key: 'dispute', label: '拒付', names: ['dispute', 'disputes', 'chargeback', 'chargebacks', 'disputes_supported'] },
  { key: 'three_ds', label: '3DS / SCA', names: ['3ds', 'three_ds', 'three_ds_sca', 'sca', 'authentication'] },
  { key: 'multi_currency', label: '多币种', names: ['multi_currency', 'currencies', 'fx', 'currency_conversion'] },
  { key: 'settlement', label: '结算 / 手续费', names: ['settlement', 'settlements', 'payout', 'payouts', 'fees', 'settlement_supported'] },
] as const

interface ProviderRow {
  key: string
  name: string
  local: boolean
  raw: UnknownRecord | null
  missingFromApi: boolean
  unverified: boolean
  statusLabel: string
}

function normalizedName(raw: UnknownRecord): string {
  return providerLookupKey(raw).replace(/[^a-z0-9.]/g, '')
}

function resolveProviderRows(payload: unknown): ProviderRow[] {
  const rawRows = extractMappedList(payload, ['providers', 'adapters', 'capabilities'])
  const used = new Set<number>()

  const findRow = (candidateKeys: string[], match: (text: string) => boolean): UnknownRecord | null => {
    for (let index = 0; index < rawRows.length; index += 1) {
      if (used.has(index)) continue
      const row = rawRows[index]
      const text = normalizedName(row)
      if (candidateKeys.some((key) => text.includes(key)) || match(text)) {
        used.add(index)
        return row
      }
    }
    return null
  }

  const rows: ProviderRow[] = EXTERNAL_PROVIDERS.map((provider) => {
    const raw = findRow([provider.key], (text) => text.includes(provider.key))
    if (!raw) {
      return {
        key: provider.key,
        name: provider.name,
        local: false,
        raw: null,
        missingFromApi: true,
        unverified: true,
        statusLabel: '未验证（无测试凭据）',
      }
    }
    const verified = pickBoolean(raw, ['verified', 'credential_verified', 'sandbox_verified', 'credentials_valid'])
    const rawStatus = pickText(raw, ['credential_status', 'verification_status', 'sandbox_status', 'status', 'validation_status'], '').toLowerCase()
    const unverified =
      verified === false ||
      !verified ||
      /unverified|not_verified|missing|no_credential|未验证|untested/.test(rawStatus)
    return {
      key: provider.key,
      name: provider.name,
      local: false,
      raw,
      missingFromApi: false,
      unverified,
      statusLabel: unverified ? '未验证（无测试凭据）' : '已配置凭据',
    }
  })

  const localRaw = findRow(['localsimulator', 'simulator', 'local'], (text) => text.includes('local') || text.includes('simulator'))
  rows.push({
    key: 'local_simulator',
    name: 'Local Simulator',
    local: true,
    raw: localRaw,
    missingFromApi: !localRaw,
    unverified: false,
    statusLabel: '本地模拟',
  })

  for (let index = 0; index < rawRows.length; index += 1) {
    if (used.has(index)) continue
    const raw = rawRows[index]
    const name = pickText(raw, ['display_name', 'name', 'provider', 'key', 'id'], `Adapter ${index + 1}`)
    rows.push({
      key: providerLookupKey(raw) || `adapter-${index}`,
      name,
      local: /local|simulator/i.test(name),
      raw,
      missingFromApi: false,
      unverified: !/local|simulator/i.test(name) && pickBoolean(raw, ['verified']) !== true,
      statusLabel: /local|simulator/i.test(name) ? '本地模拟' : '未验证（无测试凭据）',
    })
  }
  return rows
}

function capabilityMeta(value: boolean | 'conditional' | null): { icon: React.ReactNode; label: string; tone: string } {
  if (value === true) return { icon: <Check size={16} />, label: '支持', tone: 'cap-yes' }
  if (value === false) return { icon: <Minus size={16} />, label: '不支持', tone: 'cap-no' }
  if (value === 'conditional') return { icon: <CircleHelp size={16} />, label: '需进一步验证', tone: 'cap-conditional' }
  return { icon: <span className="cap-dash">--</span>, label: '未返回', tone: 'cap-unknown' }
}

export function ProvidersTab({
  payload,
  error,
  onRetry,
  canManageHealth,
  busy,
  onUpdateHealth,
}: {
  payload: unknown
  error?: string
  onRetry: () => void
  canManageHealth: boolean
  busy: string
  onUpdateHealth: (providerId: string, body: Record<string, unknown>) => Promise<boolean>
}) {
  const [modeFilter, setModeFilter] = useState('all')
  const [healthProviderKey, setHealthProviderKey] = useState('stripe')
  const [healthStatus, setHealthStatus] = useState('degraded')
  const [healthReason, setHealthReason] = useState('')
  const [healthErrorRate, setHealthErrorRate] = useState('0.1')
  const [healthLatency, setHealthLatency] = useState('850')
  const [healthError, setHealthError] = useState('')
  const root = useMemo(() => payloadRecord(payload), [payload])
  const rows = useMemo(() => resolveProviderRows(payload), [payload])
  const filteredRows = rows.filter((row) => {
    if (modeFilter === 'external') return !row.local
    if (modeFilter === 'local') return row.local
    return true
  })
  const externalRows = rows.filter((row) => !row.local)
  const localRow = rows.find((row) => row.local)
  const verifiedCount = externalRows.filter((row) => !row.unverified).length
  const contractPassed = rows.filter((row) => {
    if (!row.raw) return false
    if (pickBoolean(row.raw, ['verified']) === true) return true
    const rawTests = row.raw.contract_tests
    if (Array.isArray(rawTests)) return rawTests.length > 0 && rawTests.every((test) => {
      const record = asRecord(test)
      return /pass|passed|success/i.test(pickText(record, ['status', 'result'], 'passed'))
    })
    return pickText(row.raw, ['contract_test_status', 'contract_tests_status'], '').toLowerCase().match(/pass|passed|ok/) !== null
  }).length
  const contractAvailable = rows.filter((row) => row.raw && pickText(row.raw, ['contract_test_status', 'contract_tests_status'], '').toLowerCase() === 'available').length
  const summary = pickRecord(root, ['summary', 'evidence', 'verification'])
  const testedAt = pickText(summary, ['tested_at', 'last_tested_at', 'generated_at', 'updated_at'], '')
  const healthRows = rows.map((row) => ({
    key: row.key,
    apiId: pickText(row.raw ?? {}, ['id', 'provider_id', 'key'], row.key),
    name: row.name,
    local: row.local,
    runtime: asRecord(row.raw?.runtime_health),
    raw: row.raw ?? {},
  }))
  const healthSelection =
    healthRows.find((row) => row.key === healthProviderKey) ?? healthRows[0] ?? null
  const healthSelectionState = healthSelection
    ? pickText(healthSelection.runtime, ['status'], pickText(healthSelection.raw, ['channel_health', 'status'], '--'))
    : '--'

  const submitProviderHealth = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!healthSelection) return
    if (!canManageHealth) {
      setHealthError('只有发布管理员可更新本地渠道健康度。')
      return
    }
    const errorRate = Number(healthErrorRate)
    const latency = Number(healthLatency)
    if (!Number.isFinite(errorRate) || errorRate < 0 || errorRate > 1) {
      setHealthError('错误率必须是 0 到 1 之间的小数，例如 0.1 表示 10%。')
      return
    }
    if (!Number.isInteger(latency) || latency < 0) {
      setHealthError('延迟必须是大于等于 0 的整数毫秒。')
      return
    }
    setHealthError('')
    await onUpdateHealth(healthSelection.apiId, {
      status: healthStatus,
      reason: healthReason.trim() || 'manual local health drill',
      error_rate: errorRate,
      latency_ms: latency,
    })
  }

  return (
    <div className="tab-stack">
      <div className="provider-boundary-banner">
        <div className="boundary-icon"><ShieldAlert size={20} /></div>
        <div>
          <strong>当前未提供五家支付平台的测试凭据</strong>
          <p>五家渠道仅完成统一适配器、能力矩阵与本地契约验证，真实 Sandbox 全部标记为“未验证”；不将本地模拟结果冒充真实平台验收。</p>
        </div>
        <StatusBadge status="UNVERIFIED" label="Sandbox 未验证" />
      </div>

      <div className="metrics-grid metrics-grid-4">
        <MetricCard
          label="已登记适配器"
          value={rows.length}
          hint={`${externalRows.length} 家外部渠道 + ${localRow ? 1 : 0} 个本地模拟器`}
          icon={<Waypoints size={18} />}
          tone="info"
        />
        <MetricCard
          label="真实 Sandbox 已验证"
          value={`${verifiedCount} / ${externalRows.length}`}
          hint={verifiedCount === 0 ? '无测试凭据，全部未验证' : '凭据状态来自后端报告'}
          icon={<BadgeCheck size={18} />}
          tone={verifiedCount === 0 ? 'warning' : 'success'}
        />
        <MetricCard
          label="本地模拟器"
          value="Local Simulator"
          hint="确定性成功、失败、超时、回调与结算文件"
          icon={<FlaskConical size={18} />}
          tone="teal"
        />
        <MetricCard
          label="已通过契约验证"
          value={contractPassed ? `${contractPassed} 家` : '--'}
          hint={testedAt ? `最近验证 ${formatDateTime(testedAt)}` : contractAvailable ? `${contractAvailable} 家契约可用；真实 Sandbox 仍未验证` : '契约报告状态由后端返回'}
          icon={<FileCheck2 size={18} />}
          tone="violet"
        />
      </div>

      {error && <ErrorBlock title="渠道能力读取失败" message={error} onRetry={onRetry} />}

      <Panel>
        <PanelHeader
          eyebrow="EVIDENCE TIERS"
          title="渠道验证证据分层"
          description="不同验证层级相互独立：本地模拟器通过不代表真实平台 Sandbox 或生产兼容性通过。"
        />
        <div className="evidence-tier-grid">
          <div className="evidence-tier is-ready">
            <span className="tier-icon"><FlaskConical size={19} /></span>
            <div>
              <span className="tier-step">TIER 01</span>
              <strong>本地模拟器</strong>
              <p>已用于演示支付、退款、3DS、Webhook、拒付、结算与故障恢复；不产生真实资金。</p>
            </div>
            <StatusBadge status="SUCCESS" label="本地可用" subtle />
          </div>
          <div className="evidence-tier is-ready">
            <span className="tier-icon"><Layers3 size={19} /></span>
            <div>
              <span className="tier-step">TIER 02</span>
              <strong>适配器合同测试</strong>
              <p>统一契约、错误标准化与能力矩阵可执行；契约通过不等于平台联网验证。</p>
            </div>
            <StatusBadge status={contractPassed ? 'PASSED' : 'READY'} label={contractPassed ? `${contractPassed} 家通过` : '契约执行层'} subtle />
          </div>
          <div className="evidence-tier is-blocked">
            <span className="tier-icon"><KeyRound size={19} /></span>
            <div>
              <span className="tier-step">TIER 03</span>
              <strong>真实 Sandbox</strong>
              <p>Stripe、PayPal、Adyen、Airwallex、Checkout.com 均因缺少测试凭据未验证。</p>
            </div>
            <StatusBadge status="UNVERIFIED" subtle />
          </div>
          <div className="evidence-tier is-blocked">
            <span className="tier-icon"><CloudOff size={19} /></span>
            <div>
              <span className="tier-step">TIER 04</span>
              <strong>真实云与生产验收</strong>
              <p>本轮仅本地演练，无公网地址，不部署真实云，不宣称生产上线。</p>
            </div>
            <StatusBadge status="UNVERIFIED" label="不在本轮范围" subtle />
          </div>
        </div>
      </Panel>

      <Panel>
        <PanelHeader
          eyebrow="CHANNEL HEALTH DRILL"
          title="渠道健康度本地演练"
          description="发布管理员可模拟健康、降级、不可用或未验证状态，供支付编排与故障恢复演示；此操作不会把真实 Sandbox 改成已验证。"
          actions={<span className="mini-chip"><Activity size={12} /> 仅作用于本地路由与运维状态</span>}
        />
        <form className="finance-action-card" onSubmit={(event) => void submitProviderHealth(event)}>
          <div className="finance-form-grid health-form-grid">
            <label className="field-group finance-field">
              <span>目标渠道</span>
              <select
                value={healthSelection?.key ?? healthProviderKey}
                onChange={(event) => {
                  setHealthProviderKey(event.target.value)
                  setHealthError('')
                }}
                disabled={!canManageHealth || Boolean(busy)}
              >
                {healthRows.map((row) => (
                  <option value={row.key} key={row.key}>
                    {row.name} · {row.apiId}
                  </option>
                ))}
              </select>
              <small className="field-hint">
                当前运行状态：{healthSelectionState}
                {healthSelection && pickText(healthSelection.runtime, ['reason'], '') ? ` · ${pickText(healthSelection.runtime, ['reason'], '')}` : ''}
              </small>
            </label>
            <label className="field-group finance-field">
              <span>本地健康状态</span>
              <select
                value={healthStatus}
                onChange={(event) => {
                  setHealthStatus(event.target.value)
                  setHealthError('')
                }}
                disabled={!canManageHealth || Boolean(busy)}
              >
                <option value="healthy">healthy · 健康</option>
                <option value="degraded">degraded · 降级</option>
                <option value="unavailable">unavailable · 不可用</option>
                <option value="unverified">unverified · 未验证</option>
              </select>
            </label>
            <label className="field-group finance-field">
              <span>错误率（0–1 小数）</span>
              <input
                type="number"
                min={0}
                max={1}
                step={0.01}
                value={healthErrorRate}
                onChange={(event) => {
                  setHealthErrorRate(event.target.value)
                  setHealthError('')
                }}
                disabled={!canManageHealth || Boolean(busy)}
              />
              <small className="field-hint">
                当前回显：{formatPercent(Number(healthErrorRate || 0) || 0, 1)}
              </small>
            </label>
            <label className="field-group finance-field">
              <span>延迟（毫秒）</span>
              <input
                type="number"
                min={0}
                step={1}
                value={healthLatency}
                onChange={(event) => {
                  setHealthLatency(event.target.value)
                  setHealthError('')
                }}
                disabled={!canManageHealth || Boolean(busy)}
              />
            </label>
            <label className="field-group finance-field finance-field-wide">
              <span>演练原因</span>
              <input
                type="text"
                maxLength={240}
                value={healthReason}
                onChange={(event) => {
                  setHealthReason(event.target.value)
                  setHealthError('')
                }}
                disabled={!canManageHealth || Boolean(busy)}
                placeholder="例如：模拟渠道延迟升高，验证编排路由自动避开不可用渠道"
              />
            </label>
          </div>
          {healthError && <span className="field-error" role="alert">{healthError}</span>}
          <div className="finance-action-foot">
            <span className="finance-action-note">
              可用状态变化会立即影响后续路由评分；真实 Sandbox 仍保持“未验证（无测试凭据）”。
            </span>
            <Button
              type="submit"
              variant="primary"
              icon={<Send size={14} />}
              loading={Boolean(healthSelection && busy === `provider-health:${healthSelection.apiId}`)}
              disabled={!canManageHealth || !healthSelection || (Boolean(busy) && !busy.startsWith('provider-health:'))}
            >
              更新本地健康度
            </Button>
          </div>
        </form>
        {!canManageHealth && (
          <div className="readonly-note">
            <ShieldAlert size={13} /> 仅发布管理员可修改渠道健康度；运营、风控与审计可查看当前快照。
          </div>
        )}
      </Panel>

      <Panel>
        <PanelHeader
          eyebrow="PROVIDER CAPABILITY MATRIX"
          title="五家渠道与本地模拟器能力矩阵"
          description="能力项按统一适配器契约声明；任何“未验证”均不能视为真实渠道已通过。"
          actions={
            <SelectField label="按类型筛选" value={modeFilter} onChange={setModeFilter} hideLabel>
              <option value="all">全部适配器</option>
              <option value="external">五家外部渠道</option>
              <option value="local">本地模拟器</option>
            </SelectField>
          }
        />
        {!rows.length || (error && rows.every((row) => row.missingFromApi)) ? (
          <EmptyState
            title="暂无渠道能力数据"
            description={error ? '渠道接口读取失败，请重试。' : '后端尚未返回渠道能力矩阵。'}
            icon={<Waypoints size={22} />}
          />
        ) : (
          <>
            <div className="table-scroll">
              <table className="data-table dense-table capability-table">
                <thead>
                  <tr>
                    <th className="sticky-col">渠道 / 适配器</th>
                    <th>模式与凭据</th>
                    <th>验证结论</th>
                    {CAPABILITIES.map((capability) => <th className="align-center" key={capability.key}>{capability.label}</th>)}
                  </tr>
                </thead>
                <tbody>
                  {filteredRows.map((row) => {
                    const raw = row.raw ?? {}
                    const mode = row.local
                      ? 'Local Simulator'
                      : pickText(raw, ['mode', 'environment', 'sandbox_mode'], 'Sandbox / Test Mode')
                    const credential = row.local
                      ? '无需外部凭据'
                      : row.missingFromApi
                        ? '未返回凭据状态'
                        : pickText(raw, ['credential_status', 'credentials', 'credential_state'], '未验证（无测试凭据）')
                    return (
                      <tr key={row.key} className={row.local ? 'local-simulator-row' : ''}>
                        <td className="sticky-col">
                          <div className="provider-name-cell">
                            <span className={`provider-mark${row.local ? ' is-local' : ''}`}>
                              {row.local ? <FlaskConical size={16} /> : <Waypoints size={16} />}
                            </span>
                            <div>
                              <strong>{row.name}</strong>
                              <span className="mono">{row.key}</span>
                            </div>
                          </div>
                        </td>
                        <td>
                          <div>{mode}</div>
                          <div className="table-secondary">{credential}</div>
                        </td>
                        <td>
                          {row.local ? (
                            <StatusBadge status="LOCAL" label="本地模拟" tone="teal" />
                          ) : row.unverified ? (
                            <StatusBadge status="UNVERIFIED" label="未验证（无测试凭据）" />
                          ) : (
                            <StatusBadge status="VERIFIED" label="凭据已验证" tone="success" />
                          )}
                          {row.missingFromApi && <div className="table-secondary">能力明细未由接口返回</div>}
                        </td>
                        {CAPABILITIES.map((capability) => {
                          const state = row.missingFromApi
                            ? null
                            : capabilityState(raw, [...capability.names])
                          const meta = capabilityMeta(state)
                          return (
                            <td className="align-center" key={capability.key}>
                              <span className={`cap-cell ${meta.tone}`} title={meta.label} aria-label={meta.label}>
                                {meta.icon}
                              </span>
                            </td>
                          )
                        })}
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
            <div className="capability-legend">
              <span><span className="cap-cell cap-yes"><Check size={14} /></span> 能力已声明</span>
              <span><span className="cap-cell cap-no"><Minus size={14} /></span> 不支持</span>
              <span><span className="cap-cell cap-conditional"><CircleHelp size={14} /></span> 需进一步验证</span>
              <span><span className="cap-cell cap-unknown">--</span> 接口未返回</span>
              <span className="legend-note">即使能力声明为支持，真实 Sandbox 仍以凭据与实测报告为准。</span>
            </div>
          </>
        )}
      </Panel>

      <div className="provider-detail-grid">
        {filteredRows.map((row) => {
          const raw = row.raw ?? {}
          const notes = pickText(raw, ['notes', 'note', 'limitations', 'description', 'summary'], '')
          const lastTested = pickText(raw, ['last_tested_at', 'tested_at', 'updated_at', 'verified_at'], '')
          const report = pickText(raw, ['report', 'report_path', 'contract_report', 'evidence'], '')
          const contractTests = pickArray(raw, ['contract_tests', 'tests'])
          const errorMapping = pickText(raw, ['error_mapping', 'error_mapping_status'], '')
          const limitations = pickArray(raw, ['limitations', 'unsupported_features', 'restrictions'])
          return (
            <article className={`provider-detail-card${row.local ? ' is-local' : ''}`} key={`detail-${row.key}`}>
              <div className="provider-detail-head">
                <div>
                  <span className="eyebrow">{row.local ? 'LOCAL SIMULATOR' : 'ADAPTER EVIDENCE'}</span>
                  <h3>{row.name}</h3>
                </div>
                {row.local ? (
                  <StatusBadge status="LOCAL" label="本地模拟" tone="teal" />
                ) : row.unverified ? (
                  <StatusBadge status="UNVERIFIED" label="未验证（无测试凭据）" />
                ) : (
                  <StatusBadge status="APPROVED" label="凭据已验证" />
                )}
              </div>
              <dl className="kv-list">
                <KeyValue label="运行模式">{row.local ? 'Local Simulator' : pickText(raw, ['mode', 'environment'], 'Sandbox / Test Mode')}</KeyValue>
                <KeyValue label="凭据状态">{row.local ? '本地确定性模拟，无需凭据' : row.unverified ? '未验证（无测试凭据）' : '凭据已验证'}</KeyValue>
                <KeyValue label="契约报告">
                  {contractTests.length ? `${contractTests.length} 项测试 · ${contractTests.filter((item) => /pass|ok|success/i.test(stringifySummary(asRecord(item)))).length} 项通过` : report ? stringifySummary(report) : '未返回契约测试明细'}
                </KeyValue>
                <KeyValue label="错误标准化">{errorMapping || '统一领域错误映射'}</KeyValue>
                <KeyValue label="最近验证">{lastTested ? formatDateTime(lastTested) : '--'}</KeyValue>
              </dl>
              {notes && <p className="provider-notes">{notes}</p>}
              {limitations.length > 0 && (
                <div className="provider-limitations">
                  <span>限制与边界</span>
                  <ul>
                    {limitations.map((item, index) => (
                      <li key={index}><ShieldAlert size={13} /> {stringifySummary(item)}</li>
                    ))}
                  </ul>
                </div>
              )}
              {contractTests.length > 0 && (
                <div className="contract-test-list">
                  {contractTests.slice(0, 5).map((test, index) => {
                    const record = asRecord(test)
                    const name = pickText(record, ['name', 'test', 'title', 'id'], `契约测试 ${index + 1}`)
                    const status = pickText(record, ['status', 'result'], 'passed')
                    const passed = /pass|ok|success/i.test(status)
                    return (
                      <span className={`contract-test-chip${passed ? ' is-pass' : ' is-fail'}`} key={`${name}-${index}`}>
                        {passed ? <CheckCircle2 size={12} /> : <XCircle size={12} />}
                        {name}
                        {pickNumber(record, ['duration_ms']) !== undefined ? ` · ${pickNumber(record, ['duration_ms'])} ms` : ''}
                      </span>
                    )
                  })}
                </div>
              )}
              <div className="provider-card-foot">
                <ShieldCheck size={13} />
                <span>
                  {row.local
                    ? '本地模拟结果只证明业务流程与契约，不代表任何真实支付平台。'
                    : '当前结论仅包含适配器与本地契约层；真实 Sandbox 尚未验证。'}
                </span>
              </div>
            </article>
          )
        })}
      </div>
    </div>
  )
}
