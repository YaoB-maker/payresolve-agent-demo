import {
  BadgeDollarSign,
  BookOpenCheck,
  CreditCard,
  Gavel,
  Landmark,
  RefreshCw,
  Scale,
  ShieldCheck,
  Waypoints,
} from 'lucide-react'
import { useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { api, errorMessage } from '../api'
import { useAuth } from '../auth'
import { useLoad } from '../hooks'
import {
  Button,
  ErrorBlock,
  InlineNotice,
  LoadingBlock,
  PageHeader,
  Panel,
  SimpleTabs,
  TruthTag,
  useToast,
} from '../components/ui'
import { DisputesTab } from '../components/finance/DisputesTab'
import { LedgerTab } from '../components/finance/LedgerTab'
import { PaymentsTab } from '../components/finance/PaymentsTab'
import { ProvidersTab } from '../components/finance/ProvidersTab'
import { ReconciliationTab } from '../components/finance/ReconciliationTab'
import { SubscriptionsTab } from '../components/finance/SubscriptionsTab'
import { extractList, extractMappedList } from '../components/finance/financeHelpers'
import { asRecord, isRecord, type UnknownRecord } from '../types'

type FinanceTab = 'subscriptions' | 'payments' | 'disputes' | 'ledger' | 'reconciliation' | 'providers'

interface EndpointState {
  data: unknown
  error: string
}

interface FinanceBundle {
  payments: EndpointState
  subscriptions: EndpointState
  taxes: EndpointState
  ledger: EndpointState
  disputes: EndpointState
  reconciliation: EndpointState
  providers: EndpointState
  orchestration: EndpointState
}

async function settleEndpoint(path: string): Promise<EndpointState> {
  try {
    return { data: await api.get(path), error: '' }
  } catch (error) {
    return { data: null, error: errorMessage(error) }
  }
}

const VALID_TABS: FinanceTab[] = ['subscriptions', 'payments', 'disputes', 'ledger', 'reconciliation', 'providers']

export function FinancePage() {
  const { session } = useAuth()
  const { pushToast } = useToast()
  const role = session?.role ?? 'audit'
  const canOperate = role === 'operator' || role === 'risk'
  const canRisk = role === 'risk'
  const canRelease = role === 'release'
  const canRoute = role === 'operator' || role === 'risk' || role === 'release'
  const [searchParams, setSearchParams] = useSearchParams()
  const tabParam = searchParams.get('tab') as FinanceTab | null
  const activeTab: FinanceTab = tabParam && VALID_TABS.includes(tabParam) ? tabParam : 'subscriptions'
  const [busy, setBusy] = useState('')
  const [actionError, setActionError] = useState('')
  const [routePreview, setRoutePreview] = useState<UnknownRecord | null>(null)
  const [taxQuote, setTaxQuote] = useState<UnknownRecord | null>(null)

  const query = useLoad<FinanceBundle>(async () => {
    const [payments, subscriptions, taxes, ledger, disputes, reconciliation, providers, orchestration] = await Promise.all([
      settleEndpoint('/api/payments'),
      settleEndpoint('/api/subscriptions'),
      settleEndpoint('/api/taxes'),
      settleEndpoint('/api/ledger'),
      settleEndpoint('/api/disputes'),
      settleEndpoint('/api/reconciliation/issues'),
      settleEndpoint('/api/providers'),
      settleEndpoint('/api/orchestration'),
    ])
    return { payments, subscriptions, taxes, ledger, disputes, reconciliation, providers, orchestration }
  }, [], { pollMs: 20000 })

  const bundle = query.data

  const setActiveTab = (tab: FinanceTab) => {
    const next = new URLSearchParams(searchParams)
    next.set('tab', tab)
    setSearchParams(next, { replace: true })
  }

  const counts = useMemo(() => {
    if (!bundle) return {} as Partial<Record<FinanceTab, number>>
    return {
      subscriptions: extractList(bundle.subscriptions.data, ['subscriptions']).length,
      payments: extractList(bundle.payments.data, ['payments', 'transactions']).length,
      disputes: extractList(bundle.disputes.data, ['disputes', 'chargebacks']).length,
      ledger: extractList(bundle.ledger.data, ['entries', 'journal_entries', 'ledger_entries', 'lines', 'journals']).length,
      reconciliation: extractList(bundle.reconciliation.data, ['issues', 'discrepancies', 'differences']).length,
      providers: extractMappedList(bundle.providers.data, ['providers', 'adapters', 'capabilities']).length,
    }
  }, [bundle])

  const tabs = useMemo(
    () => [
      { value: 'subscriptions' as const, label: '订阅与税费', icon: <BadgeDollarSign size={16} />, count: counts.subscriptions },
      { value: 'payments' as const, label: '支付与编排', icon: <CreditCard size={16} />, count: counts.payments },
      { value: 'disputes' as const, label: '拒付生命周期', icon: <Gavel size={16} />, count: counts.disputes },
      { value: 'ledger' as const, label: '复式账本与结算', icon: <BookOpenCheck size={16} />, count: counts.ledger },
      { value: 'reconciliation' as const, label: '对账差异', icon: <Scale size={16} />, count: counts.reconciliation },
      { value: 'providers' as const, label: '渠道能力矩阵', icon: <Waypoints size={16} />, count: counts.providers },
    ],
    [counts],
  )

  const refreshAll = async () => {
    const result = await query.reload(true)
    if (result) pushToast({ title: '财务数据已刷新', message: '已重新读取本地支付、账本与对账状态。', tone: 'success' })
  }

  const runAction = async (
    key: string,
    path: string,
    body: Record<string, unknown>,
    successTitle: string,
    successMessage: string,
    options?: {
      reload?: boolean
      onSuccess?: (response: unknown) => void
    },
  ): Promise<boolean> => {
    setBusy(key)
    setActionError('')
    try {
      const response = await api.post(path, body)
      options?.onSuccess?.(response)
      pushToast({ title: successTitle, message: successMessage, tone: 'success' })
      if (options?.reload !== false) {
        try {
          await query.reload(true)
        } catch (refreshError) {
          setActionError(`操作已完成，但刷新数据失败：${errorMessage(refreshError)}`)
        }
      }
      return true
    } catch (error) {
      const message = errorMessage(error)
      setActionError(message)
      pushToast({ title: `${successTitle}失败`, message, tone: 'danger' })
      return false
    } finally {
      setBusy('')
    }
  }

  const draftDispute = async (id: string, tone: string): Promise<boolean> => {
    if (!canOperate) {
      setActionError('只有运营专员与风控/财务复核人可生成拒付草稿。')
      return false
    }
    return runAction(
      `dispute-draft:${id}`,
      `/api/disputes/${encodeURIComponent(id)}/draft`,
      { tone },
      '英文草稿已生成',
      '请人工审核材料内容后再决定是否模拟提交。',
    )
  }

  const submitDispute = async (id: string, note: string): Promise<boolean> => {
    if (!canOperate) {
      setActionError('只有运营专员与风控/财务复核人可提交拒付材料。')
      return false
    }
    return runAction(
      `dispute-submit:${id}`,
      `/api/disputes/${encodeURIComponent(id)}/submit`,
      { reviewed: true, note },
      '拒付材料已模拟提交',
      '生命周期与结果回写已记录，本次未向真实卡组织发送请求。',
    )
  }

  const applyDisputeOutcome = async (
    id: string,
    outcome: 'won' | 'lost',
    note: string,
  ): Promise<boolean> => {
    if (!canRisk) {
      setActionError('只有风控/财务复核人可回写拒付结果。')
      return false
    }
    return runAction(
      `dispute-outcome:${id}`,
      `/api/disputes/${encodeURIComponent(id)}/outcome`,
      { outcome, note },
      outcome === 'won' ? '拒付胜诉结果已回写' : '拒付败诉结果已回写',
      outcome === 'won'
        ? '本地模拟结果与账本调整分录已记录，未连接真实卡组织。'
        : '本地模拟结果与账本调整分录已记录，未向真实卡组织或银行发起扣款。',
    )
  }

  const createRefund = async (
    paymentId: string,
    body: Record<string, unknown>,
  ): Promise<boolean> => {
    if (!canOperate) {
      setActionError('只有运营专员与风控/财务复核人可发起退款。')
      return false
    }
    return runAction(
      `refund:${paymentId}`,
      `/api/payments/${encodeURIComponent(paymentId)}/refund`,
      body,
      '退款请求已处理',
      '退款记录、占用额度、复式账本与审计时间线已刷新；未产生真实资金流。',
    )
  }

  const completeThreeDS = async (
    paymentId: string,
    body: Record<string, unknown>,
  ): Promise<boolean> => {
    if (!canOperate) {
      setActionError('只有运营专员与风控/财务复核人可回写 3DS/SCA 结果。')
      return false
    }
    return runAction(
      `3ds:${paymentId}`,
      `/api/payments/${encodeURIComponent(paymentId)}/3ds`,
      body,
      '3DS / SCA 模拟结果已回写',
      '支付、订阅权益与账本状态已按模拟认证结果刷新。',
    )
  }

  const queryRefund = async (refundId: string): Promise<boolean> => {
    if (!canOperate) {
      setActionError('只有运营专员与风控/财务复核人可查询退款结果。')
      return false
    }
    return runAction(
      `refund-query:${refundId}`,
      `/api/refunds/${encodeURIComponent(refundId)}/query`,
      {},
      '退款结果查询已完成',
      '已查询原渠道不确定结果并刷新退款、账本与支付状态。',
    )
  }

  const previewRoute = async (body: Record<string, unknown>): Promise<boolean> => {
    if (!canRoute) {
      setActionError('路由预览由运营专员、风控/财务复核人或发布管理员执行。')
      return false
    }
    return runAction(
      'route-preview',
      '/api/orchestration/route',
      body,
      '路由预览已生成',
      '预览不会写入订单路由快照，也不会触发真实渠道派发。',
      {
        reload: false,
        onSuccess: (response) => {
          const record = asRecord(response)
          setRoutePreview(isRecord(record.route) ? record.route : record)
        },
      },
    )
  }

  const renewSubscription = async (
    id: string,
    faultType: string,
  ): Promise<boolean> => {
    if (!canOperate) {
      setActionError('只有运营专员与风控/财务复核人可发起续费。')
      return false
    }
    const body = faultType.trim() ? { fault_type: faultType.trim() } : {}
    return runAction(
      `sub-renew:${id}`,
      `/api/subscriptions/${encodeURIComponent(id)}/renew`,
      body,
      '续费模拟已完成',
      faultType && faultType !== 'none'
        ? `已按 ${faultType} 分支执行续费并刷新账单、支付与催收状态。`
        : '续费账单、支付尝试与订阅权益已刷新。',
    )
  }

  const retrySubscription = async (id: string): Promise<boolean> => {
    if (!canOperate) {
      setActionError('只有运营专员与风控/财务复核人可执行催收重试。')
      return false
    }
    return runAction(
      `sub-retry:${id}`,
      `/api/subscriptions/${encodeURIComponent(id)}/retry`,
      {},
      '催收重试已完成',
      '重试支付尝试与订阅状态已刷新，不会重复延长同一账期权益。',
    )
  }

  const changeSubscriptionPlan = async (
    id: string,
    body: Record<string, unknown>,
  ): Promise<boolean> => {
    if (!canOperate) {
      setActionError('只有运营专员与风控/财务复核人可变更套餐。')
      return false
    }
    return runAction(
      `sub-plan:${id}`,
      `/api/subscriptions/${encodeURIComponent(id)}/change-plan`,
      body,
      '套餐变更已记录',
      body.effective === 'period_end'
        ? '已在当前订阅记录上登记到期生效的待生效套餐。'
        : '已按剩余周期计算按比例费用并生成对应账单或贷项。',
    )
  }

  const cancelSubscription = async (
    id: string,
    body: Record<string, unknown>,
  ): Promise<boolean> => {
    if (!canOperate) {
      setActionError('只有运营专员与风控/财务复核人可取消订阅。')
      return false
    }
    return runAction(
      `sub-cancel:${id}`,
      `/api/subscriptions/${encodeURIComponent(id)}/cancel`,
      body,
      body.immediate ? '订阅已立即取消' : '订阅已设置到期取消',
      body.immediate
        ? '订阅状态已变更为 cancelled，催收已停止并写入审计。'
        : '当前周期保持不变，到期后取消且催收已停止。',
    )
  }

  const quoteTax = async (body: Record<string, unknown>): Promise<boolean> => {
    return runAction(
      'tax-quote',
      '/api/taxes/quote',
      body,
      '税费试算已完成',
      '已返回税率快照、规则版本与舍入计算；试算不会提交真实税务申报。',
      {
        reload: false,
        onSuccess: (response) => setTaxQuote(asRecord(response)),
      },
    )
  }

  const updateProviderHealth = async (
    providerId: string,
    body: Record<string, unknown>,
  ): Promise<boolean> => {
    if (!canRelease) {
      setActionError('只有发布管理员可更新本地渠道健康度。')
      return false
    }
    return runAction(
      `provider-health:${providerId}`,
      `/api/providers/${encodeURIComponent(providerId)}/health`,
      body,
      '渠道健康度已更新',
      '本地健康演练结果已保存；真实 Sandbox 验证状态不会被伪造为已验证。',
    )
  }

  const runReconciliation = async (): Promise<boolean> => {
    if (!canRisk) {
      setActionError('只有风控/财务复核人可运行对账。')
      return false
    }
    return runAction(
      'reconcile-run',
      '/api/reconciliation/run',
      {},
      '对账任务已完成',
      '匹配结果与差异单已更新；账本不会自动修改。',
    )
  }

  const resolveIssue = async (
    id: string,
    action: 'acknowledge' | 'compensate',
    note: string,
  ): Promise<boolean> => {
    if (!canRisk) {
      setActionError('只有风控/财务复核人可处理对账差异。')
      return false
    }
    return runAction(
      `issue-resolve:${id}`,
      `/api/reconciliation/issues/${encodeURIComponent(id)}/resolve`,
      { note, action },
      action === 'compensate' ? '补偿任务已生成' : '差异已人工确认',
      action === 'compensate'
        ? '原始分录保持不变，补偿意图与审计记录已写入。'
        : '已记录人工确认结论，未修改历史账本。',
    )
  }

  const rematchIssue = async (id: string, note: string): Promise<boolean> => {
    if (!canRisk) {
      setActionError('只有风控/财务复核人可触发重新匹配。')
      return false
    }
    return runAction(
      `issue-rematch:${id}`,
      `/api/reconciliation/issues/${encodeURIComponent(id)}/rematch`,
      { note: note || '人工触发的渠道重新匹配' },
      '重新匹配已完成',
      '已生成新的对账运行记录；原差异单标记为 rematched，历史记录保持只读。',
    )
  }

  if (query.initialLoading) {
    return (
      <div className="page-stack">
        <PageHeader
          eyebrow="PAYMENTS & FINANCE OPS"
          title="支付与财务运营"
          description="正在读取订阅、税费、支付编排、拒付、账本与对账状态。"
        />
        <Panel><LoadingBlock rows={9} label="正在读取财务数据" /></Panel>
      </div>
    )
  }

  if (!bundle) {
    return (
      <div className="page-stack">
        <PageHeader eyebrow="PAYMENTS & FINANCE OPS" title="支付与财务运营" />
        <ErrorBlock message={query.error || '财务数据加载失败'} onRetry={() => void query.reload(false)} />
      </div>
    )
  }

  const allFailed = Object.values(bundle).every((entry) => Boolean(entry.error))

  return (
    <div className="page-stack finance-page">
      <PageHeader
        eyebrow="PAYMENTS & FINANCE OPS"
        title="支付与财务运营"
        description="在一个可追责的本地运营台内查看订阅计费、税费快照、支付编排、3DS、拒付、复式账本、多币种结算与人工对账。"
        actions={
          <Button
            variant="secondary"
            icon={<RefreshCw size={16} className={query.refreshing ? 'spin' : ''} />}
            loading={query.refreshing}
            onClick={() => void refreshAll()}
          >
            刷新全部
          </Button>
        }
      />

      <div className="finance-truth-strip">
        <div className="finance-truth-tags">
          <TruthTag tone="teal">SYNTHETIC 财务数据</TruthTag>
          <TruthTag tone="info">Local Simulator</TruthTag>
          <TruthTag tone="warning">五家渠道 Sandbox 未验证</TruthTag>
          <TruthTag tone="violet">差异不自动改账</TruthTag>
        </div>
        <div className="finance-guardrail">
          <ShieldCheck size={15} />
          <span>金额以最小货币单位整数记录 · 账本只追加 · 审批与补偿全程审计</span>
        </div>
      </div>

      {role === 'audit' && (
        <InlineNotice tone="warning" title="只读审阅模式">
          当前账号为审计查看者，可查看全部财务证据与版本快照，但不能退款、回写 3DS、变更订阅、处理拒付、运行对账或调整渠道健康度。
        </InlineNotice>
      )}
      {role === 'release' && (
        <InlineNotice tone="info" title="发布管理员操作范围">
          当前账号可更新本地渠道健康度并预览支付路由；退款、3DS、订阅、拒付与对账写操作由运营专员或风控/财务复核人执行。
        </InlineNotice>
      )}
      {role === 'operator' && (
        <InlineNotice tone="info" title="运营专员操作范围">
          当前账号可处理退款、3DS、订阅、税费试算、拒付草稿与提交以及路由预览；对账运行、补偿与拒付结果回写仅由风控/财务复核人执行。
        </InlineNotice>
      )}

      {actionError && (
        <InlineNotice
          tone="danger"
          title="最近一次写操作未完成"
          actions={
            <button type="button" className="text-action" onClick={() => setActionError('')}>
              关闭
            </button>
          }
        >
          {actionError}
        </InlineNotice>
      )}

      <div className="finance-tabs-shell">
        <SimpleTabs tabs={tabs} value={activeTab} onChange={setActiveTab} label="支付与财务功能" />
      </div>

      {allFailed && (
        <ErrorBlock
          title="财务接口均不可用"
          message={query.error || '未能连接任一财务接口，请确认本地后端已启动。'}
          onRetry={() => void query.reload(false)}
        />
      )}

      {activeTab === 'subscriptions' && (
        <SubscriptionsTab
          subscriptionsPayload={bundle.subscriptions.data}
          taxesPayload={bundle.taxes.data}
          subscriptionsError={bundle.subscriptions.error}
          taxesError={bundle.taxes.error}
          onRetry={() => void query.reload(false)}
          canWrite={canOperate}
          busy={busy}
          onRenew={renewSubscription}
          onRetryPayment={retrySubscription}
          onChangePlan={changeSubscriptionPlan}
          onCancel={cancelSubscription}
          onQuoteTax={quoteTax}
          taxQuote={taxQuote}
        />
      )}
      {activeTab === 'payments' && (
        <PaymentsTab
          paymentsPayload={bundle.payments.data}
          orchestrationPayload={bundle.orchestration.data}
          paymentsError={bundle.payments.error}
          orchestrationError={bundle.orchestration.error}
          onRetry={() => void query.reload(false)}
          canOperate={canOperate}
          canRoute={canRoute}
          busy={busy}
          onRefund={createRefund}
          onThreeDS={completeThreeDS}
          onQueryRefund={queryRefund}
          onPreviewRoute={previewRoute}
          routePreview={routePreview}
        />
      )}
      {activeTab === 'disputes' && (
        <DisputesTab
          payload={bundle.disputes.data}
          error={bundle.disputes.error}
          canWrite={canOperate}
          canRisk={canRisk}
          busy={busy}
          onDraft={draftDispute}
          onSubmit={submitDispute}
          onOutcome={applyDisputeOutcome}
          onRetry={() => void query.reload(false)}
        />
      )}
      {activeTab === 'ledger' && (
        <LedgerTab
          payload={bundle.ledger.data}
          error={bundle.ledger.error}
          onRetry={() => void query.reload(false)}
        />
      )}
      {activeTab === 'reconciliation' && (
        <ReconciliationTab
          payload={bundle.reconciliation.data}
          error={bundle.reconciliation.error}
          canWrite={canRisk}
          busy={busy}
          onRun={runReconciliation}
          onResolve={resolveIssue}
          onRematch={rematchIssue}
          onRetry={() => void query.reload(false)}
        />
      )}
      {activeTab === 'providers' && (
        <ProvidersTab
          payload={bundle.providers.data}
          error={bundle.providers.error}
          onRetry={() => void query.reload(false)}
          canManageHealth={canRelease}
          busy={busy}
          onUpdateHealth={updateProviderHealth}
        />
      )}
    </div>
  )
}
