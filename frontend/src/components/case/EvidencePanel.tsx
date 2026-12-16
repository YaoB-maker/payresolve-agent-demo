import {
  BookOpenCheck,
  ChevronDown,
  CircleCheckBig,
  ClipboardList,
  CreditCard,
  Database,
  FileText,
  Landmark,
  MessageSquareText,
  PackageCheck,
  ReceiptText,
  RefreshCw,
  Scale,
  ShieldAlert,
  Sparkles,
  Target,
} from 'lucide-react'
import { useMemo, useState } from 'react'
import {
  asNumber,
  asRecord,
  asString,
  firstDefined,
  isRecord,
  type CaseDetail,
  type UnknownRecord,
} from '../../types'
import { formatDateTime, formatMinor, formatNumber, formatPercent } from '../../format'
import { EmptyState, KeyValue, StatusBadge } from '../ui'
import {
  approvalThresholdMinor,
  evidenceTitle,
  evidenceValue,
  isApprovalPending,
  planHash,
  planVersion,
  policyField,
  refundAmountMinor,
  refundCurrency,
  targetPaymentId,
} from './caseHelpers'

const INTENT_LABELS: Record<string, string> = {
  duplicate_charge: '重复扣款',
  duplicate_charge_refund: '重复扣款退款',
  duplicate_charge_refund_request: '重复扣款退款',
  subscription_renewal_3ds: '订阅续费 3DS 验证',
  renewal_3ds_failure: '3DS 续费失败',
  high_value_refund: '高金额退款复核',
  high_risk_refund: '高风险退款复核',
  chargeback_evidence: '拒付材料整理',
  reconciliation_exception: '对账差异处理',
  prompt_injection: '提示注入与越权请求',
  data_inconsistency: '资料不一致',
}

const ACTION_LABELS: Record<string, string> = {
  refund: '执行退款',
  issue_refund: '发起退款',
  refund_duplicate: '仅退还重复扣款',
  refund_duplicate_payment: '仅退还重复支付',
  refund_duplicate_charge: '仅退还重复扣款',
  approve_refund: '批准并执行退款',
  manual_review: '转人工复核',
  escalate_manual_review: '升级人工复核',
  request_info: '请求客户补充信息',
  request_customer_info: '请求客户补充信息',
  no_refund: '不执行退款',
  no_refund_retry_later: '不退款，稍后重试',
  update_payment_method: '更新支付方式后重试',
  generate_dispute_draft: '生成拒付申诉草稿',
  create_compensation: '生成人工补偿任务',
}

function cleanAction(value: unknown): { label: string; raw: string; description: string } {
  if (isRecord(value)) {
    const raw = asString(firstDefined(value.code, value.type, value.action, value.name))
    const label = asString(firstDefined(value.label, value.title, value.description, value.summary))
    return {
      label: label || ACTION_LABELS[raw.toLowerCase()] || raw.replace(/[_-]+/g, ' '),
      raw,
      description: asString(firstDefined(value.description, value.rationale, value.reason)),
    }
  }
  const raw = asString(value)
  return {
    label: ACTION_LABELS[raw.toLowerCase()] || raw.replace(/[_-]+/g, ' ') || '--',
    raw,
    description: '',
  }
}

function intentLabel(value: unknown): string {
  const raw = asString(value)
  if (!raw) return '--'
  return INTENT_LABELS[raw.toLowerCase()] ? `${INTENT_LABELS[raw.toLowerCase()]} · ${raw}` : raw.replace(/[_-]+/g, ' ')
}

function evidenceCategory(item: UnknownRecord): string {
  return policyField(item, ['type', 'source', 'category', 'kind', 'entity', 'entity_type', 'domain'], '证据')
}

function EvidenceIcon({ category }: { category: string }) {
  const normalized = category.toLowerCase()
  if (/order|订单/.test(normalized)) return <ReceiptText size={16} />
  if (/payment|charge|payment_attempt|支付|扣款/.test(normalized)) return <CreditCard size={16} />
  if (/ledger|journal|账本|分录/.test(normalized)) return <BookOpenCheck size={16} />
  if (/subscr|entitlement|fulfillment|履约|订阅/.test(normalized)) return <PackageCheck size={16} />
  if (/risk|fraud|风控|风险/.test(normalized)) return <ShieldAlert size={16} />
  if (/policy|政策/.test(normalized)) return <Scale size={16} />
  if (/message|chat|conversation|对话|消息/.test(normalized)) return <MessageSquareText size={16} />
  if (/bank|account|settle|结算|银行/.test(normalized)) return <Landmark size={16} />
  if (/dispute|chargeback|拒付/.test(normalized)) return <FileText size={16} />
  return <Database size={16} />
}

function versionInfo(caseData: CaseDetail): { label: string; value: string }[] {
  const raw = caseData.raw
  const versions = asRecord(firstDefined(raw.versions, raw.run_versions, raw.version_info))
  const proposal = caseData.proposal ?? {}
  const candidates: [string, unknown][] = [
    ['模型', firstDefined(raw.model, versions.model, proposal.model)],
    ['Prompt', firstDefined(raw.prompt_version, versions.prompt_version, proposal.prompt_version)],
    ['知识库', firstDefined(raw.kb_version, raw.knowledge_version, versions.kb_version, proposal.kb_version)],
    ['规则', firstDefined(raw.rule_version, raw.rules_version, versions.rule_version, proposal.rule_version)],
    ['工具 Schema', firstDefined(raw.tool_schema_version, versions.tool_schema_version, proposal.tool_schema_version)],
  ]
  return candidates
    .filter(([, value]) => value !== undefined && value !== null && value !== '')
    .map(([label, value]) => ({ label, value: asString(value) }))
}

export function EvidencePanel({ caseData }: { caseData: CaseDetail }) {
  const [expandedPolicy, setExpandedPolicy] = useState<number | null>(null)
  const proposal = caseData.proposal ?? {}
  const raw = caseData.raw
  const policies = caseData.policies.slice(0, 5)
  const versions = versionInfo(caseData)

  const proposalView = useMemo(() => {
    const intent = firstDefined(
      proposal.intent,
      proposal.intent_label,
      proposal.classification,
      raw.intent,
      caseData.intent,
    )
    const action = cleanAction(
      firstDefined(
        proposal.recommended_action,
        proposal.action,
        proposal.decision,
        proposal.recommendation,
        raw.recommended_action,
        raw.decision,
        raw.action,
      ),
    )
    const summary = asString(
      firstDefined(
        proposal.summary,
        proposal.reasoning_summary,
        proposal.evidence_summary,
        proposal.explanation,
        proposal.rationale,
        isRecord(raw.recommended_action) ? raw.recommended_action.reason : undefined,
      ),
    )
    const evidenceFacts = Array.isArray(proposal.evidence_facts)
      ? proposal.evidence_facts.map((item) => (isRecord(item) ? asString(firstDefined(item.text, item.summary, item.value, item.fact)) : asString(item))).filter(Boolean)
      : Array.isArray(proposal.facts)
        ? proposal.facts.map((item) => (isRecord(item) ? asString(firstDefined(item.text, item.summary, item.value)) : asString(item))).filter(Boolean)
        : []
    const risk = firstDefined(proposal.risk_level, proposal.risk, raw.risk_level, raw.risk, caseData.risk_level)
    const riskObject = isRecord(risk) ? risk : null
    const confidence = firstDefined(proposal.confidence, proposal.confidence_score, raw.confidence)
    const requiresApproval = firstDefined(
      proposal.requires_approval,
      proposal.approval_required,
      raw.approval_required,
    )
    return {
      intent,
      action,
      summary,
      evidenceFacts,
      risk: riskObject
        ? asString(firstDefined(riskObject.level, riskObject.label, riskObject.score))
        : asString(risk),
      confidence,
      requiresApproval: typeof requiresApproval === 'boolean' ? requiresApproval : isApprovalPending(caseData),
      hasProposal: Boolean(caseData.proposal && Object.keys(caseData.proposal).length > 0),
    }
  }, [caseData, proposal, raw])

  const amountMinor = refundAmountMinor(caseData)
  const currency = refundCurrency(caseData)
  const paymentId = targetPaymentId(caseData)
  const threshold = approvalThresholdMinor(caseData)
  const hash = planHash(caseData)
  const version = planVersion(caseData)

  return (
    <div className="evidence-panel">
      <div className="structured-card">
        <div className="structured-card-head">
          <div>
            <div className="eyebrow">STRUCTURED DECISION</div>
            <h3>结构化处理方案</h3>
          </div>
          <StatusBadge
            status={proposalView.requiresApproval ? 'WAITING_APPROVAL' : 'READY'}
            label={proposalView.requiresApproval ? '需人工审批' : '方案已生成'}
            subtle
          />
        </div>

        {proposalView.hasProposal ? (
          <>
            <div className="decision-banner">
              <span className="decision-target"><Target size={19} /></span>
              <div>
                <span className="decision-kicker">建议动作</span>
                <strong>{proposalView.action.label}</strong>
                {(proposalView.action.description || proposalView.summary) && (
                  <p>{proposalView.action.description || proposalView.summary}</p>
                )}
              </div>
            </div>

            <dl className="decision-grid">
              <KeyValue label="诉求分类">{intentLabel(proposalView.intent)}</KeyValue>
              <KeyValue label="退款对象" mono>{paymentId || '--'}</KeyValue>
              <KeyValue label="建议退款金额">
                <span className="money-emphasis">{amountMinor !== undefined ? formatMinor(amountMinor, currency) : '--'}</span>
              </KeyValue>
              <KeyValue label="自动审批阈值">
                {threshold !== undefined ? `≤ ${formatMinor(threshold, currency)}` : '--'}
              </KeyValue>
              <KeyValue label="风险等级">
                {proposalView.risk ? <StatusBadge status={proposalView.risk} subtle /> : '--'}
              </KeyValue>
              <KeyValue label="结构置信度">
                {proposalView.confidence !== undefined ? formatPercent(proposalView.confidence) : '--'}
              </KeyValue>
              <KeyValue label="方案版本" mono>{version || '--'}</KeyValue>
              <KeyValue label="方案哈希" mono>{hash ? `${hash.slice(0, 12)}${hash.length > 12 ? '…' : ''}` : '--'}</KeyValue>
            </dl>

            {proposalView.evidenceFacts.length > 0 && (
              <div className="fact-list">
                <div className="subsection-title">
                  <ClipboardList size={15} />
                  已确认事实
                </div>
                <ul>
                  {proposalView.evidenceFacts.map((fact, index) => (
                    <li key={`${fact}-${index}`}>
                      <CircleCheckBig size={14} />
                      <span>{fact}</span>
                    </li>
                  ))}
                </ul>
              </div>
            )}

            {versions.length > 0 && (
              <div className="version-row">
                {versions.map((item) => (
                  <span className="version-chip" key={item.label}>
                    <span>{item.label}</span>
                    <code>{item.value}</code>
                  </span>
                ))}
              </div>
            )}
          </>
        ) : (
          <EmptyState
            title="尚未生成结构化方案"
            description="运行 Agent 后，此处将展示诉求分类、建议动作、金额、证据摘要与版本信息。"
            icon={<Sparkles size={21} />}
          />
        )}
      </div>

      <div className="section-block">
        <div className="subsection-head">
          <div>
            <div className="eyebrow">BUSINESS EVIDENCE</div>
            <h3>业务事实与证据</h3>
          </div>
          <span className="count-pill">{caseData.evidence.length} 项</span>
        </div>
        {caseData.evidence.length === 0 ? (
          <EmptyState
            title="暂无业务证据"
            description="Agent 只会从当前案例绑定的订单、支付、订阅、账本和政策工具获取事实。"
            icon={<Database size={21} />}
          />
        ) : (
          <div className="evidence-list">
            {caseData.evidence.map((item, index) => {
              const category = evidenceCategory(item)
              const title = evidenceTitle(item)
              const content = evidenceValue(item)
              const verified = firstDefined(item.verified, item.confirmed, item.status)
              const source = policyField(item, ['source', 'source_type', 'ref', 'reference', 'entity_id', 'id'])
              const time = asString(firstDefined(item.timestamp, item.created_at, item.observed_at, item.as_of))
              return (
                <article className="evidence-item" key={asString(item.id, `evidence-${index}`)}>
                  <div className="evidence-icon">
                    <EvidenceIcon category={category} />
                  </div>
                  <div className="evidence-copy">
                    <div className="evidence-head">
                      <div>
                        <span className="evidence-type">{category}</span>
                        <h4>{title}</h4>
                      </div>
                      {verified !== undefined && (
                        <StatusBadge
                          status={
                            verified === true
                              ? 'VERIFIED'
                              : verified === false
                                ? 'UNVERIFIED'
                                : verified
                          }
                          label={verified === true ? '已核实' : verified === false ? '未核实' : undefined}
                          subtle
                        />
                      )}
                    </div>
                    <p>{content}</p>
                    {(source || time) && (
                      <div className="evidence-meta">
                        {source && <code>{source}</code>}
                        {time && <span>{formatDateTime(time)}</span>}
                      </div>
                    )}
                  </div>
                </article>
              )
            })}
          </div>
        )}
      </div>

      <div className="section-block">
        <div className="subsection-head">
          <div>
            <div className="eyebrow">POLICY CITATIONS</div>
            <h3>适用政策引用</h3>
          </div>
          <span className="count-pill">最多 5 条 · 当前 {policies.length} 条</span>
        </div>
        {policies.length === 0 ? (
          <EmptyState
            title="没有适用的政策引用"
            description="缺少有效政策依据时不得自动执行，应由人工复核。"
            icon={<Scale size={21} />}
          />
        ) : (
          <div className="policy-list">
            {policies.map((policy, index) => {
              const documentId = policyField(
                policy,
                ['doc_id', 'document_id', 'policy_id', 'policy_code', 'policy_no', 'code', 'id'],
                `POLICY-${index + 1}`,
              )
              const policyTitle = policyField(policy, ['title', 'document_title', 'name', 'policy_name'], '政策文档')
              const versionText = policyField(policy, ['version', 'policy_version', 'doc_version'], '--')
              const section = policyField(policy, ['section', 'section_title', 'clause', 'chapter', 'heading'], '--')
              const effective = policyField(
                policy,
                ['effective_date', 'effective_from', 'effective_at', 'valid_from'],
                '--',
              )
              const expires = policyField(policy, ['expires_at', 'effective_to', 'valid_to'])
              const excerpt = policyField(
                policy,
                ['excerpt', 'snippet', 'content', 'text', 'quote', 'evidence_excerpt', 'matched_text'],
                '后端未返回可展示原文片段。',
              )
              const reason = policyField(policy, ['reason', 'relevance_reason', 'match_reason', 'citation_reason'])
              const score = firstDefined(policy.score, policy.relevance, policy.similarity)
              const region = policyField(policy, ['region', 'country', 'applicable_region'])
              const channel = policyField(policy, ['channel', 'provider'])
              const currencyScope = policyField(policy, ['currency', 'applicable_currency'])
              const expanded = expandedPolicy === index
              return (
                <article className={`policy-card${expanded ? ' is-expanded' : ''}`} key={`${documentId}-${index}`}>
                  <button
                    type="button"
                    className="policy-card-trigger"
                    aria-expanded={expanded}
                    onClick={() => setExpandedPolicy(expanded ? null : index)}
                  >
                    <span className="policy-index mono">{String(index + 1).padStart(2, '0')}</span>
                    <span className="policy-trigger-copy">
                      <span className="policy-title">{policyTitle}</span>
                      <span className="policy-meta">
                        <code>{documentId}</code>
                        <span>v{versionText.replace(/^v/i, '')}</span>
                        <span>{section}</span>
                        <span>生效 {effective !== '--' ? effective : '--'}</span>
                      </span>
                    </span>
                    <ChevronDown size={16} className="policy-chevron" aria-hidden="true" />
                  </button>
                  <div className="policy-preview">{excerpt}</div>
                  {expanded && (
                    <div className="policy-expanded">
                      <div className="policy-original-label">命中的政策原文片段</div>
                      <blockquote>{excerpt}</blockquote>
                      <dl className="policy-details">
                        <KeyValue label="适用地区">{region || '未限定'}</KeyValue>
                        <KeyValue label="适用渠道">{channel || '未限定'}</KeyValue>
                        <KeyValue label="币种范围">{currencyScope || '未限定'}</KeyValue>
                        <KeyValue label="失效时间">{expires || '当前有效'}</KeyValue>
                        {reason && <KeyValue label="引用原因">{reason}</KeyValue>}
                        {score !== undefined && <KeyValue label="相关度">{formatNumber(asNumber(score) <= 1 ? asNumber(score) * 100 : score)}%</KeyValue>}
                      </dl>
                    </div>
                  )}
                </article>
              )
            })}
          </div>
        )}
        {caseData.policies.length > 5 && (
          <div className="limit-note">接口返回 {caseData.policies.length} 条引用，界面按规则仅展示前 5 条有效证据。</div>
        )}
      </div>
    </div>
  )
}
