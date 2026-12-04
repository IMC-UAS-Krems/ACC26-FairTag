# ADR-004: Cache audit results in the database

- **Status:** Accepted (Checkpoint 1); implemented 29.11.2026 in `storage.py` (ADR-024)
- **Date:** 31.10.2026

## Context

Matching products with an LLM is the most energy-intensive step of an audit. Brands often look at the same audit again, and the catalogue has not changed in between. Running the whole analysis again would cost energy and time for the same result.

## Options

1. **No cache.** Every request runs matching and scoring again. Simple, but wastes energy and is slow.
2. **In-memory cache (e.g. Redis).** Very fast, but one more service to run, and the data is lost on restart unless it is persisted too.
3. **Store finished audits in the main database and return them from there.**

## Decision

We use option 3. Every finished audit (score, pairs, statistics and, when available, the full report) is stored in PostgreSQL. Before starting an analysis, the orchestrator checks whether a completed audit for the same brand and catalogue exists, and returns it directly.

## Trade-offs

**Advantages**
- No LLM call at all for repeated requests.
- No extra service; the results survive restarts (persistent volume, N4).
- Saved reports can be returned quickly (SLO S2: p95 under 2 s).

**Disadvantages**
- Slower than an in-memory cache.
- A changed catalogue needs a new audit: the cache key must include the catalogue version.

**Sustainability**

A cache hit uses only a database read instead of an LLM run. We measure gCO₂e per audit for the cache-hit case separately to show the saving.

## Consequences

- The cache layer is part of the data design (Irena): `ReportStore.find_latest(brand, catalogue_version)` in `services/api/src/fairtag/storage.py` returns the newest complete audit, otherwise the newest one whose report is still pending or has failed (a failed report keeps a valid score). On an AMBER/RED grid every new audit is pending, so a lookup of complete audits only would miss every time and run the LLM again for each repeated request. The catalogue version is a SHA-256 hash of the brand's products, stored at import.
- Every cache lookup (`find_latest`) increments `fairtag_cache_lookups_total{result="hit"|"miss"}`, so the dashboard can show the cache-hit ratio.
- **Known limit (material weights):** the cache key is the catalogue version only, not the material weights (ADR-015). After a release that changes a weight, an unchanged catalogue still gets its old audit, scored with the old weights; a new import is scored with the new weights. Weights change only with a release, and every result stores `scoring_version`. We accept this, because the release version on `/health` shows which weights were used; to re-score with new weights, the brand imports its catalogue again.
