import {
  AlertTriangle,
  ArrowRight,
  CalendarClock,
  CheckCircle2,
  Clock3,
  FilePenLine,
  FileText,
  Gavel,
  Send,
  ShieldAlert,
  Sparkles,
  XCircle,
} from 'lucide-react'
import { useMemo, useState } from 'react'
import { asRecord, firstDefined, type UnknownRecord } from '../../types'
import { formatDate, formatDateTime, formatMinor } from '../../format'
import {
  Button,
  ConfirmDialog,
  EmptyState,
  ErrorBlock,
  KeyValue,
  MetricCard,
  Panel,
  PanelHeader,
  SearchInput,
  SelectField,
  StatusBadge,
} from '../ui'
import { currencyOf, extractList, pickArray, pickNumber, pickText } from './financeHelpers'

const STAGES = ['通知接收', '证据归集', '草稿就绪', '人工提交', '结果回写']

function disputeStatus(dispute: UnknownRecord): string {
  return pickText(dispute, ['status', 'state', 'stage'], 'PENDING').toUpperCase()
}

function lifecycleIndex(dispute: UnknownRecord): number {
  const status = disputeStatus(dispute).toLowerCase().replace(/[\s-]+/g, '_')
  const stage = pickText(dispute, ['lifecycle_stage', 'stage_index', 'phase'], '').toLowerCase()
  if (/won|lost|closed|resolved|outcome/.test(status) || /outcome|result|回写/.test(stage)) return 4
  if (/submitted|pending_review|under_review|sent/.test(status) || /submit|提交/.test(stage)) return 3
  if (/draft|ready/.test(status) || /draft|草稿/.test(stage)) return 2
  if (/evidence|collecting|review|preparing/.test(status) || /evidence|归集/.test(stage)) return 1
  return 0
}

function draftText(dispute: UnknownRecord): string {
  const direct = firstDefined(
    dispute.draft,
    dispute.evidence_draft,
    dispute.draft_content,
    dispute.draft_text,
    dispute.appeal_draft,
    dispute.dispute_draft,
  )
  if (typeof direct === 'string') return direct
  if (direct && typeof direct === 'object') {
    const record = asRecord(direct)
    return pickText(record, ['content', 'text', 'body', 'draft'], '')
  }
  return ''
}

function evidenceList(dispute: UnknownRecord): unknown[] {
  const direct = pickArray(dispute, ['evidence_items', 'evidence', 'materials', 'documents'])
  if (direct.length > 0) return direct
  if (!draftText(dispute)) return []
  const metadata = asRecord(dispute.metadata)
  const history = Array.isArray(metadata.draft_history) ? metadata.draft_history : []
  const latest = asRecord(history[history.length - 1])
  const snapshot = asRecord(latest.evidence_snapshot)
  return [
    {
      title: '订单与支付快照',
      summary: [snapshot.order_id, snapshot.payment_id].filter(Boolean).join(' · ') || '订单与捕获记录已纳入草稿',
      status: 'collected',
    },
    {
      title: '履约与交付证据',
      summary: '履约状态、履约次数、签收确认与物流参考已纳入草稿',
      status: 'collected',
    },
    {
      title: '客户沟通记录',
      summary: '取当前案例最近 5 条客户来信，按时间与原文摘录',
      status: 'collected',
    },
    {
      title: '适用政策依据',
      summary: 'POL-DIS-008 v2 §9.1 与本地模拟提交边界',
      status: 'cited',
    },
  ]
}

export function DisputesTab({
  payload,
  error,
  canWrite,
  canRisk,
  busy,
  onDraft,
  onSubmit,
  onOutcome,
  onRetry,
}: {
  payload: unknown
  error?: string
  canWrite: boolean
  canRisk: boolean
  busy: string
  onDraft: (id: string, tone: string) => Promise<boolean>
  onSubmit: (id: string, note: string) => Promise<boolean>
  onOutcome: (id: string, outcome: 'won' | 'lost', note: string) => Promise<boolean>
  onRetry: () => void
}) {
  const disputes = useMemo(() => extractList(payload, ['disputes', 'chargebacks']), [payload])
  const [selectedId, setSelectedId] = useState('')
  const [search, setSearch] = useState('')
  const [statusFilter, setStatusFilter] = useState('all')
  const [tone, setTone] = useState('formal')
  const [submitTarget, setSubmitTarget] = useState<UnknownRecord | null>(null)
  const [submitNote, setSubmitNote] = useState('')
  const [outcomeNote, setOutcomeNote] = useState('')
  const [outcomeError, setOutcomeError] = useState('')
  const [outcomeTarget, setOutcomeTarget] = useState<{
    dispute: UnknownRecord
    id: string
    outcome: 'won' | 'lost'
  } | null>(null)

  const filtered = useMemo(() => {
    const keyword = search.trim().toLowerCase()
    return disputes.filter((dispute) => {
      const status = disputeStatus(dispute)
      if (statusFilter !== 'all' && status !== statusFilter) return false
      if (!keyword) return true
      return JSON.stringify(dispute).toLowerCase().includes(keyword)
    })
  }, [disputes, search, statusFilter])

  const selected =
    filtered.find((dispute) => pickText(dispute, ['id', 'dispute_id', 'case_id'], '') === selectedId) ??
    disputes.find((dispute) => pickText(dispute, ['id', 'dispute_id', 'case_id'], '') === selectedId) ??
    filtered[0] ??
    disputes[0] ??
    null

  const openCount = disputes.filter((dispute) => lifecycleIndex(dispute) < 4).length
  const readyCount = disputes.filter((dispute) => lifecycleIndex(dispute) === 2).length
  const submittedCount = disputes.filter((dispute) => lifecycleIndex(dispute) >= 3).length
  const wonCount = disputes.filter((dispute) => /won/i.test(disputeStatus(dispute))).length
  const lostCount = disputes.filter((dispute) => /lost/i.test(disputeStatus(dispute))).length
  const statuses = Array.from(new Set(disputes.map((item) => disputeStatus(item)).filter(Boolean)))
  const selectedIdValue = selected ? pickText(selected, ['id', 'dispute_id', 'case_id'], '') : ''
  const selectedDraft = selected ? draftText(selected) : ''
  const selectedStatus = selected ? disputeStatus(selected) : ''
  const selectedStage = selected ? lifecycleIndex(selected) : 0
  const selectedSubmitted = selectedStage >= 3
  const selectedFinalOutcome = /won|lost/i.test(selectedStatus)
  const selectedCurrency = selected ? currencyOf(selected) : 'USD'
  const selectedEvidence = selected ? evidenceList(selected) : []
  const submissionLoading = Boolean(selected && busy === `dispute-submit:${selectedIdValue}`)
  const draftLoading = Boolean(selected && busy === `dispute-draft:${selectedIdValue}`)
  const outcomeLoading = Boolean(
    outcomeTarget &&
    busy === `dispute-outcome:${outcomeTarget.id}`,
  )

  const handleConfirmSubmit = async () => {
    if (!selected) return
    const succeeded = await onSubmit(selectedIdValue, submitNote.trim())
    if (succeeded) {
      setSubmitTarget(null)
      setSubmitNote('')
    }
  }

  const handleConfirmOutcome = async () => {
    if (!outcomeTarget) return
    setOutcomeError('')
    const succeeded = await onOutcome(outcomeTarget.id, outcomeTarget.outcome, outcomeNote.trim())
    if (succeeded) {
      setOutcomeTarget(null)
      setOutcomeNote('')
    }
  }

  return (
    <div className="tab-stack">
      <div className="simulation-banner">
        <ShieldAlert size={17} />
        <div>
          <strong>本地模拟拒付生命周期</strong>
          <span>可生成英文申诉草稿并由人工模拟提交；不会向卡组织或任何真实渠道提交材料或资金请求。</span>
        </div>
      </div>

      <div className="metrics-grid metrics-grid-4">
        <MetricCard label="拒付记录" value={disputes.length} hint={`${openCount} 条仍在生命周期中`} icon={<Gavel size={18} />} tone="info" />
        <MetricCard label="草稿待提交" value={readyCount} hint="需人工审核后触发模拟提交" icon={<FilePenLine size={18} />} tone={readyCount > 0 ? 'warning' : 'neutral'} />
        <MetricCard label="已提交生命阶段" value={submittedCount} hint="包含模拟提交与结果回写" icon={<Send size={18} />} tone="violet" />
        <MetricCard label="结果回写" value={`${wonCount} 胜 / ${lostCount} 负`} hint="结果同步模拟账本调整" icon={<Gavel size={18} />} tone={lostCount > 0 ? 'warning' : 'success'} />
      </div>

      {error && <ErrorBlock title="拒付数据读取失败" message={error} onRetry={onRetry} />}

      <Panel>
        <PanelHeader
          eyebrow="DISPUTE LIFECYCLE"
          title="拒付通知、证据与申诉草稿"
          description="通知接收 → 截止时间 → 证据归集 → 草稿审核 → 人工模拟提交 → 结果回写与账本调整。"
          actions={
            <div className="panel-filters">
              <SelectField label="按状态筛选" value={statusFilter} onChange={setStatusFilter} hideLabel>
                <option value="all">全部状态</option>
                {statuses.map((status) => <option value={status} key={status}>{status}</option>)}
              </SelectField>
              <SearchInput value={search} onChange={setSearch} placeholder="搜索拒付、支付、原因或客户…" label="搜索拒付" />
            </div>
          }
        />
        {!disputes.length ? (
          <EmptyState
            title="暂无拒付记录"
            description={error ? '拒付接口读取失败。' : '运行拒付材料整理场景后，将在此显示完整生命周期与英文申诉草稿。'}
            icon={<Gavel size={22} />}
          />
        ) : (
          <div className="disputes-layout">
            <div className="dispute-list" role="list">
              {filtered.map((dispute, index) => {
                const id = pickText(dispute, ['id', 'dispute_id', 'case_id'], `dispute-${index}`)
                const currency = currencyOf(dispute)
                const amount = pickNumber(dispute, ['amount_minor', 'disputed_amount_minor', 'total_minor'])
                const status = disputeStatus(dispute)
                const active = selected && id === selectedIdValue
                return (
                  <button
                    type="button"
                    role="listitem"
                    className={`dispute-list-item${active ? ' is-active' : ''}`}
                    key={id}
                    onClick={() => setSelectedId(id)}
                  >
                    <div className="dispute-list-top">
                      <span className="dispute-icon"><Gavel size={16} /></span>
                      <div>
                        <strong className="mono">{id}</strong>
                        <span>{pickText(dispute, ['provider', 'channel'], '--')} · {pickText(dispute, ['payment_id'], '--')}</span>
                      </div>
                      <StatusBadge status={status} subtle />
                    </div>
                    <div className="dispute-list-meta">
                      <span className="mono">{amount !== undefined ? formatMinor(amount, currency) : '--'}</span>
                      <span>{pickText(dispute, ['reason_label', 'reason_code', 'reason'], '--')}</span>
                    </div>
                    <div className="dispute-list-deadline">
                      <CalendarClock size={13} />
                      截止 {formatDate(firstDefined(dispute.due_date, dispute.response_deadline, dispute.deadline, dispute.evidence_due_at))}
                      <ArrowRight size={13} />
                    </div>
                  </button>
                )
              })}
              {filtered.length === 0 && <div className="table-empty">没有匹配当前筛选条件的拒付记录。</div>}
            </div>

            {selected && (
              <div className="dispute-detail">
                <div className="dispute-detail-head">
                  <div>
                    <div className="eyebrow">SELECTED DISPUTE</div>
                    <h3 className="mono">{selectedIdValue}</h3>
                    <p>
                      {pickText(selected, ['reason_label', 'reason_description', 'reason_code', 'reason'], '拒付原因未返回')}
                    </p>
                  </div>
                  <StatusBadge status={selectedStatus} />
                </div>

                <div className="lifecycle-stepper" aria-label="拒付生命周期">
                  {STAGES.map((stage, index) => {
                    const complete = index < selectedStage
                    const current = index === selectedStage
                    return (
                      <div className={`lifecycle-step${complete ? ' is-complete' : ''}${current ? ' is-current' : ''}`} key={stage}>
                        <span className="lifecycle-dot">
                          {complete ? <CheckCircle2 size={14} /> : current ? <span className="pulse-dot" /> : index + 1}
                        </span>
                        <span>{stage}</span>
                        {index < STAGES.length - 1 && <span className="lifecycle-line" />}
                      </div>
                    )
                  })}
                </div>

                <dl className="detail-strip-grid dispute-kv">
                  <KeyValue label="拒付金额">
                    <span className="money-emphasis">
                      {pickNumber(selected, ['amount_minor', 'disputed_amount_minor', 'total_minor']) !== undefined
                        ? formatMinor(pickNumber(selected, ['amount_minor', 'disputed_amount_minor', 'total_minor']), selectedCurrency)
                        : '--'}
                    </span>
                  </KeyValue>
                  <KeyValue label="原支付" mono>{pickText(selected, ['payment_id'], '--')}</KeyValue>
                  <KeyValue label="订单" mono>{pickText(selected, ['order_id'], '--')}</KeyValue>
                  <KeyValue label="渠道" >{pickText(selected, ['provider', 'channel'], '--')}</KeyValue>
                  <KeyValue label="响应截止">
                    {formatDateTime(firstDefined(
                      selected.due_date,
                      selected.response_deadline,
                      selected.deadline,
                      selected.evidence_deadline,
                      selected.evidence_due_at,
                    ))}
                  </KeyValue>
                  <KeyValue label="结果 / 金额调整">
                    {selectedSubmitted
                      ? pickText(selected, ['outcome', 'result', 'ledger_adjustment', 'resolution'], '等待结果回写')
                      : '尚未提交'}
                  </KeyValue>
                  <KeyValue label="客户">
                    {pickText(selected, ['customer_name', 'customer_email'], '') ||
                      pickText(asRecord(selected.customer), ['name', 'email'], '--')}
                  </KeyValue>
                  <KeyValue label="证据状态">
                    {pickText(selected, ['evidence_status', 'evidence_readiness'], '') ||
                      (selectedDraft ? 'draft_ready · 草稿已生成' : 'evidence_required · 待生成草稿')}
                  </KeyValue>
                </dl>

                <div className="dispute-section">
                  <div className="subsection-head compact-head">
                    <h3><FileText size={16} /> 归集的材料与证据</h3>
                    <span className="count-pill">{selectedEvidence.length} 项</span>
                  </div>
                  {selectedEvidence.length === 0 ? (
                    <p className="muted-copy">尚未归集到拒付材料；生成草稿时会从当前案例的订单、履约、支付事件与沟通记录中汇总。</p>
                  ) : (
                    <div className="evidence-chip-grid">
                      {selectedEvidence.map((item, index) => {
                        const record = asRecord(item)
                        const label = typeof item === 'string' ? item : pickText(record, ['title', 'label', 'name', 'type', 'summary', 'content'], `材料 ${index + 1}`)
                        const detail = typeof item === 'string' ? '' : pickText(record, ['summary', 'description', 'value', 'content'], '')
                        const status = typeof item === 'string' ? '' : pickText(record, ['status', 'verified'], '')
                        return (
                          <div className="evidence-chip" key={`${label}-${index}`}>
                            <CheckCircle2 size={14} />
                            <div>
                              <strong>{label}</strong>
                              {detail && <span>{detail}</span>}
                            </div>
                            {status && <StatusBadge status={status} subtle />}
                          </div>
                        )
                      })}
                    </div>
                  )}
                </div>

                <div className="dispute-section">
                  <div className="subsection-head compact-head">
                    <h3><Sparkles size={16} /> 英文申诉材料草稿</h3>
                    {selectedDraft && <StatusBadge status="DRAFT" label="草稿已生成" subtle />}
                  </div>
                  {selectedDraft ? (
                    <div className="draft-document">
                      <div className="draft-document-bar">
                        <span><FileText size={14} /> Evidence draft · EN</span>
                        <span>须由人工审核后提交</span>
                      </div>
                      <pre>{selectedDraft}</pre>
                    </div>
                  ) : (
                    <div className="draft-empty">
                      <FilePenLine size={20} />
                      <div>
                        <strong>尚未生成申诉草稿</strong>
                        <p>草稿将汇总订单、履约、支付事件、客户沟通与适用政策，不包含私有思维链。</p>
                      </div>
                    </div>
                  )}
                </div>

                <div className="dispute-actions">
                  <div className="dispute-action-left">
                    <SelectField label="草稿语气" value={tone} onChange={setTone}>
                      <option value="formal">正式详尽</option>
                      <option value="concise">简洁直接</option>
                      <option value="empathetic">共情沟通</option>
                    </SelectField>
                    <Button
                      variant="secondary"
                      icon={<Sparkles size={15} />}
                      loading={draftLoading}
                      disabled={!canWrite || Boolean(busy)}
                      onClick={() => void onDraft(selectedIdValue, tone)}
                    >
                      {selectedDraft ? '重新生成草稿' : '生成英文草稿'}
                    </Button>
                  </div>
                  <Button
                    variant="primary"
                    icon={<Send size={15} />}
                    disabled={!canWrite || !selectedDraft || selectedSubmitted || Boolean(busy)}
                    loading={submissionLoading}
                    onClick={() => {
                      setSubmitTarget(selected)
                      setSubmitNote('')
                    }}
                    title={!selectedDraft ? '请先生成并审核英文草稿' : selectedSubmitted ? '已进入提交或结果阶段' : undefined}
                  >
                    {selectedSubmitted ? '已提交 / 已回写' : '审阅并模拟提交'}
                  </Button>
                </div>
                {selectedSubmitted && !selectedFinalOutcome && (
                  <div className="dispute-outcome-box">
                    <div className="finance-action-head">
                      <div>
                        <span className="eyebrow">SIMULATED OUTCOME</span>
                        <h4><Gavel size={15} /> 模拟卡组织结果回写</h4>
                      </div>
                      <span className="mini-chip"><ShieldAlert size={12} /> 仅风控/财务复核人</span>
                    </div>
                    <p className="finance-action-copy">
                      胜诉会冲销暂挂并保留原支付；败诉会完成拒付损失分录。两种结果均只作用于本地模拟账本，不连接真实卡组织。
                    </p>
                    <label className="field-group finance-field">
                      <span>结果回写备注（选填）</span>
                      <input
                        type="text"
                        maxLength={2000}
                        value={outcomeNote}
                        onChange={(event) => {
                          setOutcomeNote(event.target.value)
                          setOutcomeError('')
                        }}
                        disabled={!canRisk || Boolean(busy)}
                        placeholder="例如：模拟收到卡组织胜诉通知，已核对证据编号"
                      />
                    </label>
                    {outcomeError && <span className="field-error" role="alert">{outcomeError}</span>}
                    <div className="finance-button-row">
                      <Button
                        variant="teal"
                        icon={<CheckCircle2 size={14} />}
                        disabled={!canRisk || Boolean(busy)}
                        onClick={() => {
                          setOutcomeError('')
                          setOutcomeTarget({ dispute: selected, id: selectedIdValue, outcome: 'won' })
                        }}
                      >
                        模拟胜诉回写
                      </Button>
                      <Button
                        variant="danger-quiet"
                        icon={<XCircle size={14} />}
                        disabled={!canRisk || Boolean(busy)}
                        onClick={() => {
                          setOutcomeError('')
                          setOutcomeTarget({ dispute: selected, id: selectedIdValue, outcome: 'lost' })
                        }}
                      >
                        模拟败诉回写
                      </Button>
                    </div>
                    {!canRisk && (
                      <div className="readonly-note">
                        <ShieldAlert size={13} /> 只有风控/财务复核人可回写拒付胜诉或败诉结果。
                      </div>
                    )}
                  </div>
                )}
                {selectedFinalOutcome && (
                  <div className="dispute-outcome-box is-final">
                    <div className="finance-action-head">
                      <div>
                        <span className="eyebrow">RECORDED OUTCOME</span>
                        <h4><Gavel size={15} /> 拒付结果已回写</h4>
                      </div>
                      <StatusBadge status={selectedStatus} />
                    </div>
                    <dl className="route-preview-kv">
                      <KeyValue label="模拟结果">{selectedStatus.toLowerCase() === 'won' ? '胜诉（won）' : '败诉（lost）'}</KeyValue>
                      <KeyValue label="账本调整凭证" mono>
                        {pickText(asRecord(selected.metadata), ['outcome_voucher_id'], '--')}
                      </KeyValue>
                      <KeyValue label="回写操作者">
                        {pickText(asRecord(selected.metadata), ['outcome_recorded_by', 'outcome_recorded_role'], '--')}
                      </KeyValue>
                      <KeyValue label="回写备注">
                        {pickText(asRecord(selected.metadata), ['outcome_note'], '无')}
                      </KeyValue>
                    </dl>
                    <p className="finance-action-note">结果仅模拟回写本地账本；未连接真实卡组织。</p>
                  </div>
                )}
                {!canWrite && (
                  <div className="readonly-note"><ShieldAlert size={13} /> 只有运营专员与风控/财务复核人可生成草稿或提交材料。</div>
                )}
              </div>
            )}
          </div>
        )}
      </Panel>

      <ConfirmDialog
        open={Boolean(submitTarget)}
        title="确认模拟提交拒付材料"
        description="材料会标记为已提交并写入本地模拟生命周期；不会向任何卡组织或真实支付渠道发送请求。"
        confirmLabel="确认模拟提交"
        loading={submissionLoading}
        onClose={() => !submissionLoading && setSubmitTarget(null)}
        onConfirm={() => void handleConfirmSubmit()}
      >
        <div className="confirm-summary">
          <p>
            对象：<code>{submitTarget ? pickText(submitTarget, ['id', 'dispute_id', 'case_id'], '--') : '--'}</code>
            {' · '}
            金额：{submitTarget && pickNumber(submitTarget, ['amount_minor', 'disputed_amount_minor']) !== undefined
              ? formatMinor(pickNumber(submitTarget, ['amount_minor', 'disputed_amount_minor']), currencyOf(submitTarget))
              : '--'}
          </p>
        </div>
        <div className="field-group">
          <label htmlFor="dispute-submit-note">提交备注（选填）</label>
          <textarea
            id="dispute-submit-note"
            rows={3}
            value={submitNote}
            onChange={(event) => setSubmitNote(event.target.value)}
            placeholder="例如：已人工核对履约证据与退款记录，确认提交模拟申诉。"
          />
        </div>
      </ConfirmDialog>

      <ConfirmDialog
        open={Boolean(outcomeTarget)}
        title={outcomeTarget?.outcome === 'won' ? '确认模拟胜诉回写' : '确认模拟败诉回写'}
        description={
          outcomeTarget?.outcome === 'won'
            ? '将冲销暂挂分录并为原支付恢复可用余额；仅写入本地模拟账本。'
            : '将完成拒付损失分录并从商户应收中扣除；仅写入本地模拟账本，不发起真实资金扣划。'
        }
        confirmLabel={outcomeTarget?.outcome === 'won' ? '确认胜诉回写' : '确认败诉回写'}
        tone={outcomeTarget?.outcome === 'lost' ? 'danger' : 'primary'}
        loading={outcomeLoading}
        onClose={() => !outcomeLoading && setOutcomeTarget(null)}
        onConfirm={() => void handleConfirmOutcome()}
      >
        <div className="confirm-summary">
          <p>
            对象：<code>{outcomeTarget?.id || '--'}</code>
            {' · '}
            金额：{outcomeTarget && pickNumber(outcomeTarget.dispute, ['amount_minor', 'disputed_amount_minor']) !== undefined
              ? formatMinor(pickNumber(outcomeTarget.dispute, ['amount_minor', 'disputed_amount_minor']), currencyOf(outcomeTarget.dispute))
              : '--'}
            {' · '}
            结果：{outcomeTarget?.outcome === 'won' ? '胜诉' : '败诉'}
          </p>
        </div>
        <div className="dialog-impact-note">
          <ShieldAlert size={15} />
          <span>操作会写入不可篡改审计，并生成新的账本调整凭证；不会覆盖已提交的申诉材料。</span>
        </div>
      </ConfirmDialog>
    </div>
  )
}
