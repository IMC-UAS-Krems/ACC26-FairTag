"""Main Orchestrator (owner: Lucía). SKELETON: methods are not implemented yet.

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


class Orchestrator:
    def __init__(self, settings, reports, catalogues, carbon, matcher, scorer, report_generator):
        """Keep the collaborators (no work in the constructor).

        settings          fairtag.config.Settings (URLs, timeouts)
        reports           store for audits/results/reports + cache lookup (Irena)
        catalogues        read access to brand catalogues (Irena)
        carbon            client for the Carbon Controller: GET /carbon/tier (Jessica)
        matcher           matching agent, takes the model tier as a parameter (Irena)
        scorer            deterministic score calculator (Irena); material values
                          come from fairtag.materials.get_material_weights()
        report_generator  findings + Plotly report (Jessica)
        """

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
    def process_pending_reports(self) -> int:
        """Generate the queued full reports (sequence diagram 2).

        Called by the report CronJob (fairtag.worker) only after the Carbon
        Controller said the queue may run (GET /carbon/queue-allowed).
        Returns how many reports were completed.
        """
        # 1. Load the audits whose full report is PENDING, oldest first.
        # 2. For each one:
        #    a. load the saved score, pairs and statistics (no new matching,
        #       no new scoring: they are reused as they are)
        #    b. generate findings and suggestions (large model; small model if
        #       the report has waited 24 h, carbon-design.md)
        #    c. generate graphs and the full report
        #    d. save the report and set the status to COMPLETED
        # 3. Update the report-queue metrics (fairtag_pending_reports,
        #    fairtag_oldest_pending_report_age_seconds) for the alerts.
        # 4. Return the number of completed reports.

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
