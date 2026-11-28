# ADR-004: Cache audit results in the database

- **Status:** Accepted (Checkpoint 1)
- **Date:** 31.10.2026
- **Implementation (28.11.2026):** Not yet. PostgreSQL runs in the cluster (ADR-014), but the store code (cache lookup, saving audits) does not exist yet. The interface is defined: `ReportStore.find_complete()` in `interfaces.py`. Planned for Checkpoint 2.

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

- The cache layer is part of the data design (Irena).
- The Grafana dashboard should show the cache-hit ratio.
