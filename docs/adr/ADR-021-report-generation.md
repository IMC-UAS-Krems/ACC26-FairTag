# ADR-021: Report generation with Plotly

- **Status:** Accepted
- **Date:** 29.11.2026

## Context

Besides the score, a brand should get a full report: charts per product type, the biggest gaps, and a short written explanation. Creating this report takes more work than the score, so it is only created right away in GREEN and otherwise queued (ADR-001). The report has to be stored, so it can be shown again later without creating it again.

## Options

1. **Grafana dashboards as the report.** No extra code, but Grafana is made for system monitoring, not for one report per brand.
2. **Static images with matplotlib.** Simple and small files, but the charts are not interactive.
3. **Interactive charts with Plotly, saved as JSON.** Charts can be explored (zoom, hover) and shown directly in Streamlit.
4. **PDF report.** Easy to send, but harder to build and not interactive.

## Decision

We use option 3.

The report generator is a Python module that takes the score and pair results (JSON from the scoring service) and creates:
- the overall score and the score per product type
- a chart of the biggest gaps between women's and men's products
- the cause of each gap (price, material or both)
- a short written comment next to each chart

The comments are written by the LLM (team decision, 29.11.2026). It uses the same model tier that the Carbon Controller gives for the matching (ADR-002): the large model in GREEN, the small model otherwise. If llm-large is not ready, the small model is used (ADR-018). Like the matching, it uses temperature 0 and a fixed seed, so the same audit gets the same text. The LLM only explains the findings in the chart, it does not suggest prices.

Before the report is saved, the generator checks each comment. If a comment contains a price or a price recommendation, the generator uses a fixed fallback text instead.

For each gap the report also shows `fair_price_w`: the price at which the gap would be 0. This is part of the analysis, not a recommendation.

The report only analyses and explains. It does not suggest new prices (scope of FairTag). The report is saved through the report storage of the API (`GET /audits/{id}/report`), so it is created only once per audit.

## Trade-offs

**Advantages**
- Interactive charts that work directly in the Streamlit frontend (ADR-020).
- Python only, same as the rest of the team.
- Stored once and served from the cache afterwards.
- The comments make the charts easier to understand for the brand.

**Disadvantages**
- Plotly charts saved as JSON are bigger than static images.
- The format depends on the score/pair JSON from the data and AI part, so we have to agree on it early.
- The LLM comments add one more LLM call per chart, and each comment has to be checked before it is saved.

**Sustainability**

Reports are created only once per audit and only in GREEN (or after 24 h in the queue), so the heavier work happens when the electricity is clean. The comments only use the large model in GREEN, otherwise the small one. Afterwards they are served from storage, which costs almost no energy.

## Consequences

- The report generator is called by the orchestrator (GREEN) or by the Report CronJob (queued reports).
- The energy and CO₂ of each report generation are estimated (power × time × intensity) and saved in the report (ADR-019).
- The LLM comments follow the same model tier as the matching (ADR-002).
- The prompt for the comments must say clearly: explain the findings, no price suggestions.
- If no LLM answers (not even the small model), `generate()` still builds the charts and uses a fixed fallback text for the comments, so the report is never lost.
