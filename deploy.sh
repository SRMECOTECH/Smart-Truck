#!/usr/bin/env bash
# ============================================================================
# Deploy (or roll back) Smart-Truck on the VM. Run in the folder holding the
# transferred bundle + docker-compose.yml + .env.deploy.example:
#
#     ./deploy.sh                                   # newest bundle in this folder
#     ./deploy.sh --file smart-truck-f98747c.tar.gz # a specific bundle
#     ./deploy.sh --tag a1b2c3d                     # ROLLBACK to an already-loaded tag
#     ./deploy.sh --clean-db                        # upgrade an old VM: WIPE the data,
#                                                   # rebuild the schema, reload history
#
# --clean-db options:
#     --keep-geofences    keep hand-made geofences (everything else is wiped)
#     --history-days N    days of history to reload afterwards (default 44, 0 = none)
#     --yes               don't ask to type the database name
# The wipe backs up the old database first (backups/pre_clean_*.sql.gz in the
# st_backups volume, never rotated out). See DEPLOY.md section 7.
#
# Before switching versions it backs up the database (if the stack is up), then
# starts the new images and waits for health. The previous images stay loaded,
# so rolling back is `./deploy.sh --tag <previous>` (+ restore the backup if a
# migration must be undone - see DEPLOY.md).
#
# Prereqs on the VM: docker + docker compose, MySQL running (see DEPLOY.md for
# the MySQL settings). First run creates .env from the template and stops.
# ============================================================================
set -euo pipefail
cd "$(dirname "$0")"

TARFILE=""
TAG=""
CLEAN_DB=0
KEEP_GEOFENCES=0
HISTORY_DAYS=44
YES=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --file) TARFILE="${2:?--file needs a path}"; shift 2 ;;
    --tag)  TAG="${2:?--tag needs a value}"; shift 2 ;;
    --clean-db) CLEAN_DB=1; shift ;;
    --keep-geofences) KEEP_GEOFENCES=1; shift ;;
    --history-days) HISTORY_DAYS="${2:?--history-days needs a number}"; shift 2 ;;
    --yes) YES=1; shift ;;
    -h|--help)  grep '^#' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown arg: $1" >&2; exit 2 ;;
  esac
done

command -v docker >/dev/null || { echo "ERROR: docker not installed." >&2; exit 1; }
if docker compose version >/dev/null 2>&1; then COMPOSE=(docker compose)
elif command -v docker-compose >/dev/null 2>&1; then COMPOSE=(docker-compose)
else echo "ERROR: docker compose not available." >&2; exit 1; fi

# 1. Config guard ------------------------------------------------------------
if [[ ! -f .env ]]; then
  [[ -f .env.deploy.example ]] || { echo "ERROR: no .env and no .env.deploy.example." >&2; exit 1; }
  cp .env.deploy.example .env
  echo "Created .env from the template. EDIT IT (DB_*, TMS_*, ADMIN_ALLOW_CIDRS, GROQ_API_KEY), then re-run."
  exit 1
fi
grep -q '^DB_PASSWORD=CHANGE_ME' .env && { echo "ERROR: DB_PASSWORD is still CHANGE_ME in .env." >&2; exit 1; }
grep -qE '^TMS_AUTH_KEY=.+' .env || echo "WARNING: TMS_AUTH_KEY is empty - the ETL cannot log in to eTrans."

# What THIS server's compose file runs. A VM may run the backend alone (its
# frontend elsewhere, MySQL on another docker network); checks, health and the
# printed URLs follow the services that are actually here.
CONFIG="$("${COMPOSE[@]}" config 2>/dev/null)" \
  || { echo "ERROR: docker compose config failed - check docker-compose.yml and .env." >&2; exit 1; }
SERVICES="$("${COMPOSE[@]}" config --services 2>/dev/null || true)"
has_service() { grep -qx "$1" <<<"$SERVICES"; }
has_service backend || { echo "ERROR: docker-compose.yml has no 'backend' service." >&2; exit 1; }
if has_service frontend; then
  grep -qE '^ADMIN_ALLOW_CIDRS=.+' .env || echo "NOTE: ADMIN_ALLOW_CIDRS is empty - ETL/admin screens work only from this VM."
fi
if has_service chatbot; then
  grep -qE '^GROQ_API_KEY=.+' .env || echo "WARNING: GROQ_API_KEY is empty - the chatbot cannot answer."
fi
# Production settings an older .env (or a hand-made compose file) may lack.
grep -qE '^ +ENV: production$' <<<"$CONFIG" \
  || echo "WARNING: ENV is not 'production' - API docs (/docs, /openapi.json) are served. Add ENV=production to .env."
grep -qE '^ +TMS_GPS_BATCH_SIZE: ' <<<"$CONFIG" \
  || echo "WARNING: TMS_GPS_BATCH_SIZE is not set - it defaults to 200 trips per GPS batch, which exhausted a 16 GB box. Add TMS_GPS_BATCH_SIZE=25 to .env."
grep -qE '^ +host_ip: 127\.0\.0\.1$' <<<"$CONFIG" \
  || echo "WARNING: the backend port is published on all interfaces: anyone reaching it skips the nginx admin allowlist (ETL stop/replay, purge, migrate). Bind it to 127.0.0.1 or block it in the firewall."

# 2. Images -------------------------------------------------------------------
if [[ -z "$TAG" ]]; then
  if [[ -z "$TARFILE" ]]; then
    TARFILE="$(ls -t dist/smart-truck-*.tar.gz smart-truck-*.tar.gz dist/smart_truck-*.tar.gz smart_truck-*.tar.gz \
               2>/dev/null | head -n1 || true)"
  fi
  [[ -n "$TARFILE" && -f "$TARFILE" ]] || { echo "ERROR: no bundle found (pass --file)." >&2; exit 1; }
  TAG="$(basename "$TARFILE" .tar.gz)"; TAG="${TAG#smart-truck-}"; TAG="${TAG#smart_truck-}"
  echo "==> Loading images ($TAG) from $TARFILE"
  docker load -i "$TARFILE"
fi
# Every image the compose file will start must exist for this tag (a
# backend-only bundle is fine where only the backend runs).
IMAGES="$(IMAGE_TAG="$TAG" "${COMPOSE[@]}" config --images 2>/dev/null || echo "smart-truck-backend:${TAG}")"
MISSING=()
for img in $IMAGES; do docker image inspect "$img" >/dev/null 2>&1 || MISSING+=("$img"); done
if [[ ${#MISSING[@]} -gt 0 ]]; then
  echo "ERROR: not loaded: ${MISSING[*]}" >&2
  echo "  The bundle must contain every service in docker-compose.yml: $(echo $SERVICES)" >&2
  exit 1
fi
PREV="$(grep -E '^IMAGE_TAG=' .env | cut -d= -f2 || true)"

DB_NAME="$(grep -E '^DB_NAME=' .env | cut -d= -f2 | tr -d '[:space:]' || true)"; DB_NAME="${DB_NAME:-smart_truck}"
if [[ "$CLEAN_DB" == 1 && "$YES" != 1 ]]; then
  echo ""
  echo "!! --clean-db DELETES ALL DATA in database '${DB_NAME}' and reloads it from eTrans."
  echo "   (A backup is taken first.) Type the database name to continue:"
  read -r ANSWER
  [[ "$ANSWER" == "$DB_NAME" ]] || { echo "Aborted." >&2; exit 1; }
fi

# 3. Backup before switching (only if the stack is running) -------------------
# With --clean-db the clean step makes its own backup using the NEW image, so an
# old backend that lacks run_backup cannot block the upgrade.
if [[ "$CLEAN_DB" != 1 ]] && "${COMPOSE[@]}" ps --status running --services 2>/dev/null | grep -qx backend; then
  echo "==> Backing up the database before deploying"
  "${COMPOSE[@]}" exec -T backend python -c \
    "from backend.app.services.db_maintenance import run_backup; print(run_backup())" \
    || { echo "ERROR: pre-deploy backup failed - not deploying. Fix it or back up manually." >&2; exit 1; }
fi

# 4. Switch -------------------------------------------------------------------
if grep -qE '^IMAGE_TAG=' .env; then sed -i "s/^IMAGE_TAG=.*/IMAGE_TAG=${TAG}/" .env
else echo "IMAGE_TAG=${TAG}" >> .env; fi

# The backend runs as uid 10001; volumes created by an older image that ran as
# root stay root-owned (docker only sets ownership on an EMPTY volume), so
# backups/uploads/logs would fail with "permission denied". Idempotent.
echo "==> Fixing volume ownership for the app user"
"${COMPOSE[@]}" run --rm --no-deps -T --user 0 --entrypoint chown backend \
  -R 10001:10001 /app/uploads /app/backups /app/logs /app/ml_models

if [[ "$CLEAN_DB" == 1 ]]; then
  echo "==> Stopping the old stack"
  "${COMPOSE[@]}" stop || true
  echo "==> Wiping '${DB_NAME}' and rebuilding the schema with ${TAG}"
  CLEAN_ARGS=(--yes --confirm-db "$DB_NAME")
  [[ "$KEEP_GEOFENCES" == 1 ]] && CLEAN_ARGS+=(--keep-geofences)
  "${COMPOSE[@]}" run --rm --no-deps -T backend python scripts/clean_database.py "${CLEAN_ARGS[@]}" || {
    echo "ERROR: clean step failed. The stack is stopped." >&2
    echo "  If it refused because of open sessions, stop the old app and re-run ./deploy.sh --clean-db." >&2
    echo "  To go back: ./deploy.sh --tag ${PREV:-<previous-tag>} (restore backups/pre_clean_*.sql.gz if tables were dropped)." >&2
    exit 1
  }
fi

echo "==> Starting ${TAG} (previous: ${PREV:-none})"
"${COMPOSE[@]}" up -d --remove-orphans
"${COMPOSE[@]}" ps

# 5. Health -------------------------------------------------------------------
# The backend's own port first: it is published on every layout (loopback or
# all interfaces), whereas :WEB_PORT only answers where this compose file runs
# the frontend.
port_of() { local v; v="$(grep -E "^$1=" .env | tail -n1 | cut -d= -f2 | cut -d'#' -f1 | tr -d '[:space:]')"; echo "${v:-$2}"; }
BACKEND_PORT="$(port_of BACKEND_PORT 8090)"
WEB_PORT="$(port_of WEB_PORT 8080)"
HEALTH_URLS=("http://127.0.0.1:${BACKEND_PORT}/health")
has_service frontend && HEALTH_URLS+=("http://127.0.0.1:${WEB_PORT}/health")
echo "==> Waiting for health: ${HEALTH_URLS[*]}"
for i in $(seq 1 60); do
  ok=1
  for u in "${HEALTH_URLS[@]}"; do curl -fsS "$u" >/dev/null 2>&1 || ok=0; done
  if [[ $ok == 1 ]]; then
    echo "healthy."
    echo ""
    if has_service frontend; then
      echo "Dashboard:    http://<VM-IP>:${WEB_PORT}"
      echo "ETL Monitor:  http://<VM-IP>:${WEB_PORT}/etl-monitor   (admin IPs)"
      has_service chatbot && echo "Chatbot:      http://<VM-IP>:${WEB_PORT}/chat/"
      echo "Data status:  http://<VM-IP>:${WEB_PORT}/api/v1/health/data"
    else
      echo "Data status:  curl -s http://127.0.0.1:${BACKEND_PORT}/api/v1/health/data"
      echo "ETL feeds:    curl -s http://127.0.0.1:${BACKEND_PORT}/api/v1/tta/sync/etl/overview"
    fi
    # Which feeds will load (local is on by default since 2026-10-23; the ETL
    # Monitor or its API switches either feed on or off).
    "${COMPOSE[@]}" exec -T backend python - <<'PY' 2>/dev/null || true
import json, urllib.request as u
d = json.load(u.urlopen("http://localhost:8090/api/v1/tta/sync/etl/overview", timeout=10))
print("Feeds:        " + ", ".join(
    f"{k} {'paused' if v['paused'] else 'on' if v['enabled'] else 'off'}" for k, v in d["feeds"].items()))
PY
    echo "Rollback:     ./deploy.sh --tag ${PREV:-<previous-tag>}"
    if [[ "$CLEAN_DB" == 1 && "$HISTORY_DAYS" -gt 0 ]]; then
      echo ""
      echo "==> Loading ${HISTORY_DAYS} days of history in the background (takes hours, resumable)"
      nohup "${COMPOSE[@]}" exec -T backend \
        python -m backend.app.services.initial_load --days "$HISTORY_DAYS" > initial_load.log 2>&1 &
      echo "Progress:     tail -f initial_load.log"
      echo "Status:       ${COMPOSE[*]} exec backend python -m backend.app.services.initial_load --status"
      echo "If it stops, run the same command again; it continues from the next day."
    fi
    exit 0
  fi
  sleep 3
done
echo "ERROR: not healthy in time. Logs: ${COMPOSE[*]} logs backend$(has_service frontend && echo ' frontend')" >&2
echo "Rollback: ./deploy.sh --tag ${PREV:-<previous-tag>}" >&2
exit 1
