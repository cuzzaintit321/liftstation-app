import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = REPO_ROOT / "backend" / "web"
BACKEND_DIR = REPO_ROOT / "backend"


def test_index_html_has_semantics_a11y_and_no_inline_assets():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")

    assert "<style" not in html.lower()
    assert re.search(r"<script(?![^>]*\bsrc=)", html, re.IGNORECASE) is None
    assert re.search(r"\son[a-z]+\s*=", html, re.IGNORECASE) is None
    assert re.search(r"\sstyle\s*=", html, re.IGNORECASE) is None

    assert 'href="#main-content"' in html
    assert "<main " in html
    assert '<label class="search-label" for="search">' in html
    assert 'role="status"' in html
    assert 'aria-live="polite"' in html
    assert 'id="error-banner"' in html
    assert 'id="retry-button"' in html
    assert 'href="./favicon.svg"' in html
    assert 'href="./styles.css"' in html
    assert 'src="./app.js"' in html


def test_app_js_uses_safe_dom_apis_without_innerhtml():
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")

    forbidden_patterns = [
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write",
        "eval(",
        "new Function",
    ]
    for pattern in forbidden_patterns:
        assert pattern not in js, f"Forbidden DOM/JS pattern found: {pattern}"

    assert "noopener noreferrer" in js
    assert "new URL(" in js
    assert "Number.isFinite" in js
    assert "replaceChildren" in js


def test_styles_css_and_favicon_exist():
    css = (WEB_DIR / "styles.css").read_text(encoding="utf-8")
    svg = (WEB_DIR / "favicon.svg").read_text(encoding="utf-8")

    assert ":focus-visible" in css
    assert ".skip-link" in css
    assert "prefers-reduced-motion" in css
    assert "<svg" in svg


def test_nginx_conf_enforces_strict_headers_and_limits():
    conf = (BACKEND_DIR / "nginx.conf").read_text(encoding="utf-8")

    assert "listen 8080;" in conf
    assert "server_tokens off;" in conf
    assert "Content-Security-Policy" in conf
    assert "script-src 'self'" in conf
    assert "style-src 'self'" in conf
    assert "unsafe-inline" not in conf
    assert "Permissions-Policy" in conf
    assert "Cross-Origin-Opener-Policy" in conf
    assert "Cross-Origin-Resource-Policy" in conf
    assert "X-Content-Type-Options" in conf
    assert "X-Frame-Options" in conf
    assert "Referrer-Policy" in conf
    assert "limit_req_zone" in conf
    assert "limit_conn_zone" in conf
    assert "limit_req " in conf
    assert "limit_conn " in conf


def test_container_and_dependency_hardening_invariants():
    dockerfile = (BACKEND_DIR / "api" / "Dockerfile").read_text(encoding="utf-8")
    dockerignore = (BACKEND_DIR / ".dockerignore").read_text(encoding="utf-8")
    compose = (BACKEND_DIR / "docker-compose.yml").read_text(encoding="utf-8")
    requirements = (BACKEND_DIR / "requirements.txt").read_text(encoding="utf-8")

    assert "USER 10001:10001" in dockerfile
    assert "HEALTHCHECK" in dockerfile
    assert "--timeout-graceful-shutdown" in dockerfile
    assert ".env" in dockerignore
    assert "liftstations.txt" in dockerignore

    assert "nginxinc/nginx-unprivileged:1.27-alpine" in compose
    assert "127.0.0.1:8102:8080" in compose
    assert "read_only: true" in compose
    assert "cap_drop: [ALL]" in compose
    assert "no-new-privileges:true" in compose
    assert "internal: true" in compose
    assert "mem_limit:" in compose
    assert "pids_limit:" in compose
    assert "stop_grace_period:" in compose

    req_lines = [
        line.strip()
        for line in requirements.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert len(req_lines) == 4
    for pkg in ("fastapi==", "uvicorn==", "psycopg2-binary==", "geopy=="):
        assert any(line.startswith(pkg) for line in req_lines), f"Missing pinned package: {pkg}"
