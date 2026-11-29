"""Main Orchestrator: decides the path of every audit (owner: Lucía, ADR-003).

It does not do the work itself: it calls the components that own each step,
in the order of the sequence diagrams in docs/diagrams/sequence/.

UC1 analyse_brand() (sequence_diagram1, "Analyse brand"):

    1. cache       catalogue version -> completed audit of that version? return it (ADR-004, N5)
    2. tier        ask the Carbon Controller: large (GREEN) or small (AMBER / RED)
    3. match       load the products, find women's/men's pairs with that tier (ADR-005)
    4. score       fixed formula, same pairs -> same score (N1)
    5. report      large: full report now -> COMPLETE
                   small: score only      -> REPORT_PENDING (the report CronJob makes it later)

UC2 process_pending_reports() (sequence_diagram2, "Process pending reports"):
called by the report CronJob (fairtag.worker); 24 h rule from carbon-design.md.

UC3 get_audit() / get_report(): read stored audits only, never run an LLM.

Design notes:
  - Dependencies are passed in (constructor), not created here: each one is
    owned by another person and can be replaced by a fake in the tests.
  - The carbon rules live only in the Carbon Controller (ADR-001); the
    orchestrator only acts on the tier it gets back.
  - A brand only sees its own audits (N3): an audit of another brand raises
    the same AuditNotFound as an unknown id, so ids of other brands cannot be probed.
  - If the full report fails on a GREEN grid, the audit is saved as
    REPORT_PENDING instead: the user still gets the score and the CronJob retries.
"""

import logging
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

from prometheus_client import Counter, Histogram

from fairtag.config import Settings
from fairtag.domain import AuditRecord, AuditStatus, ModelTier, Pair
from fairtag.interfaces import CatalogueStore, Matcher, ReportStore
from fairtag.reports import ReportGenerator, update_queue_metrics
from fairtag.scoring import CatalogueScore

log = logging.getLogger("fairtag.orchestrator")

# carbon-design.md: a queued report waits at most 24 h, then it is made with the small model.
MAX_REPORT_WAIT = timedelta(hours=24)

# Promised in api-spec.md, proposed in data-ai-design.md; Grafana compares GREEN / RED / cache hits.
AUDITS = Counter("fairtag_audits_total", "Audits answered by analyse_brand()", ["tier", "cache_hit"])
EQUITY_SCORE = Histogram(
    "fairtag_equity_score",
    "Catalogue equity score of each new audit (100 = perfectly fair)",
    buckets=(10, 20, 30, 40, 50, 60, 70, 80, 90, 100),  # the score is 0-100
)


class OrchestratorError(Exception):
    """An audit request cannot be answered."""


class AuditNotFound(OrchestratorError, LookupError):
    """Unknown audit id, or an audit of another brand (the API answers 404 for both)."""


class BrandNotFound(OrchestratorError, LookupError):
    """The brand has no catalogue (the API answers 404)."""


class CarbonPolicy(Protocol):
    """The Carbon Controller as the orchestrator sees it (owner: Jessica, ADR-001)."""

    def tier(self) -> ModelTier:
        """Model tier for new work: LARGE on GREEN, SMALL on AMBER / RED.

        Never raises: an unreachable controller counts as AMBER, so SMALL
        (fail-open, carbon-design.md; see fairtag.worker.get_tier).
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

    # ------------------------------------------------------------------ UC1
    def analyse_brand(self, brand_id: str) -> AuditRecord:
        """Audit a brand's current catalogue; status COMPLETE (with report) or REPORT_PENDING.

        Raises BrandNotFound for a brand without a catalogue, and
        fairtag.scoring.ScoringError when a product cannot be scored (bad data).
        """
        # 1. Cache: an unchanged catalogue is never audited twice, so no LLM call at all.
        version = self._catalogue(self.catalogues.catalogue_version, brand_id)
        cached = self.reports.find_complete(brand_id, version)
        if cached is not None:
            AUDITS.labels(cached.model_tier, "true").inc()
            log.info("audit %s of brand %r served from cache", cached.audit_id, brand_id)
            return cached

        # 2.-4. Tier, matching, scoring.
        tier = self.carbon.tier()
        products = self._catalogue(self.catalogues.load_products, brand_id)
        match = self.matcher.match(products, tier)
        score = self.scorer(brand_id, list(match.pairs))
        result = score.to_dict()

        # 5. Full report only on GREEN; otherwise the CronJob makes it later.
        report = self._full_report(brand_id, result, tier) if tier == ModelTier.LARGE else None
        status = AuditStatus.COMPLETE if report is not None else AuditStatus.REPORT_PENDING
        audit_id = self.reports.save_audit(brand_id, version, result, match, status, report)

        record = self.reports.get(audit_id)
        if record is None:
            raise OrchestratorError(f"audit {audit_id!r} was saved but cannot be read back")
        AUDITS.labels(record.model_tier, "false").inc()
        if score.score is not None:  # None: no comparable pairs in the catalogue
            EQUITY_SCORE.observe(score.score)
        log.info("audit %s of brand %r saved: %s (tier %s)", audit_id, brand_id, status, record.model_tier)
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
    def process_pending_reports(self, queue_allowed: bool, tier: ModelTier | str, now: datetime | None = None) -> int:
        """Generate the queued full reports (sequence diagram 2).

        Called by the report CronJob (fairtag.worker) on every run, with the
        Carbon Controller's answers to GET /carbon/queue-allowed and GET /carbon/tier.
        24 h rule (carbon-design.md):
          - allowed (GREEN): all PENDING reports, with the controller's tier
          - not allowed: only reports that waited 24 h or more, with "small"
        Oldest first, at most settings.max_reports_per_run per run (the rest
        waits for the next run). A failing report is logged and stays
        report_pending; save_report() sets it to complete.
        Returns how many reports were completed.
        """
        now = now or datetime.now(UTC)
        # 1. PENDING reports, oldest first, at most max_reports_per_run (the rest
        #    waits for the next run). Outside GREEN only the overdue ones: they
        #    are the oldest, so they are always at the front of this list.
        pending = self.reports.list_pending(limit=self.settings.max_reports_per_run)
        if not queue_allowed:
            pending = [a for a in pending if now - a.created_at >= MAX_REPORT_WAIT]
            tier = ModelTier.SMALL

        # 2. Load saved results, generate, save + COMPLETE. One failure never stops the run.
        completed = 0
        for item in pending:
            try:
                audit = self.reports.get(item.audit_id)
                if audit is None or audit.status != AuditStatus.REPORT_PENDING:
                    log.info("report %s is no longer pending; skipped", item.audit_id)
                    continue
                report = self.report_generator.generate(audit.result, ModelTier(tier))
                self.reports.save_report(item.audit_id, report)
            except Exception:
                log.exception("report %s failed; it stays pending", item.audit_id)
                continue
            completed += 1
            log.info("report %s complete (tier %s)", item.audit_id, tier)

        # 3. Queue metrics for the alerts (always, also when nothing ran).
        update_queue_metrics(self.reports, now)
        # 4.
        return completed

    # ------------------------------------------------------------------ UC3
    def get_audit(self, audit_id: str, brand_id: str) -> AuditRecord:
        """The stored audit, if it belongs to the brand; otherwise AuditNotFound."""
        audit = self.reports.get(audit_id)
        if audit is None or audit.brand_id != brand_id:
            raise AuditNotFound(f"no audit {audit_id!r} for brand {brand_id!r}")
        return audit

    def get_report(self, audit_id: str, brand_id: str, now: datetime | None = None) -> ReportView:
        """The full report from storage; a pending one is never generated here (it waits for a greener grid)."""
        audit = self.get_audit(audit_id, brand_id)
        if audit.status == AuditStatus.REPORT_PENDING:
            waiting = (now or datetime.now(UTC)) - audit.created_at
            return ReportView(audit_id, audit.status, waiting_s=int(waiting.total_seconds()))
        if audit.report is None:
            raise OrchestratorError(f"audit {audit_id!r} is {audit.status!r} but has no report")
        return ReportView(audit_id, audit.status, report=audit.report)
