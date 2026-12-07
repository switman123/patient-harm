"""Reviewer web UI: the queue, a stored review with its evidence, and the decision form (build step 4g).

Why a web layer at all: the CLI could already record decisions, but a physician deciding on an
urgent review needs to see the item as reviewed, every claim with the judge's citations and the
two reviewers' severities, every finding, earlier decisions and every model call behind the
result, on one page. The page shows the stored record (the same rows an audit reads), never a
re-run, and it can only record a decision: nothing here edits, approves or re-reviews an item.

Server-rendered HTML with no JavaScript and no CORS: every page is same-origin, so no other site
may read a page (or its form token). Item text is on these pages, so the app binds to this machine
by default (main_harm_review_web.py), answers only to Web:AllowedHosts (against DNS rebinding),
sends no-store / no-referrer / strict CSP headers, and posts decisions with a per-process CSRF token.
Logging is configured by the entry point, not here, so importing the app in tests has no side effects.
Identity is still the name the person types (plus the address and browser, and the server's OS
user and database login); ABP sign-in replaces it before the app is hosted anywhere shared.
"""

import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from api import web
from utils.config_loader import config

logger = logging.getLogger(__name__)

SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; script-src 'none'; style-src 'self'; img-src 'self'; "
                               "form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",  # pages carry item text: never kept in a browser or proxy cache
}



@asynccontextmanager
async def lifespan(app: FastAPI):
    """Request spans to New Relic when Telemetry:NewRelic is on (main_harm_review_web.py checks the
    settings first, so a bad key stops the server before it serves anything)."""
    from services import telemetry_newrelic_service

    app.state.apm = (telemetry_newrelic_service.NewRelicSink.from_config(web=True)
                     if telemetry_newrelic_service.web_apm_enabled() else None)
    logger.info("web request spans: %s", "New Relic" if app.state.apm else "off")
    try:
        yield
    finally:
        if app.state.apm is not None:
            app.state.apm.shutdown(float(config.get("Telemetry:ShutdownTimeoutSeconds", 30)))


app = FastAPI(title="Patient harm review", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


def allowed_host(host_header: str | None) -> bool:
    """The Host header (port removed) must be one of Web:AllowedHosts: a page reached through some
    other name (DNS rebinding) is refused. Read per request so config changes and tests apply."""
    if not host_header:
        return False
    host = host_header.rsplit(":", 1)[0] if not host_header.endswith("]") else host_header
    host = host.strip("[]").lower()
    return host in {h.lower() for h in config.get("Web:AllowedHosts", ["127.0.0.1", "localhost"])}


@app.middleware("http")
async def security_headers(request: Request, call_next):
    started = time.perf_counter()
    if allowed_host(request.headers.get("host")):
        response = await call_next(request)
    else:
        response = PlainTextResponse("host not allowed", status_code=400)
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    latency_ms = (time.perf_counter() - started) * 1000
    logger.info("%s %s %s %.0fms from %s", request.method, request.url.path, response.status_code, latency_ms,
                request.client.host if request.client else "-")
    _record_request(request, response.status_code, latency_ms)
    return response


def _record_request(request: Request, status_code: int, latency_ms: float) -> None:
    """One request span (method, route template, status, latency): never the path's values, query,
    form or client address. Monitoring never breaks a page."""
    apm = getattr(request.app.state, "apm", None)
    if apm is None:
        return
    route = getattr(request.scope.get("route"), "path", None) or "unmatched"
    try:
        apm.record_request(request.method, route, status_code, latency_ms)
    except Exception:  # noqa: BLE001 - monitoring never breaks a page
        logger.exception("request span failed")


app.mount("/static", StaticFiles(directory=web.STATIC_DIR), name="static")

from api import routes  # noqa: E402 - routes use `app`'s templates and handlers; must follow app creation

app.include_router(routes.router)
routes.register_error_handlers(app)


@app.get("/healthz", response_class=HTMLResponse, include_in_schema=False)
def healthz() -> str:
    return "ok"
