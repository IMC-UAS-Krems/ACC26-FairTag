"""Report generator interface and the report-queue metrics (owner: Jessica).

The Reports DB interface is Irena's `fairtag.interfaces.ReportStore`; this
module only adds what the report CronJob needs on top of it.
"""

from datetime import UTC, datetime
from typing import Protocol

from prometheus_client import Gauge

from fairtag.domain import ModelTier
from fairtag.interfaces import ReportStore

PENDING_REPORTS = Gauge("fairtag_pending_reports", "Number of full reports in status report_pending")
OLDEST_PENDING_AGE = Gauge(
    "fairtag_oldest_pending_report_age_seconds",
    "Age of the oldest pending full report (alert PendingReportTooOld at 24 h)",
)


class ReportGenerator(Protocol):
    """Findings + graphs + full report (owner: Jessica, task 9)."""

    def generate(self, result: dict, tier: ModelTier) -> dict:
        """Build the full report from a saved audit result (CatalogueScore.to_dict())
        with the large or small model."""
        ...


def update_queue_metrics(store: ReportStore, now: datetime | None = None) -> None:
    """Set the two queue gauges from ReportStore.pending_stats().

    Kept separate so the API's /metrics can call it too: a CronJob pod only
    lives a few seconds, so Prometheus rarely scrapes it.
    """
    count, oldest_age_s = store.pending_stats(now or datetime.now(UTC))
    PENDING_REPORTS.set(count)
    OLDEST_PENDING_AGE.set(oldest_age_s)
