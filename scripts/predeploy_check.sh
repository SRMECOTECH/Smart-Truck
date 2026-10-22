#!/usr/bin/env bash
# ============================================================================
# Release gate - run before ./build.sh. Stops at the first failure.
#
#   ./scripts/predeploy_check.sh            # tests + frontend + compose config
#   ./scripts/predeploy_check.sh --images   # also build the three images
#
# 1. Backend tests WITHOUT a database: DB_HOST points at a closed port, so the
#    conftest skips every test that needs MySQL and only the pure ones run.
#    (The DB-backed tests write to whatever DB .env names - never point them
#    at production.)
# 2. Frontend: type-check (tsconfig.app.json - the root tsconfig checks nothing)
#    and a production build with the ML pages off, exactly as the image builds it.
# 3. docker compose config: the compose file + .env.deploy.example parse.
# ============================================================================
set -euo pipefail
cd "$(dirname "$0")/.."

IMAGES=0
[[ "${1:-}" == "--images" ]] && IMAGES=1

PY="${PYTHON:-}"
if [[ -z "$PY" ]]; then
  for c in .venv/Scripts/python.exe .venv/bin/python venv/Scripts/python.exe venv/bin/python python3 python; do
    if [[ -x "$c" ]] || command -v "$c" >/dev/null 2>&1; then PY="$c"; break; fi
  done
fi

step() { echo; echo "==> $*"; }

step "Backend tests (no database)"
DB_HOST=127.0.0.1 DB_PORT=1 TMS_SYNC_ENABLED=0 TMS_LOCAL_SYNC_ENABLED=0 \
  "$PY" -m pytest backend/app/tests -q -p no:cacheprovider

step "Python byte-compile (backend, config, scripts, MCP)"
"$PY" -m compileall -q backend config scripts MCP/smart-truck-servers MCP/smart-truck-client \
  -x '(\.venv|__pycache__|node_modules)' >/dev/null

step "Frontend type-check + production build (VITE_ENABLE_ML=0)"
(
  cd frontend
  [[ -d node_modules ]] || npm ci
  npx tsc --noEmit -p tsconfig.app.json
  VITE_ENABLE_ML=0 npx vite build --outDir "$(mktemp -d)" --emptyOutDir >/dev/null
)

if command -v docker >/dev/null 2>&1; then
  step "docker compose config (with the deploy template as .env)"
  TMP_ENV="$(mktemp)"
  cp .env.deploy.example "$TMP_ENV"
  docker compose --env-file "$TMP_ENV" -f docker-compose.yml config -q
  rm -f "$TMP_ENV"
  if [[ $IMAGES -eq 1 ]]; then
    step "Image builds"
    docker build -q -f docker/Dockerfile.backend  -t smart-truck-backend:gate  .
    docker build -q -f docker/Dockerfile.frontend -t smart-truck-frontend:gate --build-arg VITE_ENABLE_ML=0 .
    docker build -q -f docker/Dockerfile.chatbot  -t smart-truck-chatbot:gate  .
    # The same tests INSIDE the image: only requirements.txt is installed there,
    # so a package the dev venv happens to have (scipy, 2026-10-22) fails here
    # instead of on the VM.
    step "Backend tests inside the image (production packages only)"
    docker run --rm -e DB_HOST=127.0.0.1 -e DB_PORT=1 -e TMS_SYNC_ENABLED=0 -e TMS_LOCAL_SYNC_ENABLED=0 \
      smart-truck-backend:gate sh -c \
      'pip install --user -q --disable-pip-version-check pytest httpx && python -m pytest backend/app/tests -q -p no:cacheprovider'
  fi
else
  echo "(docker not found - skipped compose config and image builds)"
fi

echo
echo "GATE PASSED"
