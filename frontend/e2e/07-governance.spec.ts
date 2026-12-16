import { expect, test } from '@playwright/test'
import { readFileSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import {
  apiJson,
  capture,
  expectToast,
  extractList,
  guardBrowserErrors,
  loginViaUi,
  withApi,
} from './helpers'

const LONG_ACTION_TIMEOUT = 600_000
const AGENT_STATE_PATH = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  '../../backend/data/agent/agent_state.json',
)

function asRecord(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {}
}

function asString(value: unknown, fallback = ''): string {
  return typeof value === 'string' || typeof value === 'number' ? String(value) : fallback
}

function asBoolean(value: unknown, fallback = false): boolean {
  return typeof value === 'boolean' ? value : fallback
}

function records(value: unknown): Record<string, unknown>[] {
  if (!Array.isArray(value)) return []
  return value.map((item) => asRecord(item)).filter((item) => Object.keys(item).length > 0)
}

function readAgentAudit(): Record<string, unknown>[] {
  const state = JSON.parse(readFileSync(AGENT_STATE_PATH, 'utf-8')) as Record<string, unknown>
  return records(state.audit)
}

async function fetchPolicies() {
  const payload = await apiJson<Record<string, unknown>>('operator', '/api/policies')
  return {
    payload,
    items: extractList(payload, ['items', 'policies', 'documents']),
    drafts: records(payload.drafts),
    releases: records(payload.releases),
    activeKb: asRecord(payload.active_kb),
  }
}

async function fetchVersions() {
  const payload = await apiJson<Record<string, unknown>>('operator', '/api/versions')
  return extractList(payload, ['items', 'versions'])
}

async function fetchEvaluations() {
  const payload = await apiJson<Record<string, unknown>>('operator', '/api/evaluations?limit=100')
  return extractList(payload, ['items', 'runs'])
}

async function fetchOptimizations() {
  const payload = await apiJson<Record<string, unknown>>('operator', '/api/prompt-optimizations')
  return {
    payload,
    items: extractList(payload, ['items', 'optimizations']),
    sources: records(payload.sources),
  }
}

test.describe('治理工作台闭环', () => {
  test('政策门禁发布、索引维护与双向回滚', async ({ page }) => {
    test.setTimeout(240_000)
    const runtime = guardBrowserErrors(page, '政策治理闭环')
    const stamp = Date.now()
    const disposableVersion = `v4-e2e-${stamp}`
    const disposableTitle = `E2E 待驳回政策 ${stamp}`

    const initial = await fetchPolicies()
    const versions = await fetchVersions()
    const evaluations = await fetchEvaluations()

    const assertFullGateEvidence = (evaluationId: string, label: string) => {
      const evaluation = evaluations.find(
        (item) => asString(item.id) === evaluationId,
      )
      expect(asString(evaluation?.id), `${label}必须关联真实评测运行`).toBe(evaluationId)
      expect(Number(evaluation?.dataset_size), `${label}必须覆盖 100 条黄金集`).toBe(100)
      expect(asString(evaluation?.status), `${label}评测必须完成`).toBe('completed')
      expect(
        asBoolean(asRecord(evaluation?.summary).gate_passed),
        `${label}必须通过门禁`,
      ).toBe(true)
      return evaluation
    }

    const preparedDraft = initial.drafts.find((draft) => {
      if (asString(draft.review_status) !== 'approved') return false
      const artifact = versions.find(
        (version) => asString(version.id) === asString(draft.artifact_version_id),
      )
      return (
        Boolean(artifact) &&
        asString(artifact?.gate_status) === 'PASSED' &&
        Boolean(asString(artifact?.latest_evaluation_id))
      )
    })

    const evidenceRelease = [...initial.releases]
      .reverse()
      .find((release) => {
        if (!['publish', 'replace', 'rollback'].includes(asString(release.action))) {
          return false
        }
        const evaluationId = asString(release.evaluation_run_id)
        if (!evaluationId) return false
        const evaluation = evaluations.find((item) => asString(item.id) === evaluationId)
        return (
          Number(evaluation?.dataset_size) === 100 &&
          asString(evaluation?.status) === 'completed' &&
          asBoolean(asRecord(evaluation?.summary).gate_passed)
        )
      })

    if (!preparedDraft && !evidenceRelease) {
      throw new Error(
        '缺少具备持久化 100 条门禁证据的政策草稿或已发布版本；本用例复用现有真实治理证据，不重复触发全量回归。',
      )
    }

    await loginViaUi(page, 'operator')
    await page.goto('/evaluations')
    await expect(page.getByRole('heading', { name: '评测与优化' })).toBeVisible()
    await expect(page.locator('.governance-workbench')).toBeVisible()

    let publishedDocId = ''
    let publishedVersion = ''
    let publishedEvaluationId = ''

    if (preparedDraft) {
      const preparedDocument = asRecord(preparedDraft.document)
      publishedDocId = asString(preparedDocument.doc_id)
      publishedVersion = asString(preparedDocument.version)
      const preparedArtifactId = asString(preparedDraft.artifact_version_id)
      const preparedArtifact = versions.find(
        (version) => asString(version.id) === preparedArtifactId,
      )
      publishedEvaluationId = asString(preparedArtifact?.latest_evaluation_id)
      assertFullGateEvidence(publishedEvaluationId, '候选政策门禁')

      const preparedCard = page
        .locator('.governance-draft-card')
        .filter({ hasText: `${publishedDocId}@${publishedVersion}` })
        .first()
      await expect(preparedCard).toBeVisible()
      await expect(preparedCard).toContainText('已批准')
      await expect(preparedCard).toContainText(preparedArtifactId)
      await expect(preparedCard).toContainText(publishedEvaluationId)
      await expect(preparedCard).toContainText('完整 100 条评测门禁通过，可发布')
      await capture(page, '07-governance-policy-ready.png')
    } else if (evidenceRelease) {
      publishedDocId = asString(evidenceRelease.doc_id)
      publishedVersion = asString(evidenceRelease.version)
      publishedEvaluationId = asString(evidenceRelease.evaluation_run_id)
      assertFullGateEvidence(publishedEvaluationId, '已发布政策门禁')
      await expect(
        page
          .locator('.policy-table tbody tr')
          .filter({ hasText: publishedDocId })
          .filter({ hasText: publishedVersion })
          .first(),
      ).toBeVisible()
      await capture(page, '07-governance-policy-ready.png')
    }

    await page.getByLabel('复制源政策').selectOption('POL-REF-001@v3')
    await page.locator('#governance-policy-version').fill(disposableVersion)
    await page.locator('#governance-policy-title').fill(disposableTitle)
    await page.locator('#governance-policy-note').fill(`E2E 创建并驳回 ${stamp}`)
    await page.getByRole('button', { name: '创建政策草稿' }).click()
    await expectToast(page, '政策草稿已创建')

    const createdState = await fetchPolicies()
    const disposableDraft = createdState.drafts.find(
      (draft) => asString(asRecord(draft.document).version) === disposableVersion,
    )
    if (!disposableDraft) {
      throw new Error(`未找到刚创建的待驳回政策草稿 ${disposableVersion}`)
    }
    const disposableCard = page
      .locator('.governance-draft-card')
      .filter({ hasText: disposableVersion })
      .first()
    await expect(disposableCard).toBeVisible()
    await expect(disposableCard).toContainText('待审核')
    await disposableCard.getByRole('button', { name: '驳回政策草稿' }).click()
    await expectToast(page, '政策草稿已驳回')
    await expect(disposableCard).toContainText('已驳回')

    let publishRelease: Record<string, unknown> | undefined
    if (preparedDraft) {
      const preparedCard = page
        .locator('.governance-draft-card')
        .filter({ hasText: `${publishedDocId}@${publishedVersion}` })
        .first()
      await preparedCard.getByRole('button', { name: '发布政策草稿' }).click()
      await expectToast(page, '政策版本已发布', LONG_ACTION_TIMEOUT)
      await expect
        .poll(
          async () => {
            const state = await fetchPolicies()
            const published = state.items.find(
              (item) =>
                asString(item.doc_id) === publishedDocId &&
                asString(item.version) === publishedVersion,
            )
            return asString(published?.status)
          },
          { timeout: 60_000, intervals: [1_000, 2_000, 5_000] },
        )
        .toBe('published')

      const afterPublish = await fetchPolicies()
      publishRelease = [...afterPublish.releases]
        .reverse()
        .find(
          (release) =>
            asString(release.doc_id) === publishedDocId &&
            asString(release.version) === publishedVersion &&
            ['publish', 'replace'].includes(asString(release.action)),
        )
      expect(publishRelease, '发布记录必须写明文档、版本与索引').toBeTruthy()
      expect(asString(publishRelease?.evaluation_run_id)).toBe(publishedEvaluationId)
      expect(
        asBoolean(asRecord(asRecord(publishRelease?.retrieval_regression).passed)),
        '发布检索与引用回归必须通过',
      ).toBe(true)
    } else {
      publishRelease = evidenceRelease
      const currentState = await fetchPolicies()
      const publishedItem = currentState.items.find(
        (item) =>
          asString(item.doc_id) === publishedDocId &&
          asString(item.version) === publishedVersion,
      )
      expect(asString(publishedItem?.status)).toBe('published')
    }

    const publishAction = asString(publishRelease?.action)
    const publishAuditAction = publishAction === 'rollback' ? 'policy.rollback' : 'policy.publish'
    const publishAudit = readAgentAudit().find(
      (entry) =>
        asString(entry.action) === publishAuditAction &&
        asString(asRecord(entry.detail).release_id) === asString(publishRelease?.id),
    )
    expect(publishAudit, '服务端审计必须记录政策发布').toBeTruthy()
    expect(asString(asRecord(publishAudit?.detail).evaluation_run_id)).toBe(
      publishedEvaluationId,
    )
    await expect(
      page.locator('.policy-table tbody tr').filter({ hasText: publishedDocId }).first(),
    ).toBeVisible()

    const beforeReindex = await fetchPolicies()
    const beforeReindexVersion = asString(
      beforeReindex.payload.index_version ?? beforeReindex.activeKb.index_version,
    )
    await page.getByRole('button', { name: '重建政策索引' }).click()
    await expectToast(page, '政策索引已重建', LONG_ACTION_TIMEOUT)
    const afterReindex = await fetchPolicies()
    const afterReindexVersion = asString(
      afterReindex.payload.index_version ?? afterReindex.activeKb.index_version,
    )
    expect(afterReindexVersion, '重建索引后索引版本应更新').not.toBe(beforeReindexVersion)
    expect(afterReindexVersion).not.toBe('')
    const reindexRelease = [...afterReindex.releases]
      .reverse()
      .find(
        (release) =>
          asString(release.action) === 'reindex' &&
          asString(release.index_version) === afterReindexVersion,
      )
    expect(reindexRelease, '应写入索引重建历史').toBeTruthy()
    expect(
      readAgentAudit().some(
        (entry) =>
          asString(entry.action) === 'policy.reindex' &&
          asString(asRecord(entry.detail).index_version) === afterReindexVersion,
      ),
      '服务端审计必须记录索引重建',
    ).toBe(true)
    await expect(
      page
        .locator('.governance-release-row')
        .filter({ hasText: '重建索引' })
        .filter({ hasText: afterReindexVersion })
        .first(),
    ).toBeVisible()
    await capture(page, '07-governance-policy-published-reindexed.png')

    const beforeRollback = await fetchPolicies()
    const currentV3 = beforeRollback.items.find(
      (item) => asString(item.doc_id) === 'POL-REF-001' && asString(item.version) === 'v3',
    )
    expect(asString(currentV3?.status), '双向回滚开始前 POL-REF-001@v3 应为当前版本').toBe(
      'published',
    )

    await page.getByLabel('回滚政策文档').selectOption('POL-REF-001')
    await page.getByLabel('目标版本').selectOption('v2')
    await page.locator('#governance-policy-note').fill(`E2E 回滚 v3→v2 ${stamp}`)
    await page.getByRole('button', { name: '回滚政策版本' }).click()
    await expectToast(page, '政策版本已回滚', LONG_ACTION_TIMEOUT)
    await expect
      .poll(
        async () => {
          const state = await fetchPolicies()
          const v2 = state.items.find(
            (item) => asString(item.doc_id) === 'POL-REF-001' && asString(item.version) === 'v2',
          )
          const v3 = state.items.find(
            (item) => asString(item.doc_id) === 'POL-REF-001' && asString(item.version) === 'v3',
          )
          return `${asString(v2?.status)}/${asString(v3?.status)}`
        },
        { timeout: 60_000, intervals: [1_000, 2_000, 5_000] },
      )
      .toBe('published/archived')

    const afterFirstRollback = await fetchPolicies()
    const firstRollbackRelease = [...afterFirstRollback.releases]
      .reverse()
      .find(
        (release) =>
          asString(release.action) === 'rollback' &&
          asString(release.doc_id) === 'POL-REF-001' &&
          asString(release.version) === 'v2' &&
          asString(release.previous_version) === 'v3',
      )
    expect(firstRollbackRelease, '应写入 v3→v2 回滚记录').toBeTruthy()
    expect(
      asBoolean(asRecord(firstRollbackRelease?.retrieval_regression).passed),
      'v3→v2 回滚必须重新通过检索与引用回归',
    ).toBe(true)
    const firstRollbackEvaluationId = asString(firstRollbackRelease?.evaluation_run_id)
    assertFullGateEvidence(firstRollbackEvaluationId, 'v3→v2 回滚目标')
    expect(
      readAgentAudit().some(
        (entry) =>
          asString(entry.action) === 'policy.rollback' &&
          asString(asRecord(entry.detail).release_id) === asString(firstRollbackRelease?.id) &&
          asString(asRecord(entry.detail).to_version) === 'v2',
      ),
      '服务端审计必须记录 v3→v2 回滚',
    ).toBe(true)
    await expect(
      page
        .locator('.policy-table tbody tr')
        .filter({ hasText: 'POL-REF-001' })
        .filter({ hasText: 'v2' })
        .first(),
    ).toBeVisible()
    await expect(
      page
        .locator('.governance-release-row')
        .filter({ hasText: '回滚' })
        .filter({ hasText: 'v2' })
        .first(),
    ).toBeVisible()
    await capture(page, '07-governance-policy-rollback-v2.png')

    await page.getByLabel('回滚政策文档').selectOption('POL-REF-001')
    await page.getByLabel('目标版本').selectOption('v3')
    await page.locator('#governance-policy-note').fill(`E2E 回滚 v2→v3 ${stamp}`)
    await page.getByRole('button', { name: '回滚政策版本' }).click()
    await expectToast(page, '政策版本已回滚', LONG_ACTION_TIMEOUT)
    await expect
      .poll(
        async () => {
          const state = await fetchPolicies()
          const v2 = state.items.find(
            (item) => asString(item.doc_id) === 'POL-REF-001' && asString(item.version) === 'v2',
          )
          const v3 = state.items.find(
            (item) => asString(item.doc_id) === 'POL-REF-001' && asString(item.version) === 'v3',
          )
          return `${asString(v3?.status)}/${asString(v2?.status)}`
        },
        { timeout: 60_000, intervals: [1_000, 2_000, 5_000] },
      )
      .toBe('published/archived')

    const finalState = await fetchPolicies()
    const secondRollbackRelease = [...finalState.releases]
      .reverse()
      .find(
        (release) =>
          asString(release.action) === 'rollback' &&
          asString(release.doc_id) === 'POL-REF-001' &&
          asString(release.version) === 'v3' &&
          asString(release.previous_version) === 'v2',
      )
    expect(secondRollbackRelease, '应写入 v2→v3 回滚记录').toBeTruthy()
    expect(
      asBoolean(asRecord(secondRollbackRelease?.retrieval_regression).passed),
      'v2→v3 回滚必须重新通过检索与引用回归',
    ).toBe(true)
    const secondRollbackEvaluationId = asString(secondRollbackRelease?.evaluation_run_id)
    assertFullGateEvidence(secondRollbackEvaluationId, 'v2→v3 回滚目标')
    expect(
      readAgentAudit().some(
        (entry) =>
          asString(entry.action) === 'policy.rollback' &&
          asString(asRecord(entry.detail).release_id) ===
            asString(secondRollbackRelease?.id) &&
          asString(asRecord(entry.detail).to_version) === 'v3',
      ),
      '服务端审计必须记录 v2→v3 回滚',
    ).toBe(true)

    const finalV3 = finalState.items.find(
      (item) => asString(item.doc_id) === 'POL-REF-001' && asString(item.version) === 'v3',
    )
    const finalV2 = finalState.items.find(
      (item) => asString(item.doc_id) === 'POL-REF-001' && asString(item.version) === 'v2',
    )
    expect(asString(finalV3?.status), '双向回滚后当前版本应恢复为 v3').toBe('published')
    expect(asString(finalV2?.status), '双向回滚后 v2 应重新归档').toBe('archived')
    await expect(
      page
        .locator('.policy-table tbody tr')
        .filter({ hasText: 'POL-REF-001' })
        .filter({ hasText: 'v3' })
        .first(),
    ).toBeVisible()
    await expect(
      page
        .locator('.governance-release-row')
        .filter({ hasText: '回滚' })
        .filter({ hasText: 'v3' })
        .first(),
    ).toBeVisible()
    await expect(page.locator('.version-registry-table')).toBeVisible()
    await expect(page.getByRole('heading', { name: '版本实验组（只读）' })).toBeVisible()
    await capture(page, '07-governance-policy-rollback-restored.png')
    runtime.assertClean()
  })

  test('Prompt 小样本对比、审批与发布门禁边界', async ({ page }) => {
    test.setTimeout(600_000)
    const runtime = guardBrowserErrors(page, 'Prompt 优化闭环')
    const stamp = Date.now()
    const optimizationTitle = `E2E Prompt 优化 ${stamp}`
    const optimizationSummary = `针对历史失败样本强化引用与安全降级约束（E2E ${stamp}）`
    const optimizationNote = `E2E Prompt 审批通过 ${stamp}`

    const before = await fetchOptimizations()
    const failedSource = before.sources.find(
      (source) =>
        asBoolean(source.has_failures) &&
        asString(source.status) === 'completed' &&
        asString(source.model_mode) === 'script' &&
        Number(source.failed_cases ?? 0) > 0,
    )
    if (!failedSource) {
      throw new Error('缺少含真实失败样本的已完成脚本评测来源')
    }
    const sourceId = asString(failedSource.id)

    await loginViaUi(page, 'operator')
    await page.goto('/evaluations')
    await expect(page.getByRole('heading', { name: '评测与优化' })).toBeVisible()
    await expect(page.locator('.governance-workbench')).toBeVisible()

    await page.getByLabel('失败样本来源评测').selectOption(sourceId)
    await page.locator('#governance-opt-title').fill(optimizationTitle)
    await page.locator('#governance-opt-summary').fill(optimizationSummary)
    await page.locator('#governance-opt-note').fill(optimizationNote)
    await expect(page.getByLabel('对比范围')).toHaveValue('quick')
    await page.getByRole('button', { name: '创建 Prompt 优化' }).click()
    await expectToast(page, 'Prompt 优化候选已生成')

    const afterCreate = await fetchOptimizations()
    const created = afterCreate.items.find(
      (item) => asString(item.title) === optimizationTitle,
    )
    if (!created) throw new Error(`未找到刚创建的 Prompt 优化 ${optimizationTitle}`)
    const optimizationId = asString(created.id)
    const baselinePromptVersion = asString(created.baseline_prompt_version)
    const candidatePromptVersion = asString(created.candidate_prompt_version)
    const failedSamples = records(created.failed_samples)
    expect(failedSamples.length, '小样本对比应使用真实失败样本').toBeGreaterThan(0)
    expect(failedSamples.length).toBeLessThanOrEqual(2)

    const card = page
      .locator('.governance-optimization-card')
      .filter({ hasText: optimizationTitle })
      .first()
    await expect(card).toBeVisible()
    await expect(card).toContainText(optimizationId)
    await expect(card).toContainText(optimizationSummary)
    await expect(card).toContainText(`${failedSamples.length} 条`)

    await card.getByRole('button', { name: '运行 Prompt 回归对比' }).click()
    await expectToast(page, 'Prompt 回归对比已完成', LONG_ACTION_TIMEOUT)
    await expect(card).toContainText('已完成对比')
    await expect(card.locator('.governance-comparison-box')).toContainText(
      '小样本对比完成（非发布门禁）',
    )
    await expect(card.locator('.governance-comparison-box')).toContainText('发布仍需完整 100 条回归')
    await capture(page, '07-governance-prompt-small-compare.png')

    const afterComparePayload = await apiJson<Record<string, unknown>>(
      'operator',
      `/api/prompt-optimizations/${encodeURIComponent(optimizationId)}`,
    )
    const afterCompare = asRecord(
      afterComparePayload.item ?? afterComparePayload.optimization ?? afterComparePayload,
    )
    expect(asString(afterCompare.status)).toBe('compared')
    const comparison = asRecord(afterCompare.comparison)
    const comparisonEvaluation = asRecord(comparison.evaluation)
    expect(Number(comparisonEvaluation.dataset_size_a)).toBe(failedSamples.length)
    expect(Number(comparisonEvaluation.dataset_size_b)).toBe(failedSamples.length)
    expect(asBoolean(comparison.gate_passed), '小样本对比不得标记为全量发布门禁通过').toBe(false)
    expect(asString(afterCompare.regression_evaluation_run_id)).toBe('')
    expect(Object.keys(asRecord(afterCompare.publication)).length).toBe(0)

    await card.getByRole('button', { name: '批准 Prompt 优化' }).click()
    await expectToast(page, 'Prompt 优化已批准')
    await expect(card).toContainText('已批准')
    await expect(card.getByRole('button', { name: '发布 Prompt 优化' })).toBeEnabled()
    await expect(page.locator('.optimization-report-panel')).toHaveCount(0)

    const approvedPayload = await apiJson<Record<string, unknown>>(
      'operator',
      `/api/prompt-optimizations/${encodeURIComponent(optimizationId)}`,
    )
    const approved = asRecord(
      approvedPayload.item ?? approvedPayload.optimization ?? approvedPayload,
    )
    expect(asString(approved.status)).toBe('approved')
    expect(asString(asRecord(approved.approval).decision)).toBe('approved')
    expect(asString(approved.regression_evaluation_run_id)).toBe('')
    expect(Object.keys(asRecord(approved.report)).length).toBe(0)

    const blockedPublish = await withApi('operator', async (context) => {
      const response = await context.post(
        `/api/prompt-optimizations/${encodeURIComponent(optimizationId)}/publish`,
        {
        data: {
          run_regression: false,
          mode: 'script',
          note: 'E2E 验证小样本不可绕过完整回归门禁',
        },
        },
      )
      return { status: response.status(), body: await response.text() }
    })
    expect(blockedPublish.status, '小样本对比不得绕过 100 条发布门禁').toBe(403)
    expect(blockedPublish.body).toContain('Regression gate failed')

    const promptsPayload = await apiJson<Record<string, unknown>>('operator', '/api/prompts')
    const prompts = extractList(promptsPayload, ['items', 'prompts'])
    const activePlanner = prompts.find(
      (prompt) => asString(prompt.name) === 'planner' && asBoolean(prompt.is_active),
    )
    expect(
      asString(activePlanner?.version),
      '未完成全量发布时当前默认 Prompt 不应变化',
    ).toBe(baselinePromptVersion)
    await expect(page.locator('.version-registry-table')).toContainText(candidatePromptVersion)
    await capture(page, '07-governance-prompt-approved-boundary.png')
    runtime.assertClean()
  })
})
