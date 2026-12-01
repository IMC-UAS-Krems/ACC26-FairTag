# ADR-021: Report generation with Plotly

- **Status:** Proposed
- **Date:** XX.XX.2026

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
- a short written explanation of the findings

The report only analyses and explains. It does not suggest new prices (scope of FairTag). The report is saved through the report storage of the API (`GET /audits/{id}/report`), so it is created only once per audit.

## Trade-offs

**Advantages**
- Interactive charts that work directly in the Streamlit frontend (ADR-020).
- Python only, same as the rest of the team.
- Stored once and served from the cache afterwards.

**Disadvantages**
- Plotly charts saved as JSON are bigger than static images.
- The format depends on the score/pair JSON from the data and AI part, so we have to agree on it early.

**Sustainability**

Reports are created only once per audit and only in GREEN (or after 24 h in the queue), so the heavier work happens when the electricity is clean. Afterwards they are served from storage, which costs almost no energy.

## Consequences

- The report generator is called by the orchestrator (GREEN) or by the Report CronJob (queued reports).
- CodeCarbon also measures the report generation (ADR-019).
- The written explanation may use the LLM; if so, it follows the same model tier as the matching (ADR-002).
- If no LLM answers (not even the small model), `generate()` still builds the charts and uses a fixed fallback text for the comments, so the report is never lost.
