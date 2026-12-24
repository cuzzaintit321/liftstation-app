# Architecture Overview

Lift Station Navigator is a containerized three-tier web application with an offline geocoding CLI utility.

## System Topology

```mermaid
flowchart LR
    Browser["Field Browser (localhost:8102)"] -->|HTTP| Nginx["frontend (nginxinc/nginx-unprivileged:1.27-alpine :8080)"]
    Nginx -->|"/ (static HTML/CSS/JS/SVG)"| StaticFiles["/usr/share/nginx/html (ro)"]
    Nginx -->|"/api/* proxy_pass"| API["api (FastAPI + Uvicorn :8000, UID 10001)"]
    API -->|"psycopg2 ThreadedConnectionPool (read-only tx)"| DB["db (postgres:15-alpine, backend_net internal)"]
    Adminer["adminer (tools profile :8100)"] -.->|"optional admin"| DB
    Importer["import_stations.py CLI"] -->|"HTTPS Nominatim API"| OSM["OpenStreetMap Nominatim"]
    Importer -->|"UPSERT via psycopg2"| DB
```

## Components

### 1. Reverse Proxy & Static Frontend (`frontend`)
- **Image:** `nginxinc/nginx-unprivileged:1.27-alpine` running as non-root UID `101` on port `8080`, bound on the host strictly to `127.0.0.1:8102`.
- **Filesystem:** `read_only: true` with bounded `tmpfs` mounts (`/var/cache/nginx`, `/var/run`, `/tmp`) and read-only volume mounts for `backend/web/` and `backend/nginx.conf`.
- **Security Headers & Limits:** `server_tokens off`, strict `Content-Security-Policy` (`default-src 'self'; script-src 'self'; style-src 'self'`), `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Permissions-Policy`, `Cross-Origin-Opener-Policy: same-origin`, `Cross-Origin-Resource-Policy: same-origin`, plus Nginx `limit_req` and `limit_conn` zones.
- **Static Web UI (`backend/web/`):** Semantic HTML5 (`index.html`), separate stylesheet (`styles.css`), SVG favicon (`favicon.svg`), and pure DOM JavaScript (`app.js`) free of `innerHTML` and inline scripts/styles. Coordinate links validate finite lat/lon bounds and build `https://www.google.com/maps/search/` URLs safely with `rel="noopener noreferrer"`.

### 2. Backend API (`api`)
- **Runtime:** Python 3.11 (`python:3.11-slim`) running Uvicorn (`--timeout-graceful-shutdown 10`, `--limit-concurrency 200`, `--no-server-header`) as non-root UID `10001`.
- **Filesystem & Privileges:** `read_only: true`, `/tmp` `tmpfs` (`noexec,nosuid,nodev`), `cap_drop: [ALL]`, `no-new-privileges:true`, memory limit `256m`, PID limit `64`.
- **Database Access:** FastAPI `lifespan` manages a `psycopg2.pool.ThreadedConnectionPool` configured with `connect_timeout`, `statement_timeout`, and `default_transaction_read_only=on`. Stale operational errors trigger single-retry connection eviction.
- **Endpoints:**
  - `GET`/`HEAD /health/live` — Lightweight process liveness check (`200`).
  - `GET`/`HEAD /api/ready` — Verifies database connectivity and `stations` columns (`200` or `503`).
  - `GET`/`HEAD /api/stations` — Parameterized station lookup supporting optional `station_number`, `q`, `limit`, and `offset` query parameters.
- **Observability & Defenses:** Structured JSON logging with sanitized `X-Request-ID`, `Cache-Control: no-store`, request `Content-Length` enforcement, bounded per-IP sliding-window rate limiter, and generic `500`/`503` error responses that never expose stack traces or credentials.

### 3. Database (`db`)
- **Engine:** `postgres:15-alpine` isolated on `backend_net` (`internal: true`, no external egress).
- **Schema (`backend/db/init.sql`):** Initializes the `stations` table (`station_number INTEGER PRIMARY KEY`, `station_name TEXT NOT NULL`, `latitude DOUBLE PRECISION`, `longitude DOUBLE PRECISION`) and seeds three fictional demo rows on first volume creation.
- **Persistence:** Stored in the Docker named volume `postgres_data`.

### 4. Offline Address Importer (`backend/api/import_stations.py`)
- Executes only via `main()` CLI (`--file`, `--dry-run`, `--timeout`).
- Confines input file paths to the API directory and rejects symlinks, path traversals, and oversized files (`> 5 MiB`).
- Uses `Nominatim` over HTTPS with `ssl.create_default_context()`, explicit timeout, and `RateLimiter` (`1.5s` minimum delay).
- Upserts coordinates using parameterized SQL and `contextlib.closing` for connection and cursor lifecycle management, rolling back on database errors and returning non-zero exit codes on failure.

## Backup and Recovery

Create a logical backup of the PostgreSQL database while the stack is running:

```bash
cd backend
docker compose exec -T db pg_dump -U "${DB_USER:-lift_mechanic}" -d "${DB_NAME:-liftstations_data}" --clean --if-exists > backup.sql
```

Restore from a backup file:

```bash
cd backend
cat backup.sql | docker compose exec -T db psql -U "${DB_USER:-lift_mechanic}" -d "${DB_NAME:-liftstations_data}"
```
