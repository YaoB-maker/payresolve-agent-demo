import {
  ArrowDownToLine,
  ArrowRight,
  BadgeCheck,
  Banknote,
  CheckCircle2,
  CircleDollarSign,
  CreditCard,
  FlaskConical,
  Landmark,
  Network,
  Play,
  RefreshCw,
  Route,
  Send,
  ShieldAlert,
  Split,
  XCircle,
} from 'lucide-react'
import { useEffect, useMemo, useState, type FormEvent } from 'react'
import { asRecord, firstDefined, isRecord, type UnknownRecord } from '../../types'
import { formatDateTime, formatMinor, formatPercent } from '../../format'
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
  SelectField,
  StatusBadge,
} from '../ui'
import {
  countDistinct,
  currencyOf,
  extractList,
  pickArray,
  pickNumber,
  pickRecord,
  pickText,
  payloadRecord,
  stringifySummary,
} from './financeHelpers'

function authStatus(payment: UnknownRecord): string {
  const direct = pickText(
    payment,
    ['three_ds_status', '3ds_status', 'authentication_status', 'sca_status', '3ds_state'],
    '',
  )
  if (direct) return direct
  const nested = asRecord(payment.three_ds)
  return pickText(nested, ['state', 'status'], '')
}

function routeProvider(route: UnknownRecord): string {
  return pickText(
    route,
    ['selected_provider', 'chosen_provider', 'provider', 'selected', 'chosen'],
    '--',
  )
}

function routeCandidates(route: UnknownRecord): string[] {
  const candidates = pickArray(route, ['candidates', 'eligible_providers', 'provider_scores', 'alternatives'])
  return candidates.map((item) => {
    if (typeof item === 'string') return item
    const record = asRecord(item)
    const name = pickText(record, ['provider', 'name', 'key'], '')
    const score = pickNumber(record, ['score', 'total_score', 'rank'])
    return score !== undefined ? `${name} (${score.toFixed(3)})` : name
  }).filter(Boolean)
}

function newRefundKey(paymentId: string): string {
  const suffix =
    typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
      ? crypto.randomUUID().slice(0, 12)
      : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 7)}`
  return `ui-refund-${paymentId}-${suffix}`
}

export function PaymentsTab({
  paymentsPayload,
  orchestrationPayload,
  paymentsError,
  orchestrationError,
  onRetry,
  canOperate,
  canRoute,
  busy,
  onRefund,
  onThreeDS,
  onQueryRefund,
  onPreviewRoute,
  routePreview,
}: {
  paymentsPayload: unknown
  orchestrationPayload: unknown
  paymentsError?: string
  orchestrationError?: string
  onRetry: () => void
  canOperate: boolean
  canRoute: boolean
  busy: string
  onRefund: (paymentId: string, body: Record<string, unknown>) => Promise<boolean>
  onThreeDS: (paymentId: string, body: Record<string, unknown>) => Promise<boolean>
  onQueryRefund: (refundId: string) => Promise<boolean>
  onPreviewRoute: (body: Record<string, unknown>) => Promise<boolean>
  routePreview: UnknownRecord | null
}) {
  const [search, setSearch] = useState('')
  const [statusFilter, setStatusFilter] = useState('all')
  const [selectedId, setSelectedId] = useState('')
  const [refundAmount, setRefundAmount] = useState('')
  const [refundReason, setRefundReason] = useState('')
  const [refundFee, setRefundFee] = useState('0')
  const [refundFeeBearer, setRefundFeeBearer] = useState('merchant')
  const [refundKey, setRefundKey] = useState('')
  const [refundCaseId, setRefundCaseId] = useState('')
  const [refundError, setRefundError] = useState('')
  const [threeDsOutcome, setThreeDsOutcome] = useState('success')
  const [threeDsEventId, setThreeDsEventId] = useState('')
  const [threeDsError, setThreeDsError] = useState('')
  const [routeRegion, setRouteRegion] = useState('EU')
  const [routeCurrency, setRouteCurrency] = useState('EUR')
  const [routeRisk, setRouteRisk] = useState('low')
  const [routeAmount, setRouteAmount] = useState('18750')
  const [routePreviewError, setRoutePreviewError] = useState('')

  const payments = useMemo(() => extractList(paymentsPayload, ['payments', 'transactions']), [paymentsPayload])
  const refunds = useMemo(() => {
    const direct = extractList(paymentsPayload, ['refunds'])
    if (direct.length > 0) return direct
    return payments.flatMap((payment) =>
      Array.isArray(payment.refunds)
        ? payment.refunds.filter(isRecord).map((refund) => asRecord(refund))
        : [],
    )
  }, [payments, paymentsPayload])
  const orchestrationRoot = useMemo(() => payloadRecord(orchestrationPayload), [orchestrationPayload])
  const routes = useMemo<UnknownRecord[]>(() => {
    const direct = extractList(orchestrationPayload, ['routes', 'routing_decisions', 'route_snapshots', 'decisions'])
    if (direct.length) return direct
    if (isRecord(orchestrationRoot.routes)) {
      return Object.entries(orchestrationRoot.routes)
        .filter(([, value]) => isRecord(value))
        .map(([key, value]) => ({ route_id: key, ...asRecord(value) }))
    }
    return []
  }, [orchestrationPayload, orchestrationRoot])
  const acquiringRecords = useMemo(
    () => extractList(orchestrationPayload, ['acquiring_records', 'acquisitions', 'acquirers', 'acquirer_records', 'cross_border']),
    [orchestrationPayload],
  )
  const providerHealth = useMemo<UnknownRecord[]>(() => {
    const direct = extractList(orchestrationPayload, [
      'provider_health',
      'health',
      'routing_health',
      'health_scores',
    ])
    if (direct.length) return direct
    return extractList(orchestrationPayload, ['providers']).map((provider) => {
      const runtime = asRecord(provider.runtime_health)
      const errorRate = pickNumber(runtime, ['error_rate'])
      return {
        provider: pickText(provider, ['display_name', 'name', 'key', 'provider'], '--'),
        status: pickText(runtime, ['status'], pickText(provider, ['channel_health', 'status'], '--')),
        success_rate: errorRate !== undefined ? Math.max(0, 1 - errorRate) : undefined,
        latency_ms: pickNumber(runtime, ['latency_ms']),
        reason: pickText(runtime, ['reason'], ''),
      }
    })
  }, [orchestrationPayload])

  const statuses = useMemo(() => {
    const set = new Set<string>()
    payments.forEach((payment) => {
      const status = pickText(payment, ['status', 'state'], '')
      if (status) set.add(status)
    })
    return Array.from(set)
  }, [payments])

  const filteredPayments = useMemo(() => {
    const keyword = search.trim().toLowerCase()
    return payments.filter((payment) => {
      const status = pickText(payment, ['status', 'state'], '')
      if (statusFilter !== 'all' && status !== statusFilter) return false
      if (!keyword) return true
      return JSON.stringify(payment).toLowerCase().includes(keyword)
    })
  }, [payments, search, statusFilter])

  const selectedPayment =
    payments.find((payment) => pickText(payment, ['id', 'payment_id'], '') === selectedId) ??
    filteredPayments[0] ??
    payments[0] ??
    null
  const selectedPaymentId = selectedPayment ? pickText(selectedPayment, ['id', 'payment_id'], '') : ''
  const selectedRefundable = selectedPayment ? pickNumber(selectedPayment, ['refundable_minor']) : undefined
  const selectedPaymentStatus = selectedPayment ? pickText(selectedPayment, ['status', 'state'], '').toLowerCase() : ''
  const selectedAuthStatus = selectedPayment ? authStatus(selectedPayment).toLowerCase() : ''
  const selectedCanRefund =
    Boolean(selectedPayment) &&
    /captured|succeeded/.test(selectedPaymentStatus) &&
    (selectedRefundable ?? 0) > 0
  const selectedNeeds3DS = /requires_action|challenge/.test(selectedAuthStatus)
  const selectedRefunds = useMemo(
    () =>
      refunds.filter(
        (refund) => pickText(refund, ['payment_id'], '') === selectedPaymentId,
      ),
    [refunds, selectedPaymentId],
  )

  useEffect(() => {
    if (!selectedPaymentId) return
    const refundable = selectedRefundable ?? 0
    setRefundAmount(refundable > 0 ? String(refundable) : '')
    setRefundReason('')
    setRefundFee('0')
    setRefundFeeBearer('merchant')
    setRefundKey(newRefundKey(selectedPaymentId))
    setRefundCaseId('')
    setRefundError('')
    setThreeDsOutcome('success')
    setThreeDsEventId('')
    setThreeDsError('')
  }, [selectedPaymentId, selectedRefundable])

  const capturedCount = payments.filter((payment) => /captured|succeeded|settled/i.test(pickText(payment, ['status', 'state'], ''))).length
  const requires3dsCount = payments.filter((payment) => /requires_action|challenge|3ds|sca|pending_authentication/i.test(authStatus(payment))).length
  const failedCount = payments.filter((payment) => /failed|declined|error/i.test(pickText(payment, ['status', 'state'], ''))).length
  const currencies = countDistinct(payments, ['currency', 'currency_code', 'presentment_currency'])
  const blockedSwitch = routes.filter((route) =>
    /unknown|blocked|query|manual/i.test(
      `${pickText(route, ['result_unknown', 'unknown_outcome', 'status'], '')} ${pickText(route, ['fallback_status', 'switch_policy', 'reason'], '')}`,
    ),
  ).length

  const submitRefund = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!selectedPayment) return
    const currency = currencyOf(selectedPayment)
    const amount = Number(refundAmount)
    const fee = Number(refundFee || 0)
    if (!Number.isInteger(amount) || amount <= 0) {
      setRefundError('退款金额必须是大于 0 的整数最小货币单位。')
      return
    }
    if (selectedRefundable !== undefined && amount > selectedRefundable) {
      setRefundError(`退款金额不能超过当前可退额度 ${selectedRefundable} ${currency}。`)
      return
    }
    if (!Number.isInteger(fee) || fee < 0 || fee > amount) {
      setRefundError('退款手续费必须是 0 到退款金额之间的整数最小货币单位。')
      return
    }
    if (!refundReason.trim()) {
      setRefundError('请填写退款原因。')
      return
    }
    if (!refundKey.trim()) {
      setRefundError('请填写或生成唯一幂等键。')
      return
    }
    setRefundError('')
    const body: Record<string, unknown> = {
      amount_minor: amount,
      currency,
      reason: refundReason.trim(),
      fee_minor: fee,
      fee_bearer: refundFeeBearer,
      idempotency_key: refundKey.trim(),
    }
    if (refundCaseId.trim()) body.case_id = refundCaseId.trim()
    await onRefund(selectedPaymentId, body)
  }

  const submitThreeDS = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!selectedPayment) return
    if (!selectedNeeds3DS) {
      setThreeDsError('当前支付不处于 3DS / SCA 待验证状态。')
      return
    }
    setThreeDsError('')
    const body: Record<string, unknown> = { outcome: threeDsOutcome }
    if (threeDsEventId.trim()) body.event_id = threeDsEventId.trim()
    await onThreeDS(selectedPaymentId, body)
  }

  const submitRoutePreview = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const amount = Number(routeAmount)
    if (!routeRegion.trim() || !routeCurrency.trim()) {
      setRoutePreviewError('请填写地区和币种。')
      return
    }
    if (!Number.isInteger(amount) || amount < 0) {
      setRoutePreviewError('金额必须是非负整数最小货币单位。')
      return
    }
    setRoutePreviewError('')
    await onPreviewRoute({
      region: routeRegion.trim().toUpperCase(),
      currency: routeCurrency.trim().toUpperCase(),
      risk_level: routeRisk,
      amount_minor: amount,
    })
  }

  return (
    <div className="tab-stack">
      <div className="metrics-grid metrics-grid-4">
        <MetricCard
          label="支付尝试"
          value={payments.length}
          hint={`${capturedCount} 笔成功捕获 · ${failedCount} 笔失败或拒绝`}
          icon={<CreditCard size={18} />}
          tone="info"
        />
        <MetricCard
          label="3DS / SCA 待验证"
          value={requires3dsCount}
          hint="验证成功前不得捕获"
          icon={<ShieldAlert size={18} />}
          tone={requires3dsCount > 0 ? 'warning' : 'success'}
        />
        <MetricCard
          label="支付币种 / 路由快照"
          value={`${currencies} / ${routes.length}`}
          hint="支付币、结算币与报告币分离"
          icon={<Route size={18} />}
          tone="teal"
        />
        <MetricCard
          label="未知结果保护"
          value={blockedSwitch || '0'}
          hint="结果未知时禁止切换渠道或直接重试"
          icon={<Network size={18} />}
          tone={blockedSwitch > 0 ? 'violet' : 'neutral'}
        />
      </div>

      {paymentsError && <ErrorBlock title="支付数据读取失败" message={paymentsError} onRetry={onRetry} />}
      {orchestrationError && <ErrorBlock title="编排与收单数据读取失败" message={orchestrationError} onRetry={onRetry} />}

      <Panel>
        <PanelHeader
          eyebrow="PAYMENTS & 3DS"
          title="支付尝试、3DS 与渠道结果"
          description="订单与支付尝试分别建模；未知结果保持处理中并先查询渠道，临时或永久拒付按标准化错误码分类。"
          actions={
            <div className="panel-filters">
              <SelectField label="按状态筛选" value={statusFilter} onChange={setStatusFilter} hideLabel>
                <option value="all">全部状态</option>
                {statuses.map((status) => <option value={status} key={status}>{status}</option>)}
              </SelectField>
              <SearchInput value={search} onChange={setSearch} placeholder="搜索支付、订单、渠道或币种…" label="搜索支付" />
            </div>
          }
        />
        {!payments.length ? (
          <EmptyState
            title="暂无支付记录"
            description={paymentsError ? '支付接口读取失败。' : '运行支付与订阅场景后，将在此显示支付尝试、3DS 与渠道结果。'}
            icon={<CircleDollarSign size={22} />}
          />
        ) : (
          <>
            <div className="table-scroll">
              <table className="data-table dense-table selectable-table">
                <thead>
                  <tr>
                    <th>支付 / 订单</th>
                    <th>客户</th>
                    <th>渠道</th>
                    <th className="align-right">金额</th>
                    <th>支付状态</th>
                    <th>3DS / SCA</th>
                    <th>收单与结算</th>
                    <th>时间</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredPayments.map((payment, index) => {
                    const id = pickText(payment, ['payment_id', 'id', 'attempt_id'], `payment-${index}`)
                    const currency = currencyOf(payment)
                    const amount = pickNumber(payment, ['amount_minor', 'captured_amount_minor', 'total_minor'])
                    const status = pickText(payment, ['status', 'state'], '--')
                    const auth = authStatus(payment) || 'not_applicable'
                    const settlementCurrency = pickText(payment, ['settlement_currency', 'settle_currency'], '')
                    const rate = pickNumber(payment, ['exchange_rate', 'fx_rate', 'rate'])
                    const fee = pickNumber(payment, ['fee_minor', 'processing_fee_minor'])
                    const selected = selectedPayment && id === pickText(selectedPayment, ['payment_id', 'id', 'attempt_id'])
                    return (
                      <tr
                        key={id}
                        className={`${selected ? 'is-selected ' : ''}clickable-row`}
                        aria-selected={Boolean(selected)}
                        onClick={() => setSelectedId(id)}
                      >
                        <td>
                          <div className="table-primary mono">{id}</div>
                          <div className="table-secondary mono">{pickText(payment, ['order_id', 'order'], '--')}</div>
                        </td>
                        <td>
                          <div>{pickText(payment, ['customer_name', 'customer_id'], '--')}</div>
                          <div className="table-secondary">{pickText(payment, ['customer_email', 'customer_id'], '')}</div>
                        </td>
                        <td>
                          <div>{pickText(payment, ['provider', 'channel', 'adapter'], '--')}</div>
                          <div className="table-secondary">
                            {pickText(payment, ['acquirer_name', 'acquirer', 'acquiring_entity'], '') ||
                              `收单 ${pickText(asRecord(payment.metadata), ['acquiring_id'], '--')}`}
                          </div>
                        </td>
                        <td className="align-right mono">
                          <div>{amount !== undefined ? formatMinor(amount, currency) : '--'}</div>
                          {pickNumber(payment, ['refunded_amount_minor', 'refunded_minor']) ? (
                            <div className="table-secondary">
                              已退 {formatMinor(pickNumber(payment, ['refunded_amount_minor', 'refunded_minor']), currency)}
                            </div>
                          ) : null}
                        </td>
                        <td><StatusBadge status={status} /></td>
                        <td>
                          {/requires_action|challenge|3ds|sca|pending_authentication|success|failed|abandoned|timeout/i.test(auth) ? (
                            <StatusBadge status={auth} />
                          ) : (
                            <span className="muted-copy">无需验证</span>
                          )}
                        </td>
                        <td>
                          <div>
                            {settlementCurrency
                              ? `${currency} → ${settlementCurrency}`
                              : `收单 ${pickText(asRecord(payment.metadata), ['acquiring_id'], pickText(payment, ['acquirer_name', 'acquirer'], '--'))}`}
                          </div>
                          <div className="table-secondary">
                            {rate !== undefined ? `汇率 ${rate}` : ''}
                            {rate !== undefined && fee !== undefined ? ' · ' : ''}
                            {fee !== undefined ? `费 ${formatMinor(fee, settlementCurrency || currency)}` : ''}
                            {rate === undefined && fee === undefined ? '结算快照未返回' : ''}
                          </div>
                        </td>
                        <td className="tabular text-muted">
                          {formatDateTime(firstDefined(payment.created_at, payment.attempted_at, payment.captured_at))}
                        </td>
                      </tr>
                    )
                  })}
                  {filteredPayments.length === 0 && (
                    <tr><td colSpan={8}><div className="table-empty">没有匹配当前筛选条件的支付记录。</div></td></tr>
                  )}
                </tbody>
              </table>
            </div>

            {selectedPayment && (
              <div className="selected-detail-strip">
                <div className="selected-detail-head">
                  <div>
                    <span className="eyebrow">SELECTED PAYMENT</span>
                    <h3 className="mono">{pickText(selectedPayment, ['payment_id', 'id', 'attempt_id'], '--')}</h3>
                  </div>
                  <StatusBadge status={pickText(selectedPayment, ['status', 'state'], '--')} />
                </div>
                <dl className="detail-strip-grid">
                  <KeyValue label="订单">{pickText(selectedPayment, ['order_id', 'order'], '--')}</KeyValue>
                  <KeyValue label="订阅">{pickText(selectedPayment, ['subscription_id', 'subscription'], '--')}</KeyValue>
                  <KeyValue label="渠道请求 ID" mono>{pickText(selectedPayment, ['provider_payment_id', 'channel_request_id', 'external_id'], '--')}</KeyValue>
                  <KeyValue label="收单主体">{pickText(selectedPayment, ['acquirer_name', 'acquirer', 'acquiring_entity'], '--')}</KeyValue>
                  <KeyValue label="卡组织">{pickText(selectedPayment, ['card_network', 'scheme', 'brand'], '--')}</KeyValue>
                  <KeyValue label="失败 / 标准化错误码">{pickText(selectedPayment, ['failure_code', 'error_code', 'standard_error_code'], '--')}</KeyValue>
                  <KeyValue label="追踪 ID" mono>{pickText(selectedPayment, ['trace_id'], '--')}</KeyValue>
                  <KeyValue label="退款占用">
                    {pickNumber(selectedPayment, [
                      'refunded_amount_minor',
                      'refund_reserved_minor',
                      'reserved_minor',
                      'refunded_minor',
                    ]) !== undefined
                      ? formatMinor(
                          pickNumber(selectedPayment, [
                            'refunded_amount_minor',
                            'refund_reserved_minor',
                            'reserved_minor',
                            'refunded_minor',
                          ]),
                          currencyOf(selectedPayment),
                        )
                      : '--'}
                  </KeyValue>
                  <KeyValue label="可退金额">
                    {pickNumber(selectedPayment, ['refundable_minor']) !== undefined
                      ? formatMinor(pickNumber(selectedPayment, ['refundable_minor']), currencyOf(selectedPayment))
                      : '--'}
                  </KeyValue>
                </dl>

                <div className="finance-action-grid">
                  <form className="finance-action-card" onSubmit={(event) => void submitRefund(event)}>
                    <div className="finance-action-head">
                      <div>
                        <span className="eyebrow">REFUND CONTROL</span>
                        <h4><ArrowDownToLine size={15} /> 发起退款</h4>
                      </div>
                      <StatusBadge status={selectedPaymentStatus || 'unknown'} subtle />
                    </div>
                    {!canOperate && (
                      <div className="readonly-note"><ShieldAlert size={13} /> 只有运营专员与风控/财务复核人可发起退款。</div>
                    )}
                    {canOperate && !selectedCanRefund && (
                      <InlineNotice tone="info">
                        当前支付没有可退额度。退款仅允许针对已捕获成功且仍有可退余额的支付。
                      </InlineNotice>
                    )}
                    <div className="finance-form-grid">
                      <label className="field-group finance-field">
                        <span>退款金额（最小货币单位 · {currencyOf(selectedPayment)}）</span>
                        <input
                          type="number"
                          min={1}
                          max={selectedRefundable || undefined}
                          step={1}
                          value={refundAmount}
                          onChange={(event) => {
                            setRefundAmount(event.target.value)
                            setRefundError('')
                          }}
                          disabled={!canOperate || !selectedCanRefund || Boolean(busy)}
                          placeholder="例如 1000"
                        />
                        <small className="field-hint">
                          原路退回；当前可退 {selectedRefundable !== undefined ? formatMinor(selectedRefundable, currencyOf(selectedPayment)) : '--'}
                        </small>
                      </label>
                      <label className="field-group finance-field">
                        <span>手续费（最小货币单位）</span>
                        <input
                          type="number"
                          min={0}
                          step={1}
                          value={refundFee}
                          onChange={(event) => {
                            setRefundFee(event.target.value)
                            setRefundError('')
                          }}
                          disabled={!canOperate || !selectedCanRefund || Boolean(busy)}
                        />
                      </label>
                      <label className="field-group finance-field">
                        <span>手续费承担方</span>
                        <select
                          value={refundFeeBearer}
                          onChange={(event) => setRefundFeeBearer(event.target.value)}
                          disabled={!canOperate || !selectedCanRefund || Boolean(busy)}
                        >
                          <option value="merchant">商户承担</option>
                          <option value="customer">客户承担</option>
                        </select>
                      </label>
                      <label className="field-group finance-field finance-field-wide">
                        <span>退款原因</span>
                        <input
                          type="text"
                          maxLength={240}
                          value={refundReason}
                          onChange={(event) => {
                            setRefundReason(event.target.value)
                            setRefundError('')
                          }}
                          disabled={!canOperate || !selectedCanRefund || Boolean(busy)}
                          placeholder="例如：客户投诉重复扣款，经核对仅退第二笔"
                        />
                      </label>
                      <label className="field-group finance-field finance-field-wide">
                        <span>幂等键（同一键重复提交不会重复退款）</span>
                        <div className="finance-inline-control">
                          <input
                            type="text"
                            maxLength={200}
                            value={refundKey}
                            onChange={(event) => setRefundKey(event.target.value)}
                            disabled={!canOperate || Boolean(busy)}
                          />
                          <Button
                            variant="ghost"
                            size="sm"
                            icon={<RefreshCw size={13} />}
                            disabled={!canOperate || Boolean(busy) || !selectedPaymentId}
                            onClick={() => setRefundKey(newRefundKey(selectedPaymentId))}
                          >
                            重新生成
                          </Button>
                        </div>
                      </label>
                      <label className="field-group finance-field finance-field-wide">
                        <span>关联案例 ID（选填）</span>
                        <input
                          type="text"
                          maxLength={64}
                          value={refundCaseId}
                          onChange={(event) => setRefundCaseId(event.target.value)}
                          disabled={!canOperate || !selectedCanRefund || Boolean(busy)}
                          placeholder="例如 case_xxx；用于写入案例与退款审计"
                        />
                      </label>
                    </div>
                    {refundError && <span className="field-error" role="alert">{refundError}</span>}
                    <div className="finance-action-foot">
                      <span className="finance-action-note">
                        超过自动退款阈值或命中高风险的支付会被后端拒绝，并要求走案例人工审批。
                      </span>
                      <Button
                        type="submit"
                        variant="primary"
                        icon={<Send size={14} />}
                        loading={busy === `refund:${selectedPaymentId}`}
                        disabled={!canOperate || !selectedCanRefund || (Boolean(busy) && busy !== `refund:${selectedPaymentId}`)}
                      >
                        提交退款
                      </Button>
                    </div>
                  </form>

                  <form className="finance-action-card" onSubmit={(event) => void submitThreeDS(event)}>
                    <div className="finance-action-head">
                      <div>
                        <span className="eyebrow">3DS / SCA SIMULATION</span>
                        <h4><FlaskConical size={15} /> 回写 3DS / SCA 结果</h4>
                      </div>
                      <StatusBadge
                        status={selectedNeeds3DS ? 'REQUIRES_ACTION' : selectedAuthStatus || 'not_required'}
                        label={selectedNeeds3DS ? '待验证' : '无需验证'}
                        subtle
                      />
                    </div>
                    <p className="finance-action-copy">
                      本地模拟认证结果，不采集 PAN、OTP 或验证码，也不连接真实卡组织。验证成功后才捕获扣款。
                    </p>
                    {!canOperate && (
                      <div className="readonly-note"><ShieldAlert size={13} /> 只有运营专员与风控/财务复核人可回写 3DS 结果。</div>
                    )}
                    {canOperate && !selectedNeeds3DS && (
                      <InlineNotice tone="info">
                        当前支付状态为 {selectedPaymentStatus || '--'}，不处于 requires_action / challenge，无需执行 3DS 认证。
                      </InlineNotice>
                    )}
                    <div className="finance-form-grid single-column">
                      <label className="field-group finance-field">
                        <span>模拟客户认证结果</span>
                        <select
                          value={threeDsOutcome}
                          onChange={(event) => {
                            setThreeDsOutcome(event.target.value)
                            setThreeDsError('')
                          }}
                          disabled={!canOperate || !selectedNeeds3DS || Boolean(busy)}
                        >
                          <option value="success">success · 认证通过并捕获</option>
                          <option value="failed">failed · 认证失败</option>
                          <option value="abandoned">abandoned · 客户放弃</option>
                          <option value="timeout">timeout · 认证超时</option>
                        </select>
                      </label>
                      <label className="field-group finance-field">
                        <span>模拟回调事件 ID（选填）</span>
                        <input
                          type="text"
                          maxLength={120}
                          value={threeDsEventId}
                          onChange={(event) => setThreeDsEventId(event.target.value)}
                          disabled={!canOperate || !selectedNeeds3DS || Boolean(busy)}
                          placeholder="留空时由后端生成事件 ID"
                        />
                      </label>
                    </div>
                    {threeDsError && <span className="field-error" role="alert">{threeDsError}</span>}
                    <div className="finance-action-foot">
                      <span className="finance-action-note">
                        结果会回写支付、订阅权益与复式账本，并保留审计事件。
                      </span>
                      <Button
                        type="submit"
                        variant="teal"
                        icon={<FlaskConical size={14} />}
                        loading={busy === `3ds:${selectedPaymentId}`}
                        disabled={!canOperate || !selectedNeeds3DS || (Boolean(busy) && busy !== `3ds:${selectedPaymentId}`)}
                      >
                        回写认证结果
                      </Button>
                    </div>
                  </form>
                </div>
              </div>
            )}
          </>
        )}
      </Panel>

      <Panel>
        <PanelHeader
          eyebrow="REFUND LIFECYCLE"
          title="退款记录与不确定结果查询"
          description="退款额度、幂等键、渠道引用与账本凭证均来自真实后端记录；处理中或结果未知时必须先查询原渠道，不能盲目重复提交。"
          actions={
            <span className="count-pill">
              {refunds.length} 笔退款 · 当前支付 {selectedRefunds.length} 笔
            </span>
          }
        />
        {refunds.length === 0 ? (
          <EmptyState
            title="暂无退款记录"
            description="通过上方“发起退款”或案例工作台执行获批方案后，退款记录会显示在这里。"
            icon={<ArrowDownToLine size={22} />}
          />
        ) : (
          <div className="table-scroll">
            <table className="data-table dense-table">
              <thead>
                <tr>
                  <th>退款 / 原支付</th>
                  <th className="align-right">金额</th>
                  <th>状态</th>
                  <th>原因与幂等键</th>
                  <th>渠道引用 / 账本凭证</th>
                  <th>创建时间</th>
                  <th className="align-right">结果查询</th>
                </tr>
              </thead>
              <tbody>
                {refunds.map((refund, index) => {
                  const refundId = pickText(refund, ['id', 'refund_id'], `refund-${index}`)
                  const paymentId = pickText(refund, ['payment_id', 'payment'], '--')
                  const currency = currencyOf(refund)
                  const amount = pickNumber(refund, ['amount_minor', 'amount'])
                  const status = pickText(refund, ['status', 'state'], '--')
                  const needsQuery = /pending|processing|unknown|query/i.test(status)
                  const failureCode = pickText(refund, ['failure_code', 'failure_kind'], '')
                  const selected = paymentId === selectedPaymentId
                  return (
                    <tr key={refundId} className={selected ? 'is-selected' : ''}>
                      <td>
                        <div className="table-primary mono">{refundId}</div>
                        <div className="table-secondary mono">{paymentId}</div>
                      </td>
                      <td className="align-right mono">
                        {amount !== undefined ? formatMinor(amount, currency) : '--'}
                        {pickNumber(refund, ['fee_minor']) ? (
                          <div className="table-secondary">
                            手续费 {formatMinor(pickNumber(refund, ['fee_minor']), currency)} · {pickText(refund, ['fee_bearer'], 'merchant')}
                          </div>
                        ) : null}
                      </td>
                      <td>
                        <StatusBadge status={status} />
                        {failureCode && <div className="table-secondary">{failureCode}</div>}
                      </td>
                      <td>
                        <div>{pickText(refund, ['reason'], '--')}</div>
                        <div className="table-secondary mono">{pickText(refund, ['idempotency_key'], '--')}</div>
                        {pickText(refund, ['case_id'], '') && (
                          <div className="table-secondary">案例 {pickText(refund, ['case_id'], '')}</div>
                        )}
                      </td>
                      <td>
                        <div className="mono">{pickText(refund, ['provider_refund_id'], '待渠道返回')}</div>
                        <div className="table-secondary mono">{pickText(refund, ['voucher_id'], '尚未记账')}</div>
                      </td>
                      <td className="tabular text-muted">
                        {formatDateTime(firstDefined(refund.created_at, refund.updated_at))}
                      </td>
                      <td className="align-right">
                        {needsQuery ? (
                          <Button
                            variant="secondary"
                            size="sm"
                            icon={<Play size={13} />}
                            loading={busy === `refund-query:${refundId}`}
                            disabled={!canOperate || (Boolean(busy) && busy !== `refund-query:${refundId}`)}
                            onClick={() => void onQueryRefund(refundId)}
                          >
                            查询原渠道
                          </Button>
                        ) : (
                          <span className="muted-copy">无需查询</span>
                        )}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
        {!canOperate && (
          <div className="readonly-note">
            <ShieldAlert size={13} /> 当前角色可查看退款与审计记录，但不能发起退款或查询渠道结果。
          </div>
        )}
      </Panel>

      <div className="finance-two-col">
        <Panel>
          <PanelHeader
            eyebrow="ROUTING SNAPSHOTS"
            title="支付编排路由"
            description="按地区、币种、渠道能力、风控、成本与健康度生成可追溯路由快照。"
            actions={<span className="count-pill">{routes.length} 条决策</span>}
          />
          <form className="finance-action-card route-preview-card" onSubmit={(event) => void submitRoutePreview(event)}>
            <div className="finance-action-head">
              <div>
                <span className="eyebrow">ROUTE PREVIEW</span>
                <h4><Route size={15} /> 路由预览（不落库）</h4>
              </div>
              <span className="mini-chip"><Network size={12} /> Local Simulator 执行</span>
            </div>
            <div className="finance-form-grid route-preview-fields">
              <label className="field-group finance-field">
                <span>地区</span>
                <select
                  value={routeRegion}
                  onChange={(event) => {
                    setRouteRegion(event.target.value)
                    setRoutePreviewError('')
                  }}
                  disabled={!canRoute || Boolean(busy)}
                >
                  {['US', 'EU', 'FR', 'GB', 'AU', 'HK', 'SG', 'CN'].map((region) => (
                    <option value={region} key={region}>{region}</option>
                  ))}
                </select>
              </label>
              <label className="field-group finance-field">
                <span>币种</span>
                <select
                  value={routeCurrency}
                  onChange={(event) => {
                    setRouteCurrency(event.target.value)
                    setRoutePreviewError('')
                  }}
                  disabled={!canRoute || Boolean(busy)}
                >
                  {['USD', 'EUR', 'GBP', 'AUD', 'HKD', 'SGD', 'CNY', 'JPY'].map((currency) => (
                    <option value={currency} key={currency}>{currency}</option>
                  ))}
                </select>
              </label>
              <label className="field-group finance-field">
                <span>风险等级</span>
                <select
                  value={routeRisk}
                  onChange={(event) => setRouteRisk(event.target.value)}
                  disabled={!canRoute || Boolean(busy)}
                >
                  <option value="low">low · 低风险</option>
                  <option value="medium">medium · 中风险</option>
                  <option value="high">high · 高风险</option>
                </select>
              </label>
              <label className="field-group finance-field">
                <span>金额（最小货币单位）</span>
                <input
                  type="number"
                  min={0}
                  step={1}
                  value={routeAmount}
                  onChange={(event) => {
                    setRouteAmount(event.target.value)
                    setRoutePreviewError('')
                  }}
                  disabled={!canRoute || Boolean(busy)}
                />
              </label>
            </div>
            {routePreviewError && <span className="field-error" role="alert">{routePreviewError}</span>}
            <div className="finance-action-foot">
              <span className="finance-action-note">
                外部渠道仅参与能力、费率与健康度评分；实际执行适配器仍为 Local Simulator，未验证真实 Sandbox。
              </span>
              <Button
                type="submit"
                variant="secondary"
                icon={<Play size={14} />}
                loading={busy === 'route-preview'}
                disabled={!canRoute || (Boolean(busy) && busy !== 'route-preview')}
              >
                生成路由预览
              </Button>
            </div>
            {routePreview && (
              <div className="route-preview-result">
                <div className="route-preview-result-head">
                  <div>
                    <span className="eyebrow">SIMULATED PREVIEW</span>
                    <strong>
                      {pickText(routePreview, ['region'], '--')} · {pickText(routePreview, ['currency'], '--')} →{' '}
                      <span className="mono">{routeProvider(routePreview)}</span>
                    </strong>
                  </div>
                  <StatusBadge status={pickText(routePreview, ['routing_mode', 'status'], 'PREVIEW')} label="模拟预览" tone="violet" />
                </div>
                <dl className="route-preview-kv">
                  <KeyValue label="执行适配器" mono>{pickText(routePreview, ['execution_adapter'], '--')}</KeyValue>
                  <KeyValue label="真实 Sandbox 已验证">
                    {routePreview.real_sandbox_verified === true ? '是' : '否'}
                  </KeyValue>
                  <KeyValue label="风险等级">{pickText(routePreview, ['risk_level'], '--')}</KeyValue>
                  <KeyValue label="金额">
                    {pickNumber(routePreview, ['amount_minor']) !== undefined
                      ? formatMinor(pickNumber(routePreview, ['amount_minor']), pickText(routePreview, ['currency'], 'USD'))
                      : '--'}
                  </KeyValue>
                </dl>
                {routeCandidates(routePreview).length > 0 && (
                  <div className="route-candidates">
                    <span>候选与评分</span>
                    <div>
                      {routeCandidates(routePreview).map((candidate) => (
                        <span className="tag" key={candidate}>{candidate}</span>
                      ))}
                    </div>
                  </div>
                )}
                <p className="route-reason">{pickText(routePreview, ['reason'], '')}</p>
                <div className="route-foot">
                  <span>
                    <ShieldAlert size={12} />{' '}
                    {pickText(routePreview, ['unknown_outcome_policy'], 'query_original_provider_before_any_failover')}
                  </span>
                  <code>preview · not_persisted</code>
                </div>
              </div>
            )}
          </form>
          {!canRoute && (
            <div className="readonly-note">
              <ShieldAlert size={13} /> 路由预览由运营专员、风控/财务复核人或发布管理员执行。
            </div>
          )}
          {routes.length === 0 ? (
            <EmptyState
              title="暂无路由决策"
              description={orchestrationError ? '编排接口读取失败。' : '触发多地区或多币种支付后，将保存路由依据与候选渠道分数。'}
              icon={<Route size={22} />}
            />
          ) : (
            <div className="route-list">
              {routes.map((route, index) => {
                const routeRecord = asRecord(route)
                const selectedProvider = routeProvider(route)
                const candidates = routeCandidates(route)
                const reasons = firstDefined(
                  routeRecord.reason,
                  routeRecord.reasons,
                  routeRecord.rationale,
                  routeRecord.explanation,
                  routeRecord.decision_reason,
                )
                const unknown = routeRecord.result_unknown === true || routeRecord.outcome_unknown === true
                return (
                  <article className="route-card" key={pickText(route, ['id', 'route_id', 'decision_id'], `route-${index}`)}>
                    <div className="route-card-head">
                      <div className="route-code">
                        <span className="route-icon"><Split size={16} /></span>
                        <div>
                          <strong>{pickText(route, ['region', 'country'], '--')} · {pickText(route, ['currency', 'currency_code'], '--')}</strong>
                          <span className="mono">{pickText(route, ['route_id', 'decision_id', 'id', 'payment_id'], '--')}</span>
                        </div>
                      </div>
                      <StatusBadge status={unknown ? 'QUERYING_OUTCOME' : pickText(route, ['status', 'result'], 'SELECTED')} subtle />
                    </div>
                    <div className="route-path">
                      <span className="route-origin">
                        <CircleDollarSign size={14} />
                        {pickNumber(route, ['amount_minor', 'payment_amount_minor']) !== undefined
                          ? formatMinor(pickNumber(route, ['amount_minor', 'payment_amount_minor']), pickText(route, ['currency', 'currency_code'], 'USD'))
                          : pickText(route, ['currency', 'currency_code'], '--')}
                      </span>
                      <ArrowRight size={15} />
                      <span className="route-destination"><BadgeCheck size={15} /> {selectedProvider}</span>
                    </div>
                    {candidates.length > 0 && (
                      <div className="route-candidates">
                        <span>候选与评分</span>
                        <div>
                          {candidates.map((candidate) => <span className="tag" key={candidate}>{candidate}</span>)}
                        </div>
                      </div>
                    )}
                    {reasons !== undefined && (
                      <p className="route-reason">{typeof reasons === 'string' ? reasons : stringifySummary(reasons)}</p>
                    )}
                    <div className="route-foot">
                      <span><ShieldAlert size={12} /> {unknown ? '结果未知：禁止跨渠道重试' : pickText(route, ['fallback_status', 'switch_policy'], '仅确认未捕获时允许回退')}</span>
                      <code>{pickText(route, ['rule_version', 'route_version', 'snapshot_version'], '--')}</code>
                    </div>
                  </article>
                )
              })}
            </div>
          )}
        </Panel>

        <div className="stack-gap">
          <Panel>
            <PanelHeader
              eyebrow="CROSS-BORDER ACQUIRING"
              title="跨境收单记录"
              description="收单主体、商户账号、地区、卡组织与支持币种均可追溯。"
              actions={<span className="count-pill">{acquiringRecords.length} 条</span>}
            />
            {acquiringRecords.length === 0 ? (
              <EmptyState
                title="暂无收单记录"
                description="支付捕获或结算后，将关联对应的收单主体与监管地区。"
                icon={<Landmark size={22} />}
              />
            ) : (
              <div className="acquiring-list">
                {acquiringRecords.map((record, index) => (
                  <article className="acquiring-card" key={pickText(record, ['id', 'acquirer_id', 'merchant_account_id'], `acq-${index}`)}>
                    <div className="acquiring-card-head">
                      <div>
                        <span className="eyebrow">ACQUIRER RECORD</span>
                        <strong>{pickText(record, ['acquirer_name', 'acquirer', 'merchant_name', 'name', 'provider'], '--')}</strong>
                      </div>
                      <Banknote size={18} />
                    </div>
                    <dl className="mini-kv-grid">
                      <div><dt>商户账号</dt><dd className="mono">{pickText(record, ['merchant_account', 'merchant_id', 'merchant_account_id'], '--')}</dd></div>
                      <div><dt>国家 / 地区</dt><dd>{pickText(record, ['country', 'region', 'country_code'], '--')}</dd></div>
                      <div><dt>渠道</dt><dd>{pickText(record, ['provider', 'channel', 'adapter'], '--')}</dd></div>
                      <div><dt>卡组织</dt><dd>{Array.isArray(record.card_networks) ? record.card_networks.join('、') : pickText(record, ['card_network', 'card_scheme', 'networks', 'scheme'], '--')}</dd></div>
                      <div><dt>支持币种</dt><dd>{Array.isArray(record.currencies) ? record.currencies.join('、') : pickText(record, ['currencies', 'supported_currencies'], '--')}</dd></div>
                      <div><dt>地域限制</dt><dd>{pickText(record, ['restrictions', 'regulatory_limits', 'region_restrictions'], '本地模拟无限制')}</dd></div>
                      <div><dt>收单参考</dt><dd className="mono">{pickText(record, ['acquiring_reference', 'reference'], '--')}</dd></div>
                      <div><dt>状态</dt><dd><StatusBadge status={pickText(record, ['status', 'state'], '--')} subtle /></dd></div>
                    </dl>
                  </article>
                ))}
              </div>
            )}
          </Panel>

          {providerHealth.length > 0 && (
            <Panel>
              <PanelHeader
                eyebrow="ROUTING HEALTH"
                title="渠道健康度快照"
                actions={<span className="count-pill">{providerHealth.length} 家</span>}
              />
              <div className="health-grid">
                {providerHealth.map((item, index) => {
                  const successRate = firstDefined(item.success_rate, item.availability, item.health_score, item.score)
                  const latency = firstDefined(item.latency_ms, item.avg_latency_ms, item.p95_ms)
                  return (
                    <div className="health-card" key={pickText(item, ['provider', 'name', 'key'], `health-${index}`)}>
                      <div className="health-card-head">
                        <strong>{pickText(item, ['provider', 'name', 'key'], '--')}</strong>
                        <StatusBadge status={pickText(item, ['status', 'health', 'state'], '--')} subtle />
                      </div>
                      <div className="health-metrics">
                        <span>成功率 <strong className="mono">{successRate !== undefined ? formatPercent(successRate, 1) : '--'}</strong></span>
                        <span>延迟 <strong className="mono">{latency !== undefined ? `${latency} ms` : '--'}</strong></span>
                      </div>
                      {pickText(item, ['reason', 'note', 'message'], '') && (
                        <p>{pickText(item, ['reason', 'note', 'message'], '')}</p>
                      )}
                    </div>
                  )
                })}
              </div>
            </Panel>
          )}
        </div>
      </div>
    </div>
  )
}
