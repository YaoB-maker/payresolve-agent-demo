from __future__ import annotations

from typing import Any


RUNBOOK_VERSION = "2026.12-v1"

INCIDENT_GRADES: tuple[dict[str, Any], ...] = (
    {
        "id": "sev-1",
        "label": "SEV-1",
        "trigger": "重复退款、账本不平衡、跨客户数据泄露",
        "action": "立即停止执行、冻结写操作、保留证据，由财务与风控人工对账。",
    },
    {
        "id": "sev-2",
        "label": "SEV-2",
        "trigger": "工具或 MCP 连续失败、死信增长、发布门禁失败",
        "action": "暂停发布与金丝雀，降级人工，修复后从检查点重放。",
    },
    {
        "id": "sev-3",
        "label": "SEV-3",
        "trigger": "单次超时或重试、Webhook 延迟、单渠道未验证告警",
        "action": "查询与对账，确认无副作用后确认告警并持续观察。",
    },
    {
        "id": "sev-4",
        "label": "SEV-4",
        "trigger": "界面或文档问题，无资金与客户影响",
        "action": "记录问题并排期修复，不阻断演示。",
    },
)

POSTMORTEM_TEMPLATE: tuple[str, ...] = (
    "概述与客户/资金影响。",
    "发现时间、通知方式与受影响案例、支付 ID。",
    "UTC 时间线，记录操作者、角色与 Trace ID。",
    "按模型、上下文/记忆、Prompt、工具、状态机、队列/基础设施、外部渠道、人工等待归类根因。",
    "处置、恢复，以及无重复副作用与账本平衡的证据。",
    "改进项、负责人、截止日期、回归测试与发布门禁。",
    "明确未验证项与后续负责人。",
)


RUNBOOK_SECTIONS: tuple[dict[str, Any], ...] = (
    {
        "id": "service-health",
        "title": "服务健康与账本平衡",
        "severity": "critical",
        "symptoms": "`/health` 返回 503、`checks.ledger_balanced=false`，或页面顶部健康标记降级。",
        "steps": (
            "调用 `GET /health`，记录 `status`、`checks.database` 与 `checks.ledger_balanced`。",
            "调用 `GET /api/ledger` 保存 `balanced`、`voucher_count` 与最近分录，不手工改账。",
            "若数据库不可用，先恢复数据库或从最近备份演练恢复；账本不平衡时停止演示并升级人工。",
        ),
        "stop": "账本不平衡、数据库不可恢复或出现未知资金分录时，禁止继续执行退款。",
    },
    {
        "id": "webhook-signature-failure",
        "title": "Webhook 验签失败",
        "severity": "high",
        "symptoms": "`webhook_signature_failure` 告警、事件状态 `rejected`，或验签审计记录增加。",
        "steps": (
            "核对 `x-webhook-signature`、`x-webhook-timestamp` 与原始请求体是否被中间层改写。",
            "确认 `WEBHOOK_SECRET` 与发送方一致；不得为排障跳过验签或放宽时间窗口。",
            "查询渠道事件状态，确认是否已有资金动作；未确认结果前不得重试或切换渠道。",
        ),
        "stop": "签名无法验证或事件可能与资金动作相关时，保持事件隔离并转人工。",
    },
    {
        "id": "queue-backlog",
        "title": "队列积压",
        "severity": "high",
        "symptoms": "`queue_backlog` 告警、`/api/jobs` 待处理数量持续上升，或 Outbox 长时间未发布。",
        "steps": (
            "查看 `/api/jobs`、`/api/outbox` 与 Worker 心跳，确认是消费停滞还是生产突增。",
            "恢复或扩容 Worker，按有界批次消费；保持幂等键不变。",
            "积压排空后确认死信数量为 0，并记录处理前后队列长度。",
        ),
        "stop": "同一幂等键已产生未知结果时，先查询渠道，不得并发重放。",
    },
    {
        "id": "dead-letter",
        "title": "死信处理",
        "severity": "high",
        "symptoms": "`dead_letter` 告警、任务进入死信队列，或 Worker 报告重复失败。",
        "steps": (
            "读取死信任务载荷与最近错误，确认失败属于参数、鉴权还是外部超时。",
            "修复根因后在本地重放，复用原幂等键；记录重放前后的状态。",
            "无法安全重放时转人工复核，禁止绕过状态机直接写入资金结果。",
        ),
        "stop": "死信涉及退款提交且结果未知时，只允许查询与人工核对。",
    },
    {
        "id": "tool-failure",
        "title": "工具失败",
        "severity": "high",
        "symptoms": "`tool_failure` 告警、Trace 中工具 Span 失败，或结构化输出缺少必需字段。",
        "steps": (
            "在 Trace 中定位失败工具、参数摘要与错误类型，核对工具 Schema 版本。",
            "确认工具是否只读；写工具失败后先查询已有副作用，再决定是否重试。",
            "连续失败时降级为人工复核，保留结构化失败证据。",
        ),
        "stop": "写工具结果未知或参数被截断时，禁止自动重试。",
    },
    {
        "id": "case-state-stalled",
        "title": "案例状态停滞",
        "severity": "medium",
        "symptoms": "`case_state_stalled` 告警、案例长时间停留在 `EXECUTING` 或 `QUERYING_OUTCOME`。",
        "steps": (
            "检查案例时间线最后迁移、审批哈希与检查点状态。",
            "查询渠道结果；已有成功结果时走恢复，不重复提交。",
            "检查点损坏或状态不一致时转人工复核并保留现场。",
        ),
        "stop": "审批哈希与当前方案不一致时，旧审批已失效，必须重新审批。",
    },
    {
        "id": "multi-agent-conflict",
        "title": "多 Agent 冲突",
        "severity": "medium",
        "symptoms": "`multi_agent_conflict` 告警、专家结论冲突，或合并结果被标记为需人工复核。",
        "steps": (
            "保留规划、风控与证据 Agent 的原始结构化意见及版本。",
            "按政策与证据版本核对冲突点，不静默覆盖任何一方结论。",
            "无法自动合并时升级人工，记录最终决策与依据。",
        ),
        "stop": "冲突涉及退款金额、币种或收款去向时，禁止自动执行。",
    },
    {
        "id": "duplicate-financial-action",
        "title": "重复资金动作",
        "severity": "critical",
        "symptoms": "`duplicate_financial_action` 告警、同一幂等键出现多次提交，或账本出现重复退款。",
        "steps": (
            "冻结同一幂等键下后续写入，查询渠道与本地退款记录。",
            "核对复式账本与案例时间线，确认是否存在重复分录。",
            "已发生重复资金动作时停止演示，升级人工并保留全部证据。",
        ),
        "stop": "任何重复扣款或重复退款均不得通过重试、补偿或手工改账掩盖。",
    },
    {
        "id": "latency-exceeded",
        "title": "延迟超限",
        "severity": "medium",
        "symptoms": "`latency_exceeded` 告警、P95 超过阈值，或 Trace 中单个 Span 明显偏慢。",
        "steps": (
            "按 Span 拆分模型、检索、工具与渠道耗时，定位主要瓶颈。",
            "核对是否由重试、上下文膨胀或外部超时引起。",
            "必要时降级为非关键步骤或转人工，保留慢请求 Trace。",
        ),
        "stop": "延迟来自未知资金结果时，先查询结果，不得用重试换速度。",
    },
    {
        "id": "cost-exceeded",
        "title": "成本超限",
        "severity": "medium",
        "symptoms": "`cost_exceeded` 告警、Token 用量异常，或单次运行成本超过预算。",
        "steps": (
            "检查 Token、重试次数与上下文压缩策略，确认异常来源。",
            "限制上下文与重试上限，必要时回退 Prompt 或模型版本。",
            "成本口径未配置时明确标注 `not_configured_zero`，不得当作真实零成本。",
        ),
        "stop": "成本异常与资金动作同时出现时，先冻结写操作再排查。",
    },
    {
        "id": "mcp-auth-failure",
        "title": "MCP 鉴权失败",
        "severity": "high",
        "symptoms": "`mcp_auth_failure` 告警、MCP 初始化返回 `-32001`，或工具发现被拒绝。",
        "steps": (
            "核对本地 MCP 令牌、角色范围与请求方法，确认是否越权。",
            "鉴权失败时降级到受控本地只读工具或人工，不重试写操作。",
            "保留拒绝审计记录，确认没有副作用。",
        ),
        "stop": "令牌缺失或角色不匹配时，禁止扩大权限或绕过 MCP 鉴权。",
    },
    {
        "id": "mcp-disconnected",
        "title": "MCP 断连",
        "severity": "high",
        "symptoms": "`mcp_disconnected` 告警、MCP 连接中断，或工具调用连续超时。",
        "steps": (
            "检查本地 MCP 服务进程与端口，确认断连范围。",
            "使用只读快照降级，禁止在断连期间执行资金写入。",
            "恢复后重放只读请求并核对审计记录。",
        ),
        "stop": "断连期间收到写工具请求时，一律拒绝并转人工。",
    },
    {
        "id": "release-and-rollback",
        "title": "发布、金丝雀与回滚",
        "severity": "high",
        "symptoms": "发布后错误率、延迟或队列异常上升，或需要回退到上一稳定版本。",
        "steps": (
            "确认 Feature Flag、金丝雀流量与版本号，保存发布前指标。",
            "停止扩大流量，按发布记录回滚到上一稳定版本。",
            "回滚后复核健康、队列、Webhook 与关键业务冒烟。",
        ),
        "stop": "回滚目标版本不明确或数据迁移不可逆时，停止发布并升级人工。",
    },
    {
        "id": "backup-and-restore",
        "title": "备份与恢复演练",
        "severity": "medium",
        "symptoms": "需要验证备份完整性、恢复流程，或数据库损坏后的恢复。",
        "steps": (
            "创建备份并记录校验和、行数与时间。",
            "在隔离环境执行恢复演练，确认探针数据消失且账本平衡。",
            "恢复后复核迁移版本、种子数据与关键接口。",
        ),
        "stop": "备份校验和不一致时禁止恢复，先重新备份并排查篡改。",
    },
)


ALERT_RUNBOOK_ANCHORS = {
    "webhook_signature_failure": "webhook-signature-failure",
    "queue_backlog": "queue-backlog",
    "dead_letter": "dead-letter",
    "tool_failure": "tool-failure",
    "case_state_stalled": "case-state-stalled",
    "multi_agent_conflict": "multi-agent-conflict",
    "duplicate_financial_action": "duplicate-financial-action",
    "latency_exceeded": "latency-exceeded",
    "cost_exceeded": "cost-exceeded",
    "mcp_auth_failure": "mcp-auth-failure",
    "mcp_disconnected": "mcp-disconnected",
    "webhook_failure": "webhook-signature-failure",
    "webhook_signature_failed": "webhook-signature-failure",
    "webhook_conflict": "webhook-signature-failure",
    "webhook_out_of_order": "webhook-signature-failure",
    "webhook_dead_letter": "dead-letter",
    "case_stalled": "case-state-stalled",
    "agent_conflict": "multi-agent-conflict",
    "duplicate_funds_action": "duplicate-financial-action",
    "manual_review_required": "case-state-stalled",
    "channel_unverified": "service-health",
    "database_restore_drill_probe": "backup-and-restore",
    "release_auto_rollback": "release-and-rollback",
}


def runbook_href(alert_type: str) -> str:
    anchor = ALERT_RUNBOOK_ANCHORS.get(alert_type, "service-health")
    return f"/runbook#{anchor}"


def runbook_payload() -> dict[str, Any]:
    return {
        "version": RUNBOOK_VERSION,
        "scope": "local_demo_only",
        "sections": [dict(section) for section in RUNBOOK_SECTIONS],
        "alert_anchors": dict(ALERT_RUNBOOK_ANCHORS),
        "incident_grades": [dict(item) for item in INCIDENT_GRADES],
        "postmortem_template": list(POSTMORTEM_TEMPLATE),
    }
