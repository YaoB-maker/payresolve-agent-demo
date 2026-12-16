param(
    [string]$Namespace = "payresolve",
    [int]$Port = 18000,
    [switch]$Apply,
    [string]$KindClusterName = "",
    [string]$RollbackImage = "payresolve-api:rollback-test"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\python.exe"

if ($Apply) {
    kubectl apply -f (Join-Path $root "deploy\k8s\namespace.yaml")
    if ($LASTEXITCODE -ne 0) { throw "Namespace creation failed" }
    & $python (Join-Path $root "scripts\create_k8s_tls_secret.py") --namespace $Namespace
    if ($LASTEXITCODE -ne 0) { throw "Secret creation failed" }
    kubectl apply -k (Join-Path $root "deploy\k8s")
    if ($LASTEXITCODE -ne 0) { throw "kubectl apply failed" }
    if ($KindClusterName) {
        docker tag payresolve-api:local $RollbackImage
        if ($LASTEXITCODE -ne 0) { throw "Rollback image tagging failed" }
        $kind = Join-Path $root ".tools\kind\kind.exe"
        & $kind load docker-image $RollbackImage --name $KindClusterName
        if ($LASTEXITCODE -ne 0) { throw "Rollback image load failed" }
    }
    kubectl -n $Namespace rollout status deployment/payresolve-api --timeout=180s
    if ($LASTEXITCODE -ne 0) { throw "API rollout did not become ready" }
    kubectl -n $Namespace rollout status deployment/payresolve-web --timeout=180s
    if ($LASTEXITCODE -ne 0) { throw "Web rollout did not become ready" }
}

$portForward = Start-Process -FilePath "kubectl" `
    -ArgumentList @("-n", $Namespace, "port-forward", "svc/payresolve-api", "${Port}:8000") `
    -WindowStyle Hidden -PassThru
try {
    Start-Sleep -Seconds 3
    & $python (Join-Path $root "scripts\smoke_api.py") --base-url "http://127.0.0.1:$Port"
    if ($LASTEXITCODE -ne 0) { throw "Kubernetes smoke failed" }

    $before = kubectl -n $Namespace get deployment payresolve-api -o jsonpath="{.spec.template.spec.containers[0].image}"
    if ($LASTEXITCODE -ne 0 -or -not $before) { throw "Could not read current API image" }
    kubectl -n $Namespace set image deployment/payresolve-api "api=$RollbackImage"
    if ($LASTEXITCODE -ne 0) { throw "Rollout trigger failed" }
    kubectl -n $Namespace rollout status deployment/payresolve-api --timeout=120s
    if ($LASTEXITCODE -ne 0) {
        kubectl -n $Namespace rollout undo deployment/payresolve-api
        throw "Rollout failed; rollback requested"
    }
    $during = kubectl -n $Namespace get deployment payresolve-api -o jsonpath="{.spec.template.spec.containers[0].image}"
    if ($during -ne $RollbackImage) { throw "Candidate image was not applied: $during" }
    kubectl -n $Namespace rollout history deployment/payresolve-api
    kubectl -n $Namespace rollout undo deployment/payresolve-api
    if ($LASTEXITCODE -ne 0) { throw "Rollback trigger failed" }
    kubectl -n $Namespace rollout status deployment/payresolve-api --timeout=120s
    if ($LASTEXITCODE -ne 0) { throw "Rollback rollout did not become ready" }
    $after = kubectl -n $Namespace get deployment payresolve-api -o jsonpath="{.spec.template.spec.containers[0].image}"
    if ($after -ne $before) { throw "Rollback image mismatch: expected $before, got $after" }
    $health = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 10
    if ($health.status -ne "ok") { throw "Health check after rollback failed" }
    Write-Output "rollout_candidate_image=$during"
    Write-Output "rollout_rollback_image=$after"
    kubectl -n $Namespace rollout history deployment/payresolve-api
} finally {
    if ($portForward -and -not $portForward.HasExited) {
        Stop-Process -Id $portForward.Id -Force -ErrorAction SilentlyContinue
    }
}
