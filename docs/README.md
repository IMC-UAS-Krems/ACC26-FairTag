# FairTag

**Same fabric. Same price.**

**Carbon-aware pricing-equity auditing for fashion catalogues.**

Fashion brands often sell near-identical basics (T-shirts, jeans, hoodies) in women's and men's versions at different prices, or at the same price with cheaper materials. In catalogues with thousands of products and many pricing teams, these gaps are easy to miss. FairTag finds matching women's/men's pairs, compares price per material quality, and returns a transparent **pricing-equity score (0–100)** per pair, per product type and for the whole catalogue.

It is also designed to be **energy-aware**: when the electricity grid is carbon-intensive, FairTag switches to a smaller LLM, returns only the score, and defers the heavy report until the grid is greener.

> Tested on real product data collected by hand from shop websites (Uniqlo, Bershka), plus synthetic catalogues generated from it (ADR-023). H&M was collected too (Lucía), but is not loaded: for 24 of its 35 products the shop gives no full material composition, so they cannot be scored fairly.

---

## Key features

| Feature | What it does |
|---|---|
| **Automatic garment matching** | An LLM agent pairs equivalent women's/men's basics from unstructured product descriptions (F2) |
| **Deterministic scoring** | Final scores come from a fixed weighted-material formula, so the same input always gives the same result (N1) |
| **Carbon-aware routing** | Grid carbon intensity decides model size and whether the full report is built now or queued (F4, F5) |
| **Deferred reports** | A scheduled job generates queued reports once the grid is clean (F6) |
| **Result caching** | Existing audits are served from the DB with no LLM re-run (F7, N5) |
| **Observability** | Prometheus metrics and Grafana dashboards for health, AI performance and gCO₂e per audit (F8, N6) |
| **Carbon-aware redeployment** | On a high-carbon grid the large LLM deployment is scaled to 0 replicas and switched back on when the grid is cleaner; in a multi-node cluster it is moved to the node (zone) with the cleanest electricity |

---

## How scoring works

1. **Material score** `M = Σ (material share × material value)`. Values: linen 9, cashmere 9, organic cotton 8, wool 8, cotton 6, lyocell 6, recycled polyester 5, modal 5, viscose 4, polyamide 4, polyester 3, elastomultiester 3, acrylic 2, elastane 2.
2. **Price per quality point** `Q = P / M`
3. **Gap** `G = (Q_w − Q_m) / Q_m × 100%`
4. **Equity score** `S = max(0, 100 − |G|)`, where 100 means perfectly fair.

*Example* (synthetic brand `pinkprice` in [`data/synthetic`](../data/synthetic), generated from the real Uniqlo data): the women's PUFFERTECH Jacket costs €59.90 in 50% polyamide / 50% polyester (M = 0.5 × 4 + 0.5 × 3 = 3.5, Q = 17.11); the men's version costs the same €59.90 in 100% polyamide (M = 4, Q = 14.97). Same price, cheaper fabric: G = +14.29%, so **S = 85.71**, and the gap would be 0 at a women's price of €52.41. A pink-tax pair in the same catalogue, a women's PUFFERTECH Parka at €92.90 vs. €69.90 for the men's (both 100% polyamide), gives G = +32.90% and S = 67.10. The whole `pinkprice` catalogue scores **81.56**; the all-fair brand `fairline` scores 100. Details: [Data and AI design](data-ai/data-ai-design.md).

The material values are **configuration**: they live in [`services/api/src/fairtag/material_weights.yaml`](../services/api/src/fairtag/material_weights.yaml) and are validated at startup (every value must be a number from 0 to 10).

The LLM **never calculates a number**: it finds the women's/men's pairs and, in the full report, writes short comments on the charts. Scoring is plain code, which keeps results explainable and repeatable (ADR-005, ADR-021).

---

## Architecture

```
 Brand user ──► Streamlit frontend ──► FairTag API (FastAPI + orchestrator, 1–3 replicas)
                                          │        │            │
                          cache / results │        │ tier?      │ inference
                                          ▼        ▼            ▼
                                   ┌───────────┐ ┌──────────────────┐ ┌──────────────────────┐
                                   │PostgreSQL │ │Carbon Controller │ │ llm-small  (always on)│
                                   │catalogues │ │GREEN/AMBER/RED   │ │ llm-large  (0 or 1)   │
                                   │audits     │ └───┬─────────┬────┘ └──────────▲───────────┘
                                   │reports    │     │         │ level changed   │ scale 0 ↔ 1
                                   └─────▲─────┘     │         ▼                 │
                                         │           │   ┌──────────┐            │
                          PENDING reports│           │   │ Scaler   │────────────┘
                                         │           │   │ (RBAC)   │   Kubernetes API
                              ┌──────────┴─────────┐ │   └──────────┘
                              │ Report CronJob     │◄┘ level?
                              │ (every 5 min)      │
                              └────────────────────┘
        Electricity Maps API / simulator ──► Carbon Controller
        Prometheus (scrapes /metrics) ──► Grafana (dashboards, alerts)
        CI (CodeCarbon) ──► Pushgateway ──► Prometheus
```

UML diagrams: see [Diagrams](#diagrams). Full specification, use cases and ADRs: [Architecture](architecture.md). Every requirement and SLO traced to its ADR, code and test: [Traceability](traceability.md).

### Components

| Component | Responsibility | Owner |
|---|---|---|
| **Frontend** (Streamlit) | Login via API key, catalogue selection, score view, report view, pending-report status, carbon banner, past audits | Jessica |
| **FairTag API / Orchestrator** (FastAPI) | Central decision point: cache lookup → carbon tier → route (full report now or queued) | Lucía |
| **Carbon Controller** | Grid carbon intensity from Electricity Maps (zone AT) or a simulated signal; decides GREEN / AMBER / RED | Jessica |
| **Scaler (scaling hook)** | The only component allowed to change `llm-large` through the Kubernetes API: scale it (0 ↔ 1, `POST /scale`) and move it to another zone (`POST /move`); called by the Carbon Controller | Lucía |
| **Matching agent** | "FairTag Matchmaker": LLM agent (via Ollama, large or small model) that pairs women's/men's products in visible steps, with fallbacks; plain Python, no agent framework (`services/api/src/fairtag/matching.py`, [design](data-ai/data-ai-design.md)) | Irena |
| **Scoring engine** | Deterministic weighted-material formula (`services/api/src/fairtag/scoring.py`, [design](data-ai/data-ai-design.md)) | Irena |
| **Report Generator** | Plotly charts and one short LLM comment per chart, no price suggestions (GREEN, or after 24 h with the small model) | Jessica |
| **Report CronJob** | Picks up PENDING reports and processes them when the Carbon Controller allows it | Jessica (script), Lucía (manifest) |
| **PostgreSQL** | Catalogues, audit results, report queue; persistent volume, so no data is lost on restart (N4) | Irena (schema), Lucía (deployment) |
| **Ollama** `llm-small` / `llm-large` | `qwen2.5:0.5b` / `llama3.2:3b` (configurable); models cached on a volume | Lucía (deployment) |
| **Prometheus / Grafana** | System, AI and carbon metrics, alert rules, dashboards provisioned from JSON; a Pushgateway receives the CodeCarbon footprint of every CI run | Lucía (+ panels from everyone) |

### Carbon-aware policy

From [`carbon/carbon-design.md`](carbon/carbon-design.md). Signal: carbon intensity *I* in gCO₂/kWh, polled every 5 minutes. All values are configurable.

| Level | Condition | Model for requests | `llm-large` replicas | Full reports |
|---|---|---|---|---|
| **GREEN** | I < 150 | Large | 1 | Generated immediately; the CronJob processes the queue |
| **AMBER** | 150 ≤ I ≤ 300 | Small | 1 (stays loaded) | Queued |
| **RED** | I > 300 | Small | 0 (switched off) | Queued |
| **Already audited** | any | None | – | Served from the DB cache |

- **Hysteresis:** the level only changes after 2 consecutive readings (10 minutes), to avoid flapping.
- **Fail-open:** if no signal is available, the level is AMBER.
- **Maximum waiting time:** a queued report waits at most 24 h; after that it is generated with the small model.

Report CronJob settings (environment variables; defaults in [`config.py`](../services/api/src/fairtag/config.py)):

| Setting | Default | What it does |
|---|---|---|
| `MAX_REPORT_WAIT_H` | `24` | A queued report waits at most this long, then it is made with the small model. The alert `PendingReportTooOld` uses the same 24 h. |
| `REPORT_TIME_BUDGET_S` | `1200` | The CronJob starts no new report after 20 min; the rest waits for the next run. Helm: `worker.reportTimeBudgetS`. |

---

## Usage

### For brand users (frontend)
1. **Log in** to your brand account. You only ever see your own brand's data (N3).
2. **Select your catalogue.** It is already in the database (loaded with `python -m fairtag.ingestion`, ADR-023); there is no upload in the frontend.
3. **Run the audit.** You get one of two results:
   - **Clean grid:** score and full report with graphs, per-category breakdown and a short comment per chart (no price suggestions, ADR-021).
   - **High-carbon grid:** the score right away, and a "report scheduled for greener energy" status. Come back later to see it.
4. **Revisit past audits.** They load instantly from the cache.

### For API clients
| Endpoint | Purpose |
|---|---|
| `GET /brands` | The key's brand and its catalogue (product count, version) |
| `POST /audits` | Audit the brand's catalogue: `200` with the full report, or `202` with the score while the report waits for a greener grid |
| `GET /audits` | The brand's past audits, newest first |
| `GET /audits/{id}` | Fetch score and status (`complete` / `report_pending` / `failed`) |
| `GET /audits/{id}/report` | Fetch the full report (`200`), or how long it has been waiting (`202`), or `409` if it failed 3 times; never generated on request |
| `GET /health` | Liveness/readiness; also returns the deployed version |
| `GET /metrics` | Prometheus metrics |

The `/audits` routes need the header `X-API-Key`; the key decides the brand (ADR-022). Details and errors: [api-spec.md](api/api-spec.md).

### Operations (DevOps)
- **Containerised** with Docker (one image per service in `services/`) and deployed to **Kubernetes (minikube)** with the Helm chart [`charts/fairtag`](../charts/fairtag).
- **CI/CD with GitHub Actions on a self-hosted runner** (our own machine, as in the course example `9-cicd`, ADR-009). If the runner is off, the repository variable `RUNNER=ubuntu-latest` moves CI, PR title and release to GitHub's machines; CD always runs locally.
  - **CI** ([`ci.yaml`](../.github/workflows/ci.yaml)) runs on every pull request. It checks lint, all tests with a **≥ 90 % coverage gate**, the Helm chart, the alert rules and the Docker builds. [`scripts/ci_local.sh`](../scripts/ci_local.sh) runs the same checks without GitHub.
  - **PR title** ([`pr-title.yaml`](../.github/workflows/pr-title.yaml)) checks that the pull request title follows Conventional Commits, and re-runs when the title is edited. Commits inside a PR can have any name. Branch protection on `main` requires 1 approval from a teammate and both checks, "CI passed" and "PR title".
  - **Release** ([`release.yaml`](../.github/workflows/release.yaml)) runs on merge to `main` (squash merge only). The version comes from the PR title that became the commit on `main` (`fix` → patch, `feat` → minor, breaking → major), and the workflow creates a tag and a GitHub Release.
  - **CD** ([`cd.yaml`](../.github/workflows/cd.yaml)) runs on the self-hosted runner on the minikube laptop. It builds the images with the version tag, runs `helm upgrade --atomic`, then a smoke test with automatic rollback. It reaches the services through `kubectl proxy` ([`scripts/with_proxy.sh`](../scripts/with_proxy.sh)), so it works on macOS too.
  - **Carbon-aware CD:** on a RED grid the deploy is deferred and retried hourly. Heavy jobs (AI evaluation) only run on GREEN. A deploy only changes the version: `--reset-then-reuse-values` keeps the values the cluster was installed with (zone mode, check interval).
  - **CodeCarbon in CI:** every CI test run is measured with CodeCarbon and pushed to Grafana (system-health dashboard, row "CI pipeline footprint"). All 641 tests on the demo laptop: about 27 s, 0.22 Wh, **0.024 g CO₂e** (03.12.2026, CodeCarbon's estimate from the CPU's TDP, Austrian grid). These are measured values; the per-audit values below are our own estimate (ADR-019).
- **Dynamic behaviour:** when the level turns RED, the Carbon Controller calls the scaler, which scales `llm-large` to 0 replicas; requests use `llm-small`. The model stays cached on its volume, so switching back on does not re-download it. The DB stays on a persistent volume and does **not** move.
- **Zone switch** (multi-node minikube, `zones.enabled=true`, ADR-016): every extra node stands for one country (`zone=AT`, `zone=NO`, ...). When another zone is clearly greener, the Carbon Controller calls `POST /move` and the scaler sets `llm-large`'s nodeSelector to that zone. With a rolling update, the old pod keeps serving until the new one is Ready. Each zone node keeps its own model cache, so moving back to a zone doesn't download the model again. Everything else stays on the core node.
- **Availability during switches:** rolling updates with readiness probes and `maxUnavailable: 0` keep the API up during redeployments, and `llm-small` keeps serving while `llm-large` is off. First manual run (23.11.2026, single node, MacBook Intel): after RED the API kept answering; after GREEN `llm-large` was Ready again in about 10 s (model from the cache). Zone mode on Kubernetes (02.12.2026, three-node minikube, recorded): RED switched `llm-large` off, GREEN on again, then it moved from the AT node to the NO node with the old pod still running until the new one was ready; API availability 100 % (ADR-016). SLO run 02.12.2026 (docker compose, scaler dry-run): 100 % of 111 requests succeeded during the level and zone switches (T6b), 100 % of 266 over the whole run (T4), see the [SLO test report](carbon/slo-test-report.md).
- **Security:** no secrets in the repo (passwords and tokens are Kubernetes Secrets), non-root containers, and only the scaler gets Kubernetes API rights, limited to `llm-large` (N3).

### Observability
Prometheus scrapes every pod annotated with `prometheus.io/scrape`. Grafana loads all dashboards from [`charts/fairtag/dashboards/`](../charts/fairtag/dashboards).
- **System** (`system-health.json`): services up/down, firing alerts, request rate, latency p50/p95, 5xx ratio, `llm-large` replicas vs. carbon level, scale requests, report queue, **CO₂ of every CI run (CodeCarbon, measured)**
- **AI** (`ai.json`): matching duration p95 per model tier, pairs found, match confidence, fallbacks, cache-hit ratio, score distribution
- **Carbon** (`carbon.json`): carbon level and intensity per zone, `llm-large` zone and replicas, zone switches, report queue, **estimated gCO₂e per audit and report** (power × time × intensity, ADR-019)

### Reliability tests (N2, N4, N8)
- **N8, availability during a switch:** 100 % of 111 requests during the level and zone switches and 100 % of 266 over the whole SLO run (02.12.2026, [SLO test report](carbon/slo-test-report.md), T4/T6b); zone move on the three-node minikube with availability 100 % (above).
- **N2, catalogue size:** `python -m fairtag.synthetic /tmp/load --pairs 4651` writes 10,000 products in under a second. Reading them, the matching steps without the LLM and the scoring take about 32 s on a laptop CPU; the matching needs 296 LLM calls, about 50 min with `llm-small` on a laptop CPU (about 10 s per call). So 10,000 products work, but not within S3 on a laptop: the LLM pods, not the 1–3 API replicas, are the limit (ADR-007). Load test for the read routes: [`tests/load/locustfile.py`](../tests/load/locustfile.py).
- **N4, no data lost on restart:** count the rows, restart the database, count again:
  ```bash
  q() { kubectl exec -n fairtag postgres-0 -- psql -U fairtag -d fairtag -tAc "SELECT (SELECT count(*) FROM products), (SELECT count(*) FROM audits)"; }
  q; kubectl delete pod -n fairtag postgres-0; kubectl wait -n fairtag --for=condition=Ready pod/postgres-0 --timeout=120s; q
  ```
  The database is a StatefulSet with a persistent volume (ADR-007); while `postgres-0` restarts the API answers `503`, not `500`. Result on the demo cluster (03.12.2026): 211 products and 0 audits before and after deleting `postgres-0`, so nothing was lost.

**Alert rules** ([`alert-rules.yml`](../charts/fairtag/files/prometheus/alert-rules.yml)): HighApiLatency (p95 of the read routes > 2 s for 5 min, S2), HighApiErrorRate (> 5 % 5xx), ReportQueueGrowing, PendingReportTooOld (> 24 h), ServiceDown, ScalerErrors.

---

## Non-functional targets (SLOs)

| Goal | Target |
|---|---|
| Reproducibility | 100% identical scores on repeated runs (N1) |
| Scalability | Catalogues up to 10,000 products; API/analysis 1–3 replicas (N2) |
| Dependability | 0 lost catalogues after restarts (N4) |
| Availability | API ≥ 99 % at every carbon level (S1); saved reports p95 < 2 s (S2); new score p95 < 2 min (S3) |
| Full report | < 5 min on GREEN; ≤ 24 h on AMBER/RED (S4) |
| Matching quality | F1 ≥ 0.95 with the large model, ≥ 0.90 with the small model (S5) |
| Reconfiguration | ≤ 15 min after a level change (10 min hysteresis + 5 min scaling) (S6) |
| Energy | CO₂ measured per audit; non-urgent work deferred above the threshold; ≥ 30 % less CO₂ than an always-large baseline over a simulated day |

---

## Sustainability results

Measured on 02.12.2026 on a MacBook Air (CPU only) with `scripts/slo_test.py`; details, misses and the CO₂ calculation in the [SLO test report](carbon/slo-test-report.md). What each carbon measure saves and costs: [Sustainability trade-offs](carbon/sustainability.md).

| Scenario | gCO₂e / audit | Latency |
|---|---|---|
| Clean grid, large LLM, full report | 0.10 g (llm-large timed out on the CPU, llm-small answered) | 446 s |
| Dirty grid, small LLM, score only | 0.04 g (AMBER) · 0.16 g (RED, German names) | 62 s · 144 s |
| Cache hit | 0 g (no LLM) | 0.02 s (p95) |
| Redeployment switch time | – | RED decided at the next check; zone move 3.8 min (dry-run); llm-large Ready in ~10 s from its cache (23.11.) |

CO₂ over a simulated day compared with an always-large baseline: **56 % less** if only working time counts, **11 % less** if a loaded model uses as much power as a working one (not measured), see T8 in the report.

---

## Getting started

### Local (Docker Compose)
```bash
git clone https://github.com/IMC-UAS-Krems/ACC26-FairTag
cd ACC26-FairTag
docker compose up --build                  # postgres, small LLM, carbon, scaler (dry-run), api
docker compose --profile large up --build  # also the large LLM (~4 GB RAM)
curl localhost:8000/health
```

### Kubernetes (minikube + Helm)
```bash
minikube start --cpus 4 --memory 8g
minikube addons enable metrics-server
eval $(minikube docker-env)
for s in api carbon scaler frontend; do docker build -t fairtag-$s:0.0.0-dev services/$s; done
helm upgrade --install fairtag charts/fairtag -n fairtag --create-namespace \
  --set secrets.postgresPassword=<choose one>
kubectl get pods -n fairtag -w
```

The first start takes 5–10 minutes because Ollama downloads both models (about 2.5 GB). After that they come from the volume. Keep the Postgres password: put it in a git-ignored `charts/fairtag/values.local.yaml` and use `-f charts/fairtag/values.local.yaml` instead of `--set`.
The brands' API keys go into the same file (`secrets.apiKeys: "key1:demo-basics,key2:other-brand"`); without them every audit route answers `401`.

**Open the services.** On macOS with minikube's Docker driver, the minikube IP is not reachable from the Mac, so run [`scripts/open_ports.sh`](../scripts/open_ports.sh) (Ctrl+C to stop) and use `localhost`. On Linux the NodePorts work directly.

| What | macOS (`scripts/open_ports.sh`) | Linux (NodePort) |
|---|---|---|
| Frontend | `http://localhost:8501` | `http://$(minikube ip):30501` |
| API health / docs | `http://localhost:8000/health`, `/docs` | `http://$(minikube ip):30080` |
| Carbon status | `http://localhost:8001/carbon/status` | `http://$(minikube ip):30081` |
| Prometheus (alerts at `/alerts`) | `http://localhost:9090` | `http://$(minikube ip):30900` |
| Grafana (user `admin`) | `http://localhost:3000` | `http://$(minikube ip):32000` |

Grafana password: `kubectl get secret fairtag-secrets -n fairtag -o jsonpath='{.data.GRAFANA_ADMIN_PASSWORD}' | base64 -d`

**Toggle the simulated carbon signal** (demo, with `scripts/open_ports.sh` running):
```bash
# RED -> llm-large is switched off
curl -X POST localhost:8001/carbon/simulate -H 'Content-Type: application/json' -d '{"intensity": 400}'
# GREEN -> llm-large is switched back on
curl -X POST localhost:8001/carbon/simulate -H 'Content-Type: application/json' -d '{"intensity": 80}'
kubectl get pods -n fairtag -w   # watch llm-large disappear and come back
```

**Stop / resume:** `minikube stop` frees the memory; `minikube start` resumes with models, database and passwords kept.

**Tools on macOS without Homebrew:** Docker Desktop (installer from docker.com) puts `docker` in `~/.docker/bin`. minikube, kubectl and Helm can be downloaded as single binaries into `~/.local/bin`. Put `~/.local/bin` first in your `PATH`, so you use the `kubectl` that matches the cluster and not the one Docker Desktop installs.

### Kubernetes with zones (zone switch demo)
```bash
minikube delete                              # the zone setup needs a fresh cluster
ZONES="AT NO" MEMORY=4g scripts/minikube_zones.sh
# then run the eval/docker build/helm commands the script prints (they include --set zones.enabled=true)
kubectl get pods -n fairtag -o wide -l app=llm-large -w   # watch llm-large change node
```
One core node runs everything except `llm-large`; each zone node needs room for `llm-large` (about 2.5 GiB). With `ZONES="AT NO PL"` you get 4 nodes.

### Development
```bash
scripts/ci_local.sh                                   # all CI checks locally (lint, tests >= 90 %, Helm, alert rules, Docker builds)
scripts/ci_local.sh "feat(api): add audit endpoint"   # ... plus the PR title check
```
Or just the Python part: `pip install --only-binary=cryptography -r requirements-dev.txt`, then `ruff check . && ruff format --check . && pytest --cov`.
**PR titles** follow [Conventional Commits](https://www.conventionalcommits.org/) (`feat: ...`, `fix: ...`, `docs: ...`), because the release version is computed from them; you can fix a title on GitHub and the check re-runs. Commits inside a PR can be named freely. Every PR needs **1 approval from a teammate** and the checks "CI passed" and "PR title". Merge with **"Squash and merge"** (the only option), so the title becomes the commit on `main`.

---

## Architecture decisions
One file per decision in [`adr/`](adr/), all in the same format: context, options, decision, trade-offs (including sustainability) and consequences. Most ADRs also have an **Implementation** line saying where the decision is built and when it was last checked against the code.

| ADR | Decision | Status |
|---|---|---|
| [ADR-001](adr/ADR-001-carbon-policy.md) | Carbon policy with three levels (GREEN / AMBER / RED) | Accepted |
| [ADR-002](adr/ADR-002-model-tiering-and-scaling.md) | Model tiering and scaling of the large model (replaces the Checkpoint 1 "Carbon-aware model tiering") | Accepted |
| [ADR-003](adr/ADR-003-central-orchestrator-energy-policy.md) | Central orchestrator with an energy policy | Accepted (Checkpoint 1) |
| [ADR-004](adr/ADR-004-audit-result-caching.md) | Cache audit results in the database | Accepted (Checkpoint 1) |
| [ADR-005](adr/ADR-005-llm-matching-deterministic-scoring.md) | LLM for matching, fixed formula for scoring | Accepted (Checkpoint 1) |
| [ADR-006](adr/ADR-006-preloaded-synthetic-catalogues.md) | Preloaded synthetic catalogues | Superseded by ADR-023 |
| [ADR-007](adr/ADR-007-containers-kubernetes-helm.md) | Containers on Kubernetes (minikube), deployed with Helm, state on persistent volumes | Accepted |
| [ADR-008](adr/ADR-008-scaling-hook-least-privilege.md) | Separate scaling hook with least-privilege RBAC | Accepted |
| [ADR-009](adr/ADR-009-cicd-github-actions.md) | CI/CD pipeline: GitHub Actions on a self-hosted runner, versions from PR titles, merge gate | Accepted |
| [ADR-012](adr/ADR-012-carbon-aware-deployment-gate.md) | Carbon-aware gate in the deployment pipeline | Accepted |
| [ADR-013](adr/ADR-013-monitoring-prometheus-grafana.md) | Monitoring with Prometheus and Grafana, provisioned from the repository | Accepted |
| [ADR-015](adr/ADR-015-material-weights-in-config.md) | Material weights as configuration, not a database table | Accepted |
| [ADR-016](adr/ADR-016-zone-switch-infrastructure.md) | Infrastructure for moving the large model between zones | Accepted |
| [ADR-017](adr/ADR-017-carbon-signal-source.md) | Electricity Maps as carbon signal with a simulated signal as fallback | Accepted |
| [ADR-018](adr/ADR-018-zone-switch.md) | Zone switch – move the large model to the greenest zone | Accepted |
| [ADR-019](adr/ADR-019-carbon-measurement.md) | Measuring energy and CO₂: CodeCarbon in CI, our own estimate in the services | Accepted |
| [ADR-020](adr/ADR-020-frontend-streamlit.md) | Frontend with Streamlit | Accepted |
| [ADR-021](adr/ADR-021-report-generation.md) | Report generation with Plotly | Accepted |
| [ADR-022](adr/ADR-022-api-key-auth.md) | One API key per brand for the audit routes | Accepted |
| [ADR-023](adr/ADR-023-collected-product-data.md) | Hand-collected product data, synthetic catalogues generated from it | Accepted |
| [ADR-024](adr/ADR-024-one-database.md) | One PostgreSQL database for catalogues, audits and reports | Accepted |

ADR-010, ADR-011 were merged into ADR-009 and ADR-014 into ADR-007 (numbers are not reused).

## Diagrams
PlantUML sources (`.puml`) are the reference; the PNGs are rendered from them (`docker run --rm -v "$PWD/docs/diagrams:/data" -w /data plantuml/plantuml:1.2024.7 -tpng <file>.puml`).

| Diagram | Source | Image |
|---|---|---|
| C4 context (level 1) | [c4_context.puml](diagrams/c4/c4_context.puml) | [PNG](diagrams/c4/c4_context.png) |
| C4 containers (level 2) | [c4_container.puml](diagrams/c4/c4_container.puml) | [PNG](diagrams/c4/c4_container.png) |
| Component diagram | [component_diagram.puml](diagrams/component/component_diagram.puml) | [PNG](diagrams/component/component_diagram.png) |
| Component: Carbon Controller | [carbon_controller_component.puml](diagrams/component/carbon_controller_component.puml) | [PNG](diagrams/component/carbon_controller_component.png) |
| Use case diagram | [use_case_diagram.puml](diagrams/use%20case/use_case_diagram.puml) | [PNG](diagrams/use%20case/use_case_diagram.png) |
| Deployment diagram | [deployment_diagram.puml](diagrams/deployment/deployment_diagram.puml) | [PNG](diagrams/deployment/deployment_diagram.png) |
| Class: domain model (data and AI) | [domain_model.puml](diagrams/class/domain_model.puml) | [PNG](diagrams/class/domain_model.png) |
| Sequence: analyse brand (UC1) | [sequence_diagram1.puml](diagrams/sequence/sequence_diagram1.puml) | [PNG](diagrams/sequence/sequence_diagram1.png) |
| Sequence: process pending reports (UC2) | [sequence_diagram2.puml](diagrams/sequence/sequence_diagram2.puml) | [PNG](diagrams/sequence/sequence_diagram2.png) |
| Sequence: retrieve cached report | [sequence_retrieve_cached_report.puml](diagrams/sequence/sequence_retrieve_cached_report.puml) | [PNG](diagrams/sequence/sequence_retrieve_cached_report.png) |
| Sequence: carbon reconfiguration | [seq_carbon_reconfiguration.puml](diagrams/sequence/seq_carbon_reconfiguration.puml) | [PNG](diagrams/sequence/seq_carbon_reconfiguration.png) |
| Sequence: deploy new version | [sequence_deploy_new_version.puml](diagrams/sequence/sequence_deploy_new_version.puml) | [PNG](diagrams/sequence/sequence_deploy_new_version.png) |
| Sequence: monitoring alert | [sequence_monitoring_alert.puml](diagrams/sequence/sequence_monitoring_alert.puml) | [PNG](diagrams/sequence/sequence_monitoring_alert.png) |


## Repository structure
```
docs/                 documentation
├── README.md         this file
├── architecture.md   specification, use cases, ADRs
├── traceability.md   requirements and SLOs → ADR, code, tests
├── adr/              one file per ADR
├── carbon/           carbon-aware design, SLO test report, sustainability trade-offs
├── data-ai/          data and AI design, sample audit JSON
└── diagrams/         UML diagrams (PlantUML + PNG)
services/             one folder per service (api, carbon, scaler, frontend), each with its own Dockerfile
tests/                tests (run by CI, ≥ 90 % coverage)
scripts/              helper scripts (local CI, minikube zones, port forwarding, carbon gate, CI CO₂ measurement and push, carbon demo, SLO test, CO₂ estimate)
data/                 raw catalogues collected by hand (Bershka, Uniqlo) and synthetic ones, each with a format.yaml and a ground truth
charts/fairtag/       Helm chart (Kubernetes manifests, Grafana dashboards, alert rules)
.github/workflows/    CI/CD pipelines (ci, pr-title, release, cd)
docker-compose.yml    local development setup
```

---

## Team and work division

### Jessica Iozo: Carbon-aware behaviour and presentation layer
- Define the carbon policy: thresholds, and what changes at each signal level (small/large LLM, report now vs. queued, replica count)
- Build the Carbon Controller and its interfaces, including `GET /carbon/status` (intensity, active tier, mode)
- Integrate Electricity Maps with a simulated-signal fallback
- Write the CronJob script that processes queued reports when the grid is clean
- Measure energy and CO₂ (CodeCarbon in CI, our own estimate in the services, ADR-019) and produce the gCO₂e-per-audit results table (clean / dirty / cache hit / switch)
- Define the SLOs that must hold during adaptation
- Write the sustainability trade-offs section
- Build the simulation harness and live demo script
- Define the carbon metrics and carbon Grafana panels
- Build the report generator (Plotly charts and a short LLM comment per chart, no price suggestions, ADR-021; Lucía handles storage and serving)
- Build the Streamlit frontend: login via API key, catalogue selection, score view, report view, pending-report status, carbon banner, past audits
- Draft the C4 context/container diagram and the requirements traceability table
- ADRs: carbon policy, model tiering, Electricity Maps + fallback, frontend stack, report generation
- Diagrams: carbon class diagram; sequences "Carbon-driven reconfiguration" and "Process queued reports"
- Own tests

### Lucía Obregón: Infrastructure, operations and reliability
- Build the thin FastAPI orchestrator skeleton (stub routes following the OpenAPI spec) in week one
- Own the Main Orchestrator (`services/api/src/fairtag/orchestrator.py`): connects cache, carbon tier, matching, scoring and report generation (sequence diagrams 1 and 2)
- Add API-key auth, with keys as K8s Secrets
- Build report storage and serving (`GET /audits/{id}/report`, from a volume or the DB)
- Write the Kubernetes manifests (deployments, services, persistent volume for the DB, CronJob manifest)
- Write the Dockerfiles, Helm chart and a docker compose setup for local development
- Set up CI/CD with GitHub Actions (test → build → deploy), wiring in everyone's tests
- Implement the scaling/redeployment hook with RBAC (the endpoint Jessica's Carbon Controller calls)
- Measure availability and switch time during redeployment (N8): request success rate and downtime while the workload moves
- Run a load and scalability test (N2): catalogues up to 10,000 products, 1–3 replicas, latency under load (e.g. Locust or k6)
- Set up Prometheus and Grafana: system-health panels, and provisioning of everyone's panels from JSON
- Write Prometheus alert rules: high latency, growing queue, pending reports too old
- Ensure DB persistence and test that no catalogues are lost after restarts (N4)
- Apply security basics: Secrets, non-root containers, no secrets in the repo (N3)
- ADRs: Kubernetes, CI/CD, monitoring, auth
- Diagrams: deployment diagram; sequences "Deploy new version" and "Monitoring alert"
- Own tests
- Stretch goal (only if time allows): infrastructure-level carbon estimate (Kepler or Cloud Carbon Footprint) to complement Jessica's CO₂ estimates

### Irena Shaleva: Data and AI agent
- Generate synthetic catalogues from the small real dataset
- Label the ground-truth women's/men's pairs in the synthetic catalogues, for evaluating the matching
- Build catalogue ingestion: read brand catalogues in their own format (one `format.yaml` per brand, ADR-023), validate them (product, price, materials, gender) and load them into the database (F1)
- Build the named matching agent (internal steps visible) with large and small LLM via Ollama, with the model tier exposed as a parameter
- Make the matching output robust: validate the LLM's pair list against a fixed JSON format and fall back when the answer is invalid
- Build the deterministic scoring service with determinism tests (N1)
- Aggregate the scores per product type and for the whole catalogue
- Design the database and justify each store
- Implement the cache layer (existing audits are never recomputed)
- Build the AI evaluation suite (`tests/ai_eval`): F1 of the large and small model against the ground truth (S5), run by CD on a GREEN grid
- Emit AI metrics (matching confidence, duration, model used, score distribution) and define the AI Grafana panels (`ai.json`)
- Publish a sample JSON of a score and pair list early, so Jessica can build the report and frontend against it
- Replace the README scoring example with a real one from the synthetic data
- ADRs: data generation, LLM matching with deterministic scoring, storage; review ADR-005 and ADR-006 from Checkpoint 1
- Diagrams: domain-model class diagram; sequences "Request audit report" and "Retrieve cached report" (one database); re-render the PNGs
- Own tests
