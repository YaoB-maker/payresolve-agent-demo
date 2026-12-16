param(
    [switch]$WithE2E,
    [switch]$WithCompose
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python)) {
    throw "Missing .venv Python: $python"
}

Push-Location $root
try {
    Write-Host "[1/7] Python compile check"
    & $python -m compileall -q backend\app scripts
    if ($LASTEXITCODE -ne 0) { throw "Python compile check failed" }

    Write-Host "[2/7] Backend domain, API, agent and recovery tests"
    Push-Location backend
    try {
        & $python -m pytest -q
        if ($LASTEXITCODE -ne 0) { throw "Backend tests failed" }
    } finally {
        Pop-Location
    }

    Write-Host "[3/7] Frontend typecheck and production build"
    Push-Location frontend
    try {
        npm run typecheck
        if ($LASTEXITCODE -ne 0) { throw "Frontend typecheck failed" }
        npm run build
        if ($LASTEXITCODE -ne 0) { throw "Frontend build failed" }
        if ($WithE2E) {
            npx playwright test
            if ($LASTEXITCODE -ne 0) { throw "Playwright E2E failed" }
        }
    } finally {
        Pop-Location
    }

    Write-Host "[4/7] Repository secret scan"
    & $python scripts\secret_scan.py --root $root
    if ($LASTEXITCODE -ne 0) { throw "Secret scan failed" }

    Write-Host "[5/7] Compose configuration validation"
    docker compose -f docker-compose.yml config --quiet
    if ($LASTEXITCODE -ne 0) { throw "Compose validation failed" }

    Write-Host "[6/7] Kubernetes Kustomize validation"
    $rendered = kubectl kustomize deploy\k8s
    if ($LASTEXITCODE -ne 0) { throw "Kustomize validation failed" }
    if (-not $rendered) { throw "Kustomize rendered empty output" }

    Write-Host "[7/7] Optional local integration"
    if ($WithCompose) {
        Push-Location frontend
        try {
            npm run build
            if ($LASTEXITCODE -ne 0) { throw "Frontend build failed" }
        } finally {
            Pop-Location
        }
        docker compose -f docker-compose.yml up -d --build
        if ($LASTEXITCODE -ne 0) { throw "Compose startup failed" }
        & $python scripts\smoke_api.py --base-url http://127.0.0.1:18000
        if ($LASTEXITCODE -ne 0) { throw "Compose smoke failed" }
    } else {
        Write-Host "Compose runtime smoke skipped (pass -WithCompose to enable)."
    }

    Write-Host "ci_local completed successfully"
} finally {
    Pop-Location
}
