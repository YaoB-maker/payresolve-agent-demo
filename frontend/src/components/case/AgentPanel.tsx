import {
  AlertTriangle,
  Bot,
  Boxes,
  Braces,
  CheckCircle2,
  CircleDot,
  Clock3,
  GitBranch,
  Network,
  PlugZap,
  ShieldAlert,
  Sparkles,
  Waypoints,
  Workflow,
} from 'lucide-react'
import { asNumber, asRecord, asString, firstDefined, isRecord, type CaseDetail, type UnknownRecord } from '../../types'
import { formatDuration, formatUsdCost } from '../../format'
import { EmptyState, StatusBadge } from '../ui'
import { agentName, agentRole, agentSummary, planHash, planVersion, policyField, timelineFields } from './caseHelpers'

function agentKind(agent: UnknownRecord): string {
  return policyField(
    agent,
    ['kind', 'agent_type', 'type', 'specialty', 'role_code', 'name', 'agent_name', 'agent'],
    'agent',
  ).toLowerCase()
}

function isCoordinator(agent: UnknownRecord): boolean {
  const kind = agentKind(agent)
  return /coordinator|orchestrat|supervisor|协调|主/.test(kind) || agent.is_coordinator === true
}

function agentFailure(agent: UnknownRecord): boolean {
  const status = asString(firstDefined(agent.status, agent.state)).toLowerCase()
  return /failed|error|timeout|degraded|blocked/.test(status) || agent.error !== undefined
}

function agentConflict(agent: UnknownRecord): boolean {
  const status = asString(firstDefined(agent.status, agent.state)).toLowerCase()
  return agent.conflict === true || status === 'conflict' || agent.has_conflict === true
}

function toolCalls(agent: UnknownRecord): UnknownRecord[] {
  const direct = firstDefined(agent.tool_calls, agent.calls, agent.tools_used, agent.mcp_calls)
  if (Array.isArray(direct)) return direct.map((item) => (isRecord(item) ? item : { name: asString(item) }))
  if (Array.isArray(agent.tools)) return agent.tools.map((item) => (isRecord(item) ? item : { name: asString(item) }))
  return []
}

function renderMergeValue(value: unknown): { text: string; fields: { label: string; value: unknown }[] } {
  if (typeof value === 'string') return { text: value, fields: [] }
  if (!isRecord(value)) return { text: '', fields: [] }
  const preferredKeys = [
    ['summary', '合并摘要'],
    ['conclusion', '最终结论'],
    ['decision', '合并决策'],
    ['recommended_action', '建议动作'],
    ['reason', '处理说明'],
    ['conflict_resolution', '冲突处理'],
  ]
  const fields: { label: string; value: unknown }[] = []
  for (const [key, label] of preferredKeys) {
    if (value[key] !== undefined && value[key] !== null && value[key] !== '') fields.push({ label, value: value[key] })
  }
  for (const [key, fieldValue] of Object.entries(value)) {
    if (fields.some((field) => field.label === key) || preferredKeys.some(([preferred]) => preferred === key)) continue
    if (['agents', 'conflicts', 'errors'].includes(key)) continue
    if (fieldValue !== undefined && fieldValue !== null && fieldValue !== '') {
      fields.push({ label: key.replace(/[_-]+/g, ' '), value: fieldValue })
    }
  }
  return { text: '', fields }
}

function stringifyField(value: unknown): string {
  if (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean') return String(value)
  if (Array.isArray(value)) return value.map((entry) => stringifyField(entry)).join('；')
  if (isRecord(value)) {
    return asString(firstDefined(value.label, value.description, value.summary, value.reason, JSON.stringify(value)))
  }
  return '--'
}

export function AgentPanel({ caseData }: { caseData: CaseDetail }) {
  const raw = caseData.raw
  const agents = caseData.agents
  const coordinator =
    agents.find(isCoordinator) ??
    agents.find((agent) => agent.parent_id === null || agent.parent_id === undefined) ??
    null
  const experts = coordinator ? agents.filter((agent) => agent !== coordinator) : agents

  const mergeCandidate = firstDefined(
    raw.merge_result,
    raw.merged_result,
    raw.coordination_result,
    raw.agent_merge,
    raw.coordination,
    raw.result,
  )
  const merge = renderMergeValue(mergeCandidate)
  const conflictsRaw = firstDefined(raw.conflicts, asRecord(raw.coordination).conflicts)
  const conflicts = Array.isArray(conflictsRaw) ? conflictsRaw : conflictsRaw ? [conflictsRaw] : []
  const agentNamedConflicts = agents.filter(agentConflict)
  const failedAgents = agents.filter(agentFailure)
  const mcpCalls = Array.isArray(raw.mcp_calls)
    ? raw.mcp_calls
    : Array.isArray(asRecord(raw.mcp).calls)
      ? (asRecord(raw.mcp).calls as unknown[])
      : []
  const rootAgent =
    asString(firstDefined(raw.root_agent, raw.coordinator_agent, asRecord(raw.trace).root_agent)) ||
    (coordinator ? agentName(coordinator) : 'Coordinator Agent')

  return (
    <div className="agent-panel">
      {caseData.plan.length > 0 && (
        <div className="section-block plan-section">
          <div className="subsection-head">
            <div>
              <div className="eyebrow">EXECUTION PLAN</div>
              <h3>可审计执行计划</h3>
            </div>
            <span className="count-pill">{caseData.plan.length} 步</span>
          </div>
          <div className="plan-list">
            {caseData.plan.map((step, index) => {
              const fields = timelineFields(step)
              const tool = policyField(step, ['tool', 'tool_name', 'node', 'action', 'step_name', 'name'], '')
              const result = policyField(step, ['result_summary', 'output_summary', 'summary', 'output', 'message'], '')
              const duration = firstDefined(step.duration_ms, step.latency_ms, step.elapsed_ms)
              const retries = asNumber(firstDefined(step.retry_count, step.retries, step.attempts), 0)
              return (
                <div className="plan-step" key={asString(step.id, `plan-${index}`)}>
                  <div className="plan-rail">
                    <span className="plan-node">{index + 1}</span>
                    {index < caseData.plan.length - 1 && <span className="plan-line" />}
                  </div>
                  <div className="plan-step-body">
                    <div className="plan-step-head">
                      <div>
                        <strong>{policyField(step, ['title', 'name', 'step_name', 'label', 'objective'], fields.title || `步骤 ${index + 1}`)}</strong>
                        {tool && <code className="tool-tag">{tool}</code>}
                      </div>
                      <StatusBadge status={firstDefined(step.status, step.state, step.result, 'completed')} subtle />
                    </div>
                    {(fields.detail || result) && <p>{fields.detail || result}</p>}
                    {(duration !== undefined || retries > 0) && (
                      <div className="plan-meta">
                        {duration !== undefined && <span><Clock3 size={12} /> {formatDuration(duration)}</span>}
                        {retries > 0 && <span>重试 {retries} 次</span>}
                      </div>
                    )}
                  </div>
                </div>
              )
            })}
          </div>
          <div className="plan-policy-note">
            界面只展示结构化目标、工具结果与状态，不展示模型私有思维链。
          </div>
        </div>
      )}

      <div className="section-block">
        <div className="subsection-head">
          <div>
            <div className="eyebrow">MULTI-AGENT ROUTING</div>
            <h3>多 Agent 分工与父子关系</h3>
          </div>
          <span className="count-pill">{agents.length} 个角色</span>
        </div>

        {(failedAgents.length > 0 || agentNamedConflicts.length > 0 || conflicts.length > 0) && (
          <div className="agent-alert-stack">
            {failedAgents.length > 0 && (
              <div className="inline-notice tone-danger">
                <ShieldAlert size={17} />
                <div>
                  <strong>子 Agent 异常隔离</strong>
                  <p>{failedAgents.map((agent) => `${agentName(agent)}：${asString(firstDefined(agent.error, agent.error_message, agent.status), '执行失败')}`).join('；')}</p>
                </div>
              </div>
            )}
            {(agentNamedConflicts.length > 0 || conflicts.length > 0) && (
              <div className="inline-notice tone-warning">
                <AlertTriangle size={17} />
                <div>
                  <strong>专家结论冲突，未静默覆盖</strong>
                  <p>
                    {conflicts.length > 0
                      ? conflicts.map((item) => stringifyField(item)).join('；')
                      : `${agentNamedConflicts.map(agentName).join('、')} 存在意见冲突，已升级人工或交由确定性规则处理。`}
                  </p>
                </div>
              </div>
            )}
          </div>
        )}

        {agents.length === 0 ? (
          <EmptyState
            title="暂无多 Agent 执行记录"
            description="运行案例后，将显示协调 Agent、证据/政策 Agent 与风险/对账 Agent 的委派和合并结果。"
            icon={<Network size={22} />}
          />
        ) : (
          <div className="agent-tree">
            <div className="agent-root">
              <div className="agent-root-icon"><Bot size={18} /></div>
              <div>
                <span className="eyebrow">ROOT / COORDINATION</span>
                <strong>{rootAgent}</strong>
                <p>持有主状态与写操作入口，只负责分派、合并和审批门禁。</p>
              </div>
              <StatusBadge
                status={firstDefined(coordinator?.status, coordinator?.state, raw.coordination_status, 'RUNNING')}
                subtle
              />
            </div>

            {coordinator && (
              <AgentCard agent={coordinator} isRoot={false} emphasized />
            )}

            <div className="agent-connector" aria-hidden="true">
              <span />
              <GitBranch size={17} />
              <span />
            </div>

            <div className="agent-expert-grid">
              {(coordinator ? experts : agents).map((agent, index) => (
                <AgentCard agent={agent} key={asString(agent.id, `agent-${index}`)} />
              ))}
            </div>
          </div>
        )}
      </div>

      <div className="section-block">
        <div className="subsection-head">
          <div>
            <div className="eyebrow">DETERMINISTIC MERGE</div>
            <h3>合并结果与工具记录</h3>
          </div>
          <div className="merge-badges">
            {planVersion(caseData) && <span className="mini-chip">方案 v{planVersion(caseData)}</span>}
            {planHash(caseData) && <span className="mini-chip mono">{planHash(caseData).slice(0, 10)}</span>}
          </div>
        </div>

        {merge.text || merge.fields.length > 0 ? (
          <div className="merge-card">
            <div className="merge-card-head">
              <span><Workflow size={16} /> 协调 Agent 合并输出</span>
              <StatusBadge status="completed" label="已合并" subtle />
            </div>
            {merge.text && <p>{merge.text}</p>}
            {merge.fields.length > 0 && (
              <dl className="merge-fields">
                {merge.fields.map((field) => (
                  <div key={field.label}>
                    <dt>{field.label}</dt>
                    <dd>{stringifyField(field.value)}</dd>
                  </div>
                ))}
              </dl>
            )}
          </div>
        ) : (
          <EmptyState
            title="尚未返回合并结果"
            description="专家结果汇总后将在此显示确定性合并结论与冲突处理状态。"
            icon={<Boxes size={21} />}
          />
        )}

        <div className="tool-ledger">
          <div className="tool-ledger-head">
            <span><PlugZap size={15} /> MCP / 工具调用审计</span>
            <span className="count-pill">{mcpCalls.length || agents.reduce((total, agent) => total + toolCalls(agent).length, 0)} 次</span>
          </div>
          {mcpCalls.length > 0 ? (
            <div className="tool-call-list">
              {mcpCalls.map((call, index) => {
                const record = asRecord(call)
                return (
                  <div className="tool-call-row" key={asString(record.id, `mcp-${index}`)}>
                    <Braces size={14} />
                    <code>{policyField(record, ['tool', 'name', 'method', 'tool_name'], 'mcp.call')}</code>
                    <span className="tool-call-summary">
                      {policyField(record, ['summary', 'output_summary', 'result', 'error'], '已记录')}
                    </span>
                    <StatusBadge status={firstDefined(record.status, record.result, 'completed')} subtle />
                  </div>
                )
              })}
            </div>
          ) : (
            <div className="tool-ledger-empty">
              当前案例未返回独立 MCP 调用明细；各 Agent 使用的工具见上方卡片。
            </div>
          )}
        </div>
      </div>
    </div>
  )
}

function AgentCard({
  agent,
  emphasized = false,
}: {
  agent: UnknownRecord
  isRoot?: boolean
  emphasized?: boolean
}) {
  const name = agentName(agent)
  const role = agentRole(agent)
  const calls = toolCalls(agent)
  const status = firstDefined(agent.status, agent.state, 'completed')
  const duration = firstDefined(agent.duration_ms, agent.latency_ms, agent.elapsed_ms)
  const tokens = firstDefined(agent.total_tokens, agent.tokens, agent.token_count)
  const cost = firstDefined(agent.estimated_cost_usd, agent.cost_usd, agent.cost)
  const input = agentSummary(agent, 'input')
  const output = agentSummary(agent, 'output')
  const failure = agentFailure(agent)
  const conflict = agentConflict(agent)
  const parent = policyField(agent, ['parent_agent', 'parent_name', 'delegated_by'], '协调 Agent')
  const version = policyField(agent, ['prompt_version', 'schema_version', 'version'])
  const delegation = policyField(agent, ['delegation_id', 'run_id', 'id', 'agent_run_id'])

  return (
    <article className={`agent-card${emphasized ? ' is-emphasized' : ''}${failure ? ' is-failed' : ''}${conflict ? ' is-conflict' : ''}`}>
      <div className="agent-card-head">
        <div className="agent-identity">
          <span className={`agent-avatar${failure ? ' is-danger' : conflict ? ' is-warning' : ''}`}>
            {failure ? <ShieldAlert size={17} /> : conflict ? <AlertTriangle size={17} /> : <Sparkles size={17} />}
          </span>
          <div>
            <strong>{name}</strong>
            <span>{role}</span>
          </div>
        </div>
        <StatusBadge status={status} subtle />
      </div>

      <div className="agent-delegation">
        <span><Waypoints size={12} /> 委派自 {parent}</span>
        {delegation && <code>{delegation}</code>}
        {version && <span>Schema {version}</span>}
      </div>

      {(input || output) && (
        <div className="agent-io">
          {input && (
            <div>
              <span>输入摘要</span>
              <p>{input}</p>
            </div>
          )}
          {output && (
            <div>
              <span>输出摘要</span>
              <p>{output}</p>
            </div>
          )}
        </div>
      )}

      {calls.length > 0 && (
        <div className="agent-tools">
          {calls.slice(0, 6).map((call, index) => {
            const toolName = policyField(call, ['tool_name', 'name', 'tool', 'method'], 'tool')
            const callStatus = firstDefined(call.status, call.result, 'ok')
            return (
              <span className="agent-tool-chip" key={`${toolName}-${index}`}>
                <CircleDot size={11} />
                <code>{toolName}</code>
                <StatusBadge status={callStatus} subtle dot={false} />
              </span>
            )
          })}
          {calls.length > 6 && <span className="mini-chip">+{calls.length - 6}</span>}
        </div>
      )}

      <div className="agent-card-foot">
        {duration !== undefined && <span><Clock3 size={12} /> {formatDuration(duration)}</span>}
        {tokens !== undefined && <span>{asNumber(tokens).toLocaleString('zh-CN')} tokens</span>}
        {cost !== undefined && <span>{formatUsdCost(cost)}</span>}
        {failure && <span className="agent-fail-label"><AlertTriangle size={12} /> 已隔离并降级</span>}
        {conflict && <span className="agent-conflict-label"><AlertTriangle size={12} /> 结论冲突</span>}
        {!failure && !conflict && Boolean(status) && /success|complete|ok|done/.test(asString(status).toLowerCase()) && (
          <span className="agent-ok-label"><CheckCircle2 size={12} /> 结构化返回</span>
        )}
      </div>
    </article>
  )
}
