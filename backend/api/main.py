import json
import logging
import os
import re
import sys
import threading
import time
import uuid
from collections import OrderedDict, deque
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import psycopg2
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from psycopg2 import extensions as pg_extensions
from psycopg2 import pool as pg_pool
from psycopg2.extras import RealDictCursor

READY_SQL = "SELECT station_number, station_name, latitude, longitude FROM stations LIMIT 0"
STATIONS_SQL = (
    "SELECT station_number, station_name, latitude, longitude "
    "FROM stations "
    "ORDER BY station_number ASC "
    "LIMIT %s OFFSET %s"
)
STATIONS_FILTERED_SQL = (
    "SELECT station_number, station_name, latitude, longitude "
    "FROM stations "
    "WHERE (%s::integer IS NULL OR station_number = %s) "
    "AND ("
    "  %s::text IS NULL "
    "  OR CAST(station_number AS TEXT) ILIKE %s ESCAPE '\\' "
    "  OR station_name ILIKE %s ESCAPE '\\'"
    ") "
    "ORDER BY station_number ASC "
    "LIMIT %s OFFSET %s"
)

MAX_REQUEST_BODY_BYTES = 16384
REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
EXEMPT_RATE_LIMIT_PATHS = frozenset({"/health/live", "/api/ready"})
VALID_LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})

SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}


class JsonLogFormatter(logging.Formatter):
    """Emit structured JSON log entries without exposing sensitive data."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for field in ("request_id", "method", "path", "status_code", "duration_ms"):
            value = getattr(record, field, None)
            if value is not None:
                payload[field] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=True)


def configure_logging() -> logging.Logger:
    """Configure root and application structured JSON logging."""
    raw_level = os.getenv("LOG_LEVEL", "INFO").upper().strip()
    level_name = raw_level if raw_level in VALID_LOG_LEVELS else "INFO"
    level = getattr(logging, level_name)

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonLogFormatter())

    root_logger = logging.getLogger()
    root_logger.handlers = [handler]
    root_logger.setLevel(level)

    app_logger = logging.getLogger("liftstation.api")
    app_logger.setLevel(level)
    return app_logger


logger = configure_logging()


def _read_bounded_int(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        parsed = int(raw)
    except ValueError:
        logger.warning("Invalid integer for %s; using default %d", name, default)
        return default
    return max(minimum, min(maximum, parsed))


class BoundedRateLimiter:
    """In-memory sliding-window rate limiter with bounded client tracking."""

    def __init__(
        self,
        max_requests: int = 300,
        window_seconds: float = 60.0,
        max_clients: int = 4096,
    ) -> None:
        self.max_requests = max(1, max_requests)
        self.window_seconds = max(1.0, window_seconds)
        self.max_clients = max(16, max_clients)
        self._lock = threading.Lock()
        self._clients: OrderedDict[str, deque[float]] = OrderedDict()

    def allow(self, client_key: str, now: float | None = None) -> bool:
        current = time.monotonic() if now is None else now
        cutoff = current - self.window_seconds
        with self._lock:
            timestamps = self._clients.get(client_key)
            if timestamps is None:
                if len(self._clients) >= self.max_clients:
                    self._clients.popitem(last=False)
                timestamps = deque()
                self._clients[client_key] = timestamps
            else:
                self._clients.move_to_end(client_key)

            while timestamps and timestamps[0] <= cutoff:
                timestamps.popleft()

            if len(timestamps) >= self.max_requests:
                return False

            timestamps.append(current)
            return True


def _build_db_kwargs() -> dict[str, object]:
    password = os.environ.get("DB_PASS")
    if not password:
        raise RuntimeError("DB_PASS environment variable is required")
    connect_timeout = _read_bounded_int("DB_CONNECT_TIMEOUT", 3, 1, 30)
    statement_timeout = _read_bounded_int("DB_STATEMENT_TIMEOUT_MS", 5000, 500, 30000)
    return {
        "host": os.getenv("DB_HOST", "db"),
        "port": _read_bounded_int("DB_PORT", 5432, 1, 65535),
        "database": os.getenv("DB_NAME", "liftstations_data"),
        "user": os.getenv("DB_USER", "lift_mechanic"),
        "password": password,
        "connect_timeout": connect_timeout,
        "options": f"-c statement_timeout={statement_timeout} -c default_transaction_read_only=on",
    }


def _create_db_pool() -> pg_pool.ThreadedConnectionPool:
    pool_min = _read_bounded_int("DB_POOL_MIN", 1, 1, 20)
    pool_max = _read_bounded_int("DB_POOL_MAX", 10, pool_min, 50)
    return pg_pool.ThreadedConnectionPool(
        minconn=pool_min,
        maxconn=pool_max,
        **_build_db_kwargs(),
    )


def _ensure_pool(fastapi_app: FastAPI) -> pg_pool.ThreadedConnectionPool:
    pool = getattr(fastapi_app.state, "db_pool", None)
    if pool is not None:
        return pool

    lock = getattr(fastapi_app.state, "pool_lock", None)
    if lock is None:
        lock = threading.Lock()
        fastapi_app.state.pool_lock = lock

    with lock:
        pool = getattr(fastapi_app.state, "db_pool", None)
        if pool is not None:
            return pool
        pool = _create_db_pool()
        fastapi_app.state.db_pool = pool
        return pool


def _close_pool(fastapi_app: FastAPI) -> None:
    pool = getattr(fastapi_app.state, "db_pool", None)
    if pool is not None:
        try:
            pool.closeall()
        except psycopg2.Error:
            logger.warning("Error closing database connection pool", exc_info=True)
        finally:
            fastapi_app.state.db_pool = None


def _execute_query(
    fastapi_app: FastAPI,
    sql: str,
    params: tuple[object, ...] = (),
) -> list[dict[str, object]]:
    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            pool = _ensure_pool(fastapi_app)
        except (psycopg2.Error, RuntimeError) as exc:
            logger.warning("Database pool unavailable: %s", type(exc).__name__)
            raise HTTPException(status_code=503, detail="Database unavailable") from exc

        conn = None
        discard_conn = False
        try:
            conn = pool.getconn()
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute(sql, params)
                return [dict(row) for row in cursor.fetchall()]
        except (psycopg2.OperationalError, psycopg2.InterfaceError) as exc:
            discard_conn = True
            last_exc = exc
            logger.warning(
                "Database connection error on attempt %d: %s",
                attempt + 1,
                type(exc).__name__,
            )
        except psycopg2.Error as exc:
            last_exc = exc
            logger.warning("Database query error: %s", type(exc).__name__)
            raise HTTPException(status_code=503, detail="Database unavailable") from exc
        finally:
            if conn is not None:
                try:
                    if (
                        not discard_conn
                        and not conn.closed
                        and conn.get_transaction_status() != pg_extensions.TRANSACTION_STATUS_IDLE
                    ):
                        conn.rollback()
                except psycopg2.Error:
                    discard_conn = True
                try:
                    pool.putconn(conn, close=discard_conn)
                except psycopg2.Error:
                    logger.warning("Failed returning connection to pool", exc_info=True)

    raise HTTPException(status_code=503, detail="Database unavailable") from last_exc


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _apply_security_headers(response: JSONResponse | object, request_id: str) -> None:
    for header_name, header_value in SECURITY_HEADERS.items():
        response.headers[header_name] = header_value
    response.headers["X-Request-ID"] = request_id


@asynccontextmanager
async def lifespan(fastapi_app: FastAPI):
    configure_logging()
    fastapi_app.state.pool_lock = threading.Lock()
    fastapi_app.state.db_pool = None
    fastapi_app.state.rate_limiter = BoundedRateLimiter(
        max_requests=_read_bounded_int("API_RATE_LIMIT_RPM", 300, 1, 10000),
    )

    try:
        _ensure_pool(fastapi_app)
        logger.info("Database connection pool initialized")
    except (psycopg2.Error, RuntimeError) as exc:
        logger.warning(
            "Startup pool initialization deferred (%s); /api/ready will report 503 until available",
            type(exc).__name__,
        )

    try:
        yield
    finally:
        logger.info("Graceful shutdown initiated; closing database connection pool")
        _close_pool(fastapi_app)
        logger.info("Database connection pool closed")


app = FastAPI(
    title="Lift Station Navigator API",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)


@app.middleware("http")
async def security_and_observability_middleware(request: Request, call_next):
    started = time.monotonic()
    incoming_id = request.headers.get("x-request-id", "")
    request_id = incoming_id if REQUEST_ID_PATTERN.fullmatch(incoming_id) else uuid.uuid4().hex
    request.state.request_id = request_id

    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            length_val = int(content_length)
        except ValueError:
            response = JSONResponse(status_code=400, content={"detail": "Invalid Content-Length"})
            _apply_security_headers(response, request_id)
            return response
        if length_val > MAX_REQUEST_BODY_BYTES or length_val < 0:
            response = JSONResponse(status_code=413, content={"detail": "Request entity too large"})
            _apply_security_headers(response, request_id)
            return response

    rate_limiter = getattr(request.app.state, "rate_limiter", None)
    if rate_limiter is not None and request.url.path not in EXEMPT_RATE_LIMIT_PATHS:
        client_key = request.client.host if request.client and request.client.host else "unknown"
        if not rate_limiter.allow(client_key):
            response = JSONResponse(
                status_code=429,
                content={"detail": "Too many requests"},
                headers={"Retry-After": "60"},
            )
            _apply_security_headers(response, request_id)
            return response

    response = await call_next(request)

    duration_ms = round((time.monotonic() - started) * 1000.0, 2)
    _apply_security_headers(response, request_id)
    logger.info(
        "request completed",
        extra={
            "request_id": request_id,
            "method": request.method,
            "path": request.url.path,
            "status_code": response.status_code,
            "duration_ms": duration_ms,
        },
    )
    return response


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
    request_id = getattr(request.state, "request_id", uuid.uuid4().hex)
    response = JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail},
        headers=exc.headers,
    )
    _apply_security_headers(response, request_id)
    return response


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, _exc: Exception) -> JSONResponse:
    request_id = getattr(request.state, "request_id", uuid.uuid4().hex)
    logger.exception(
        "Unhandled application error",
        extra={"request_id": request_id, "method": request.method, "path": request.url.path},
    )
    response = JSONResponse(status_code=500, content={"detail": "Internal server error"})
    _apply_security_headers(response, request_id)
    return response


@app.api_route("/health/live", methods=["GET", "HEAD"])
def health_live() -> dict[str, str]:
    return {"status": "live"}


@app.api_route("/api/ready", methods=["GET", "HEAD"])
def ready(request: Request) -> dict[str, object]:
    _execute_query(request.app, READY_SQL)
    return {"ready": True, "status": "ready"}


@app.api_route("/api/stations", methods=["GET", "HEAD"])
def get_stations(
    request: Request,
    station_number: int | None = Query(default=None, ge=1, le=999999),
    q: str | None = Query(default=None, min_length=1, max_length=100),
    limit: int = Query(default=500, ge=1, le=2000),
    offset: int = Query(default=0, ge=0, le=100000),
) -> list[dict[str, object]]:
    cleaned_q = q.strip() if q is not None else None
    if cleaned_q == "":
        cleaned_q = None

    if station_number is None and cleaned_q is None:
        return _execute_query(request.app, STATIONS_SQL, (limit, offset))

    like_pattern = f"%{_escape_like(cleaned_q)}%" if cleaned_q is not None else None
    return _execute_query(
        request.app,
        STATIONS_FILTERED_SQL,
        (
            station_number,
            station_number,
            cleaned_q,
            like_pattern,
            like_pattern,
            limit,
            offset,
        ),
    )
