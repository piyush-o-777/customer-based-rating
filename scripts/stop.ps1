$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

Write-Host "[..] Stopping dynamically launched FastAPI replicas (api-2..api-N)..." -ForegroundColor Yellow
$dynamicContainers = docker ps -aq --filter "label=com.sdl.project=customer-rating-lab" --filter "label=com.sdl.role=rating-api"
foreach ($cid in $dynamicContainers) {
    $name = (docker inspect --format "{{.Name}}" $cid).TrimStart("/")
    if ($name -ne "sdl-api-1") {
        docker rm -f $cid | Out-Null
        Write-Host "     Removed dynamic replica $name" -ForegroundColor Gray
    }
}

Write-Host "[..] Stopping Docker Compose services..." -ForegroundColor Yellow
docker compose down --remove-orphans
Write-Host "[OK] System Design Lab stopped (PostgreSQL volume sdl_pgdata preserved)." -ForegroundColor Green
