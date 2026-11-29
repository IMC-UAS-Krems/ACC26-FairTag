# Uniqlo Austria – real sample catalogue

Collected by hand on 25.11.2026 from the public product pages of https://www.uniqlo.com/eu-at/en/ (owner: Irena). Each product page was opened in a normal browser, one at a time, and the name, price and the "Fabric details" section were copied. No scraping script was used.

| File | Content |
|---|---|
| `uniqlo_at_2026-11-25.csv` | 44 products: 20 women's/men's pairs and 4 items without a partner. Columns as on the shop: section, title, current and regular price (€), fabric details exactly as written on the page, link |
| `format.yaml` | How ingestion reads this file: columns, gender values, outer-fabric parts, material names, product-type keywords |
| `ground_truth.csv` | The 20 correct pairs, with how certain the pairing is. Used for the F1 check of the matching agent (SLO S5) |

Notes:
- The data is kept in the shop's own format on purpose (catalogues can have any format). Ingestion turns it into `Product` objects.
- Prices and compositions can change; the file records the state of 25.11.2026.
- Only the outer fabric is scored (body, shell or face; not lining or filling). When a page lists one composition per colour, the first is used.
- Load into the database: `python -m fairtag.ingestion data/raw/uniqlo` (ADR-023).
