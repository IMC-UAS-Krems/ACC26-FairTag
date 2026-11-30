"""Shared fakes for the report queue tests (test_report_queue.py, test_worker.py).

The real Reports DB (Irena, fairtag.interfaces.ReportStore) and the report
generator (Jessica, task 9) are replaced by small in-memory fakes.
Import them with `from conftest import FakeStore, ...`.
"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from fairtag.domain import AuditRecord, AuditStatus, ModelTier

NOW = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)


def hours_ago(h: float, now: datetime = NOW) -> datetime:
    return now - timedelta(hours=h)


def audit(audit_id: str, created_at: datetime, status: AuditStatus = AuditStatus.REPORT_PENDING) -> AuditRecord:
    return AuditRecord(
        audit_id=audit_id,
        brand_id="uniqlo",
        catalogue_version="v1",
        status=status,
        created_at=created_at,
        model_tier=ModelTier.SMALL,
        result={"audit_id": audit_id, "score": 0.8},
    )


class FakeStore:
    """In-memory Reports DB with the methods of fairtag.interfaces.ReportStore that the queue uses."""

    def __init__(self, audits: list[AuditRecord], fail_save: set[str] | None = None):
        self.audits = {a.audit_id: a for a in audits}
        self.fail_save = fail_save or set()
        self.stats_calls = 0

    def _pending(self) -> list[AuditRecord]:
        pending = [a for a in self.audits.values() if a.status == AuditStatus.REPORT_PENDING]
        return sorted(pending, key=lambda a: a.created_at)

    def list_pending(self, limit: int = 10) -> list[AuditRecord]:
        return self._pending()[:limit]

    def get(self, audit_id: str) -> AuditRecord | None:
        return self.audits.get(audit_id)

    def save_report(self, audit_id: str, report: dict) -> None:
        if audit_id in self.fail_save:
            raise OSError("disk full")
        self.audits[audit_id] = replace(self.audits[audit_id], status=AuditStatus.COMPLETE, report=report)

    def pending_stats(self, now: datetime) -> tuple[int, float]:
        self.stats_calls += 1
        pending = self._pending()
        return len(pending), (now - pending[0].created_at).total_seconds() if pending else 0.0

    @property
    def pending(self) -> set[str]:
        return {a.audit_id for a in self._pending()}


class FakeGenerator:
    def __init__(self, fail_for: set[str] | None = None):
        self.calls: list[tuple[str, ModelTier]] = []
        self.fail_for = fail_for or set()

    def generate(self, result: dict, tier: ModelTier) -> dict:
        audit_id = result["audit_id"]
        self.calls.append((audit_id, tier))
        if audit_id in self.fail_for:
            raise RuntimeError("LLM timeout")
        return {"audit_id": audit_id, "tier": tier}
