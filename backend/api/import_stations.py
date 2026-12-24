import argparse
import logging
import os
import re
import ssl
import sys
from contextlib import closing, nullcontext
from pathlib import Path

import psycopg2
from geopy.exc import GeopyError
from geopy.extra.rate_limiter import RateLimiter
from geopy.geocoders import Nominatim

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_INPUT_FILE = BASE_DIR / "liftstations.txt"
MAX_INPUT_FILE_BYTES = 5 * 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 10.0
MIN_TIMEOUT_SECONDS = 1.0
MAX_TIMEOUT_SECONDS = 60.0

STATION_LINE_RE = re.compile(r"^(LS|P)\s*(\d+):\s*(.+)$")
PAREN_RE = re.compile(r"\(.*?\)")
CORNER_RE = re.compile(r"\bCorner of\b", re.IGNORECASE)
AT_RE = re.compile(r"\s+\bat\b\s+", re.IGNORECASE)
WHITESPACE_RE = re.compile(r"\s+")

UPSERT_SQL = """
INSERT INTO stations (station_number, station_name, latitude, longitude)
VALUES (%s, %s, %s, %s)
ON CONFLICT (station_number) DO UPDATE
SET station_name = EXCLUDED.station_name,
    latitude = EXCLUDED.latitude,
    longitude = EXCLUDED.longitude;
"""

logger = logging.getLogger("liftstation.importer")


def configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def validate_timeout(timeout: float) -> float:
    if not (MIN_TIMEOUT_SECONDS <= timeout <= MAX_TIMEOUT_SECONDS):
        raise ValueError(
            f"Timeout must be between {MIN_TIMEOUT_SECONDS} and {MAX_TIMEOUT_SECONDS} seconds"
        )
    return timeout


def resolve_safe_input_path(
    raw_path: str | Path | None,
    base_dir: Path | None = None,
) -> Path:
    """Resolve an input file path confined to base_dir without following symlinks."""
    allowed_base = (base_dir or BASE_DIR).resolve(strict=True)
    if raw_path is None:
        candidate = allowed_base / "liftstations.txt"
    else:
        raw_str = str(raw_path)
        if not raw_str.strip() or "\x00" in raw_str:
            raise ValueError("Invalid input file path")
        path_obj = Path(raw_str)
        candidate = path_obj if path_obj.is_absolute() else allowed_base / path_obj

    if candidate.is_symlink():
        raise ValueError(f"Refusing symlink input file: {candidate}")

    # Check intermediate path components inside allowed_base for symlinks before resolving.
    probe = candidate
    while probe != probe.parent and probe != allowed_base:
        if probe.is_symlink():
            raise ValueError(f"Refusing symlink path component: {probe}")
        probe = probe.parent

    preliminary = candidate.resolve(strict=False)
    if not preliminary.is_relative_to(allowed_base):
        raise ValueError(f"Input path escapes allowed directory: {preliminary}")

    try:
        resolved = candidate.resolve(strict=True)
    except OSError as exc:
        raise FileNotFoundError(f"Input file not found: {candidate}") from exc

    if not resolved.is_relative_to(allowed_base):
        raise ValueError(f"Input path escapes allowed directory: {resolved}")
    if not resolved.is_file():
        raise ValueError(f"Input path is not a regular file: {resolved}")
    if resolved.stat().st_size > MAX_INPUT_FILE_BYTES:
        raise ValueError(f"Input file exceeds maximum size of {MAX_INPUT_FILE_BYTES} bytes")
    return resolved


def parse_station_line(line: str) -> tuple[int, str] | None:
    """Parse a raw station line into (station_number, raw_address), or None to skip."""
    stripped = line.strip()
    if not stripped or not stripped.startswith(("LS", "P")):
        return None

    match = STATION_LINE_RE.match(stripped)
    if not match:
        raise ValueError(f"Malformed station entry: {stripped!r}")

    station_num = int(match.group(2))
    address_raw = match.group(3).strip()
    if station_num < 1 or not address_raw:
        raise ValueError(f"Invalid station number or empty address: {stripped!r}")
    return station_num, address_raw


def format_geocoding_query(address_raw: str, city: str = "Titusville, FL") -> str:
    """Normalize a raw station description for Nominatim geocoding."""
    cleaned = PAREN_RE.sub("", address_raw)
    cleaned = CORNER_RE.sub("", cleaned)
    cleaned = AT_RE.sub(" & ", cleaned)
    cleaned = WHITESPACE_RE.sub(" ", cleaned).strip(" ,")
    if not cleaned:
        raise ValueError("Address contains no geocodable text")
    return f"{cleaned}, {city}"


def get_db_connection(timeout: float = DEFAULT_TIMEOUT_SECONDS):
    password = os.environ.get("DB_PASS")
    if not password:
        raise RuntimeError("DB_PASS environment variable is required")
    connect_timeout = max(1, min(30, int(timeout)))
    return psycopg2.connect(
        host=os.getenv("DB_HOST", "db"),
        port=int(os.getenv("DB_PORT", "5432")),
        database=os.getenv("DB_NAME", "liftstations_data"),
        user=os.getenv("DB_USER", "lift_mechanic"),
        password=password,
        connect_timeout=connect_timeout,
        options="-c statement_timeout=10000",
    )


def create_geocoder(timeout: float = DEFAULT_TIMEOUT_SECONDS):
    ssl_context = ssl.create_default_context()
    geolocator = Nominatim(
        user_agent="titusville_liftstation_mapper_v2",
        timeout=timeout,
        scheme="https",
        ssl_context=ssl_context,
    )
    return RateLimiter(
        geolocator.geocode,
        min_delay_seconds=1.5,
        max_retries=1,
        error_wait_seconds=2.0,
        swallow_exceptions=False,
    )


def import_file(
    input_path: Path,
    *,
    dry_run: bool = False,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    geocode_fn=None,
    db_connect_fn=None,
) -> dict[str, int]:
    """Read station lines, geocode addresses, and upsert into PostgreSQL."""
    validated_timeout = validate_timeout(timeout)
    geocode = geocode_fn or create_geocoder(validated_timeout)
    connect_fn = db_connect_fn or get_db_connection

    stats = {"saved": 0, "not_found": 0, "errors": 0}
    conn_ctx = nullcontext(None) if dry_run else closing(connect_fn(validated_timeout))

    with conn_ctx as conn:
        cursor_ctx = nullcontext(None) if dry_run else closing(conn.cursor())
        with cursor_ctx as cursor, input_path.open("r", encoding="utf-8") as handle:
            for line_num, raw_line in enumerate(handle, start=1):
                try:
                    parsed = parse_station_line(raw_line)
                    if parsed is None:
                        continue
                    station_num, address_raw = parsed
                    query_text = format_geocoding_query(address_raw)
                    logger.info("Geocoding station %d (%s)", station_num, query_text)
                    location = geocode(query_text)
                except (ValueError, GeopyError) as exc:
                    logger.error("Line %d failed during parsing/geocoding: %s", line_num, exc)
                    stats["errors"] += 1
                    continue

                if location is None:
                    logger.warning("Line %d: no coordinates found for %s", line_num, query_text)
                    stats["not_found"] += 1
                    continue

                lat = float(location.latitude)
                lon = float(location.longitude)
                if dry_run:
                    logger.info(
                        "[DRY-RUN] Would upsert station %d (%s) -> (%s, %s)",
                        station_num,
                        address_raw,
                        lat,
                        lon,
                    )
                    stats["saved"] += 1
                    continue

                try:
                    cursor.execute(UPSERT_SQL, (station_num, address_raw, lat, lon))
                    conn.commit()
                    stats["saved"] += 1
                    logger.info("Saved station %d (%s, %s)", station_num, lat, lon)
                except psycopg2.Error as exc:
                    logger.error(
                        "Line %d database error for station %d: %s",
                        line_num,
                        station_num,
                        exc,
                    )
                    conn.rollback()
                    stats["errors"] += 1

    return stats


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Geocode lift station addresses and upsert coordinates into PostgreSQL.",
    )
    parser.add_argument(
        "--file",
        default=None,
        help="Path to station input file inside the API directory (default: liftstations.txt).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Parse and geocode addresses without connecting or writing to PostgreSQL.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="Network and database timeout in seconds (1-60, default: 10).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    configure_logging()
    args = build_parser().parse_args(argv)
    try:
        validate_timeout(args.timeout)
        input_path = resolve_safe_input_path(args.file)
        logger.info("Starting station import from %s (dry_run=%s)", input_path.name, args.dry_run)
        stats = import_file(input_path, dry_run=args.dry_run, timeout=args.timeout)
    except (ValueError, FileNotFoundError, RuntimeError, OSError, psycopg2.Error) as exc:
        logger.error("Import aborted: %s", exc)
        return 1

    logger.info(
        "Import complete: saved=%d not_found=%d errors=%d",
        stats["saved"],
        stats["not_found"],
        stats["errors"],
    )
    return 1 if stats["errors"] > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
