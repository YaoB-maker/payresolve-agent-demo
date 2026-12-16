# 本地 Kubernetes 验收记录

- 日期：2026-12-15（Asia/Shanghai）
- 工具：`kubectl v1.36.1`、`kind v0.30.0`、Kustomize `v5.8.1`
- 结论：**静态清单与 Kustomize 渲染通过；真实本地集群部署、迁移 Job、探针、滚动升级与有效回滚未验证。** 本轮未能取得 `kindest/node:v1.34.0` 节点镜像，因此没有创建 Kind 集群，也没有用静态渲染替代运行时证据。

## 1. 已完成的静态验证

执行：

```powershell
kubectl kustomize deploy\k8s
```

- 渲染成功，共 598 行，包含 Namespace、API/Worker/Web Deployment、依赖服务、PVC、Service、Ingress、HPA、PDB 与迁移 Job。
- API 和 Worker Pod 模板已设置 `fsGroup: 10001`，用于挂载 UID/GID `10001` 的持久卷。
- 渲染结果保存于 `artifacts/k8s/rendered.yaml`，校验摘要保存于 `artifacts/k8s/static-validation.txt`。
- `.github/workflows/ci.yml` 可被 YAML 解析器读取；`scripts/k8s_smoke.ps1` 与 `scripts/create_k8s_tls_secret.py` 通过 Python/PowerShell 语法检查。

## 2. 本轮修复的真实部署阻塞

静态审计与脚本检查发现并修复了以下问题，避免脚本看似存在但集群内无法启动或无法证明回滚：

1. `deploy/k8s` 工作负载引用 `payresolve-secrets`，但原启动流程只创建 TLS Secret。`scripts/create_k8s_tls_secret.py` 现同时生成本地随机 `payresolve-secrets`（`SESSION_SECRET`、`AGNES_API_KEY=""`、MinIO 本地凭据），已存在时不覆盖；脚本和 CI 均先创建 Namespace 与 Secret，再应用 Kustomize。
2. Nginx 的 `/api/`、`/mcp`、`/health` 原指向不存在的 Service `api`。三处现统一为 `payresolve-api:8000`，Compose 为 `api` 服务提供同名网络别名；该 Compose 代理路径已在本地实跑。
3. API/Worker 挂载持久卷缺 `fsGroup: 10001`，新 PVC 可能导致 `/app/data` 不可写；现已在 Pod 模板补齐。
4. 原“回滚测试”把当前镜像再次设置为同一个镜像字符串，不会产生新 revision。`scripts/k8s_smoke.ps1` 和 CI 现加载独立 tag `payresolve-api:rollback-test`，升级后核对镜像，再执行 `rollout undo` 并核对恢复镜像与 `/health`。

这些修复只通过了静态与脚本检查；由于节点镜像不可得，尚未在真实 Pod 中执行。

## 3. 运行时未验证原因

实际尝试了以下获取官方节点镜像的路径：

- `docker pull --platform linux/amd64 kindest/node:v1.34.0`：长期无进展后取消。
- Docker Desktop 已配置的镜像源及 `docker.1ms.run`：仅出现 Pulling fs layer，下载速度无法在可接受时间内完成；`docker.xuanyuan.me` 返回免费节点繁忙，`docker.m.daocloud.io` TLS 握手超时。
- 直连 `registry-1.docker.io` 超时；通过主机代理下载 `crane` 探测镜像时速度不足，无法完成约 1 GB 的节点镜像。

因此以下项目保持**未验证**：

- Kind 集群创建与节点 Ready；
- Postgres/Redis/MinIO/API/Worker/Web Pod 启动、PVC 绑定、迁移 Job 完成及 ready/liveness 探针；
- 通过 port-forward 或 Ingress 访问服务；
- 不同镜像 tag 的滚动升级、revision、健康检查和 `rollout undo`；
- Ingress/TLS 控制器、metrics-server、HPA 与真实流量金丝雀。

## 4. 取得节点镜像后的复验入口

将官方 `kindest/node:v1.34.0` 导入本地 Docker 后，按以下顺序执行即可补齐运行时证据：

```powershell
$kind = ".tools\kind\kind.exe"
& $kind create cluster --name payresolve-local --image <本地节点镜像引用>
docker tag payresolve-demo-api:latest payresolve-api:local
docker tag payresolve-demo-web:local payresolve-web:local
& $kind load docker-image payresolve-postgres:local --name payresolve-local
& $kind load docker-image payresolve-api:local --name payresolve-local
& $kind load docker-image payresolve-web:local --name payresolve-local
& $kind load docker-image redis:7-alpine --name payresolve-local
& $kind load docker-image minio/minio:latest --name payresolve-local
.\scripts\k8s_smoke.ps1 -Apply -KindClusterName payresolve-local
```

当前明确边界：本地 Kubernetes 清单和修复后的验证脚本已交付，但本轮**没有实际集群运行结果**；真实支付 Sandbox、真实云部署和真实 KMS/Vault 同样未验证。
