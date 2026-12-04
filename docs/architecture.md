# FairTag – Architecture

ACC1ILV AI Architecture and Cloud Computing, WS 2026/27

**Team:** Irena Shaleva, Jessica Iozo, Lucía Belén Obregón
**Repository:** https://github.com/IMC-UAS-Krems/ACC26-FairTag

---

## Introduction

### The problem

Fashion brands sell many basic items in both women's and men's versions, such as plain T-shirts, jeans or hoodies. These versions are often priced differently, even when they are practically the same product. Sometimes the women's version costs more (the "pink tax"), or it costs the same but is made of cheaper materials, such as mostly polyester instead of cotton. These gaps could be often unintentional and hard to spot because large catalogues contain thousands of products, and different teams make pricing decisions.

### Our solution

We are building **FairTag**, a tool that helps fashion brands audit their own pricing. The system accesses brand catalogues, reads the product descriptions, automatically finds basic items that are sold in both a women's and a men's version, and compares their prices and material compositions.

For each pair, each product type and the whole catalogue, it calculates a pricing-equity score, based on different "weights" assigned to each material. The system is tested on real product data collected by hand from shop websites, plus synthetic catalogues generated from it. To reduce its carbon footprint, it is carbon-aware: when the electricity grid is carbon-intensive, it switches to a different LLM model and only returns the score, queuing the full report for when the energy is greener.

### Scoring method example

The pricing-equity score compares each women's product with its men's counterpart using price and material quality. Symbols: **P** = price, **M** = material score, **Q** = price per quality point, **G** = gap, **S** = score; index **w** = women's product, **m** = men's product. The score goes from 0 to 100 with 100 being the score for the fairest brands.

| Material | Value | Material | Value |
|---|---|---|---|
| Linen / cashmere | 9 | Recycled polyester / modal | 5 |
| Organic cotton | 8 | Viscose / polyamide | 4 |
| Wool | 8 | Polyester / elastomultiester | 3 |
| Cotton / lyocell | 6 | Acrylic / elastane | 2 |

- **Step 1 – Material score:** M = sum of (material share × material value)
- **Step 2 – Price per quality point:** Q = P ÷ M
- **Step 3 – Gap:** G = (Q_w − Q_m) ÷ Q_m × 100%
- **Step 4 – Pricing-equity score:** S = 100 − |G| (minimum 0)

---

## Functional requirements

| ID | Requirement | Description |
|---|---|---|
| F1 | Data Ingestion | Parse brand catalogues in their own format (products, prices, materials, gender) and load them into the database. |
| F2 | Garment Matching | Automatically pair equivalent M/F basic items using the LLM Matching Agent. |
| F3 | Equity Scoring | Compute weighted pricing and material equity scores per pair, category, and catalogue. |
| F4 | Carbon Monitoring | Query real-time grid carbon intensity prior to report generation. |
| F5 | Carbon-Aware Routing | Clean grid: return score and generate full visual report immediately. High carbon grid: return score only, queue heavy report generation |
| F6 | Queued Processing | Asynchronously generate pending reports via a background Cron Job when grid energy turns clean. |
| F7 | Caching and API | Store audit results in DB and instantly return cached reports via GET endpoint. |
| F8 | Observability & Metrics Exporter | Expose real-time system metrics to track for system health, AI performance and carbon footprints. |
| F9 | Report generation | Generate a full report on the brand's prices |

## Non-functional requirements

| ID | Category | Requirement | Target / measure |
|---|---|---|---|
| N1 | Reliability | Same input gives the same result | 100% identical scores on repeated runs |
| N2 | Scalability | Larger catalogues can be handled | Up to 10.000 products; Analysis Service 1–3 replicas |
| N3 | Security | Data and secrets are protected | Users only see the score, not the full catalogues for all the brands |
| N4 | Dependability | No data is lost | 0 lost catalogues after restarts |
| N5 | Energy efficiency | No unnecessary recalculation | Existing reports served from the cache |
| N6 | Energy efficiency | CO₂ per analysis is measured | CO₂ is measured |
| N7 | Energy efficiency | Non-urgent work waits for greener electricity | Above the threshold jobs wait |
| N8 | Availability | Fast and available | Report loads quickly and is often available |

---

## Architecture Decision Records (ADRs)

See [`adr/`](adr/): one file per decision, with context, options, trade-offs (including sustainability) and consequences. The list with a one-line summary of each is in the [README](README.md#architecture-decisions).

---

## Diagrams

See [`diagrams/`](diagrams/): C4 context and container diagrams, use case diagram, component diagrams, class diagram (domain model), deployment diagram and sequence diagrams (PlantUML source + PNG).
