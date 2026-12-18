# Troubleshooting Guide

## 1. Docker Desktop on Windows (WSL2) Not Running
- **Symptom**: `.\scripts\start.ps1` reports `Docker Engine is not running`.
- **Resolution**: Launch **Docker Desktop**, wait until the engine status turns green (`docker info`), and re-run `.\scripts\start.ps1`.

## 2. Port `3000`, `8080`, or `8090` Already in Use
- **Symptom**: `Bind for 127.0.0.1:3000 failed: port is already allocated`.
- **Resolution**: Check conflicting local servers (`Get-NetTCPConnection -LocalPort 3000,8080,8090`) and stop the conflicting process before running `docker compose up --build -d`.

## 3. Cleaning Up Dynamically Launched Replicas (`sdl-api-2` .. `sdl-api-5`)
- Replicas launched via the UI are created directly through the isolated `infrastructure-manager` via the Docker Engine API rather than static `docker-compose.yml` entries.
- Always use `.\scripts\stop.ps1` (or `.\scripts\reset.ps1` to also wipe `sdl_pgdata`), which automatically removes dynamic `com.sdl.project=customer-rating-lab` replicas before tearing down the `sdl-net` bridge network.

## 4. Understanding WSL2 Host CPU vs Windows Task Manager CPU
- On Windows with Docker Desktop, all containers share the **WSL2 Linux VM** (configured via `%USERPROFILE%\.wslconfig`).
- If WSL2 is assigned 4 cores on an 8-core laptop, **Host CPU = 100%** in the lab dashboard means all 4 cores allocated to the Docker Linux VM are saturated, even if Windows Task Manager shows ~50% total host CPU.

## 5. High `Dropped Scheduled` Count in Load Generator
- **Cause**: All `max_concurrency` client slots and the bounded arrival queue are occupied because backend latency grew high (Little's Law: $L = \lambda \times W$).
- **Resolution**: Either reduce backend latency (scale out API replicas / turn off experimental CPU burn) or raise `Max Concurrency` in **Section B** if testing deeper server queues.
