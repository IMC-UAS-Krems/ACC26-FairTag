"""FairTag REST API: the audit routes and the endpoints Kubernetes and Prometheus need (owner: Lucía, ADR-003).

Routes (docs/api/api-spec.md); each one calls one orchestrator method:

    POST /audits               analyse_brand(brand)      200 complete · 202 report pending
    GET  /audits/{id}          get_audit(id, brand)      200 audit JSON without the full report
    GET  /audits/{id}/report   get_report(id, brand)     200 full report · 202 still pending
    GET  /health, /metrics     no key (probes and Prometheus)

Design notes:
  - Auth (N3): every audit route needs the header X-API-Key. Each key belongs to
    one brand, so the brand always comes from the key, never from the request.
    Keys come from API_KEYS ("key:brand,key:brand") in the fairtag-secrets Secret.
  - An audit of another brand answers 404, exactly like an unknown id.
  - Only this module maps errors to HTTP status codes; the orchestrator raises
    its own exceptions.
  - Stateless: nothing is kept between requests, so 1-3 replicas can run (N2).
"""

import hmac
import time
from functools import lru_cache
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request, Response, Security
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

from fairtag.config import get_settings
from fairtag.domain import AuditStatus
from fairtag.orchestrator import AuditNotFound, BrandNotFound, Orchestrator
from fairtag.scoring import ScoringError
from fairtag.worker import build_orchestrator

settings = get_settings()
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


class ApiKeyError(ValueError):
    """API_KEYS is not a list of "key:brand" entries."""


@app.middleware("http")
async def record_metrics(request: Request, call_next):
    start = time.perf_counter()
    response = await call_next(request)
    route = request.scope.get("route")
    path = route.path if route else UNMATCHED_PATH  # "/audits/{audit_id}", not one label per audit id
    if path != "/metrics":  # don't measure Prometheus scraping itself
        LATENCY.labels(request.method, path).observe(time.perf_counter() - start)
        REQUESTS.labels(request.method, path, str(response.status_code)).inc()
    return response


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
    api_key: Annotated[str | None, Security(APIKeyHeader(name="X-API-Key", auto_error=False))],
    keys: Annotated[dict[str, str], Depends(get_api_keys)],
) -> str:
    """The brand of the caller's API key; missing or unknown key -> 401."""
    if api_key:
        for key, brand in keys.items():
            if hmac.compare_digest(key.encode(), api_key.encode()):  # constant time: no timing hint about keys
                return brand
    raise HTTPException(401, "missing or unknown API key", headers={"WWW-Authenticate": "X-API-Key"})


# ------------------------------------------------------------------ orchestrator


@lru_cache(maxsize=1)
def _orchestrator() -> Orchestrator | None:
    return build_orchestrator(settings)  # one per process: the stores keep their DB connections


def get_orchestrator() -> Orchestrator:
    orchestrator = _orchestrator()
    if orchestrator is None:
        raise HTTPException(503, "the Reports DB is not connected yet")
    return orchestrator


Brand = Annotated[str, Depends(caller_brand)]
Orch = Annotated[Orchestrator, Depends(get_orchestrator)]


@app.exception_handler(AuditNotFound)
@app.exception_handler(BrandNotFound)
def not_found(request: Request, exc: LookupError) -> JSONResponse:
    return JSONResponse({"detail": str(exc)}, status_code=404)


@app.exception_handler(ScoringError)
def unscorable(request: Request, exc: ScoringError) -> JSONResponse:
    return JSONResponse({"detail": f"catalogue cannot be scored: {exc}"}, status_code=422)


def _status_code(status: AuditStatus) -> int:
    """200 when the full report is there, 202 while it waits for a greener grid."""
    return 200 if status == AuditStatus.COMPLETE else 202


# ------------------------------------------------------------------ routes


@app.get("/health")
def health() -> dict:
    """Liveness/readiness probe target. Also shows which version CD deployed."""
    return {"status": "ok", "service": "fairtag-api", "version": settings.app_version}


@app.get("/metrics")
def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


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
