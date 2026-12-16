import {
  AlertCircle,
  CheckCircle2,
  ChevronDown,
  Clock3,
  CircleDashed,
  Info,
  LoaderCircle,
  RefreshCw,
  ShieldAlert,
  TriangleAlert,
  X,
  XCircle,
} from 'lucide-react'
import {
  createContext,
  useContext,
  useEffect,
  useId,
  useRef,
  useState,
  type ButtonHTMLAttributes,
  type ReactNode,
} from 'react'
import { asString } from '../types'

export type Tone = 'neutral' | 'info' | 'success' | 'warning' | 'danger' | 'violet' | 'teal'

const STATUS_DEFINITIONS: Record<string, { label: string; tone: Tone }> = {
  NEW: { label: '新建', tone: 'neutral' },
  COLLECTING: { label: '收集证据', tone: 'info' },
  WAITING_CUSTOMER: { label: '等待客户', tone: 'warning' },
  WAITING_APPROVAL: { label: '等待审批', tone: 'warning' },
  MANUAL_REVIEW: { label: '人工复核', tone: 'violet' },
  READY_TO_EXECUTE: { label: '待执行', tone: 'teal' },
  EXECUTING: { label: '执行中', tone: 'info' },
  QUERYING_OUTCOME: { label: '查询结果中', tone: 'info' },
  RECONCILING: { label: '对账中', tone: 'info' },
  RESOLVED: { label: '已解决', tone: 'success' },
  CLOSED: { label: '已关闭', tone: 'success' },
  ARCHIVED: { label: '已归档', tone: 'neutral' },
  PENDING: { label: '待处理', tone: 'warning' },
  PENDING_QUERY: { label: '待查询', tone: 'warning' },
  OUTCOME_UNKNOWN: { label: '结果未知', tone: 'warning' },
  OPEN: { label: '待处理', tone: 'warning' },
  IN_PROGRESS: { label: '处理中', tone: 'info' },
  RUNNING: { label: '运行中', tone: 'info' },
  PROCESSING: { label: '处理中', tone: 'info' },
  SUCCESS: { label: '成功', tone: 'success' },
  SUCCEEDED: { label: '成功', tone: 'success' },
  PASSED: { label: '通过', tone: 'success' },
  PASS: { label: '通过', tone: 'success' },
  OK: { label: '正常', tone: 'success' },
  HEALTHY: { label: '健康', tone: 'success' },
  DEGRADED: { label: '降级', tone: 'warning' },
  UNAVAILABLE: { label: '不可用', tone: 'danger' },
  BALANCED: { label: '已平衡', tone: 'success' },
  UNBALANCED: { label: '不平衡', tone: 'danger' },
  MATCHED: { label: '已匹配', tone: 'success' },
  REMATCHED: { label: '已重新匹配', tone: 'info' },
  SETTLED: { label: '已结算', tone: 'success' },
  CAPTURED: { label: '已捕获', tone: 'success' },
  ACTIVE: { label: '生效中', tone: 'success' },
  APPROVED: { label: '已批准', tone: 'success' },
  RESOLVED_OK: { label: '已处理', tone: 'success' },
  WON: { label: '胜诉', tone: 'success' },
  COMPLETED: { label: '已完成', tone: 'success' },
  FAILED: { label: '失败', tone: 'danger' },
  ERROR: { label: '错误', tone: 'danger' },
  REJECTED: { label: '已拒绝', tone: 'danger' },
  DECLINED: { label: '已拒绝', tone: 'danger' },
  CRITICAL: { label: '严重', tone: 'danger' },
  HIGH: { label: '高风险', tone: 'danger' },
  UNHEALTHY: { label: '异常', tone: 'danger' },
  MISMATCH: { label: '不一致', tone: 'danger' },
  LOST: { label: '败诉', tone: 'danger' },
  BLOCKED: { label: '已阻塞', tone: 'danger' },
  RETURNED: { label: '已退回', tone: 'warning' },
  RETURN_FOR_INFO: { label: '退回补充', tone: 'warning' },
  INVALIDATED: { label: '已失效', tone: 'danger' },
  EXPIRED: { label: '已过期', tone: 'neutral' },
  WAITING: { label: '等待中', tone: 'warning' },
  PENDING_APPROVAL: { label: '待审批', tone: 'warning' },
  WARNING: { label: '警告', tone: 'warning' },
  MEDIUM: { label: '中风险', tone: 'warning' },
  LOW: { label: '低风险', tone: 'success' },
  INFO: { label: '提示', tone: 'info' },
  DRAFT: { label: '草稿', tone: 'neutral' },
  READY: { label: '就绪', tone: 'teal' },
  REQUIRES_ACTION: { label: '需验证', tone: 'warning' },
  REQUIRES_3DS: { label: '3DS 验证中', tone: 'warning' },
  CANARY: { label: '金丝雀中', tone: 'violet' },
  PROMOTED: { label: '已全量', tone: 'success' },
  ROLLED_BACK: { label: '已回滚', tone: 'danger' },
  UNVERIFIED: { label: '未验证', tone: 'neutral' },
  DISABLED: { label: '已停用', tone: 'neutral' },
  PAUSED: { label: '已暂停', tone: 'neutral' },
  REFUNDED: { label: '已退款', tone: 'success' },
  PARTIALLY_REFUNDED: { label: '部分退款', tone: 'teal' },
  VOIDED: { label: '已撤销', tone: 'neutral' },
  DISPUTED: { label: '拒付中', tone: 'danger' },
  ACKNOWLEDGED: { label: '已确认', tone: 'neutral' },
  FIRING: { label: '触发中', tone: 'danger' },
}

export function statusMeta(status: unknown): { label: string; tone: Tone; raw: string } {
  const raw = asString(status).trim()
  const normalized = raw.toUpperCase().replace(/[\s-]+/g, '_')
  if (STATUS_DEFINITIONS[normalized]) return { ...STATUS_DEFINITIONS[normalized], raw }
  const fallbackLabel = raw
    ? raw.replace(/[_-]+/g, ' ').replace(/\b\w/g, (char) => char.toUpperCase())
    : '未知状态'
  return { label: fallbackLabel, tone: 'neutral', raw }
}

export function StatusBadge({
  status,
  label,
  tone,
  dot = true,
  subtle = false,
}: {
  status?: unknown
  label?: string
  tone?: Tone
  dot?: boolean
  subtle?: boolean
}) {
  const meta = statusMeta(status)
  const resolvedTone = tone ?? meta.tone
  return (
    <span
      className={`status-badge tone-${resolvedTone}${subtle ? ' is-subtle' : ''}`}
      title={meta.raw || label}
    >
      {dot && <span className="status-dot" aria-hidden="true" />}
      <span>{label ?? meta.label}</span>
    </span>
  )
}

export function TruthTag({
  children,
  tone = 'neutral',
  icon,
}: {
  children: ReactNode
  tone?: Tone
  icon?: ReactNode
}) {
  return (
    <span className={`truth-tag tone-${tone}`}>
      {icon}
      {children}
    </span>
  )
}

export function Button({
  children,
  variant = 'secondary',
  size = 'md',
  loading = false,
  icon,
  iconRight,
  className = '',
  disabled,
  type = 'button',
  ...rest
}: ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: 'primary' | 'secondary' | 'ghost' | 'danger' | 'danger-quiet' | 'teal'
  size?: 'sm' | 'md' | 'lg'
  loading?: boolean
  icon?: ReactNode
  iconRight?: ReactNode
}) {
  return (
    <button
      type={type}
      className={`btn btn-${variant} btn-${size} ${className}`}
      disabled={disabled || loading}
      aria-busy={loading || undefined}
      {...rest}
    >
      {loading ? <LoaderCircle size={16} className="spin" aria-hidden="true" /> : icon}
      <span>{children}</span>
      {iconRight}
    </button>
  )
}

export function Panel({
  children,
  className = '',
  as: Component = 'section',
  ...rest
}: {
  children: ReactNode
  className?: string
  as?: 'section' | 'div' | 'article' | 'aside'
} & React.HTMLAttributes<HTMLElement>) {
  return (
    <Component className={`panel ${className}`} {...rest}>
      {children}
    </Component>
  )
}

export function PanelHeader({
  title,
  description,
  actions,
  eyebrow,
  icon,
}: {
  title: string
  description?: string
  actions?: ReactNode
  eyebrow?: string
  icon?: ReactNode
}) {
  return (
    <div className="panel-header">
      <div className="panel-heading">
        {icon && <span className="panel-heading-icon">{icon}</span>}
        <div>
          {eyebrow && <div className="eyebrow">{eyebrow}</div>}
          <h2>{title}</h2>
          {description && <p>{description}</p>}
        </div>
      </div>
      {actions && <div className="panel-actions">{actions}</div>}
    </div>
  )
}

export function PageHeader({
  title,
  description,
  eyebrow,
  actions,
}: {
  title: string
  description?: string
  eyebrow?: string
  actions?: ReactNode
}) {
  return (
    <header className="page-header">
      <div>
        {eyebrow && <div className="eyebrow">{eyebrow}</div>}
        <h1>{title}</h1>
        {description && <p className="page-description">{description}</p>}
      </div>
      {actions && <div className="page-actions">{actions}</div>}
    </header>
  )
}

export function MetricCard({
  label,
  value,
  hint,
  icon,
  tone = 'neutral',
  trend,
}: {
  label: string
  value: ReactNode
  hint?: string
  icon?: ReactNode
  tone?: Tone
  trend?: ReactNode
}) {
  return (
    <div className={`metric-card tone-border-${tone}`}>
      <div className="metric-topline">
        <span className="metric-label">{label}</span>
        {icon && <span className={`metric-icon tone-${tone}`}>{icon}</span>}
      </div>
      <div className="metric-value tabular">{value}</div>
      <div className="metric-footer">
        {hint && <span className="metric-hint">{hint}</span>}
        {trend && <span className="metric-trend">{trend}</span>}
      </div>
    </div>
  )
}

export function LoadingBlock({ rows = 4, label = '正在读取数据' }: { rows?: number; label?: string }) {
  return (
    <div className="loading-block" role="status" aria-live="polite">
      <span className="sr-only">{label}</span>
      {Array.from({ length: rows }).map((_, index) => (
        <div className="skeleton-row" key={index} style={{ width: `${92 - (index % 3) * 14}%` }} />
      ))}
    </div>
  )
}

export function ErrorBlock({
  message,
  onRetry,
  title = '数据加载失败',
}: {
  message: string
  onRetry?: () => void
  title?: string
}) {
  return (
    <div className="error-block" role="alert">
      <span className="error-icon">
        <AlertCircle size={20} aria-hidden="true" />
      </span>
      <div>
        <strong>{title}</strong>
        <p>{message}</p>
      </div>
      {onRetry && (
        <Button variant="secondary" size="sm" icon={<RefreshCw size={15} />} onClick={onRetry}>
          重试
        </Button>
      )}
    </div>
  )
}

export function EmptyState({
  title,
  description,
  action,
  icon,
}: {
  title: string
  description?: string
  action?: ReactNode
  icon?: ReactNode
}) {
  return (
    <div className="empty-state">
      <div className="empty-icon">{icon ?? <CircleDashed size={22} aria-hidden="true" />}</div>
      <strong>{title}</strong>
      {description && <p>{description}</p>}
      {action}
    </div>
  )
}

export function InlineNotice({
  tone = 'info',
  title,
  children,
  actions,
}: {
  tone?: Tone
  title?: string
  children: ReactNode
  actions?: ReactNode
}) {
  const icon =
    tone === 'danger' ? (
      <ShieldAlert size={18} />
    ) : tone === 'warning' ? (
      <TriangleAlert size={18} />
    ) : tone === 'success' ? (
      <CheckCircle2 size={18} />
    ) : (
      <Info size={18} />
    )
  return (
    <div className={`inline-notice tone-${tone}`} role={tone === 'danger' ? 'alert' : 'status'}>
      <span className="notice-icon">{icon}</span>
      <div className="notice-copy">
        {title && <strong>{title}</strong>}
        <div>{children}</div>
      </div>
      {actions && <div className="notice-actions">{actions}</div>}
    </div>
  )
}

export function SegmentedTabs<T extends string>({
  tabs,
  value,
  onChange,
  label,
}: {
  tabs: { value: T; label: string; count?: number }[]
  value: T
  onChange: (value: T) => void
  label: string
}) {
  return (
    <div className="segmented-tabs" role="tablist" aria-label={label}>
      {tabs.map((tab) => (
        <button
          key={tab.value}
          type="button"
          role="tab"
          aria-selected={value === tab.value}
          className={value === tab.value ? 'is-active' : ''}
          onClick={() => onChange(tab.value)}
        >
          {tab.label}
          {tab.count !== undefined && <span className="tab-count">{tab.count}</span>}
        </button>
      ))}
    </div>
  )
}

export function SimpleTabs<T extends string>({
  tabs,
  value,
  onChange,
  label,
}: {
  tabs: { value: T; label: string; icon?: ReactNode; count?: number }[]
  value: T
  onChange: (value: T) => void
  label: string
}) {
  return (
    <div className="simple-tabs" role="tablist" aria-label={label}>
      {tabs.map((tab) => (
        <button
          key={tab.value}
          type="button"
          role="tab"
          aria-selected={value === tab.value}
          className={value === tab.value ? 'is-active' : ''}
          onClick={() => onChange(tab.value)}
        >
          {tab.icon}
          <span>{tab.label}</span>
          {tab.count !== undefined && <span className="tab-count">{tab.count}</span>}
        </button>
      ))}
    </div>
  )
}

export function FilterBar({ children }: { children: ReactNode }) {
  return <div className="filter-bar">{children}</div>
}

export function SearchInput({
  value,
  onChange,
  placeholder = '搜索',
  label = '搜索',
}: {
  value: string
  onChange: (value: string) => void
  placeholder?: string
  label?: string
}) {
  return (
    <label className="search-input">
      <span className="sr-only">{label}</span>
      <input
        type="search"
        value={value}
        placeholder={placeholder}
        onChange={(event) => onChange(event.target.value)}
      />
      {value && (
        <button type="button" aria-label="清空搜索" onClick={() => onChange('')}>
          <X size={14} />
        </button>
      )}
    </label>
  )
}

export function SelectField({
  label,
  value,
  onChange,
  children,
  hideLabel = false,
  className = '',
  disabled = false,
}: {
  label: string
  value: string
  onChange: (value: string) => void
  children: ReactNode
  hideLabel?: boolean
  className?: string
  disabled?: boolean
}) {
  const id = useId()
  return (
    <label className={`select-field ${className}`} htmlFor={id}>
      <span className={hideLabel ? 'sr-only' : 'field-label'}>{label}</span>
      <div className="select-control">
        <select
          id={id}
          value={value}
          disabled={disabled}
          onChange={(event) => onChange(event.target.value)}
        >
          {children}
        </select>
        <ChevronDown size={15} aria-hidden="true" />
      </div>
    </label>
  )
}

export function KeyValue({
  label,
  children,
  mono = false,
  align = 'left',
}: {
  label: string
  children: ReactNode
  mono?: boolean
  align?: 'left' | 'right'
}) {
  return (
    <div className={`key-value align-${align}`}>
      <dt>{label}</dt>
      <dd className={mono ? 'mono' : ''}>{children}</dd>
    </div>
  )
}

export function ProgressBar({
  value,
  tone = 'info',
  label,
}: {
  value: number
  tone?: Tone
  label?: string
}) {
  const bounded = Math.max(0, Math.min(100, value))
  return (
    <div
      className={`progress-bar tone-${tone}`}
      role="progressbar"
      aria-label={label}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={Math.round(bounded)}
    >
      <span style={{ width: `${bounded}%` }} />
    </div>
  )
}

export function Disclosure({
  summary,
  children,
  defaultOpen = false,
}: {
  summary: ReactNode
  children: ReactNode
  defaultOpen?: boolean
}) {
  return (
    <details className="disclosure" open={defaultOpen || undefined}>
      <summary>
        <ChevronDown size={15} aria-hidden="true" />
        <span>{summary}</span>
      </summary>
      <div className="disclosure-content">{children}</div>
    </details>
  )
}

export function ConfirmDialog({
  open,
  title,
  description,
  confirmLabel = '确认执行',
  tone = 'primary',
  loading = false,
  onConfirm,
  onClose,
  children,
}: {
  open: boolean
  title: string
  description?: string
  confirmLabel?: string
  tone?: 'primary' | 'danger'
  loading?: boolean
  onConfirm: () => void
  onClose: () => void
  children?: ReactNode
}) {
  const titleId = useId()
  const dialogRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !loading) onClose()
    }
    document.addEventListener('keydown', onKeyDown)
    document.body.classList.add('modal-open')
    dialogRef.current?.focus()
    return () => {
      document.removeEventListener('keydown', onKeyDown)
      document.body.classList.remove('modal-open')
    }
  }, [open, loading, onClose])

  if (!open) return null
  return (
    <div className="modal-backdrop" role="presentation" onMouseDown={() => !loading && onClose()}>
      <div
        className="modal-card"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
        ref={dialogRef}
        onMouseDown={(event) => event.stopPropagation()}
      >
        <div className="modal-head">
          <div>
            <h2 id={titleId}>{title}</h2>
            {description && <p>{description}</p>}
          </div>
          <button type="button" className="icon-btn" aria-label="关闭对话框" onClick={onClose} disabled={loading}>
            <X size={18} />
          </button>
        </div>
        {children && <div className="modal-body">{children}</div>}
        <div className="modal-actions">
          <Button variant="secondary" onClick={onClose} disabled={loading}>
            取消
          </Button>
          <Button variant={tone === 'danger' ? 'danger' : 'primary'} loading={loading} onClick={onConfirm}>
            {confirmLabel}
          </Button>
        </div>
      </div>
    </div>
  )
}

type ToastTone = 'success' | 'danger' | 'info' | 'warning'

interface ToastItem {
  id: number
  title: string
  message?: string
  tone: ToastTone
}

interface ToastContextValue {
  pushToast: (toast: { title: string; message?: string; tone?: ToastTone }) => void
}

const ToastContext = createContext<ToastContextValue>({ pushToast: () => undefined })

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<ToastItem[]>([])
  const counter = useRef(0)

  const pushToast: ToastContextValue['pushToast'] = ({ title, message, tone = 'info' }) => {
    counter.current += 1
    const id = counter.current
    setToasts((current) => [...current, { id, title, message, tone }])
    window.setTimeout(() => {
      setToasts((current) => current.filter((toast) => toast.id !== id))
    }, 4500)
  }

  return (
    <ToastContext.Provider value={{ pushToast }}>
      {children}
      <div className="toast-region" aria-live="polite" aria-atomic="false">
        {toasts.map((toast) => (
          <div className={`toast toast-${toast.tone}`} key={toast.id}>
            <span className="toast-icon">
              {toast.tone === 'success' ? (
                <CheckCircle2 size={18} />
              ) : toast.tone === 'danger' ? (
                <XCircle size={18} />
              ) : toast.tone === 'warning' ? (
                <TriangleAlert size={18} />
              ) : (
                <Info size={18} />
              )}
            </span>
            <div className="toast-copy">
              <strong>{toast.title}</strong>
              {toast.message && <p>{toast.message}</p>}
            </div>
            <button
              type="button"
              className="icon-btn"
              aria-label="关闭通知"
              onClick={() => setToasts((current) => current.filter((item) => item.id !== toast.id))}
            >
              <X size={15} />
            </button>
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  )
}

export function useToast() {
  return useContext(ToastContext)
}

export function DeadlineHint({ children }: { children: ReactNode }) {
  return (
    <span className="deadline-hint">
      <Clock3 size={13} aria-hidden="true" />
      {children}
    </span>
  )
}
