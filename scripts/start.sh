#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

command -v docker >/dev/null 2>&1 || { echo "Docker CLI not found"; exit 1; }
docker info >/dev/null 2>&1 || { echo "Docker daemon is not running"; exit 1; }

if [[ ! -f .env ]]; then
  cp .env.example .env
fi

docker compose config -q
docker compose up --build -d

echo "Waiting for Control Plane and api-1 readiness via HAProxy..."
for _ in {1..45}; do
  if curl -fsS http://localhost:8090/health >/dev/null 2>&1 && \
     curl -fsS http://localhost:8080/health/ready >/dev/null 2>&1; then
    echo "Environment READY -> Dashboard: http://localhost:3000"
    exit 0
  fi
  sleep 2
done

echo "Warning: readiness timed out; check 'docker compose ps'" >&2
exit 1
