import {
  AlertCircle,
  ArrowLeft,
  ArrowRight,
  Bot,
  BrainCircuit,
  ChevronDown,
  FileSearch,
  Fingerprint,
  Layers3,
  LockKeyhole,
  MessageSquareText,
  Plus,
  RefreshCw,
  Scale,
  ShieldCheck,
  Sparkles,
  UsersRound,
} from 'lucide-react'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api, errorMessage } from '../api'
import { useAuth } from '../auth'
import { useLoad } from '../hooks'
import {
  asRecord,
  asString,
  firstDefined,
  isRecord,
  normalizeCaseDetail,
  normalizeCaseSummary,
  unwrapList,
  type CaseDetail,
  type CaseSummary,
  type UnknownRecord,
} from '../types'
import { formatDateTime, formatMinor } from '../format'
import {
  Button,
  ConfirmDialog,
  EmptyState,
  ErrorBlock,
  LoadingBlock,
  PageHeader,
  Panel,
  SelectField,
  SimpleTabs,
  StatusBadge,
  useToast,
} from '../components/ui'
import { AgentPanel } from '../components/case/AgentPanel'
import { ChatColumn } from '../components/case/ChatColumn'
import { ContextPanel } from '../components/case/ContextPanel'
import { ControlColumn } from '../components/case/ControlColumn'
import { EvidencePanel } from '../components/case/EvidencePanel'
import {
  approvalStatus,
  blockerMessage,
  refundAmountMinor,
  refundCurrency,
  targetPaymentId,
} from '../components/case/caseHelpers'

type CenterTab = 'evidence' | 'agents' | 'context'
type MobileView = 'chat' | 'center' | 'action'
type ApprovalDialogKind = 'approve' | 'return' | 'reject'

function isCaseResponse(payload: unknown): boolean {
  if (!isRecord(payload)) return false
  if (isRecord(payload.case) && (payload.case.id || payload.case.case_id)) return true
  return Boolean(payload.id || payload.case_id)
}

export function CaseWorkspacePage() {
  const { caseId } = useParams<{ caseId?: string }>()
  const navigate = useNavigate()
  const { session } = useAuth()
  const { pushToast } = useToast()
  const role = session?.role ?? 'audit'
  const canWrite = role === 'operator' || role === 'risk'
  const canFault = role === 'release'
  const [centerTab, setCenterTab] = useState<CenterTab>('evidence')
  const [mobileView, setMobileView] = useState<MobileView>('chat')
  const [busy, setBusy] = useState('')
  const [actionError, setActionError] = useState('')
  const [sendError, setSendError] = useState('')
  const [dialogKind, setDialogKind] = useState<ApprovalDialogKind | null>(null)
  const [dialogReason, setDialogReason] = useState('')
  const [dialogError, setDialogError] = useState('')
  const [memoryActionsEnabled] = useState(true)
  const [memoryResetOpen, setMemoryResetOpen] = useState(false)
  const [memoryResetError, setMemoryResetError] = useState('')

  const casesQuery = useLoad<CaseSummary[]>(async () => {
    const payload = await api.get('/api/cases')
    return unwrapList(payload, ['items', 'cases', 'data']).map((item, index) => normalizeCaseSummary(item, index))
  }, [], { pollMs: 10000 })

  const cases = casesQuery.data ?? []
  const resolvedCaseId = caseId || cases[0]?.id || ''

  useEffect(() => {
    if (!caseId && cases.length > 0) {
      navigate(`/cases/${encodeURIComponent(cases[0].id)}`, { replace: true })
    }
  }, [caseId, cases, navigate])

  const detailQuery = useLoad<CaseDetail | null>(
    async () => {
      if (!resolvedCaseId) return null
      const payload = await api.get(`/api/cases/${encodeURIComponent(resolvedCaseId)}`)
      return normalizeCaseDetail(payload)
    },
    [resolvedCaseId],
    { pollMs: 4000 },
  )

  const caseData = detailQuery.data
  const currentSummary = cases.find((item) => item.id === resolvedCaseId)

  useEffect(() => {
    setActionError('')
    setSendError('')
    setCenterTab('evidence')
    setMobileView('chat')
  }, [resolvedCaseId])

  const applyCaseResponse = useCallback(
    async (payload: unknown) => {
      if (isCaseResponse(payload)) {
        detailQuery.setData(normalizeCaseDetail(payload))
      } else {
        await detailQuery.reload(true)
      }
      await casesQuery.reload(true)
    },
    [casesQuery, detailQuery],
  )

  const executeAction = useCallback(
    async (
      action:
        | 'run'
        | 'execute'
        | 'resume'
        | 'cancel'
        | 'approve'
        | 'return'
        | 'reject'
        | 'fault'
        | 'handoff',
      path: string,
      body: UnknownRecord,
      successTitle: string,
      successMessage: string,
    ): Promise<boolean> => {
      if (!resolvedCaseId) return false
      const allowed = action === 'fault' ? canFault : canWrite
      if (!allowed) {
        setActionError(
          action === 'fault'
            ? '故障注入由发布管理员账号执行。'
            : '只有运营专员与风控/财务复核人可执行该案例写操作。',
        )
        return false
      }
      setBusy(action)
      setActionError('')
      try {
        const response = await api.post(`/api/cases/${encodeURIComponent(resolvedCaseId)}${path}`, body)
        await applyCaseResponse(response)
        pushToast({ title: successTitle, message: successMessage, tone: 'success' })
        return true
      } catch (caught) {
        const message = errorMessage(caught)
        setActionError(message)
        pushToast({ title: `${successTitle.replace('已', '')}失败`, message, tone: 'danger' })
        return false
      } finally {
        setBusy('')
      }
    },
    [applyCaseResponse, canFault, canWrite, pushToast, resolvedCaseId],
  )

  const handlePrimaryAction = async (action: 'run' | 'execute' | 'resume') => {
    if (action === 'run') {
      await executeAction(
        'run',
        '/run',
        { max_duration_ms: 120000 },
        'Agent 已运行',
        '结构化方案、证据与状态已更新。',
      )
    } else if (action === 'execute') {
      await executeAction('execute', '/execute', {}, '执行请求已提交', '系统已从持久化检查点推进退款并记录结果。')
    } else {
      await executeAction('resume', '/resume', { reason: 'operator_requested_resume' }, '恢复处理已执行', '系统已从检查点恢复并查询最新状态。')
    }
  }

  const handleCancelRun = async () => {
    await executeAction(
      'cancel',
      '/cancel',
      { reason: 'operator_cancelled_from_case_workspace' },
      'Agent 运行已取消',
      '案例已转人工复核；已提交的资金动作仍以渠道查询结果为准。',
    )
  }

  const handleSend = async (content: string): Promise<boolean> => {
    if (!resolvedCaseId) return false
    if (!canWrite) {
      setSendError('只有运营专员与风控/财务复核人可发送消息。')
      return false
    }
    setBusy('message')
    setSendError('')
    try {
      const response = await api.post(`/api/cases/${encodeURIComponent(resolvedCaseId)}/messages`, { content })
      await applyCaseResponse(response)
      return true
    } catch (caught) {
      const message = errorMessage(caught)
      setSendError(message)
      return false
    } finally {
      setBusy('')
    }
  }

  const handleFault = async (faultType: string) => {
    if (!canFault) {
      setActionError('故障注入由发布管理员账号执行。')
      return
    }
    const succeeded = await executeAction(
      'fault',
      '/faults',
      { fault_type: faultType },
      '故障已注入',
      '当前案例已记录故障，继续执行或恢复以观察处理路径。',
    )
    if (!succeeded) return
  }

  const handleHandoff = async (toRole: string, note: string): Promise<boolean> => {
    return executeAction(
      'handoff',
      '/handoff',
      { to_role: toRole, note },
      '案例已移交',
      '移交原因、目标角色与操作时间已写入审计时间线。',
    )
  }

  const openApprovalDialog = (kind: ApprovalDialogKind) => {
    setDialogKind(kind)
    setDialogReason('')
    setDialogError('')
  }

  const confirmApproval = async () => {
    if (!dialogKind) return
    const reason = dialogReason.trim()
    if (dialogKind !== 'approve' && !reason) {
      setDialogError(dialogKind === 'return' ? '请填写需要补充的资料或证据。' : '请填写拒绝原因。')
      return
    }
    let succeeded = false
    if (dialogKind === 'approve') {
      succeeded = await executeAction(
        'approve',
        '/approve',
        reason ? { reason } : {},
        '方案已批准',
        '审批已绑定当前方案版本，可执行下一步。',
      )
    } else if (dialogKind === 'return') {
      succeeded = await executeAction(
        'return',
        '/return',
        { reason },
        '方案已退回补充',
        '当前审批已失效，需重新生成方案后再次确认。',
      )
    } else {
      succeeded = await executeAction(
        'reject',
        '/reject',
        { reason },
        '方案已拒绝',
        '拒绝决定已写入审计时间线。',
      )
    }
    if (succeeded) {
      setDialogKind(null)
      setDialogReason('')
      setDialogError('')
    }
  }

  const handleAddMemory = async (key: string, value: string, confirmed: boolean): Promise<string | null> => {
    if (!resolvedCaseId || !caseData) return '当前没有可操作的案例。'
    if (!canWrite) return '只有运营专员与风控/财务复核人可修改长期记忆。'
    setBusy('memory-add')
    setActionError('')
    try {
      const response = await api.post(`/api/cases/${encodeURIComponent(resolvedCaseId)}/memories`, {
        key,
        value,
        confirmed,
      })
      await applyCaseResponse(response)
      pushToast({ title: '偏好已保存', message: '该偏好仅在当前客户范围内生效。', tone: 'success' })
      return null
    } catch (caught) {
      const message = errorMessage(caught)
      pushToast({ title: '保存偏好失败', message, tone: 'danger' })
      return message
    } finally {
      setBusy('')
    }
  }

  const handleDeleteMemory = async (memoryIdToDelete: string) => {
    if (!resolvedCaseId) return
    if (!canWrite) {
      setActionError('只有运营专员与风控/财务复核人可删除长期记忆。')
      return
    }
    setBusy('memory-delete')
    setActionError('')
    try {
      const response = await api.delete(
        `/api/cases/${encodeURIComponent(resolvedCaseId)}/memories/${encodeURIComponent(memoryIdToDelete)}`,
      )
      await applyCaseResponse(response)
      pushToast({ title: '偏好已删除', message: '删除操作已记录到审计时间线。', tone: 'success' })
    } catch (caught) {
      const message = errorMessage(caught)
      setActionError(message)
      pushToast({ title: '删除偏好失败', message, tone: 'danger' })
    } finally {
      setBusy('')
    }
  }

  const confirmResetMemories = async () => {
    if (!resolvedCaseId) return
    if (!canWrite) {
      setMemoryResetError('只有运营专员与风控/财务复核人可重置长期记忆。')
      return
    }
    setBusy('memory-reset')
    setMemoryResetError('')
    try {
      const response = await api.post(
        `/api/cases/${encodeURIComponent(resolvedCaseId)}/memories/reset`,
        {},
      )
      await applyCaseResponse(response)
      setMemoryResetOpen(false)
      pushToast({ title: '客户记忆已重置', message: '当前客户的全部长期偏好已清除并写入审计。', tone: 'success' })
    } catch (caught) {
      const message = errorMessage(caught)
      setMemoryResetError(message)
      pushToast({ title: '重置记忆失败', message, tone: 'danger' })
    } finally {
      setBusy('')
    }
  }

  const refreshAll = async () => {
    await Promise.all([detailQuery.reload(true), casesQuery.reload(true)])
  }

  const refreshError = detailQuery.error || (casesQuery.error && !caseData ? casesQuery.error : '')
  const loading = !resolvedCaseId && casesQuery.initialLoading
  const detailLoading = Boolean(resolvedCaseId && detailQuery.initialLoading)

  const pageTitle = caseData?.title || currentSummary?.title || '案例工作台'
  const pageDescription =
    caseData?.summary ||
    '三栏协同处理客户诉求：左侧对话、中间证据与 Agent 分工、右侧审批门禁和恢复控制。'
  const traceId = asString(
    firstDefined(caseData?.trace_id, caseData?.raw.trace_id, asRecord(caseData?.raw.trace).id),
  )
  const amountMinor = caseData ? refundAmountMinor(caseData) : undefined
  const currency = caseData ? refundCurrency(caseData) : 'USD'
  const paymentTarget = caseData ? targetPaymentId(caseData) : ''

  const centerTabs = useMemo(
    () => [
      { value: 'evidence' as const, label: '证据与方案', icon: <FileSearch size={15} />, count: caseData ? caseData.evidence.length : undefined },
      { value: 'agents' as const, label: '计划与 Agent', icon: <UsersRound size={15} />, count: caseData ? caseData.agents.length : undefined },
      { value: 'context' as const, label: '上下文与记忆', icon: <BrainCircuit size={15} />, count: caseData ? caseData.memories.length : undefined },
    ],
    [caseData],
  )

  if (loading) {
    return (
      <div className="page-stack">
        <PageHeader eyebrow="AGENT CASE WORKSPACE" title="案例工作台" description="正在读取案例列表。" />
        <Panel><LoadingBlock rows={8} /></Panel>
      </div>
    )
  }

  if (!resolvedCaseId) {
    return (
      <div className="page-stack">
        <PageHeader
          eyebrow="AGENT CASE WORKSPACE"
          title="案例工作台"
          description="从预设场景创建案例后，可在此查看证据、政策引用、审批与恢复时间线。"
          actions={
            <Button variant="secondary" icon={<RefreshCw size={16} />} onClick={() => void casesQuery.reload(false)}>
              刷新列表
            </Button>
          }
        />
        {casesQuery.error && <ErrorBlock message={casesQuery.error} onRetry={() => void casesQuery.reload(false)} />}
        <Panel>
          <EmptyState
            title="还没有可处理的案例"
            description="选择海外 SaaS 重复扣款、3DS 续费失败、对账差异等场景启动第一条流程。"
            icon={<Sparkles size={24} />}
            action={
              <Button variant="primary" icon={<Plus size={16} />} onClick={() => navigate('/')}>
                前往场景总览
              </Button>
            }
          />
        </Panel>
      </div>
    )
  }

  if (detailLoading) {
    return (
      <div className="page-stack">
        <PageHeader eyebrow="AGENT CASE WORKSPACE" title="案例工作台" description="正在恢复案例检查点与证据。" />
        <Panel><LoadingBlock rows={10} label="正在恢复案例" /></Panel>
      </div>
    )
  }

  if (!caseData) {
    return (
      <div className="page-stack">
        <PageHeader
          eyebrow="AGENT CASE WORKSPACE"
          title="案例工作台"
          actions={
            <Button variant="secondary" icon={<ArrowLeft size={16} />} onClick={() => navigate('/cases')}>
              返回案例列表
            </Button>
          }
        />
        <ErrorBlock
          title="案例加载失败"
          message={detailQuery.error || refreshError || '未能读取当前案例，请确认案例仍然存在。'}
          onRetry={() => void refreshAll()}
        />
      </div>
    )
  }

  const dialogCopy =
    dialogKind === 'approve'
      ? {
          title: '确认批准当前方案',
          description: '批准仅绑定当前方案版本与哈希；若金额、对象或证据发生变化，审批会自动失效。',
          confirmLabel: '确认批准',
          placeholder: '可填写批准备注（选填）',
        }
      : dialogKind === 'return'
        ? {
            title: '退回补充证据',
            description: '退回后当前审批版本失效，需补充证据或资料并重新生成方案。',
            confirmLabel: '确认退回',
            placeholder: '请说明需要补充的资料或证据（必填）',
          }
        : {
            title: '拒绝当前方案',
            description: '拒绝后不会触发任何资金动作，决定会保留在审计时间线中。',
            confirmLabel: '确认拒绝',
            placeholder: '请填写拒绝原因（必填）',
          }

  return (
    <div className="page-stack case-workspace-page" data-mobile-view={mobileView}>
      <PageHeader
        eyebrow="AGENT CASE WORKSPACE"
        title={pageTitle}
        description={pageDescription}
        actions={
          <>
            <Button variant="secondary" icon={<ArrowLeft size={16} />} onClick={() => navigate('/')}>
              场景总览
            </Button>
            {traceId && (
              <Link
                to={`/tracing?trace=${encodeURIComponent(traceId)}&case=${encodeURIComponent(caseData.id)}`}
                className="btn btn-secondary btn-md"
              >
                <Fingerprint size={16} />
                <span>查看 Trace</span>
              </Link>
            )}
            <Button
              variant="secondary"
              icon={<RefreshCw size={16} className={detailQuery.refreshing ? 'spin' : ''} />}
              loading={detailQuery.refreshing}
              onClick={() => void refreshAll()}
            >
              刷新
            </Button>
          </>
        }
      />

      {!canWrite && (
        <div className="readonly-banner" role="status">
          <LockKeyhole size={16} />
          <span>
            {role === 'release'
              ? '当前为发布管理员：可执行故障注入；客户对话、审批、退款与移交由运营或风控/财务角色处理。'
              : role === 'audit'
                ? '当前为审计查看者：可查看证据、对话、审批与追踪，所有写操作均已禁用。'
                : '当前角色仅可查看本案例；审批与资金相关写操作受限。'}
          </span>
        </div>
      )}

      <div className="case-toolbar">
        <div className="case-toolbar-left">
          <SelectField
            label="切换案例"
            value={resolvedCaseId}
            onChange={(nextId) => nextId && navigate(`/cases/${encodeURIComponent(nextId)}`)}
            className="case-select"
            hideLabel
          >
            {cases.map((item) => (
              <option value={item.id} key={item.id}>
                {item.title} · {item.status} · {item.id}
              </option>
            ))}
          </SelectField>
          <StatusBadge status={caseData.status} />
          {caseData.risk_level && <StatusBadge status={caseData.risk_level} subtle />}
          {caseData.active_fault || caseData.raw.active_fault ? (
            <span className="toolbar-alert"><AlertCircle size={14} /> 已注入故障</span>
          ) : null}
        </div>
        <div className="case-toolbar-right">
          <span className="toolbar-meta">
            更新于 <time className="mono">{formatDateTime(caseData.updated_at)}</time>
          </span>
          <span className="toolbar-meta">
            目标金额 <strong className="mono">{amountMinor !== undefined ? formatMinor(amountMinor, currency) : '--'}</strong>
          </span>
          <Button variant="primary" size="sm" icon={<Plus size={15} />} onClick={() => navigate('/')}>
            启动新场景
          </Button>
        </div>
      </div>

      {refreshError && (
        <div className="inline-refresh-error" role="alert">
          <span>案例刷新失败，当前显示最近一次成功读取的状态：{refreshError}</span>
          <button type="button" onClick={() => void refreshAll()}>重试</button>
        </div>
      )}

      <div className="case-mobile-tabs" role="tablist" aria-label="案例工作区视图">
        <button type="button" role="tab" aria-selected={mobileView === 'chat'} className={mobileView === 'chat' ? 'is-active' : ''} onClick={() => setMobileView('chat')}>
          <MessageSquareText size={16} /> 客户对话
        </button>
        <button type="button" role="tab" aria-selected={mobileView === 'center'} className={mobileView === 'center' ? 'is-active' : ''} onClick={() => setMobileView('center')}>
          <Scale size={16} /> 证据与计划
        </button>
        <button type="button" role="tab" aria-selected={mobileView === 'action'} className={mobileView === 'action' ? 'is-active' : ''} onClick={() => setMobileView('action')}>
          <ShieldCheck size={16} /> 审批与操作
        </button>
      </div>

      <div className="case-grid">
        <div className="case-slot case-slot-chat">
          <ChatColumn
            caseData={caseData}
            canWrite={canWrite}
            sending={busy === 'message'}
            sendError={sendError}
            onSend={handleSend}
          />
        </div>

        <div className="case-slot case-slot-center">
          <section className="case-column center-column" aria-label="证据、计划与协作">
            <div className="center-column-head">
              <div className="center-column-title">
                <span className="column-icon"><Layers3 size={18} /></span>
                <div>
                  <div className="eyebrow">EVIDENCE & ORCHESTRATION</div>
                  <h2>证据、方案与 Agent 协作</h2>
                </div>
              </div>
              <span className="mini-chip"><ShieldCheck size={12} /> 结构化输出</span>
            </div>
            <div className="center-tabs-wrap">
              <SimpleTabs tabs={centerTabs} value={centerTab} onChange={setCenterTab} label="证据与 Agent 面板" />
            </div>
            <div className="center-column-scroll">
              {centerTab === 'evidence' && <EvidencePanel caseData={caseData} />}
              {centerTab === 'agents' && <AgentPanel caseData={caseData} />}
              {centerTab === 'context' && (
                <ContextPanel
                  caseData={caseData}
                  canWrite={canWrite}
                  busy={busy}
                  memoryActionsEnabled={memoryActionsEnabled}
                  onAddMemory={handleAddMemory}
                  onDeleteMemory={handleDeleteMemory}
                  onResetMemories={async () => {
                    setMemoryResetError('')
                    setMemoryResetOpen(true)
                  }}
                />
              )}
            </div>
          </section>
        </div>

        <div className="case-slot case-slot-action">
          <ControlColumn
            caseData={caseData}
            canWrite={canWrite}
            canFault={canFault}
            busy={busy}
            actionError={actionError}
            onAction={handlePrimaryAction}
            onCancel={handleCancelRun}
            onFault={handleFault}
            onHandoff={handleHandoff}
            onOpenApproval={openApprovalDialog}
          />
        </div>
      </div>

      <div className="case-bottom-line">
        <div>
          <Bot size={14} />
          模型只生成候选方案，金额、审批与资金副作用由确定性业务服务控制。
        </div>
        <div>
          <span>阻塞原因：</span>
          <strong>{blockerMessage(caseData)}</strong>
          {approvalStatus(caseData) && <span> · 审批状态 {approvalStatus(caseData)}</span>}
          {paymentTarget && <span> · 支付对象 <code>{paymentTarget}</code></span>}
        </div>
      </div>

      <ConfirmDialog
        open={dialogKind !== null}
        title={dialogCopy.title}
        description={dialogCopy.description}
        confirmLabel={dialogCopy.confirmLabel}
        tone={dialogKind === 'reject' ? 'danger' : 'primary'}
        loading={Boolean(dialogKind && busy === dialogKind)}
        onClose={() => {
          if (!busy) {
            setDialogKind(null)
            setDialogError('')
          }
        }}
        onConfirm={() => void confirmApproval()}
      >
        <div className="approval-dialog-summary">
          <div>
            <span>建议结论</span>
            <strong>{asString(firstDefined(caseData.approval?.conclusion, caseData.proposal?.recommended_action, caseData.proposal?.action), '当前结构化方案')}</strong>
          </div>
          <div>
            <span>退款金额</span>
            <strong className="mono">{amountMinor !== undefined ? formatMinor(amountMinor, currency) : '--'}</strong>
          </div>
          <div>
            <span>支付对象</span>
            <strong className="mono">{paymentTarget || '--'}</strong>
          </div>
          <div>
            <span>绑定方案</span>
            <strong className="mono">
              {asString(firstDefined(caseData.approval?.plan_version, caseData.approval?.version, caseData.proposal?.plan_version), '--')}
            </strong>
          </div>
        </div>
        <div className="field-group dialog-reason-field">
          <label htmlFor="approval-reason">{dialogKind === 'approve' ? '审批备注（选填）' : '处理原因（必填）'}</label>
          <textarea
            id="approval-reason"
            rows={3}
            value={dialogReason}
            onChange={(event) => {
              setDialogReason(event.target.value)
              setDialogError('')
            }}
            placeholder={dialogCopy.placeholder}
            aria-invalid={Boolean(dialogError)}
            aria-describedby={dialogError ? 'approval-reason-error' : undefined}
          />
          {dialogError && <span className="field-error" id="approval-reason-error" role="alert">{dialogError}</span>}
        </div>
        {dialogKind === 'approve' && (
          <div className="dialog-impact-note">
            <ShieldCheck size={15} />
            <span>批准后仅允许执行当前绑定版本；同一幂等键重复提交不会产生第二笔退款。</span>
          </div>
        )}
      </ConfirmDialog>

      <ConfirmDialog
        open={memoryResetOpen}
        title="重置当前客户长期记忆"
        description="将删除该客户在全部案例中共享的长期偏好，不影响案例事实、订单、支付、退款、政策与账本记录。"
        confirmLabel="确认重置"
        tone="danger"
        loading={busy === 'memory-reset'}
        onClose={() => {
          if (!busy) {
            setMemoryResetOpen(false)
            setMemoryResetError('')
          }
        }}
        onConfirm={() => void confirmResetMemories()}
      >
        <div className="dialog-impact-note">
          <ShieldCheck size={15} />
          <span>当前客户共有 {caseData.memories.length} 条长期偏好，重置后不可恢复，并会记录操作者和审计事件。</span>
        </div>
        {memoryResetError && <span className="field-error" role="alert">{memoryResetError}</span>}
      </ConfirmDialog>
    </div>
  )
}
