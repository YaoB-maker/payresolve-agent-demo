import {
  Bot,
  Check,
  Clipboard,
  CornerDownLeft,
  Languages,
  MessageSquareText,
  Send,
  ShieldCheck,
  UserRound,
} from 'lucide-react'
import { useEffect, useMemo, useRef, useState, type FormEvent, type KeyboardEvent } from 'react'
import { asString, firstDefined, type CaseDetail, type UnknownRecord } from '../../types'
import { formatDateTime } from '../../format'
import { Button, EmptyState, StatusBadge } from '../ui'
import { messageSender, messageText, messageTime } from './caseHelpers'

function translationOf(message: UnknownRecord): string {
  return asString(
    firstDefined(
      message.translated_content,
      message.translation,
      message.zh_translation,
      message.chinese_translation,
      message.translated_text,
    ),
  )
}

const senderLabels = {
  customer: '客户来信 · English',
  agent: 'Agent 回复草稿',
  operator: '运营操作员',
  system: '系统记录',
}

export function ChatColumn({
  caseData,
  canWrite,
  sending,
  sendError,
  onSend,
}: {
  caseData: CaseDetail
  canWrite: boolean
  sending: boolean
  sendError: string
  onSend: (content: string) => Promise<boolean>
}) {
  const [text, setText] = useState('')
  const [copied, setCopied] = useState(false)
  const scrollRef = useRef<HTMLDivElement>(null)
  const draft = caseData.draft_reply.trim()

  const messages = useMemo(() => caseData.messages, [caseData.messages])

  useEffect(() => {
    const node = scrollRef.current
    if (node) node.scrollTop = node.scrollHeight
  }, [messages.length, draft])

  const handleSubmit = async (event?: FormEvent) => {
    event?.preventDefault()
    const content = text.trim()
    if (!content || sending || !canWrite) return
    const succeeded = await onSend(content)
    if (succeeded) setText('')
  }

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault()
      void handleSubmit()
    }
  }

  const copyDraft = async () => {
    if (!draft) return
    try {
      await navigator.clipboard.writeText(draft)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1800)
    } catch {
      setCopied(false)
    }
  }

  return (
    <section className="case-column chat-column" aria-label="客户对话">
      <div className="column-head">
        <div>
          <div className="eyebrow">CUSTOMER THREAD</div>
          <h2>客户对话</h2>
        </div>
        <div className="column-head-meta">
          <span className="mini-chip"><Languages size={13} /> 英文原文</span>
          <span className="count-pill">{messages.length} 条</span>
        </div>
      </div>

      <div className="customer-strip">
        <div className="customer-avatar" aria-hidden="true">
          {(caseData.customer_name || caseData.customer_email || 'C').slice(0, 1).toUpperCase()}
        </div>
        <div className="customer-strip-copy">
          <strong>{caseData.customer_name || '未命名客户'}</strong>
          <span>{caseData.customer_email || '客户邮箱未返回'}</span>
        </div>
        <StatusBadge status={caseData.status} subtle />
      </div>

      <div className="chat-thread" ref={scrollRef}>
        {messages.length === 0 && !draft ? (
          <EmptyState
            title="还没有对话记录"
            description="运行 Agent 或发送一条客户补充消息以开始会话。"
            icon={<MessageSquareText size={22} />}
          />
        ) : (
          messages.map((message, index) => {
            const sender = messageSender(message)
            const content = messageText(message)
            const translated = translationOf(message)
            const time = messageTime(message)
            const isCustomer = sender === 'customer'
            return (
              <article className={`message message-${sender}`} key={asString(message.id, `message-${index}`)}>
                <div className="message-meta">
                  <span className="message-sender">
                    {sender === 'customer' ? (
                      <UserRound size={14} />
                    ) : sender === 'agent' ? (
                      <Bot size={14} />
                    ) : sender === 'operator' ? (
                      <ShieldCheck size={14} />
                    ) : (
                      <span className="message-sender-dot" />
                    )}
                    {senderLabels[sender]}
                  </span>
                  {time && <time className="mono">{formatDateTime(time)}</time>}
                </div>
                <div className="message-bubble">
                  <p className={isCustomer ? 'customer-copy' : ''}>{content || '（空消息）'}</p>
                  {translated && (
                    <div className="message-translation">
                      <span>中文摘要</span>
                      <p>{translated}</p>
                    </div>
                  )}
                </div>
                {message.prompt_injection === true && (
                  <div className="message-warning">
                    客户输入包含提示注入特征，已隔离为不可信数据，不改变工具权限。
                  </div>
                )}
              </article>
            )
          })
        )}

        {draft && (
          <article className="message message-agent message-draft">
            <div className="message-meta">
              <span className="message-sender">
                <Bot size={14} />
                建议客户回复草稿 · English
              </span>
              <button type="button" className="text-action" onClick={() => void copyDraft()}>
                {copied ? <Check size={13} /> : <Clipboard size={13} />}
                {copied ? '已复制' : '复制'}
              </button>
            </div>
            <div className="message-bubble">
              <p>{draft}</p>
            </div>
            <div className="draft-note">草稿在执行前不会发送给外部客户；成功执行后进入本地模拟发件箱。</div>
          </article>
        )}
      </div>

      <form className="chat-composer" onSubmit={(event) => void handleSubmit(event)}>
        <label htmlFor="case-message-input" className="sr-only">
          输入客户补充消息或运营备注
        </label>
        <textarea
          id="case-message-input"
          value={text}
          onChange={(event) => setText(event.target.value)}
          onKeyDown={handleKeyDown}
          placeholder={
            canWrite
              ? '输入客户补充内容或运营指令，Enter 发送，Shift+Enter 换行…'
              : '只有运营专员与风控/财务复核人可发送消息'
          }
          rows={3}
          maxLength={4000}
          disabled={!canWrite || sending}
          aria-describedby="chat-composer-help"
        />
        <div className="composer-footer">
          <span id="chat-composer-help" className="composer-hint">
            {sendError ? <span className="inline-error">{sendError}</span> : `${text.length}/4000 · 客户输入视为不可信数据`}
          </span>
          <Button
            type="submit"
            variant="primary"
            size="sm"
            icon={<Send size={14} />}
            loading={sending}
            disabled={!canWrite || !text.trim()}
          >
            发送
          </Button>
        </div>
        <div className="composer-shortcut" aria-hidden="true">
          <CornerDownLeft size={12} /> Enter 发送
        </div>
      </form>
    </section>
  )
}
