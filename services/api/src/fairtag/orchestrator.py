"""Main Orchestrator: decides the path of every audit (owner: Lucía, ADR-003).

It does not do the work itself: it calls the components that own each step,
in the order of the sequence diagrams in docs/diagrams/sequence/.

UC1 analyse_brand() (seq_analyse_brand, "Analyse brand"):

    1. cache       catalogue version -> stored audit of that version? return it (ADR-004, N5):
                   the complete one, else the newest pending or failed one, so a red grid
                   never runs the LLM twice for the same catalogue
    2. tier        ask the Carbon Controller: large (GREEN) or small (AMBER / RED)
    3. match       load the products, find women's/men's pairs with that tier (ADR-005)
    4. score       fixed formula, same pairs -> same score (N1)
    5. report      large: full report now -> COMPLETE
                   small: score only      -> REPORT_PENDING (the report CronJob makes it later)

UC2 process_pending_reports() (seq_process_pending_reports, "Process pending reports"):
called by the report CronJob (fairtag.worker); 24 h rule from carbon-design.md, 20 min time budget.

UC3 get_audit() / get_report() / list_audits() / brands(): read stored data only, never run an LLM.

Design notes:
  - Dependencies are passed in (constructor), not created here: each one is
    owned by another person and can be replaced by a fake in the tests.
  - The carbon rules live only in the Carbon Controller (ADR-001); the
    orchestrator only acts on the tier it gets back.
  - A brand only sees its own audits (N3): an audit of another brand raises
    the same AuditNotFound as an unknown id, so ids of other brands cannot be probed.
  - If the full report fails on a GREEN grid, the audit is saved as
    REPORT_PENDING instead: the user still gets the score and the CronJob retries.
  - The real collaborators are wired in fairtag.worker.build_orchestrator().
  - Live view: every step of an audit writes one INFO line (with the request id
    from fairtag.logs), and fairtag_audits_in_progress shows the audits matching now.
"""

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Protocol

from prometheus_client import Counter, Gauge

from fairtag.config import Settings
from fairtag.domain import AuditRecord, AuditStatus, BrandInfo, ModelTier, Pair
from fairtag.energy import Footprint, measure
from fairtag.interfaces import CatalogueStore, Matcher, ReportStore
from fairtag.reports import REPORT_FAILURES, ReportGenerator
from fairtag.scoring import CatalogueScore

if TYPE_CHECKING:  # the worker imports this module, so only for the type hints
    from fairtag.worker import CarbonSignal

log = logging.getLogger("fairtag.orchestrator")

# Promised in api-spec.md, proposed in data-ai-design.md; Grafana compares GREEN / RED / cache hits.
AUDITS = Counter("fairtag_audits_total", "Audits answered by analyse_brand()", ["tier", "cache_hit"])
IN_PROGRESS = Gauge("fairtag_audits_in_progress", "Audits matching right now (live view in Grafana)")


def _footprint_text(footprint: Footprint | None) -> str:
    """'0.0123 Wh, 0.0051 g CO2 (estimated)' for the log; CO2 is 'unknown' without an intensity."""
    if footprint is None:
        return "not measured"
    co2 = "unknown" if footprint.co2_g is None else f"{footprint.co2_g:.4f} g CO2"
    return f"{footprint.energy_wh:.4f} Wh, {co2} (estimated, ADR-019)"


class OrchestratorError(Exception):
    """An audit request cannot be answered."""


class AuditNotFound(OrchestratorError, LookupError):
    """Unknown audit id, or an audit of another brand (the API answers 404 for both)."""


class BrandNotFound(OrchestratorError, LookupError):
    """The brand has no catalogue (the API answers 404)."""


class ReportFailed(OrchestratorError):
    """The report failed too often and is not retried (status FAILED, the API answers 409)."""


class AuditRunning(OrchestratorError):
    """An audit of the same catalogue is already running (the API answers 202 "running")."""


class CarbonPolicy(Protocol):
    """The Carbon Controller as the orchestrator sees it (owner: Jessica, ADR-001)."""

    def signal(self) -> "CarbonSignal":
        """Tier for new work (LARGE on GREEN, SMALL on AMBER / RED) and the intensity, from one call.

        Never raises: an unreachable controller counts as AMBER, so SMALL
        (fail-open, carbon-design.md; see fairtag.worker.carbon_signal).
        """


Scorer = Callable[[str, list[Pair]], CatalogueScore]  # fairtag.scoring.score_catalogue


@dataclass(frozen=True)
class ReportView:
    """Answer of get_report(): the full report, or how long it has been waiting."""

    audit_id: str
    status: AuditStatus
    report: dict | None = None  # set when status is COMPLETE
    waiting_s: int | None = None  # set when status is REPORT_PENDING

    def to_dict(self) -> dict:
        """JSON for the API, without the field that does not apply."""
        return {key: value for key, value in asdict(self).items() if value is not None}


class Orchestrator:
    def __init__(
        self,
        settings: Settings,
        reports: ReportStore,
        catalogues: CatalogueStore,
        carbon: CarbonPolicy,
        matcher: Matcher,
        scorer: Scorer,
        report_generator: ReportGenerator,
    ) -> None:
        self.settings = settings
        self.reports = reports
        self.catalogues = catalogues
        self.carbon = carbon
        self.matcher = matcher
        self.scorer = scorer
        self.report_generator = report_generator
        # shortcut: per process only; with 2-3 API replicas a retry can land on another pod and
        # match again. Good enough with 1 replica; for more, a shared marker in the database.
        self._running: set[tuple[str, str]] = set()  # (brand, catalogue version) being matched now
        self._running_lock = threading.Lock()  # API routes run in a thread pool

    # ------------------------------------------------------------------ UC1
    def analyse_brand(self, brand_id: str) -> AuditRecord:
        """Audit a brand's current catalogue; status COMPLETE (with report) or REPORT_PENDING.

        A cached audit can also be FAILED: its score is valid, only the report is missing.

        Raises BrandNotFound for a brand without a catalogue,
        fairtag.scoring.ScoringError when a product cannot be scored (bad data), and
        AuditRunning while the same catalogue is being audited (a click after a timeout).
        """
        # 1. Cache: an unchanged catalogue is never audited twice, so no LLM call at all.
        version = self._catalogue(self.catalogues.catalogue_version, brand_id)
        cached = self.reports.find_latest(brand_id, version)
        if cached is not None:
            AUDITS.labels(cached.model_tier, "true").inc()
            log.info("audit %s of brand %r served from cache", cached.audit_id, brand_id)
            return cached

        # Matching takes minutes: a second request for the same catalogue must not start it again.
        key = (brand_id, version)
        with self._running_lock:
            if key in self._running:
                raise AuditRunning(f"an audit of brand {brand_id!r} is running, try again shortly")
            self._running.add(key)
        IN_PROGRESS.inc()
        try:
            return self._new_audit(brand_id, version)
        finally:
            IN_PROGRESS.dec()
            with self._running_lock:
                self._running.discard(key)

    def _new_audit(self, brand_id: str, version: str) -> AuditRecord:
        """Steps 2-5 for a catalogue version that has no stored audit yet."""
        # 2.-4. Tier, matching, scoring.
        signal = self.carbon.signal()
        tier = signal.tier
        products = self._catalogue(self.catalogues.load_products, brand_id)
        log.info(
            "audit of brand %r: %d products, catalogue %s, tier %s, carbon intensity %s gCO2/kWh",
            brand_id, len(products), version, tier, signal.intensity,
        )  # fmt: skip
        # Energy and CO2 of the whole run (ADR-019); the API pod is scraped, so the metrics are enough.
        with measure("audit", tier, signal.intensity, self.settings) as run:
            started = time.perf_counter()
            match = self.matcher.match(products, tier)
            # Count the energy with the model that really matched (small if llm-large was still loading).
            run.tier = match.model_tier
            seconds = time.perf_counter() - started
            log.info("matched %d pair(s) in %.1f s (tier %s)", len(match.pairs), seconds, match.model_tier)
            score = self.scorer(brand_id, list(match.pairs))
            result = score.to_dict()
            log.info("equity score %s", result.get("score"))

            # 5. Full report only on GREEN; otherwise the CronJob makes it later.
            report = self._full_report(brand_id, result, tier) if tier == ModelTier.LARGE else None
        status = AuditStatus.COMPLETE if report is not None else AuditStatus.REPORT_PENDING
        audit_id = self.reports.save_audit(brand_id, version, result, match, status, report)

        record = self.reports.get(audit_id)
        if record is None:
            raise OrchestratorError(f"audit {audit_id!r} was saved but cannot be read back")
        AUDITS.labels(record.model_tier, "false").inc()
        log.info("audit %s of brand %r saved: %s (tier %s)", audit_id, brand_id, status, record.model_tier)
        log.info("footprint of audit %s: %s", audit_id, _footprint_text(run.footprint))
        return record

    @staticmethod
    def _catalogue[T](read: Callable[[str], T], brand_id: str) -> T:
        """Read from the catalogue store; an unknown brand (KeyError) becomes BrandNotFound."""
        try:
            return read(brand_id)
        except KeyError as exc:
            raise BrandNotFound(f"no catalogue for brand {brand_id!r}") from exc

    def _full_report(self, brand_id: str, result: dict, tier: ModelTier) -> dict | None:
        """The full report, or None if generating it fails (the audit is then queued)."""
        try:
            return self.report_generator.generate(result, tier)
        except Exception:  # boundary: the score is valid without the report, so the user still gets it
            log.exception("full report for brand %r failed; it is queued instead", brand_id)
            return None

    # ------------------------------------------------------------------ UC2
    def process_pending_reports(
        self,
        queue_allowed: bool,
        tier: ModelTier,
        intensity: float | None = None,
        now: datetime | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> int:
        """Generate the queued full reports (sequence diagram 2).

        Called by the report CronJob (fairtag.worker) on every run. queue_allowed,
        tier and intensity (gCO2/kWh, None if unknown) all come from one
        GET /carbon/status (GREEN = allowed + large).
        24 h rule (carbon-design.md, settings.max_report_wait_h):
          - allowed (GREEN): all PENDING reports, with the controller's tier
          - not allowed: only reports that waited 24 h or more, with "small"
        Oldest first. Time budget: no new report is started after
        settings.report_time_budget_s (20 min); the rest waits for the next run.
        `now` is the time for the 24 h rule, `clock` measures the budget (both
        can be replaced in the tests).
        A failing report is logged, counted in fairtag_report_failures_total and
        recorded with ReportStore.record_failure(): it stays report_pending and
        is tried at most once per run; after 3 failed runs it becomes FAILED and
        leaves the queue (#21). save_report() sets a report to complete.
        Each report gets its estimated energy and CO2 (fairtag.energy, ADR-019)
        in report["footprint"]: this pod lives too short for Prometheus to scrape
        the energy metrics reliably, so the saved report keeps them.
        The queue metrics are not set here: the API's /metrics calls
        fairtag.reports.update_queue_metrics(), because this pod lives too short.
        Returns how many reports were completed.
        """
        now = now or datetime.now(UTC)
        started = clock()
        max_wait = timedelta(hours=self.settings.max_report_wait_h)

        # 1. Check the tier once, before the loop: a bad value must not fail every report.
        try:
            tier = ModelTier(tier)
        except ValueError:
            log.warning("unexpected model tier %r; using small", tier)
            tier = ModelTier.SMALL
        if not queue_allowed:
            tier = ModelTier.SMALL

        completed = 0
        tried: set[str] = set()  # failed reports stay pending: try each one only once per run
        while True:
            # 2. Next PENDING reports, oldest first. Outside GREEN only the overdue
            #    ones: they are the oldest, so they are always at the front.
            batch = [a for a in self.reports.list_pending() if a.audit_id not in tried]
            if not queue_allowed:
                batch = [a for a in batch if now - a.created_at >= max_wait]
            if not batch:
                return completed

            for item in batch:
                # 3. Time budget: stop starting new reports, the rest waits for the next run.
                if clock() - started >= self.settings.report_time_budget_s:
                    log.info("time budget of %.0f s used; the rest waits", self.settings.report_time_budget_s)
                    return completed
                tried.add(item.audit_id)

                # 4. Load saved results, generate, save + COMPLETE. One failure never stops the run.
                try:
                    audit = self.reports.get(item.audit_id)
                    if audit is None or audit.status != AuditStatus.REPORT_PENDING:
                        log.info("report %s is no longer pending; skipped", item.audit_id)
                        continue
                    with measure("report", tier, intensity, self.settings, clock) as run:
                        report = self.report_generator.generate(audit.result, tier)
                    report = {**report, "footprint": run.footprint.to_dict()}
                    self.reports.save_report(item.audit_id, report)
                except Exception as exc:  # boundary: one failing report must not stop the queue
                    REPORT_FAILURES.inc()
                    log.exception("report %s failed", item.audit_id)
                    self._record_failure(item.audit_id, exc)
                    continue
                completed += 1
                log.info("report %s complete (tier %s)", item.audit_id, tier)

    def _record_failure(self, audit_id: str, exc: Exception) -> None:
        """Count the failed attempt in the Reports DB; the 3rd one sets FAILED, so it no longer blocks the queue."""
        try:
            status = self.reports.record_failure(audit_id, f"{type(exc).__name__}: {exc}")
        except Exception:  # boundary: the DB may be why the report failed; the other reports still run
            log.exception("failed attempt of report %s not recorded; it stays pending", audit_id)
            return
        log.warning("report %s failed; status now %s", audit_id, status)

    # ------------------------------------------------------------------ UC3
    def brands(self, brand_id: str) -> list[BrandInfo]:
        """The caller's brand and its catalogue; empty while no catalogue is imported (GET /brands)."""
        try:
            return [self.catalogues.brand_info(brand_id)]
        except KeyError:
            return []

    def list_audits(self, brand_id: str) -> list[AuditRecord]:
        """The brand's past audits, newest first (GET /audits); only its own (N3)."""
        return self.reports.list_for_brand(brand_id)

    def get_audit(self, audit_id: str, brand_id: str) -> AuditRecord:
        """The stored audit, if it belongs to the brand; otherwise AuditNotFound."""
        audit = self.reports.get(audit_id)
        if audit is None or audit.brand_id != brand_id:
            raise AuditNotFound(f"no audit {audit_id!r} for brand {brand_id!r}")
        return audit

    def get_report(self, audit_id: str, brand_id: str, now: datetime | None = None) -> ReportView:
        """The full report from storage; a pending one is never generated here (it waits for a greener grid).

        Raises ReportFailed when the report CronJob gave up on it (FAILED).
        """
        audit = self.get_audit(audit_id, brand_id)
        if audit.status == AuditStatus.REPORT_PENDING:
            waiting = (now or datetime.now(UTC)) - audit.created_at
            return ReportView(audit_id, audit.status, waiting_s=int(waiting.total_seconds()))
        if audit.status == AuditStatus.FAILED:
            raise ReportFailed(
                f"the report of audit {audit_id!r} failed several times and is not retried; "
                "the score is still valid, a new catalogue import gets a new report"
            )
        if audit.report is None:
            raise OrchestratorError(f"audit {audit_id!r} is {audit.status!r} but has no report")
        return ReportView(audit_id, audit.status, report=audit.report)
