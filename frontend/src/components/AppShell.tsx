import {
  Activity,
  BellRing,
  BookOpen,
  ChevronRight,
  FlaskConical,
  Gauge,
  LogOut,
  Menu,
  ReceiptText,
  Rocket,
  ShieldCheck,
  Sparkles,
  X,
} from 'lucide-react'
import { useCallback, useEffect, useState, type ReactNode } from 'react'
import { NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom'
import { api, errorMessage } from '../api'
import { useAuth } from '../auth'
import { ROLE_META, asRecord, asString, firstDefined, type HealthResponse } from '../types'
import { TruthTag } from './ui'

const navigation = [
  { to: '/', label: '总览与场景', icon: Gauge, end: true },
  { to: '/cases', label: '案例工作台', icon: Sparkles },
  { to: '/finance', label: '支付与财务', icon: ReceiptText },
  { to: '/evaluations', label: '评测与优化', icon: FlaskConical },
  { to: '/tracing', label: '追踪与告警', icon: Activity },
  { to: '/runbook', label: '运行手册', icon: BookOpen },
  { to: '/release', label: '发布与运维', icon: Rocket },
]

function deriveModelLabel(health: HealthResponse | null): string {
  if (!health) return '模型检测中'
  const record = asRecord(health)
  const runtime = asRecord(firstDefined(record.runtime, record.config, record.modes))
  const raw = asString(
    firstDefined(
      record.model,
      record.model_name,
      record.demo_model,
      runtime.model,
      runtime.demo_model,
      asRecord(record.checks).model,
      record.mode,
    ),
  ).trim()
  if (!raw) return 'Agnes / Demo Script'
  const normalized = raw.toLowerCase()
  if (normalized.includes('script')) return 'Demo Script'
  if (normalized.includes('agnes')) return `Agnes · ${raw.includes('agnes-3') ? raw : 'agnes-3.0-flash'}`
  return raw
}

function ShellLink({
  to,
  label,
  icon: Icon,
  end,
  onClick,
}: {
  to: string
  label: string
  icon: typeof Gauge
  end?: boolean
  onClick?: () => void
}) {
  return (
    <NavLink
      to={to}
      end={end}
      onClick={onClick}
      className={({ isActive }) => `nav-link${isActive ? ' is-active' : ''}`}
    >
      <Icon size={18} strokeWidth={1.9} aria-hidden="true" />
      <span>{label}</span>
      <ChevronRight size={14} className="nav-chevron" aria-hidden="true" />
    </NavLink>
  )
}

export function AppShell({ children }: { children?: ReactNode }) {
  const { session, logout } = useAuth()
  const location = useLocation()
  const navigate = useNavigate()
  const [health, setHealth] = useState<HealthResponse | null>(null)
  const [healthOffline, setHealthOffline] = useState(false)
  const [mobileOpen, setMobileOpen] = useState(false)
  const [loggingOut, setLoggingOut] = useState(false)

  const refreshHealth = useCallback(async () => {
    try {
      const response = await api.health()
      setHealth(response)
      setHealthOffline(false)
    } catch {
      setHealthOffline(true)
    }
  }, [])

  useEffect(() => {
    void refreshHealth()
    const timer = window.setInterval(() => void refreshHealth(), 30000)
    return () => window.clearInterval(timer)
  }, [refreshHealth])

  useEffect(() => {
    setMobileOpen(false)
  }, [location.pathname])

  const role = session?.role ?? 'audit'
  const roleMeta = ROLE_META[role]
  const roleLabel = roleMeta?.label ?? role
  const displayName = session?.user.display_name || session?.user.name || roleLabel
  const displayEmail = session?.user.email || roleMeta?.email || ''
  const modelLabel = deriveModelLabel(health)

  const handleLogout = async () => {
    setLoggingOut(true)
    await logout()
    navigate('/login', { replace: true })
  }

  return (
    <div className="app-shell">
      <a href="#main-content" className="skip-link">
        跳到主要内容
      </a>
      <aside className={`sidebar${mobileOpen ? ' is-open' : ''}`} aria-label="主导航">
        <div className="brand-block">
          <div className="brand-mark" aria-hidden="true">
            <ShieldCheck size={22} />
          </div>
          <div>
            <div className="brand-name">PayResolve</div>
            <div className="brand-subtitle">Agent Operations</div>
          </div>
          <button
            type="button"
            className="sidebar-close icon-btn"
            aria-label="关闭导航"
            onClick={() => setMobileOpen(false)}
          >
            <X size={19} />
          </button>
        </div>

        <div className="sidebar-section-label">运营工作区</div>
        <nav className="sidebar-nav">
          {navigation.map((item) => (
            <ShellLink key={item.to} {...item} />
          ))}
        </nav>

        <div className="sidebar-context">
          <div className="sidebar-context-title">环境说明</div>
          <div className="sidebar-context-row">
            <span className="sidebar-dot" />
            <span>本地演示环境</span>
          </div>
          <p>所有交易均为合成数据，无真实资金或公网部署。</p>
        </div>

        <div className="sidebar-account">
          <div className="account-avatar" aria-hidden="true">
            {displayName.slice(0, 1).toUpperCase()}
          </div>
          <div className="account-info">
            <strong>{displayName}</strong>
            <span>{roleLabel}</span>
          </div>
          <button
            type="button"
            className="icon-btn account-logout"
            aria-label="退出登录"
            title="退出登录"
            onClick={() => void handleLogout()}
            disabled={loggingOut}
          >
            <LogOut size={17} />
          </button>
        </div>
      </aside>

      {mobileOpen && (
        <button
          type="button"
          className="sidebar-scrim"
          aria-label="关闭导航"
          onClick={() => setMobileOpen(false)}
        />
      )}

      <div className="workspace">
        <div className="runtime-bar">
          <button
            type="button"
            className="mobile-menu-btn icon-btn"
            aria-label="打开导航"
            onClick={() => setMobileOpen(true)}
          >
            <Menu size={20} />
          </button>
          <div className="runtime-tags" aria-label="运行模式">
            <TruthTag tone="teal">SYNTHETIC</TruthTag>
            <TruthTag tone="info">Local Simulator</TruthTag>
            <TruthTag tone="violet">{modelLabel}</TruthTag>
            <TruthTag>本地 Kubernetes</TruthTag>
            <TruthTag>无真实云部署</TruthTag>
          </div>
          <div className="runtime-right">
            <span className={`health-pill${healthOffline ? ' is-offline' : ''}`}>
              <span className="health-dot" aria-hidden="true" />
              {healthOffline ? '后端离线' : '本地服务就绪'}
            </span>
            <span className="runtime-user">
              <BellRing size={15} aria-hidden="true" />
              {displayEmail}
            </span>
          </div>
        </div>

        <main id="main-content" tabIndex={-1} className="main-content">
          {children ?? <Outlet />}
        </main>
      </div>
    </div>
  )
}

export function OfflineBanner({ error, onRetry }: { error: string; onRetry: () => Promise<void> }) {
  const [retrying, setRetrying] = useState(false)
  const handleRetry = async () => {
    setRetrying(true)
    try {
      await onRetry()
    } finally {
      setRetrying(false)
    }
  }
  return (
    <div className="offline-banner" role="alert">
      <span>{error || '无法连接本地后端服务'}</span>
      <button type="button" onClick={() => void handleRetry()} disabled={retrying}>
        {retrying ? '重试中…' : '重新检测'}
      </button>
    </div>
  )
}
