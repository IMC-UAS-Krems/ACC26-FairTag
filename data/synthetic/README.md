# Synthetic catalogues

Generated from the real hand-collected pairs in `data/raw/` by `services/api/src/fairtag/synthetic.py` (ADR-023). Do not edit by hand: a test checks that these files match the generator.

```bash
python -m fairtag.synthetic data/synthetic            # regenerate these three brands
python -m fairtag.synthetic /tmp/load --pairs 4651    # 10,000 products for the load test (N2), not committed
python -m fairtag.ingestion data/synthetic/pinkprice  # load one into the database
```

| Brand | Shop format | Pairs | Products | Planted cases | Catalogue score |
|---|---|---|---|---|---|
| `fairline` | Uniqlo (English) | 20 | 43 | all `fair` | 100 |
| `pinkprice` | Uniqlo (English) | 30 | 64 | mostly `pink_tax`, some `cheaper_fabric` and `fair` | 81.56 |
| `modehaus` | Bershka (German) | 20 | 43 | `fair`, `pink_tax`, `cheaper_fabric`, `men_pay_more` | 86.32 |

Each folder:

- `catalogue.csv`: the products, shuffled; some have no counterpart
- `format.yaml`: how `fairtag.ingestion` reads the file
- `ground_truth.csv`: the correct women's/men's pairs (F1 check, SLO S5)
- `cases.csv`: the planted case of each pair

Cases: `fair` = same materials and price; `pink_tax` = women's version 10–35 % dearer; `cheaper_fabric` = same price, half of the women's fabric replaced by polyester or acrylic; `men_pay_more` = men's version 10–30 % dearer.
