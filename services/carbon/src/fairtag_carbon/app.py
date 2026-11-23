"""PLACEHOLDER Carbon Controller (to be replaced by Jessica's implementation).

Implements only the interface from docs/carbon/carbon-design.md so the rest of
the stack (API, worker, CI/CD carbon gate, Grafana) can be built and demoed:

  GET  /carbon/status         -> level, intensity, source
  GET  /carbon/tier           -> "large" | "small"
  GET  /carbon/queue-allowed  -> may queued full reports run now?
  POST /carbon/simulate       -> demo hook: force an intensity value
  GET  /metrics, /health

On every /carbon/simulate it also calls the scaling hook (SCALER_URL):
llm-large -> 0 replicas on RED, 1 otherwise (carbon-design.md table). This is
the reference call for Jessica's real controller.

Not implemented here (Jessica's part): Electricity Maps polling, hysteresis,
24 h max-wait rule.
"""

import logging
import os
from datetime import UTC, datetime

import httpx
from fastapi import FastAPI, Response
from prometheus_client import CONTENT_TYPE_LATEST, Gauge, generate_latest
from pydantic import BaseModel, Field

GREEN_BELOW = float(os.environ.get("CARBON_GREEN_BELOW", "150"))
RED_ABOVE = float(os.environ.get("CARBON_RED_ABOVE", "300"))
LEVEL_CODES = {"GREEN": 0, "AMBER": 1, "RED": 2}
SCALER_URL = os.environ.get("SCALER_URL", "")  # empty = don't scale (e.g. unit tests)
SCALER_TOKEN = os.environ.get("SCALER_TOKEN", "")

log = logging.getLogger("fairtag.carbon")

app = FastAPI(title="FairTag Carbon Controller (placeholder)")

INTENSITY = Gauge("carbon_intensity_gco2_per_kwh", "Current grid carbon intensity")
LEVEL = Gauge("carbon_level", "Carbon level: 0=GREEN, 1=AMBER, 2=RED")

_state = {
    "intensity": float(os.environ.get("CARBON_SIMULATED_INTENSITY", "200")),
    "source": "simulated",
    "since": datetime.now(UTC).isoformat(timespec="seconds"),
}


def classify(intensity: float) -> str:
    if intensity < GREEN_BELOW:
        return "GREEN"
    if intensity > RED_ABOVE:
        return "RED"
    return "AMBER"


def _level() -> str:
    level = classify(_state["intensity"])
    INTENSITY.set(_state["intensity"])
    LEVEL.set(LEVEL_CODES[level])
    return level


def request_scaling(level: str, scaler_url: str = SCALER_URL, client: httpx.Client | None = None) -> dict | None:
    """Ask the scaling hook to switch llm-large on/off for this level.

    Never raises: if the scaler is down the controller keeps working and the
    next level change retries (the scaler is idempotent).
    """
    if not scaler_url:
        return None
    replicas = 0 if level == "RED" else 1
    client = client or httpx.Client(timeout=5)
    try:
        resp = client.post(
            f"{scaler_url}/scale",
            json={"deployment": "llm-large", "replicas": replicas, "reason": f"level {level}"},
            headers={"X-Scaler-Token": SCALER_TOKEN} if SCALER_TOKEN else {},
        )
        resp.raise_for_status()
        return resp.json()
    except httpx.HTTPError as exc:
        log.warning("scaling request failed: %s", exc)
        return {"error": str(exc)}


class SimulateRequest(BaseModel):
    intensity: float = Field(ge=0, le=2000)


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "service": "carbon-controller"}


@app.get("/carbon/status")
def status() -> dict:
    return {
        "level": _level(),
        "intensity": _state["intensity"],
        "source": _state["source"],
        "since": _state["since"],
    }


@app.get("/carbon/tier")
def tier() -> dict:
    return {"tier": "large" if _level() == "GREEN" else "small"}


@app.get("/carbon/queue-allowed")
def queue_allowed() -> dict:
    level = _level()
    return {"allowed": level == "GREEN", "reason": f"level {level}"}


@app.post("/carbon/simulate")
def simulate(req: SimulateRequest) -> dict:
    _state["intensity"] = req.intensity
    _state["since"] = datetime.now(UTC).isoformat(timespec="seconds")
    result = status()
    result["scaling"] = request_scaling(result["level"])
    return result


@app.get("/metrics")
def metrics() -> Response:
    _level()  # refresh gauges before scraping
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
