"""FastAPI entrypoint.

DevOps skeleton: exposes the endpoints that Kubernetes and Prometheus rely on
(`/health`, `/metrics`). The analysis endpoints (`/analyses/...`) are added by
the backend team on top of this file.
"""

import time

from fastapi import FastAPI, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

from fairtag.config import get_settings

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


@app.middleware("http")
async def record_metrics(request: Request, call_next):
    start = time.perf_counter()
    response = await call_next(request)
    path = request.url.path
    if path != "/metrics":  # don't measure Prometheus scraping itself
        LATENCY.labels(request.method, path).observe(time.perf_counter() - start)
        REQUESTS.labels(request.method, path, str(response.status_code)).inc()
    return response


@app.get("/health")
def health() -> dict:
    """Liveness/readiness probe target. Also shows which version CD deployed."""
    return {"status": "ok", "service": "fairtag-api", "version": settings.app_version}


@app.get("/metrics")
def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
