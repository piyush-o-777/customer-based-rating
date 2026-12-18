$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

Write-Host "[..] Removing all dynamic replicas and resetting lab volumes (including PostgreSQL data)..." -ForegroundColor Yellow
$dynamicContainers = docker ps -aq --filter "label=com.sdl.project=customer-rating-lab"
foreach ($cid in $dynamicContainers) {
    docker rm -f $cid 2>$null | Out-Null
}

docker compose down -v --remove-orphans
Write-Host "[OK] Full lab reset complete. Run .\scripts\start.ps1 to boot a clean environment." -ForegroundColor Green
