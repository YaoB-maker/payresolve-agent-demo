import { BookOpen, CircleAlert, ClipboardList, ListChecks, ShieldAlert } from 'lucide-react'
import { useEffect, useMemo } from 'react'
import { useLocation } from 'react-router-dom'
import { api } from '../api'
import { useLoad } from '../hooks'
import {
  asString,
  firstDefined,
  isRecord,
  unwrapList,
  unwrapObject,
  type UnknownRecord,
} from '../types'
import {
  EmptyState,
  ErrorBlock,
  LoadingBlock,
  PageHeader,
  Panel,
  PanelHeader,
  StatusBadge,
} from '../components/ui'

interface RunbookSection {
  id: string
  title: string
  severity: string
  symptoms: string
  steps: string[]
  stop: string
}

function normalizeSection(raw: UnknownRecord, index: number): RunbookSection {
  const steps = firstDefined(raw.steps, raw.actions, raw.procedure)
  return {
    id: asString(firstDefined(raw.id, raw.key, raw.anchor), `section-${index}`),
    title: asString(firstDefined(raw.title, raw.name), '未命名章节'),
    severity: asString(raw.severity, 'medium'),
    symptoms: asString(firstDefined(raw.symptoms, raw.symptom, raw.trigger), ''),
    steps: Array.isArray(steps) ? steps.map((step) => asString(step)).filter(Boolean) : [],
    stop: asString(firstDefined(raw.stop, raw.stop_condition, raw.escalation), ''),
  }
}

export function RunbookPage() {
  const location = useLocation()
  const query = useLoad<UnknownRecord>(async () => {
    const payload = await api.get('/api/runbook')
    return unwrapObject(payload, ['runbook', 'data', 'result'])
  }, [])

  const sections = useMemo(() => {
    const items = unwrapList<UnknownRecord>(query.data, ['sections', 'items', 'chapters'])
    return items.filter(isRecord).map(normalizeSection)
  }, [query.data])

  const grades = useMemo(() => {
    const items = unwrapList<UnknownRecord>(query.data, ['incident_grades', 'grades'])
    return items.filter(isRecord).map((item) => ({
      id: asString(item.id),
      label: asString(item.label, 'SEV'),
      trigger: asString(item.trigger),
      action: asString(item.action),
    }))
  }, [query.data])

  const postmortem = useMemo(() => {
    const items = query.data?.postmortem_template
    return Array.isArray(items) ? items.map((item) => asString(item)).filter(Boolean) : []
  }, [query.data])

  useEffect(() => {
    if (query.initialLoading || !location.hash) return
    const target = document.getElementById(location.hash.slice(1))
    if (!target) return
    const root = document.documentElement
    const previous = root.style.scrollBehavior
    root.style.scrollBehavior = 'auto'
    const offset = Number.parseFloat(
      getComputedStyle(target).scrollMarginTop || '0',
    )
    const top = target.getBoundingClientRect().top + window.scrollY - offset
    window.scrollTo({ top, behavior: 'auto' })
    root.style.scrollBehavior = previous
    target.focus({ preventScroll: true })
  }, [location.hash, query.initialLoading, sections])

  const version = asString(query.data?.version, '')
  const scope = asString(query.data?.scope, '')

  return (
    <div className="page-stack runbook-page">
      <PageHeader
        eyebrow="OPERATIONS RUNBOOK"
        title="运行手册"
        description="按告警类型定位症状、处置步骤与停止条件。本手册只覆盖本地 Demo，不授权真实资金、真实客户数据或生产发布。"
        actions={
          version ? (
            <div className="page-actions-meta">
              <span className="mono">版本 {version}</span>
              {scope && <span className="mini-chip">{scope}</span>}
            </div>
          ) : undefined
        }
      />

      {query.error && (
        <ErrorBlock
          title="运行手册读取失败"
          message={query.error}
          onRetry={() => void query.reload(false)}
        />
      )}

      {query.initialLoading ? (
        <Panel>
          <LoadingBlock rows={8} label="正在加载运行手册" />
        </Panel>
      ) : sections.length === 0 ? (
        <Panel>
          <EmptyState
            icon={<BookOpen size={22} />}
            title="没有可用的运行手册章节"
            description="后端未返回章节，请检查 /api/runbook。"
          />
        </Panel>
      ) : (
        <div className="runbook-sections">
          {grades.length > 0 && (
            <Panel className="runbook-grades" id="incident-grades" tabIndex={-1} aria-label="故障分级">
              <PanelHeader
                eyebrow="INCIDENT GRADING"
                title="故障分级与处置"
                icon={<ShieldAlert size={18} />}
              />
              <div className="runbook-grade-grid">
                {grades.map((grade) => (
                  <div className={`runbook-grade grade-${grade.id}`} key={grade.id}>
                    <strong>{grade.label}</strong>
                    <p>{grade.trigger}</p>
                    <span>{grade.action}</span>
                  </div>
                ))}
              </div>
            </Panel>
          )}

          {sections.map((section, index) => (
            <Panel
              className="runbook-section"
              key={section.id}
              id={section.id}
              tabIndex={-1}
              aria-label={section.title}
            >
              <PanelHeader
                eyebrow={`STEP ${String(index + 1).padStart(2, '0')}`}
                title={section.title}
                icon={<ListChecks size={18} />}
                actions={<StatusBadge status={section.severity} subtle />}
              />
              {section.symptoms && (
                <div className="runbook-symptom">
                  <CircleAlert size={15} />
                  <div>
                    <strong>识别信号</strong>
                    <p>{section.symptoms}</p>
                  </div>
                </div>
              )}
              {section.steps.length > 0 && (
                <ol className="runbook-steps">
                  {section.steps.map((step, stepIndex) => (
                    <li key={`${section.id}-step-${stepIndex}`}>{step}</li>
                  ))}
                </ol>
              )}
              {section.stop && (
                <div className="runbook-stop">
                  <ShieldAlert size={15} />
                  <div>
                    <strong>停止条件</strong>
                    <p>{section.stop}</p>
                  </div>
                </div>
              )}
            </Panel>
          ))}

          {postmortem.length > 0 && (
            <Panel className="runbook-postmortem" id="postmortem" tabIndex={-1} aria-label="事件复盘模板">
              <PanelHeader
                eyebrow="POSTMORTEM"
                title="事件复盘模板"
                description="复盘必须写清资金影响、时间线、根因分类、无重复副作用证据与后续负责人。"
                icon={<ClipboardList size={18} />}
              />
              <ol className="runbook-steps">
                {postmortem.map((item, index) => (
                  <li key={`postmortem-${index}`}>{item}</li>
                ))}
              </ol>
            </Panel>
          )}
        </div>
      )}
    </div>
  )
}
