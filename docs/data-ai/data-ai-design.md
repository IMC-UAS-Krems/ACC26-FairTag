# Data and AI agent – design

Owner: Irena. This file explains the data and AI part of FairTag: the data, the matching agent, the scoring and how the results are stored. The decisions behind it are in the ADRs listed at the end.

## Status (25.11.2026)

| Part | Status | Where |
|---|---|---|
| Domain model (products, pairs, audits) | Done | `services/api/src/fairtag/domain.py` |
| Interfaces for the orchestrator | Done (please review) | `services/api/src/fairtag/interfaces.py` |
| Scoring engine with determinism tests (N1) | Done | `services/api/src/fairtag/scoring.py`, `tests/test_scoring.py` |
| Sample score/pair JSON for report and frontend | Done | [`sample_audit.json`](sample_audit.json) |
| Synthetic catalogues + ground truth | Next | from the real H&M (Lucía), Bershka (Jessica) and Uniqlo (Irena) catalogues |
| Catalogue ingestion into PostgreSQL | Next | any input format → `Product` |
| Matching agent "FairTag Matchmaker" (Ollama, large/small, fallbacks) | Done | `services/api/src/fairtag/matching.py`, `tests/test_matching.py` |
| Report store and cache (PostgreSQL) | Next | implements `ReportStore` |
| AI evaluation (F1, SLO S5) | Next | `tests/ai_eval/` |
| AI metrics and Grafana panels | Next | `charts/fairtag/dashboards/ai.json` |

## 1. How an audit flows through this part

```
catalogue (any format) --ingestion--> Product rows in PostgreSQL
        Products --matching agent (large or small LLM)--> Pairs
           Pairs --scoring (fixed formula)--> CatalogueScore --> report store (cache)
```

The LLM is used **only** to find the pairs. Everything after that is plain code, so the result can be explained step by step and is always the same for the same pairs (ADR-005).

## 2. Matching agent: FairTag Matchmaker

Implemented in `fairtag.matching` (`MatchingAgent`, implements the `Matcher` interface). It is plain Python around Ollama's `/api/chat`, without an agent framework: the steps are few and fixed, and a framework would add dependencies and memory without making the result better.

| Step | What happens | Uses the LLM? |
|---|---|---|
| 1. Group | Split the products by product type ("T Shirt", "t_shirt" and "t-shirt" count as the same). Types with only women's or only men's items are skipped. | No |
| 2. Shortlist | For each women's item, the 5 men's items of the same type with the most similar name (gender words like "Women"/"Herren" ignored). Keeps prompts small, also for 10,000 products (N2). | No |
| 3. Judge | The LLM gets up to 10 women's items with their shortlists and answers in a fixed JSON format: `women_id`, `men_id` (or `null`), `confidence`, `reason`. | Yes |
| 4. Validate | Answers that are not valid JSON, point to unknown or non-shortlisted products, or have confidence below 0.5 are dropped. Each men's item is used only once (most confident wins). | No |
| 5. Fallback | Large model unreachable (scaled to 0 on RED) → small model. Invalid answer twice, or small model down → rule-based match on the names. | – |

All steps are returned in `MatchResult.steps`, so the report can show how the pairs were found. `MatchResult.model_tier` and `model_name` say which model was really used (e.g. `qwen2.5:0.5b + rule-based fallback`).

**Prices and materials are hidden from the LLM on purpose.** The agent should decide only whether two items are the same garment. If it saw that the women's tee is polyester and the men's tee cotton, it might refuse to pair them – and that is exactly the case the scoring must reveal.

**Determinism:** temperature 0, a fixed seed, and the products are always processed in the same order. The unit tests use a fake Ollama server; the quality of the real models (F1, SLO S5) is checked by the AI evaluation in `tests/ai_eval/`.

## 3. Scoring

Implemented in `fairtag.scoring`. The material values come from the config file `material_weights.yaml` (ADR-015), never from the code.

1. **Material score** `M = Σ (share × value)`. Shares are fractions that add up to 1 (0.99–1.01 is accepted because of rounding in catalogues).
2. **Price per quality point** `Q = P / M`
3. **Gap** `G = (Q_w − Q_m) / Q_m × 100 %`. G > 0 means the women's product costs more per quality point, G < 0 the men's product.
4. **Equity score** `S = max(0, 100 − |G|)`. 100 means perfectly fair.
5. **Price at which the gap would be 0** `Q_m × M_w` (field `fair_price_w`): the women's price that would give G = 0. It is part of the analysis, not a recommendation; FairTag does not suggest prices (ADR-021).

**Product type and catalogue:** the score of a product type is the mean of its pair scores; the catalogue score is the mean of all pair scores. Each product type also shows how many pairs favour women or men, and the mean gap with and without its sign (so +10 % and −10 % do not cancel out to "fair").

**Example from the sample data** (`Relaxed Tee`): women's tee €24.99, 60 % cotton / 40 % polyester → M = 0.6 × 6 + 0.4 × 3 = 4.8, Q = 5.21. Men's tee €19.99, 100 % cotton → M = 6, Q = 3.33. G = +56.27 %, so **S = 43.73**. The gap would be 0 at a women's price of €15.99.

**Determinism (N1):** the tests score the same catalogue 100 times and with the pairs and materials in random order, and check that the output is identical. Values are only rounded in the output (2 decimals), never in between. `scoring_version` is stored with every result, so old audits stay explainable if the formula changes.

**Invalid data is rejected, not guessed:** missing composition, shares that do not add up to 1, unknown materials (they must be added to the config) and prices ≤ 0 raise a `ScoringError`.

## 4. Interfaces (for the orchestrator)

The orchestrator gets these objects through its constructor (`orchestrator.py`). Each one can be replaced by a fake in the tests.

| Constructor argument | Type | Methods |
|---|---|---|
| `catalogues` | `CatalogueStore` | `load_products(brand_id) -> list[Product]`, `catalogue_version(brand_id) -> str` (cache key) |
| `matcher` | `Matcher` | `match(products, tier) -> MatchResult`; falls back to the small model when `llm-large` is off, `MatchResult.model_tier` says which one was used |
| `scorer` | function | `score_catalogue(brand_id, pairs) -> CatalogueScore`, `.to_dict()` for storage and JSON |
| `reports` | `ReportStore` | `find_complete(brand_id, version)`, `save_audit(...) -> audit_id`, `get(audit_id)`, `list_pending(limit)`, `save_report(audit_id, report)`, `pending_stats(now) -> (count, oldest_age_s)` |

`pending_stats()` gives the numbers for `fairtag_pending_reports` and `fairtag_oldest_pending_report_age_seconds`, so the report store (database) is the natural place for these two metrics.

## 5. Score/pair JSON (for the report and frontend)

[`sample_audit.json`](sample_audit.json) shows exactly what `GET /audits/{id}` will contain. It is generated from the real scoring code (`python -m fairtag.sample docs/data-ai/sample_audit.json`) and a test fails if it gets out of date.

| Field | Meaning |
|---|---|
| `status` | `complete` or `report_pending` |
| `model_tier`, `model_name` | which LLM found the pairs |
| `result.score` | catalogue score 0–100 (`null` if no pairs were found) |
| `result.categories[]` | per product type: `score`, `pair_count`, `mean_gap_pct`, `mean_abs_gap_pct`, `women_pay_more`, `men_pay_more` |
| `result.pairs[]` | per pair: both products, prices, `material_score_w/m`, `price_per_quality_w/m`, `gap_pct`, `score`, `fair_price_w`, `match_confidence`, `match_reason` |

## 6. Data

- **Real catalogues:** H&M Austria (Lucía), Bershka (Jessica) and Uniqlo (Irena), collected by hand because the shops block scraping scripts. They can have any columns; ingestion maps them to `Product`.
- **Synthetic catalogues** are generated from these real examples, with planned cases (fair brand, pink tax, same price with cheaper material) and a **ground-truth file** with the correct pairs for the F1 check.
- Source files live in `data/`; a seed step loads them into PostgreSQL before the demo (ADR-006). PostgreSQL 16 with a persistent volume is the store for catalogues, audits and reports.

## 7. AI metrics

Emitted by the matching agent on the API's `/metrics` (so Prometheus scrapes them automatically):

| Metric | Type | Labels |
|---|---|---|
| `fairtag_matching_duration_seconds` | histogram | `tier` |
| `fairtag_matched_pairs` | histogram | `tier` |
| `fairtag_match_confidence` | histogram | `tier` |
| `fairtag_matching_fallbacks_total` | counter | `kind` (`large_to_small`, `rule_based`) |

Proposed for the orchestrator, to agree with Lucía: `fairtag_audits_total` (counter, labels `tier`, `cache_hit`) and `fairtag_equity_score` (histogram of catalogue scores).

## Decisions

- [ADR-005](../adr/ADR-005-llm-matching-deterministic-scoring.md) LLM for matching, fixed formula for scoring
- [ADR-006](../adr/ADR-006-preloaded-synthetic-catalogues.md) Preloaded synthetic catalogues
- [ADR-015](../adr/ADR-015-material-weights-in-config.md) Material weights as configuration
- [ADR-004](../adr/ADR-004-audit-result-caching.md) Cache audit results in the database
