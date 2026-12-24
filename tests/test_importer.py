from pathlib import Path
from types import SimpleNamespace

import psycopg2
import pytest
from geopy.exc import GeocoderTimedOut

import import_stations


class FakeImportCursor:
    def __init__(self, fail_on_station=None):
        self.calls = []
        self.closed = False
        self._fail_on_station = fail_on_station

    def execute(self, sql, params):
        station_num = params[0]
        if self._fail_on_station == station_num:
            raise psycopg2.DatabaseError("simulated constraint error")
        self.calls.append((sql, params))

    def close(self):
        self.closed = True


class FakeImportConnection:
    def __init__(self, cursor):
        self._cursor = cursor
        self.commits = 0
        self.rollbacks = 0
        self.closed = False

    def cursor(self):
        return self._cursor

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True


def test_import_has_no_side_effects_without_db_env(monkeypatch):
    monkeypatch.delenv("DB_PASS", raising=False)
    assert import_stations.DEFAULT_TIMEOUT_SECONDS == 10.0


def test_parse_station_line_and_format_query():
    assert import_stations.parse_station_line("") is None
    assert import_stations.parse_station_line("# Comment line") is None
    assert import_stations.parse_station_line("LS 12: Corner of Main St (rear)") == (
        12,
        "Corner of Main St (rear)",
    )
    assert import_stations.parse_station_line("P 4: Oak Ave at 1st St") == (
        4,
        "Oak Ave at 1st St",
    )

    with pytest.raises(ValueError):
        import_stations.parse_station_line("LS bad format")

    assert (
        import_stations.format_geocoding_query("Corner of Main St (by canal)")
        == "Main St, Titusville, FL"
    )
    assert (
        import_stations.format_geocoding_query("Oak Ave at Washington Ave")
        == "Oak Ave & Washington Ave, Titusville, FL"
    )


def test_resolve_safe_input_path_blocks_traversal_and_symlinks(tmp_path):
    allowed = tmp_path / "api"
    allowed.mkdir()
    valid_file = allowed / "stations.txt"
    valid_file.write_text("LS 1: 100 Main St\n", encoding="utf-8")

    outside_file = tmp_path / "secret.txt"
    outside_file.write_text("secret", encoding="utf-8")

    symlink_file = allowed / "link.txt"
    symlink_file.symlink_to(outside_file)

    assert import_stations.resolve_safe_input_path("stations.txt", base_dir=allowed) == valid_file

    with pytest.raises(ValueError):
        import_stations.resolve_safe_input_path("../secret.txt", base_dir=allowed)

    with pytest.raises(ValueError):
        import_stations.resolve_safe_input_path(outside_file, base_dir=allowed)

    with pytest.raises(ValueError):
        import_stations.resolve_safe_input_path("link.txt", base_dir=allowed)

    with pytest.raises(FileNotFoundError):
        import_stations.resolve_safe_input_path("missing.txt", base_dir=allowed)


def test_validate_timeout_bounds():
    assert import_stations.validate_timeout(10.0) == 10.0
    with pytest.raises(ValueError):
        import_stations.validate_timeout(0.2)
    with pytest.raises(ValueError):
        import_stations.validate_timeout(120.0)


def test_import_file_upserts_and_rolls_back_on_db_error(tmp_path):
    stations_file = tmp_path / "liftstations.txt"
    stations_file.write_text(
        "\n".join(
            [
                "# comment",
                "LS 1: 100 Main St",
                "LS 2: Unknown Location",
                "P 3: 200 Oak Ave",
            ]
        ),
        encoding="utf-8",
    )

    cursor = FakeImportCursor(fail_on_station=3)
    conn = FakeImportConnection(cursor)

    def fake_geocode(query):
        if "Unknown" in query:
            return None
        return SimpleNamespace(latitude=28.612, longitude=-80.807)

    stats = import_stations.import_file(
        stations_file,
        dry_run=False,
        timeout=10.0,
        geocode_fn=fake_geocode,
        db_connect_fn=lambda _t: conn,
    )

    assert stats == {"saved": 1, "not_found": 1, "errors": 1}
    assert conn.commits == 1
    assert conn.rollbacks == 1
    assert cursor.closed is True
    assert conn.closed is True
    assert len(cursor.calls) == 1
    assert cursor.calls[0][1] == (1, "100 Main St", 28.612, -80.807)


def test_import_file_dry_run_skips_db_connection(tmp_path):
    stations_file = tmp_path / "liftstations.txt"
    stations_file.write_text("LS 5: 500 Pine St\n", encoding="utf-8")

    called = False

    def fail_if_called(_timeout):
        nonlocal called
        called = True
        raise AssertionError("DB connection must not be opened during dry-run")

    stats = import_stations.import_file(
        stations_file,
        dry_run=True,
        timeout=5.0,
        geocode_fn=lambda _q: SimpleNamespace(latitude=28.5, longitude=-80.8),
        db_connect_fn=fail_if_called,
    )

    assert called is False
    assert stats == {"saved": 1, "not_found": 0, "errors": 0}


def test_import_file_handles_geocoder_exception(tmp_path):
    stations_file = tmp_path / "liftstations.txt"
    stations_file.write_text("LS 8: 800 River Rd\n", encoding="utf-8")

    cursor = FakeImportCursor()
    conn = FakeImportConnection(cursor)

    def broken_geocode(_query):
        raise GeocoderTimedOut("timed out")

    stats = import_stations.import_file(
        stations_file,
        dry_run=False,
        timeout=5.0,
        geocode_fn=broken_geocode,
        db_connect_fn=lambda _t: conn,
    )
    assert stats == {"saved": 0, "not_found": 0, "errors": 1}
    assert conn.closed is True


def test_main_cli_exit_codes(monkeypatch, tmp_path):
    sample = tmp_path / "custom.txt"
    sample.write_text("LS 1: 100 Main St\n", encoding="utf-8")

    monkeypatch.setattr(
        import_stations,
        "resolve_safe_input_path",
        lambda raw, base_dir=None: Path(sample) if raw == "custom.txt" else (_ for _ in ()).throw(
            ValueError("bad path")
        ),
    )
    monkeypatch.setattr(
        import_stations,
        "create_geocoder",
        lambda _timeout: (lambda _q: SimpleNamespace(latitude=28.6, longitude=-80.8)),
    )

    assert import_stations.main(["--file", "custom.txt", "--dry-run", "--timeout", "10"]) == 0
    assert import_stations.main(["--file", "../escape.txt", "--dry-run"]) == 1
    assert import_stations.main(["--file", "custom.txt", "--dry-run", "--timeout", "999"]) == 1
