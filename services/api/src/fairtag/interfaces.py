"""Interfaces of the data and AI components (owner: Irena), used by the orchestrator.

The orchestrator receives these through its constructor (see orchestrator.py):

    catalogues -> CatalogueStore
    matcher    -> Matcher
    scorer     -> fairtag.scoring.score_catalogue (a plain function)
    reports    -> ReportStore

Each one can be replaced by a fake in the tests. The implementations follow:
ingestion + PostgreSQL store, then the Ollama matching agent.
"""

from datetime import datetime
from typing import Protocol

from fairtag.domain import AuditRecord, AuditStatus, BrandInfo, MatchResult, ModelTier, Product


class CatalogueStore(Protocol):
    def load_products(self, brand_id: str) -> list[Product]:
        """All products of a brand's current catalogue (women's and men's).

        Raises KeyError for an unknown brand.
        """

    def catalogue_version(self, brand_id: str) -> str:
        """Hash of the current catalogue content; changes whenever a product changes.

        Used as the cache key, so an unchanged catalogue is never audited twice (N5).
        Stored at import, so this does not load the products. Raises KeyError for an
        unknown brand.
        """

    def brand_info(self, brand_id: str) -> BrandInfo:
        """Catalogue version, product count and import time (GET /brands).

        Raises KeyError for an unknown brand.
        """


class Matcher(Protocol):
    def match(self, products: list[Product], tier: ModelTier) -> MatchResult:
        """Find comparable women's/men's pairs with the large or small model.

        If the large model is switched off (RED grid) the agent falls back to
        the small one; MatchResult.model_tier says which one was really used.
        """


class ReportStore(Protocol):
    def find_latest(self, brand_id: str, catalogue_version: str) -> AuditRecord | None:
        """Cache lookup before matching (ADR-004): the newest COMPLETE audit of this exact
        catalogue version, otherwise the newest REPORT_PENDING one, otherwise None.

        A pending hit still means no new matching: the score is returned and the report
        stays queued. Counted in fairtag_cache_lookups_total{result="hit"|"miss"}.
        """

    def find_complete(self, brand_id: str, catalogue_version: str) -> AuditRecord | None:
        """The newest COMPLETE audit of this exact catalogue version, or None.

        Ignores audits whose report is still pending. Also counted in
        fairtag_cache_lookups_total, so the dashboard works with either lookup.
        """

    def save_audit(
        self,
        brand_id: str,
        catalogue_version: str,
        result: dict,
        match: MatchResult,
        status: AuditStatus,
        report: dict | None = None,
    ) -> str:
        """Store score, pairs and statistics; returns the new audit_id."""

    def get(self, audit_id: str) -> AuditRecord | None:
        """One audit by id, or None if it does not exist."""

    def list_pending(self, limit: int = 10) -> list[AuditRecord]:
        """Audits whose full report is still pending, oldest first."""

    def list_for_brand(self, brand_id: str, limit: int = 50) -> list[AuditRecord]:
        """The brand's audits, newest first (GET /audits); empty for an unknown brand."""

    def save_report(self, audit_id: str, report: dict) -> None:
        """Store the full report and set the audit to COMPLETE."""

    def record_failure(self, audit_id: str, error: str) -> AuditStatus:
        """Count a failed report attempt; after 3 attempts the audit becomes FAILED and leaves the queue.

        Returns the new status (REPORT_PENDING or FAILED).
        """

    def pending_stats(self, now: datetime) -> tuple[int, float]:
        """(number of pending reports, age of the oldest in seconds).

        Feeds the metrics fairtag_pending_reports and
        fairtag_oldest_pending_report_age_seconds (alerts ReportQueueGrowing,
        PendingReportTooOld).
        """
