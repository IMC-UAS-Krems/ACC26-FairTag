# Bershka Austria – real sample catalogue

Collected by hand on 30.11.2026 from the public product pages of https://www.bershka.com/at/ (owner: Jessica). Each product page was opened in a normal browser, one at a time, and the name, price and the composition section were copied. No scraping script was used (ADR-023).

| File | Content |
|---|---|
| `bershka_at_2026-11-30.csv` | 17 products: 7 women's/men's pairs and 3 items without a partner. Columns in the shop's own (German) wording: department, article name, current and old price (€), composition exactly as written on the page, note, link |
| `format.yaml` | How ingestion reads this file: columns, gender values (Damen/Herren), outer-fabric parts, German material names, product-type keywords |
| `ground_truth.csv` | The 7 correct pairs, with how certain the pairing is. Used for the F1 check of the matching agent (SLO S5) |

Notes:
- The data is kept in the shop's own format and language on purpose (catalogues can have any format). Ingestion turns it into `Product` objects.
- Prices and compositions can change; the file records the state of 30.11.2026.
- `preis_eur` is the current price on that day. For reduced items the old price is in `alter_preis_eur` (empty when not on sale).
- Only the outer fabric is scored (`AUSSEN` / `HAUPTSTOFF`; not `SEKUNDÄRSTOFF` or `FUTTER`).
- On the website the fabric parts are listed one below the other. We separated them with " / " in one cell (as ingestion expects), so the "/" is ours, not the shop's.
- Recycled or organic content (RCS / OCS certificates) is only written in `hinweis`; the composition column has the plain fibre names, so it is not scored as recycled or organic.
- Items without a partner in this sample: `2489/741/800` (women's wide-leg trousers), `5495/190/800` (men's wide-leg trousers, "coming soon"), `2438/190/800` (men's hoodie).
- Colour variants: `ref` ends with the colour code, and the link opens that colour (`colorId`). The composition of `2421/727/800` was taken from the grey variant `2421/727/812`; `2997/134/250` was recorded in white, without print. The hoodies `2438/190/800` and `2641/700/800` have no link.
- Load into the database: `python -m fairtag.ingestion data/raw/bershka` (ADR-023).
