import { expect, test } from '@playwright/test'
import {
  apiJson,
  capture,
  expectToast,
  extractList,
  guardBrowserErrors,
  loginViaUi,
} from './helpers'

function asRecord(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {}
}

function asString(value: unknown, fallback = ''): string {
  return typeof value === 'string' || typeof value === 'number' ? String(value) : fallback
}

test.describe('发布与运维', () => {
  test('Feature Flag、金丝雀发布、回滚与 Webhook 队列', async ({ page }) => {
    const runtime = guardBrowserErrors(page, '发布与运维')
    const initialReleasePayload = await apiJson<Record<string, unknown>>('release', '/api/releases')
    const initialReleases = extractList(initialReleasePayload, ['items', 'releases', 'history', 'data'])
    let initialActive = initialReleases.find(
      (release) => asString(release.status).toLowerCase() === 'active',
    )
    let initialActiveVersion = asString(initialActive?.version, '')
    if (!initialActive || !initialActiveVersion) {
      const baselineVersion = `v1.1.0-baseline-${Date.now()}`
      const createdPayload = await apiJson<Record<string, unknown>>('release', '/api/releases/canary', {
        method: 'POST',
        data: { version: baselineVersion, traffic_percent: 10 },
      })
      const created = asRecord(createdPayload.release ?? createdPayload.item)
      const createdId = asString(created.id)
      if (!createdId) throw new Error('无法创建用于回滚验证的本地基线金丝雀版本')
      await apiJson('release', `/api/releases/${encodeURIComponent(createdId)}/promote`, {
        method: 'POST',
        data: {},
      })
      initialActive = { ...created, id: createdId, version: baselineVersion, status: 'active' }
      initialActiveVersion = baselineVersion
    }

    const flagPayload = await apiJson<Record<string, unknown>>('release', '/api/feature-flags')
    const flags = extractList(flagPayload, ['items', 'feature_flags', 'flags'])
    const flag = flags.find((item) => asString(item.key) === 'canary_release_gate') ?? flags[0]
    if (!flag) throw new Error('Feature Flag 列表为空，无法验证发布配置变更')

    const flagKey = asString(flag.key)
    const initialEnabled = Boolean(flag.enabled)
    const initialRollout = Number(flag.rollout_percent ?? 100)
    const alternateRollout = initialRollout === 87 ? 86 : 87
    const uniqueVersion = `v1.1.0-e2e-${Date.now()}`
    let flagsRestored = false

    try {
      await loginViaUi(page, 'release')
      await page.goto('/release')
      await expect(page.getByRole('heading', { name: '发布与运维' })).toBeVisible()
      await expect(page.locator('.release-boundary-banner')).toContainText(
        '本地预演，无公网地址，未在真实云验证',
      )
      await expect(page.locator('.release-version-hero')).toContainText(initialActiveVersion)
      expect(initialActiveVersion, '回滚验证必须具备明确的当前生效基线版本').not.toBe('')
      expect(initialActiveVersion).not.toBe('--')

      const flagRow = page.locator('.flag-row').filter({ hasText: flagKey }).first()
      await expect(flagRow).toBeVisible()
      const rolloutInput = flagRow.getByRole('spinbutton', {
        name: `${flagKey} 放量比例`,
      })
      await rolloutInput.fill(String(alternateRollout))
      await flagRow.getByRole('button', { name: '保存放量' }).click()
      await expectToast(page, 'Feature Flag 放量已更新')
      await expect(rolloutInput).toHaveValue(String(alternateRollout))

      const flagSwitch = flagRow.getByRole('switch')
      const initialChecked = (await flagSwitch.getAttribute('aria-checked')) === 'true'
      await flagSwitch.click()
      await expectToast(page, initialChecked ? 'Feature Flag 已关闭' : 'Feature Flag 已开启')
      await expect(flagSwitch).toHaveAttribute('aria-checked', String(!initialChecked))
      await capture(page, '02-release-feature-flags.png')

      await apiJson('release', `/api/feature-flags/${encodeURIComponent(flagKey)}`, {
        method: 'PATCH',
        data: {
          enabled: initialEnabled,
          rollout_percent: initialRollout,
        },
      })
      flagsRestored = true
      await page.reload()
      await expect(page.getByRole('heading', { name: '发布与运维' })).toBeVisible()

      await page.locator('#canary-version').fill(uniqueVersion)
      await page.locator('#canary-traffic').fill('15')
      await page.getByRole('button', { name: '启动本地金丝雀' }).click()
      const canaryDialog = page.getByRole('dialog')
      await expect(canaryDialog).toContainText('确认启动本地金丝雀发布')
      await expect(canaryDialog).toContainText('15%')
      await capture(page, '02-release-canary-confirm.png')
      await canaryDialog.getByRole('button', { name: '确认启动金丝雀' }).click()
      await expectToast(page, '本地金丝雀已启动')

      const releaseRow = page.locator('.release-table tbody tr').filter({ hasText: uniqueVersion }).first()
      await expect(releaseRow).toBeVisible()
      await expect(releaseRow).toContainText('金丝雀中')
      await expect(page.locator('.release-progress-block')).toContainText(uniqueVersion)
      await capture(page, '02-release-canary-active.png')

      await releaseRow.getByRole('button', { name: '回滚' }).click()
      const rollbackDialog = page.getByRole('dialog')
      await expect(rollbackDialog).toContainText('确认执行本地回滚')
      await page.locator('#rollback-reason').fill('E2E 验收：验证本地金丝雀可安全回退')
      await capture(page, '02-release-rollback-confirm.png')
      await rollbackDialog.getByRole('button', { name: '确认回滚' }).click()
      await expectToast(page, '本地回滚已完成')
      await expect(releaseRow).toContainText('已回滚')
      await expect(page.locator('.rollback-record')).toContainText('LAST ROLLBACK')
      await expect(page.locator('.rollback-record')).toContainText('已回滚')
      await expect(page.locator('.rollback-record')).toContainText(
        'E2E 验收：验证本地金丝雀可安全回退',
      )
      await expect(page.locator('.rollback-record')).not.toContainText('未返回回滚原因')
      await capture(page, '02-release-rolled-back.png')

      const finalReleasePayload = await apiJson<Record<string, unknown>>('release', '/api/releases')
      const finalReleases = extractList(finalReleasePayload, ['items', 'releases', 'history', 'data'])
      const finalActive = finalReleases.find(
        (release) => asString(release.status).toLowerCase() === 'active',
      )
      expect(finalActive?.version, '回滚后当前生效版本应保持不变').toBe(initialActiveVersion)

      await page.getByRole('button', { name: '处理待处理 Webhook' }).click()
      await expectToast(page, 'Webhook 队列处理完成')
    } finally {
      if (!flagsRestored) {
        await apiJson('release', `/api/feature-flags/${encodeURIComponent(flagKey)}`, {
          method: 'PATCH',
          data: {
            enabled: initialEnabled,
            rollout_percent: initialRollout,
          },
        }).catch(() => undefined)
      }
      const cleanupPayload = await apiJson<Record<string, unknown>>('release', '/api/releases').catch(
        () => ({}),
      )
      const cleanupReleases = extractList(cleanupPayload, ['items', 'releases', 'history', 'data'])
      const stillCanary = cleanupReleases.find(
        (release) =>
          asString(release.version) === uniqueVersion &&
          /canary|rolling|progressive/i.test(asString(release.status)),
      )
      if (stillCanary) {
        await apiJson(
          'release',
          `/api/releases/${encodeURIComponent(asString(stillCanary.id))}/rollback`,
          {
            method: 'POST',
            data: { reason: 'E2E 用例清理未完成的本地金丝雀' },
          },
        ).catch(() => undefined)
      }
    }

    runtime.assertClean()
  })
})
