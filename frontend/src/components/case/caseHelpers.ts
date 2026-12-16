import { asNumber, asRecord, asString, firstDefined, isRecord, type CaseDetail, type UnknownRecord } from '../../types'

export const FAULT_OPTIONS = [
  {
    value: 'webhook_lost',
    label: 'Webhook 丢失',
    description: '渠道已受理但成功回调未到达，应保持处理中并由定时查询或对账发现。',
    tone: 'warning',
  },
  {
    value: 'response_timeout',
    label: '响应超时',
    description: '渠道已受理但 HTTP 响应丢失，结果未知时先查询，禁止直接重提。',
    tone: 'danger',
  },
  {
    value: 'duplicate_webhook',
    label: '重复 Webhook',
    description: '同一成功事件重复投递，按渠道事件 ID 去重，不重复写账本。',
    tone: 'warning',
  },
  {
    value: 'out_of_order_webhook',
    label: '乱序事件',
    description: '旧中间态晚于成功事件到达，不得让已成功退款状态倒退。',
    tone: 'warning',
  },
  {
    value: '3ds_timeout',
    label: '3DS 超时',
    description: '客户验证超时，不捕获扣款，也不写入退款账本。',
    tone: 'warning',
  },
  {
    value: 'provider_permanent_decline',
    label: 'Provider 永久拒绝',
    description: '永久错误禁止自动换渠道重试，转入人工处理。',
    tone: 'danger',
  },
  {
    value: 'context_overflow',
    label: '上下文溢出',
    description: '压缩低优先级材料，但保留金额、审批、已确认事实与政策引用。',
    tone: 'warning',
  },
] as const

export function faultLabel(value: unknown): string {
  const raw = asString(value)
  if (!raw) return ''
  const match = FAULT_OPTIONS.find((option) => option.value === raw)
  return match?.label ?? raw.replace(/[_-]+/g, ' ')
}

export function activeFaultValue(caseData: CaseDetail): string {
  const active = firstDefined(caseData.raw.active_fault, caseData.raw.current_fault, caseData.raw.injected_fault)
  if (isRecord(active)) {
    return asString(firstDefined(active.fault_type, active.type, active.code, active.name))
  }
  return asString(active)
}

export function approvalStatus(caseData: CaseDetail): string {
  if (!caseData.approval) return ''
  return asString(
    firstDefined(
      caseData.approval.status,
      caseData.approval.state,
      caseData.approval.decision,
      caseData.raw.approval_status,
    ),
  )
}

export function isApprovalPending(caseData: CaseDetail): boolean {
  const status = approvalStatus(caseData).toLowerCase().replace(/[\s-]+/g, '_')
  if (['approved', 'rejected', 'returned', 'return_for_info', 'expired', 'invalidated', 'cancelled', 'canceled'].includes(status)) {
    return false
  }
  if (['pending', 'waiting', 'waiting_approval', 'approval_required', 'requested'].includes(status)) return true
  return caseData.status.toUpperCase() === 'WAITING_APPROVAL'
}

export function refundAmountMinor(caseData: CaseDetail): number | undefined {
  const approval = caseData.approval ?? {}
  const proposal = caseData.proposal ?? {}
  const candidates = [
    approval.refund_amount_minor,
    approval.amount_minor,
    approval.amount,
    proposal.refund_amount_minor,
    proposal.amount_minor,
    proposal.refund_amount,
    caseData.raw.refund_amount_minor,
    caseData.amount_minor,
  ]
  for (const candidate of candidates) {
    if (typeof candidate === 'number' && Number.isFinite(candidate)) return candidate
  }
  return undefined
}

export function refundCurrency(caseData: CaseDetail): string {
  const approval = caseData.approval ?? {}
  const proposal = caseData.proposal ?? {}
  return asString(
    firstDefined(approval.currency, proposal.currency, caseData.raw.refund_currency, caseData.currency),
    'USD',
  ).toUpperCase()
}

export function targetPaymentId(caseData: CaseDetail): string {
  const approval = caseData.approval ?? {}
  const proposal = caseData.proposal ?? {}
  const target = firstDefined(
    approval.payment_id,
    approval.target_payment_id,
    approval.payment,
    proposal.payment_id,
    proposal.target_payment_id,
    proposal.refund_payment_id,
    caseData.raw.refund_target_payment_id,
    caseData.raw.target_payment_id,
  )
  if (isRecord(target)) return asString(firstDefined(target.id, target.payment_id, target.label, target.name))
  return asString(target)
}

export function planVersion(caseData: CaseDetail): string {
  const approval = caseData.approval ?? {}
  const proposal = caseData.proposal ?? {}
  return asString(
    firstDefined(
      approval.plan_version,
      approval.version,
      proposal.plan_version,
      proposal.version,
      caseData.raw.plan_version,
      caseData.raw.version,
    ),
  )
}

export function planHash(caseData: CaseDetail): string {
  const approval = caseData.approval ?? {}
  const proposal = caseData.proposal ?? {}
  return asString(
    firstDefined(
      approval.plan_hash,
      approval.proposal_hash,
      approval.hash,
      proposal.plan_hash,
      proposal.proposal_hash,
      caseData.raw.plan_hash,
    ),
  )
}

export function approvalThresholdMinor(caseData: CaseDetail): number | undefined {
  const approval = caseData.approval ?? {}
  const proposal = caseData.proposal ?? {}
  const raw = firstDefined(
    approval.threshold_minor,
    approval.auto_threshold_minor,
    proposal.threshold_minor,
    caseData.raw.threshold_minor,
    caseData.raw.auto_approval_threshold_minor,
  )
  return typeof raw === 'number' ? raw : undefined
}

export function blockerMessage(caseData: CaseDetail): string {
  const raw = caseData.raw
  const approval = caseData.approval ?? {}
  const explicit = firstDefined(
    raw.blocker_reason,
    raw.blocked_reason,
    raw.blocking_reason,
    raw.current_blocker,
    raw.waiting_reason,
    approval.blocker,
  )
  if (typeof explicit === 'string' && explicit.trim()) return explicit.trim()
  const status = caseData.status.toUpperCase()
  const messages: Record<string, string> = {
    NEW: '案例已创建，等待 Agent 开始收集信息。',
    COLLECTING: '正在汇聚订单、支付、账本与政策证据。',
    WAITING_CUSTOMER: '等待客户补充信息；当前不会推测订单或交易。',
    WAITING_APPROVAL: '等待人工批准；审批绑定当前方案版本，方案变化会失效。',
    MANUAL_REVIEW: '已进入人工复核，自动执行与资金写操作暂停。',
    READY_TO_EXECUTE: '审批已通过，可由受控工具提交一次退款请求。',
    EXECUTING: '渠道请求正在执行，请勿重复提交。',
    QUERYING_OUTCOME: '渠道结果未知，正在先查询结果，禁止直接重试新退款。',
    RECONCILING: '等待渠道查询或对账确认内部退款与账本一致。',
    RESOLVED: '业务目标已完成，等待归档关闭。',
    CLOSED: '案例已只读归档，所有步骤均保留审计记录。',
  }
  return messages[status] ?? '正在等待下一步状态更新。'
}

export function primaryActionFor(caseData: CaseDetail): 'run' | 'execute' | 'resume' | null {
  const status = caseData.status.toUpperCase()
  if (status === 'READY_TO_EXECUTE') return 'execute'
  if (['EXECUTING', 'QUERYING_OUTCOME', 'RECONCILING', 'MANUAL_REVIEW'].includes(status)) return 'resume'
  if (['NEW', 'COLLECTING', 'WAITING_CUSTOMER'].includes(status)) return 'run'
  if (status === 'WAITING_APPROVAL') return null
  if (['RESOLVED', 'CLOSED', 'ARCHIVED'].includes(status)) return null
  if (caseData.status && approvalStatus(caseData).toLowerCase() === 'approved') return 'execute'
  return 'run'
}

export function messageText(message: UnknownRecord): string {
  return asString(
    firstDefined(
      message.content,
      message.text,
      message.body,
      message.message,
      message.translated_content,
      message.summary,
    ),
  )
}

export function messageSender(message: UnknownRecord): 'customer' | 'agent' | 'operator' | 'system' {
  const raw = asString(
    firstDefined(message.role, message.sender, message.author, message.from, message.actor, message.source),
  ).toLowerCase()
  if (raw.includes('customer') || raw.includes('user') || raw.includes('client')) return 'customer'
  if (raw.includes('operator') || raw.includes('human') || raw.includes('reviewer') || raw.includes('risk')) return 'operator'
  if (raw.includes('agent') || raw.includes('assistant') || raw.includes('ai') || raw.includes('bot')) return 'agent'
  if (raw.includes('system') || raw.includes('tool') || raw.includes('audit')) return 'system'
  return message.channel === 'customer' ? 'customer' : 'system'
}

export function messageTime(message: UnknownRecord): string {
  return asString(firstDefined(message.created_at, message.timestamp, message.time, message.sent_at))
}

export function policyField(policy: UnknownRecord, keys: string[], fallback = ''): string {
  for (const key of keys) {
    const value = policy[key]
    if (typeof value === 'string' || typeof value === 'number') {
      const text = String(value).trim()
      if (text) return text
    }
  }
  return fallback
}

export function evidenceTitle(item: UnknownRecord): string {
  return policyField(
    item,
    ['title', 'label', 'name', 'fact', 'key', 'type', 'kind', 'source'],
    '业务证据',
  )
}

export function evidenceValue(item: UnknownRecord): string {
  return policyField(
    item,
    ['summary', 'description', 'value', 'content', 'detail', 'text', 'fact'],
    '--',
  )
}

export function agentName(agent: UnknownRecord): string {
  return policyField(agent, ['display_name', 'name', 'agent_name', 'role', 'agent', 'title'], 'Agent')
}

export function agentRole(agent: UnknownRecord): string {
  return policyField(agent, ['role', 'description', 'responsibility', 'objective', 'task'], '专家步骤')
}

export function agentSummary(agent: UnknownRecord, direction: 'input' | 'output'): string {
  const keys =
    direction === 'input'
      ? ['input_summary', 'input', 'task', 'prompt_summary', 'request']
      : ['output_summary', 'output', 'result', 'summary', 'conclusion']
  const value = firstDefined(...keys.map((key) => agent[key]))
  if (isRecord(value)) return JSON.stringify(value)
  if (Array.isArray(value)) return value.map((entry) => (isRecord(entry) ? JSON.stringify(entry) : asString(entry))).join('；')
  return asString(value)
}

export function timelineFields(event: UnknownRecord): {
  title: string
  detail: string
  actor: string
  from: string
  to: string
  time: string
  status: string
} {
  const from = asString(firstDefined(event.from_status, event.from_state, event.previous_status))
  const to = asString(firstDefined(event.to_status, event.to_state, event.status, event.state, event.new_status))
  const title = asString(
    firstDefined(
      event.title,
      event.action,
      event.event,
      event.type,
      event.event_type,
      from || to ? '状态迁移' : '流程记录',
    ),
  )
  return {
    title,
    detail: asString(
      firstDefined(event.reason, event.description, event.summary, event.message, event.detail, event.note),
    ),
    actor: asString(firstDefined(event.actor, event.triggered_by, event.operator, event.role, event.source)),
    from,
    to,
    time: asString(firstDefined(event.created_at, event.timestamp, event.time, event.at)),
    status: asString(firstDefined(event.status, event.result, event.to_status)),
  }
}

export function normalizedStatus(value: unknown): string {
  return asString(value).toUpperCase().replace(/[\s-]+/g, '_')
}

export function numberField(record: UnknownRecord, keys: string[]): number | undefined {
  for (const key of keys) {
    if (typeof record[key] === 'number') return asNumber(record[key])
  }
  return undefined
}
