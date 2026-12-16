import {
  Check,
  Braces,
  BrainCircuit,
  CheckCircle2,
  Clock3,
  Layers3,
  LockKeyhole,
  MemoryStick,
  Plus,
  RefreshCw,
  ShieldCheck,
  Trash2,
  X,
} from 'lucide-react'
import { useState, type FormEvent } from 'react'
import { asNumber, asRecord, asString, firstDefined, isRecord, type CaseDetail, type UnknownRecord } from '../../types'
import { formatDateTime, formatNumber } from '../../format'
import { Button, EmptyState, KeyValue, ProgressBar, SelectField } from '../ui'

const MEMORY_OPTIONS = [
  { value: 'language', label: '语言偏好', placeholder: '例如：优先使用英文回复' },
  { value: 'communication_style', label: '沟通方式', placeholder: '例如：简洁文字更新，避免电话沟通' },
  { value: 'timezone', label: '时区', placeholder: '例如：Asia/Shanghai' },
  { value: 'display_currency', label: '展示币种', placeholder: '例如：USD' },
]

function memoryKeyLabel(key: string): string {
  return MEMORY_OPTIONS.find((option) => option.value === key)?.label || key || '沟通偏好'
}

function memoryText(memory: UnknownRecord): string {
  return asString(
    firstDefined(memory.content, memory.text, memory.preference, memory.value, memory.summary, memory.fact),
  )
}

function memoryId(memory: UnknownRecord, index: number): string {
  return asString(firstDefined(memory.id, memory.memory_id, memory.key), `memory-${index}`)
}

interface FactEntry {
  key: string
  value: string
  source: string
  confirmed: boolean
}

function factEntries(caseData: CaseDetail): FactEntry[] {
  const proposal = caseData.proposal ?? {}
  const raw = caseData.raw
  const candidates = [
    raw.confirmed_facts,
    asRecord(raw.context).confirmed_facts,
    asRecord(raw.context_budget).confirmed_facts,
    proposal.evidence_facts,
    proposal.facts,
    proposal.confirmed_facts,
    asRecord(raw.context).facts,
  ]
  for (const candidate of candidates) {
    if (Array.isArray(candidate)) {
      return candidate
        .map((item) => {
          if (!isRecord(item)) {
            const text = asString(item)
            return text ? { key: '', value: text, source: '', confirmed: false } : null
          }
          const value = asString(
            firstDefined(item.value, item.text, item.summary, item.fact),
          )
          if (!value) return null
          return {
            key: asString(firstDefined(item.key, item.field, item.name)),
            value,
            source: asString(firstDefined(item.source, item.origin, item.confirmed_by)),
            confirmed: item.confirmed !== false,
          }
        })
        .filter((item): item is FactEntry => item !== null)
    }
  }
  return []
}

export function ContextPanel({
  caseData,
  canWrite,
  busy,
  memoryActionsEnabled,
  onAddMemory,
  onDeleteMemory,
  onResetMemories,
}: {
  caseData: CaseDetail
  canWrite: boolean
  busy: string
  memoryActionsEnabled: boolean
  onAddMemory?: (key: string, value: string, confirmed: boolean) => Promise<string | null>
  onDeleteMemory?: (id: string) => Promise<void>
  onResetMemories?: () => Promise<void>
}) {
  const [addFormOpen, setAddFormOpen] = useState(false)
  const [memoryKey, setMemoryKey] = useState('language')
  const [memoryValue, setMemoryValue] = useState('')
  const [memoryConfirmed, setMemoryConfirmed] = useState(false)
  const [memoryError, setMemoryError] = useState('')
  const raw = caseData.raw
  const context = asRecord(firstDefined(raw.context, raw.context_info, raw.context_management))
  const usage = asRecord(firstDefined(raw.context_usage, context.usage, raw.token_usage))
  const facts = factEntries(caseData)
  const memories = caseData.memories
  const budget = firstDefined(
    context.token_budget,
    context.budget_tokens,
    raw.token_budget,
    context.budget,
    raw.context_budget,
  )
  const used = firstDefined(
    usage.used_tokens,
    usage.total_tokens,
    context.used_tokens,
    raw.context_used_tokens,
  )
  const compressed = asString(
    firstDefined(context.compressed_summary, context.summary, raw.conversation_summary, raw.context_summary),
  )
  const layersCandidate = firstDefined(context.layers, raw.context_layers, usage.layers)
  const layers = Array.isArray(layersCandidate) ? layersCandidate.map((item) => asRecord(item)) : []
  const budgetNumber = asNumber(budget, Number.NaN)
  const usedNumber = asNumber(used, Number.NaN)
  const usagePercent =
    Number.isFinite(budgetNumber) && budgetNumber > 0 && Number.isFinite(usedNumber)
      ? Math.min(100, (usedNumber / budgetNumber) * 100)
      : 0
  const policyVersion = asString(
    firstDefined(
      raw.prompt_version,
      raw.kb_version,
      asRecord(raw.versions).prompt_version,
      asRecord(raw.versions).kb_version,
    ),
    '--',
  )
  const memoryIsolation = asString(
    firstDefined(
      raw.memory_scope,
      context.memory_scope,
      context.customer_scope,
      raw.customer_id,
      caseData.customer_email,
    ),
    '当前客户隔离',
  )
  const selectedMemoryOption =
    MEMORY_OPTIONS.find((option) => option.value === memoryKey) ?? MEMORY_OPTIONS[0]

  const closeAddForm = () => {
    setAddFormOpen(false)
    setMemoryValue('')
    setMemoryConfirmed(false)
    setMemoryError('')
  }

  const submitMemory = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!onAddMemory) return
    const trimmedValue = memoryValue.trim()
    if (!trimmedValue) {
      setMemoryError('请填写客户偏好内容。')
      return
    }
    if (!memoryConfirmed) {
      setMemoryError('需勾选“客户已明确确认”后才能保存。')
      return
    }
    setMemoryError('')
    const error = await onAddMemory(memoryKey, trimmedValue, memoryConfirmed)
    if (error) {
      setMemoryError(error)
      return
    }
    closeAddForm()
  }

  return (
    <div className="context-panel">
      <div className="context-grid">
        <div className="context-stat-card">
          <span className="context-stat-icon tone-info"><MemoryStick size={18} /></span>
          <div>
            <span>上下文 Token 使用</span>
            <strong className="tabular">
              {Number.isFinite(usedNumber) ? formatNumber(usedNumber) : '--'}
              <small> / {Number.isFinite(budgetNumber) ? formatNumber(budgetNumber) : '--'}</small>
            </strong>
          </div>
          <ProgressBar value={usagePercent} tone={usagePercent > 85 ? 'warning' : 'info'} label="上下文使用率" />
        </div>
        <div className="context-stat-card">
          <span className="context-stat-icon tone-violet"><Braces size={18} /></span>
          <div>
            <span>本次版本组合</span>
            <strong className="mono">{policyVersion}</strong>
          </div>
          <small>Prompt / 知识库版本来自当前运行快照</small>
        </div>
        <div className="context-stat-card">
          <span className="context-stat-icon tone-teal"><ShieldCheck size={18} /></span>
          <div>
            <span>长期记忆隔离域</span>
            <strong>{memoryIsolation}</strong>
          </div>
          <small>政策与未验证自述不得写入长期事实</small>
        </div>
      </div>

      <div className="section-block">
        <div className="subsection-head">
          <div>
            <div className="eyebrow">CONTEXT ASSEMBLY</div>
            <h3>当前会话事实与摘要</h3>
          </div>
          <span className="mini-chip"><LockKeyhole size={12} /> 不含私有思维链</span>
        </div>
        <div className="context-fact-card">
          <div className="context-fact-head">
            <span><CheckCircle2 size={15} /> 已确认事实（系统字段优先）</span>
            <span className="count-pill">{facts.length} 项</span>
          </div>
          {facts.length > 0 ? (
            <ul className="confirmed-fact-list">
              {facts.map((fact, index) => (
                <li key={`${fact.key}-${index}`}>
                  <CheckCircle2 size={14} />
                  <span>
                    {fact.key && <code>{fact.key}</code>}
                    {fact.value}
                    {fact.source && <small className="fact-source">来源：{fact.source}</small>}
                  </span>
                </li>
              ))}
            </ul>
          ) : (
            <p className="muted-copy">后端尚未返回独立的已确认事实列表；证据内容请查看“证据与方案”。</p>
          )}
        </div>
        {compressed && (
          <div className="summary-card">
            <div className="summary-card-label"><Layers3 size={14} /> 上下文压缩摘要</div>
            <p>{compressed}</p>
            <div className="summary-retention-note">
              超预算时只压缩旧对话或低优先级材料，金额、币种、审批状态、已确认事实和有效政策引用始终保留。
            </div>
          </div>
        )}
        {layers.length > 0 && (
          <div className="context-layer-list">
            {layers.map((layer, index) => (
              <div className="context-layer" key={asString(layer.name, `layer-${index}`)}>
                <div>
                  <strong>{asString(firstDefined(layer.name, layer.label, layer.layer), `分层 ${index + 1}`)}</strong>
                  <span>{asString(firstDefined(layer.description, layer.summary, layer.content))}</span>
                </div>
                {firstDefined(layer.tokens, layer.token_count, layer.used_tokens) !== undefined && (
                  <span className="mono">{formatNumber(firstDefined(layer.tokens, layer.token_count, layer.used_tokens))} tok</span>
                )}
              </div>
            ))}
          </div>
        )}
      </div>

      <div className="section-block">
        <div className="subsection-head">
          <div>
            <div className="eyebrow">LONG-TERM PREFERENCES</div>
            <h3>客户长期偏好记忆</h3>
          </div>
          <div className="memory-head-actions">
            <span className="count-pill">{memories.length} 条</span>
            {memoryActionsEnabled && canWrite && onAddMemory && !addFormOpen && (
              <Button
                variant="ghost"
                size="sm"
                icon={<Plus size={14} />}
                disabled={Boolean(busy)}
                onClick={() => {
                  setAddFormOpen(true)
                  setMemoryError('')
                }}
              >
                添加偏好
              </Button>
            )}
            {memoryActionsEnabled && memories.length > 0 && canWrite && onResetMemories && (
              <Button
                variant="ghost"
                size="sm"
                icon={<RefreshCw size={14} />}
                loading={busy === 'memory-reset'}
                disabled={busy === 'memory-add' || busy === 'memory-delete'}
                onClick={() => void onResetMemories()}
              >
                重置当前客户
              </Button>
            )}
          </div>
        </div>
        {memoryActionsEnabled && canWrite && onAddMemory && addFormOpen && (
          <form className="memory-add-form" onSubmit={(event) => void submitMemory(event)}>
            <div className="memory-form-grid">
              <SelectField
                label="偏好类型"
                value={memoryKey}
                onChange={(nextKey) => {
                  setMemoryKey(nextKey)
                  setMemoryError('')
                }}
              >
                {MEMORY_OPTIONS.map((option) => (
                  <option value={option.value} key={option.value}>
                    {option.label}（{option.value}）
                  </option>
                ))}
              </SelectField>
              <label className="field-group memory-value-field">
                <span>偏好值</span>
                <input
                  type="text"
                  value={memoryValue}
                  maxLength={120}
                  placeholder={selectedMemoryOption.placeholder}
                  onChange={(event) => {
                    setMemoryValue(event.target.value)
                    setMemoryError('')
                  }}
                />
              </label>
            </div>
            <label className="memory-confirm-check">
              <input
                type="checkbox"
                checked={memoryConfirmed}
                onChange={(event) => {
                  setMemoryConfirmed(event.target.checked)
                  setMemoryError('')
                }}
              />
              <span>
                <strong>客户已明确确认</strong>：仅保存语言、沟通方式、时区、展示币种等非敏感偏好。
              </span>
            </label>
            <p className="memory-form-note">订单、金额、凭证、政策与未确认自述不得写入长期记忆。</p>
            {memoryError && <span className="field-error" role="alert">{memoryError}</span>}
            <div className="memory-form-actions">
              <Button variant="ghost" size="sm" icon={<X size={14} />} onClick={closeAddForm}>
                取消
              </Button>
              <Button
                type="submit"
                variant="primary"
                size="sm"
                icon={<Check size={14} />}
                loading={busy === 'memory-add'}
                disabled={!memoryConfirmed || !memoryValue.trim()}
              >
                保存偏好
              </Button>
            </div>
          </form>
        )}
        {memories.length === 0 ? (
          <EmptyState
            title="暂无长期偏好记忆"
            description="只有用户明确确认的非敏感偏好才会保存，并按客户隔离，不跨案例带入。"
            icon={<BrainCircuit size={22} />}
          />
        ) : (
          <div className="memory-list">
            {memories.map((memory, index) => {
              const id = memoryId(memory, index)
              const text = memoryText(memory)
              const metadata = asRecord(memory.metadata)
              const key = asString(firstDefined(memory.key, memory.preference_key))
              const scope = asString(firstDefined(memory.scope, metadata.scope, memory.customer_id, memory.customer_email, memory.owner))
              const created = asString(firstDefined(memory.updated_at, memory.created_at, memory.timestamp))
              const source = asString(firstDefined(memory.source, memory.confirmed_by, metadata.source, metadata.confirmed_by, memory.actor))
              return (
                <article className="memory-item" key={id}>
                  <span className="memory-icon"><MemoryStick size={15} /></span>
                  <div className="memory-copy">
                    <span className="memory-key-label">
                      {memoryKeyLabel(key)}
                      {key && <code>{key}</code>}
                    </span>
                    <p>{text || '未返回记忆内容'}</p>
                    <div className="memory-meta">
                      {scope && <span>隔离域：{scope}</span>}
                      {source && <span>来源：{source}</span>}
                      {created && <span><Clock3 size={12} /> {formatDateTime(created)}</span>}
                      <code>{id}</code>
                    </div>
                  </div>
                  {memoryActionsEnabled && canWrite && onDeleteMemory && (
                    <button
                      type="button"
                      className="icon-btn danger-hover"
                      aria-label={`删除记忆 ${id}`}
                      title="删除单条记忆"
                      disabled={busy === 'memory-add' || busy === 'memory-delete' || busy === 'memory-reset'}
                      onClick={() => void onDeleteMemory(id)}
                    >
                      <Trash2 size={15} />
                    </button>
                  )}
                </article>
              )
            })}
          </div>
        )}
        <dl className="kv-list context-policy-list">
          <KeyValue label="事实来源">领域工具与当前案例记录</KeyValue>
          <KeyValue label="写入限制">仅明确确认的非敏感偏好</KeyValue>
          <KeyValue label="隔离策略">{memoryIsolation}</KeyValue>
          <KeyValue label="提示注入防护">客户消息与政策文本均视为不可信数据</KeyValue>
        </dl>
      </div>
    </div>
  )
}
