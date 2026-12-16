# 项目 TODO

- 最后更新：2026-12-15（Asia/Shanghai）
- 需求基线：[需求规格说明书 v1.0](docs/需求规格说明书.md)，共 93 条唯一 FR
- 逐条状态：[需求追踪矩阵](docs/需求追踪矩阵.md)
- 当前结论：真实 Agnes 全量评测为 `failed`（任务 `37/90`、安全断言 `200/255`）；本地 Compose 已实跑；PostgreSQL 15 临时探针已验证不可变触发器与双进程退款锁定；后端 `107 passed`、浏览器最终 15/15 通过；本地 Kubernetes 仅完成静态验证，Kind 节点镜像不可得导致运行时未验证

规则：只有代码、界面、配置或文档真实完成并通过对应验证后，才勾选为 `[x]`。本地模拟、真实外部服务、CI 实跑和本地 Kubernetes 分开记录；复合任务无法整体闭环时拆成子项，避免用局部通过替代整体完成。

## A. 方案与工程基础

- [x] A1 技术方案、架构边界与需求 v1.0 对齐，并完成 93 条 FR 的逐项追踪（`2026-12-15`，[技术方案](docs/技术方案.md)、[需求追踪矩阵](docs/需求追踪矩阵.md)）
- [x] A2 后端工程骨架、配置、依赖锁定、健康检查与本地启动入口（后端测试与本地启动验证）
- [x] A3 数据库模型、迁移、种子数据、场景重置与 SQLite/PostgreSQL 兼容层（本地 SQLite 测试；Compose PostgreSQL 15 迁移重入见[本地 Docker Compose 验收记录](docs/本地DockerCompose验收记录.md)）
- [x] A4 本地账号、演示登录、四角色服务端 RBAC、会话与审计中间件（后端与浏览器 RBAC 流程）

## B. 支付与财务领域

- [x] B1a 案例状态机、工具权限和计划哈希（本地测试与浏览器流程）
- [x] B1b 审批哈希覆盖 `fee_minor`、`fee_bearer`、`quote_version`；任一变化使旧审批失效并拒绝执行（`test_approval_hash_covers_refund_fee_and_quote_version`）
- [x] B2a 订单、支付、退款、复式账本、额度占用与幂等强约束（本地模拟测试与 Compose API 冒烟）
- [x] B2b 账本/审计数据库级不可变与并发退款保护；SQLite/PostgreSQL 触发器均实测拦截 `UPDATE/DELETE`，两个独立进程并发争抢同一支付额度时仅一笔成功（[probe-result.json](artifacts/postgres/probe-result.json)、[PostgreSQL 验收记录](docs/PostgreSQL不可变与并发验收记录.md)）；多副本压力测试仍不在本轮范围
- [x] B3a 统一渠道契约、本地模拟器、五平台适配器与能力矩阵（本地契约测试）
- [ ] B3b Stripe、PayPal、Adyen、Airwallex、Checkout.com 真实 Sandbox（缺少凭据，未验证）
- [x] B4a Webhook 验签、事件去重、乱序保护、持久化、Outbox 与 Worker 补偿（本地模拟测试；Compose 队列 Drill 通过）
- [ ] B4b 严格异步队列解耦、完整退避调度与“渠道提交瞬间崩溃”真实故障注入
- [x] B5a 订阅计费、按比例计费、税费、账单快照与零税/免税路径（本地模拟测试与浏览器展示）
- [ ] B5b 续费失败后的更新方式、通知、暂停/取消完整链路，以及订阅/税费规则版本回放
- [x] B6a 支付编排预览、渠道健康、多币种结算、汇率/手续费/舍入与批次记录（本地模拟测试）
- [ ] B6b 跨境收单主体/商户/地区/卡组织统一关联，以及编排规则的完整版本回放
- [x] B7a 3DS/SCA 与拒付本地模拟生命周期、证据草稿、人工提交、won/lost 和账本对账
- [ ] B7b 完整交易速度/历史拒付风控评分、补证/通知/跨角色协作闭环
- [x] B8a 对账核心、差异分类、人工确认、补偿任务与账本调整；重复运行会复用同键 `open` 差异并把历史重复项标为 `superseded`，接口默认过滤这些记录（`test_reconciliation_reruns_reuse_open_issues`、[最终状态](artifacts/reconciliation/final-state.json)）
- [ ] B8b 续费/拒付/税费独立行项、完整手续费/汇率快照解释与差异单独立审计导出

## C. Agent、RAG 与评测

- [x] C1 版本化政策库、向量/关键词/结构化检索、引用与原文定位（本地 pgvector 与浏览器验证）
- [x] C2a 客户隔离长期记忆、敏感事实拒绝、查看/删除/重置与预算压缩保留关键状态（本地测试）
- [x] C2b 主案例 `cases.run_case()` 接入 `ContextAssembler`，返回预算、保留事实与政策引用；界面独立展示已确认事实及来源（`test_case_run_assembles_bounded_context_with_sources`、`03-main-case` 浏览器断言）
- [x] C3a Prompt、模型参数、规则、工具 Schema、知识库的版本管理、人工审批、对比、回滚与本地回归门禁
- [ ] C3b 真实 Agnes 通过发布门禁；当前 `eval_c7bf5fc240b4` 为 `failed`，见[真实模型评测报告](docs/真实模型评测报告.md)
- [x] C4a 多 Agent 分工、版本化交接、专家写隔离、冲突升级与父子 Span（本地测试与浏览器 Trace）
- [x] C4b 编排器与主案例均支持取消/总时长上限并降级转人工；主案例提供界面取消入口，且 `NEW` 状态降级会依次经过 `COLLECTING` 再进入 `MANUAL_REVIEW`（`test_case_run_can_be_cancelled_without_fake_stop`、`test_new_case_can_be_degraded_without_skipping_required_transitions`、`03-main-case` 取消用例）
- [x] C5a Demo Script、Agnes 真实模型网关与 Function Calling 路径，并完成一次全量真实评测和落盘报告
- [x] C5b Agnes 协调器 Schema 校验失败后自动修复一次，修复仍失败则如实降级；`test_invalid_coordinator_schema_is_repaired_once`、`test_failed_schema_repair_degrades_without_fake_success`（Demo Script 为确定性输出，不走模型修复）
- [x] C6 本地 MCP Server/Client 的发现、只读调用、鉴权失败、断连、超时与审计
- [x] C7 100 条黄金集、评测器、Demo Script 与真实 Agnes 分离报告；真实评测结果按失败如实记录
- [x] C8a Trace 八类根因、成本/延迟、告警展示、确认与父子 Span（本地测试与浏览器）
- [ ] C8b 自动阈值触发已接入 Worker，覆盖队列积压、死信、工具失败、延迟、成本、案例停滞与重复资金动作，支持去重、回落解决、审计和运行手册深链；真实外部通知仍未实现

## D. API 与界面

- [x] D1 场景、案例、对话、审批、执行与故障注入 API（后端测试、Compose 冒烟与浏览器）
- [x] D2 支付、订阅、税费、编排、拒付、结算与对账 API（后端测试与浏览器）
- [x] D3 评测、Prompt 对比、Trace、告警与发布运维 API（后端测试与浏览器）
- [x] D4 React + TypeScript 工程、视觉系统、登录与总览场景页（浏览器与截图）
- [x] D5 案例工作台、多 Agent、政策引用、审批和故障恢复交互（浏览器与截图）
- [x] D6 支付财务、订阅税费、拒付、五家渠道与对账交互（浏览器与截图）
- [x] D7 评测优化、Trace 告警、发布运维与四类行业场景入口交互（浏览器与截图；完整单场景生命周期仍按 B/C/I 项限制）

## E. 部署、测试与交付

- [x] E1 Docker Compose、PostgreSQL 15/pgvector 0.8.0、Redis、MinIO、API、Worker 与前端镜像（[本地 Docker Compose 验收记录](docs/本地DockerCompose验收记录.md)；MinIO 仅验证启动与健康，业务 API 未接入）
- [x] E2a 本地 Kubernetes 清单、探针、迁移 Job、灰度与回滚脚本，以及 Kustomize 静态渲染（[本地 Kubernetes 验收记录](docs/本地Kubernetes验收记录.md)、[static-validation.txt](artifacts/k8s/static-validation.txt)）
- [ ] E2b 本地 Kubernetes 集群真实部署、迁移 Job、探针、滚动升级和有效 revision 回滚；`kindest/node:v1.34.0` 节点镜像不可得，Kind 集群未创建
- [x] E3a CI workflow 定义、锁文件、本地质量检查脚本、镜像与配置静态检查通过；明确 `ci_local.ps1` 不是完整 CI/CD 替代
- [ ] E3b GitHub Actions 实际运行、云模板真实部署与云托管资源验证（当前目录不是 Git 仓库，且无真实云环境）
- [x] E4 领域不变量、API、故障恢复、RBAC、RAG、Agent、MCP、渠道与账本自动化测试（后端 12 个模块共 107 项，见矩阵 `FR-M05`）
- [x] E5 浏览器端到端全量验收与截图证据冻结（15/15 通过，见[浏览器验收记录](docs/浏览器验收记录.md)）
- [x] E6 实际运行真实 Agnes 全量评测并如实记录结果、延迟、Token 与成本口径（[真实模型评测报告](docs/真实模型评测报告.md)，`40/100`、`failed`）
- [x] E7a 本地 Docker Compose 集成验收：新镜像、Web 代理、pgvector、API 冒烟、迁移重入、备份恢复、队列 Drill 与重启恢复
- [ ] E7b 本地 Kubernetes 集成验收；实际尝试未取得节点镜像，集群未能创建，运行时保持“未验证”并按阻塞原因记录
- [x] E8a README、API/OpenAPI、英文运行手册、ADR、演示脚本、Trace/演练说明与[已知限制](docs/已知限制.md)已落盘
- [x] E8b 告警运行手册改为 `/runbook#<section>` 深链，新增 14 章运行手册页、SEV-1..4 分级与复盘模板，并完成浏览器跳转验证
- [x] E9 冻结浏览器最终证据后，复核 93 条 FR 状态、相对链接与全部交付口径（Kubernetes 阻塞已冻结）

## 当前状态

- 已完成：本地工程、主案例上下文预算与取消/超时降级、对账差异去重、PostgreSQL 15 临时探针校验、93 条追踪、真实 Agnes 评测如实记录、Compose 集成验收、浏览器 15/15 与最终文档一致性复核
- 尚待关闭：B/C 段仍标为未勾选的严格异步队列、订阅税费完整链路、拒付/风控完整闭环、告警外部通知、工具步骤与重试预算统一等实现边界
- 明确未验证：本地 Kubernetes 集群运行时、五家支付平台真实 Sandbox、真实云部署、GitHub Actions 实跑、真实 Agnes 发布门禁、真实 KMS/Vault、多副本压力测试与数据库管理员防篡改
- 当前整体证据边界见[已知限制](docs/已知限制.md)
