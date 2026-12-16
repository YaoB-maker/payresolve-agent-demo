import {
  Activity,
  AlertTriangle,
  ArrowRight,
  Ban,
  CheckCircle2,
  ChevronRight,
  CircleDollarSign,
  Clock3,
  DatabaseZap,
  FileSearch,
  Fingerprint,
  FlaskConical,
  GitCommitHorizontal,
  History,
  LockKeyhole,
  Play,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  Siren,
  Undo2,
  UserCheck,
  XCircle,
  Zap,
} from 'lucide-react'
import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  asNumber,
  asRecord,
  asString,
  firstDefined,
  isRecord,
  type CaseDetail,
  type UnknownRecord,
} from '../../types'
import { formatDateTime, formatDuration, formatMinor } from '../../format'
import { Button, EmptyState, InlineNotice, KeyValue, SelectField, StatusBadge } from '../ui'
import {
  FAULT_OPTIONS,
  activeFaultValue,
  approvalStatus,
  approvalThresholdMinor,
  blockerMessage,
  faultLabel,
  isApprovalPending,
  planHash,
  planVersion,
  primaryActionFor,
  refundAmountMinor,
  refundCurrency,
  targetPaymentId,
  timelineFields,
} from './caseHelpers'

type ApprovalDialogKind = 'approve' | 'return' | 'reject'

function reasonList(value: unknown): string[] {
  if (!value) return []
  if (Array.isArray(value)) {
    return value
      .map((item) => {
        if (typeof item === 'string') return item
        if (isRecord(item)) {
          return asString(firstDefined(item.message, item.reason, item.description, item.label, item.rule, JSON.stringify(item)))
        }
        return asString(item)
      })
      .filter(Boolean)
  }
  if (typeof value === 'string') return [value]
  if (isRecord(value)) {
    const label = asString(firstDefined(value.message, value.reason, value.summary, value.level))
    return label ? [label] : []
  }
  return []
}

function approvalConclusion(caseData: CaseDetail): string {
  const approval = caseData.approval ?? {}
  const proposal = caseData.proposal ?? {}
  const raw = caseData.raw
  const direct = firstDefined(
    approval.conclusion,
    approval.recommendation,
    approval.recommended_action,
    approval.action,
    proposal.recommended_action,
    proposal.action,
    proposal.decision,
    raw.recommended_action,
    raw.conclusion,
  )
  if (isRecord(direct)) return asString(firstDefined(direct.label, direct.title, direct.description, direct.action, direct.type))
  const text = asString(direct)
  const labels: Record<string, string> = {
    refund_duplicate_payment: '仅退还重复的支付',
    refund_duplicate: '仅退还重复扣款',
    refund: '执行退款',
    issue_refund: '发起退款',
    manual_review: '转人工复核',
    no_refund_retry_later: '不退款，稍后重试',
  }
  return labels[text.toLowerCase()] ?? text.replace(/[_-]+/g, ' ')
}

function timelineIcon(event: UnknownRecord, status: string) {
  const normalized = `${status} ${asString(firstDefined(event.type, event.event, event.action))}`.toLowerCase()
  if (/fail|error|reject|decline|blocked/.test(normalized)) return <XCircle size={15} />
  if (/approv|success|resolv|closed|complete/.test(normalized)) return <CheckCircle2 size={15} />
  if (/fault|timeout|webhook|retry/.test(normalized)) return <FlaskConical size={15} />
  if (/manual|approval|waiting|pending/.test(normalized)) return <Clock3 size={15} />
  if (/execute|refund|payment/.test(normalized)) return <CircleDollarSign size={15} />
  return <GitCommitHorizontal size={15} />
}

export function ControlColumn({
  caseData,
  canWrite,
  canFault,
  busy,
  actionError,
  onAction,
  onCancel,
  onFault,
  onHandoff,
  onOpenApproval,
}: {
  caseData: CaseDetail
  canWrite: boolean
  canFault: boolean
  busy: string
  actionError: string
  onAction: (action: 'run' | 'execute' | 'resume') => Promise<void>
  onCancel: () => Promise<void>
  onFault: (faultType: string) => Promise<void>
  onHandoff: (toRole: string, note: string) => Promise<boolean>
  onOpenApproval: (kind: ApprovalDialogKind) => void
}) {
  const [faultType, setFaultType] = useState<string>(FAULT_OPTIONS[0].value)
  const [handoffRole, setHandoffRole] = useState('risk')
  const [handoffNote, setHandoffNote] = useState('')
  const [handoffError, setHandoffError] = useState('')
  const activeFault = activeFaultValue(caseData)
  const approval = caseData.approval
  const pending = isApprovalPending(caseData)
  const approvalState = approvalStatus(caseData)
  const amountMinor = refundAmountMinor(caseData)
  const currency = refundCurrency(caseData)
  const paymentId = targetPaymentId(caseData)
  const threshold = approvalThresholdMinor(caseData)
  const version = planVersion(caseData)
  const hash = planHash(caseData)
  const conclusion = approvalConclusion(caseData)
  const primaryAction = primaryActionFor(caseData)
  const raw = caseData.raw
  const runControl = asRecord(firstDefined(raw.run_control, asRecord(raw.context).run_control))
  const runCancelled = runControl.cancelled === true
  const canCancelRun = canWrite && !['RESOLVED', 'CLOSED'].includes(caseData.status) && !runCancelled
  const traceId = asString(firstDefined(caseData.trace_id, raw.trace_id, raw.last_trace_id, asRecord(raw.trace).id))

  const riskReasons = useMemo(() => {
    const approvalRecord = approval ?? {}
    const proposalRecord = caseData.proposal ?? {}
    return reasonList(
      firstDefined(
        approvalRecord.risk_reasons,
        approvalRecord.reasons,
        approvalRecord.risk_notes,
        approvalRecord.checks,
        approvalRecord.reason,
        proposalRecord.risk_reasons,
        raw.risk_reasons,
        raw.approval_reasons,
      ),
    )
  }, [approval, caseData.proposal, raw])

  const evidenceSummary = asString(
    firstDefined(
      approval?.evidence_summary,
      approval?.evidence,
      caseData.proposal?.evidence_summary,
      caseData.proposal?.summary,
      raw.evidence_summary,
    ),
  )
  const impact = asString(
    firstDefined(
      approval?.irreversible_impact,
      approval?.impact,
      approval?.impact_summary,
      approval?.warning,
      raw.irreversible_impact,
    ),
    '批准后会触发一次受幂等保护的本地模拟退款；不会产生真实资金流。',
  )
  const decisionBy = asString(
    firstDefined(
      approval?.decided_by,
      approval?.actor,
      approval?.reviewed_by,
      approval?.approved_by,
      approval?.rejected_by,
    ),
  )
  const decisionAt = asString(
    firstDefined(approval?.decided_at, approval?.reviewed_at, approval?.approved_at, approval?.updated_at),
  )
  const decisionReason = asString(firstDefined(approval?.decision_reason, approval?.reason, approval?.note))

  const selectedFault = FAULT_OPTIONS.find((option) => option.value === faultType) ?? FAULT_OPTIONS[0]

  const submitHandoff = async () => {
    const note = handoffNote.trim()
    if (!note) {
      setHandoffError('请填写移交原因、待办事项或需补充的证据。')
      return
    }
    setHandoffError('')
    const succeeded = await onHandoff(handoffRole, note)
    if (succeeded) setHandoffNote('')
  }

  const primaryLabel =
    primaryAction === 'execute'
      ? '执行获批退款'
      : primaryAction === 'resume'
        ? caseData.status === 'QUERYING_OUTCOME'
          ? '查询结果并恢复'
          : caseData.status === 'MANUAL_REVIEW'
            ? '恢复人工处理'
            : '恢复处理'
        : '运行 Agent'

  const primaryDescription =
    primaryAction === 'execute'
      ? '系统将校验审批哈希与可退额度，以持久化幂等键提交一次渠道退款。'
      : primaryAction === 'resume'
        ? '系统从持久化检查点继续，不会重复执行已完成的资金步骤。'
        : primaryAction === 'run'
          ? '启动确定性工作流，聚合业务证据、检索政策并生成结构化候选方案。'
          : ''

  const primaryIcon =
    primaryAction === 'execute' ? (
      <Zap size={16} />
    ) : primaryAction === 'resume' ? (
      <RotateCcw size={16} />
    ) : (
      <Play size={16} fill="currentColor" />
    )

  const timeline = caseData.timeline

  return (
    <section className="case-column control-column" aria-label="案例状态与操作">
      <div className="column-head">
        <div>
          <div className="eyebrow">STATE & CONTROLS</div>
          <h2>状态与操作</h2>
        </div>
        <StatusBadge status={caseData.status} />
      </div>

      <div className="control-scroll">
        <div className="state-card">
          <div className="state-card-top">
            <div className="state-pulse" aria-hidden="true">
              <Activity size={17} />
            </div>
            <div>
              <span className="state-kicker">当前阻塞与下一步</span>
              <strong>{blockerMessage(caseData)}</strong>
            </div>
          </div>
          {activeFault && (
            <div className="active-fault-banner">
              <AlertTriangle size={15} />
              <span>当前注入故障：<strong>{faultLabel(activeFault)}</strong></span>
            </div>
          )}
          <dl className="state-kv-grid">
            <KeyValue label="案例金额">
              <span className="mono">
                {amountMinor !== undefined ? formatMinor(amountMinor, currency) : caseData.amount_minor !== undefined ? formatMinor(caseData.amount_minor, caseData.currency) : '--'}
              </span>
            </KeyValue>
            <KeyValue label="目标支付" mono>{paymentId || '--'}</KeyValue>
            <KeyValue label="方案版本" mono>{version || '--'}</KeyValue>
            <KeyValue label="方案哈希" mono>{hash ? `${hash.slice(0, 10)}…` : '--'}</KeyValue>
          </dl>
          {traceId && (
            <Link className="trace-link" to={`/tracing?trace=${encodeURIComponent(traceId)}&case=${encodeURIComponent(caseData.id)}`}>
              <Fingerprint size={14} />
              <span className="mono">{traceId}</span>
              <ArrowRight size={14} />
            </Link>
          )}
        </div>

        {actionError && (
          <div className="action-error-banner" role="alert">
            <XCircle size={16} />
            <div>
              <strong>操作未完成</strong>
              <p>{actionError}</p>
            </div>
          </div>
        )}

        <div className={`control-card approval-card${pending ? ' is-pending' : ''}`}>
          <div className="control-card-head">
            <div>
              <span className="eyebrow">HUMAN GATE</span>
              <h3>人工审批卡</h3>
            </div>
            {approval ? (
              <StatusBadge status={approvalState || (pending ? 'WAITING_APPROVAL' : 'DECIDED')} />
            ) : pending ? (
              <StatusBadge status="WAITING_APPROVAL" />
            ) : (
              <StatusBadge status="NONE" label="无待审批项" subtle />
            )}
          </div>

          {approval || pending ? (
            <>
              <div className="approval-hero">
                <span className="approval-hero-icon"><ShieldCheck size={20} /></span>
                <div>
                  <span>建议结论</span>
                  <strong>{conclusion || '等待审批人确认当前方案'}</strong>
                </div>
              </div>
              <dl className="approval-kv">
                <KeyValue label="退款金额">
                  <span className="money-emphasis">{amountMinor !== undefined ? formatMinor(amountMinor, currency) : '--'}</span>
                </KeyValue>
                <KeyValue label="支付对象" mono>{paymentId || '--'}</KeyValue>
                <KeyValue label="自动处理阈值">
                  {threshold !== undefined ? `≤ ${formatMinor(threshold, currency)}` : '超过上限或异常需人工'}
                </KeyValue>
                <KeyValue label="绑定版本" mono>{version ? `v${version.replace(/^v/i, '')}` : '--'}</KeyValue>
              </dl>
              <div className="approval-detail">
                <span className="approval-detail-label">依据摘要</span>
                <p>{evidenceSummary || `${caseData.evidence.length} 项业务证据，${caseData.policies.length} 条适用政策引用。`}</p>
              </div>
              <div className="approval-detail">
                <span className="approval-detail-label">不可逆影响</span>
                <p>{impact}</p>
              </div>
              {riskReasons.length > 0 && (
                <div className="risk-reasons">
                  <span className="approval-detail-label">风险与触发原因</span>
                  <ul>
                    {riskReasons.map((reason, index) => (
                      <li key={`${reason}-${index}`}><AlertTriangle size={13} /> {reason}</li>
                    ))}
                  </ul>
                </div>
              )}
              {pending ? (
                <div className="approval-actions">
                  <Button
                    variant="primary"
                    icon={<CheckCircle2 size={16} />}
                    disabled={!canWrite || Boolean(busy)}
                    loading={busy === 'approve'}
                    onClick={() => onOpenApproval('approve')}
                  >
                    批准方案
                  </Button>
                  <Button
                    variant="secondary"
                    icon={<Undo2 size={16} />}
                    disabled={!canWrite || Boolean(busy)}
                    loading={busy === 'return'}
                    onClick={() => onOpenApproval('return')}
                  >
                    退回补充
                  </Button>
                  <Button
                    variant="danger-quiet"
                    icon={<Ban size={16} />}
                    disabled={!canWrite || Boolean(busy)}
                    loading={busy === 'reject'}
                    onClick={() => onOpenApproval('reject')}
                  >
                    拒绝
                  </Button>
                </div>
              ) : (
                <div className={`approval-decision approval-decision-${approvalState.toLowerCase()}`}>
                  <UserCheck size={16} />
                  <div>
                    <strong>审批已记录：{decisionBy || approvalState || '已处理'}</strong>
                    <span>
                      {decisionAt ? formatDateTime(decisionAt) : '时间未返回'}
                      {decisionReason ? ` · ${decisionReason}` : ''}
                    </span>
                  </div>
                </div>
              )}
              {!canWrite && (
                <div className="readonly-note"><LockKeyhole size={13} /> 只有运营专员与风控/财务复核人可批准、退回或拒绝。</div>
              )}
            </>
          ) : (
            <div className="approval-empty">
              <span><ShieldCheck size={18} /></span>
              <div>
                <strong>当前没有待审批方案</strong>
                <p>
                  {['CLOSED', 'RESOLVED'].includes(caseData.status)
                    ? '案例已进入终态，历史审批记录保持只读。'
                    : '当金额超过阈值、资料冲突或风险异常时，系统会在此生成绑定版本的审批卡。'}
                </p>
              </div>
            </div>
          )}
        </div>

        <div className="control-card next-step-card">
          <div className="control-card-head">
            <div>
              <span className="eyebrow">NEXT BEST ACTION</span>
              <h3>受控执行与恢复</h3>
            </div>
            <span className="mini-chip"><LockKeyhole size={12} /> 服务端校验</span>
          </div>

          {primaryAction ? (
            <>
              <div className="next-step-copy">
                <strong>{primaryLabel}</strong>
                <p>{primaryDescription}</p>
              </div>
              <Button
                variant={primaryAction === 'execute' ? 'teal' : 'primary'}
                size="lg"
                icon={primaryIcon}
                loading={busy === primaryAction}
                disabled={!canWrite || (Boolean(busy) && busy !== primaryAction)}
                onClick={() => void onAction(primaryAction)}
                className="full-width-btn"
              >
                {primaryLabel}
              </Button>
              {!canWrite && (
                <div className="readonly-note"><LockKeyhole size={13} /> 只有运营专员与风控/财务复核人可运行 Agent 或执行退款。</div>
              )}
              {caseData.status === 'READY_TO_EXECUTE' && (
                <div className="idempotency-note">
                  <Fingerprint size={14} /> 快速重复点击只产生一次退款效果。
                </div>
              )}
              {canCancelRun && (
                <button
                  type="button"
                  className="text-action cancel-run-action"
                  disabled={!canWrite || Boolean(busy)}
                  onClick={() => void onCancel()}
                >
                  <Ban size={13} /> 取消本次运行并转人工
                </button>
              )}
            </>
          ) : caseData.status === 'WAITING_APPROVAL' ? (
            <>
              <InlineNotice tone="warning" title="等待人工决定">
                请先在上方审批卡批准、退回补充或拒绝当前方案版本。
              </InlineNotice>
              {canCancelRun && (
                <button
                  type="button"
                  className="text-action cancel-run-action"
                  disabled={!canWrite || Boolean(busy)}
                  onClick={() => void onCancel()}
                >
                  <Ban size={13} /> 取消本次运行并转人工
                </button>
              )}
            </>
          ) : (
            <InlineNotice
              tone={['CLOSED', 'RESOLVED', 'ARCHIVED'].includes(caseData.status) ? 'success' : 'info'}
              title={caseData.status === 'RESOLVED' ? '业务目标已完成' : caseData.status === 'CLOSED' ? '案例已归档' : '当前无需执行'}
            >
              {blockerMessage(caseData)}
            </InlineNotice>
          )}

          {primaryAction && primaryAction !== 'run' && caseData.status !== 'READY_TO_EXECUTE' && (
            <div className="secondary-recovery-row">
              <span>也可检查状态后重新查询</span>
              <button type="button" className="text-action" disabled={!canWrite || Boolean(busy)} onClick={() => void onAction('resume')}>
                <RefreshCw size={13} /> 查询/恢复
              </button>
            </div>
          )}
        </div>

        <div className="control-card fault-card">
          <div className="control-card-head">
            <div>
              <span className="eyebrow">FAULT LAB</span>
              <h3>故障实验台</h3>
            </div>
            {activeFault ? (
              <StatusBadge status="warning" label="已注入" subtle />
            ) : (
              <span className="mini-chip">本地模拟</span>
            )}
          </div>
          <p className="fault-intro">
            注入后观察系统如何查询结果、去重、防止状态倒退或转人工，不会产生真实资金动作。
          </p>
          {activeFault && (
            <div className="fault-active-row">
              <Siren size={15} />
              <span>当前案例故障：<strong>{faultLabel(activeFault)}</strong></span>
            </div>
          )}
          <SelectField
            label="选择故障类型"
            value={faultType}
            onChange={setFaultType}
            className="fault-select"
          >
            {FAULT_OPTIONS.map((option) => (
              <option value={option.value} key={option.value}>
                {option.label} · {option.value}
              </option>
            ))}
          </SelectField>
          <div className="fault-description">
            <DatabaseZap size={15} />
            <span>{selectedFault.description}</span>
          </div>
          <Button
            variant="danger-quiet"
            icon={<Zap size={15} />}
            loading={busy === 'fault'}
            disabled={!canFault || (Boolean(busy) && busy !== 'fault')}
            onClick={() => void onFault(faultType)}
            className="full-width-btn"
          >
            注入故障并记录
          </Button>
          {!canFault && (
            <div className="readonly-note"><LockKeyhole size={13} /> 故障注入由发布管理员执行。</div>
          )}
        </div>

        <div className="control-card handoff-card">
          <div className="control-card-head">
            <div>
              <span className="eyebrow">CROSS-ROLE HANDOFF</span>
              <h3>跨角色协作与移交</h3>
            </div>
            <span className="mini-chip"><UserCheck size={12} /> 记录审计</span>
          </div>
          <p className="fault-intro">将当前案例移交运营、风控/财务、发布管理员或审计角色，并保留原因与时间线。</p>
          <SelectField label="移交目标角色" value={handoffRole} onChange={setHandoffRole}>
            <option value="operator">运营专员 · operator</option>
            <option value="risk">风控/财务复核人 · risk</option>
            <option value="release">平台/发布管理员 · release</option>
            <option value="audit">审计查看者 · audit</option>
          </SelectField>
          <div className="field-group">
            <label htmlFor="case-handoff-note">移交说明（必填）</label>
            <textarea
              id="case-handoff-note"
              rows={2}
              value={handoffNote}
              disabled={!canWrite || Boolean(busy)}
              placeholder="说明需要复核的事实、风险或下一步操作…"
              onChange={(event) => {
                setHandoffNote(event.target.value)
                setHandoffError('')
              }}
              aria-invalid={Boolean(handoffError)}
              aria-describedby={handoffError ? 'case-handoff-error' : undefined}
            />
            {handoffError && <span className="field-error" id="case-handoff-error" role="alert">{handoffError}</span>}
          </div>
          <Button
            variant="secondary"
            icon={<ArrowRight size={15} />}
            loading={busy === 'handoff'}
            disabled={!canWrite || (Boolean(busy) && busy !== 'handoff')}
            onClick={() => void submitHandoff()}
            className="full-width-btn"
          >
            提交跨角色移交
          </Button>
          {!canWrite && (
            <div className="readonly-note"><LockKeyhole size={13} /> 只有运营专员与风控/财务复核人可发起移交。</div>
          )}
        </div>

        <div className="control-card timeline-card">
          <div className="control-card-head">
            <div>
              <span className="eyebrow">AUDIT TIMELINE</span>
              <h3>状态与审计时间线</h3>
            </div>
            <span className="count-pill">{timeline.length} 条</span>
          </div>
          {timeline.length === 0 ? (
            <EmptyState
              title="暂无时间线记录"
              description="状态迁移、审批、工具调用和执行结果会追加到这里。"
              icon={<History size={21} />}
            />
          ) : (
            <ol className="audit-timeline">
              {timeline.map((event, index) => {
                const fields = timelineFields(event)
                const status = fields.status || fields.to
                const duration = firstDefined(event.duration_ms, event.elapsed_ms, event.latency_ms)
                return (
                  <li key={asString(event.id, `timeline-${index}`)}>
                    <span className={`timeline-marker${/fail|error|reject|blocked/i.test(status) ? ' is-danger' : ''}`}>
                      {timelineIcon(event, status)}
                    </span>
                    <div className="timeline-entry">
                      <div className="timeline-entry-head">
                        <strong>{fields.title.replace(/[_-]+/g, ' ')}</strong>
                        <time className="mono">{formatDateTime(fields.time)}</time>
                      </div>
                      {(fields.from || fields.to) && (
                        <div className="timeline-transition">
                          {fields.from && <StatusBadge status={fields.from} subtle dot={false} />}
                          {fields.from && <ChevronRight size={13} />}
                          {fields.to && <StatusBadge status={fields.to} subtle dot={false} />}
                        </div>
                      )}
                      {fields.detail && <p>{fields.detail}</p>}
                      <div className="timeline-meta">
                        {fields.actor && <span><UserCheck size={12} /> {fields.actor}</span>}
                        {duration !== undefined && <span><Clock3 size={12} /> {formatDuration(duration)}</span>}
                        {asString(event.trace_id) && (
                          <Link to={`/tracing?trace=${encodeURIComponent(asString(event.trace_id))}`}>
                            Trace <ArrowRight size={11} />
                          </Link>
                        )}
                      </div>
                    </div>
                  </li>
                )
              })}
            </ol>
          )}
        </div>
      </div>
    </section>
  )
}
