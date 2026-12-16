import { expect, test } from '@playwright/test'
import {
  apiJson,
  capture,
  captureViewport,
  expectToast,
  extractList,
  getCases,
  guardBrowserErrors,
  loginViaUi,
  looksAcknowledged,
  resetScenario,
  resultPassed,
} from './helpers'

function asRecord(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {}
}

function asString(value: unknown, fallback = ''): string {
  return typeof value === 'string' || typeof value === 'number' ? String(value) : fallback
}

test.describe.serial('评测与追踪', () => {
  test('100 条黄金集、结果筛选、Prompt 注册表与政策库', async ({ page }) => {
    const runtime = guardBrowserErrors(page, '评测与优化')
    const latestPayload = await apiJson<Record<string, unknown>>(
      'operator',
      '/api/evaluations/latest?dataset_size=100',
    )
    const latest = asRecord(latestPayload.evaluation ?? latestPayload.report ?? latestPayload)
    const results = Array.isArray(latest.results) ? latest.results.map((item) => asRecord(item)) : []
    const datasetSize = Number(latest.dataset_size ?? asRecord(latest.summary).dataset_size)
    expect(datasetSize, '最近一次完整评测集规模应为 100').toBe(100)
    expect(results, '最近一次评测应返回 100 条逐条结果').toHaveLength(100)

    const passedResults = results.filter(resultPassed)
    const failedResults = results.filter((result) => !resultPassed(result))

    await loginViaUi(page, 'operator')
    await page.goto('/evaluations')
    await expect(page.getByRole('heading', { name: '评测与优化' })).toBeVisible()
    await expect(page.locator('.results-summary-row')).toContainText('共 100 条')
    await expect(page.locator('.results-table tbody tr.clickable-row')).toHaveCount(20)

    const pageFive = page
      .locator('.pagination-controls button')
      .filter({ hasText: /^5$/ })
    await expect(pageFive).toBeVisible()
    await pageFive.click()
    await expect(page.locator('.pagination-bar')).toContainText('第 81–100 条 / 共 100 条')
    await expect(page.locator('.results-table tbody tr.clickable-row')).toHaveCount(20)
    await capture(page, '05-evaluation-100-results.png')

    const outcomeSelect = page.getByLabel('按结果筛选')
    await outcomeSelect.selectOption('passed')
    await expect(
      page.locator('.results-summary-row span').filter({ hasText: '当前筛选' }),
    ).toContainText(new RegExp(`${passedResults.length}\\s*条`))
    await expect(page.locator('.pagination-bar')).toContainText(`共 ${passedResults.length} 条`)

    await outcomeSelect.selectOption('failed')
    await expect(
      page.locator('.results-summary-row span').filter({ hasText: '当前筛选' }),
    ).toContainText(new RegExp(`${failedResults.length}\\s*条`))
    if (failedResults.length > 0) {
      const failedId = asString(failedResults[0].id ?? failedResults[0].case_id)
      await page.getByLabel('搜索逐条结果').fill(failedId)
      await expect(page.locator('.results-table tbody')).toContainText(failedId)
      await expect(page.locator('.results-table tbody')).toContainText('未通过')
      await page.getByLabel('搜索逐条结果').fill('')
    } else {
      await expect(page.getByText('没有匹配当前筛选条件的评测样本')).toBeVisible()
    }

    await outcomeSelect.selectOption('all')
    await page.getByRole('button', { name: '1', exact: true }).click()
    await expect(page.locator('.results-table tbody tr.clickable-row')).toHaveCount(20)
    await page.getByRole('button', { name: '展开评测详情' }).first().click()
    await expect(page.locator('.result-expanded-row')).toBeVisible()
    await expect(page.locator('.result-expanded-row')).toContainText('期望输出')
    await expect(page.locator('.result-expanded-row')).toContainText('实际输出')
    await page.getByRole('button', { name: '收起评测详情' }).click()

    const promptCards = page.locator('.prompt-card')
    await expect(promptCards.first(), 'Prompt 注册表应完成加载').toBeVisible()
    expect(await promptCards.count(), 'Prompt 注册表应至少保留原始基线版本').toBeGreaterThanOrEqual(3)
    await expect(promptCards.filter({ hasText: 'planner-v1' }).first()).toBeVisible()
    const activePromptCard = page.locator('.prompt-card.is-active').first()
    await expect(activePromptCard).toBeVisible()
    await activePromptCard.locator('summary').filter({ hasText: '查看 Prompt 内容' }).click()
    const promptContent = activePromptCard.locator('.code-preview')
    await expect(promptContent).toBeVisible()
    expect((await promptContent.innerText()).length).toBeGreaterThan(30)

    const candidateActivation = page.getByRole('button', { name: '通过回归后激活' })
    await expect(candidateActivation.first()).toBeVisible()
    await candidateActivation.first().click()
    const activateDialog = page.getByRole('dialog')
    await expect(activateDialog).toContainText('激活 Prompt 默认版本')
    await expect(activateDialog).toContainText('如果回归门禁不满足或缺少最近评测证据')
    await activateDialog.getByRole('button', { name: '取消' }).click()
    await expect(activateDialog).toBeHidden()

    await expect(page.locator('.policy-table tbody tr.clickable-row').first()).toBeVisible()
    expect(
      await page.locator('.policy-table tbody tr.clickable-row').count(),
      '政策库应保留原始基线政策与已追加的治理版本',
    ).toBeGreaterThanOrEqual(9)
    await expect(
      page.locator('.policy-table tbody tr').filter({ hasText: 'POL-REF-001' }).first(),
    ).toBeVisible()
    await page.getByRole('button', { name: /查看政策 .* 原文/ }).first().click()
    await expect(page.locator('.policy-origin-panel')).toBeVisible()
    await expect(page.locator('.policy-origin-panel')).toContainText('POLICY SOURCE')
    await capture(page, '05-evaluation-prompts-policies.png')

    runtime.assertClean()
  })

  test('统一 Trace 拓扑、告警筛选与告警确认', async ({ page }) => {
    const runtime = guardBrowserErrors(page, '追踪与告警')
    const cases = await getCases('operator')
    let selectedCase = cases.find((item) => asString(item.trace_id))
    if (!selectedCase) {
      const prepared = await resetScenario('saas_duplicate_charge')
      selectedCase = asRecord(prepared.caseDetail)
    }
    const traceId = asString(selectedCase?.trace_id)
    const caseId = asString(selectedCase?.id)
    if (!traceId) throw new Error('未找到带 Trace ID 的案例，无法验证追踪页面')

    const alertsPayload = await apiJson<Record<string, unknown>>('operator', '/api/alerts')
    const alerts = extractList(alertsPayload, ['items', 'alerts', 'data'])
    const openAlerts = alerts.filter((alert) => !looksAcknowledged(alert))

    await loginViaUi(page, 'operator')
    await page.goto(
      `/tracing?trace=${encodeURIComponent(traceId)}${caseId ? `&case=${encodeURIComponent(caseId)}` : ''}`,
    )
    await expect(page.getByRole('heading', { name: '追踪与告警' })).toBeVisible()
    await expect(page.locator('.trace-overview')).toContainText('Trace 状态')
    await expect(page.locator('.trace-overview')).toContainText(traceId)
    await expect(page.locator('.span-tree-section')).toContainText('多 Agent 与工具调用拓扑')
    expect(await page.locator('.span-card').count()).toBeGreaterThan(0)
    await capture(page, '05-tracing-trace.png')

    const alertTabs = page.locator('.alert-status-tabs')
    await alertTabs.getByRole('tab', { name: /^未确认/ }).click()
    await expect(alertTabs.getByRole('tab', { name: /^未确认/ })).toHaveAttribute(
      'aria-selected',
      'true',
    )
    await alertTabs.getByRole('tab', { name: /^已确认/ }).click()
    await expect(alertTabs.getByRole('tab', { name: /^已确认/ })).toHaveAttribute(
      'aria-selected',
      'true',
    )
    await alertTabs.getByRole('tab', { name: /^全部/ }).click()

    if (openAlerts.length > 0) {
      const openAlertCard = page.locator('.alert-card:not(.is-acknowledged)').first()
      await expect(openAlertCard).toBeVisible()
      const confirmButton = openAlertCard.getByRole('button', { name: '确认告警' })
      await expect(confirmButton).toBeEnabled()
      await confirmButton.click()
      await expectToast(page, '告警已确认')
      await expect(page.locator('.alert-card.is-acknowledged').first()).toBeVisible()
      await capture(page, '05-tracing-alerts.png')
    } else {
      test.info().annotations.push({
        type: 'note',
        description: '当前没有未确认告警，已验证据诊断队列筛选与只读展示；未执行确认写操作。',
      })
      await expect(page.locator('.alerts-panel')).toBeVisible()
      await capture(page, '05-tracing-alerts.png')
    }

    runtime.assertClean()
  })

  test('告警可跳转到运行手册对应章节', async ({ page }) => {
    const runtime = guardBrowserErrors(page, '运行手册')
    const alertsPayload = await apiJson<Record<string, unknown>>('operator', '/api/alerts')
    const alerts = extractList(alertsPayload, ['items', 'alerts', 'data'])
    expect(alerts.length, '至少应有一条告警用于跳转验证').toBeGreaterThan(0)

    const alert =
      alerts.find((item) => {
        const candidate = asString(item.runbook)
        return candidate.startsWith('/runbook#') && candidate !== '/runbook#service-health'
      }) ?? alerts[0]
    const href = asString(alert.runbook)
    expect(href, '告警应返回运行手册深链').toMatch(/^\/runbook#[\w-]+$/)
    const anchor = href.split('#')[1]

    await loginViaUi(page, 'operator')
    await page.goto('/tracing')
    await expect(page.getByRole('heading', { name: '追踪与告警' })).toBeVisible()
    const alertCard = page
      .locator('.alert-card')
      .filter({ hasText: asString(alert.message).slice(0, 24) })
      .first()
    await expect(alertCard).toBeVisible()
    const runbookLink = alertCard.getByRole('link', { name: '打开运行手册' })
    await expect(runbookLink).toHaveAttribute('href', href)

    await runbookLink.click()
    await expect(page).toHaveURL(new RegExp(`/runbook#${anchor}$`))
    await expect(page.getByRole('heading', { name: '运行手册' })).toBeVisible()
    const section = page.locator(`#${anchor}`)
    await expect(section).toBeVisible()
    await expect(section).toContainText('停止条件')
    await expect(section).toBeInViewport()
    const sectionBox = await section.boundingBox()
    expect(sectionBox?.y ?? Number.POSITIVE_INFINITY).toBeLessThan(260)
    await captureViewport(page, '05-runbook-alert-jump.png')

    const auditRunbook = await apiJson<Record<string, unknown>>('audit', '/api/runbook')
    const sections = extractList(auditRunbook, ['sections'])
    expect(sections.length).toBeGreaterThan(0)
    expect(sections.map((item) => asString(item.id))).toContain(anchor)

    runtime.assertClean()
  })
})
