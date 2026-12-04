# FairTag API – spec

Status: **implemented** (01.12.2026) · owner: Lucía

The routes the frontend (Jessica) and the demo use. Each route calls one
method of the orchestrator (`services/api/src/fairtag/orchestrator.py`).
FastAPI generates the full OpenAPI spec from the routes at `/docs`; this page
is the short version.

## Conventions

- **Auth (N3):** every route except `/health`, `/metrics` and FastAPI's
  generated `/docs` and `/openapi.json` needs the header `X-API-Key`. Missing or unknown key → `401`.
- **One brand per key.** Each key belongs to exactly one brand, so the brand
  always comes from the key, never from the request. For the demo there is one
  key per demo brand. Keys live in the Kubernetes Secret `fairtag-secrets`
  as `API_KEYS="key:brand,key:brand"` (ADR-022).
- **Request id.** Every answer has the header `X-Request-ID`. A caller may send
  its own (up to 64 characters); otherwise the API makes one. The API and
  orchestrator log lines of that request carry the same id, so
  `kubectl logs -f deploy/fairtag-api -n fairtag | grep <id>` shows one request
  from start to end.
- **A brand only sees its own data.** An audit of another brand answers `404`,
  exactly like an unknown id, so a brand cannot find out which audit ids of
  other brands exist.
- **Audit JSON** = the format of [`docs/data-ai/sample_audit.json`](../data-ai/sample_audit.json)
  (Irena). `status` is `complete`, `report_pending` or `failed` (`AuditStatus` in `domain.py`;
  `failed`: the report CronJob gave up after 3 attempts, the score is still valid).
  The score is `result.score` (`CatalogueScore.to_dict()`).
- **Full report:** the API adds a `report` field to the audit JSON
  (`AuditRecord.report` in `domain.py`; the sample does not show it). It is
  `null` while the report is pending.
- **Errors:** `{"detail": "<message>"}` (FastAPI default).
- **`503`** on every audit route while the database cannot be reached: at
  startup, or when it goes away later (e.g. a Postgres restart, N4). Temporary:
  the next request tries again.

## Routes

| Route | Orchestrator | Success | Errors |
|---|---|---|---|
| `GET /brands` | `brands(brand_id)` | `200` the key's brand and its catalogue (`[]` before its first import) | `401` |
| `POST /audits` | `analyse_brand(brand_id)` | `200` complete or failed · `202` report pending or running | `401`, `404` no catalogue for the brand, `422` catalogue cannot be scored |
| `GET /audits` | `list_audits(brand_id)` | `200` the brand's past audits, newest first | `401` |
| `GET /audits/{id}` | `get_audit(id, brand_id)` | `200` audit JSON without the full report | `401`, `404` |
| `GET /audits/{id}/report` | `get_report(id, brand_id)` | `200` full report · `202` still pending | `401`, `404`, `409` report failed |

`brand_id` in the orchestrator column is always the brand of the caller's key.

### `GET /brands`

A list (with one entry, since a key has one brand), so the format still works
if we ever allow several brands per key. Empty while the brand has no imported
catalogue. No display name is stored with a catalogue, so `name` is the brand id.

```json
[{"brand_id": "demo-basics", "name": "demo-basics", "product_count": 10, "catalogue_version": "3f9c…", "imported_at": "2026-11-29T10:00:00+00:00"}]
```

### `POST /audits`

No request body: the brand comes from the key.

- **`200`**: a complete audit, from the cache (the same catalogue version was
  already audited, ADR-004) or newly made on a GREEN grid. Audit JSON with
  `"status": "complete"`, the score in `result.score` and the full `report`.
  A cached `failed` audit also answers `200` (score only, see below).
- **`202`**: AMBER/RED grid, a GREEN audit whose report failed, or a cached
  audit whose report is still pending. Audit JSON as in `sample_audit.json`
  (`"status": "report_pending"`, score and pairs in `result`) with
  `"report": null`. The frontend then polls `GET /audits/{id}/report`.
- **`202` running**: an audit of the same catalogue is still being matched
  (matching takes minutes on a laptop). Body
  `{"status": "running", "detail": "…"}`, header `Retry-After: 30`. Nothing is
  stored and no second matching starts; send `POST /audits` again after
  `Retry-After` and you get the finished audit from the cache. Tell the two
  202 answers apart by `status`. Limit: checked per API pod, so with 2–3
  replicas a retry on another pod can still start a second matching.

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
- **`409`**: the report failed 3 times and is not retried (status `failed`, #21).
  `{"detail": "…"}`. The score stays valid; the next catalogue import (new
  version) gets a new audit and a new report. `POST /audits` returns the
  failed audit from the cache with `200` until then.

## Metrics

From the orchestrator metrics proposed in `data-ai-design.md`,
`analyse_brand()` emits `fairtag_audits_total{tier, cache_hit}`, and
`fairtag_audits_in_progress` shows how many audits are matching right now.
`fairtag_equity_score` is recorded by Irena's `save_audit()` (#12), so it is
defined only once.
