# FairTag API – draft spec

Status: **implemented** except the routes marked "(proposed)" (30.11.2026) · owner: Lucía

The routes the frontend (Jessica) and the demo use. Each route calls one
method of the orchestrator (`services/api/src/fairtag/orchestrator.py`).
FastAPI generates the full OpenAPI spec from the routes at `/docs`; this page
is the short version to agree on first.

## Conventions

- **Auth (N3):** every route except `/health` and `/metrics` needs the header
  `X-API-Key`. Missing or unknown key → `401`.
- **One brand per key.** Each key belongs to exactly one brand, so the brand
  always comes from the key, never from the request. For the demo there is one
  key per demo brand. Keys live in the Kubernetes Secret `fairtag-secrets`
  as `API_KEYS="key:brand,key:brand"` (ADR-022).
- **A brand only sees its own data.** An audit of another brand answers `404`,
  exactly like an unknown id, so a brand cannot find out which audit ids of
  other brands exist.
- **Audit JSON** = the format of [`docs/data-ai/sample_audit.json`](../data-ai/sample_audit.json)
  (Irena). `status` is `complete` or `report_pending` (`AuditStatus` in `domain.py`).
  The score is `result.score` (`CatalogueScore.to_dict()`).
- **Full report:** the API adds a `report` field to the audit JSON
  (`AuditRecord.report` in `domain.py`; the sample does not show it). It is
  `null` while the report is pending.
- **Errors:** `{"detail": "<message>"}` (FastAPI default).
- **`503`** on every audit route while the API is not connected to the Reports DB
  (`build_orchestrator()` not wired yet).

## Routes

| Route | Orchestrator | Success | Errors |
|---|---|---|---|
| `GET /brands` (proposed) | – (catalogue store) | `200` the key's brand and its catalogue | `401` |
| `POST /audits` | `analyse_brand(brand_id)` | `200` complete · `202` report pending | `401`, `404` no catalogue for the brand, `422` catalogue cannot be scored |
| `GET /audits` (proposed) | `list_audits(brand_id)` | `200` the brand's past audits, newest first | `401` |
| `GET /audits/{id}` | `get_audit(id, brand_id)` | `200` audit JSON without the full report | `401`, `404` |
| `GET /audits/{id}/report` | `get_report(id, brand_id)` | `200` full report · `202` still pending | `401`, `404` |

`brand_id` in the orchestrator column is always the brand of the caller's key.
"(proposed)": not built yet; they need the store methods in open question 1.

### `GET /brands`

A list (with one entry, since a key has one brand), so the format still works
if we ever allow several brands per key.

```json
[{"brand_id": "demo-basics", "name": "Demo Basics", "product_count": 10, "catalogue_version": "3f9c…"}]
```

### `POST /audits`

No request body: the brand comes from the key.

- **`200`**: cache hit (the same catalogue version was already audited, ADR-004)
  or GREEN grid. Audit JSON with `"status": "complete"`, the score in
  `result.score` and the full `report`.
- **`202`**: AMBER/RED grid. Audit JSON as in `sample_audit.json`
  (`"status": "report_pending"`, score and pairs in `result`) with
  `"report": null`. The frontend then polls `GET /audits/{id}/report`.

### `GET /audits`

Short entries for the frontend's "past audits" list (`score` = `result.score`):

```json
[{"audit_id": "…", "created_at": "2026-11-25T16:00:00+00:00", "status": "complete", "score": 82.39, "model_tier": "large"}]
```

### `GET /audits/{id}`

Audit JSON as in `sample_audit.json` (score, categories, pairs, status, model
used), without the full report.

### `GET /audits/{id}/report`

- **`200`**: `{"audit_id": "…", "status": "complete", "report": {…}}`
  (report format: Jessica's report generator, ADR-021).
- **`202`**: `{"audit_id": "…", "status": "report_pending", "waiting_s": 5400}`.

## Open questions

1. **Irena:** `GET /brands` needs the brand name and product count, and
   `GET /audits` needs a list of a brand's audits. Neither `CatalogueStore` nor
   `ReportStore` has a method for this yet. Could we add
   `CatalogueStore.brand_info(brand_id)` and `ReportStore.list_for_brand(brand_id)`?
2. **Jessica:** is the format inside `report` fixed yet (ADR-021)? And does
   the frontend need anything that is not in this list?

## Metrics

From the orchestrator metrics proposed in `data-ai-design.md`,
`analyse_brand()` emits `fairtag_audits_total{tier, cache_hit}`.
`fairtag_equity_score` is recorded by Irena's `save_audit()` (#12), so it is
defined only once.
