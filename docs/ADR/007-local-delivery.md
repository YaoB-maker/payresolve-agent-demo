# ADR-007：本地 Compose、Kubernetes 与 CI/CD 交付

- 状态：已采纳
- 日期：2026-12-14

## 决策

交付以下可复现运行形态：

- Docker Compose：PostgreSQL/pgvector、Redis、MinIO、迁移任务、API、Worker 和 Nginx 前端，使用独立项目名与端口。
- 本地 Kubernetes：交付 Deployment、Migration Job、Service、Ingress、探针、PDB、HPA、ConfigMap/Secret 引用和滚动更新清单；本轮 Kustomize 渲染与脚本检查通过，但节点镜像不可得导致 Kind 集群未创建，运行时部署、探针、升级和回滚未验证，详见[本地 Kubernetes 验收记录](../本地Kubernetes验收记录.md)。Ingress/TLS 与 HPA 还需要对应的集群控制器，静态渲染或仅 port-forward 不等同于这些控制器已运行。
- CI/CD：GitHub Actions 工作流定义静态检查、测试、前端构建、安全扫描、镜像构建、Compose/Kind 冒烟与本地部署/回滚步骤，但尚未在 GitHub 上实际运行。`scripts/ci_local.ps1` 默认只执行 Python compile、后端测试、前端 typecheck/build、secret scan、Compose config 和 Kustomize 渲染；`-WithE2E` 额外运行 Playwright，`-WithCompose` 额外构建/启动 Compose 并执行 smoke，不等价于完整的发布与回滚流水线。
- 云部署：只交付参数化配置模板与说明，并标记“未在真实云验证”；不申请公网地址、域名或证书。

## 影响

- 部署验收只在真实运行过后标记通过。
- 本地 Kubernetes 证据必须区分静态清单/脚本检查与真实集群预演；本轮只有静态验证，不写成集群已运行、生产或云上线。
