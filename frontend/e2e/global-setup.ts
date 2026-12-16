import { request } from '@playwright/test'

export default async function globalSetup() {
  const apiUrl = process.env.E2E_API_URL ?? 'http://127.0.0.1:8000'
  const uiUrl = process.env.E2E_UI_URL ?? 'http://127.0.0.1:5173'
  const context = await request.newContext()

  try {
    const [health, page] = await Promise.all([
      context.get(`${apiUrl}/health`),
      context.get(`${uiUrl}/`),
    ])

    if (!health.ok()) {
      throw new Error(`后端健康检查失败：GET ${apiUrl}/health -> HTTP ${health.status()}`)
    }
    if (!page.ok()) {
      throw new Error(`前端入口不可访问：GET ${uiUrl}/ -> HTTP ${page.status()}`)
    }

    console.log(`[e2e] 服务就绪：UI ${uiUrl} · API ${apiUrl}（HTTP ${health.status()}/${page.status()}）`)
  } finally {
    await context.dispose()
  }
}
