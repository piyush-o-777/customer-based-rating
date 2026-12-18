$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host " System Design Lab — Customer Rating Service (Startup)" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan

# 1. Check prerequisites
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw "Docker CLI is not installed or not in PATH."
}

$prevEap = $ErrorActionPreference
$ErrorActionPreference = "Continue"
$dockerVersion = (& docker info --format "{{.ServerVersion}}" 2>$null)
$dockerExit = $LASTEXITCODE
$ErrorActionPreference = $prevEap
if ($dockerExit -ne 0 -or -not $dockerVersion) {
    throw "Docker Engine is not running. Please start Docker Desktop and re-run .\scripts\start.ps1."
}
Write-Host "[OK] Docker Engine detected (v$dockerVersion)" -ForegroundColor Green

# 2. Ensure .env exists from .env.example if not customized
if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    Write-Host "[OK] Initialized .env from .env.example" -ForegroundColor Green
}

# 3. Validate docker compose configuration
docker compose config -q
Write-Host "[OK] Docker Compose configuration validated" -ForegroundColor Green

# 4. Build and launch stack
Write-Host "[..] Building images and starting PostgreSQL, api-1, HAProxy, Load Generator, Control Plane, and Dashboard..." -ForegroundColor Yellow
docker compose up --build -d

# 5. Wait for Control Plane, HAProxy, and initial FastAPI instance readiness
$deadline = (Get-Date).AddSeconds(90)
$ready = $false
while ((Get-Date) -lt $deadline) {
    try {
        $health = Invoke-RestMethod -Uri "http://localhost:8090/health" -TimeoutSec 2
        $lbReady = Invoke-RestMethod -Uri "http://localhost:8080/health/ready" -TimeoutSec 2
        if ($health.status -eq "OK" -and $lbReady.ready -eq $true) {
            $ready = $true
            break
        }
    } catch {
        Start-Sleep -Seconds 2
    }
}

if (-not $ready) {
    Write-Warning "Timed out waiting for full readiness check. Inspect container status with 'docker compose ps'."
} else {
    Write-Host "[OK] PostgreSQL, HAProxy, Control Plane, and api-1 are HEALTHY and READY!" -ForegroundColor Green
}

Write-Host ""
Write-Host "Operations Dashboard : http://localhost:3000" -ForegroundColor Cyan
Write-Host "HAProxy Rating LB    : http://localhost:8080/api/v1/ratings" -ForegroundColor Gray
Write-Host "Control Plane API    : http://localhost:8090/control/status" -ForegroundColor Gray
Write-Host ""
