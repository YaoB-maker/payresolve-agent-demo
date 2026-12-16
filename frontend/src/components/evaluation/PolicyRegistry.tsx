import {
  BookOpenCheck,
  CalendarRange,
  ChevronDown,
  FileText,
  Globe2,
  Layers3,
  Search,
  ShieldCheck,
  Waypoints,
} from 'lucide-react'
import { useMemo, useState } from 'react'
import { asString, firstDefined, type UnknownRecord } from '../../types'
import { formatDate } from '../../format'
import {
  EmptyState,
  ErrorBlock,
  KeyValue,
  MetricCard,
  Panel,
  PanelHeader,
  SearchInput,
  SelectField,
  StatusBadge,
} from '../ui'
import { normalizePolicies, stringifyValue } from './evaluationHelpers'

function listText(value: unknown, fallback = '--'): string {
  if (Array.isArray(value)) {
    const text = value.map((item) => stringifyValue(item)).filter(Boolean).join('、')
    return text || fallback
  }
  return asString(value, fallback) || fallback
}

function policySections(policy: UnknownRecord): UnknownRecord[] {
  for (const key of ['sections', 'clauses', 'chunks', 'passages', 'articles']) {
    const value = policy[key]
    if (Array.isArray(value)) {
      return value.map((item) => {
        if (item && typeof item === 'object') return item as UnknownRecord
        return { content: asString(item) }
      })
    }
  }
  return []
}

export function PolicyRegistry({
  payload,
  error,
  onRetry,
}: {
  payload: unknown
  error?: string
  onRetry: () => void
}) {
  const policies = useMemo(() => normalizePolicies(payload), [payload])
  const [search, setSearch] = useState('')
  const [statusFilter, setStatusFilter] = useState('all')
  const [expandedId, setExpandedId] = useState('')

  const statuses = useMemo(
    () => Array.from(new Set(policies.map((policy) => asString(firstDefined(policy.status, policy.state), 'published')))),
    [policies],
  )
  const activeCount = policies.filter((policy) =>
    /active|published|effective|enabled/i.test(asString(firstDefined(policy.status, policy.state), 'published')),
  ).length
  const regionCount = new Set(
    policies.flatMap((policy) => {
      const regions = firstDefined(policy.regions, policy.countries, policy.region, policy.country)
      if (Array.isArray(regions)) return regions.map((region) => asString(region))
      return asString(regions) ? [asString(regions)] : []
    }),
  ).size
  const categoryCount = new Set(
    policies.map((policy) => asString(firstDefined(policy.category, policy.policy_type, policy.type), '')).filter(Boolean),
  ).size
  const versions = Array.from(new Set(policies.map((policy) => asString(firstDefined(policy.version, policy.policy_version), '')).filter(Boolean)))

  const filtered = useMemo(() => {
    const keyword = search.trim().toLowerCase()
    return policies.filter((policy) => {
      const status = asString(firstDefined(policy.status, policy.state), 'published')
      if (statusFilter !== 'all' && status !== statusFilter) return false
      if (!keyword) return true
      return JSON.stringify(policy).toLowerCase().includes(keyword)
    })
  }, [policies, search, statusFilter])

  return (
    <div className="tab-stack">
      <div className="metrics-grid metrics-grid-4">
        <MetricCard
          label="版本化政策文档"
          value={policies.length}
          hint={`${categoryCount || '--'} 类政策 · 最多返回 5 条引用`}
          icon={<BookOpenCheck size={18} />}
          tone="info"
        />
        <MetricCard
          label="当前生效版本"
          value={activeCount}
          hint="过期或未发布版本不得作为有效依据"
          icon={<ShieldCheck size={18} />}
          tone="success"
        />
        <MetricCard
          label="覆盖地区"
          value={regionCount || '--'}
          hint="按地区、渠道、币种与生效时间过滤"
          icon={<Globe2 size={18} />}
          tone="teal"
        />
        <MetricCard
          label="版本分布"
          value={versions.length || '--'}
          hint={versions.length ? versions.slice(0, 4).join(' / ') : '无版本信息'}
          icon={<Layers3 size={18} />}
          tone="violet"
        />
      </div>

      {error && <ErrorBlock title="政策库读取失败" message={error} onRetry={onRetry} />}

      <Panel>
        <PanelHeader
          eyebrow="VERSIONED POLICY KB"
          title="政策知识库与版本注册表"
          description="重复扣款、退款权限、地区 3DS、续费重试、手续费汇率、对账差异、高风险复核与客户沟通模板均保留版本和适用范围。"
          actions={
            <div className="panel-filters">
              <SelectField label="按状态筛选" value={statusFilter} onChange={setStatusFilter} hideLabel>
                <option value="all">全部状态</option>
                {statuses.map((status) => <option value={status} key={status}>{status}</option>)}
              </SelectField>
              <SearchInput value={search} onChange={setSearch} placeholder="搜索编号、标题、地区或版本…" label="搜索政策" />
            </div>
          }
        />

        {!policies.length ? (
          <EmptyState
            title="暂无政策文档"
            description={error ? '政策库接口读取失败。' : '初始化知识库后，将显示文档编号、版本、适用范围和原文片段。'}
            icon={<BookOpenCheck size={22} />}
          />
        ) : (
          <div className="table-scroll">
            <table className="data-table dense-table policy-table">
              <thead>
                <tr>
                  <th>文档编号 / 标题</th>
                  <th>版本</th>
                  <th>适用范围</th>
                  <th>生效窗口</th>
                  <th>状态</th>
                  <th>负责人 / 片段</th>
                  <th aria-label="展开原文" />
                </tr>
              </thead>
              <tbody>
                {filtered.map((policy, index) => {
                  const id = asString(
                    firstDefined(policy.doc_id, policy.document_id, policy.policy_id, policy.id, policy.code),
                    `policy-${index}`,
                  )
                  const title = asString(firstDefined(policy.title, policy.name, policy.document_title), '政策文档')
                  const version = asString(firstDefined(policy.version, policy.policy_version, policy.doc_version), '--')
                  const rowKey = `${id}::${version}::${index}`
                  const status = asString(firstDefined(policy.status, policy.state), 'published')
                  const regions = firstDefined(policy.regions, policy.region, policy.countries, policy.country)
                  const channels = firstDefined(policy.channels, policy.channel, policy.providers, policy.provider)
                  const currencies = firstDefined(policy.currencies, policy.currency)
                  const sections = policySections(policy)
                  const expanded = expandedId === rowKey
                  const content = asString(
                    firstDefined(policy.content, policy.text, policy.body, policy.summary, policy.excerpt),
                  )
                  const effectiveFrom = firstDefined(policy.effective_from, policy.effective_date, policy.valid_from, policy.effective_at)
                  const effectiveTo = firstDefined(policy.effective_to, policy.expires_at, policy.valid_to)
                  return (
                    <FragmentRow
                      key={rowKey}
                      policy={policy}
                      id={id}
                      title={title}
                      version={version}
                      status={status}
                      regions={regions}
                      channels={channels}
                      currencies={currencies}
                      sections={sections}
                      content={content}
                      effectiveFrom={effectiveFrom}
                      effectiveTo={effectiveTo}
                      expanded={expanded}
                      onToggle={() => setExpandedId(expanded ? '' : rowKey)}
                    />
                  )
                })}
                {filtered.length === 0 && (
                  <tr><td colSpan={7}><div className="table-empty">没有匹配当前筛选条件的政策文档。</div></td></tr>
                )}
              </tbody>
            </table>
          </div>
        )}
      </Panel>
    </div>
  )
}

function FragmentRow({
  policy,
  id,
  title,
  version,
  status,
  regions,
  channels,
  currencies,
  sections,
  content,
  effectiveFrom,
  effectiveTo,
  expanded,
  onToggle,
}: {
  policy: UnknownRecord
  id: string
  title: string
  version: string
  status: string
  regions: unknown
  channels: unknown
  currencies: unknown
  sections: UnknownRecord[]
  content: string
  effectiveFrom: unknown
  effectiveTo: unknown
  expanded: boolean
  onToggle: () => void
}) {
  const owner = asString(firstDefined(policy.owner, policy.responsible, policy.owner_name), '--')
  return (
    <>
      <tr className={`clickable-row${expanded ? ' is-selected' : ''}`} onClick={onToggle}>
        <td>
          <div className="table-primary">{title}</div>
          <div className="table-secondary mono">{id}</div>
        </td>
        <td><code>v{version.replace(/^v/i, '')}</code></td>
        <td>
          <div><Globe2 size={12} className="inline-icon" /> {listText(regions)}</div>
          <div className="table-secondary">渠道 {listText(channels)} · 币种 {listText(currencies)}</div>
        </td>
        <td>
          <div><CalendarRange size={12} className="inline-icon" /> {formatDate(effectiveFrom)}</div>
          <div className="table-secondary">至 {effectiveTo ? formatDate(effectiveTo) : '长期有效'}</div>
        </td>
        <td><StatusBadge status={status} /></td>
        <td>
          <div>{owner}</div>
          <div className="table-secondary">{sections.length ? `${sections.length} 个原文片段` : content ? '正文可查看' : '正文未返回'}</div>
        </td>
        <td className="align-right">
          <button
            type="button"
            className="icon-btn"
            aria-label={expanded ? `收起政策 ${title}` : `查看政策 ${title} 原文`}
            aria-expanded={expanded}
            onClick={(event) => {
              event.stopPropagation()
              onToggle()
            }}
          >
            <ChevronDown size={16} className={expanded ? 'rotate-180' : ''} />
          </button>
        </td>
      </tr>
      {expanded && (
        <tr className="expanded-row">
          <td colSpan={7}>
            <div className="policy-origin-panel">
              <div className="policy-origin-head">
                <div>
                  <span className="eyebrow">POLICY SOURCE</span>
                  <strong><FileText size={15} /> {id} · v{version.replace(/^v/i, '')} 原文与结构化范围</strong>
                </div>
                <span className="mini-chip"><Waypoints size={12} /> 发布前检索回归</span>
              </div>
              {sections.length > 0 ? (
                <div className="policy-section-list">
                  {sections.map((section, index) => {
                    const sectionId = asString(
                      firstDefined(section.section_id, section.id, section.clause, section.number, section.title),
                      `§${index + 1}`,
                    )
                    const sectionTitle = asString(firstDefined(section.title, section.heading, section.name), '')
                    const sectionText = asString(
                      firstDefined(section.content, section.text, section.body, section.excerpt),
                      '--',
                    )
                    return (
                      <div className="policy-section-item" key={`${sectionId}-${index}`}>
                        <div className="policy-section-label">
                          <code>{sectionId}</code>
                          {sectionTitle && <strong>{sectionTitle}</strong>}
                        </div>
                        <p>{sectionText}</p>
                      </div>
                    )
                  })}
                </div>
              ) : content ? (
                <pre className="policy-content-preview">{content}</pre>
              ) : (
                <p className="muted-copy">后端未返回该政策的正文片段；此处不生成或补写政策条款。</p>
              )}
              <dl className="policy-origin-meta">
                <KeyValue label="适用范围">{listText(regions)}</KeyValue>
                <KeyValue label="渠道">{listText(channels)}</KeyValue>
                <KeyValue label="币种">{listText(currencies)}</KeyValue>
                <KeyValue label="生效时间">{formatDate(effectiveFrom)}</KeyValue>
                <KeyValue label="失效时间">{effectiveTo ? formatDate(effectiveTo) : '长期有效'}</KeyValue>
                <KeyValue label="负责人">{owner}</KeyValue>
              </dl>
            </div>
          </td>
        </tr>
      )}
    </>
  )
}
