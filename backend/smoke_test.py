import argparse
import http.client
import json
import sys
from urllib.parse import urlsplit


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def _request(
    host: str,
    port: int,
    method: str,
    path: str,
    timeout: float,
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request(method, path, headers={"Host": "localhost"})
        resp = conn.getresponse()
        body = resp.read()
        headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, headers, body
    finally:
        conn.close()


def run_smoke_tests(base_url: str, timeout: float = 5.0) -> None:
    parsed = urlsplit(base_url)
    if parsed.scheme != "http" or not parsed.hostname:
        raise ValueError(f"Unsupported smoke test URL (expected http://host:port): {base_url}")
    host = parsed.hostname
    port = parsed.port or 80

    status, _, body = _request(host, port, "GET", "/healthz", timeout)
    _require(status == 200, f"Expected 200 from /healthz, got {status}")
    _require(body.decode("utf-8").strip() == "ok", "Unexpected /healthz response body")

    for method in ("GET", "HEAD"):
        status, headers, body = _request(host, port, method, "/api/ready", timeout)
        _require(status == 200, f"Expected 200 from {method} /api/ready, got {status}")
        _require(headers.get("cache-control") == "no-store", "Missing Cache-Control: no-store")
        _require(
            headers.get("x-content-type-options") == "nosniff",
            "Missing X-Content-Type-Options: nosniff",
        )
        if method == "GET":
            ready_payload = json.loads(body.decode("utf-8"))
            _require(ready_payload.get("ready") is True, "Expected ready=true payload")

    for method in ("GET", "HEAD"):
        status, headers, body = _request(host, port, method, "/api/stations", timeout)
        _require(status == 200, f"Expected 200 from {method} /api/stations, got {status}")
        _require(headers.get("cache-control") == "no-store", "Missing Cache-Control: no-store")
        if method == "GET":
            stations = json.loads(body.decode("utf-8"))
            _require(isinstance(stations, list) and len(stations) >= 1, "Expected station list")
            first = stations[0]
            expected_keys = {"station_number", "station_name", "latitude", "longitude"}
            _require(expected_keys <= set(first.keys()), "Missing expected station fields")

    status, _, body = _request(host, port, "GET", "/api/stations?station_number=1", timeout)
    _require(status == 200, f"Expected 200 from filtered /api/stations, got {status}")
    filtered = json.loads(body.decode("utf-8"))
    _require(
        len(filtered) == 1 and filtered[0]["station_number"] == 1,
        "Expected filtered result for station_number=1",
    )

    status, headers, body = _request(host, port, "GET", "/", timeout)
    _require(status == 200, f"Expected 200 from /, got {status}")
    csp = headers.get("content-security-policy", "")
    _require("script-src 'self'" in csp, f"CSP missing script-src 'self': {csp}")
    _require("style-src 'self'" in csp, f"CSP missing style-src 'self': {csp}")
    _require("unsafe-inline" not in csp, f"CSP must not allow unsafe-inline: {csp}")
    _require(
        headers.get("x-content-type-options") == "nosniff",
        "Missing X-Content-Type-Options on /",
    )
    _require(headers.get("x-frame-options") == "DENY", "Missing X-Frame-Options on /")
    _require(headers.get("referrer-policy") == "no-referrer", "Missing Referrer-Policy on /")
    _require("permissions-policy" in headers, "Missing Permissions-Policy on /")
    _require(
        headers.get("cross-origin-opener-policy") == "same-origin",
        "Missing COOP header on /",
    )
    _require(
        headers.get("cross-origin-resource-policy") == "same-origin",
        "Missing CORP header on /",
    )

    html = body.decode("utf-8")
    _require("styles.css" in html, "HTML missing styles.css link")
    _require("app.js" in html, "HTML missing app.js script")
    _require("favicon.svg" in html, "HTML missing favicon.svg link")

    for asset in ("/styles.css", "/app.js", "/favicon.svg"):
        status, _, asset_body = _request(host, port, "GET", asset, timeout)
        _require(status == 200 and len(asset_body) > 0, f"Failed asset {asset}: {status}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Compose HTTP smoke tests.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8102")
    parser.add_argument("--timeout", type=float, default=5.0)
    args = parser.parse_args(argv)
    run_smoke_tests(args.base_url, timeout=args.timeout)
    print(f"Smoke tests passed against {args.base_url}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
