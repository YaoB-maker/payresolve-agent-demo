import {
  AlertTriangle,
  BookOpenCheck,
  CheckCircle2,
  FileCode2,
  GitCompareArrows,
  History,
  Layers3,
  LockKeyhole,
  Play,
  RefreshCw,
  Rocket,
  ShieldCheck,
  Sparkles,
  Undo2,
  XCircle,
} from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import { api, errorMessage } from '../../api'
import { useLoad } from '../../hooks'
import {
  asBoolean,
  asRecord,
  asString,
  firstDefined,
  isRecord,
  type UnknownRecord,
} from '../../types'
import { formatDateTime, formatPercent } from '../../format'
import {
  Button,
  Disclosure,
  EmptyState,
  ErrorBlock,
  InlineNotice,
  KeyValue,
  LoadingBlock,
  Panel,
  PanelHeader,
  SelectField,
  StatusBadge,
  useToast,
} from '../ui'

const LONG_ACTION_TIMEOUT_MS = 3_600_000

function records(value: unknown): UnknownRecord[] {
  if (!Array.isArray(value)) return []
  return value.map((item) => asRecord(item)).filter((item) => Object.keys(item).length > 0)
}

function policyDocId(item: UnknownRecord): string {
  return asString(firstDefined(item.doc_id, item.document_id, item.policy_id, item.id))
}

function policyVersion(item: UnknownRecord): string {
  return asString(firstDefined(item.version, item.policy_version, item.doc_version))
}

function policyStatus(item: UnknownRecord): string {
  return asString(firstDefined(item.status, item.state), 'published')
}

function policyTitle(item: UnknownRecord): string {
  return asString(firstDefined(item.title, item.name, item.document_title), policyDocId(item) || '政策文档')
}

function policyKey(item: UnknownRecord): string {
  return `${policyDocId(item)}@${policyVersion(item)}`
}

function optimizationStatus(status: string): { label: string; tone: 'neutral' | 'info' | 'success' | 'warning' | 'danger' | 'violet' } {
  switch (status.toLowerCase()) {
    case 'candidate_ready':
      return { label: '候选已生成', tone: 'info' }
    case 'compared':
      return { label: '已完成对比', tone: 'violet' }
    case 'approved':
      return { label: '已审批', tone: 'success' }
    case 'rejected':
      return { label: '已驳回', tone: 'danger' }
    case 'published':
      return { label: '已发布', tone: 'success' }
    default:
      return { label: status || '未知状态', tone: 'neutral' }
  }
}

function versionStatus(status: string): { label: string; tone: 'neutral' | 'info' | 'success' | 'warning' | 'danger' | 'violet' } {
  switch (status.toLowerCase()) {
    case 'active':
      return { label: '生效中', tone: 'success' }
    case 'draft':
      return { label: '草稿', tone: 'neutral' }
    case 'archived':
      return { label: '已归档', tone: 'neutral' }
    case 'candidate':
      return { label: '候选版本', tone: 'info' }
    case 'published':
      return { label: '已发布', tone: 'success' }
    case 'superseded':
      return { label: '已替代', tone: 'neutral' }
    default:
      return { label: status || '未知', tone: 'neutral' }
  }
}

export function GovernanceWorkbench({
  canWrite,
  policiesPayload,
  promptsPayload,
  onRefresh,
}: {
  canWrite: boolean
  policiesPayload: unknown
  promptsPayload: unknown
  onRefresh: () => Promise<void>
}) {
  const { pushToast } = useToast()
  const [busy, setBusy] = useState('')
  const [actionError, setActionError] = useState('')
  const [policyNote, setPolicyNote] = useState('治理工作台验收记录')
  const [policySource, setPolicySource] = useState('')
  const [policyNewVersion, setPolicyNewVersion] = useState(
    () => `v4-ui-${Date.now().toString(36).slice(-6)}`,
  )
  const [policyNewTitle, setPolicyNewTitle] = useState('')
  const [rollbackDocId, setRollbackDocId] = useState('')
  const [rollbackVersion, setRollbackVersion] = useState('')
  const [candidateRuns, setCandidateRuns] = useState<Record<string, UnknownRecord>>({})
  const [candidateRunErrors, setCandidateRunErrors] = useState<Record<string, string>>({})
  const [optimizationTitle, setOptimizationTitle] = useState('')
  const [optimizationSummary, setOptimizationSummary] = useState('')
  const [optimizationSource, setOptimizationSource] = useState('')
  const [optimizationNote, setOptimizationNote] = useState('治理工作台审批通过')
  const [compareScope, setCompareScope] = useState<'quick' | 'full'>('quick')
  const [selectedOptimizationId, setSelectedOptimizationId] = useState('')
  const [reportById, setReportById] = useState<Record<string, UnknownRecord>>({})
  const [openReportId, setOpenReportId] = useState('')

  const optimizationsQuery = useLoad<unknown>(
    () => api.get('/api/prompt-optimizations'),
    [],
    { pollMs: 60000 },
  )
  const versionsQuery = useLoad<unknown>(() => api.get('/api/versions'), [], { pollMs: 60000 })
  const experimentsQuery = useLoad<unknown>(() => api.get('/api/version-experiments'), [], {
    pollMs: 60000,
  })

  const policyRoot = useMemo(() => asRecord(policiesPayload), [policiesPayload])
  const policyItems = useMemo(
    () => records(firstDefined(policyRoot.items, policyRoot.policies, policyRoot.documents)),
    [policyRoot],
  )
  const policyDrafts = useMemo(() => records(policyRoot.drafts), [policyRoot])
  const policyReleases = useMemo(
    () => records(policyRoot.releases).slice(-5).reverse(),
    [policyRoot],
  )
  const activeKb = useMemo(() => asRecord(policyRoot.active_kb), [policyRoot])
  const publishedPolicies = useMemo(
    () => policyItems.filter((item) => policyStatus(item) === 'published' && policyDocId(item) && policyVersion(item)),
    [policyItems],
  )

  const rollbackGroups = useMemo(() => {
    const byDoc = new Map<string, { current: string; candidates: string[] }>()
    const preferredByDoc = new Map<string, string>()
    for (const release of records(policyRoot.releases)) {
      const docId = asString(release.doc_id)
      const previous = asString(release.previous_version)
      if (docId && previous) preferredByDoc.set(docId, previous)
    }
    for (const item of policyItems) {
      const docId = policyDocId(item)
      const version = policyVersion(item)
      const status = policyStatus(item)
      if (!docId || !version) continue
      const entry = byDoc.get(docId) ?? { current: '', candidates: [] }
      if (status === 'published') entry.current = version
      if (status === 'published' || status === 'archived') {
        if (!entry.candidates.includes(version)) entry.candidates.push(version)
      }
      byDoc.set(docId, entry)
    }
    return Array.from(byDoc.entries())
      .map(([docId, entry]) => {
        const rest = entry.candidates.filter((version) => version !== entry.current)
        const preferred = preferredByDoc.get(docId)
        const candidates =
          preferred && rest.includes(preferred)
            ? [preferred, ...rest.filter((version) => version !== preferred)]
            : rest
        return { docId, current: entry.current, candidates }
      })
      .filter((entry) => entry.candidates.length > 0)
  }, [policyItems, policyRoot.releases])

  useEffect(() => {
    if (!publishedPolicies.length) return
    if (!publishedPolicies.some((item) => policyKey(item) === policySource)) {
      setPolicySource(policyKey(publishedPolicies[0]))
    }
  }, [policySource, publishedPolicies])

  useEffect(() => {
    if (!rollbackGroups.length) {
      setRollbackDocId('')
      setRollbackVersion('')
      return
    }
    const group = rollbackGroups.find((item) => item.docId === rollbackDocId) ?? rollbackGroups[0]
    if (!rollbackDocId || group.docId !== rollbackDocId) setRollbackDocId(group.docId)
    if (!group.candidates.includes(rollbackVersion)) setRollbackVersion(group.candidates[0])
  }, [rollbackDocId, rollbackGroups, rollbackVersion])

  const optimizationRoot = useMemo(() => asRecord(optimizationsQuery.data), [optimizationsQuery.data])
  const optimizations = useMemo(
    () => records(firstDefined(optimizationRoot.items, optimizationRoot.optimizations)),
    [optimizationRoot],
  )
  const optimizationSources = useMemo(() => records(optimizationRoot.sources), [optimizationRoot])
  const failedSources = useMemo(
    () => optimizationSources.filter((source) => asBoolean(source.has_failures, false)),
    [optimizationSources],
  )
  const selectableSources = failedSources.length ? failedSources : optimizationSources

  useEffect(() => {
    if (!selectableSources.length) return
    if (!selectableSources.some((source) => asString(source.id) === optimizationSource)) {
      setOptimizationSource(asString(selectableSources[0].id))
    }
  }, [optimizationSource, selectableSources])

  useEffect(() => {
    if (!optimizations.length) return
    if (!optimizations.some((item) => asString(item.id) === selectedOptimizationId)) {
      setSelectedOptimizationId(asString(optimizations[0].id))
    }
  }, [optimizations, selectedOptimizationId])

  const rolloutGroup = rollbackGroups.find((item) => item.docId === rollbackDocId) ?? rollbackGroups[0]
  const report = openReportId ? asRecord(reportById[openReportId]) : {}

  const refreshGovernance = async () => {
    await Promise.all([
      onRefresh(),
      optimizationsQuery.reload(true),
      versionsQuery.reload(true),
      experimentsQuery.reload(true),
    ])
  }

  const ensureWritable = (): boolean => {
    if (canWrite) return true
    setActionError('审计查看者只能查看治理记录，不能创建、审核、发布、回滚或重建索引。')
    return false
  }

  const createPolicyDraft = async () => {
    if (!ensureWritable()) return
    if (!policySource || !policyNewVersion.trim()) {
      setActionError('请选择源政策并填写新版本号。')
      return
    }
    setBusy('policy-create')
    setActionError('')
    try {
      const payload: Record<string, unknown> = {
        copy_from: policySource,
        version: policyNewVersion.trim(),
        change_reason: policyNote.trim() || '通过治理工作台创建政策草稿',
      }
      if (policyNewTitle.trim()) payload.title = policyNewTitle.trim()
      await api.post('/api/policies/drafts', payload)
      await onRefresh()
      pushToast({
        title: '政策草稿已创建',
        message: `已基于 ${policySource} 创建 ${policyNewVersion.trim()}，当前等待审核。`,
        tone: 'success',
      })
      setPolicyNewVersion(`v4-ui-${Date.now().toString(36).slice(-6)}`)
      setPolicyNewTitle('')
    } catch (error) {
      const message = errorMessage(error)
      setActionError(message)
      pushToast({ title: '政策草稿创建失败', message, tone: 'danger' })
    } finally {
      setBusy('')
    }
  }

  const reviewDraft = async (draft: UnknownRecord, decision: 'approved' | 'rejected') => {
    if (!ensureWritable()) return
    const id = asString(draft.id)
    if (!id) return
    setBusy(`policy-review:${id}`)
    setActionError('')
    try {
      await api.post(`/api/policies/drafts/${encodeURIComponent(id)}/review`, {
        decision,
        note: policyNote.trim() || (decision === 'approved' ? '审核通过' : '审核驳回'),
      })
      await onRefresh()
      pushToast({
        title: decision === 'approved' ? '政策草稿已批准' : '政策草稿已驳回',
        message: `${id} 审核状态已写入，审计记录已追加。`,
        tone: decision === 'approved' ? 'success' : 'warning',
      })
    } catch (error) {
      const message = errorMessage(error)
      setActionError(message)
      pushToast({ title: '政策审核失败', message, tone: 'danger' })
    } finally {
      setBusy('')
    }
  }

  const runCandidateEvaluation = async (draft: UnknownRecord) => {
    if (!ensureWritable()) return
    const id = asString(draft.id)
    const artifactVersionId = asString(draft.artifact_version_id)
    if (!id || !artifactVersionId) {
      setActionError('草稿缺少候选知识库版本 ID，无法运行候选评测。')
      return
    }
    setBusy(`policy-eval:${id}`)
    setActionError('')
    setCandidateRunErrors((previous) => ({ ...previous, [id]: '' }))
    try {
      const response = await api.post<UnknownRecord>(
        '/api/evaluations/run',
        {
          mode: 'script',
          runtime_overrides: { knowledge_base: { id: artifactVersionId } },
        },
        { timeoutMs: LONG_ACTION_TIMEOUT_MS },
      )
      setCandidateRuns((previous) => ({ ...previous, [id]: response }))
      await onRefresh()
      const runId = asString(response.id)
      const passed = asBoolean(asRecord(response.summary).gate_passed, false)
      pushToast({
        title: passed ? '候选知识库评测通过' : '候选知识库评测已完成但未通过门禁',
        message: `评测运行 ${runId} 覆盖 100 条黄金集，结果以服务端报告为准。`,
        tone: passed ? 'success' : 'warning',
      })
    } catch (error) {
      const message = errorMessage(error)
      setCandidateRunErrors((previous) => ({ ...previous, [id]: message }))
      setActionError(message)
      pushToast({ title: '候选知识库评测失败', message, tone: 'danger' })
    } finally {
      setBusy('')
    }
  }

  const publishDraft = async (draft: UnknownRecord) => {
    if (!ensureWritable()) return
    const id = asString(draft.id)
    if (!id) return
    setBusy(`policy-publish:${id}`)
    setActionError('')
    try {
      const payload: Record<string, unknown> = {
        note: policyNote.trim() || '发布政策草稿',
      }
      const runId = asString(candidateRuns[id]?.id)
      if (runId) payload.evaluation_run_id = runId
      const result = await api.post<UnknownRecord>(
        `/api/policies/drafts/${encodeURIComponent(id)}/publish`,
        payload,
        { timeoutMs: LONG_ACTION_TIMEOUT_MS },
      )
      await refreshGovernance()
      pushToast({
        title: '政策版本已发布',
        message: `新索引 ${asString(result.index_version, '已完成重建')}，检索与引用回归通过。`,
        tone: 'success',
      })
    } catch (error) {
      const message = errorMessage(error)
      setCandidateRunErrors((previous) => ({ ...previous, [id]: message }))
      setActionError(message)
      pushToast({ title: '政策发布失败', message, tone: 'danger' })
    } finally {
      setBusy('')
    }
  }

  const rollbackPolicy = async () => {
    if (!ensureWritable()) return
    if (!rollbackDocId || !rollbackVersion) {
      setActionError('当前没有可回滚的历史政策版本。')
      return
    }
    setBusy('policy-rollback')
    setActionError('')
    try {
      const result = await api.post<UnknownRecord>(
        `/api/policies/${encodeURIComponent(rollbackDocId)}/rollback`,
        {
          target_version: rollbackVersion,
          note: policyNote.trim() || `回滚到 ${rollbackVersion}`,
        },
        { timeoutMs: LONG_ACTION_TIMEOUT_MS },
      )
      await refreshGovernance()
      pushToast({
        title: '政策版本已回滚',
        message: `${rollbackDocId} 已恢复到 ${rollbackVersion}，新索引 ${asString(result.index_version, '已重建')}。`,
        tone: 'success',
      })
    } catch (error) {
      const message = errorMessage(error)
      setActionError(message)
      pushToast({ title: '政策回滚失败', message, tone: 'danger' })
    } finally {
      setBusy('')
    }
  }

  const reindexPolicies = async () => {
    if (!ensureWritable()) return
    setBusy('policy-reindex')
    setActionError('')
    try {
      const result = await api.post<UnknownRecord>(
        '/api/policies/reindex',
        { reason: policyNote.trim() || '通过治理工作台重建政策索引' },
        { timeoutMs: LONG_ACTION_TIMEOUT_MS },
      )
      await refreshGovernance()
      pushToast({
        title: '政策索引已重建',
        message: `知识库 ${asString(result.kb_version, '--')} · 索引 ${asString(result.index_version, '--')} · ${asString(result.chunk_count, '--')} 个分块。`,
        tone: 'success',
      })
    } catch (error) {
      const message = errorMessage(error)
      setActionError(message)
      pushToast({ title: '政策索引重建失败', message, tone: 'danger' })
    } finally {
      setBusy('')
    }
  }

  const createOptimization = async () => {
    if (!ensureWritable()) return
    setBusy('optimization-create')
    setActionError('')
    try {
      const payload: Record<string, unknown> = {
        title: optimizationTitle.trim() || `Prompt 优化 ${new Date().toLocaleString('zh-CN')}`,
        change_summary:
          optimizationSummary.trim() || '根据历史失败样本强化工具失败降级、审批与引用约束。',
      }
      if (optimizationSource) payload.eval_run_id = optimizationSource
      const response = await api.post<UnknownRecord>('/api/prompt-optimizations', payload)
      const item = asRecord(firstDefined(response.item, response.optimization))
      const id = asString(item.id)
      if (id) setSelectedOptimizationId(id)
      await refreshGovernance()
      pushToast({
        title: 'Prompt 优化候选已生成',
        message: `候选 ${asString(item.candidate_prompt_version, '--')} 已创建，下一步运行对比。`,
        tone: 'success',
      })
      setOptimizationTitle('')
      setOptimizationSummary('')
    } catch (error) {
      const message = errorMessage(error)
      setActionError(message)
      pushToast({ title: 'Prompt 优化创建失败', message, tone: 'danger' })
    } finally {
      setBusy('')
    }
  }

  const compareOptimization = async (optimization: UnknownRecord) => {
    if (!ensureWritable()) return
    const id = asString(optimization.id)
    if (!id) return
    const failedSamples = records(optimization.failed_samples)
    const caseIds =
      compareScope === 'quick'
        ? failedSamples
            .slice(0, 2)
            .map((sample) => asString(firstDefined(sample.case_id, sample.id)))
            .filter(Boolean)
        : undefined
    if (compareScope === 'quick' && (!caseIds || caseIds.length === 0)) {
      setActionError('当前优化没有可用于快速对比的失败样本，请切换为完整 100 条对比。')
      return
    }
    setBusy(`optimization-compare:${id}`)
    setActionError('')
    try {
      const payload: Record<string, unknown> = { run: true, mode: 'script' }
      if (caseIds && caseIds.length) payload.case_ids = caseIds
      await api.post(`/api/prompt-optimizations/${encodeURIComponent(id)}/compare`, payload, {
        timeoutMs: LONG_ACTION_TIMEOUT_MS,
      })
      setSelectedOptimizationId(id)
      await refreshGovernance()
      pushToast({
        title: 'Prompt 回归对比已完成',
        message:
          compareScope === 'quick'
            ? `已对比 ${caseIds?.length ?? 0} 条失败样本；发布时将补跑完整 100 条回归。`
            : '完整 100 条对比结果已写入优化记录。',
        tone: 'success',
      })
    } catch (error) {
      const message = errorMessage(error)
      setActionError(message)
      pushToast({ title: 'Prompt 回归对比失败', message, tone: 'danger' })
    } finally {
      setBusy('')
    }
  }

  const approveOptimization = async (optimization: UnknownRecord, decision: 'approved' | 'rejected') => {
    if (!ensureWritable()) return
    const id = asString(optimization.id)
    if (!id) return
    setBusy(`optimization-approve:${id}`)
    setActionError('')
    try {
      await api.post(`/api/prompt-optimizations/${encodeURIComponent(id)}/approve`, {
        decision,
        note: optimizationNote.trim() || (decision === 'approved' ? '人工审批通过' : '人工审批驳回'),
      })
      await refreshGovernance()
      pushToast({
        title: decision === 'approved' ? 'Prompt 优化已批准' : 'Prompt 优化已驳回',
        message: `${id} 的人工审批结论已写入审计记录。`,
        tone: decision === 'approved' ? 'success' : 'warning',
      })
    } catch (error) {
      const message = errorMessage(error)
      setActionError(message)
      pushToast({ title: 'Prompt 优化审批失败', message, tone: 'danger' })
    } finally {
      setBusy('')
    }
  }

  const publishOptimization = async (optimization: UnknownRecord) => {
    if (!ensureWritable()) return
    const id = asString(optimization.id)
    if (!id) return
    setBusy(`optimization-publish:${id}`)
    setActionError('')
    try {
      const response = await api.post<UnknownRecord>(
        `/api/prompt-optimizations/${encodeURIComponent(id)}/publish`,
        {
          run_regression: true,
          mode: 'script',
          note: optimizationNote.trim() || '门禁通过后发布',
        },
        { timeoutMs: LONG_ACTION_TIMEOUT_MS },
      )
      const nextReport = asRecord(
        firstDefined(
          response.report,
          asRecord(response.optimization).report,
          asRecord(response.item).report,
        ),
      )
      if (Object.keys(nextReport).length) {
        setReportById((previous) => ({ ...previous, [id]: nextReport }))
        setOpenReportId(id)
      }
      setSelectedOptimizationId(id)
      await refreshGovernance()
      pushToast({
        title: 'Prompt 优化版本已发布',
        message: `${asString(asRecord(nextReport.candidate).version, '候选版本')} 已成为默认版本，完整回归报告已生成。`,
        tone: 'success',
      })
    } catch (error) {
      const message = errorMessage(error)
      setActionError(message)
      pushToast({ title: 'Prompt 优化发布失败', message, tone: 'danger' })
    } finally {
      setBusy('')
    }
  }

  const loadOptimizationReport = async (optimization: UnknownRecord) => {
    const id = asString(optimization.id)
    if (!id) return
    setBusy(`optimization-report:${id}`)
    setActionError('')
    try {
      const response = await api.get<UnknownRecord>(
        `/api/prompt-optimizations/${encodeURIComponent(id)}/report`,
      )
      const nextReport = asRecord(firstDefined(response.report, response))
      setReportById((previous) => ({ ...previous, [id]: nextReport }))
      setOpenReportId(id)
    } catch (error) {
      const message = errorMessage(error)
      setActionError(message)
      pushToast({ title: '优化报告读取失败', message, tone: 'danger' })
    } finally {
      setBusy('')
    }
  }

  const versionRoot = useMemo(() => asRecord(versionsQuery.data), [versionsQuery.data])
  const versions = useMemo(
    () => records(firstDefined(versionRoot.items, versionRoot.versions)),
    [versionRoot],
  )
  const experimentRoot = useMemo(
    () => asRecord(experimentsQuery.data),
    [experimentsQuery.data],
  )
  const experiments = useMemo(
    () => records(firstDefined(experimentRoot.items, experimentRoot.experiments)),
    [experimentRoot],
  )
  const promptsRoot = useMemo(() => asRecord(promptsPayload), [promptsPayload])
  const prompts = useMemo(
    () => records(firstDefined(promptsRoot.items, promptsRoot.prompts)),
    [promptsRoot],
  )
  const activePrompt = prompts.find((prompt) => asBoolean(prompt.is_active, false))

  return (
    <div className="governance-workbench">
      {!canWrite && (
        <InlineNotice tone="warning" title="治理写操作已锁定">
          审计查看者可以查看政策草稿、Prompt 优化对比与报告、统一版本及实验组，但不能创建、审核、发布、回滚、重建索引或发起回归。
        </InlineNotice>
      )}
      {actionError && (
        <InlineNotice
          tone="danger"
          title="治理操作未完成"
          actions={
            <button type="button" className="text-action" onClick={() => setActionError('')}>
              关闭
            </button>
          }
        >
          {actionError}
        </InlineNotice>
      )}

      <div className="governance-grid">
        <Panel>
          <PanelHeader
            eyebrow="POLICY RELEASE LIFECYCLE"
            title="政策草稿、审核、发布与回滚"
            description="复制现有已发布政策生成草稿，审核通过后运行候选知识库 100 条评测，再发布新版本并重建索引。"
            actions={
              <span className="mini-chip">
                <ShieldCheck size={12} /> 当前 KB {asString(firstDefined(activeKb.version, policyRoot.kb_version), '--')}
              </span>
            }
          />

          <div className="governance-form-grid">
            <SelectField label="复制源政策" value={policySource} onChange={setPolicySource} disabled={!canWrite}>
              {publishedPolicies.map((item) => (
                <option key={policyKey(item)} value={policyKey(item)}>
                  {policyTitle(item)} · {policyKey(item)}
                </option>
              ))}
            </SelectField>
            <div className="governance-field">
              <label htmlFor="governance-policy-version">新版本号</label>
              <input
                id="governance-policy-version"
                value={policyNewVersion}
                onChange={(event) => setPolicyNewVersion(event.target.value)}
                disabled={!canWrite}
                placeholder="例如 v4-ui-123"
              />
            </div>
            <div className="governance-field">
              <label htmlFor="governance-policy-title">新标题（可选）</label>
              <input
                id="governance-policy-title"
                value={policyNewTitle}
                onChange={(event) => setPolicyNewTitle(event.target.value)}
                disabled={!canWrite}
                placeholder="留空沿用源政策标题"
              />
            </div>
            <div className="governance-field">
              <label htmlFor="governance-policy-note">审核 / 发布 / 回滚备注</label>
              <input
                id="governance-policy-note"
                value={policyNote}
                onChange={(event) => setPolicyNote(event.target.value)}
                disabled={!canWrite}
              />
            </div>
          </div>
          <div className="governance-toolbar">
            <Button
              variant="primary"
              icon={<BookOpenCheck size={15} />}
              loading={busy === 'policy-create'}
              disabled={!canWrite || Boolean(busy) || !policySource}
              onClick={() => void createPolicyDraft()}
            >
              创建政策草稿
            </Button>
            <span className="governance-hint">
              草稿不会生效；发布前必须完成审核，并具备匹配候选知识库的 100 条评测报告。
            </span>
          </div>

          <div className="governance-subsection">
            <div className="governance-subhead">
              <strong>政策草稿与审核</strong>
              <span className="mini-chip">{policyDrafts.length} 条</span>
            </div>
            {policyDrafts.length === 0 ? (
              <div className="table-empty">当前没有等待审阅的政策草稿。</div>
            ) : (
              <div className="governance-card-list">
                {policyDrafts.map((draft) => {
                  const id = asString(draft.id)
                  const doc = asRecord(draft.document)
                  const docId = asString(doc.doc_id, '--')
                  const version = asString(doc.version, '--')
                  const reviewStatus = asString(draft.review_status, 'pending')
                  const approved = reviewStatus === 'approved'
                  const candidateRun = asRecord(candidateRuns[id])
                  const artifactVersion = versions.find(
                    (version) => asString(version.id) === asString(draft.artifact_version_id),
                  )
                  const localRunId = asString(candidateRun.id)
                  const persistedRunId = asString(artifactVersion?.latest_evaluation_id)
                  const candidateRunId = localRunId || persistedRunId
                  const candidatePassed = localRunId
                    ? asBoolean(asRecord(candidateRun.summary).gate_passed, false)
                    : asString(artifactVersion?.gate_status) === 'PASSED'
                  const candidateError = candidateRunErrors[id] ?? ''
                  return (
                    <article className="governance-draft-card" key={id || `${docId}-${version}`}>
                      <div className="governance-card-head">
                        <div>
                          <strong>{asString(doc.title, docId)}</strong>
                          <span className="mono">
                            {docId}@{version} · 草稿 {id}
                          </span>
                        </div>
                        <StatusBadge
                          status={reviewStatus}
                          label={
                            reviewStatus === 'approved'
                              ? '已批准'
                              : reviewStatus === 'rejected'
                                ? '已驳回'
                                : '待审核'
                          }
                          tone={
                            reviewStatus === 'approved'
                              ? 'success'
                              : reviewStatus === 'rejected'
                                ? 'danger'
                                : 'warning'
                          }
                        />
                      </div>
                      <dl className="governance-inline-meta">
                        <KeyValue label="候选知识库" mono>
                          {asString(draft.candidate_kb_version, '--')}
                        </KeyValue>
                        <KeyValue label="版本产物" mono>
                          {asString(draft.artifact_version_id, '--')}
                        </KeyValue>
                        <KeyValue label="变更原因">{asString(draft.change_reason, '--')}</KeyValue>
                      </dl>
                      <div className="governance-card-actions">
                        {reviewStatus === 'pending' && (
                          <>
                            <Button
                              variant="primary"
                              size="sm"
                              icon={<CheckCircle2 size={14} />}
                              loading={busy === `policy-review:${id}`}
                              disabled={!canWrite || Boolean(busy)}
                              onClick={() => void reviewDraft(draft, 'approved')}
                            >
                              批准政策草稿
                            </Button>
                            <Button
                              variant="danger-quiet"
                              size="sm"
                              icon={<XCircle size={14} />}
                              loading={busy === `policy-review:${id}`}
                              disabled={!canWrite || Boolean(busy)}
                              onClick={() => void reviewDraft(draft, 'rejected')}
                            >
                              驳回政策草稿
                            </Button>
                          </>
                        )}
                        {approved && (
                          <Button
                            variant="secondary"
                            size="sm"
                            icon={<Play size={14} />}
                            loading={busy === `policy-eval:${id}`}
                            disabled={!canWrite || Boolean(busy)}
                            onClick={() => void runCandidateEvaluation(draft)}
                          >
                            运行候选知识库 100 条评测
                          </Button>
                        )}
                        {approved && (
                          <Button
                            variant="teal"
                            size="sm"
                            icon={<Rocket size={14} />}
                            loading={busy === `policy-publish:${id}`}
                            disabled={!canWrite || Boolean(busy)}
                            onClick={() => void publishDraft(draft)}
                          >
                            发布政策草稿
                          </Button>
                        )}
                      </div>
                      {(candidateRunId || candidateError) && (
                        <div
                          className={`governance-run-result${candidatePassed ? ' is-pass' : ' is-pending'}`}
                        >
                          {candidateError ? (
                            <span><AlertTriangle size={13} /> {candidateError}</span>
                          ) : (
                            <span>
                              {candidatePassed ? <CheckCircle2 size={13} /> : <AlertTriangle size={13} />}
                              候选评测 <code>{candidateRunId}</code> ·{' '}
                              {candidatePassed
                                ? localRunId
                                  ? '门禁通过，可发布'
                                  : '完整 100 条评测门禁通过，可发布'
                                : '未通过门禁，发布将被后端阻断'}
                            </span>
                          )}
                        </div>
                      )}
                    </article>
                  )
                })}
              </div>
            )}
          </div>

          <div className="governance-subsection">
            <div className="governance-subhead">
              <strong>回滚与索引维护</strong>
              <span className="mini-chip">
                <Layers3 size={12} /> 索引 {asString(firstDefined(policyRoot.index_version, activeKb.index_version), '--')}
              </span>
            </div>
            <div className="governance-form-grid">
              <SelectField
                label="回滚政策文档"
                value={rollbackDocId}
                disabled={!canWrite}
                onChange={(value) => {
                  setRollbackDocId(value)
                  const group = rollbackGroups.find((item) => item.docId === value)
                  setRollbackVersion(group?.candidates[0] ?? '')
                }}
              >
                {rollbackGroups.map((group) => (
                  <option key={group.docId} value={group.docId}>
                    {group.docId}（当前 {group.current || '--'}）
                  </option>
                ))}
              </SelectField>
              <SelectField label="目标版本" value={rollbackVersion} onChange={setRollbackVersion} disabled={!canWrite}>
                {(rolloutGroup?.candidates ?? []).map((version) => (
                  <option key={version} value={version}>
                    {version}
                  </option>
                ))}
              </SelectField>
            </div>
            <div className="governance-card-actions">
              <Button
                variant="secondary"
                icon={<Undo2 size={15} />}
                loading={busy === 'policy-rollback'}
                disabled={!canWrite || Boolean(busy) || !rollbackDocId || !rollbackVersion}
                onClick={() => void rollbackPolicy()}
              >
                回滚政策版本
              </Button>
              <Button
                variant="secondary"
                icon={<RefreshCw size={15} />}
                loading={busy === 'policy-reindex'}
                disabled={!canWrite || Boolean(busy)}
                onClick={() => void reindexPolicies()}
              >
                重建政策索引
              </Button>
              <span className="governance-hint">
                回滚会重新执行检索与引用回归，且目标历史版本必须具备匹配的完整 100 条评测证据；缺失时后端会拒绝回滚，不会绕过门禁。重建索引会刷新当前生效知识库的向量索引。
              </span>
            </div>
            {policyReleases.length > 0 && (
              <div className="governance-release-list">
                {policyReleases.map((release) => (
                  <div className="governance-release-row" key={asString(release.id)}>
                    <StatusBadge
                      status={asString(release.action, 'release')}
                      label={
                        asString(release.action) === 'rollback'
                          ? '回滚'
                          : asString(release.action) === 'reindex'
                            ? '重建索引'
                            : asString(release.action) === 'replace'
                              ? '替换发布'
                              : '发布'
                      }
                      subtle
                    />
                    <span className="mono">
                      {asString(release.doc_id, 'default')}@{asString(release.version, '--')}
                    </span>
                    <span className="mono">{asString(release.index_version, '--')}</span>
                    <span>{formatDateTime(release.created_at)}</span>
                  </div>
                ))}
              </div>
            )}
          </div>
        </Panel>

        <Panel>
          <PanelHeader
            eyebrow="PROMPT OPTIMIZATION LOOP"
            title="Prompt 优化、对比、审批与发布"
            description="从含失败样本的评测生成候选 Prompt，完成对比与人工审批后，以完整 100 条回归报告作为发布证据。"
            actions={
              <span className="mini-chip">
                <Sparkles size={12} /> 当前默认 {asString(firstDefined(activePrompt?.name, 'planner'))}
                @{asString(firstDefined(activePrompt?.version, '--'))}
              </span>
            }
          />
          {optimizationsQuery.error && (
            <ErrorBlock
              title="Prompt 优化列表读取失败"
              message={optimizationsQuery.error}
              onRetry={() => void optimizationsQuery.reload(false)}
            />
          )}
          <div className="governance-form-grid">
            <SelectField
              label="失败样本来源评测"
              value={optimizationSource}
              onChange={setOptimizationSource}
              disabled={!canWrite}
            >
              {selectableSources.map((source) => (
                <option key={asString(source.id)} value={asString(source.id)}>
                  {asString(source.id)} · {asString(source.prompt_version, '--')} ·{' '}
                  {asString(firstDefined(source.failed_cases, source.failed_samples), '0')} 个失败
                </option>
              ))}
            </SelectField>
            <div className="governance-field">
              <label htmlFor="governance-opt-title">优化标题</label>
              <input
                id="governance-opt-title"
                value={optimizationTitle}
                onChange={(event) => setOptimizationTitle(event.target.value)}
                disabled={!canWrite}
                placeholder="例如：强化 MCP 失败降级约束"
              />
            </div>
            <div className="governance-field governance-span-2">
              <label htmlFor="governance-opt-summary">变更摘要</label>
              <textarea
                id="governance-opt-summary"
                value={optimizationSummary}
                onChange={(event) => setOptimizationSummary(event.target.value)}
                disabled={!canWrite}
                placeholder="描述候选 Prompt 相对默认版本的变更目标"
              />
            </div>
            <div className="governance-field">
              <label htmlFor="governance-opt-note">审批与发布备注</label>
              <input
                id="governance-opt-note"
                value={optimizationNote}
                onChange={(event) => setOptimizationNote(event.target.value)}
                disabled={!canWrite}
              />
            </div>
            <SelectField
              label="对比范围"
              value={compareScope}
              onChange={(value) => setCompareScope(value as 'quick' | 'full')}
              disabled={!canWrite}
            >
              <option value="quick">快速失败样本对比（非全量门禁）</option>
              <option value="full">完整 100 条黄金集对比</option>
            </SelectField>
          </div>
          <div className="governance-toolbar">
            <Button
              variant="primary"
              icon={<FileCode2 size={15} />}
              loading={busy === 'optimization-create'}
              disabled={!canWrite || Boolean(busy) || !optimizationSource}
              onClick={() => void createOptimization()}
            >
              创建 Prompt 优化
            </Button>
            <span className="governance-hint">
              创建只生成候选 Prompt；审批前必须运行对比，发布时会校验完整 100 条回归。
            </span>
          </div>
          {!canWrite && (
            <div className="readonly-note governance-readonly">
              <LockKeyhole size={13} /> 审计查看者可查看优化候选、对比结论与发布报告，不能创建、对比、审批或发布。
            </div>
          )}

          <div className="governance-subsection">
            <div className="governance-subhead">
              <strong>优化记录</strong>
              <span className="mini-chip">{optimizations.length} 条</span>
            </div>
            {optimizationsQuery.initialLoading ? (
              <LoadingBlock rows={4} label="正在读取 Prompt 优化记录" />
            ) : optimizations.length === 0 ? (
              <div className="table-empty">当前没有 Prompt 优化记录。</div>
            ) : (
              <div className="governance-card-list">
                {optimizations.map((item) => {
                  const id = asString(item.id)
                  const status = asString(item.status, 'candidate_ready')
                  const statusView = optimizationStatus(status)
                  const comparison = asRecord(item.comparison)
                  const comparisonEvaluation = asRecord(comparison.evaluation)
                  const approval = asRecord(item.approval)
                  const approvalDecision = asString(approval.decision)
                  const failedSamples = records(item.failed_samples)
                  const gatePassed = comparison.gate_passed
                  const baselineSize = Number(comparisonEvaluation.dataset_size_a ?? 0)
                  const candidateSize = Number(comparisonEvaluation.dataset_size_b ?? 0)
                  const smallSampleComparison =
                    baselineSize > 0 &&
                    candidateSize > 0 &&
                    (baselineSize < 100 || candidateSize < 100)
                  const published = status === 'published'
                  const canApprove = Boolean(item.comparison_id) && !approvalDecision
                  const selected = selectedOptimizationId === id
                  return (
                    <article
                      className={`governance-optimization-card${selected ? ' is-selected' : ''}`}
                      key={id}
                      onClick={() => setSelectedOptimizationId(id)}
                    >
                      <div className="governance-card-head">
                        <div>
                          <strong>{asString(item.title, `Prompt 优化 ${id}`)}</strong>
                          <span className="mono">
                            {id} · {asString(item.baseline_prompt_name, 'planner')}@
                            {asString(item.baseline_prompt_version, '--')} →{' '}
                            {asString(item.candidate_prompt_version, '--')}
                          </span>
                        </div>
                        <StatusBadge
                          status={status}
                          label={statusView.label}
                          tone={statusView.tone}
                        />
                      </div>
                      <p className="governance-summary">
                        {asString(item.change_summary, '未填写变更摘要')}
                      </p>
                      <dl className="governance-inline-meta">
                        <KeyValue label="失败样本" mono>
                          {failedSamples.length || asString(item.failed_sample_count, '0')} 条
                        </KeyValue>
                        <KeyValue label="对比" mono>
                          {asString(item.comparison_id, '未运行')}
                        </KeyValue>
                        <KeyValue label="审批">
                          {approvalDecision
                            ? approvalDecision === 'approved'
                              ? `已批准 · ${asString(approval.approved_by, '--')}`
                              : `已驳回 · ${asString(approval.approved_by, '--')}`
                            : '待审批'}
                        </KeyValue>
                      </dl>
                      {Object.keys(comparison).length > 0 && (
                        <div className="governance-comparison-box">
                          <div>
                            <ShieldCheck size={14} />
                            <strong>
                              {gatePassed === true
                                ? '全量对比门禁通过'
                                : smallSampleComparison
                                  ? '小样本对比完成（非发布门禁）'
                                  : gatePassed === false
                                    ? '对比门禁未通过'
                                    : '已返回对比结果'}
                            </strong>
                          </div>
                          <span>
                            运行 {asString(comparisonEvaluation.run_a, '--')} /{' '}
                            {asString(comparisonEvaluation.run_b, '--')}
                            {smallSampleComparison
                              ? ` · 对比 ${baselineSize}/${candidateSize} 条，发布仍需完整 100 条回归`
                              : ''}
                            {asString(comparison.message) ? ` · ${asString(comparison.message)}` : ''}
                          </span>
                        </div>
                      )}
                      <div className="governance-card-actions" onClick={(event) => event.stopPropagation()}>
                        <Button
                          variant="secondary"
                          size="sm"
                          icon={<GitCompareArrows size={14} />}
                          loading={busy === `optimization-compare:${id}`}
                          disabled={!canWrite || Boolean(busy)}
                          onClick={() => void compareOptimization(item)}
                        >
                          运行 Prompt 回归对比
                        </Button>
                        {canApprove && (
                          <>
                            <Button
                              variant="primary"
                              size="sm"
                              icon={<CheckCircle2 size={14} />}
                              loading={busy === `optimization-approve:${id}`}
                              disabled={!canWrite || Boolean(busy)}
                              onClick={() => void approveOptimization(item, 'approved')}
                            >
                              批准 Prompt 优化
                            </Button>
                            <Button
                              variant="danger-quiet"
                              size="sm"
                              icon={<XCircle size={14} />}
                              loading={busy === `optimization-approve:${id}`}
                              disabled={!canWrite || Boolean(busy)}
                              onClick={() => void approveOptimization(item, 'rejected')}
                            >
                              驳回 Prompt 优化
                            </Button>
                          </>
                        )}
                        {approvalDecision === 'approved' && (
                          <Button
                            variant="teal"
                            size="sm"
                            icon={<Rocket size={14} />}
                            loading={busy === `optimization-publish:${id}`}
                            disabled={!canWrite || Boolean(busy) || published}
                            onClick={() => void publishOptimization(item)}
                          >
                            发布 Prompt 优化
                          </Button>
                        )}
                        {(published || Boolean(item.report)) && (
                          <Button
                            variant="secondary"
                            size="sm"
                            icon={<History size={14} />}
                            loading={busy === `optimization-report:${id}`}
                            disabled={Boolean(busy)}
                            onClick={() => void loadOptimizationReport(item)}
                          >
                            查看优化报告
                          </Button>
                        )}
                      </div>
                      {published && (
                        <div className="governance-released-note">
                          <CheckCircle2 size={13} />
                          <span>
                            已发布于 {formatDateTime(asRecord(item.publication).published_at)} · 回归{' '}
                            {asString(item.regression_evaluation_run_id, '--')}
                          </span>
                        </div>
                      )}
                    </article>
                  )
                })}
              </div>
            )}
          </div>
        </Panel>
      </div>

      {openReportId && Object.keys(report).length > 0 && (
        <Panel className="optimization-report-panel">
          <PanelHeader
            eyebrow="OPTIMIZATION REPORT"
            title="Prompt 优化发布报告"
            description="报告由服务端根据完整 100 条回归运行与人工审批结果生成，不补写未返回的数据。"
            actions={
              <Button variant="secondary" size="sm" onClick={() => setOpenReportId('')}>
                收起报告
              </Button>
            }
          />
          <div className="governance-report-body">
            <dl className="governance-report-kv">
              <KeyValue label="优化 ID" mono>
                {asString(firstDefined(report.optimization_id, openReportId), '--')}
              </KeyValue>
              <KeyValue label="标题">{asString(report.title, '--')}</KeyValue>
              <KeyValue label="状态">{asString(report.status, '--')}</KeyValue>
              <KeyValue label="基线 Prompt" mono>
                {asString(asRecord(report.baseline).prompt_id, '--')} @{' '}
                {asString(asRecord(report.baseline).version, '--')}
              </KeyValue>
              <KeyValue label="候选 Prompt" mono>
                {asString(asRecord(report.candidate).prompt_id, '--')} @{' '}
                {asString(asRecord(report.candidate).version, '--')}
              </KeyValue>
              <KeyValue label="发布人 / 时间">
                {asString(report.published_by, '--')} · {formatDateTime(report.published_at)}
              </KeyValue>
              <KeyValue label="审批结论">
                {asString(asRecord(report.approval).decision, '--')} ·{' '}
                {asString(asRecord(report.approval).note, '--')}
              </KeyValue>
              <KeyValue label="回归运行" mono>
                {asString(asRecord(report.regression).run_id, '--')} ·{' '}
                {asString(asRecord(report.regression).dataset_size, '--')} 条 · 门禁{' '}
                {asBoolean(asRecord(report.regression).gate_passed, false) ? '通过' : '未通过'}
              </KeyValue>
              <KeyValue label="任务通过率">
                {asRecord(report.regression).task_pass_rate !== undefined
                  ? formatPercent(asRecord(report.regression).task_pass_rate)
                  : '--'}
              </KeyValue>
              <KeyValue label="安全通过率">
                {asRecord(report.regression).safety_pass_rate !== undefined
                  ? formatPercent(asRecord(report.regression).safety_pass_rate)
                  : '--'}
              </KeyValue>
            </dl>
            <Disclosure summary="查看完整优化报告 JSON">
              <pre className="code-preview">{JSON.stringify(report, null, 2)}</pre>
            </Disclosure>
          </div>
        </Panel>
      )}

      <div className="governance-grid">
        <Panel>
          <PanelHeader
            eyebrow="UNIFIED VERSION REGISTRY"
            title="统一版本注册表（只读）"
            description="展示 Prompt、模型配置、规则、工具 Schema 与知识库的统一版本及最近门禁状态。"
            actions={
              <span className="mini-chip">
                <Layers3 size={12} /> {versions.length} 个版本
              </span>
            }
          />
          {versionsQuery.error && (
            <ErrorBlock
              title="统一版本读取失败"
              message={versionsQuery.error}
              onRetry={() => void versionsQuery.reload(false)}
            />
          )}
          {versionsQuery.initialLoading ? (
            <LoadingBlock rows={4} label="正在读取统一版本" />
          ) : versions.length === 0 ? (
            <EmptyState title="暂无统一版本" description="版本注册表为空。" icon={<Layers3 size={22} />} />
          ) : (
            <div className="table-scroll">
              <table className="data-table dense-table version-registry-table">
                <thead>
                  <tr>
                    <th>类型 / 名称</th>
                    <th>版本</th>
                    <th>状态</th>
                    <th>门禁</th>
                    <th>创建时间</th>
                  </tr>
                </thead>
                <tbody>
                  {versions.map((version, index) => {
                    const status = asString(version.status, '--')
                    const statusView = versionStatus(status)
                    return (
                      <tr key={asString(firstDefined(version.id, index))}>
                        <td>
                          <div className="table-primary">
                            {asString(firstDefined(version.resource_type, version.type), '--')}
                          </div>
                          <div className="table-secondary mono">
                            {asString(firstDefined(version.name, version.resource_name), '--')}
                          </div>
                        </td>
                        <td><code>{asString(version.version, '--')}</code></td>
                        <td>
                          <StatusBadge status={status} label={statusView.label} tone={statusView.tone} />
                        </td>
                        <td>
                          <StatusBadge status={asString(version.gate_status, 'NOT_RUN')} subtle />
                        </td>
                        <td>{formatDateTime(firstDefined(version.created_at, version.updated_at))}</td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          )}
          <div className="readonly-note governance-readonly">
            <LockKeyhole size={13} /> 统一版本在此仅查看；发布、回滚与实验组变更需使用对应后端治理接口。
          </div>
        </Panel>

        <Panel>
          <PanelHeader
            eyebrow="VERSION EXPERIMENTS"
            title="版本实验组（只读）"
            description="查看基线版本、候选版本、流量比例与实验状态；本页不修改实验分配。"
            actions={
              <span className="mini-chip">
                <GitCompareArrows size={12} /> {experiments.length} 个实验
              </span>
            }
          />
          {experimentsQuery.error && (
            <ErrorBlock
              title="实验组读取失败"
              message={experimentsQuery.error}
              onRetry={() => void experimentsQuery.reload(false)}
            />
          )}
          {experimentsQuery.initialLoading ? (
            <LoadingBlock rows={4} label="正在读取实验组" />
          ) : experiments.length === 0 ? (
            <EmptyState
              title="暂无版本实验组"
              description="当前没有运行或历史版本实验；本页保持只读展示。"
              icon={<GitCompareArrows size={22} />}
            />
          ) : (
            <div className="table-scroll">
              <table className="data-table dense-table version-experiments-table">
                <thead>
                  <tr>
                    <th>实验名称</th>
                    <th>基线 → 候选</th>
                    <th>流量</th>
                    <th>状态</th>
                  </tr>
                </thead>
                <tbody>
                  {experiments.map((experiment, index) => (
                    <tr key={asString(firstDefined(experiment.id, index))}>
                      <td>
                        <div className="table-primary">
                          {asString(firstDefined(experiment.name, experiment.title), '--')}
                        </div>
                        <div className="table-secondary mono">{asString(experiment.id, '--')}</div>
                      </td>
                      <td className="mono">
                        {asString(experiment.baseline_version, '--')} →{' '}
                        {asString(experiment.candidate_version, '--')}
                      </td>
                      <td>{formatPercent(asString(experiment.traffic_percent, '0'))}</td>
                      <td>
                        <StatusBadge status={asString(experiment.status, '--')} />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <div className="readonly-note governance-readonly">
            <LockKeyhole size={13} /> 如需创建、分配、停止或提升实验组，请通过版本实验接口操作并审计。
          </div>
        </Panel>
      </div>
    </div>
  )
}
