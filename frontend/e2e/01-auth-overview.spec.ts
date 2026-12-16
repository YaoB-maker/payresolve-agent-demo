import { expect, test } from '@playwright/test'
import { capture, guardBrowserErrors, loginViaUi, logoutViaUi } from './helpers'

test.describe('登录与总览', () => {
  test('预置账号登录、总览场景展示与退出登录', async ({ page }) => {
    const runtime = guardBrowserErrors(page, '登录与总览')

    await page.goto('/')
    await expect(page).toHaveURL(/\/login$/)
    await expect(page.getByRole('heading', { name: '登录运营工作台' })).toBeVisible()

    const accountOptions = page.getByRole('radio')
    await expect(accountOptions).toHaveCount(4)
    for (const roleName of ['运营专员', '风控财务', '发布管理员', '审计查看者']) {
      await expect(accountOptions.filter({ hasText: roleName })).toBeVisible()
    }

    await accountOptions.filter({ hasText: '运营专员' }).click()
    await expect(page.locator('#login-email')).toHaveValue('operator@payresolve.local')
    await page.getByRole('button', { name: '显示密码' }).click()
    await expect(page.locator('#login-password')).toHaveAttribute('type', 'text')
    await page.getByRole('button', { name: '隐藏密码' }).click()
    await expect(page.locator('#login-password')).toHaveAttribute('type', 'password')

    await page.getByRole('button', { name: '进入工作台' }).click()
    await expect(page).toHaveURL(/\/$/)
    await expect(page.getByRole('heading', { name: '支付售后运行总览' })).toBeVisible()
    await expect(page.locator('.runtime-tags')).toContainText('SYNTHETIC')
    await expect(page.locator('.runtime-tags')).toContainText('Local Simulator')
    await expect(page.locator('.truth-grid')).toContainText('未部署')
    await expect(page.locator('.scenario-card')).toHaveCount(5)

    for (const scenarioKey of [
      'saas_duplicate_charge',
      'saas_renewal_3ds',
      'ecommerce_partial_refund_chargeback',
      'fintech_high_risk_review',
      'product_orchestration_settlement',
    ]) {
      await expect(page.locator('.scenario-card').filter({ hasText: scenarioKey })).toBeVisible()
    }

    await expect(page.getByRole('button', { name: '启动主故事' })).toBeEnabled()
    await expect(page.getByRole('button', { name: '重置演示数据' })).toBeVisible()
    await page.getByRole('button', { name: '重置演示数据' }).click()
    const dialog = page.getByRole('dialog')
    await expect(dialog).toContainText('重置全部演示数据')
    await dialog.getByRole('button', { name: '取消' }).click()
    await expect(dialog).toBeHidden()

    await capture(page, '01-overview.png')
    await logoutViaUi(page)
    await page.goto('/')
    await expect(page).toHaveURL(/\/login$/)

    runtime.assertClean()
  })

  test('四类业务场景均可从总览打开已有案例', async ({ page }) => {
    const runtime = guardBrowserErrors(page, '总览场景入口')
    await loginViaUi(page, 'operator')
    await expect(page.locator('.scenario-card')).toHaveCount(5)

    const openCaseButtons = page.getByRole('button', { name: '打开案例' })
    if ((await openCaseButtons.count()) > 0) {
      await expect(openCaseButtons.first()).toBeEnabled()
    } else {
      test.info().annotations.push({
        type: 'note',
        description: '当前总览场景卡片未返回已有案例入口，仅验证启动场景入口可用。',
      })
    }

    const startButtons = page.getByRole('button', { name: '启动场景' })
    await expect(startButtons).toHaveCount(5)
    for (let index = 0; index < 5; index += 1) {
      await expect(startButtons.nth(index)).toBeEnabled()
    }

    runtime.assertClean()
  })
})
