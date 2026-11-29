# ADR-023: Hand-collected product data, with synthetic catalogues generated from it

- **Status:** Accepted
- **Date:** 29.11.2026
- **Supersedes:** [ADR-006](ADR-006-preloaded-synthetic-catalogues.md)

## Context

ADR-006 planned synthetic catalogues only. In the meantime the professor asked us to collect at least one real catalogue, and our scraping scripts were blocked by the shops' bot protection. We collected real product data by hand instead: Uniqlo Austria (Irena, 25.11.2026: 44 products, 20 women's/men's pairs), H&M (Lucía) and Bershka (Jessica).

## Options

1. **Synthetic catalogues only** (ADR-006): no real prices or compositions.
2. **Scraping scripts:** blocked technically and often forbidden by the terms of use.
3. **Collect public product pages by hand** (name, price, fabric details, link), and generate larger synthetic catalogues from this data.

## Decision

We use option 3. The collected data lies in `data/raw/<brand>/` in the shop's own format, with a `format.yaml` that tells ingestion how to read it and a `ground_truth.csv` with the correct pairs. `python -m fairtag.ingestion data/raw/<brand>` loads it into PostgreSQL. Synthetic catalogues are generated from it for volume (load test, N2) and for planned cases.

## Trade-offs

**Advantages**
- Real prices and real, messy compositions (several parts, one per colour, recycled fibres): ingestion and matching are tested on what shops actually publish.
- Real findings, e.g. the same price for a women's parka in polyester and a men's parka in polyamide.

**Disadvantages**
- Small (44 products for Uniqlo) and a snapshot of one day; prices change.
- It is the public website, not the brand's internal data.
- Collecting by hand takes time, so the large catalogues stay synthetic.

**Sustainability**

No crawler traffic. Each page was opened once; the data is loaded into the database once.

## Consequences

- The README and the architecture document no longer say "synthetic only".
- New materials found in the real data were added to `material_weights.yaml` (to be confirmed by the team).
- The AI evaluation (SLO S5) uses the hand-labelled pairs in `ground_truth.csv`.
