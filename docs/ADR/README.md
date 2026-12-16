# 架构决策记录

本目录记录 PayResolve Agent 的关键技术取舍。所有决策均服务于 `docs/需求规格说明书.md` v1.0；若实现与文档不一致，以可复现测试结果和最终验收记录为准。

| ADR | 决策 | 状态 |
| --- | --- | --- |
| [001](001-backend-and-persistence.md) | FastAPI、SQLAlchemy 与 PostgreSQL 优先、SQLite 快速模式 | 已采纳 |
| [002](002-agent-framework.md) | 采用 LangGraph 组织主工作流与多 Agent 协作 | 已采纳 |
| [003](003-rag-and-versioning.md) | 混合检索、强制引用与版本化回归门禁 | 已采纳 |
| [004](004-model-gateway.md) | Demo Script 与 Agnes 原生 Function Calling 双模式隔离 | 已采纳 |
| [005](005-money-safety.md) | 确定性资金规则、只追加账本与审批版本绑定 | 已采纳 |
| [006](006-payment-providers.md) | 统一渠道契约、本地模拟器和真实 Sandbox 边界 | 已采纳 |
| [007](007-local-delivery.md) | Docker Compose、本地 Kubernetes 与可复现 CI/CD | 已采纳 |
