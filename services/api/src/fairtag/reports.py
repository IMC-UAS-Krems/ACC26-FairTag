"""Report queue: interfaces to the Reports DB and the report generator, plus queue metrics.

Interfaces only (typing.Protocol): the real Reports DB is built by Irena and
the report generator by Jessica (task 9). Any class with these methods works,
the tests use small in-memory fakes.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from prometheus_client import Gauge

PENDING_REPORTS = Gauge("fairtag_pending_reports", "Number of PENDING full reports")
OLDEST_PENDING_AGE = Gauge(
    "fairtag_oldest_pending_report_age_seconds",
    "Age of the oldest PENDING full report (alert PendingReportTooOld at 24 h)",
)


@dataclass(frozen=True)
class PendingReport:
    audit_id: str
    created_at: datetime  # timezone-aware (UTC): when the report was queued


class ReportStore(Protocol):
    """Reports DB (owner: Irena)."""

    def list_pending(self) -> list[PendingReport]:
        """All audits whose full report is PENDING (any order)."""
        ...

    def load_results(self, audit_id: str) -> dict:
        """Saved score, pairs and statistics of one audit (reused, not recomputed)."""
        ...

    def save_report(self, audit_id: str, report: Any) -> None:
        """Store the full report and set the status to COMPLETED (one step)."""
        ...


class ReportGenerator(Protocol):
    """Findings + graphs + full report (owner: Jessica, task 9)."""

    def generate(self, results: dict, tier: str) -> Any:
        """Build the full report from saved results with the "large" or "small" model."""
        ...


def update_queue_metrics(store: ReportStore, now: datetime | None = None) -> None:
    """Set the two queue gauges from what is PENDING right now.

    Kept separate so the API's /metrics can call it too: a CronJob pod only
    lives a few seconds, so Prometheus rarely scrapes it.
    """
    now = now or datetime.now(UTC)
    pending = store.list_pending()
    PENDING_REPORTS.set(len(pending))
    oldest = min((p.created_at for p in pending), default=None)
    OLDEST_PENDING_AGE.set((now - oldest).total_seconds() if oldest else 0)
