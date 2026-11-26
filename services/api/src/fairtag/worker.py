"""Report worker: entrypoint for the Kubernetes CronJob (UC2 / F6).

Same image as the API, different command: `python -m fairtag.worker`.
It asks the Carbon Controller whether queued work may run now and which model
tier to use, then lets the orchestrator process the PENDING reports. The
orchestrator runs in every level: outside GREEN it still makes reports that
waited 24 h, with the small model (carbon-design.md).
"""

import logging
import sys

import httpx

from fairtag.config import Settings, get_settings
from fairtag.domain import ModelTier
from fairtag.orchestrator import Orchestrator

log = logging.getLogger("fairtag.worker")


def queue_allowed(settings: Settings, client: httpx.Client | None = None) -> bool:
    """Ask the Carbon Controller `GET /carbon/queue-allowed`.

    If the controller cannot be reached we do NOT process the queue: this
    matches the fail-open rule in carbon-design.md (unknown signal = AMBER,
    and AMBER keeps full reports queued).
    """
    client = client or httpx.Client(timeout=settings.http_timeout_s)
    try:
        resp = client.get(f"{settings.carbon_url}/carbon/queue-allowed")
        resp.raise_for_status()
        data = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("carbon controller unreachable (%s); treating as AMBER, queue stays", exc)
        return False
    log.info("carbon controller says allowed=%s reason=%s", data.get("allowed"), data.get("reason"))
    return bool(data.get("allowed"))


def get_tier(settings: Settings, client: httpx.Client | None = None) -> ModelTier:
    """Ask the Carbon Controller `GET /carbon/tier`; unreachable = AMBER = "small"."""
    client = client or httpx.Client(timeout=settings.http_timeout_s)
    try:
        resp = client.get(f"{settings.carbon_url}/carbon/tier")
        resp.raise_for_status()
        tier = resp.json().get("tier")
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("carbon controller unreachable (%s); using the small model", exc)
        return ModelTier.SMALL
    return ModelTier.LARGE if tier == "large" else ModelTier.SMALL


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
    client = client or httpx.Client(timeout=settings.http_timeout_s)
    allowed = queue_allowed(settings, client)
    tier = get_tier(settings, client)
    processed = orchestrator.process_pending_reports(queue_allowed=allowed, tier=tier)
    log.info("processed %d pending report(s)", processed)
    return 0


if __name__ == "__main__":  # pragma: no cover
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    sys.exit(main())
