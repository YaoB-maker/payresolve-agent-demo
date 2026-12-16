# ADR-001：FastAPI、SQLAlchemy 与双数据库运行模式

- 状态：已采纳
- 日期：2026-12-14

## 背景

岗位要求覆盖 Python 后端、REST、PostgreSQL 或 MySQL、Redis 和消息队列。Demo 既要支持无需外部依赖的本地演示，也要验证接近部署形态的持久化链路。

## 决策

后端采用 Python 3.12 + FastAPI + Pydantic + SQLAlchemy 2。容器化与接近部署形态使用 PostgreSQL 15 与 pgvector；快速演示和自动化测试默认使用 SQLite。领域层只使用 ORM 和参数化查询，不依赖特定数据库方言，金额一律以最小货币单位整数保存。

Redis 用于任务队列与计时能力；本地快速模式使用数据库持久化 Outbox/任务表作为可恢复兜底，Compose 与 Kubernetes 模式启用数据库持久化任务队列。MinIO 提供 S3 兼容对象存储验收面。

## 影响

- 快速模式启动成本低，适合 CI 和演示准备。
- PostgreSQL 模式覆盖扩展、JSONB 风格序列化数据和 pgvector 检索路径。
- 数据库兼容由测试矩阵验证；不能仅凭 SQLite 测试宣称 PostgreSQL 部署已通过。
