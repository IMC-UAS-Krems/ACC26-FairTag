"""Report worker: entrypoint for the Kubernetes CronJob (UC2 / F6), and the wiring
(owners: Jessica, CronJob run and metrics push; Lucía, build_orchestrator wiring).

Same image as the API, different command: `python -m fairtag.worker`.
It asks the Carbon Controller for the level once (GET /carbon/status), derives
from it whether queued work may run now and which model tier to use, then lets
the orchestrator process the PENDING reports. The orchestrator runs in every
level: outside GREEN it still makes reports that waited 24 h, with the small
model (carbon-design.md).

build_orchestrator() connects the orchestrator to the real collaborators; the
API uses it too (one orchestrator per process).

The CronJob pod ends after a few minutes, before Prometheus could scrape it. So at
the end it pushes its report counters (energy, CO2, failures, comment fallbacks)
to the Pushgateway (push_metrics, ADR-019). The Pushgateway keeps the values of the
last run. A failed push only logs a warning: the reports are saved anyway, and
each report keeps its own footprint.
"""

import logging
import sys
from contextlib import nullcontext
from dataclasses import dataclass

import httpx
from prometheus_client import CollectorRegistry, push_to_gateway

from fairtag.config import Settings, get_settings
from fairtag.domain import ModelTier
from fairtag.energy import CO2_GRAMS, CO2_PER_RUN, ENERGY_WH
from fairtag.logs import setup_logging
from fairtag.matching import MatchingAgent
from fairtag.orchestrator import Orchestrator
from fairtag.report_generator import COMMENT_FALLBACKS, PlotlyReportGenerator
from fairtag.reports import REPORT_FAILURES
from fairtag.scoring import score_catalogue
from fairtag.storage import build_stores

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


class HttpCarbonPolicy:
    """The orchestrator's CarbonPolicy: asks the Carbon Controller on every new audit."""

    def __init__(self, settings: Settings, client: httpx.Client) -> None:
        self.settings = settings
        self.client = client

    def signal(self) -> CarbonSignal:
        return carbon_signal(self.settings, self.client)


def build_orchestrator(settings: Settings) -> Orchestrator:
    """Wire the orchestrator with the real database, Carbon Controller, LLMs and report generator.

    Connects to the database (and creates the tables if missing), so it raises
    when the database cannot be reached; the API then answers 503 and tries again.
    """
    catalogues, reports = build_stores(settings)
    return Orchestrator(
        settings=settings,
        reports=reports,
        catalogues=catalogues,
        carbon=HttpCarbonPolicy(settings, httpx.Client(timeout=settings.http_timeout_s)),
        matcher=MatchingAgent.from_settings(settings),
        scorer=score_catalogue,
        report_generator=PlotlyReportGenerator.from_settings(settings),
    )


PUSH_JOB = "report-worker"  # job label in Prometheus (the scrape job uses honor_labels)
COMMENT_FALLBACK_KINDS = ("large_to_small", "no_model", "invalid_answer", "price_filter")
PUSHED_METRICS = (ENERGY_WH, CO2_GRAMS, CO2_PER_RUN, REPORT_FAILURES, COMMENT_FALLBACKS)


def push_metrics(settings: Settings, push=push_to_gateway) -> bool:
    """Push the report counters of this run to the Pushgateway; False if there is none or it fails."""
    if not settings.pushgateway_url:
        return False
    # Every run is a new process. A series that only appears when a report was made would
    # start at its first value, and increase() would miss that value. So every run pushes
    # every series (0 or this run's value), and Prometheus sees a normal counter with resets.
    for tier in ModelTier:
        for metric in (ENERGY_WH, CO2_GRAMS, CO2_PER_RUN):
            metric.labels("report", tier.value)
    for kind in COMMENT_FALLBACK_KINDS:
        COMMENT_FALLBACKS.labels(kind)
    registry = CollectorRegistry()
    for metric in PUSHED_METRICS:
        registry.register(metric)
    try:
        push(settings.pushgateway_url, job=PUSH_JOB, registry=registry, timeout=settings.http_timeout_s)
    except Exception as exc:  # boundary: the reports are saved; only the dashboard misses this run
        log.warning("could not push metrics to %s: %s", settings.pushgateway_url, exc)
        return False
    log.info("pushed report metrics to %s (job %s)", settings.pushgateway_url, PUSH_JOB)
    return True


def main(
    settings: Settings | None = None,
    client: httpx.Client | None = None,
    orchestrator: Orchestrator | None = None,
) -> int:
    settings = settings or get_settings()
    orchestrator = orchestrator or build_orchestrator(settings)
    # Our own client is closed at the end; a client passed in (tests) stays open.
    with nullcontext(client) if client else httpx.Client(timeout=settings.http_timeout_s) as carbon:
        signal = carbon_signal(settings, carbon)
    processed = orchestrator.process_pending_reports(
        queue_allowed=signal.queue_allowed, tier=signal.tier, intensity=signal.intensity
    )
    log.info("processed %d pending report(s)", processed)
    push_metrics(settings)
    return 0


if __name__ == "__main__":  # pragma: no cover
    setup_logging()
    sys.exit(main())
