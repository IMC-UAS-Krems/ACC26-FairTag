# Requirements traceability

Owner: Jessica Iozo · Status: 02.12.2026 (after #22–#33)

Every requirement from [architecture.md](architecture.md) and every SLO from the
[carbon design](carbon/carbon-design.md), traced to the decision (ADR), the code
that implements it and the test that checks it. Paths are relative to the
repository root; `api/` means `services/api/src/fairtag/`.

How to read the last column: **unit** = runs in CI on every pull request
(coverage ≥ 90 %), **AI eval** = `tests/ai_eval`, runs in CD on a GREEN grid,
**SLO** = `scripts/slo_test.py` against the running cluster
([SLO test report](carbon/slo-test-report.md)), **demo** = shown live with
`scripts/carbon_demo.py` and Grafana.

## Functional requirements

| ID | Requirement | Decision | Implemented in | Checked by |
|---|---|---|---|---|
| F1 | Data ingestion: read a brand's catalogue in its own format and load it into the database | ADR-023, ADR-024 | `api/ingestion.py` (+ `data/raw/<brand>/format.yaml`), `api/storage.py` | unit: `test_ingestion.py` (Uniqlo read completely, invalid rows stop the import, missing columns), `test_storage.py` |
| F2 | Garment matching: pair equivalent women's and men's items with the LLM matching agent | ADR-005 | `api/matching.py` (visible steps: same-name pairs without the LLM, shortlist, LLM judges the rest, JSON check, rule-based fallback only above a minimum name similarity, #27) | unit: `test_matching.py` (prices and materials never in the prompt, invalid answers, dropped items rescued, weak matches rejected, umlauts kept); AI eval: `test_matching_quality.py` (F1 per tier) |
| F3 | Equity scoring per pair, product type and catalogue | ADR-005, ADR-015 | `api/scoring.py`, `api/materials.py`, `material_weights.yaml` | unit: `test_scoring.py` (README example, same input 100× → same score), `test_materials.py` |
| F4 | Carbon monitoring: read the grid's carbon intensity before heavy work | ADR-001, ADR-017 | `services/carbon/` (Carbon Controller: Electricity Maps, simulated fallback), `api/worker.py` (`carbon_signal`) | unit: `test_carbon_controller.py` (levels, 2 readings in a row, no value → AMBER), `test_worker.py`; demo |
| F5 | Carbon-aware routing: GREEN → full report now; AMBER/RED → score now, report queued | ADR-001, ADR-002, ADR-003 | `api/orchestrator.py` (`analyse_brand`), Scaler (`services/scaler/`) | unit: `test_orchestrator.py` (GREEN complete with large model, small tier → report pending), `test_api.py` (200 vs 202); demo |
| F6 | Queued processing: background job writes pending reports when the grid is clean | ADR-001, ADR-003 | `api/worker.py` (CronJob), `orchestrator.process_pending_reports` (24 h rule, 20 min budget, FAILED after 3 tries), `charts/fairtag/templates/report-cronjob.yaml` | unit: `test_report_queue.py`, `test_worker.py`, `test_storage.py` (FAILED after 3 runs) |
| F7 | Caching and API: store audits, return existing ones without recomputing | ADR-004, ADR-022, ADR-024 | `api/storage.py` (`find_latest`, catalogue version hash), `api/api.py` (routes, API-key auth) | unit: `test_orchestrator.py` (cache hit runs no LLM), `test_api.py` (401/404/409, other brands' audits hidden) |
| F8 | Observability: metrics for system health, AI and carbon | ADR-013, ADR-019 | `/metrics` of API, Carbon Controller, Scaler; `charts/fairtag/dashboards/*.json`; `charts/fairtag/files/prometheus/alert-rules.yml`; `api/energy.py` | unit: `test_api.py` (metrics, route labels), `test_energy.py`; CI: `promtool check rules`, dashboard JSON check; CodeCarbon in CI → Pushgateway → system-health row "CI pipeline footprint (CodeCarbon, measured)" |
| F9 | Report generation: charts and a short written explanation, no price suggestions | ADR-020, ADR-021 | `api/report_generator.py` (Plotly + LLM comment per chart, price filter, fallback text), `services/frontend/` | unit: `test_report_generator.py`, `test_frontend_app.py`, `test_frontend_client.py` |

## Non-functional requirements

| ID | Requirement (target) | Decision | Implemented in | Checked by |
|---|---|---|---|---|
| N1 | Reliability: same input, same result (100 % identical scores) | ADR-005 | fixed formula in `scoring.py`; LLM at temperature 0 with a fixed seed; the LLM never changes a number | unit: `test_scoring.py::test_same_input_gives_identical_output_100_times`, `test_orchestrator.py::test_same_catalogue_gives_the_same_score` |
| N2 | Scalability: catalogues up to 10,000 products, API 1–3 replicas | ADR-007 | HPA on the API (`values.yaml`: `api.autoscaling`), batching in `matching.py`, `python -m fairtag.synthetic --pairs 4651` (10,000 products) | load test: `tests/load/locustfile.py` (Lucía); measured 10,000 products: 32 s without the LLM, 296 LLM calls, about 50 min with llm-small on a laptop CPU (ADR-007) |
| N3 | Security: a brand only sees its own data; secrets protected | ADR-008, ADR-022 | API keys per brand (brand from the key, constant-time compare); Kubernetes Secrets; non-root containers; only the Scaler has Kubernetes rights (llm-large only) | unit: `test_api.py` (401, foreign audit → 404), `test_scaler.py` (token, allow-list, max replicas) |
| N4 | Dependability: no catalogue lost after restarts | ADR-007, ADR-024 | PostgreSQL StatefulSet with a persistent volume; model caches on volumes | manual restart test (Lucía); unit: `test_storage.py` (failed transaction changes nothing) |
| N5 | Energy: no unnecessary recalculation | ADR-004 | cache by catalogue version (`find_latest`); a second request while matching answers "running" instead of matching again | unit: `test_orchestrator.py` (cache hit counts no energy, second request does not match again); Grafana: audits by cache hit |
| N6 | Energy: CO₂ per analysis is measured | ADR-019 | `api/energy.py` (power × time × intensity) around every audit and report; footprint saved in each report; CodeCarbon in CI | unit: `test_energy.py`, `test_report_queue.py` (footprint in the report); Grafana row "CO2 per audit and report (estimated)"; measured CI run (CodeCarbon): 641 tests, 0.024 g CO₂e (03.12.2026) |
| N7 | Energy: non-urgent work waits for greener electricity | ADR-001, ADR-012, ADR-018 | report queue + CronJob; llm-large off in RED; zone switch to the greenest EU zone; CD carbon gate (no deploy on RED) | unit: `test_report_queue.py`, `test_carbon_controller.py` (zone switch, scaler retry); demo; SLO T8 |
| N8 | Availability: reports load quickly and are available at every level | ADR-002, ADR-016 | llm-small always on; rolling updates with `maxUnavailable: 0`; new llm-large pod Ready before the old one stops | SLO T1, T4, T6b; real 3-node minikube run 02.12.2026: RED/GREEN switch and zone move AT → NO with 100 % availability (ADR-016) |

## SLOs (carbon design)

| SLO | Target | Requirement | Checked by |
|---|---|---|---|
| S1 | API available ≥ 99 % at every carbon level, also during a switch | N8 | SLO T4, T6b |
| S2 | Saved report p95 < 2 s | N8, F7 | SLO T1; alert `HighApiLatency` |
| S3 | New score p95 < 2 min | F2, F3 | SLO T2 (known limit: the Uniqlo run took 544 s on a laptop CPU; matching speed-up by Irena, review 01.12.) |
| S4 | Full report < 5 min on GREEN, ≤ 24 h otherwise | F6, N7 | SLO T7; unit: `test_report_queue.py` (24 h rule); alert `PendingReportTooOld` |
| S5 | Matching F1 ≥ 0.95 (large), ≥ 0.90 (small) | F2 | AI eval `test_matching_quality.py`; SLO T3 |
| S6 | Reconfiguration ≤ 15 min after a level change or a greener zone | F5, N7 | SLO T5, T6; unit: `test_carbon_controller.py` |
| CO₂ | ≥ 30 % less CO₂ than an always-large baseline over a simulated day | N6, N7 | SLO T8 (`scripts/estimate_idle_co2.py` + report footprints) |

## Use cases

| Use case | Requirements | Sequence diagram |
|---|---|---|
| UC1 Analyse brand | F2, F3, F4, F5, F7, N1, N5, N6 | `seq_analyse_brand.puml` |
| UC2 Process pending reports | F6, F9, N6, N7 | `seq_process_pending_reports.puml` |
| UC3 View audit or report | F7, N3, N8 | `sequence_retrieve_cached_report.puml` |
| Carbon-driven reconfiguration | F4, F5, N7, N8 | `seq_carbon_reconfiguration.puml` |
