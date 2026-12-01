# ADR-006: Preloaded synthetic catalogues

- **Status:** Superseded by [ADR-023](ADR-023-collected-product-data.md) (29.11.2026): the data is now collected by hand from real shop pages.
- **Date:** 31.10.2026

## Context

FairTag needs product catalogues with prices, materials and gender. Scraping real fashion websites is usually not allowed by their terms of use and is often blocked technically. We also need data where we know the correct pairs, to measure matching quality.

## Options

1. **Scrape real shops.** Realistic, but legally unclear and fragile.
2. **Use only a small real dataset.** Legal, but too small and without known pairs.
3. **Generate synthetic catalogues from a small real dataset and preload them into the database.**

## Decision

We use option 3. Synthetic catalogues in CSV format (product, price, materials, gender) are generated from a small real dataset and loaded into the database before the demo. At least one brand gets a ground-truth file with the correct pairs.

## Trade-offs

**Advantages**
- No legal risk, and the data is always available.
- We can build cases on purpose (fair brand, unfair brand, cheaper materials).
- Ground truth makes the F1 check possible (SLO S5).

**Disadvantages**
- Results say nothing about real brands.
- Synthetic descriptions may be easier to match than real ones.

**Sustainability**

No crawling traffic and no repeated downloads; the data is loaded once.

## Consequences

- Data generation and the ground truth are part of Irena's work.
- The Kubernetes deployment needs a step that loads the CSVs into PostgreSQL (seed job), added once the data exists.
