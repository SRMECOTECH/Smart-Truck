# Smart-Truck — production runbook (single VM, Docker, MySQL on the same VM)

Images are built on the dev machine, shipped as one tar, loaded on the VM and run
with docker compose against the VM's own MySQL. The database starts empty; the
ETL fills it from eTrans.

## What runs

| Service    | Image                   | Port                          | Notes |
|------------|-------------------------|-------------------------------|-------|
| `frontend` | `smart-truck-frontend`  | `WEB_PORT` (8080), **public** | nginx: the dashboards, `/api` → backend, `/chat/` → chatbot |
| `backend`  | `smart-truck-backend`   | `127.0.0.1:8090` (VM only)    | FastAPI + the scheduler (both syncs, nightly purge, nightly backup) |
| `chatbot`  | `smart-truck-chatbot`   | none (via nginx `/chat/`)     | Streamlit + Groq + the read-only MCP backend server |

ML pages and AI narratives are not in this release (built with `VITE_ENABLE_ML=0`).

### Security model in this release (accepted risk)
There is **no login and no HTTPS**. Anyone with the URL can read every dashboard,
and traffic is clear text. This was the owner's decision on 2026-10-20 for go-live.
What protects the data:
- nginx lets the public do **GET only**. Any write (POST/PUT/DELETE) and the admin
  screens (`/api/v1/tta/sync/*`, `/api/v1/migrate/*`, `/api/v1/tta/maintenance/*`)
  work only from `ADMIN_ALLOW_CIDRS` (and the VM itself). Everyone else gets 403.
- `/docs` and `/openapi.json` are off (`ENV=production`). `/api` is rate limited (20 req/s per IP).
- The backend port is bound to the VM's loopback. Only 8080 is opened in the firewall.

The next step after go-live should be login + HTTPS (a domain + Let's Encrypt), or
restricting 8080 to the customer's IP ranges in the firewall.

---

## 1. Prepare the VM (once)

**MySQL settings.** The default 128 MB buffer pool makes GPS ingest crawl. Copy
`docker/mysql/smarttruck.cnf` to `/etc/mysql/conf.d/` (native MySQL) or mount it
into the MySQL container at `/etc/mysql/conf.d/smarttruck.cnf`, then restart MySQL.
It sets a 6 GB buffer pool, IST time zone and 3-day binlog expiry for a 16 GB VM.
Check it took:
```sql
SELECT @@innodb_buffer_pool_size/1024/1024/1024 AS pool_gb, @@time_zone;
```

**Database, user and schema.** Copy `docker/mysql/smart_truck_schema.sql` to the
VM, replace `CHANGE_ME` with a strong password (the same one goes in `.env` as
`DB_PASSWORD`), then:
```bash
mysql -u root -p < smart_truck_schema.sql
```
It creates the `smart_truck` database, the `smarttruck`@`'%'` user (with
BINLOG_ADMIN for the nightly binlog trim), all 50 tables, one view and the seed
rows. It is safe to re-run, and never drops or deletes. The backend applies the
same migrations on start (`AUTO_MIGRATE=1`), so the script is optional but lets
you check the schema before the first deploy.
`'%'` is needed because the container connects from the docker bridge, not
localhost. MySQL itself should not be reachable from outside the VM.

**Firewall.** Open 8080 (and SSH). Keep 3306 and 8090 closed to the outside.

**How the containers reach MySQL.**
- (A) MySQL listens on the host's 3306 (native install, or a container publishing
  3306): keep `DB_HOST=host.docker.internal`. Compose already maps it to the host.
  MySQL must listen on more than 127.0.0.1 (`bind-address = 0.0.0.0`, firewalled).
- (B) MySQL runs in a container on its own docker network and does not publish
  3306: add that network to `docker-compose.yml` as an `external` network, attach
  `backend` to it, and set `DB_HOST=<mysql container name>`.

**Disk.** Plan on roughly 60 GB for MySQL in the first months. Raw GPS pings are
kept 30 days, then archived to `.jsonl.gz` (kept 90 days) and deleted. Daily
backups are kept 14 deep. Both live in the `st_backups` volume.

## 2. Build (dev machine, Git Bash / WSL / Linux)

```bash
./scripts/predeploy_check.sh     # release gate: tests, type-check, build, compose config
./build.sh                       # tags images with the git commit, e.g. f98747c
```
Build from a clean, committed tree (build.sh warns if it is not), so the tag
really identifies the code. Output: `dist/smart-truck-<tag>.tar.gz`.

Map tiles are baked in at build time: export `VITE_MAP_TILE_URL` /
`VITE_MAP_TILE_ATTRIBUTION` before `./build.sh` to use a keyed provider. Empty
means public OpenStreetMap, which is fine for light use only.

## 3. First deploy

```bash
scp dist/smart-truck-<tag>.tar.gz docker-compose.yml deploy.sh .env.deploy.example \
    user@<VM>:/opt/smart-truck/
ssh user@<VM>
cd /opt/smart-truck && chmod +x deploy.sh
./deploy.sh          # first run creates .env from the template and stops
nano .env            # DB_PASSWORD, TMS_USERNAME, TMS_AUTH_KEY, GROQ_API_KEY, ADMIN_ALLOW_CIDRS
./deploy.sh          # loads the images, starts the stack, waits for /health
```
On first start the backend creates the schema (`AUTO_MIGRATE=1`). If one
migration file fails, the rest still run and the status page shows
`schema: partial` with the file and error.

Both schedules start on their own (`TMS_SYNC_ENABLED=1`, `TMS_LOCAL_SYNC_ENABLED=1`).
From then on they move forward from "now"; history comes from the initial load.

## 4. Initial load (history)

Route Analysis compares the window against the 30 days before it, so it needs
44 days of history (30 + the 14-day window). Load it day by day, oldest first,
zonal then local:
```bash
nohup docker compose exec -T backend \
  python -m backend.app.services.initial_load --days 44 > initial_load.log 2>&1 &
tail -f initial_load.log
docker compose exec backend python -m backend.app.services.initial_load --status
```
- It takes hours (GPS for every trip comes from eTrans). The scheduled syncs keep
  running in between days, so today's data appears while history fills in.
- It is resumable. If the SSH session, the container or the VM restarts, run the
  same command again and it continues from the next day. Re-running a day is safe.
- Don't change `.env` while it runs: `docker compose up -d` after an `.env` edit
  recreates the backend, which stops the load (re-run the command to resume).
- `--feed zonal` or `--feed local` loads one feed only.

When it finishes it rebuilds the network/waypoint rollups. Until then the Route
and Network pages fill in gradually.

Geofences are not part of the load: a fresh database has none, so the
fence-based KPIs (plant/dock dwell) report "no fence" until fences are drawn on
the Geofence screen (from an allowlisted IP).

## 5. Verify against eTrans

Pick a closed day at least two days old (eTrans lists a trip only once it closes),
and compare field by field, plus the headline KPIs and the dashboard:
```bash
docker compose exec backend python scripts/compare_etrans.py \
  --scope ZONAL --from 2026-10-20 --to 2026-10-20 --kpis --legacy
docker compose exec backend python scripts/compare_etrans.py \
  --scope LOCAL --from 2026-10-20 --to 2026-10-20 --kpis
```
Expect 0 missing, 0 extra, 0 field differences and matching KPIs. A trip closed in
eTrans after the last sync shows up as "missing" until the next run picks it up:
each zonal run re-asks the last 10 days of departures and each local run the last
96 hours, so wait one run and compare again.

From a machine **outside** the admin allowlist, check the lock-down:
```bash
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://<VM>:8080/api/v1/tta/sync/run   # 403
curl -s -o /dev/null -w '%{http_code}\n' http://<VM>:8080/api/v1/tta/sync/status         # 403
curl -s -o /dev/null -w '%{http_code}\n' http://<VM>:8080/api/v1/health/data              # 200
```

## 6. Daily operation

**Status page:** `http://<VM>:8080/api/v1/health/data` (also shown on the ETL
screen). It holds no business data, so it is public and safe for an uptime
monitor to poll.

| `status`  | Meaning | What to do |
|-----------|---------|------------|
| `ok`      | Both feeds ran recently, schema complete | nothing |
| `stale`   | A feed has not advanced for 3 × its interval | ETL screen → run log; often eTrans was down and it catches up by itself |
| `failing` | 2+ runs in a row failed, or the schema is partial | `docker compose logs --tail 200 backend`, fix, then "Run now" on the ETL screen |

It also shows trips from the last 2 days still waiting for GPS KPIs (retried on
every run), when the last purge, backup and eTrans check ran, and how many
records are on the "not stored" list per feed.

**ETL Monitor** (`http://<VM>:8080/etl-monitor`, admin IPs only) is where the
loads are run and checked:
- **Each feed** (zonal, local): state, live progress, data age, next run, and
  the buttons Run now, Stop (after the current batch), Force stop (within one
  eTrans call), Pause / Resume, Disable / Enable, and the run interval. These
  are stored in the database and take effect at once; `.env` only seeds them.
- **Every run is counted against eTrans**: records returned for its window,
  records stored, and records missing. The backend log gets one line per run,
  `RECONCILE LOCAL ... eTrans 39 records (39 deliveries, 39 trips) | stored 39 |
  missing 0 | MATCH`. A missing record never stops the feed; it goes on the list.
- **Daily check against eTrans**: per departure day and feed, eTrans records
  against deliveries stored; anything missing is loaded again on the spot.
  "Re-check" re-runs one day.
- **Records not stored**: each with its reason (no trip number from eTrans,
  scope conflict, ingest error with the database message, ...) and Retry.
- **Runs**: both feeds; a failed, partial or stopped run has Replay, which loads
  exactly its window again (safe to repeat).

The history-load CLI (`initial_load`) runs in its own process: stop it with
Ctrl-C (or `kill`), not from the screen, and run the same command to continue.

**Nightly jobs** (IST, inside the backend):
- 02:30 — archive + delete raw GPS pings older than 30 days. The KPIs live in
  per-trip facts, so nothing on the dashboards shrinks; only the GPS trail on a
  trip older than 30 days shows "trail purged".
- 03:00 — `mysqldump` backup (raw pings excluded) into the `st_backups` volume,
  keep 14, then trim MySQL binlogs.
- 04:00 — check each running feed's last 30 departure days against eTrans and
  load anything missing (`RECONCILE_TIME`, `RECONCILE_DAYS`; 0 days = off).

**Off-host copies are not automated.** The backups sit on the same VM as the
database; the owner's IT needs to copy the `st_backups` volume (or
`/var/lib/docker/volumes/smart-truck_st_backups/_data/`) somewhere else daily.

**Useful commands:**
```bash
docker compose ps
docker compose logs -f backend
docker compose up -d                # after editing .env (restart does NOT re-read it)
curl -s http://127.0.0.1:8090/api/v1/tta/sync/status | head   # from the VM
```

## 7. Upgrade and rollback

Upgrade: build a new tag, copy the tar and run `./deploy.sh --file smart-truck-<new>.tar.gz`.
It takes a database backup first (and refuses to continue if the backup fails),
switches `IMAGE_TAG`, starts the stack and waits for health.

Database changes of a release are applied by the backend on start. Each release
that changes the schema also ships them as `migrations/upgrade_<date>_*.sql`
for review or a manual run (`mysql -u root -p smart_truck < <file>`); they are
additive and safe to run twice.

**2026-10-23 release:** `migrations/upgrade_2026-10-23_etl_monitor.sql` (two new
tables, four new columns on `tta_sync_runs`). In the VM's `.env` set
`TMS_SYNC_RECHECK_DAYS=12` and `TMS_LOCAL_RECHECK_HOURS=168` (old values 10 / 96
leave the slowest trips to the nightly check), then deploy. Audit procedure:
`docs/AUDIT_ETRANS_COMPARISON.md`.

Rollback: `./deploy.sh --tag <previous>`. The previous images stay loaded. If the
new version changed the schema in a way the old code cannot read, restore the
pre-deploy backup as well:
```bash
docker compose stop backend
ls -t /var/lib/docker/volumes/smart-truck_st_backups/_data/*.sql.gz | head -3
mysql -u root -p -e "DROP DATABASE smart_truck; CREATE DATABASE smart_truck CHARACTER SET utf8mb4"
gunzip -c /var/lib/docker/volumes/smart-truck_st_backups/_data/smart_truck_<ts>.sql.gz \
  | mysql -u root -p smart_truck
./deploy.sh --tag <previous>
```
Migrations are additive (new tables and columns), so a restore is rarely needed.
A restored database has every KPI but no raw GPS pings (backups leave them out),
so trip maps show no trail for trips from before the restore.

### Upgrading a VM that holds an older version's data (clean start)

Old rows were derived by older KPI rules, so on the first upgrade to this release
we wipe them and reload from eTrans instead of migrating them:
```bash
./deploy.sh --file smart-truck-<new>.tar.gz --clean-db                    # asks you to type the DB name
./deploy.sh --file smart-truck-<new>.tar.gz --clean-db --keep-geofences   # keep hand-made fences
```
What it does, in order:
1. Loads the new images and stops the running stack.
2. Runs `scripts/clean_database.py` in a one-off container of the **new** image:
   - refuses if any other session of the DB user is still connected (an old app
     running outside this compose project, a cron job, a SQL client). Stop it and re-run;
   - backs up the whole database (raw GPS pings excluded) to
     `pre_clean_smart_truck_<ts>.sql.gz` in the `st_backups` volume. The nightly
     rotation does not touch it, so delete it yourself once the new data is verified;
   - drops every table, view and routine in `DB_NAME` (the database and its grants stay);
   - builds the current schema from `migrations/`, the same files as a first boot.
3. Starts the new stack, waits for health, then starts the initial load
   (`--history-days 44` by default, `0` to skip) in the background into `initial_load.log`.
   Continue from section 4 to follow it, and section 5 to verify.

If the clean step fails, the stack stays stopped. Rolling back to the old version
after tables were dropped means restoring the `pre_clean_*` file first.

## 8. Troubleshooting

- **Status `failing`, error mentions eTrans 401/403** — `TMS_USERNAME`/`TMS_AUTH_KEY`
  wrong or expired. Fix `.env`, then `docker compose up -d`.
- **eTrans 429 (rate limited)** — runs are slowed, not lost; the watermark only
  moves after a successful window.
- **Data endpoints 503 "analytics store unavailable"** — MySQL unreachable from
  the container: `DB_HOST`, password, `bind-address`, grants for `'smarttruck'@'%'`.
- **Pages load, API calls 502** — backend unhealthy: `docker compose logs backend`.
- **403 on the ETL screen from the office** — the office IP is not in
  `ADMIN_ALLOW_CIDRS` (check with `curl ifconfig.me`), then `docker compose up -d`
  (this also recreates the backend, since both read `.env`).
- **Chatbot says it cannot answer** — `GROQ_API_KEY` empty or invalid.
- **Trip counts differ from the eTrans screen** — eTrans filters on departure
  date and lists closed trips only, one row per delivery. Compare deliveries (not
  trips) for the same departure range, then run `compare_etrans.py` for that range.
