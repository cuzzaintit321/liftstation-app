# Lift Station Navigator

[![Compose integration](https://github.com/cuzzaintit321/liftstation-app/actions/workflows/integration.yml/badge.svg)](https://github.com/cuzzaintit321/liftstation-app/actions/workflows/integration.yml)

![liftstation-app project banner](docs/project-banner.webp)

A field operations web application by Jason Edwards for finding lift stations and opening their coordinates in Google Maps. This repository is a hardened portfolio edition of a recovered project archive.

## Contents

- [Features](#features)
- [Architecture](#architecture)
- [Run locally](#run-locally)
- [API endpoints](#api-endpoints)
- [Optional address import](#optional-address-import)
- [Testing and verification](#testing-and-verification)
- [Backup and recovery](#backup-and-recovery)
- [Security and portfolio notes](#security-and-portfolio-notes)
- [Commercial Licensing](#commercial-licensing)

## Features

- Search station numbers and street or site names as you type, with accessible ARIA live status updates and retry handling.
- Read station records from PostgreSQL through a pooled, read-only-transaction FastAPI service.
- Open validated station coordinates in Google Maps (`rel="noopener noreferrer"`), or display a disabled “NO GPS” state when coordinates are missing.
- Run with hardened non-root containers (`nginxinc/nginx-unprivileged`, non-root Python API UID `10001`, isolated internal DB network, `read_only` filesystems, `cap_drop: [ALL]`, resource/PID limits).
- Optionally geocode a locally supplied station address file using `geopy` and OpenStreetMap Nominatim.

## Architecture

Nginx (`nginxinc/nginx-unprivileged:1.27-alpine` on container port `8080`, bound to `127.0.0.1:8102`) serves the static frontend (`index.html`, `styles.css`, `app.js`, `favicon.svg`) with strict `Content-Security-Policy` and security headers, and proxies `/api/*` to FastAPI. FastAPI queries PostgreSQL over an isolated `internal: true` Compose network (`backend_net`). See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the full topology and design details.

## Run locally

Requires Docker Engine or Docker Desktop with Docker Compose v2.

```bash
cd backend
cp .env.example .env
# Edit .env and replace DB_PASS with a unique password.
docker compose up --build -d --wait
```

Open http://127.0.0.1:8102. Three fictional records are seeded on first database startup (`backend/db/init.sql`). The coordinate pair `(0, 0)` demonstrates the map link; it is not a real station location. The initialization script runs only when the `postgres_data` volume is first created.

```bash
# Check API readiness and stations
curl http://127.0.0.1:8102/api/ready
curl http://127.0.0.1:8102/api/stations

# View logs
docker compose logs api

# Stop services while retaining database records
docker compose down

# Optional Adminer database UI at http://127.0.0.1:8100
docker compose --profile tools up -d
```

For Adminer, use PostgreSQL, server `db`, database `liftstations_data`, user `lift_mechanic`, and the password from your local `backend/.env`.

## API endpoints

| Method | Path | Description |
| --- | --- | --- |
| `GET`, `HEAD` | `/health/live` | API container process liveness probe (`{"status": "live"}`). |
| `GET`, `HEAD` | `/api/ready` | Database readiness and schema probe (`200` when ready, `503` if unavailable). |
| `GET`, `HEAD` | `/api/stations` | Returns ordered station records; supports optional `station_number`, `q`, `limit`, and `offset` query parameters. |

## Optional address import

Create `backend/api/liftstations.txt` locally (git-ignored), using one record per line:

```text
LS 1: YOUR STATION ADDRESS
LS 2: ANOTHER STATION ADDRESS
```

The importer assumes Titusville, Florida when composing geocoder queries, sends queries over HTTPS to OpenStreetMap Nominatim with a 1.5-second request interval, and rejects path traversals or symlinks escaping the API directory. Review the provider's usage policy before submitting addresses.

```bash
cd backend
# Dry-run validation without connecting or writing to PostgreSQL
docker compose exec api python import_stations.py --file liftstations.txt --dry-run --timeout 10

# Run live import into PostgreSQL
docker compose exec api python import_stations.py --file liftstations.txt --timeout 10
```

Records without a geocoder match are logged and skipped. The importer uses the numeric portion of a station ID as its primary key (`station_number`), so `LS 1` and `P 1` collide; use distinct numeric IDs.

## Testing and verification

Python dependencies in `backend/requirements.txt` are pinned to CVE-free versions audited with `pip-audit`. Run unit tests, linting, security scans, and JavaScript syntax checks from the repository root:

```bash
pytest -v
ruff check .
bandit -r backend -c pyproject.toml
pip-audit -r backend/requirements.txt
node --check backend/web/app.js
```

Run the end-to-end HTTP smoke test against a running Compose stack:

```bash
python3 backend/smoke_test.py --base-url http://127.0.0.1:8102
```

GitHub Actions executes these quality checks and the disposable Docker Compose integration test on every push and pull request (see [.github/workflows/integration.yml](.github/workflows/integration.yml)).

## Backup and recovery

```bash
cd backend
# Export database backup
docker compose exec -T db pg_dump -U "${DB_USER:-lift_mechanic}" -d "${DB_NAME:-liftstations_data}" --clean --if-exists > backup.sql

# Restore database backup
cat backup.sql | docker compose exec -T db psql -U "${DB_USER:-lift_mechanic}" -d "${DB_NAME:-liftstations_data}"
```

## Security and portfolio notes

- This is an independent portfolio demonstration with no claim of City endorsement.
- Published ports bind strictly to `127.0.0.1`; a public deployment would require authentication, TLS termination, and operational review.
- See [SECURITY.md](SECURITY.md) for vulnerability reporting and [CONTRIBUTING.md](CONTRIBUTING.md) for contribution guidelines.

## Commercial Licensing

Original proprietary material is reserved to Jason Paul Edwards. Commercial use, redistribution, resale and white-label licensing require prior written authorization and agreed licensing fees, except where existing licenses, applicable law or GitHub terms permit otherwise. Third-party materials retain their respective licenses.

For pricing and licensing inquiries, visit [jasonpauledwards.com](https://jasonpauledwards.com/). See [LICENSE](LICENSE) for applicable terms.
