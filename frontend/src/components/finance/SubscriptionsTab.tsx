import {
  ArrowRight,
  BadgeDollarSign,
  CalendarClock,
  Calculator,
  CheckCircle2,
  FileText,
  Layers3,
  Play,
  RefreshCw,
  RotateCcw,
  Send,
  ShieldCheck,
  SlidersHorizontal,
  XCircle,
} from 'lucide-react'
import { useMemo, useState, type FormEvent } from 'react'
import { asRecord, firstDefined, type UnknownRecord } from '../../types'
import { formatDate, formatDateTime, formatMinor, formatPercent } from '../../format'
import {
  Button,
  EmptyState,
  ErrorBlock,
  InlineNotice,
  KeyValue,
  MetricCard,
  Panel,
  PanelHeader,
  SearchInput,
  StatusBadge,
} from '../ui'
import { currencyOf, extractList, pickArray, pickNumber, pickRecord, pickText, payloadRecord } from './financeHelpers'

const PLAN_OPTIONS = [
  { code: 'starter_monthly', label: 'Starter Monthly', amount: 2900, cycle: 'month' },
  { code: 'growth_monthly', label: 'Growth Monthly', amount: 7900, cycle: 'month' },
  { code: 'pro_annual', label: 'Pro Annual', amount: 5900, cycle: 'year' },
  { code: 'enterprise_annual', label: 'Enterprise Annual', amount: 12000, cycle: 'year' },
  { code: 'api_scale_annual', label: 'API Scale Annual', amount: 18750, cycle: 'year' },
  { code: 'risk_ops_annual', label: 'Risk Operations Annual', amount: 90000, cycle: 'year' },
] as const

function flattenTaxLines(payload: unknown): UnknownRecord[] {
  const raw = extractList(payload, ['tax_lines', 'line_items', 'taxes', 'invoices', 'bills', 'calculations', 'snapshots'])
  const flattened: UnknownRecord[] = []
  for (const item of raw) {
    const nested = pickArray(item, ['tax_lines', 'lines', 'line_items', 'items'])
    if (nested.length > 0) {
      for (const line of nested) {
        flattened.push({
          ...item,
          ...asRecord(line),
          invoice_id: firstDefined(asRecord(line).invoice_id, item.invoice_id, item.id, item.bill_id),
        })
      }
    } else {
      flattened.push(item)
    }
  }
  return flattened
}

function taxSnapshotValue(record: UnknownRecord, keys: string[]): unknown {
  const snapshot = pickRecord(record, ['snapshot', 'tax_snapshot', 'calculation_snapshot'])
  for (const key of keys) {
    if (record[key] !== undefined && record[key] !== null && record[key] !== '') return record[key]
  }
  for (const key of keys) {
    if (snapshot[key] !== undefined && snapshot[key] !== null && snapshot[key] !== '') return snapshot[key]
  }
  return undefined
}

function taxRateText(record: UnknownRecord): string {
  const percent = taxSnapshotValue(record, ['rate_percent', 'tax_rate_percent', 'percent'])
  if (typeof percent === 'string' && percent.trim()) return percent.includes('%') ? percent.trim() : `${percent.trim()}%`
  const percentNumber = pickNumber(record, ['rate_percent', 'tax_rate_percent', 'percent'])
  if (percentNumber !== undefined) return `${percentNumber.toFixed(2)}%`
  const rate = taxSnapshotValue(record, ['tax_rate', 'rate'])
  if (typeof rate === 'string' && rate.trim()) return rate.includes('%') ? rate.trim() : `${rate.trim()}%`
  const bps = pickNumber(record, ['rate_bps', 'tax_rate_bps'])
  if (bps !== undefined) return `${(bps / 100).toFixed(2)}%`
  return '--'
}

export function SubscriptionsTab({
  subscriptionsPayload,
  taxesPayload,
  subscriptionsError,
  taxesError,
  onRetry,
  canWrite,
  busy,
  onRenew,
  onRetryPayment,
  onChangePlan,
  onCancel,
  onQuoteTax,
  taxQuote,
}: {
  subscriptionsPayload: unknown
  taxesPayload: unknown
  subscriptionsError?: string
  taxesError?: string
  onRetry: () => void
  canWrite: boolean
  busy: string
  onRenew: (id: string, faultType: string) => Promise<boolean>
  onRetryPayment: (id: string) => Promise<boolean>
  onChangePlan: (id: string, body: Record<string, unknown>) => Promise<boolean>
  onCancel: (id: string, body: Record<string, unknown>) => Promise<boolean>
  onQuoteTax: (body: Record<string, unknown>) => Promise<boolean>
  taxQuote: UnknownRecord | null
}) {
  const [subscriptionSearch, setSubscriptionSearch] = useState('')
  const [taxSearch, setTaxSearch] = useState('')
  const [selectedId, setSelectedId] = useState('')
  const [renewFault, setRenewFault] = useState('none')
  const [planCode, setPlanCode] = useState('enterprise_annual')
  const [planEffective, setPlanEffective] = useState('immediate')
  const [cancelImmediate, setCancelImmediate] = useState(false)
  const [cancelReason, setCancelReason] = useState('')
  const [subscribeError, setSubscribeError] = useState('')
  const [taxRegion, setTaxRegion] = useState('US')
  const [taxCategory, setTaxCategory] = useState('saas')
  const [taxSubtotal, setTaxSubtotal] = useState('10000')
  const [taxCurrency, setTaxCurrency] = useState('USD')
  const [taxAsOf, setTaxAsOf] = useState('')
  const [taxFormError, setTaxFormError] = useState('')

  const subscriptions = useMemo(() => extractList(subscriptionsPayload, ['subscriptions']), [subscriptionsPayload])
  const taxLines = useMemo(() => flattenTaxLines(taxesPayload), [taxesPayload])
  const taxRules = useMemo(
    () => extractList(taxesPayload, ['rules', 'tax_rules', 'rates', 'tax_configs', 'regions']),
    [taxesPayload],
  )
  const taxSummary = useMemo(
    () => pickRecord(payloadRecord(taxesPayload), ['summary', 'stats', 'totals']),
    [taxesPayload],
  )
  const taxPayloadRoot = useMemo(() => payloadRecord(taxesPayload), [taxesPayload])
  const supportedRegions = useMemo(() => {
    const direct = Array.isArray(taxPayloadRoot.supported_regions)
      ? taxPayloadRoot.supported_regions.map(String)
      : []
    if (direct.length) return direct
    return Array.from(new Set(taxRules.map((rule) => pickText(rule, ['region'], '')).filter(Boolean)))
  }, [taxPayloadRoot, taxRules])
  const supportedCategories = useMemo(() => {
    const direct = Array.isArray(taxPayloadRoot.supported_categories)
      ? taxPayloadRoot.supported_categories.map(String)
      : []
    if (direct.length) return direct
    return Array.from(new Set(taxRules.map((rule) => pickText(rule, ['category'], '')).filter(Boolean)))
  }, [taxPayloadRoot, taxRules])
  const supportedTaxCurrencies = useMemo(
    () =>
      Array.from(
        new Set(taxRules.map((rule) => pickText(rule, ['currency', 'currency_code'], '')).filter(Boolean)),
      ),
    [taxRules],
  )

  const activeSubs = subscriptions.filter((item) => /active|trialing|past_due|paused/i.test(pickText(item, ['status', 'state'], ''))).length
  const pastDueSubs = subscriptions.filter((item) => /past_due|dunning|retry|failed|delinquent/i.test(pickText(item, ['status', 'state', 'dunning_status', 'payment_status'], ''))).length
  const invoiceCount = new Set(taxLines.map((line) => pickText(line, ['invoice_id', 'bill_id', 'order_id', 'id'], '')).filter(Boolean)).size
  const taxTotal = pickNumber(taxSummary, ['tax_total_minor', 'total_tax_minor', 'tax_minor'])

  const filteredSubscriptions = useMemo(() => {
    const keyword = subscriptionSearch.trim().toLowerCase()
    if (!keyword) return subscriptions
    return subscriptions.filter((item) => JSON.stringify(item).toLowerCase().includes(keyword))
  }, [subscriptionSearch, subscriptions])

  const filteredTaxLines = useMemo(() => {
    const keyword = taxSearch.trim().toLowerCase()
    if (!keyword) return taxLines
    return taxLines.filter((item) => JSON.stringify(item).toLowerCase().includes(keyword))
  }, [taxSearch, taxLines])

  const selectedSubscription =
    subscriptions.find((item) => pickText(item, ['id', 'subscription_id'], '') === selectedId) ??
    subscriptions[0] ??
    null
  const selectedSubscriptionId = selectedSubscription
    ? pickText(selectedSubscription, ['id', 'subscription_id'], '')
    : ''
  const selectedSubscriptionStatus = selectedSubscription
    ? pickText(selectedSubscription, ['status', 'state'], '').toLowerCase()
    : ''
  const selectedIsPastDue = selectedSubscriptionStatus === 'past_due'
  const selectedMetadata = selectedSubscription ? asRecord(selectedSubscription.metadata) : {}
  const pendingPlanChange = asRecord(selectedMetadata.pending_plan_change)
  const cancellation = asRecord(selectedMetadata.cancellation)

  const submitRenew = async () => {
    if (!selectedSubscriptionId) return
    if (!canWrite) {
      setSubscribeError('只有运营专员与风控/财务复核人可发起续费。')
      return
    }
    setSubscribeError('')
    await onRenew(selectedSubscriptionId, renewFault)
  }

  const submitRetry = async () => {
    if (!selectedSubscriptionId) return
    if (!canWrite) {
      setSubscribeError('只有运营专员与风控/财务复核人可执行催收重试。')
      return
    }
    if (!selectedIsPastDue) {
      setSubscribeError('只有 past_due 订阅需要催收重试。')
      return
    }
    setSubscribeError('')
    await onRetryPayment(selectedSubscriptionId)
  }

  const submitPlanChange = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!selectedSubscriptionId || !canWrite) return
    setSubscribeError('')
    const selectedPlan = PLAN_OPTIONS.find((option) => option.code === planCode)
    await onChangePlan(selectedSubscriptionId, {
      plan_code: planCode,
      effective: planEffective,
      amount_minor: selectedPlan?.amount,
      plan_name: selectedPlan?.label,
      billing_cycle: selectedPlan?.cycle,
    })
  }

  const submitCancel = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!selectedSubscriptionId || !canWrite) return
    setSubscribeError('')
    await onCancel(selectedSubscriptionId, {
      immediate: cancelImmediate,
      reason: cancelReason.trim(),
    })
  }

  const submitTaxQuote = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const subtotal = Number(taxSubtotal)
    if (!Number.isInteger(subtotal) || subtotal < 0) {
      setTaxFormError('计税金额必须是非负整数最小货币单位。')
      return
    }
    if (!taxRegion || !taxCategory || !taxCurrency) {
      setTaxFormError('请选择地区、商品类别与币种。')
      return
    }
    setTaxFormError('')
    const body: Record<string, unknown> = {
      region: taxRegion,
      category: taxCategory,
      subtotal_minor: subtotal,
      currency: taxCurrency,
    }
    if (taxAsOf.trim()) {
      const parsed = new Date(taxAsOf)
      if (Number.isNaN(parsed.getTime())) {
        setTaxFormError('生效时间不是有效日期时间。')
        return
      }
      body.as_of = parsed.toISOString()
    }
    await onQuoteTax(body)
  }

  return (
    <div className="tab-stack">
      <div className="metrics-grid metrics-grid-4">
        <MetricCard
          label="订阅记录"
          value={subscriptions.length}
          hint={`${activeSubs} 个处于活跃或服务周期`}
          icon={<Layers3 size={18} />}
          tone="info"
        />
        <MetricCard
          label="催收 / 续费异常"
          value={pastDueSubs}
          hint="3DS、临时拒付与催收重试"
          icon={<RefreshCw size={18} />}
          tone={pastDueSubs > 0 ? 'warning' : 'success'}
        />
        <MetricCard
          label="税费行项与账单快照"
          value={taxLines.length}
          hint={invoiceCount ? `${invoiceCount} 张账单 · 历史不重算` : '等待税费计算数据'}
          icon={<Calculator size={18} />}
          tone="teal"
        />
        <MetricCard
          label="税费规则版本"
          value={taxRules.length || '--'}
          hint={taxTotal !== undefined ? `已计算税额 ${formatMinor(taxTotal, 'USD')}` : `${taxRules.length ? '按地区、类别与生效日期' : '规则明细未返回'}`}
          icon={<ShieldCheck size={18} />}
          tone="violet"
        />
      </div>

      {subscriptionsError && (
        <ErrorBlock title="订阅数据读取失败" message={subscriptionsError} onRetry={onRetry} />
      )}
      {taxesError && <ErrorBlock title="税费数据读取失败" message={taxesError} onRetry={onRetry} />}

      <Panel>
        <PanelHeader
          eyebrow="SUBSCRIPTIONS & BILLING"
          title="订阅、账单与催收状态"
          description="套餐、周期、支付尝试、履约权益与催收状态分别记录；同一账期只产生一个有效催收流程。"
          actions={
            <SearchInput
              value={subscriptionSearch}
              onChange={setSubscriptionSearch}
              placeholder="搜索客户、订阅、套餐或状态…"
              label="搜索订阅"
            />
          }
        />
        {!subscriptions.length ? (
          <EmptyState
            title="暂无订阅记录"
            description={subscriptionsError ? '无法从后端读取订阅列表。' : '启动订阅相关场景后，将在此显示套餐与续费状态。'}
            icon={<BadgeDollarSign size={22} />}
          />
        ) : (
          <div className="table-scroll">
            <table className="data-table dense-table">
              <thead>
                <tr>
                  <th>订阅 / 客户</th>
                  <th>套餐</th>
                  <th>状态</th>
                  <th>账期</th>
                  <th className="align-right">周期金额</th>
                  <th>下次续费</th>
                  <th>催收 / 权益</th>
                  <th className="align-right">操作</th>
                </tr>
              </thead>
              <tbody>
                {filteredSubscriptions.map((sub, index) => {
                  const currency = currencyOf(sub)
                  const customer = pickRecord(sub, ['customer'])
                  const amount = pickNumber(sub, ['amount_minor', 'recurring_amount_minor', 'price_minor', 'total_minor'])
                  const status = pickText(sub, ['status', 'state'], '--')
                  const cancelAtPeriodEnd = sub.cancel_at_period_end === true
                  const subscriptionId = pickText(sub, ['subscription_id', 'id'], `sub-${index}`)
                  const selected = subscriptionId === selectedSubscriptionId
                  return (
                    <tr
                      key={subscriptionId}
                      className={`${selected ? 'is-selected ' : ''}clickable-row`}
                      onClick={() => setSelectedId(subscriptionId)}
                    >
                      <td>
                        <div className="table-primary mono">{pickText(sub, ['subscription_id', 'id'], '--')}</div>
                        <div className="table-secondary">
                          {pickText(sub, ['customer_name', 'customer_email'], '') || pickText(customer, ['name', 'email'], '--')}
                          {pickText(sub, ['customer_email'], '') ? ` · ${pickText(sub, ['customer_email'], '')}` : ''}
                        </div>
                      </td>
                      <td>
                        <div className="table-primary">{pickText(sub, ['plan_name', 'plan', 'product_name', 'tier'], '--')}</div>
                        <div className="table-secondary">{pickText(sub, ['billing_cycle', 'interval', 'period', 'billing_period'], '--')}</div>
                      </td>
                      <td><StatusBadge status={status} /></td>
                      <td>
                        <div>{formatDate(firstDefined(sub.current_period_start, sub.period_start, sub.started_at))}</div>
                        <div className="table-secondary">至 {formatDate(firstDefined(sub.current_period_end, sub.period_end, sub.expires_at))}</div>
                      </td>
                      <td className="align-right mono">
                        {amount !== undefined ? formatMinor(amount, currency) : '--'}
                      </td>
                      <td className="tabular">
                        <div><CalendarClock size={13} className="inline-icon" /> {formatDate(firstDefined(sub.next_billing_at, sub.renews_at, sub.current_period_end))}</div>
                        {cancelAtPeriodEnd && <div className="table-secondary">到期取消</div>}
                      </td>
                      <td>
                        <div className="stacked-badges">
                          {pickText(sub, ['dunning_status', 'collection_status', 'retry_status'], '') && (
                            <StatusBadge status={pickText(sub, ['dunning_status', 'collection_status', 'retry_status'])} subtle />
                          )}
                          {pickText(sub, ['entitlement_status', 'entitlement', 'fulfillment_status'], '') ? (
                            <StatusBadge status={pickText(sub, ['entitlement_status', 'entitlement', 'fulfillment_status'])} label={`权益 ${pickText(sub, ['entitlement_status', 'entitlement', 'fulfillment_status'])}`} subtle />
                          ) : null}
                          {pickNumber(sub, ['retry_count', 'attempt_count', 'dunning_attempts']) ? (
                            <span className="mini-chip">重试 {pickNumber(sub, ['retry_count', 'attempt_count', 'dunning_attempts'])}</span>
                          ) : null}
                          {!pickText(sub, ['dunning_status', 'entitlement_status'], '') && !pickNumber(sub, ['retry_count']) ? '--' : null}
                        </div>
                      </td>
                      <td className="align-right">
                        <Button
                          variant={selected ? 'secondary' : 'ghost'}
                          size="sm"
                          icon={<SlidersHorizontal size={13} />}
                          onClick={(event) => {
                            event.stopPropagation()
                            setSelectedId(subscriptionId)
                          }}
                        >
                          {selected ? '已选择' : '操作'}
                        </Button>
                      </td>
                    </tr>
                  )
                })}
                {filteredSubscriptions.length === 0 && (
                  <tr><td colSpan={8}><div className="table-empty">没有匹配“{subscriptionSearch}”的订阅记录。</div></td></tr>
                )}
              </tbody>
            </table>
          </div>
        )}
        {selectedSubscription && (
          <div className="subscription-action-shell">
            <div className="selected-detail-head">
              <div>
                <span className="eyebrow">SELECTED SUBSCRIPTION</span>
                <h3 className="mono">
                  {selectedSubscriptionId} · {pickText(selectedSubscription, ['plan_name', 'plan'], '--')}
                </h3>
              </div>
              <StatusBadge status={pickText(selectedSubscription, ['status', 'state'], '--')} />
            </div>
            {!canWrite && (
              <InlineNotice tone="warning" title="当前角色不可修改订阅">
                只有运营专员与风控/财务复核人可续费、催收重试、变更套餐或取消订阅；当前账号可查看账期、权益与税费快照。
              </InlineNotice>
            )}
            {subscribeError && <span className="field-error" role="alert">{subscribeError}</span>}
            {(Object.keys(pendingPlanChange).length > 0 || Object.keys(cancellation).length > 0) && (
              <div className="subscription-pending-strip">
                {Object.keys(pendingPlanChange).length > 0 && (
                  <span className="mini-chip">
                    待生效套餐 {pickText(pendingPlanChange, ['plan_name', 'plan_code'], '--')} · {formatDateTime(pendingPlanChange.effective_at)}
                  </span>
                )}
                {Object.keys(cancellation).length > 0 && (
                  <span className="mini-chip">
                    {cancellation.immediate === true ? '已立即取消' : '已设置到期取消'} · {pickText(cancellation, ['reason'], '无原因')}
                  </span>
                )}
              </div>
            )}
            <div className="finance-action-grid">
              <div className="finance-action-card">
                <div className="finance-action-head">
                  <div>
                    <span className="eyebrow">RENEWAL & DUNNING</span>
                    <h4><RefreshCw size={15} /> 续费与催收重试</h4>
                  </div>
                  <span className="mini-chip">{pickText(selectedSubscription, ['dunning_status'], '—')}</span>
                </div>
                <div className="finance-form-grid single-column">
                  <label className="field-group finance-field">
                    <span>续费模拟分支</span>
                    <select
                      value={renewFault}
                      onChange={(event) => {
                        setRenewFault(event.target.value)
                        setSubscribeError('')
                      }}
                      disabled={!canWrite || Boolean(busy)}
                    >
                      <option value="none">正常续费</option>
                      <option value="3ds">3DS / SCA 待认证</option>
                      <option value="temporary_error">临时失败并进入催收</option>
                      <option value="provider_permanent_decline">永久拒付并暂停自动重试</option>
                    </select>
                    <small className="field-hint">
                      EU / EUR 订阅无论选择何种分支，都会按地区政策进入 3DS 验证。
                    </small>
                  </label>
                </div>
                <div className="finance-action-foot finance-action-foot-wrap">
                  <span className="finance-action-note">
                    3DS 待验证或永久拒付不允许系统自动催收重试。
                  </span>
                  <div className="finance-button-row">
                    <Button
                      variant="secondary"
                      icon={<RotateCcw size={14} />}
                      loading={busy === `sub-retry:${selectedSubscriptionId}`}
                      disabled={!canWrite || !selectedIsPastDue || (Boolean(busy) && busy !== `sub-retry:${selectedSubscriptionId}`)}
                      onClick={() => void submitRetry()}
                      title={!selectedIsPastDue ? '仅 past_due 订阅需要催收重试' : undefined}
                    >
                      催收重试
                    </Button>
                    <Button
                      variant="primary"
                      icon={<Play size={14} />}
                      loading={busy === `sub-renew:${selectedSubscriptionId}`}
                      disabled={!canWrite || (Boolean(busy) && busy !== `sub-renew:${selectedSubscriptionId}`)}
                      onClick={() => void submitRenew()}
                    >
                      执行续费
                    </Button>
                  </div>
                </div>
              </div>

              <form className="finance-action-card" onSubmit={(event) => void submitPlanChange(event)}>
                <div className="finance-action-head">
                  <div>
                    <span className="eyebrow">PLAN CHANGE</span>
                    <h4><SlidersHorizontal size={15} /> 升级 / 降级与按比例计费</h4>
                  </div>
                  <span className="mini-chip">{pickText(selectedSubscription, ['billing_cycle'], '--')}</span>
                </div>
                <div className="finance-form-grid">
                  <label className="field-group finance-field finance-field-wide">
                    <span>目标套餐</span>
                    <select
                      value={planCode}
                      onChange={(event) => setPlanCode(event.target.value)}
                      disabled={!canWrite || Boolean(busy)}
                    >
                      {PLAN_OPTIONS.map((plan) => (
                        <option value={plan.code} key={plan.code}>
                          {plan.label} · {formatMinor(plan.amount, currencyOf(selectedSubscription))} / {plan.cycle}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="field-group finance-field finance-field-wide">
                    <span>生效方式</span>
                    <select
                      value={planEffective}
                      onChange={(event) => setPlanEffective(event.target.value)}
                      disabled={!canWrite || Boolean(busy)}
                    >
                      <option value="immediate">立即生效（按剩余周期计费/贷项）</option>
                      <option value="period_end">当前账期结束后生效</option>
                    </select>
                  </label>
                </div>
                <div className="finance-action-foot">
                  <span className="finance-action-note">
                    立即生效会保存比例计算快照；历史账单不会被重算。
                  </span>
                  <Button
                    type="submit"
                    variant="secondary"
                    icon={<Send size={14} />}
                    loading={busy === `sub-plan:${selectedSubscriptionId}`}
                    disabled={!canWrite || (Boolean(busy) && busy !== `sub-plan:${selectedSubscriptionId}`)}
                  >
                    变更套餐
                  </Button>
                </div>
              </form>

              <form className="finance-action-card" onSubmit={(event) => void submitCancel(event)}>
                <div className="finance-action-head">
                  <div>
                    <span className="eyebrow">CANCELLATION</span>
                    <h4><XCircle size={15} /> 到期取消 / 立即取消</h4>
                  </div>
                  <span className="mini-chip">{selectedSubscription.cancel_at_period_end === true ? '已登记取消' : '未取消'}</span>
                </div>
                <div className="finance-form-grid single-column">
                  <label className="finance-check-row">
                    <input
                      type="checkbox"
                      checked={cancelImmediate}
                      onChange={(event) => setCancelImmediate(event.target.checked)}
                      disabled={!canWrite || Boolean(busy)}
                    />
                    <span>
                      <strong>立即取消</strong>：立即停止权益并把当前周期结束时间更新为当前时间；不勾选则到期取消。
                    </span>
                  </label>
                  <label className="field-group finance-field">
                    <span>取消原因（选填）</span>
                    <input
                      type="text"
                      maxLength={500}
                      value={cancelReason}
                      onChange={(event) => setCancelReason(event.target.value)}
                      disabled={!canWrite || Boolean(busy)}
                      placeholder="例如：客户确认不再续费"
                    />
                  </label>
                </div>
                <div className="finance-action-foot">
                  <span className="finance-action-note">取消会停止该订阅的自动催收并写入审计记录。</span>
                  <Button
                    type="submit"
                    variant="danger-quiet"
                    icon={<XCircle size={14} />}
                    loading={busy === `sub-cancel:${selectedSubscriptionId}`}
                    disabled={!canWrite || (Boolean(busy) && busy !== `sub-cancel:${selectedSubscriptionId}`)}
                  >
                    {cancelImmediate ? '确认立即取消' : '设置到期取消'}
                  </Button>
                </div>
              </form>
            </div>
          </div>
        )}
      </Panel>

      <Panel>
        <PanelHeader
          eyebrow="TAX SNAPSHOTS"
          title="税费行项与规则快照"
          description="按账单地区、商品类别、币种与生效日期计算，保存税率、规则版本和舍入快照；历史账单不重算。"
          actions={
            <SearchInput
              value={taxSearch}
              onChange={setTaxSearch}
              placeholder="搜索账单、地区、规则或币种…"
              label="搜索税费"
            />
          }
        />
        <form className="finance-action-card tax-quote-card" onSubmit={(event) => void submitTaxQuote(event)}>
          <div className="finance-action-head">
            <div>
              <span className="eyebrow">TAX QUOTE SIMULATOR</span>
              <h4><Calculator size={15} /> 税费试算（只计算，不提交申报）</h4>
            </div>
            <span className="mini-chip"><ShieldCheck size={12} /> 规则版本与舍入快照</span>
          </div>
          <div className="finance-form-grid tax-quote-fields">
            <label className="field-group finance-field">
              <span>账单地区</span>
              <select
                value={taxRegion}
                onChange={(event) => {
                  setTaxRegion(event.target.value)
                  setTaxFormError('')
                }}
                disabled={Boolean(busy)}
              >
                {(supportedRegions.length ? supportedRegions : ['US', 'EU', 'FR']).map((region) => (
                  <option value={region} key={region}>{region}</option>
                ))}
              </select>
            </label>
            <label className="field-group finance-field">
              <span>商品类别</span>
              <select
                value={taxCategory}
                onChange={(event) => {
                  setTaxCategory(event.target.value)
                  setTaxFormError('')
                }}
                disabled={Boolean(busy)}
              >
                {(supportedCategories.length
                  ? supportedCategories
                  : ['saas', 'digital_goods', 'export_digital', 'financial_services']
                ).map((category) => (
                  <option value={category} key={category}>{category}</option>
                ))}
              </select>
            </label>
            <label className="field-group finance-field">
              <span>币种</span>
              <select
                value={taxCurrency}
                onChange={(event) => {
                  setTaxCurrency(event.target.value)
                  setTaxFormError('')
                }}
                disabled={Boolean(busy)}
              >
                {(supportedTaxCurrencies.length ? supportedTaxCurrencies : ['USD', 'EUR']).map((currency) => (
                  <option value={currency} key={currency}>{currency}</option>
                ))}
              </select>
            </label>
            <label className="field-group finance-field">
              <span>计税基数（最小货币单位）</span>
              <input
                type="number"
                min={0}
                step={1}
                value={taxSubtotal}
                onChange={(event) => {
                  setTaxSubtotal(event.target.value)
                  setTaxFormError('')
                }}
                disabled={Boolean(busy)}
              />
            </label>
            <label className="field-group finance-field finance-field-wide">
              <span>规则生效时点（选填，按 Asia/Shanghai 本地输入）</span>
              <input
                type="datetime-local"
                value={taxAsOf}
                onChange={(event) => {
                  setTaxAsOf(event.target.value)
                  setTaxFormError('')
                }}
                disabled={Boolean(busy)}
              />
              <small className="field-hint">留空使用当前时间；可输入历史时点验证 v2025.1 与 v2026.1 版本选择。</small>
            </label>
          </div>
          {taxFormError && <span className="field-error" role="alert">{taxFormError}</span>}
          <div className="finance-action-foot">
            <span className="finance-action-note">
              仅做本地确定性税费试算，不生成账单、不提交真实税务申报。
            </span>
            <Button
              type="submit"
              variant="teal"
              icon={<Calculator size={14} />}
              loading={busy === 'tax-quote'}
              disabled={Boolean(busy) && busy !== 'tax-quote'}
            >
              试算税费
            </Button>
          </div>
          {taxQuote && (
            <div className="tax-quote-result">
              <div className="tax-quote-result-head">
                <div>
                  <span className="eyebrow">DETERMINISTIC QUOTE</span>
                  <strong>
                    {pickText(taxQuote, ['region'], '--')} · {pickText(taxQuote, ['category'], '--')} ·{' '}
                    {pickText(taxQuote, ['currency'], '--')}
                  </strong>
                </div>
                <StatusBadge status="SUCCESS" label="试算完成" tone="teal" subtle />
              </div>
              <div className="tax-quote-equation">
                <div>
                  <span>计税基数</span>
                  <strong className="mono">
                    {formatMinor(pickNumber(taxQuote, ['subtotal_minor']) ?? 0, pickText(taxQuote, ['currency'], 'USD'))}
                  </strong>
                </div>
                <ArrowRight size={16} />
                <div>
                  <span>税额 · {taxRateText(taxQuote)}</span>
                  <strong className="mono">
                    {formatMinor(pickNumber(taxQuote, ['tax_minor']) ?? 0, pickText(taxQuote, ['currency'], 'USD'))}
                  </strong>
                </div>
                <ArrowRight size={16} />
                <div className="tax-quote-total">
                  <span>含税合计</span>
                  <strong className="mono">
                    {formatMinor(pickNumber(taxQuote, ['total_minor']) ?? 0, pickText(taxQuote, ['currency'], 'USD'))}
                  </strong>
                </div>
              </div>
              <dl className="route-preview-kv">
                <KeyValue label="规则名称">{pickText(taxQuote, ['rule_name'], '--')}</KeyValue>
                <KeyValue label="规则版本" mono>{pickText(taxQuote, ['rule_version', 'version'], '--')}</KeyValue>
                <KeyValue label="舍入模式">{pickText(taxQuote, ['rounding_mode'], '--')}</KeyValue>
                <KeyValue label="计算式" mono>{pickText(taxQuote, ['calculation'], '--')}</KeyValue>
                <KeyValue label="生效窗口">
                  {formatDate(taxQuote.effective_from)} 至 {taxQuote.effective_to ? formatDate(taxQuote.effective_to) : '长期有效'}
                </KeyValue>
                <KeyValue label="真实申报">
                  {taxQuote.tax_filing_submitted === true ? '是' : '否（本地模拟）'}
                </KeyValue>
              </dl>
            </div>
          )}
        </form>
        {!taxLines.length && !taxRules.length ? (
          <EmptyState
            title="暂无税费记录"
            description={taxesError ? '税费接口读取失败。' : '生成账单或运行税费场景后，将显示税率、税额与规则快照。'}
            icon={<FileText size={22} />}
          />
        ) : (
          <div className="finance-subgrid">
            {taxLines.length > 0 && (
              <div className="table-scroll">
                <table className="data-table dense-table">
                  <thead>
                    <tr>
                      <th>账单 / 行项</th>
                      <th>地区与类别</th>
                      <th>税率</th>
                      <th className="align-right">计税基数</th>
                      <th className="align-right">税额</th>
                      <th>规则版本</th>
                      <th>生效 / 舍入</th>
                      <th>快照</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredTaxLines.map((line, index) => {
                      const currency = pickText(
                        line,
                        ['currency', 'currency_code'],
                        currencyOf(line),
                      ).toUpperCase()
                      const rate = taxRateText(line)
                      const taxable = pickNumber(line, ['taxable_amount_minor', 'taxable_minor', 'base_amount_minor', 'subtotal_minor', 'amount_minor'])
                      const taxAmount = pickNumber(line, ['tax_amount_minor', 'tax_minor', 'total_tax_minor'])
                      const snapshot = pickRecord(line, ['snapshot', 'tax_snapshot', 'calculation_snapshot'])
                      const hasSnapshot =
                        Object.keys(snapshot).length > 0 ||
                        line.snapshot_saved === true ||
                        line.snapshot_version !== undefined ||
                        line.snapshot_immutable === true
                      return (
                        <tr key={pickText(line, ['id', 'tax_line_id', 'line_id'], `tax-${index}`)}>
                          <td>
                            <div className="table-primary mono">{pickText(line, ['invoice_id', 'bill_id', 'order_id', 'id'], '--')}</div>
                            <div className="table-secondary">{pickText(line, ['description', 'product_name', 'line_description', 'category'], '--')}</div>
                          </td>
                          <td>
                            <div>{pickText(line, ['region', 'country', 'jurisdiction', 'billing_country'], '--')}</div>
                            <div className="table-secondary">{pickText(line, ['category', 'product_category', 'tax_category', 'product_type'], '--')}</div>
                          </td>
                          <td className="mono">{rate}</td>
                          <td className="align-right mono">{taxable !== undefined ? formatMinor(taxable, currency) : '--'}</td>
                          <td className="align-right mono">{taxAmount !== undefined ? formatMinor(taxAmount, currency) : '--'}</td>
                          <td><code>{pickText(line, ['rule_version', 'tax_rule_version', 'version'], '--')}</code></td>
                          <td>
                            <div>{formatDate(taxSnapshotValue(line, ['effective_date', 'effective_from', 'as_of']))}</div>
                            <div className="table-secondary">{pickText(line, ['rounding_mode', 'rounding', 'rounding_rule'], '--')}</div>
                          </td>
                          <td>
                            <StatusBadge
                              status={hasSnapshot ? 'SUCCESS' : 'UNVERIFIED'}
                              label={hasSnapshot ? '已保存快照' : '缺少快照'}
                              subtle
                            />
                          </td>
                        </tr>
                      )
                    })}
                    {filteredTaxLines.length === 0 && (
                      <tr><td colSpan={8}><div className="table-empty">没有匹配当前搜索条件的税费行项。</div></td></tr>
                    )}
                  </tbody>
                </table>
              </div>
            )}

            {taxRules.length > 0 && (
              <div className="tax-rule-list">
                <div className="subsection-head">
                  <div>
                    <div className="eyebrow">RATE REGISTRY</div>
                    <h3>已登记税费规则</h3>
                  </div>
                  <span className="count-pill">{taxRules.length} 条</span>
                </div>
                <div className="tax-rule-grid">
                  {taxRules.map((rule, index) => (
                    <article className="tax-rule-card" key={pickText(rule, ['id', 'rule_id', 'key'], `rule-${index}`)}>
                      <div className="tax-rule-head">
                        <div>
                          <strong>{pickText(rule, ['name', 'rule_name', 'category', 'label'], `规则 ${index + 1}`)}</strong>
                          <code>{pickText(rule, ['rule_version', 'version', 'id'], '--')}</code>
                        </div>
                        <StatusBadge status={pickText(rule, ['status', 'state'], 'active')} subtle />
                      </div>
                      <dl className="mini-kv-grid">
                        <div><dt>地区</dt><dd>{pickText(rule, ['region', 'country', 'jurisdiction'], '--')}</dd></div>
                        <div><dt>类别</dt><dd>{pickText(rule, ['category', 'product_category', 'product_type'], '--')}</dd></div>
                        <div><dt>税率</dt><dd className="mono">{taxRateText(rule)}</dd></div>
                        <div><dt>币种</dt><dd>{pickText(rule, ['currency', 'currency_code'], '--')}</dd></div>
                        <div><dt>生效</dt><dd>{formatDate(firstDefined(rule.effective_date, rule.effective_from))}</dd></div>
                        <div><dt>舍入</dt><dd>{pickText(rule, ['rounding_mode', 'rounding'], '--')}</dd></div>
                      </dl>
                    </article>
                  ))}
                </div>
              </div>
            )}
          </div>
        )}
      </Panel>
    </div>
  )
}
