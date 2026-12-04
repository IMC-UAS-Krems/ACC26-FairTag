"""Scaling/redeployment hook REST API, called by the Carbon Controller (owner: Lucía, ADR-008, ADR-016).

  POST /scale                 {"deployment": "llm-large", "replicas": 0, "reason": "level RED"}
  POST /move                  {"deployment": "llm-large", "zone": "NO", "reason": "NO 100 g greener"}
  GET  /scale/{deployment}    desired/ready replicas, zone, rollout_complete (to measure switch time, N8)
  GET  /health, /metrics

Safety rules (least privilege, N3):
  - only deployments in SCALER_ALLOWED may be changed, replicas only 0..SCALER_MAX_REPLICAS,
    zones only from SCALER_ZONES
  - a move is refused (409) while the previous move/rollout is still running
  - if SCALER_TOKEN is set, callers must send it in the X-Scaler-Token header
  - RBAC in the cluster enforces the same deployment allow-list a second time
"""

import logging
import os
import secrets
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field
from functools import lru_cache

from fastapi import Depends, FastAPI, Header, HTTPException, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, generate_latest
from pydantic import BaseModel, Field

from fairtag_scaler.backends import BackendError, BackendKind, DryRunBackend, KubernetesBackend, ScaleBackend

# uvicorn only configures its own loggers; without this our "scale/move" lines
# (with timestamps and reasons, used to measure switch times) are not printed.
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("fairtag.scaler")


# ------------------------------------------------------------------ settings


def _env_list(name: str, default: str) -> tuple[str, ...]:
    """Comma-separated environment variable -> tuple, without blanks."""
    return tuple(item.strip() for item in os.environ.get(name, default).split(",") if item.strip())


@dataclass(frozen=True)
class Settings:
    # An unknown SCALER_BACKEND raises at startup instead of silently scaling the real cluster.
    backend: BackendKind = field(default_factory=lambda: BackendKind(os.environ.get("SCALER_BACKEND", "kubernetes")))
    namespace: str = field(default_factory=lambda: os.environ.get("POD_NAMESPACE", "fairtag"))
    allowed: tuple[str, ...] = field(default_factory=lambda: _env_list("SCALER_ALLOWED", "llm-large"))
    max_replicas: int = field(default_factory=lambda: int(os.environ.get("SCALER_MAX_REPLICAS", "1")))
    token: str = field(default_factory=lambda: os.environ.get("SCALER_TOKEN", ""))
    # Zone switch: empty = disabled (single-node cluster)
    zones: tuple[str, ...] = field(default_factory=lambda: _env_list("SCALER_ZONES", ""))
    zone_label: str = field(default_factory=lambda: os.environ.get("SCALER_ZONE_LABEL", "zone"))


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


@lru_cache(maxsize=1)
def get_backend() -> ScaleBackend:
    """The backend chosen by SCALER_BACKEND, created once per process."""
    settings = get_settings()
    if settings.backend == BackendKind.DRY_RUN:
        log.warning("SCALER_BACKEND=dry-run: nothing is really scaled or moved")
        return DryRunBackend(initial_zone=settings.zones[0] if settings.zones else None)
    return KubernetesBackend(settings.namespace, settings.zone_label)


def warm_up() -> None:
    """Create the backend and read the first allowed deployment once at startup.

    Importing the Kubernetes client, loading the ServiceAccount config and opening
    the first TLS connection takes several seconds. Doing it on the first request
    made the Carbon Controller's call time out (seen on minikube, 23.11.2026).
    Never fails startup: problems are logged, and requests report them as 502.
    """
    try:
        backend = get_backend()
        allowed = get_settings().allowed
        if allowed:
            status = backend.get(allowed[0])
            log.info("ready: %s has %d replica(s), zone %s", status.deployment, status.replicas, status.zone)
    except Exception as exc:  # boundary: startup must not crash on a missing cluster
        log.warning("backend not ready at startup: %s", exc)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    warm_up()
    yield


app = FastAPI(title="FairTag scaling hook", lifespan=lifespan)

# ------------------------------------------------------------------ metrics

SCALE_REQUESTS = Counter(
    "fairtag_scale_requests_total",
    "Scale/move requests by outcome",
    ["deployment", "action", "result"],  # action: scale | move; result: changed | unchanged | rejected | error
)
DESIRED = Gauge("fairtag_scaler_desired_replicas", "Last replica count set by the scaler", ["deployment"])
ZONE = Gauge(
    "fairtag_scaler_zone", "1 for the zone the deployment is pinned to, 0 for the others", ["deployment", "zone"]
)

# ------------------------------------------------------------------ checks


class ScaleRequest(BaseModel):
    deployment: str
    replicas: int = Field(ge=0)
    reason: str = ""


class MoveRequest(BaseModel):
    deployment: str
    zone: str
    reason: str = ""


def require_token(
    x_scaler_token: str | None = Header(default=None),
    settings: Settings = Depends(get_settings),
) -> None:
    """401 unless the caller sends SCALER_TOKEN (no token configured = open, e.g. docker compose)."""
    if settings.token and not secrets.compare_digest(x_scaler_token or "", settings.token):
        raise HTTPException(status_code=401, detail="missing or invalid X-Scaler-Token")


def _reject(deployment: str, action: str, status: int, detail: str) -> HTTPException:
    """Count the rejected request and build its HTTP error (the caller raises it)."""
    SCALE_REQUESTS.labels(deployment, action, "rejected").inc()
    return HTTPException(status_code=status, detail=detail)


def _check_allowed(deployment: str, action: str, settings: Settings) -> None:
    """403 for a deployment outside SCALER_ALLOWED."""
    if deployment not in settings.allowed:
        raise _reject(deployment, action, 403, f"deployment {deployment!r} may not be changed")


def _backend[T](action: str, deployment: str, method: Callable[..., T], *args: object) -> T:
    """Call the backend; a failure is counted, logged and returned as HTTP 502."""
    try:
        return method(deployment, *args)
    except BackendError as exc:
        SCALE_REQUESTS.labels(deployment, action, "error").inc()
        log.error("%s %s failed: %s", action, deployment, exc)
        raise HTTPException(status_code=502, detail=str(exc)) from exc


def _count(deployment: str, action: str, changed: bool) -> None:
    SCALE_REQUESTS.labels(deployment, action, "changed" if changed else "unchanged").inc()


# ------------------------------------------------------------------ routes


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "scaler"}


@app.get("/scale/{deployment}", dependencies=[Depends(require_token)])
def get_scale(
    deployment: str,
    settings: Settings = Depends(get_settings),
    backend: ScaleBackend = Depends(get_backend),
) -> dict:
    """Replicas, zone and rollout state of an allowed deployment."""
    _check_allowed(deployment, "read", settings)
    return asdict(_backend("read", deployment, backend.get))


@app.post("/scale", dependencies=[Depends(require_token)])
def scale(
    req: ScaleRequest,
    settings: Settings = Depends(get_settings),
    backend: ScaleBackend = Depends(get_backend),
) -> dict:
    """Set the replica count; 422 above SCALER_MAX_REPLICAS."""
    _check_allowed(req.deployment, "scale", settings)
    if req.replicas > settings.max_replicas:
        raise _reject(req.deployment, "scale", 422, f"replicas must be between 0 and {settings.max_replicas}")
    before = _backend("scale", req.deployment, backend.get)
    changed = before.replicas != req.replicas
    if changed:  # idempotent: no API call if nothing changes
        _backend("scale", req.deployment, backend.set, req.replicas)

    _count(req.deployment, "scale", changed)
    DESIRED.labels(req.deployment).set(req.replicas)
    log.info(
        "scale %s: %d -> %d (changed=%s, reason=%r)", req.deployment, before.replicas, req.replicas, changed, req.reason
    )
    return {
        "deployment": req.deployment,
        "previous_replicas": before.replicas,
        "replicas": req.replicas,
        "changed": changed,
    }


@app.post("/move", dependencies=[Depends(require_token)])
def move(
    req: MoveRequest,
    settings: Settings = Depends(get_settings),
    backend: ScaleBackend = Depends(get_backend),
) -> dict:
    """Pin the deployment to a zone from SCALER_ZONES; 409 while zones are off or a rollout runs."""
    _check_allowed(req.deployment, "move", settings)
    if not settings.zones:
        raise _reject(req.deployment, "move", 409, "zone switching is disabled (SCALER_ZONES is empty)")
    if req.zone not in settings.zones:
        raise _reject(req.deployment, "move", 422, f"zone must be one of {', '.join(settings.zones)}")
    before = _backend("move", req.deployment, backend.get)
    changed = before.zone != req.zone
    if changed and not before.rollout_complete:
        # Don't stack moves: wait until the previous pod switch has finished.
        raise _reject(req.deployment, "move", 409, "previous rollout still in progress, try again later")
    if changed:
        _backend("move", req.deployment, backend.set_zone, req.zone)

    _count(req.deployment, "move", changed)
    for zone in settings.zones:
        ZONE.labels(req.deployment, zone).set(1 if zone == req.zone else 0)
    log.info("move %s: %s -> %s (changed=%s, reason=%r)", req.deployment, before.zone, req.zone, changed, req.reason)
    return {"deployment": req.deployment, "previous_zone": before.zone, "zone": req.zone, "changed": changed}


@app.get("/metrics")
def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
