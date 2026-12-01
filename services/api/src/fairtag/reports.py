"""Report generator interface and the report-queue metrics (owner: Jessica).

The Reports DB interface is Irena's `fairtag.interfaces.ReportStore`; this
module only adds what the report CronJob needs on top of it.
"""

from datetime import UTC, datetime
from typing import Protocol

from prometheus_client import Counter, Gauge

from fairtag.domain import ModelTier
from fairtag.interfaces import ReportStore

PENDING_REPORTS = Gauge("fairtag_pending_reports", "Number of full reports in status report_pending")
OLDEST_PENDING_AGE = Gauge(
    "fairtag_oldest_pending_report_age_seconds",
    "Age of the oldest pending full report (alert PendingReportTooOld at 24 h)",
)
REPORT_FAILURES = Counter(
    "fairtag_report_failures",  # exported as fairtag_report_failures_total
    "Pending reports that failed in the report CronJob (generate or save); they stay pending",
)


class ReportGenerator(Protocol):
    """Findings + graphs + full report (owner: Jessica, task 9)."""

    def generate(self, result: dict, tier: ModelTier) -> dict:
        """Build the full report from a saved audit result (CatalogueScore.to_dict())
        with the large or small model.

        If tier is LARGE but llm-large is not ready (switched off in RED, or still
        loading), it falls back to the small model, like the matching agent does;
        the report says which model was really used.

        If no model answers (not even the small one), the charts are still built
        and the comments use a fixed fallback text (comment_model "none (fallback)"),
        so the report is never lost because of the LLM.

        Raises ValueError if the saved result is missing fields. The report
        CronJob catches every exception, counts it in fairtag_report_failures_total
        and leaves the report pending.
        """
        ...


def update_queue_metrics(store: ReportStore, now: datetime | None = None) -> None:
    """Set the two queue gauges from ReportStore.pending_stats().

    Kept separate so the API's /metrics can call it too: a CronJob pod only
    lives a few seconds, so Prometheus rarely scrapes it.
    """
    count, oldest_age_s = store.pending_stats(now or datetime.now(UTC))
    PENDING_REPORTS.set(count)
    OLDEST_PENDING_AGE.set(oldest_age_s)
