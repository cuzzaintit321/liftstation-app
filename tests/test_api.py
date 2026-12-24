import psycopg2
import pytest
from fastapi.testclient import TestClient

import main as api_main


class FakeCursor:
    def __init__(self, rows=None, error=None):
        self._rows = rows or []
        self._error = error
        self.executed = []

    def execute(self, sql, params=None):
        self.executed.append((sql, params))
        if self._error is not None:
            raise self._error

    def fetchall(self):
        return list(self._rows)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class FakeConnection:
    def __init__(self, cursor_factory_fn):
        self._cursor_factory_fn = cursor_factory_fn
        self.closed = 0
        self.rollback_called = False
        self.tx_status = api_main.pg_extensions.TRANSACTION_STATUS_IDLE

    def cursor(self, cursor_factory=None):
        return self._cursor_factory_fn()

    def get_transaction_status(self):
        return self.tx_status

    def rollback(self):
        self.rollback_called = True
        self.tx_status = api_main.pg_extensions.TRANSACTION_STATUS_IDLE

    def close(self):
        self.closed = 1


class FakePool:
    def __init__(self, connections):
        self._connections = list(connections)
        self.returned = []
        self.closed_all = False

    def getconn(self):
        if not self._connections:
            raise psycopg2.pool.PoolError("pool exhausted")
        return self._connections.pop(0)

    def putconn(self, conn, close=False):
        self.returned.append((conn, close))
        if not close:
            self._connections.append(conn)
        else:
            conn.close()

    def closeall(self):
        self.closed_all = True


@pytest.fixture
def client_with_pool(monkeypatch):
    def _factory(rows=None, cursor_errors=None, rpm="300"):
        monkeypatch.setenv("DB_PASS", "unit-test-secret-value")
        monkeypatch.setenv("API_RATE_LIMIT_RPM", rpm)
        errors = list(cursor_errors or [])

        def make_cursor():
            err = errors.pop(0) if errors else None
            return FakeCursor(rows=rows, error=err)

        connections = [FakeConnection(make_cursor), FakeConnection(make_cursor)]
        fake_pool = FakePool(connections)
        monkeypatch.setattr(api_main, "_create_db_pool", lambda: fake_pool)
        return TestClient(api_main.app), fake_pool

    return _factory


def test_health_live_get_and_head(client_with_pool):
    client, fake_pool = client_with_pool()
    with client:
        for method in ("GET", "HEAD"):
            resp = client.request(method, "/health/live")
            assert resp.status_code == 200
            assert resp.headers["cache-control"] == "no-store"
            assert resp.headers["x-content-type-options"] == "nosniff"
            assert resp.headers["x-frame-options"] == "DENY"
            assert resp.headers["referrer-policy"] == "no-referrer"
            assert "x-request-id" in resp.headers
            if method == "GET":
                assert resp.json() == {"status": "live"}
    assert fake_pool.closed_all is True


def test_ready_success_and_head(client_with_pool):
    client, _ = client_with_pool(rows=[])
    with client:
        get_resp = client.get("/api/ready")
        assert get_resp.status_code == 200
        assert get_resp.json() == {"ready": True, "status": "ready"}

        head_resp = client.head("/api/ready")
        assert head_resp.status_code == 200


def test_ready_returns_503_when_db_unavailable(monkeypatch):
    monkeypatch.delenv("DB_PASS", raising=False)
    monkeypatch.setattr(
        api_main,
        "_create_db_pool",
        lambda: (_ for _ in ()).throw(psycopg2.OperationalError("connection refused")),
    )
    with TestClient(api_main.app) as client:
        live = client.get("/health/live")
        assert live.status_code == 200

        ready = client.get("/api/ready")
        assert ready.status_code == 503
        assert ready.json() == {"detail": "Database unavailable"}
        assert "connection refused" not in ready.text
        assert ready.headers["cache-control"] == "no-store"


def test_get_stations_returns_rows_and_supports_filters(client_with_pool):
    sample_rows = [
        {"station_number": 1, "station_name": "Main St", "latitude": 28.61, "longitude": -80.81},
        {"station_number": 2, "station_name": "Garden St", "latitude": None, "longitude": None},
    ]
    client, fake_pool = client_with_pool(rows=sample_rows)
    with client:
        resp = client.get("/api/stations")
        assert resp.status_code == 200
        assert resp.json() == sample_rows

        head_resp = client.head("/api/stations")
        assert head_resp.status_code == 200

        filtered = client.get("/api/stations", params={"station_number": 1, "q": "100%_test"})
        assert filtered.status_code == 200
        assert len(fake_pool.returned) >= 2


def test_get_stations_rejects_invalid_query_params(client_with_pool):
    client, _ = client_with_pool(rows=[])
    with client:
        assert client.get("/api/stations", params={"station_number": 0}).status_code == 422
        assert client.get("/api/stations", params={"limit": 5000}).status_code == 422
        assert client.get("/api/stations", params={"offset": -1}).status_code == 422


def test_stale_connection_retries_once_and_recovers(client_with_pool):
    sample_rows = [
        {"station_number": 7, "station_name": "Oak Ave", "latitude": 28.6, "longitude": -80.8}
    ]
    client, fake_pool = client_with_pool(
        rows=sample_rows,
        cursor_errors=[psycopg2.OperationalError("server closed the connection unexpectedly")],
    )
    with client:
        resp = client.get("/api/stations")
        assert resp.status_code == 200
        assert resp.json() == sample_rows
        assert any(close_flag is True for _, close_flag in fake_pool.returned)


def test_request_id_sanitization_and_payload_limit(client_with_pool):
    client, _ = client_with_pool(rows=[])
    with client:
        valid_id = client.get("/health/live", headers={"X-Request-ID": "req-abc_123"})
        assert valid_id.headers["x-request-id"] == "req-abc_123"

        bad_id = client.get("/health/live", headers={"X-Request-ID": "bad\nid<script>"})
        assert bad_id.headers["x-request-id"] != "bad\nid<script>"

        oversized = client.get("/api/stations", headers={"Content-Length": "999999"})
        assert oversized.status_code == 413

        invalid_len = client.get("/api/stations", headers={"Content-Length": "not-an-int"})
        assert invalid_len.status_code == 400


def test_rate_limiter_enforces_limit_and_exempts_probes(client_with_pool):
    client, _ = client_with_pool(rows=[], rpm="2")
    with client:
        assert client.get("/api/stations").status_code == 200
        assert client.get("/api/stations").status_code == 200
        blocked = client.get("/api/stations")
        assert blocked.status_code == 429
        assert blocked.headers["retry-after"] == "60"
        # Probes remain exempt from API rate limits
        assert client.get("/health/live").status_code == 200
        assert client.get("/api/ready").status_code == 200


def test_rate_limiter_bounds_tracked_clients():
    limiter = api_main.BoundedRateLimiter(max_requests=5, window_seconds=60.0, max_clients=16)
    for idx in range(30):
        assert limiter.allow(f"192.0.2.{idx}", now=100.0) is True
    assert len(limiter._clients) == 16


def test_unhandled_error_returns_generic_500(monkeypatch, client_with_pool):
    client, _ = client_with_pool(rows=[])
    monkeypatch.setattr(
        api_main,
        "_execute_query",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("secret stack info")),
    )
    non_raising_client = TestClient(api_main.app, raise_server_exceptions=False)
    with non_raising_client:
        resp = non_raising_client.get("/api/stations")
        assert resp.status_code == 500
        assert resp.json() == {"detail": "Internal server error"}
        assert "secret stack info" not in resp.text
