"""Main Orchestrator (owner: Lucía). SKELETON: only process_pending_reports() is implemented so far.

The central decision point of FairTag (ADR-003). It does not do the work itself:
it decides the path of an audit and calls the components that own each step.

    API route / report CronJob
            |
       Orchestrator  --> Reports DB (cache, results)          Irena
            |        --> Brand catalogues                      Irena
            |        --> Carbon Controller (tier)              Jessica
            |        --> Matching agent (LLM large / small)    Irena
            |        --> Score calculator + material weights   Irena / config
            |        --> Insights + report generator           Jessica

Follows the sequence diagrams in docs/diagrams/sequence/:
  - analyse_brand()            = sequence_diagram1 "Request audit report" (UC1)
  - process_pending_reports()  = sequence_diagram2 "Process queued reports" (UC2)
  - get_audit() / get_report() = "Retrieve cached report" (UC3)

Design notes:
  - Dependencies are passed in (constructor), not created here: each one is
    owned by another person and can be replaced by a fake in the tests.
  - The carbon rules live only in the Carbon Controller (ADR-001); the
    orchestrator only acts on the tier it gets back.
  - The score is always the same fixed formula; only matching depends on the
    model tier (ADR-005).
"""

import logging
from datetime import UTC, datetime, timedelta

from fairtag.domain import AuditStatus, ModelTier
from fairtag.reports import update_queue_metrics

log = logging.getLogger("fairtag.orchestrator")

# carbon-design.md: a queued report waits at most 24 h, then it is made with the small model.
MAX_REPORT_WAIT = timedelta(hours=24)


class Orchestrator:
    def __init__(self, settings, reports, catalogues, carbon, matcher, scorer, report_generator):
        """Keep the collaborators (no work in the constructor).

        settings          fairtag.config.Settings (URLs, timeouts)
        reports           store for audits/results/reports + cache lookup (Irena):
                          fairtag.interfaces.ReportStore
        catalogues        read access to brand catalogues (Irena)
        carbon            client for the Carbon Controller: GET /carbon/tier (Jessica)
        matcher           matching agent, takes the model tier as a parameter (Irena)
        scorer            deterministic score calculator (Irena); material values
                          come from fairtag.materials.get_material_weights()
        report_generator  findings + Plotly report (Jessica): fairtag.reports.ReportGenerator
        """
        self.settings = settings
        self.reports = reports
        self.catalogues = catalogues
        self.carbon = carbon
        self.matcher = matcher
        self.scorer = scorer
        self.report_generator = report_generator

    # ------------------------------------------------------------------ UC1
    def analyse_brand(self, brand_id: str) -> dict:
        """Run an audit for one brand (sequence diagram 1).

        Returns the score, and the full report when the grid is GREEN;
        otherwise the score plus status "report_pending" and the audit id.
        """
        # 1. Cache (ADR-004, N5): if a COMPLETED audit for this brand and
        #    catalogue version exists, return it. No LLM call at all.
        # 2. Ask the Carbon Controller for the tier (GET /carbon/tier).
        #    Controller unreachable -> treat as AMBER: tier "small", report queued.
        # 3. Load the brand catalogue (women's and men's products).
        # 4. Find comparable women's/men's pairs with the matching agent,
        #    using the large model (GREEN) or the small one (AMBER/RED).
        # 5. Compute the scores with the fixed formula and the material weights
        #    (per pair, per product type, whole catalogue).
        # 6a. GREEN: generate findings and the full report, save the audit as
        #     COMPLETED, return score + report.
        # 6b. AMBER/RED: save score, pairs and statistics, mark the full report
        #     PENDING, return score + audit id + "report_pending".
        # 7. Record what the run used (tier, duration; gCO2e via CodeCarbon,
        #    Jessica) so Grafana can compare GREEN / RED / cache hit.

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
    def get_audit(self, audit_id: str) -> dict:
        """Return a stored audit: score and status ("complete" / "report_pending").

        Used by GET /audits/{id}. Only reads from the database, never runs the LLM.
        """
        # 1. Load the audit by id; unknown id -> "not found" (API answers 404).
        # 2. Check the brand belongs to the caller's API key (N3: a brand only
        #    sees its own audits).
        # 3. Return score, statistics and status.

    def get_report(self, audit_id: str) -> dict:
        """Return the full report of an audit (GET /audits/{id}/report).

        Served from storage; if the report is still PENDING, say so instead of
        generating it now (it is generated when the grid is clean).
        """
        # 1. Load the audit; unknown id -> "not found".
        # 2. Same brand/API-key check as get_audit().
        # 3. PENDING -> return the status (and how long it has waited).
        # 4. COMPLETED -> return the stored report (file or DB, decided with Irena).
