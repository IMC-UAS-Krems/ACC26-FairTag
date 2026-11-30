# Uniqlo Austria – real sample catalogue

Collected by hand on 25.11.2026 from the public product pages of https://www.uniqlo.com/eu-at/en/ (owner: Irena). Each product page was opened in a normal browser, one at a time, and the name, price and the "Fabric details" section were copied. No scraping script was used.

| File | Content |
|---|---|
| `uniqlo_at_2026-11-25.csv` | 24 products: 10 women's/men's pairs and 4 items without a partner. Columns as on the shop: section, title, current and regular price (€), fabric details exactly as written on the page, link |
| `ground_truth.csv` | The 10 correct pairs, with how certain the pairing is. Used for the F1 check of the matching agent (SLO S5) |

Notes:
- The data is kept in the shop's own format on purpose (catalogues can have any format). Ingestion turns it into `Product` objects.
- Prices and compositions can change; the file records the state of 25.11.2026.
- Some materials are not in `material_weights.yaml` yet: cashmere, elastomultiester, polyamide, lyocell, down and feathers. They must be added before these products can be scored.
- Some products list several parts (body, lining, rib, filling) or several compositions per colour. Ingestion has to decide which part counts (planned: the body/shell fabric).
