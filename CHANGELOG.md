# Changelog

All notable changes to this project will be documented in this file.

## [Unreleased]

### Added
- `pyproject.toml` with Ruff, Pytest, and Bandit configuration.
- Comprehensive unit and invariant test suites (`tests/test_api.py`, `tests/test_importer.py`, `tests/test_frontend_security.py`) and end-to-end Compose HTTP smoke test (`backend/smoke_test.py`).
- `backend/.dockerignore` to exclude local secrets, caches, and unrelated directories from API builds.
- `docs/ARCHITECTURE.md` and expanded `backend/.env.example`.
- API liveness probe (`GET`/`HEAD /health/live`), `HEAD` support for `/api/ready` and `/api/stations`, query parameter validation/filtering (`station_number`, `q`, `limit`, `offset`), structured JSON request logging, `X-Request-ID` propagation, request body size guard, and bounded sliding-window rate limiting.
- Frontend accessibility and UX improvements in `backend/web/`: `favicon.svg`, skip navigation link, `<main>` landmark, `<label>` association, ARIA `status` live region, `:focus-visible` outlines, and error banner with retry button.

### Changed
- Pinned `backend/requirements.txt` (`fastapi==0.168.4`, `uvicorn==0.58.0`, `psycopg2-binary==2.9.13`, `geopy==2.5.0`) and verified zero known vulnerabilities with `pip-audit`.
- Refactored `backend/api/main.py` to use FastAPI `lifespan`, `psycopg2.pool.ThreadedConnectionPool`, stale-connection retry/eviction, generic `500`/`503` JSON error responses, and `Cache-Control: no-store` / defensive headers.
- Refactored `backend/api/import_stations.py` into a side-effect-free CLI (`main()`, `--file`, `--dry-run`, `--timeout`) with path traversal and symlink rejection, `contextlib.closing` resource cleanup, explicit HTTPS/SSL Nominatim configuration, structured logging, and non-zero failure exit codes.
- Extracted inline styles and scripts from `backend/web/index.html` into `backend/web/styles.css` and `backend/web/app.js` using pure DOM APIs (`replaceChildren`, `textContent`, `URL`) with zero `innerHTML`.
- Switched Nginx frontend container to `nginxinc/nginx-unprivileged:1.27-alpine` on container port `8080` (mapped to `127.0.0.1:8102`), enforced strict `Content-Security-Policy` (`script-src 'self'; style-src 'self'`), `Permissions-Policy`, COOP/CORP headers, and Nginx `limit_req`/`limit_conn`.
- Hardened `backend/docker-compose.yml` with isolated `internal: true` database network (`backend_net`), `read_only: true`, `tmpfs`, `cap_drop: [ALL]`, `no-new-privileges:true`, memory/PID limits, and graceful shutdown settings.
- Expanded `.github/workflows/integration.yml` to run `ruff`, `bandit`, `pip-audit`, `pytest`, `node --check`, and Compose `smoke_test.py`.

### Fixed
- Removed accidental non-ASCII typo (`静态`) in `backend/api/import_stations.py` error output and avoided top-level database connection on module import.

## [0.1.0] - 2026-12-14

### Added
- Restored portfolio edition with FastAPI API, PostgreSQL schema and demo seed (`backend/db/init.sql`), Nginx reverse proxy, Docker Compose configuration, and disposable CI smoke test.
