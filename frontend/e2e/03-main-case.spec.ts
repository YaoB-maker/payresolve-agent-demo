import { expect, test } from '@playwright/test'
import {
  apiJson,
  capture,
  datasetIds,
  expectToast,
  guardBrowserErrors,
  loginViaUi,
  logoutViaUi,
  resetScenario,
} from './helpers'

test.describe('重复扣款主案例', () => {
  test('故障注入、审批、未知结果查询与恢复闭环', async ({ page }) => {
    const runtime = guardBrowserErrors(page, '重复扣款主案例')
    const prepared = await resetScenario('saas_duplicate_charge')
    const payments = datasetIds(prepared, 'payment_ids')
    expect(payments.length, '重复扣款场景应返回两笔支付').toBeGreaterThanOrEqual(2)
    const duplicatePaymentId = payments[1]

    await loginViaUi(page, 'release')
    await page.goto(`/cases/${encodeURIComponent(prepared.caseId)}`)
    await expect(page.locator('.case-workspace-page')).toBeVisible()
    await expect(page.locator('.case-toolbar')).toContainText('等待审批')
    await expect(page.getByRole('button', { name: '批准方案' })).toBeDisabled()
    await expect(page.getByRole('button', { name: '注入故障并记录' })).toBeEnabled()

    await page.getByLabel('选择故障类型').selectOption('response_timeout')
    await page.getByRole('button', { name: '注入故障并记录' }).click()
    await expectToast(page, '故障已注入')
    await expect(page.locator('.active-fault-banner')).toContainText('响应超时')
    await expect(page.locator('.case-toolbar')).toContainText('已注入故障')
    await capture(page, '03-case-fault-injected.png')

    await logoutViaUi(page)
    await loginViaUi(page, 'operator')
    await page.goto(`/cases/${encodeURIComponent(prepared.caseId)}`)
    await expect(page.locator('.case-toolbar')).toContainText('等待审批')
    await expect(page.locator('.active-fault-banner')).toContainText('当前注入故障')
    await expect(page.locator('.state-kv-grid')).toContainText(duplicatePaymentId)
    await expect(page.getByRole('button', { name: '批准方案' })).toBeEnabled()
    await expect(page.getByRole('button', { name: '注入故障并记录' })).toBeDisabled()

    await expect(page.locator('.evidence-item').first()).toBeVisible()
    await expect(page.locator('.policy-card').first()).toBeVisible()
    await page.getByRole('tab', { name: /计划与 Agent/ }).click()
    await expect(page.locator('.plan-step').first()).toBeVisible()
    await expect(page.locator('.agent-card').first()).toBeVisible()
    await page.getByRole('tab', { name: /证据与方案/ }).click()

    await expect(page.getByRole('tab', { name: /上下文与记忆/ })).toBeVisible()
    await page.getByRole('tab', { name: /上下文与记忆/ }).click()
    await expect(page.locator('.confirmed-fact-list')).toContainText('amount_minor')
    await expect(page.locator('.confirmed-fact-list')).toContainText('来源：case_record')
    await expect(page.locator('.context-stat-card').first()).toContainText('上下文 Token 使用')
    await capture(page, '03-case-context-facts.png')
    await page.getByRole('tab', { name: /证据与方案/ }).click()

    await page.getByRole('button', { name: '批准方案' }).click()
    const approveDialog = page.getByRole('dialog')
    await expect(approveDialog).toContainText('确认批准当前方案')
    await page.locator('#approval-reason').fill('E2E 验收：核对重复扣款证据后批准')
    await capture(page, '03-case-approval-dialog.png')
    await approveDialog.getByRole('button', { name: '确认批准' }).click()
    await expectToast(page, '方案已批准')
    await expect(page.locator('.case-toolbar')).toContainText('待执行')
    await expect(page.locator('.approval-decision')).toContainText('审批已记录')

    await page.getByRole('button', { name: '执行获批退款' }).click()
    await expectToast(page, '执行请求已提交')
    await expect(page.locator('.case-toolbar')).toContainText('查询结果中')
    await expect(page.getByRole('button', { name: '查询结果并恢复' })).toBeVisible()
    await capture(page, '03-case-querying-outcome.png')

    await page.getByRole('button', { name: '查询结果并恢复' }).click()
    await expectToast(page, '恢复处理已执行')
    await expect(page.locator('.case-toolbar')).toContainText('已解决')
    await expect(page.locator('.next-step-card')).toContainText('业务目标已完成')
    await capture(page, '03-case-resolved.png')

    const detail = await apiJson<Record<string, unknown>>(
      'operator',
      `/api/cases/${encodeURIComponent(prepared.caseId)}`,
    )
    expect(detail.status, '案例最终状态应为 RESOLVED').toBe('RESOLVED')

    await page.getByRole('link', { name: '查看 Trace' }).click()
    await expect(page).toHaveURL(/\/tracing\?trace=/)
    await expect(page.getByRole('heading', { name: '追踪与告警' })).toBeVisible()

    runtime.assertClean()
  })

  test('运营取消 Agent 运行后转人工且不产生退款', async ({ page }) => {
    const runtime = guardBrowserErrors(page, '主案例取消运行')
    const prepared = await resetScenario('saas_duplicate_charge')

    await loginViaUi(page, 'operator')
    await page.goto(`/cases/${encodeURIComponent(prepared.caseId)}`)
    await expect(page.locator('.case-workspace-page')).toBeVisible()
    await expect(page.locator('.case-toolbar')).toContainText('等待审批')

    await page.getByRole('button', { name: '取消本次运行并转人工' }).click()
    await expectToast(page, 'Agent 运行已取消')
    await expect(page.locator('.case-toolbar')).toContainText('人工复核')
    await expect(page.locator('.next-step-card')).toContainText('恢复人工处理')
    await expect(page.getByRole('button', { name: '取消本次运行并转人工' })).toHaveCount(0)
    await capture(page, '03-case-run-cancelled.png')

    const detail = await apiJson<Record<string, unknown>>(
      'operator',
      `/api/cases/${encodeURIComponent(prepared.caseId)}`,
    )
    const runControl = detail.run_control as Record<string, unknown>
    expect(detail.status).toBe('MANUAL_REVIEW')
    expect(runControl.cancelled).toBe(true)
    expect(runControl.cancellation_reason).toBe('cancelled_by_operator')
    expect(detail.refunds).toEqual([])

    runtime.assertClean()
  })
})
