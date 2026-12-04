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
- New materials found in the real data were added to `material_weights.yaml` (confirmed by the team on 03.12.2026).
- The AI evaluation (SLO S5) uses the hand-labelled pairs in `ground_truth.csv`.
- H&M (02.12.2026) is not loaded: for 24 of 35 collected products the shop gives no full material composition ("Cotton, denim (no percentages given)", "at least 66% recycled polyester"). Without the shares the material score cannot be computed, and guessing them would put invented numbers into the pink tax score. This is a finding about transparency in itself.
- Limitation: a new brand needs a small `format.yaml` that maps its columns and wording (written once, no code change). The first project idea (27.10.2026) had brands upload their raw file; we dropped the upload on 30.10.2026 (catalogues are preloaded, ADR-006). Next step: the LLM drafts the `format.yaml` from the column names and a few rows, and a person checks it before the import. The numbers are still read by the rules, so the LLM never decides a price or a material share (ADR-005).

## Synthetic catalogues (added 30.11.2026, Irena)

`python -m fairtag.synthetic data/synthetic` (`services/api/src/fairtag/synthetic.py`) turns the real labelled pairs (Uniqlo, Bershka) into templates and builds larger catalogues from them:

- **Planted cases** per pair: `fair` (same materials and price), `pink_tax` (women's version 10–35 % dearer), `cheaper_fabric` (same price, half of the women's fabric replaced by polyester or acrylic) and `men_pay_more`. `cases.csv` records the case of each pair, and the tests check that every case moves the score in the planned direction.
- **Not trivial to match:** every product gets a fit variant and colour (several look-alikes of the same type), women's names sometimes use synonyms ("Tee" for "T-Shirt", "Sweater" for "Jumper"), and 15 % extra products have no counterpart.
- **Both shop formats:** Uniqlo-style English and Bershka-style German columns, read by the normal ingestion with a generated `format.yaml`.
- **Committed demo brands** in `data/synthetic/`: `fairline` (all fair, score 100), `pinkprice` (mostly pink tax, score 81.56) and `modehaus` (German format, all four cases, score 86.32). A test fails if they no longer match the generator.
- **Load test (N2):** `python -m fairtag.synthetic /tmp/load --pairs 4651` writes exactly 10,000 products in under a second; it is generated on demand, not committed.
- **Deterministic:** the same seed always gives the same files.

Limits: prices and compositions only vary within the planted cases, so the synthetic data tests the method, not the market; real findings come from `data/raw`.

Rule-based matching alone (no LLM) finds every pair in `pinkprice` (F1 = 1.0) and 19 of 20 in `fairline` (F1 = 0.974), both with Uniqlo-style names, but only 1 in 5 in `modehaus` (F1 = 0.33, Bershka-style German names). This is the same pattern as in the real data (Uniqlo 1.0, Bershka 0.25): `modehaus` and `bershka` are the catalogues that show whether the LLM step adds quality.
