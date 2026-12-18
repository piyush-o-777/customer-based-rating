#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

for cid in $(docker ps -aq --filter "label=com.sdl.project=customer-rating-lab" --filter "label=com.sdl.role=rating-api"); do
  cname="$(docker inspect --format '{{.Name}}' "$cid" | sed 's#^/##')"
  if [[ "$cname" != "sdl-api-1" ]]; then
    docker rm -f "$cid" >/dev/null 2>&1 || true
  fi
done

docker compose down --remove-orphans
echo "System Design Lab stopped."
