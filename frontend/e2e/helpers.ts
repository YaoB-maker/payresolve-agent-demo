import { expect, request, type APIRequestContext, type Page } from '@playwright/test'
import { mkdirSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

export const UI_URL = process.env.E2E_UI_URL ?? 'http://127.0.0.1:5173'
export const API_URL = process.env.E2E_API_URL ?? 'http://127.0.0.1:8000'
export const DEMO_PASSWORD = 'demo123'

export const ACCOUNTS = {
  operator: {
    email: 'operator@payresolve.local',
    label: '运营专员',
  },
  risk: {
    email: 'risk@payresolve.local',
    label: '风控财务',
  },
  release: {
    email: 'release@payresolve.local',
    label: '发布管理员',
  },
  audit: {
    email: 'audit@payresolve.local',
    label: '审计查看者',
  },
} as const

export type RoleKey = keyof typeof ACCOUNTS

const artifactDir = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  '../../artifacts/e2e',
)

function asRecord(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {}
}

function asString(value: unknown, fallback = ''): string {
  return typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean'
    ? String(value)
    : fallback
}

export function extractList(payload: unknown, keys: string[]): Record<string, unknown>[] {
  if (Array.isArray(payload)) {
    return payload.map((item) => asRecord(item))
  }
  const root = asRecord(payload)
  for (const key of keys) {
    if (Array.isArray(root[key])) {
      return (root[key] as unknown[]).map((item) => asRecord(item))
    }
  }
  for (const nestedKey of ['data', 'result']) {
    const nested = root[nestedKey]
    if (Array.isArray(nested)) {
      return nested.map((item) => asRecord(item))
    }
    const nestedRecord = asRecord(nested)
    for (const key of keys) {
      if (Array.isArray(nestedRecord[key])) {
        return (nestedRecord[key] as unknown[]).map((item) => asRecord(item))
      }
    }
  }
  return []
}

async function loginApi(context: APIRequestContext, role: RoleKey): Promise<void> {
  const response = await context.post('/api/auth/login', {
    data: {
      email: ACCOUNTS[role].email,
      password: DEMO_PASSWORD,
    },
  })
  if (!response.ok()) {
    throw new Error(
      `API 登录失败（${role}）：HTTP ${response.status()} ${await response.text()}`,
    )
  }
}

export async function withApi<T>(
  role: RoleKey,
  callback: (context: APIRequestContext) => Promise<T>,
): Promise<T> {
  const context = await request.newContext({ baseURL: API_URL })
  try {
    await loginApi(context, role)
    return await callback(context)
  } finally {
    await context.dispose()
  }
}

export async function apiJson<T = unknown>(
  role: RoleKey,
  url: string,
  options: { method?: 'GET' | 'POST' | 'PATCH' | 'DELETE'; data?: unknown } = {},
): Promise<T> {
  return withApi(role, async (context) => {
    const response = await context.fetch(url, {
      method: options.method ?? 'GET',
      data: options.data,
    })
    if (!response.ok()) {
      throw new Error(
        `${role} ${options.method ?? 'GET'} ${url} 失败：HTTP ${response.status()} ${await response.text()}`,
      )
    }
    const body = await response.text()
    return (body ? JSON.parse(body) : null) as T
  })
}

export interface PreparedScenario {
  scenarioKey: string
  caseId: string
  caseDetail: Record<string, unknown>
  dataset: Record<string, unknown>
  raw: Record<string, unknown>
}

export async function resetScenario(
  scenarioKey: string,
  role: RoleKey = 'operator',
): Promise<PreparedScenario> {
  const raw = await apiJson<Record<string, unknown>>(
    role,
    `/api/scenarios/${encodeURIComponent(scenarioKey)}/reset`,
    { method: 'POST', data: {} },
  )
  const caseDetail = asRecord(raw.case)
  const context = asRecord(caseDetail.context)
  const dataset = asRecord(context.dataset)
  const caseId = asString(raw.case_id, asString(caseDetail.id))

  if (!caseId || Object.keys(dataset).length === 0) {
    throw new Error(
      `场景 ${scenarioKey} 重置响应缺少案例 ID 或 dataset：${JSON.stringify(raw)}`,
    )
  }

  return { scenarioKey, caseId, caseDetail, dataset, raw }
}

export function datasetString(
  scenario: PreparedScenario,
  key: string,
): string {
  const value = asString(scenario.dataset[key])
  if (!value) {
    throw new Error(
      `场景 ${scenario.scenarioKey} dataset 缺少字段 ${key}：${JSON.stringify(scenario.dataset)}`,
    )
  }
  return value
}

export function datasetIds(scenario: PreparedScenario, key = 'payment_ids'): string[] {
  const raw = scenario.dataset[key]
  if (!Array.isArray(raw)) return []
  return raw.map((value) => asString(value)).filter(Boolean)
}

export async function getCases(role: RoleKey = 'operator'): Promise<Record<string, unknown>[]> {
  const payload = await apiJson<unknown>(role, '/api/cases')
  return extractList(payload, ['items', 'cases', 'data', 'results'])
}

export async function loginViaUi(page: Page, role: RoleKey): Promise<void> {
  await page.goto('/login')
  await expect(page.getByRole('heading', { name: '登录运营工作台' })).toBeVisible()
  await page.locator('#login-email').fill(ACCOUNTS[role].email)
  await page.locator('#login-password').fill(DEMO_PASSWORD)
  await page.getByRole('button', { name: '进入工作台' }).click()
  await expect(page).toHaveURL(/\/$/)
  await expect(page.getByRole('heading', { name: '支付售后运行总览' })).toBeVisible()
  await expect(page.locator('.runtime-user')).toContainText(ACCOUNTS[role].email)
  await expect(page.locator('.sidebar-account')).toContainText(ACCOUNTS[role].label)
}

export async function logoutViaUi(page: Page): Promise<void> {
  await page.getByRole('button', { name: '退出登录' }).click()
  await expect(page).toHaveURL(/\/login$/)
  await expect(page.getByRole('heading', { name: '登录运营工作台' })).toBeVisible()
}

export async function expectToast(
  page: Page,
  title: string,
  timeout = 20_000,
): Promise<void> {
  await expect(page.locator('.toast').filter({ hasText: title }).last()).toBeVisible({
    timeout,
  })
}

export async function capture(page: Page, filename: string): Promise<void> {
  mkdirSync(artifactDir, { recursive: true })
  await page.screenshot({
    path: path.join(artifactDir, filename),
    fullPage: true,
  })
}

export async function captureViewport(page: Page, filename: string): Promise<void> {
  mkdirSync(artifactDir, { recursive: true })
  await page.screenshot({
    path: path.join(artifactDir, filename),
    fullPage: false,
  })
}

export function guardBrowserErrors(page: Page, label: string) {
  const errors: string[] = []

  page.on('pageerror', (error) => {
    errors.push(`[pageerror] ${error.message}`)
  })
  page.on('console', (message) => {
    if (message.type() !== 'error') return
    const text = message.text()
    if (/Failed to load resource: the server responded with a status of/i.test(text)) return
    errors.push(`[console] ${text}`)
  })
  page.on('response', (response) => {
    if (response.status() < 400) return
    const url = response.url()
    if (/favicon\.ico/i.test(url)) return
    if (response.status() === 401 && /\/api\/auth\/me(?:[/?#]|$)/i.test(url)) return
    errors.push(`[http ${response.status()}] ${response.url()}`)
  })

  return {
    errors,
    assertClean() {
      expect(errors, `${label} 出现浏览器运行时错误`).toEqual([])
    },
  }
}

export function looksAcknowledged(alert: Record<string, unknown>): boolean {
  const status = asString(alert.status ?? alert.state).toLowerCase()
  return Boolean(alert.acknowledged_at || alert.acknowledged_by) || /ack|resolved|closed/i.test(status)
}

export function resultPassed(result: Record<string, unknown>): boolean {
  if (typeof result.passed === 'boolean') return result.passed
  return /^(pass|passed|success|ok|completed)$/i.test(
    asString(result.status ?? result.result ?? result.outcome),
  )
}
