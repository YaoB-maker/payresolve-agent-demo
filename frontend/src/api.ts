import type { HealthResponse, Session } from './types'
import { normalizeUser, unwrapObject } from './types'

const configuredBase = (import.meta.env.VITE_API_BASE as string | undefined)?.trim()
const API_BASE = configuredBase ? configuredBase.replace(/\/$/, '') : ''

export class ApiError extends Error {
  status: number
  payload: unknown

  constructor(message: string, status: number, payload?: unknown) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.payload = payload
  }
}

function extractErrorDetail(payload: unknown): string {
  if (typeof payload === 'string' && payload.trim()) return payload
  if (!payload || typeof payload !== 'object') return ''
  const record = payload as Record<string, unknown>
  const detail = record.detail ?? record.message ?? record.error
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    return detail
      .map((entry) => {
        if (typeof entry === 'string') return entry
        if (entry && typeof entry === 'object') {
          const item = entry as Record<string, unknown>
          const location = Array.isArray(item.loc) ? item.loc.join('.') : ''
          return [location, item.msg ?? item.message].filter(Boolean).join(': ')
        }
        return String(entry)
      })
      .filter(Boolean)
      .join('；')
  }
  if (detail && typeof detail === 'object') return JSON.stringify(detail)
  return ''
}

interface RequestOptions extends Omit<RequestInit, 'body'> {
  body?: unknown
  timeoutMs?: number
  skipUnauthorizedEvent?: boolean
}

export async function request<T = unknown>(path: string, options: RequestOptions = {}): Promise<T> {
  const { body, timeoutMs = 30000, skipUnauthorizedEvent = false, headers, ...init } = options
  const controller = new AbortController()
  const timer = window.setTimeout(() => controller.abort(), timeoutMs)
  const isForm = body instanceof FormData
  const requestHeaders = new Headers(headers)
  requestHeaders.set('Accept', 'application/json')
  if (body !== undefined && !isForm) requestHeaders.set('Content-Type', 'application/json')

  try {
    const response = await fetch(`${API_BASE}${path}`, {
      ...init,
      body: body === undefined ? undefined : isForm ? body : JSON.stringify(body),
      headers: requestHeaders,
      credentials: 'include',
      signal: controller.signal,
    })

    const contentType = response.headers.get('content-type') ?? ''
    const rawText = await response.text()
    let payload: unknown = undefined
    if (rawText) {
      if (contentType.includes('application/json')) {
        try {
          payload = JSON.parse(rawText)
        } catch {
          payload = rawText
        }
      } else {
        payload = rawText
      }
    }

    if (!response.ok) {
      const detail = extractErrorDetail(payload)
      const message =
        detail ||
        (response.status === 401
          ? '登录状态已失效，请重新登录'
          : response.status === 403
            ? '当前角色无权限执行此操作'
            : response.status === 404
              ? '接口不存在或资源已被移除'
              : response.status >= 500
                ? '服务处理失败，请稍后重试'
                : `请求失败（HTTP ${response.status}）`)
      if (response.status === 401 && !skipUnauthorizedEvent) {
        window.dispatchEvent(new CustomEvent('payresolve:unauthorized'))
      }
      throw new ApiError(message, response.status, payload)
    }

    return payload as T
  } catch (error) {
    if (error instanceof ApiError) throw error
    if (error instanceof DOMException && error.name === 'AbortError') {
      throw new ApiError('请求超时，请检查本地服务状态后重试', 0, error)
    }
    throw new ApiError('无法连接本地后端服务，请确认 API 已启动', 0, error)
  } finally {
    window.clearTimeout(timer)
  }
}

export const api = {
  get<T = unknown>(path: string, options?: RequestOptions) {
    return request<T>(path, { ...options, method: 'GET' })
  },
  post<T = unknown>(path: string, body?: unknown, options?: RequestOptions) {
    return request<T>(path, { ...options, method: 'POST', body: body ?? {} })
  },
  patch<T = unknown>(path: string, body?: unknown, options?: RequestOptions) {
    return request<T>(path, { ...options, method: 'PATCH', body: body ?? {} })
  },
  delete<T = unknown>(path: string, options?: RequestOptions) {
    return request<T>(path, { ...options, method: 'DELETE' })
  },
  health() {
    return request<HealthResponse>('/health', { skipUnauthorizedEvent: true, timeoutMs: 8000 })
  },
  async login(email: string, password: string): Promise<Session> {
    const payload = await api.post('/api/auth/login', { email, password }, { skipUnauthorizedEvent: true })
    return normalizeUser(payload, email)
  },
  async me(): Promise<Session> {
    const payload = await api.get('/api/auth/me', { skipUnauthorizedEvent: true })
    return normalizeUser(payload)
  },
  logout() {
    return api.post('/api/auth/logout', {}, { skipUnauthorizedEvent: true })
  },
}

export function errorMessage(error: unknown): string {
  if (error instanceof Error && error.message) return error.message
  return '操作未完成，请稍后重试'
}

export function responseRecord(payload: unknown): Record<string, unknown> {
  return unwrapObject(payload, ['result', 'data'])
}
