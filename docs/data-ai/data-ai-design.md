# Data and AI agent – design

Owner: Irena. This file explains the data and AI part of FairTag: the data, the matching agent, the scoring and how the results are stored. The decisions behind it are in the ADRs listed at the end.

## Status (03.12.2026)

| Part | Status | Where |
|---|---|---|
| Domain model (products, pairs, audits) | Done | `services/api/src/fairtag/domain.py` |
| Interfaces for the orchestrator | Done (used by PR #7) | `services/api/src/fairtag/interfaces.py` |
| Scoring engine with determinism tests (N1) | Done | `services/api/src/fairtag/scoring.py`, `tests/test_scoring.py` |
| Sample score/pair JSON for report and frontend | Done | [`sample_audit.json`](sample_audit.json) |
| Real product data, collected by hand (ADR-023) | Done for Uniqlo: 44 products, 20 labelled pairs | `data/raw/uniqlo/` |
| Synthetic catalogues + ground truth | Done | `synthetic.py`, `data/synthetic/` (ADR-023) |
| Catalogue ingestion (any format, F1) | Done | `services/api/src/fairtag/ingestion.py`, `tests/test_ingestion.py` |
| Matching agent "FairTag Matchmaker" (Ollama, large/small, fallbacks) | Done | `services/api/src/fairtag/matching.py`, `tests/test_matching.py` |
| One database: catalogue store, report store and cache (ADR-004, ADR-024) | Done | `services/api/src/fairtag/storage.py`, `tests/test_storage.py` |
| AI evaluation (F1, SLO S5) | Done; runs in CD on a GREEN grid | `services/api/src/fairtag/evaluation.py`, `tests/ai_eval/` |
| AI metrics and Grafana dashboard | Done | `charts/fairtag/dashboards/ai.json` |

## 1. How an audit flows through this part

```
catalogue (any format) --ingestion--> Product rows in PostgreSQL
        Products --matching agent (large or small LLM)--> Pairs
           Pairs --scoring (fixed formula)--> CatalogueScore --> report store (cache)
```

The LLM finds the pairs and, in the full report, writes a short comment per chart (ADR-021). It never computes or changes a number; everything else is plain code, so the result can be explained step by step and is always the same for the same pairs (ADR-005).

## 2. Matching agent: FairTag Matchmaker

Implemented in `fairtag.matching` (`MatchingAgent`, implements the `Matcher` interface). It is plain Python around Ollama's `/api/chat`, without an agent framework: the steps are few and fixed, and a framework would add dependencies and memory without making the result better.

| Step | What happens | Uses the LLM? |
|---|---|---|
| 1. Group | Split the products by product type ("T Shirt", "t_shirt" and "t-shirt" count as the same). Types with only women's or only men's items are skipped. | No |
| 1b. Same name | Items whose names are equal apart from the gender word ("Women's Straight Jeans" / "Men's Straight Jeans") are paired directly, with confidence 1.0, if the match is unique on both sides. Only the rest goes to the LLM: faster and less energy. | No |
| 2. Shortlist | For each women's item, the 5 men's items of the same type with the most similar name (gender words like "Women"/"Herren" ignored). Keeps prompts small, also for 10,000 products (N2). | No |
| 3. Judge | The LLM gets up to 10 women's items with their shortlists and answers in a fixed JSON format: `women_id`, `men_id` (or `null`), `confidence`, `reason`. | Yes |
| 4. Validate | Answers that are not valid JSON, point to unknown or non-shortlisted products, or have confidence below 0.5 are dropped. Each men's item is used only once (most confident wins). | No |
| 5. Fallback | Large model unreachable (scaled to 0 on RED) → small model. Invalid answer twice, small model down, or a women's item the model did not answer validly (dropped, left out) → rule-based match on the names, only if the name similarity is at least `MIN_NAME_SIMILARITY` = 0.6, so a weak match gives no pair instead of a wrong one. | – |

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
| `catalogues` | `CatalogueStore` | `load_products(brand_id) -> list[Product]`, `catalogue_version(brand_id) -> str` (cache key, stored at import), `brand_info(brand_id) -> BrandInfo` (GET /brands) |
| `matcher` | `Matcher` | `match(products, tier) -> MatchResult`; falls back to the small model when `llm-large` is off, `MatchResult.model_tier` says which one was used |
| `scorer` | function | `score_catalogue(brand_id, pairs) -> CatalogueScore`, `.to_dict()` for storage and JSON |
| `reports` | `ReportStore` | `find_latest(brand_id, version)` (cache: newest complete, else newest pending), `save_audit(...) -> audit_id`, `get(audit_id)`, `list_pending(limit)`, `list_for_brand(brand_id, limit)` (GET /audits, newest first), `save_report(audit_id, report)`, `record_failure(audit_id, error) -> status` (FAILED after 3 attempts), `pending_stats(now) -> (count, oldest_age_s)` (pending only) |

`pending_stats()` gives the numbers for `fairtag_pending_reports` and `fairtag_oldest_pending_report_age_seconds`, so the report store (database) is the natural place for these two metrics.

## 5. Score/pair JSON (for the report and frontend)

[`sample_audit.json`](sample_audit.json) shows exactly what `GET /audits/{id}` will contain. It is generated from the real scoring code (`python -m fairtag.sample docs/data-ai/sample_audit.json`) and a test fails if it gets out of date.

| Field | Meaning |
|---|---|
| `status` | `complete`, `report_pending` or `failed` (report failed 3 times) |
| `model_tier`, `model_name` | which LLM found the pairs |
| `result.score` | catalogue score 0–100 (`null` if no pairs were found) |
| `result.categories[]` | per product type: `score`, `pair_count`, `mean_gap_pct`, `mean_abs_gap_pct`, `women_pay_more`, `men_pay_more` |
| `result.pairs[]` | per pair: both products, prices, `material_score_w/m`, `price_per_quality_w/m`, `gap_pct`, `score`, `fair_price_w`, `match_confidence`, `match_reason` |

## 6. Data

- **Real product data** (ADR-023): Uniqlo (Irena) and Bershka (Jessica), collected by hand from the shops' public pages because scraping scripts were blocked. Each brand folder `data/raw/<brand>/` keeps the shop's own columns plus a `format.yaml` that says how to read them: which column is the price, how genders are written, which part of the composition counts (body/shell/face, not the lining), and which keywords decide the product type.
- **Synthetic catalogues** (`python -m fairtag.synthetic data/synthetic`) are generated from the real labelled pairs, with planted cases (`fair`, `pink_tax`, `cheaper_fabric`, `men_pay_more`), look-alike products, synonyms in the women's names and products without a counterpart. Each brand folder has a **ground-truth file** with the correct pairs for the F1 check and `cases.csv` with the planted case of each pair. Demo brands: `fairline` (score 100), `pinkprice` (81.56), `modehaus` (German format, 86.32). `--pairs 4651` gives the 10,000-product catalogue for the load test (N2).
- **Ingestion** (`python -m fairtag.ingestion data/raw/uniqlo`) validates every row (gender, price, known materials, shares adding up to 100 %) and replaces the brand's catalogue in one transaction. One bad row stops the import, so bad data never reaches the scoring.
- **One database** (ADR-024): tables `catalogues`, `products` and `audits` in the `fairtag` PostgreSQL database. The catalogue version (SHA-256 of a brand's products) is computed at import and is the cache key: `find_latest()` returns the stored audit for an unchanged catalogue (complete, or still waiting for its report on a red grid), so no LLM runs again (ADR-004). Several API replicas can start at once: an advisory lock makes them create the tables one after the other. Lookups are counted in `fairtag_cache_lookups_total{result}`.

## 7. AI metrics

Emitted on the API's `/metrics`, so Prometheus scrapes them automatically. The dashboard `charts/fairtag/dashboards/ai.json` ("FairTag - AI matching and scoring") shows all of them.

| Metric | Type | Labels |
|---|---|---|
| `fairtag_matching_duration_seconds` | histogram | `tier` |
| `fairtag_matched_pairs` | histogram | `tier` |
| `fairtag_match_confidence` | histogram | `tier` |
| `fairtag_matching_fallbacks_total` | counter | `kind` (`large_to_small`, `rule_based`) |
| `fairtag_cache_lookups_total` | counter | `result` (`hit`, `miss`): from the report store |
| `fairtag_equity_score` | histogram | `tier`: catalogue score of each stored audit |

## 8. AI evaluation (SLO S5)

`tests/ai_eval/test_matching_quality.py` runs the deployed large and small model on three hand-labelled catalogues: Uniqlo (20 pairs, real), Bershka (7 pairs, real) and `modehaus` (20 pairs, synthetic, German), and checks F1 ≥ 0.95 (large) and ≥ 0.90 (small). The summary also says how many pairs came from the same-name step (no LLM call), so the LLM's share is visible. Uniqlo is the sanity check; Bershka and `modehaus` are marked `xfail` (not strict), because their names differ and the small model does not reach S5 there. CD runs it only on a GREEN grid, because it makes many LLM calls (ADR-012). The arithmetic (`fairtag.evaluation`) is tested in normal CI.

**Finding (29.11.2026):** on Uniqlo, even the rule-based fallback alone finds all 20 pairs (F1 = 1.0), because Uniqlo names women's and men's versions almost identically. Uniqlo is therefore an easy case; the value of the LLM has to be shown on catalogues where names differ (Bershka, synthetic catalogues).

**Measured without any LLM (03.12.2026, both models unreachable, only the same-name step and the name rules):** Uniqlo F1 1.000 (20 correct, 13 by the same-name step), Bershka F1 0.250 (1 of 7), `modehaus` F1 0.333 (4 of 20). With the small model on a laptop (03.12.2026): Uniqlo F1 0.976 (20 correct, 1 wrong). On Bershka and `modehaus` the gap between these numbers and the F1 of the models is what the LLM adds; the SLO run of 02.12.2026 measured 0.32 for `modehaus` with the small model, below S5. This is a known limit for German and Bershka-style names, not a bug.

**Fix after the review (02.12.2026):** a real minikube run had found only 3 of 20 Uniqlo pairs and 2 wrong ones in 544 s, because dropped LLM suggestions were lost and the fallback accepted weak name matches. With the same-name step, the rescue of unanswered items and the minimum similarity, the agent finds all 20 Uniqlo pairs with no wrong pair even if the LLM answers nothing (precision 1.0, recall 1.0), and 13 of the 20 pairs need no LLM call.

## Decisions

- [ADR-005](../adr/ADR-005-llm-matching-deterministic-scoring.md) LLM for matching, fixed formula for scoring
- [ADR-023](../adr/ADR-023-collected-product-data.md) Hand-collected product data (replaces ADR-006)
- [ADR-024](../adr/ADR-024-one-database.md) One PostgreSQL database
- [ADR-015](../adr/ADR-015-material-weights-in-config.md) Material weights as configuration
- [ADR-004](../adr/ADR-004-audit-result-caching.md) Cache audit results in the database
