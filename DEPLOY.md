# Smart-Truck — Docker deployment (build a tar, ship it to the VM)

The VM already runs **MySQL in Docker**. We build images on the dev machine,
`docker save` them to one tar, copy it to the VM, `docker load`, and run with
docker compose against that existing MySQL. No MySQL container is created here.

## Services

| Service    | Image                     | Port (host)         | Notes |
|------------|---------------------------|---------------------|-------|
| `frontend` | `smart-truck-frontend`    | `WEB_PORT` (8080)   | nginx: serves the SPA + proxies `/api` → backend, `/ml-api` → ml |
| `backend`  | `smart-truck-backend`     | `BACKEND_PORT` (8090) | FastAPI; direct API for chatbot/MCP at `/api/v1` |
| `ml`       | `smart-truck-ml`          | internal only       | optional/heavy; `--with-ml` + `--profile ml` |

Browser → `http://<VM-IP>:8080`. Direct API → `http://<VM-IP>:8090/api/v1`.

## 1) Build on the dev machine (Git Bash / WSL / Linux)

```bash
./build.sh                 # backend + frontend
# ./build.sh --with-ml     # add the heavy ML image
# ./build.sh --tag v1.0.0  # version the images
```
Produces `dist/smart-truck-<tag>.tar.gz`.

> **Serving the UI from a subfolder instead of the root** (e.g. behind an existing app
> at `/analytics/`): the base path is baked into the bundle at build time and cannot be
> fixed by a server rewrite. Build the static files directly with
> `cd frontend && npm run build:analytics`, then copy `frontend/dist` into that folder —
> asset URLs become `/analytics/assets/...`, so nothing collides with the main app's
> `/assets/`. Remember the SPA fallback (`try_files $uri $uri/ /analytics/index.html`)
> and relative `VITE_API_URL`/`VITE_ML_URL`. Details in
> [README.md → Building the Frontend](README.md#building-the-frontend). The image-based
> deploy below is unaffected — it serves at the root.

## 2) Copy to the VM

```bash
scp dist/smart-truck-latest.tar.gz docker-compose.yml deploy.sh .env.deploy.example \
    user@<VM-IP>:/opt/smart-truck/
```
(`docker/` is baked into the images, so only these four files are needed on the VM.)

## 3) Deploy on the VM

```bash
cd /opt/smart-truck
./deploy.sh                # first run creates .env and stops — edit it, then re-run
#   nano .env              # set DB_PASSWORD, DB_HOST, ports
./deploy.sh                # loads the tar and starts the stack
# ./deploy.sh --with-ml    # also start the ML service
```

`deploy.sh` waits for `/health`, then prints the URLs. `AUTO_MIGRATE=1` means the
schema is created automatically on first start against an empty `smart_truck` DB.

## Connecting to the existing MySQL — pick one

- **(A) MySQL publishes 3306 on the VM host** (most common): keep
  `DB_HOST=host.docker.internal` in `.env`. The compose file already adds the
  `host-gateway` mapping.
- **(B) MySQL only on a docker network** (not published to host): in
  `docker-compose.yml` uncomment the `mysql_net` external network, add `mysql_net`
  to each service's `networks:` list, set its `name:` to your MySQL's network
  (`docker network ls`), and set `DB_HOST=<mysql-container-name>` in `.env`.

Create the database + user once if they don't exist (root example):
```sql
CREATE DATABASE IF NOT EXISTS smart_truck CHARACTER SET utf8mb4;
```

## Loading data

- **CSV/Excel:** put `trip_data.csv` + `Waypoint_*.xls` in `./data` on the VM, then
  `POST /api/v1/migrate/schema` → `/migrate/trips` → `/migrate/waypoints` → `/migrate/refresh-summaries`.
- **TMS sync:** set `TMS_SYNC_ENABLED=1` (+ `TMS_USERNAME`/`TMS_AUTH_KEY`/`TMS_ENTITY_IDS`) in `.env` to self-populate on a schedule.

## Operate

```bash
docker compose ps
docker compose logs -f backend
docker compose restart backend        # picks up a new .env
docker compose down                   # stop (named volumes: uploads/backups/logs/models persist)
```

## Upgrade
Rebuild with a new `--tag`, copy the new tar, set `IMAGE_TAG` in `.env`, then
`./deploy.sh --file dist/smart-truck-<newtag>.tar.gz`.

## Troubleshooting
- **Data endpoints return `503 "analytics store unavailable"`** → the backend is up
  but MySQL is unreachable: check `DB_HOST`/`DB_PASSWORD` and that MySQL accepts the
  connection from the container (mode A vs B above).
- **`/health` 200 but panels empty** → DB reachable but not populated: load data (above).
- **Frontend loads, API calls 502** → backend container not healthy: `docker compose logs backend`.
