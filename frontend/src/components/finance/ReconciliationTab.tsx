import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  CircleEqual,
  Clock3,
  FileCheck2,
  GitCompareArrows,
  ListChecks,
  RefreshCw,
  Scale,
  ShieldAlert,
  Wrench,
} from 'lucide-react'
import { useMemo, useState } from 'react'
import { asRecord, firstDefined, type UnknownRecord } from '../../types'
import { formatDateTime, formatMinor } from '../../format'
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
import {
  currencyOf,
  extractList,
  pickNumber,
  pickRecord,
  pickText,
  payloadRecord,
  stringifySummary,
} from './financeHelpers'

const ISSUE_TYPE_LABELS: Record<string, string> = {
  channel_only: '渠道有、本地无',
  provider_only: '渠道有、本地无',
  local_only: '本地有、渠道无',
  missing_in_provider: '本地有、渠道无',
  amount_mismatch: '金额不一致',
  fee_mismatch: '手续费偏差',
  fee_deviation: '手续费偏差',
  currency_mismatch: '币种不一致',
  fx_direction_mismatch: '兑换方向不一致',
  exchange_difference: '汇兑差异',
  fx_difference: '汇兑差异',
  rounding_difference: '舍入偏差',
  duplicate: '疑似重复记录',
  status_mismatch: '状态不一致',
}

function issueTypeLabel(value: string): string {
  const key = value.toLowerCase().replace(/[\s-]+/g, '_')
  return ISSUE_TYPE_LABELS[key] ?? value.replace(/[_-]+/g, ' ')
}

function isResolved(issue: UnknownRecord): boolean {
  const status = pickText(issue, ['status', 'state'], '').toLowerCase()
  return /resolved|closed|acknowledged|compensated|completed|rematched/.test(status) || issue.resolved === true
}

function resolutionNote(issue: UnknownRecord): string {
  return pickText(
    issue,
    ['resolution_note', 'resolve_note', 'resolution', 'note', 'comment'],
    '',
  )
}

export function ReconciliationTab({
  payload,
  error,
  canWrite,
  busy,
  onRun,
  onResolve,
  onRematch,
  onRetry,
}: {
  payload: unknown
  error?: string
  canWrite: boolean
  busy: string
  onRun: () => Promise<boolean>
  onResolve: (id: string, action: 'acknowledge' | 'compensate', note: string) => Promise<boolean>
  onRematch: (id: string, note: string) => Promise<boolean>
  onRetry: () => void
}) {
  const root = useMemo(() => payloadRecord(payload), [payload])
  const issues = useMemo(
    () => extractList(payload, ['issues', 'discrepancies', 'differences']),
    [payload],
  )
  const summary = useMemo(
    () => pickRecord(root, ['summary', 'latest_run', 'last_run', 'stats']),
    [root],
  )
  const [search, setSearch] = useState('')
  const [statusFilter, setStatusFilter] = useState('all')
  const [resolveTarget, setResolveTarget] = useState<{
    issue: UnknownRecord
    id: string
    action: 'acknowledge' | 'compensate' | 'rematch'
  } | null>(null)
  const [note, setNote] = useState('')
  const [noteError, setNoteError] = useState('')

  const filtered = useMemo(() => {
    const keyword = search.trim().toLowerCase()
    return issues.filter((issue) => {
      const resolved = isResolved(issue)
      if (statusFilter === 'open' && resolved) return false
      if (statusFilter === 'resolved' && !resolved) return false
      if (!keyword) return true
      return JSON.stringify(issue).toLowerCase().includes(keyword)
    })
  }, [issues, search, statusFilter])

  const openCount = issues.filter((issue) => !isResolved(issue)).length
  const resolvedCount = issues.length - openCount
  const compensateCount = issues.filter((issue) =>
    Boolean(issue.compensated_voucher_id) ||
    /compensat/i.test(`${pickText(issue, ['resolution_action', 'action', 'resolution'], '')} ${pickText(issue, ['status', 'state'], '')}`),
  ).length
  const matched = pickNumber(summary, ['matched_count', 'matched', 'matches', 'match_count'])
  const lastRunStatus = pickText(summary, ['status', 'state'], '')
  const lastRunAt = firstDefined(summary.finished_at, summary.completed_at, summary.created_at, summary.ran_at, root.latest_run_at)
  const totalDifference = pickNumber(summary, ['difference_total_minor', 'difference_minor', 'total_difference_minor'])
  const runLoading = busy === 'reconcile-run'
  const resolveLoading = Boolean(resolveTarget && busy === `issue-resolve:${resolveTarget.id}`)
  const rematchLoading = Boolean(resolveTarget && busy === `issue-rematch:${resolveTarget.id}`)
  const dialogLoading = resolveTarget?.action === 'rematch' ? rematchLoading : resolveLoading

  const requestAction = (
    issue: UnknownRecord,
    action: 'acknowledge' | 'compensate' | 'rematch',
  ) => {
    setResolveTarget({
      issue,
      id: pickText(issue, ['id', 'issue_id'], ''),
      action,
    })
    setNote('')
    setNoteError('')
  }

  const confirmResolve = async () => {
    if (!resolveTarget) return
    const trimmed = note.trim()
    if (resolveTarget.action !== 'rematch' && !trimmed) {
      setNoteError(resolveTarget.action === 'compensate' ? '请填写补偿说明与核验依据。' : '请填写确认备注。')
      return
    }
    const succeeded =
      resolveTarget.action === 'rematch'
        ? await onRematch(resolveTarget.id, trimmed)
        : await onResolve(resolveTarget.id, resolveTarget.action, trimmed)
    if (succeeded) {
      setResolveTarget(null)
      setNote('')
      setNoteError('')
    }
  }

  return (
    <div className="tab-stack">
      <div className="reconciliation-principle">
        <div className="principle-icon"><ShieldAlert size={20} /></div>
        <div>
          <strong>对账引擎不会自动修改账本、退款或支付状态</strong>
          <p>所有差异先形成可审查差异单，只有人工确认后才生成补偿任务，并通过新的补偿分录记录资金调整。</p>
        </div>
        <Button
          variant="primary"
          icon={<RefreshCw size={16} />}
          loading={runLoading}
          disabled={!canWrite || (Boolean(busy) && !runLoading)}
          onClick={() => void onRun()}
        >
          立即运行对账
        </Button>
      </div>

      <div className="metrics-grid metrics-grid-4">
        <MetricCard
          label="待处理差异"
          value={openCount}
          hint={`${resolvedCount} 条已确认或关闭`}
          icon={<GitCompareArrows size={18} />}
          tone={openCount > 0 ? 'warning' : 'success'}
        />
        <MetricCard
          label="本次匹配记录"
          value={matched !== undefined ? matched : '--'}
          hint={lastRunStatus ? `最近运行：${lastRunStatus}` : '按渠道交易 ID 与业务键匹配'}
          icon={<CircleEqual size={18} />}
          tone="success"
        />
        <MetricCard
          label="人工补偿任务"
          value={compensateCount}
          hint="需先人工确认，再追加新分录"
          icon={<Wrench size={18} />}
          tone="violet"
        />
        <MetricCard
          label="差异汇总"
          value={totalDifference !== undefined ? formatMinor(totalDifference, pickText(summary, ['currency'], 'USD')) : `${issues.length} 条差异单`}
          hint={lastRunAt ? `最近运行 ${formatDateTime(lastRunAt)}` : '精确到最小货币单位'}
          icon={<Scale size={18} />}
          tone="info"
        />
      </div>

      {error && <ErrorBlock title="对账数据读取失败" message={error} onRetry={onRetry} />}

      <Panel>
        <PanelHeader
          eyebrow="RECONCILIATION EXCEPTIONS"
          title="差异单与人工补偿"
          description="区分渠道有本地无、本地有渠道无、金额、币种、手续费、汇兑与舍入差异；零容差核对最小货币单位。"
          actions={
            <div className="panel-filters">
              <SelectField label="按处理状态筛选" value={statusFilter} onChange={setStatusFilter} hideLabel>
                <option value="all">全部差异</option>
                <option value="open">待处理</option>
                <option value="resolved">已处理</option>
              </SelectField>
              <SearchInput value={search} onChange={setSearch} placeholder="搜索差异单、支付、渠道或类型…" label="搜索差异" />
            </div>
          }
        />

        {!filtered.length ? (
          <EmptyState
            title={issues.length ? '没有匹配当前筛选条件的差异单' : '当前没有对账差异'}
            description={
              issues.length
                ? '调整状态或搜索条件以查看其他差异单。'
                : error
                  ? '对账接口读取失败。'
                  : matched
                    ? `本次对账已匹配 ${matched} 条记录。可点击“立即运行对账”重新核对渠道结算文件。`
                    : '运行对账后，任何金额、币种、手续费、汇兑或舍入差异都会生成差异单。'
            }
            icon={matched ? <CheckCircle2 size={22} /> : <ListChecks size={22} />}
          />
        ) : (
          <div className="recon-list">
            {filtered.map((issue, index) => {
              const id = pickText(issue, ['id', 'issue_id', 'discrepancy_id'], `issue-${index}`)
              const currency = pickText(issue, ['currency', 'currency_code'], currencyOf(issue)).toUpperCase()
              const typeRaw = pickText(issue, ['difference_type', 'issue_type', 'type', 'category', 'code'], 'difference')
              const status = pickText(issue, ['status', 'state'], 'PENDING')
              const resolved = isResolved(issue)
              const expectedRecord = asRecord(firstDefined(issue.expected, issue.expected_json))
              const actualRecord = asRecord(firstDefined(issue.actual, issue.actual_json))
              const expected =
                pickNumber(issue, ['expected_amount_minor', 'local_amount_minor', 'ledger_amount_minor']) ??
                pickNumber(expectedRecord, ['amount_minor', 'total_minor', 'subtotal_minor', 'net_minor'])
              const actual =
                pickNumber(issue, ['actual_amount_minor', 'provider_amount_minor', 'channel_amount_minor']) ??
                pickNumber(actualRecord, ['amount_minor', 'total_minor', 'subtotal_minor', 'net_minor'])
              const difference = pickNumber(issue, ['difference_minor', 'delta_minor', 'amount_difference_minor', 'amount_minor'])
              const explanation =
                pickText(issue, ['explanation', 'snapshot_explanation', 'reason', 'description', 'detail'], '') ||
                [expectedRecord, actualRecord]
                  .map((record) => Object.entries(record).map(([key, value]) => `${key}: ${typeof value === 'object' ? JSON.stringify(value) : String(value)}`).join('；'))
                  .filter(Boolean)
                  .join(' ｜ ')
              const resolutionAction =
                pickText(issue, ['resolution_action', 'action'], '') ||
                (issue.compensated_voucher_id
                  ? 'compensate'
                  : /rematch/i.test(status)
                    ? 'rematch'
                    : resolved
                      ? 'acknowledge'
                      : '')
              const noteValue = resolutionNote(issue)
              const resolvedAt = firstDefined(issue.resolved_at, issue.closed_at, issue.updated_at)
              const resolvedBy = pickText(issue, ['resolved_by', 'closed_by', 'reviewed_by'], '')
              const localRef =
                pickText(issue, ['local_ref', 'payment_id', 'order_id', 'refund_id', 'reference_id'], '--')
              const providerRef =
                pickText(issue, ['provider_transaction_id', 'external_id', 'channel_ref', 'provider_ref'], '') ||
                pickText(actualRecord, ['provider_transaction_id', 'external_id', 'transaction_id', 'id', 'reference'], '--')
              return (
                <article className={`recon-card${resolved ? ' is-resolved' : ''}`} key={id}>
                  <div className="recon-card-head">
                    <div className="recon-identity">
                      <span className="recon-type-icon">
                        {resolved ? <CheckCircle2 size={17} /> : <AlertTriangle size={17} />}
                      </span>
                      <div>
                        <div className="recon-title-row">
                          <h3>{issueTypeLabel(typeRaw)}</h3>
                          <code>{typeRaw}</code>
                        </div>
                        <span className="recon-id mono">
                          {id} · {pickText(issue, ['provider', 'channel'], '--')} · {pickText(issue, ['reference_type', 'payment_id', 'refund_id', 'settlement_id', 'transaction_id'], '--')} {pickText(issue, ['reference_id'], '')}
                        </span>
                      </div>
                    </div>
                    <div className="recon-head-right">
                      <span className="recon-diff-amount mono">{difference !== undefined ? formatMinor(difference, currency) : '--'}</span>
                      <StatusBadge status={status} />
                    </div>
                  </div>

                  <div className="recon-compare">
                    <div>
                      <span>渠道 / 实际</span>
                      <strong className="mono">{actual !== undefined ? formatMinor(actual, currency) : '--'}</strong>
                    </div>
                    <ArrowRight size={16} />
                    <div>
                      <span>本地 / 预期</span>
                      <strong className="mono">{expected !== undefined ? formatMinor(expected, currency) : '--'}</strong>
                    </div>
                    <div className="recon-diff-cell">
                      <span>差异</span>
                      <strong className="mono">{difference !== undefined ? formatMinor(difference, currency) : '--'}</strong>
                    </div>
                  </div>

                  <dl className="recon-kv-grid">
                    <KeyValue label="本地业务对象">{localRef}</KeyValue>
                    <KeyValue label="渠道交易 ID" mono>{providerRef}</KeyValue>
                    <KeyValue label="发生时间">{formatDateTime(firstDefined(issue.created_at, issue.detected_at, issue.occurred_at))}</KeyValue>
                    <KeyValue label="规则快照">
                      {pickText(issue, ['rule_version', 'snapshot_version', 'fee_rule', 'fx_rule'], '') ||
                        pickText(expectedRecord, ['rule_version', 'fee_rule_version', 'fx_rate_source', 'snapshot_version'], '') ||
                        pickText(actualRecord, ['rule_version', 'fee_rule_version', 'fx_rate_source', 'snapshot_version'], '--')}
                    </KeyValue>
                  </dl>

                  {explanation && (
                    <div className="recon-explanation">
                      <span>差异说明 / 计算快照</span>
                      <p>{explanation}</p>
                    </div>
                  )}

                  {resolved ? (
                    <div className="recon-resolution">
                      <CheckCircle2 size={16} />
                      <div>
                        <strong>
                          人工处理已完成
                          {resolutionAction
                            ? ` · ${
                                resolutionAction === 'compensate'
                                  ? '生成补偿任务'
                                  : resolutionAction === 'acknowledge'
                                    ? '仅确认差异'
                                    : resolutionAction === 'rematch'
                                      ? '已重新匹配'
                                      : resolutionAction
                              }`
                            : ''}
                        </strong>
                        <p>{noteValue || '未返回处理备注'}</p>
                        <span>{resolvedBy || '人工操作'} · {formatDateTime(resolvedAt)}</span>
                      </div>
                    </div>
                  ) : (
                    <div className="recon-actions">
                      <div className="recon-action-note">
                        <FileCheck2 size={14} />
                        处理不会直接改账；补偿将生成新的待执行任务与分录意图。
                      </div>
                      <div>
                        <Button
                          variant="secondary"
                          size="sm"
                          icon={<CheckCircle2 size={14} />}
                          disabled={!canWrite || Boolean(busy)}
                          onClick={() => requestAction(issue, 'acknowledge')}
                        >
                          仅确认差异
                        </Button>
                        <Button
                          variant="secondary"
                          size="sm"
                          icon={<RefreshCw size={14} />}
                          disabled={!canWrite || Boolean(busy)}
                          onClick={() => requestAction(issue, 'rematch')}
                        >
                          重新匹配
                        </Button>
                        <Button
                          variant="primary"
                          size="sm"
                          icon={<Wrench size={14} />}
                          disabled={!canWrite || Boolean(busy)}
                          onClick={() => requestAction(issue, 'compensate')}
                        >
                          人工确认并生成补偿
                        </Button>
                      </div>
                    </div>
                  )}
                </article>
              )
            })}
          </div>
        )}
        {!canWrite && (
          <div className="readonly-note recon-readonly">
            <ShieldAlert size={13} /> 当前角色可以查看差异与处理记录；运行对账、确认差异、生成补偿与重新匹配仅由风控/财务复核人执行。
          </div>
        )}
      </Panel>

      <ConfirmDialog
        open={Boolean(resolveTarget)}
        title={
          resolveTarget?.action === 'compensate'
            ? '确认生成补偿任务'
            : resolveTarget?.action === 'rematch'
              ? '确认重新匹配差异'
              : '确认差异处理'
        }
        description={
          resolveTarget?.action === 'compensate'
            ? '系统不会直接修改历史账本；确认后将生成补偿任务，并记录新的调整意图与审计信息。'
            : resolveTarget?.action === 'rematch'
              ? '将重新运行对账并生成新的对账运行记录；当前差异单会标记为 rematched，历史记录保持只读。'
              : '确认该差异已人工核对，此操作仅记录确认结论，不会改动账本。'
        }
        confirmLabel={
          resolveTarget?.action === 'compensate'
            ? '确认并生成补偿'
            : resolveTarget?.action === 'rematch'
              ? '确认重新匹配'
              : '确认差异'
        }
        loading={dialogLoading}
        onClose={() => !dialogLoading && setResolveTarget(null)}
        onConfirm={() => void confirmResolve()}
      >
        <div className="confirm-summary">
          <p>
            差异单：<code>{resolveTarget?.id || '--'}</code>
            {' · '}
            类型：{resolveTarget ? issueTypeLabel(pickText(resolveTarget.issue, ['difference_type', 'issue_type', 'type'], '--')) : '--'}
            {' · '}
            金额：{resolveTarget && pickNumber(resolveTarget.issue, ['difference_minor', 'delta_minor', 'amount_minor']) !== undefined
              ? formatMinor(pickNumber(resolveTarget.issue, ['difference_minor', 'delta_minor', 'amount_minor']), currencyOf(resolveTarget.issue))
              : '--'}
          </p>
        </div>
        <div className="field-group">
          <label htmlFor="recon-note">
            {resolveTarget?.action === 'rematch' ? '重新匹配备注（选填）' : '人工处理备注（必填）'}
          </label>
          <textarea
            id="recon-note"
            rows={3}
            value={note}
            onChange={(event) => {
              setNote(event.target.value)
              setNoteError('')
            }}
            placeholder={
              resolveTarget?.action === 'compensate'
                ? '说明差异原因、核验证据与补偿分录依据…'
                : resolveTarget?.action === 'rematch'
                  ? '例如：渠道结算文件已更新，重新核对交易与手续费…'
                  : '说明为何仅确认差异、不改账…'
            }
            aria-invalid={Boolean(noteError)}
            aria-describedby={noteError ? 'recon-note-error' : undefined}
          />
          {noteError && <span className="field-error" id="recon-note-error" role="alert">{noteError}</span>}
        </div>
        {resolveTarget?.action === 'compensate' && (
          <div className="dialog-impact-note">
            <Wrench size={15} />
            <span>补偿任务保留来源差异单、操作者、角色、时间与规则快照；原始分录不会被覆盖。</span>
          </div>
        )}
      </ConfirmDialog>
    </div>
  )
}
