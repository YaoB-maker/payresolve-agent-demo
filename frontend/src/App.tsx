import { Component, Suspense, lazy, type ErrorInfo, type ReactNode } from 'react'
import { Navigate, Outlet, Route, Routes } from 'react-router-dom'
import { ShieldCheck } from 'lucide-react'
import { useAuth } from './auth'
import { AppShell } from './components/AppShell'
import { Button } from './components/ui'

const LoginPage = lazy(() => import('./pages/LoginPage').then((module) => ({ default: module.LoginPage })))
const OverviewPage = lazy(() => import('./pages/OverviewPage').then((module) => ({ default: module.OverviewPage })))
const CaseWorkspacePage = lazy(() => import('./pages/CaseWorkspacePage').then((module) => ({ default: module.CaseWorkspacePage })))
const FinancePage = lazy(() => import('./pages/FinancePage').then((module) => ({ default: module.FinancePage })))
const EvaluationPage = lazy(() => import('./pages/EvaluationPage').then((module) => ({ default: module.EvaluationPage })))
const TracingPage = lazy(() => import('./pages/TracingPage').then((module) => ({ default: module.TracingPage })))
const RunbookPage = lazy(() => import('./pages/RunbookPage').then((module) => ({ default: module.RunbookPage })))
const ReleasePage = lazy(() => import('./pages/ReleasePage').then((module) => ({ default: module.ReleasePage })))

function FullPageLoading({ label = '正在恢复本地会话' }: { label?: string }) {
  return (
    <div className="boot-screen" role="status" aria-live="polite">
      <div className="boot-brand">
        <span className="brand-mark brand-mark-large"><ShieldCheck size={27} /></span>
        <div>
          <strong>PayResolve</strong>
          <span>Agent Operations Console</span>
        </div>
      </div>
      <div className="boot-loader">
        <span />
        <span />
        <span />
      </div>
      <p>{label}</p>
    </div>
  )
}

function RouteLoading() {
  return (
    <div className="route-loading" role="status" aria-live="polite">
      <span className="route-loading-spinner" aria-hidden="true" />
      <span>正在加载工作区</span>
    </div>
  )
}

function ProtectedShell() {
  const { status, session } = useAuth()
  if (status === 'checking') return <FullPageLoading />
  if (status !== 'authenticated' || !session) return <Navigate to="/login" replace />
  return (
    <AppShell>
      <Suspense fallback={<RouteLoading />}>
        <Outlet />
      </Suspense>
    </AppShell>
  )
}

function LoginRoute() {
  const { status } = useAuth()
  if (status === 'checking') return <FullPageLoading />
  return (
    <Suspense fallback={<FullPageLoading label="正在加载登录页" />}>
      <LoginPage />
    </Suspense>
  )
}

function FallbackRoute() {
  const { status } = useAuth()
  return <Navigate to={status === 'authenticated' ? '/' : '/login'} replace />
}

class ErrorBoundary extends Component<{ children: ReactNode }, { hasError: boolean; message: string }> {
  constructor(props: { children: ReactNode }) {
    super(props)
    this.state = { hasError: false, message: '' }
  }

  static getDerivedStateFromError(error: unknown) {
    return {
      hasError: true,
      message: error instanceof Error ? error.message : '界面组件发生未预期错误',
    }
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error('PayResolve UI error', error, info.componentStack)
  }

  render() {
    if (this.state.hasError) {
      return (
        <div className="fatal-screen" role="alert">
          <div className="fatal-card">
            <span className="fatal-icon"><ShieldCheck size={24} /></span>
            <h1>界面暂时无法显示</h1>
            <p>{this.state.message}</p>
            <Button variant="primary" onClick={() => window.location.reload()}>
              重新加载页面
            </Button>
          </div>
        </div>
      )
    }
    return this.props.children
  }
}

export default function App() {
  return (
    <ErrorBoundary>
      <Routes>
        <Route path="/login" element={<LoginRoute />} />
        <Route element={<ProtectedShell />}>
          <Route path="/" element={<OverviewPage />} />
          <Route path="/cases" element={<CaseWorkspacePage />} />
          <Route path="/cases/:caseId" element={<CaseWorkspacePage />} />
          <Route path="/finance" element={<FinancePage />} />
          <Route path="/evaluations" element={<EvaluationPage />} />
          <Route path="/tracing" element={<TracingPage />} />
          <Route path="/runbook" element={<RunbookPage />} />
          <Route path="/release" element={<ReleasePage />} />
        </Route>
        <Route path="*" element={<FallbackRoute />} />
      </Routes>
    </ErrorBoundary>
  )
}
