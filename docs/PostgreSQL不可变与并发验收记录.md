# PostgreSQL 不可变与并发验收记录

## 1. 结论

2026-12-15 使用项目本地镜像 `payresolve-postgres:local`（PostgreSQL 15 + pgvector 0.8.0）启动临时实例，实际执行项目脚本 [postgres_immutability_probe.py](../scripts/postgres_immutability_probe.py)，结果为 `passed=true`：

- 项目安装的 4 个不可变触发器全部存在，其中 `ledger_entries` 2 个、`audit_events` 2 个。
- 对 `ledger_entries` 执行原始 SQL `UPDATE` 与 `DELETE` 均抛出 `ProgrammingError: immutable table`，探针记录保持 1 条。
- 两个独立 Python 进程同时对金额 10000 minor 的同一支付各申请 6000 minor 退款：仅一笔成功（`rf_c124c262a3d8ff`），另一笔被 `RefundLimitError` 拒绝；最终退款 1 笔、占用 6000 minor。

结果文件见 [probe-result.json](../artifacts/postgres/probe-result.json)。

## 2. 环境与复验方式

| 项目 | 值 |
| --- | --- |
| 日期 | 2026-12-15（Asia/Shanghai） |
| 数据库镜像 | `payresolve-postgres:local`（PostgreSQL 15 + pgvector 0.8.0） |
| 临时容器 | `payresolve-pg-probe`，宿主机端口 `25432`，数据库 `payresolve_probe` |
| 数据库 URL 类型 | `postgresql+psycopg` |
| 探针脚本 | [postgres_immutability_probe.py](../scripts/postgres_immutability_probe.py) |
| 结果文件 | [probe-result.json](../artifacts/postgres/probe-result.json) |

复验入口：

```powershell
$env:PROBE_DATABASE_URL = "postgresql+psycopg://<user>:<password>@127.0.0.1:25432/payresolve_probe"
.\.venv\Scripts\python.exe scripts\postgres_immutability_probe.py `
  --database-url $env:PROBE_DATABASE_URL `
  --concurrency
```

临时容器验证完成后已删除，结果文件保留。

## 3. 不可变约束

脚本调用应用自身的 `install_immutability_guards(engine)`，安装并报告以下保护：

- `trg_ledger_entries_no_update`
- `trg_ledger_entries_no_delete`
- `trg_audit_events_no_update`
- `trg_audit_events_no_delete`

随后脚本向 `ledger_entries` 插入 1 条探针记录，并分别尝试 `UPDATE` 和 `DELETE`。两次操作都被数据库触发器拒绝，错误首行为 `ProgrammingError: (psycopg.errors.RaiseException) immutable table`；最终记录数仍为 1。

本次原始 SQL 写入探针只对 `ledger_entries` 执行了 `UPDATE/DELETE`；`audit_events` 的 2 个触发器确认已安装。SQLite 侧另有自动化测试覆盖账本与审计不可变约束。

## 4. 跨进程并发退款

脚本先创建金额 10000 minor 的探针支付，再同时启动两个独立 Python 进程，各调用一次 `create_refund(..., amount_minor=6000)`。两个进程由同一时间点起跑，共享 PostgreSQL 数据库：

| 进程结果 | 内容 |
| --- | --- |
| 成功进程 | `{"result":"ok","id":"rf_c124c262a3d8ff","replay":false}` |
| 被拒绝进程 | `RefundLimitError: 退款金额 6000 超过可退额度 4000` |
| 最终数据库状态 | `refund_count=1`、`reserved_minor=6000`、`payment_amount_minor=10000` |

这说明 PostgreSQL 行锁与额度占用在本次双进程争抢中只放行了一笔退款，没有超退。

## 5. 证据边界

- 本记录证明临时 PostgreSQL 15 实例上的触发器、单表原始 SQL 拒绝与双进程退款争抢，不等同多副本压力测试、长稳测试或生产集群容量验证。
- `ledger_entries` 不可变验证不等同 WORM、数据库管理员防篡改或外部不可变审计存储证明。
- 探针只在本地临时实例运行，不代表真实云托管数据库、备份恢复策略或生产级密钥管理已验证。
