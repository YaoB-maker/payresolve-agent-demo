import { expect, test } from '@playwright/test'
import {
  apiJson,
  capture,
  datasetIds,
  datasetString,
  expectToast,
  extractList,
  guardBrowserErrors,
  loginViaUi,
  logoutViaUi,
  resetScenario,
} from './helpers'

function asRecord(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {}
}

function asString(value: unknown, fallback = ''): string {
  return typeof value === 'string' || typeof value === 'number' ? String(value) : fallback
}

test.describe('支付与财务运营', () => {
  test('订阅续费、待生效/按比例变更与税费试算', async ({ page }) => {
    const runtime = guardBrowserErrors(page, '订阅与税费')
    const prepared = await resetScenario('saas_duplicate_charge')
    const subscriptionId = datasetString(prepared, 'subscription_id')

    await loginViaUi(page, 'operator')
    await page.goto('/finance?tab=subscriptions')
    await expect(page.getByRole('heading', { name: '支付与财务运营' })).toBeVisible()
    await expect(page.locator('.finance-page')).toBeVisible()

    await page.getByLabel('搜索订阅').fill(subscriptionId)
    const subscriptionRow = page.locator('table tbody tr').filter({ hasText: subscriptionId }).first()
    await expect(subscriptionRow).toBeVisible()
    await subscriptionRow.click()
    await expect(page.locator('.selected-detail-head h3')).toContainText(subscriptionId)

    await page.getByRole('button', { name: '执行续费' }).click()
    await expectToast(page, '续费模拟已完成')
    await expect(page.locator('.selected-detail-head h3')).toContainText(subscriptionId)

    const planCard = page
      .locator('.finance-action-card')
      .filter({ hasText: '升级 / 降级与按比例计费' })
    await planCard.locator('select').nth(0).selectOption('growth_monthly')
    await planCard.locator('select').nth(1).selectOption('period_end')
    await planCard.getByRole('button', { name: '变更套餐' }).click()
    await expectToast(page, '套餐变更已记录')
    await expect(page.locator('.subscription-pending-strip')).toContainText(
      '待生效套餐 Growth Monthly',
    )

    await planCard.locator('select').nth(0).selectOption('pro_annual')
    await planCard.locator('select').nth(1).selectOption('immediate')
    const immediateResponse = page.waitForResponse(
      (response) =>
        response.url().endsWith('/api/subscriptions/' + subscriptionId + '/change-plan') &&
        response.request().method() === 'POST',
    )
    await planCard.getByRole('button', { name: '变更套餐' }).click()
    expect((await immediateResponse).ok()).toBeTruthy()
    await expect(page.locator('.selected-detail-head h3')).toContainText('Pro Annual')
    await expect(page.locator('.subscription-pending-strip')).toHaveCount(0)

    const taxCard = page.locator('.tax-quote-card')
    await expect(taxCard.locator('select').nth(0)).toHaveValue('US')
    await expect(taxCard.locator('select').nth(1)).toHaveValue('saas')
    await expect(taxCard.locator('select').nth(2)).toHaveValue('USD')
    await expect(taxCard.locator('input[type="number"]')).toHaveValue('10000')
    await taxCard.getByRole('button', { name: '试算税费' }).click()
    await expectToast(page, '税费试算已完成')
    const quote = page.locator('.tax-quote-result')
    await expect(quote).toContainText('US · saas · USD')
    await expect(quote).toContainText('USD 7.25')
    await expect(quote).toContainText('USD 107.25')
    await expect(quote).toContainText('7.25%')
    await expect(quote).toContainText('v2026.1')
    await expect(quote).toContainText('否（本地模拟）')
    await capture(page, '04-finance-subscriptions-tax.png')

    runtime.assertClean()
  })

  test('支付退款、3DS/SCA 回写与不落库路由预览', async ({ page }) => {
    const runtime = guardBrowserErrors(page, '支付与编排')
    const duplicateScenario = await resetScenario('saas_duplicate_charge')
    const paymentId = datasetIds(duplicateScenario, 'payment_ids')[0]
    expect(paymentId, '重复扣款场景应返回支付 ID').toBeTruthy()

    await loginViaUi(page, 'operator')
    await page.goto('/finance?tab=payments')
    await expect(page.getByRole('heading', { name: '支付与财务运营' })).toBeVisible()

    await page.getByLabel('搜索支付').fill(paymentId)
    const paymentRow = page.locator('.selectable-table tbody tr').filter({ hasText: paymentId }).first()
    await expect(paymentRow).toBeVisible()
    await paymentRow.click()
    await expect(page.locator('.selected-detail-head h3')).toContainText(paymentId)

    const refundCard = page.locator('.finance-action-card').filter({ hasText: '发起退款' })
    await expect(refundCard.getByLabel(/退款金额（最小货币单位/)).toBeEnabled()
    await refundCard.getByLabel(/退款金额（最小货币单位/).fill('1000')
    await refundCard.getByLabel('退款原因').fill('E2E 验收：部分退款校验')
    await expect(refundCard.getByLabel(/幂等键/)).not.toHaveValue('')
    await refundCard.getByRole('button', { name: '提交退款' }).click()
    await expectToast(page, '退款请求已处理')
    await expect(page.locator('.finance-page')).toContainText('USD 10.00')
    await capture(page, '04-finance-payment-refund.png')

    const threeDsScenario = await resetScenario('saas_renewal_3ds')
    const threeDsPaymentId = datasetIds(threeDsScenario, 'payment_ids')[0]
    expect(threeDsPaymentId, '3DS 场景应返回支付 ID').toBeTruthy()
    await page.reload()
    await expect(page.getByRole('heading', { name: '支付与财务运营' })).toBeVisible()

    await page.getByLabel('搜索支付').fill(threeDsPaymentId)
    const threeDsRow = page
      .locator('.selectable-table tbody tr')
      .filter({ hasText: threeDsPaymentId })
      .first()
    await expect(threeDsRow).toBeVisible()
    await threeDsRow.click()
    await expect(page.locator('.selected-detail-head h3')).toContainText(threeDsPaymentId)
    await expect(page.getByRole('button', { name: '回写认证结果' })).toBeEnabled()
    await page.getByRole('button', { name: '回写认证结果' }).click()
    await expectToast(page, '3DS / SCA 模拟结果已回写')
    await expect(threeDsRow).toContainText('成功')
    const threeDsPayment = await apiJson<Record<string, unknown>>(
      'operator',
      `/api/payments/${encodeURIComponent(threeDsPaymentId)}`,
    )
    const paymentDetail = asRecord(threeDsPayment.payment)
    expect(['succeeded', 'captured']).toContain(paymentDetail.status)
    expect(asString(asRecord(paymentDetail.three_ds).state)).toBe('success')

    const routeCard = page.locator('.route-preview-card')
    await expect(routeCard).toBeVisible()
    await routeCard.locator('select').nth(0).selectOption('EU')
    await routeCard.locator('select').nth(1).selectOption('EUR')
    await routeCard.locator('select').nth(2).selectOption('low')
    await routeCard.locator('input[type="number"]').fill('5000')
    await routeCard.getByRole('button', { name: '生成路由预览' }).click()
    await expectToast(page, '路由预览已生成')
    const preview = page.locator('.route-preview-result')
    await expect(preview).toContainText('EU · EUR → airwallex')
    await expect(preview).toContainText('模拟预览')
    await expect(preview).toContainText('preview · not_persisted')
    await expect(preview).toContainText('否')
    await capture(page, '04-finance-3ds-route-preview.png')

    runtime.assertClean()
  })

  test('拒付英文草稿、人工模拟提交与胜诉回写', async ({ page }) => {
    const runtime = guardBrowserErrors(page, '拒付生命周期')
    const prepared = await resetScenario('ecommerce_partial_refund_chargeback')
    const disputeId = datasetString(prepared, 'dispute_id')

    await loginViaUi(page, 'operator')
    await page.goto('/finance?tab=disputes')
    await expect(page.getByRole('heading', { name: '支付与财务运营' })).toBeVisible()
    await page.getByLabel('搜索拒付').fill(disputeId)
    const disputeItem = page.locator('.dispute-list-item').filter({ hasText: disputeId }).first()
    await expect(disputeItem).toBeVisible()
    await disputeItem.click()
    await expect(page.locator('.dispute-detail-head h3')).toContainText(disputeId)

    const generateDraft = page.getByRole('button', { name: /生成英文草稿|重新生成草稿/ })
    await generateDraft.click()
    await expectToast(page, '英文草稿已生成')
    const draftDocument = page.locator('.draft-document pre')
    await expect(draftDocument).toBeVisible()
    expect((await draftDocument.innerText()).length).toBeGreaterThan(40)

    await logoutViaUi(page)
    await loginViaUi(page, 'risk')
    await page.goto('/finance?tab=disputes')
    await expect(page.getByRole('heading', { name: '支付与财务运营' })).toBeVisible()
    await page.getByLabel('搜索拒付').fill(disputeId)
    const riskDisputeItem = page.locator('.dispute-list-item').filter({ hasText: disputeId }).first()
    await expect(riskDisputeItem).toBeVisible()
    await riskDisputeItem.click()
    await expect(page.locator('.dispute-detail-head h3')).toContainText(disputeId)

    await page.getByRole('button', { name: '审阅并模拟提交' }).click()
    const submitDialog = page.getByRole('dialog')
    await expect(submitDialog).toContainText('确认模拟提交拒付材料')
    await page.locator('#dispute-submit-note').fill('E2E 验收：人工核对材料后模拟提交')
    const submitRequestPromise = page.waitForRequest(
      (request) =>
        request.method() === 'POST' &&
        request.url().endsWith(`/api/disputes/${encodeURIComponent(disputeId)}/submit`),
    )
    await submitDialog.getByRole('button', { name: '确认模拟提交' }).click()
    const submitPayload = (await submitRequestPromise).postDataJSON() as Record<string, unknown>
    expect(submitPayload.reviewed).toBe(true)
    expect(submitPayload.note).toBe('E2E 验收：人工核对材料后模拟提交')
    await expectToast(page, '拒付材料已模拟提交')

    const outcomeBox = page.locator('.dispute-outcome-box')
    await expect(outcomeBox).toContainText('模拟卡组织结果回写')
    await page.getByRole('button', { name: '模拟胜诉回写' }).click()
    const outcomeDialog = page.getByRole('dialog')
    await expect(outcomeDialog).toContainText('确认模拟胜诉回写')
    await page.getByLabel('结果回写备注（选填）').fill('E2E 验收：模拟收到卡组织胜诉通知')
    await outcomeDialog.getByRole('button', { name: '确认胜诉回写' }).click()
    await expectToast(page, '拒付胜诉结果已回写')
    await expect(page.locator('.dispute-outcome-box.is-final')).toContainText('拒付结果已回写')
    await expect(page.locator('.dispute-outcome-box.is-final')).toContainText('胜诉')
    await capture(page, '04-finance-dispute-won.png')

    runtime.assertClean()
  })

  test('对账运行、仅确认差异、重新匹配与人工补偿', async ({ page }) => {
    const runtime = guardBrowserErrors(page, '对账差异')
    const prepared = await resetScenario('ecommerce_partial_refund_chargeback')
    const settlementId = datasetString(prepared, 'settlement_id')

    await loginViaUi(page, 'risk')
    await page.goto('/finance?tab=reconciliation')
    await expect(page.getByRole('heading', { name: '支付与财务运营' })).toBeVisible()
    const runResponsePromise = page.waitForResponse(
      (response) =>
        response.url().endsWith('/api/reconciliation/run') &&
        response.request().method() === 'POST',
    )
    await page.getByRole('button', { name: '立即运行对账' }).click()
    const runResponse = await runResponsePromise
    expect(runResponse.ok()).toBeTruthy()
    await expectToast(page, '对账任务已完成')
    const runPayload = asRecord(await runResponse.json())
    const runId = asString(asRecord(runPayload.run ?? runPayload.latest_run).id)
    expect(runId, '对账响应应返回本次运行 ID').toBeTruthy()

    const issuesPayload = await apiJson<Record<string, unknown>>(
      'risk',
      `/api/reconciliation/issues?run_id=${encodeURIComponent(runId)}`,
    )
    const runIssues = extractList(issuesPayload, ['items', 'issues', 'differences'])
    const openIssues = runIssues.filter((issue) => asString(issue.status).toLowerCase() === 'open')
    const feeIssue = openIssues.find(
      (issue) =>
        asString(issue.issue_type) === 'fee_deviation' &&
        asString(issue.reference_id) === settlementId,
    )
    const roundingIssue = openIssues.find(
      (issue) => asString(issue.reference_id) === 'rounding_demo_882',
    )
    const acknowledgeIssue = openIssues.find(
      (issue) =>
        issue.id !== feeIssue?.id &&
        issue.id !== roundingIssue?.id &&
        asString(issue.issue_type) !== 'fee_deviation',
    )
    if (!feeIssue || !roundingIssue || !acknowledgeIssue) {
      throw new Error(
        `本次对账缺少待处理差异：fee=${Boolean(feeIssue)} rounding=${Boolean(roundingIssue)} acknowledge=${Boolean(acknowledgeIssue)}；issues=${JSON.stringify(openIssues.map((item) => ({ id: item.id, type: item.issue_type, ref: item.reference_id })))}`,
      )
    }

    const search = page.getByLabel('搜索差异')
    const feeIssueId = asString(feeIssue.id)
    const roundingIssueId = asString(roundingIssue.id)
    const acknowledgeIssueId = asString(acknowledgeIssue.id)

    await search.fill(acknowledgeIssueId)
    const acknowledgeCard = page
      .locator('.recon-card')
      .filter({ hasText: acknowledgeIssueId })
      .first()
    await expect(acknowledgeCard).toBeVisible()
    await acknowledgeCard.getByRole('button', { name: '仅确认差异' }).click()
    const acknowledgeDialog = page.getByRole('dialog')
    await expect(acknowledgeDialog).toContainText('确认差异处理')
    await page.locator('#recon-note').fill('E2E 验收：已人工核对并确认差异，不改账')
    await acknowledgeDialog.getByRole('button', { name: '确认差异' }).click()
    await expectToast(page, '差异已人工确认')
    await expect(acknowledgeCard).toContainText('人工处理已完成')
    await expect(acknowledgeCard).toContainText('仅确认差异')

    await search.fill(feeIssueId)
    const feeCard = page.locator('.recon-card').filter({ hasText: feeIssueId }).first()
    await expect(feeCard).toBeVisible()
    await expect(feeCard).toContainText('fee_deviation')
    await expect(feeCard).toContainText(settlementId)
    await capture(page, '04-finance-reconciliation-open.png')
    await feeCard.getByRole('button', { name: '重新匹配' }).click()
    const rematchDialog = page.getByRole('dialog')
    await expect(rematchDialog).toContainText('确认重新匹配差异')
    await page.locator('#recon-note').fill('E2E 验收：渠道结算文件已更新，执行重新匹配')
    await rematchDialog.getByRole('button', { name: '确认重新匹配' }).click()
    await expectToast(page, '重新匹配已完成')
    await expect(feeCard).toContainText('人工处理已完成')
    await expect(feeCard).toContainText('已重新匹配')

    await search.fill(roundingIssueId)
    const roundingCard = page.locator('.recon-card').filter({ hasText: roundingIssueId }).first()
    await expect(roundingCard).toBeVisible()
    await expect(roundingCard).toContainText('rounding_difference')
    await roundingCard.getByRole('button', { name: '人工确认并生成补偿' }).click()
    const compensateDialog = page.getByRole('dialog')
    await expect(compensateDialog).toContainText('确认生成补偿任务')
    await page.locator('#recon-note').fill('E2E 验收：核对舍入差异并生成补偿分录意图')
    await compensateDialog.getByRole('button', { name: '确认并生成补偿' }).click()
    await expectToast(page, '补偿任务已生成')
    await expect(roundingCard).toContainText('人工处理已完成')
    await expect(roundingCard).toContainText('生成补偿任务')
    await capture(page, '04-finance-reconciliation-compensated.png')

    runtime.assertClean()
  })
})
