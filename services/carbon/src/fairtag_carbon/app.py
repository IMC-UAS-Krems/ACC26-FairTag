"""Carbon Controller REST API (owner: Jessica, ADR-001, docs/carbon/carbon-design.md, section 4).

  GET  /carbon/status         -> level, intensity, zone, source, since
  GET  /carbon/tier           -> "large" (GREEN) | "small"
  GET  /carbon/queue-allowed  -> true only in GREEN (no caller at the moment, see below)
  POST /carbon/simulate       -> {"intensity": 250} or {"zone": "NO", "intensity": 80}
  GET  /metrics, /health

The rules themselves are in controller.py; this file only wires them to HTTP
and starts the 5-minute background loop.
"""

import logging
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Response
from prometheus_client import CONTENT_TYPE_LATEST
from pydantic import BaseModel, Field

from fairtag_carbon.config import Settings
from fairtag_carbon.controller import CarbonController


class SimulateRequest(BaseModel):
    intensity: float = Field(ge=0, le=2000)
    zone: str | None = None  # default: the zone llm-large is in now


def create_app(controller: CarbonController, start_loop: bool = False) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI):  # pragma: no cover - only runs in the real service
        stop = threading.Event()
        if start_loop:
            threading.Thread(target=controller.run_forever, args=(stop,), daemon=True).start()
        yield
        stop.set()

    app = FastAPI(title="FairTag Carbon Controller", lifespan=lifespan)

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok", "service": "carbon-controller"}

    @app.get("/carbon/status")
    def status() -> dict:
        return controller.status()

    @app.get("/carbon/tier")
    def tier() -> dict:
        return {"tier": "large" if controller.level == "GREEN" else "small"}

    # Kept on purpose for manual checks (curl, demo). No component calls it at the moment:
    # the Report CronJob reads the level from /carbon/status instead.
    @app.get("/carbon/queue-allowed")
    def queue_allowed() -> dict:
        level = controller.level
        return {"allowed": level == "GREEN", "reason": f"level {level}"}

    @app.post("/carbon/simulate")
    def simulate(req: SimulateRequest) -> dict:
        try:
            return controller.simulate(req.intensity, req.zone)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/metrics")
    def metrics() -> Response:
        return Response(controller.metrics(), media_type=CONTENT_TYPE_LATEST)

    return app


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
app = create_app(CarbonController(Settings.from_env()), start_loop=True)
