"""FairTag REST API: the audit routes and the endpoints Kubernetes and Prometheus need (owner: Lucía, ADR-003).

Routes (docs/api/api-spec.md); each one calls one orchestrator method:

    GET  /brands               brands(brand)             200 the key's brand and its catalogue (or [])
    POST /audits               analyse_brand(brand)      200 complete or failed · 202 report pending or running
    GET  /audits               list_audits(brand)        200 the brand's past audits, newest first
    GET  /audits/{id}          get_audit(id, brand)      200 audit JSON without the full report
    GET  /audits/{id}/report   get_report(id, brand)     200 full report · 202 still pending · 409 failed
    GET  /health, /metrics     no key (probes and Prometheus)

Design notes:
  - Auth (N3): every audit route needs the header X-API-Key. Each key belongs to
    one brand, so the brand always comes from the key, never from the request.
    Keys come from API_KEYS ("key:brand,key:brand") in the fairtag-secrets Secret.
  - An audit of another brand answers 404, exactly like an unknown id.
  - Only this module maps errors to HTTP status codes; the orchestrator raises
    its own exceptions.
  - Stateless: nothing is kept between requests, so 1-3 replicas can run (N2).
  - Live logs: every audit route logs a start and an end line with the same
    request id (fairtag.logs), also sent back as X-Request-ID. Probes and
    Prometheus scrapes are not logged: they come every few seconds and would
    hide what matters.
"""

import hmac
import logging
import time
from collections.abc import Awaitable, Callable
from functools import lru_cache
from typing import Annotated

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Request, Response, Security
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

from fairtag.config import get_settings
from fairtag.domain import AuditStatus
from fairtag.logs import new_request_id, request_id, setup_logging
from fairtag.orchestrator import AuditNotFound, AuditRunning, BrandNotFound, Orchestrator, ReportFailed
from fairtag.reports import update_queue_metrics
from fairtag.scoring import ScoringError
from fairtag.worker import build_orchestrator

setup_logging()  # before anything logs; uvicorn only configures its own loggers
log = logging.getLogger("fairtag.api")
settings = get_settings()
RETRY_AFTER_S = 30  # "audit running": the frontend asks again after this; matching takes minutes
app = FastAPI(title="FairTag API", version=settings.app_version)

REQUESTS = Counter(
    "fairtag_http_requests_total",
    "HTTP requests handled by the API",
    ["method", "path", "status"],
)
LATENCY = Histogram(
    "fairtag_http_request_duration_seconds",
    "HTTP request latency (used for the p95 SLOs S2/S3)",
    ["method", "path"],
)
UNMATCHED_PATH = "unmatched"  # label for unknown URLs, so scanners cannot create one time series per URL
QUIET_PATHS = {"/health", "/metrics"}  # called every few seconds by Kubernetes and Prometheus: not logged
REQUEST_ID_HEADER = "X-Request-ID"


class ApiKeyError(ValueError):
    """API_KEYS is not a list of "key:brand" entries."""


@app.middleware("http")
async def observe_request(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    """Request id, one log line at the start and one at the end, and the HTTP metrics."""
    token = request_id.set(new_request_id(request.headers.get(REQUEST_ID_HEADER)))
    quiet = request.url.path in QUIET_PATHS
    try:
        if not quiet:
            log.info("%s %s started", request.method, request.url.path)
        start = time.perf_counter()
        response = await call_next(request)
        elapsed = time.perf_counter() - start
        route = request.scope.get("route")
        path = route.path if route else UNMATCHED_PATH  # "/audits/{audit_id}", not one label per audit id
        if path != "/metrics":  # don't measure Prometheus scraping itself
            LATENCY.labels(request.method, path).observe(elapsed)
            REQUESTS.labels(request.method, path, str(response.status_code)).inc()
        if not quiet:
            brand = getattr(request.state, "brand_id", None)  # set by caller_brand() once the key is checked
            log.info(
                "%s %s %d in %.1f s (brand %r)", request.method, request.url.path, response.status_code, elapsed, brand
            )
        response.headers[REQUEST_ID_HEADER] = request_id.get()
        return response
    finally:
        request_id.reset(token)


# ------------------------------------------------------------------ auth


def parse_api_keys(raw: str) -> dict[str, str]:
    """ "key1:brand1,key2:brand2" -> {key: brand}. Empty -> no keys, so every audit route answers 401."""
    keys: dict[str, str] = {}
    for position, entry in enumerate(filter(None, (e.strip() for e in raw.split(","))), start=1):
        key, _, brand = entry.partition(":")
        # The message names the position only: the entry contains a secret key.
        if not key or not brand:
            raise ApiKeyError(f"API_KEYS entry {position} must be 'key:brand'")
        if key in keys:
            raise ApiKeyError(f"API_KEYS entry {position} repeats a key (one brand per key)")
        keys[key] = brand
    return keys


API_KEYS = parse_api_keys(settings.api_keys)  # parsed at startup: a broken Secret stops the pod, not a request


def get_api_keys() -> dict[str, str]:
    return API_KEYS


def caller_brand(
    request: Request,
    api_key: Annotated[str | None, Security(APIKeyHeader(name="X-API-Key", auto_error=False))],
    keys: Annotated[dict[str, str], Depends(get_api_keys)],
) -> str:
    """The brand of the caller's API key; missing or unknown key -> 401."""
    if api_key:
        for key, brand in keys.items():
            if hmac.compare_digest(key.encode(), api_key.encode()):  # constant time: no timing hint about keys
                request.state.brand_id = brand  # for the end-of-request log line
                return brand
    raise HTTPException(401, "missing or unknown API key", headers={"WWW-Authenticate": "X-API-Key"})


# ------------------------------------------------------------------ orchestrator


@lru_cache(maxsize=1)
def _orchestrator() -> Orchestrator:
    return build_orchestrator(settings)  # once per process; an error is not cached, so the next request retries


def get_orchestrator() -> Orchestrator:
    try:
        return _orchestrator()
    except Exception as exc:  # boundary: e.g. the database is not up yet; the API itself stays alive
        log.exception("orchestrator not available")
        raise HTTPException(503, "the database is not reachable yet, try again shortly") from exc


Brand = Annotated[str, Depends(caller_brand)]
Orch = Annotated[Orchestrator, Depends(get_orchestrator)]


@app.exception_handler(AuditNotFound)
@app.exception_handler(BrandNotFound)
def not_found(request: Request, exc: LookupError) -> JSONResponse:
    return JSONResponse({"detail": str(exc)}, status_code=404)


@app.exception_handler(ScoringError)
def unscorable(request: Request, exc: ScoringError) -> JSONResponse:
    return JSONResponse({"detail": f"catalogue cannot be scored: {exc}"}, status_code=422)


@app.exception_handler(ReportFailed)
def report_failed(request: Request, exc: ReportFailed) -> JSONResponse:
    return JSONResponse({"detail": str(exc)}, status_code=409)


@app.exception_handler(AuditRunning)
def audit_running(request: Request, exc: AuditRunning) -> JSONResponse:
    """Not an error: the first request is still matching. Never stored, so AuditStatus has no 'running'."""
    log.info("%s; answered 202 running", exc)
    return JSONResponse(
        {"status": "running", "detail": str(exc)}, status_code=202, headers={"Retry-After": str(RETRY_AFTER_S)}
    )


@app.exception_handler(psycopg.OperationalError)
def database_down(request: Request, exc: psycopg.OperationalError) -> JSONResponse:
    """The database went away after startup (e.g. a Postgres restart): temporary, so 503, not 500."""
    log.warning("database not reachable: %s", exc)
    return JSONResponse({"detail": "the database is not reachable, try again shortly"}, status_code=503)


def _status_code(status: AuditStatus) -> int:
    """202 while the report waits for a greener grid; otherwise 200 (FAILED: the score is final, no report)."""
    return 202 if status == AuditStatus.REPORT_PENDING else 200


# ------------------------------------------------------------------ routes


@app.get("/health")
def health() -> dict[str, str]:
    """Liveness/readiness probe target. Also shows which version CD deployed."""
    return {"status": "ok", "service": "fairtag-api", "version": settings.app_version}


@app.get("/metrics")
def metrics() -> Response:
    """All metrics, plus the report-queue gauges: the report CronJob pod lives too short to be scraped."""
    try:
        update_queue_metrics(_orchestrator().reports)
    except Exception:  # boundary: a database hiccup must not fail the whole scrape
        log.exception("report-queue metrics not updated; the gauges keep their last value")
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/brands")
def list_brands(brand_id: Brand, orchestrator: Orch) -> list[dict]:
    """The key's brand (a list, so the format still works with several brands per key)."""
    # No display name is stored with a catalogue, so the brand id is the name.
    return [
        {
            "brand_id": b.brand_id,
            "name": b.brand_id,
            "product_count": b.product_count,
            "catalogue_version": b.catalogue_version,
            "imported_at": b.imported_at.isoformat(),
        }
        for b in orchestrator.brands(brand_id)
    ]


@app.get("/audits")
def list_audits(brand_id: Brand, orchestrator: Orch) -> list[dict]:
    """Short entries for the frontend's past-audits list, newest first."""
    return [
        {
            "audit_id": a.audit_id,
            "created_at": a.created_at.isoformat(),  # same format as the other routes
            "status": a.status,
            "score": a.result.get("score"),
            "model_tier": a.model_tier,
        }
        for a in orchestrator.list_audits(brand_id)
    ]


@app.post("/audits")
def create_audit(brand_id: Brand, orchestrator: Orch) -> JSONResponse:
    """Audit the caller's catalogue (UC1). No body: the brand comes from the key."""
    audit = orchestrator.analyse_brand(brand_id)
    return JSONResponse(jsonable_encoder(audit), status_code=_status_code(audit.status))


@app.get("/audits/{audit_id}")
def read_audit(audit_id: str, brand_id: Brand, orchestrator: Orch) -> dict:
    """The stored audit without the full report (UC3)."""
    audit = jsonable_encoder(orchestrator.get_audit(audit_id, brand_id))
    del audit["report"]
    return audit


@app.get("/audits/{audit_id}/report")
def read_report(audit_id: str, brand_id: Brand, orchestrator: Orch) -> JSONResponse:
    """The full report, or how long it has been waiting (UC3). Never generated here."""
    view = orchestrator.get_report(audit_id, brand_id)
    return JSONResponse(jsonable_encoder(view.to_dict()), status_code=_status_code(view.status))
