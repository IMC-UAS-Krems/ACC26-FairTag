# ADR-024: One PostgreSQL database for catalogues, audits and reports

- **Status:** Accepted
- **Date:** 29.11.2026

## Context

The Checkpoint 1 diagrams showed two stores, "Brand Catalogues DB" and "Reports DB". The Helm chart runs one PostgreSQL database (`fairtag`, persistent volume, ADR-014). The professor asked us to keep one database and draw it that way.

## Options

1. **Two databases:** separate catalogues from results. Two connections, two backups, and no transaction across both.
2. **One database with one table per kind of data.**

## Decision

We use option 2: one database `fairtag` with the tables `products` and `audits` (score, pairs and, once it exists, the full report). The code is `services/api/src/fairtag/storage.py`; it implements `CatalogueStore` and `ReportStore` from `interfaces.py`.

- The cache key (ADR-004) is the catalogue version: a SHA-256 hash of a brand's products.
- JSON results are stored as text and timestamps as ISO 8601 text, so the same SQL runs on PostgreSQL and on SQLite. The tests use an in-memory SQLite database; CI needs no database server.
- Material weights stay a config file, not a table (ADR-015).

## Trade-offs

**Advantages**
- Matches the deployment: one database, one persistent volume, one backup (N4).
- Replacing a catalogue happens in one transaction.

**Disadvantages**
- JSON as text cannot be queried inside PostgreSQL. We only read whole results, so this is enough.
- The tests do not catch PostgreSQL-only problems; the persistence test on the cluster (N4) covers the real database.

**Sustainability**

No second database server to run.

## Consequences

- The component and sequence diagrams show one database, "FairTag DB (PostgreSQL)".
- The API image needs the `psycopg` driver (`services/api/requirements.txt`).
