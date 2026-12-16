import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react'
import { api, ApiError, errorMessage } from './api'
import type { Session } from './types'

type AuthStatus = 'checking' | 'authenticated' | 'anonymous' | 'offline'

interface AuthContextValue {
  session: Session | null
  status: AuthStatus
  error: string
  login: (email: string, password: string) => Promise<Session>
  logout: () => Promise<void>
  retryBootstrap: () => Promise<void>
  clearSession: () => void
}

const AuthContext = createContext<AuthContextValue | null>(null)

export function AuthProvider({ children }: { children: ReactNode }) {
  const [session, setSession] = useState<Session | null>(null)
  const [status, setStatus] = useState<AuthStatus>('checking')
  const [error, setError] = useState('')

  const clearSession = useCallback(() => {
    setSession(null)
    setStatus('anonymous')
  }, [])

  const bootstrap = useCallback(async () => {
    setStatus('checking')
    setError('')
    try {
      const current = await api.me()
      setSession(current)
      setStatus('authenticated')
    } catch (caught) {
      setSession(null)
      if (caught instanceof ApiError && (caught.status === 401 || caught.status === 403)) {
        setStatus('anonymous')
      } else {
        setError(errorMessage(caught))
        setStatus('offline')
      }
    }
  }, [])

  useEffect(() => {
    void bootstrap()
    const onUnauthorized = () => {
      setSession(null)
      setStatus('anonymous')
    }
    window.addEventListener('payresolve:unauthorized', onUnauthorized)
    return () => window.removeEventListener('payresolve:unauthorized', onUnauthorized)
  }, [bootstrap])

  const login = useCallback(async (email: string, password: string) => {
    const nextSession = await api.login(email, password)
    setSession(nextSession)
    setStatus('authenticated')
    setError('')
    return nextSession
  }, [])

  const logout = useCallback(async () => {
    try {
      await api.logout()
    } catch {
      // Local session is cleared even when the backend is temporarily unavailable.
    } finally {
      clearSession()
    }
  }, [clearSession])

  const value = useMemo<AuthContextValue>(
    () => ({
      session,
      status,
      error,
      login,
      logout,
      retryBootstrap: bootstrap,
      clearSession,
    }),
    [session, status, error, login, logout, bootstrap, clearSession],
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext)
  if (!context) throw new Error('useAuth must be used inside AuthProvider')
  return context
}
