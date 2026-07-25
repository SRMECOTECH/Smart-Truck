#!/usr/bin/env bash
# ============================================================================
# Deploy Smart-Truck on the VM. Run in the folder holding the transferred
# tar + docker-compose.yml + .env.deploy.example:
#
#     ./deploy.sh                          # load newest bundle, start backend+frontend
#     ./deploy.sh --file smart-truck-v1.2.0.tar.gz
#     ./deploy.sh --with-ml                # also start the ML service (needs the ml image)
#
# Prereqs on the VM: docker + docker compose, and MySQL already running.
# First run: it creates .env from the template and stops so you can set the DB
# password — edit .env, then run ./deploy.sh again.
# ============================================================================
set -euo pipefail
cd "$(dirname "$0")"

TARFILE=""
WITH_ML=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --file)     TARFILE="${2:?--file needs a path}"; shift 2 ;;
    --with-ml)  WITH_ML=1; shift ;;
    -h|--help)  grep '^#' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown arg: $1" >&2; exit 2 ;;
  esac
done

command -v docker >/dev/null || { echo "ERROR: docker not installed." >&2; exit 1; }
# docker compose v2 (plugin) preferred; fall back to legacy docker-compose.
if docker compose version >/dev/null 2>&1; then COMPOSE=(docker compose)
elif command -v docker-compose >/dev/null 2>&1; then COMPOSE=(docker-compose)
else echo "ERROR: docker compose not available." >&2; exit 1; fi

# 1. First-run config guard -------------------------------------------------
if [[ ! -f .env ]]; then
  if [[ -f .env.deploy.example ]]; then
    cp .env.deploy.example .env
    echo "Created .env from template. EDIT IT (set DB_PASSWORD and DB_HOST), then re-run ./deploy.sh"
    exit 1
  fi
  echo "ERROR: no .env and no .env.deploy.example to copy from." >&2; exit 1
fi
if grep -q '^DB_PASSWORD=CHANGE_ME' .env; then
  echo "ERROR: DB_PASSWORD is still CHANGE_ME in .env — set your real MySQL password first." >&2
  exit 1
fi

# 2. Load the image bundle --------------------------------------------------
if [[ -z "$TARFILE" ]]; then
  TARFILE="$(ls -t dist/smart-truck-*.tar.gz smart-truck-*.tar.gz 2>/dev/null | head -n1 || true)"
fi
[[ -n "$TARFILE" && -f "$TARFILE" ]] || { echo "ERROR: no image tar found (pass --file <tar.gz>)." >&2; exit 1; }
echo "==> Loading images from $TARFILE"
docker load -i "$TARFILE"

# 3. Bring the stack up ------------------------------------------------------
PROFILE_ARGS=()
[[ "$WITH_ML" == "1" ]] && PROFILE_ARGS=(--profile ml)

echo "==> Starting containers"
"${COMPOSE[@]}" "${PROFILE_ARGS[@]}" up -d --remove-orphans

echo "==> Status"
"${COMPOSE[@]}" ps

# 4. Wait for the backend to answer -----------------------------------------
BACKEND_PORT="$(grep -E '^BACKEND_PORT=' .env | cut -d= -f2 | tr -d '[:space:]')"; BACKEND_PORT="${BACKEND_PORT:-8090}"
WEB_PORT="$(grep -E '^WEB_PORT=' .env | cut -d= -f2 | tr -d '[:space:]')"; WEB_PORT="${WEB_PORT:-8080}"
echo "==> Waiting for backend health on :$BACKEND_PORT"
for i in $(seq 1 30); do
  if curl -fsS "http://localhost:${BACKEND_PORT}/health" >/dev/null 2>&1; then
    echo "backend healthy."
    echo ""
    echo "Dashboard:  http://<VM-IP>:${WEB_PORT}"
    echo "API:        http://<VM-IP>:${BACKEND_PORT}/api/v1   (docs: /docs)"
    echo "If data endpoints 503: MySQL isn't reachable — check DB_HOST/DB_PASSWORD in .env."
    exit 0
  fi
  sleep 2
done
echo "WARNING: backend didn't pass /health in time. Check logs:  ${COMPOSE[*]} logs backend"
exit 1
