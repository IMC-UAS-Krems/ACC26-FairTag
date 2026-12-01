"""Report worker: entrypoint for the Kubernetes CronJob (UC2 / F6).

Same image as the API, different command: `python -m fairtag.worker`.
It asks the Carbon Controller for the level once (GET /carbon/status), derives
from it whether queued work may run now and which model tier to use, then lets
the orchestrator process the PENDING reports. The orchestrator runs in every
level: outside GREEN it still makes reports that waited 24 h, with the small
model (carbon-design.md).
"""

import logging
import sys
from contextlib import nullcontext
from dataclasses import dataclass

import httpx

from fairtag.config import Settings, get_settings
from fairtag.domain import ModelTier
from fairtag.orchestrator import Orchestrator

log = logging.getLogger("fairtag.worker")

LEVELS = {"GREEN", "AMBER", "RED"}  # the levels GET /carbon/status can answer


@dataclass(frozen=True)
class CarbonSignal:
    """Everything the report run needs from one GET /carbon/status."""

    queue_allowed: bool
    tier: ModelTier
    intensity: float | None  # gCO2/kWh for the CO2 estimate (ADR-019); None if unknown


FAIL_OPEN = CarbonSignal(False, ModelTier.SMALL, None)  # treated as AMBER (carbon-design.md)


def carbon_signal(settings: Settings, client: httpx.Client) -> CarbonSignal:
    """Ask the Carbon Controller once (`GET /carbon/status`) and derive every answer from it.

    GREEN        -> queue allowed, large model
    AMBER / RED  -> queue waits (only the 24 h rule), small model
    The intensity comes from the same answer, for the CO2 estimate.
    If the controller cannot be reached or gives an unexpected answer, we use
    AMBER: this matches the fail-open rule in carbon-design.md.
    """
    try:
        resp = client.get(f"{settings.carbon_url}/carbon/status")
        resp.raise_for_status()
        answer = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("carbon controller unreachable (%s); treating as AMBER, queue stays", exc)
        return FAIL_OPEN
    level = answer.get("level") if isinstance(answer, dict) else None
    if level not in LEVELS:
        log.warning("unexpected answer from the carbon controller: %r; treating as AMBER", answer)
        return FAIL_OPEN
    intensity = _intensity(answer.get("intensity"))
    log.info("carbon level %s, intensity %s gCO2/kWh", level, intensity)
    if level == "GREEN":
        return CarbonSignal(True, ModelTier.LARGE, intensity)
    return CarbonSignal(False, ModelTier.SMALL, intensity)


def _intensity(value: object) -> float | None:
    """The intensity as a number >= 0, or None: a bad value only loses the CO2 estimate, not the run."""
    if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
        log.warning("no usable carbon intensity in the answer: %r; CO2 is not estimated", value)
        return None
    return float(value)


def build_orchestrator(settings: Settings) -> Orchestrator | None:
    """Wire the orchestrator with the real Reports DB and report generator.

    Returns None until the Reports DB (Irena) exists; then the worker does nothing.
    """
    return None


def main(
    settings: Settings | None = None,
    client: httpx.Client | None = None,
    orchestrator: Orchestrator | None = None,
) -> int:
    settings = settings or get_settings()
    orchestrator = orchestrator or build_orchestrator(settings)
    if orchestrator is None:
        log.info("no Reports DB connected yet; nothing to process")
        return 0
    # Our own client is closed at the end; a client passed in (tests) stays open.
    with nullcontext(client) if client else httpx.Client(timeout=settings.http_timeout_s) as carbon:
        signal = carbon_signal(settings, carbon)
    processed = orchestrator.process_pending_reports(
        queue_allowed=signal.queue_allowed, tier=signal.tier, intensity=signal.intensity
    )
    log.info("processed %d pending report(s)", processed)
    return 0


if __name__ == "__main__":  # pragma: no cover
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    sys.exit(main())
