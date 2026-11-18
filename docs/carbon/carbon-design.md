# Carbon-aware behaviour – design
 
Owner: Jessica Iozo
 
## 1. Carbon policy
 
**Signal:** carbon intensity **I** of the electricity grid in gCO₂/kWh, polled every **5 minutes** from Electricity Maps (zone AT). For demos, a **simulator** produces values between 50 and 450 gCO₂/kWh.
 
| Level | Condition | Model for requests | LLM-large in Kubernetes | Full reports |
|---|---|---|---|---|
| GREEN | I < 150 | large | 1 replica | generated immediately; scheduler processes the queue |
| AMBER | 150 ≤ I ≤ 300 | small | 1 replica (stays loaded) | queued |
| RED | I > 300 | small | 0 replicas (switched off) | queued |
 
**Rules**
 
- **Hysteresis:** the level only changes after **2 consecutive readings** (= 10 minutes) in the new range, to avoid constant switching ("flapping").
- **Fail-open:** if neither Electricity Maps nor the simulator provides a value, the level is **AMBER** (system stays available and works economically).
- **Maximum waiting time:** a queued report waits at most **24 hours**; after that it is generated with the small model.

**Basis for the values:** Austrian grid 2025 (Electricity Maps): average 169 gCO₂/kWh, hourly range ~20–424 gCO₂/kWh, highest daily average ~348 gCO₂/kWh. GREEN (< 150) is below the average; RED (> 300) is in the upper range of the year. The simulator range (50–450) matches the real Austrian range. All values are configurable.
 
## 2. Service level objectives (SLOs)
 
These SLOs must hold in every level, so that saving CO₂ never makes the system unusable.
 
| # | SLO | GREEN | AMBER | RED |
|---|---|---|---|---|
| S1 | API availability | ≥ 99 % | ≥ 99 % | ≥ 99 % |
| S2 | Saved report returned | p95 < 2 s | p95 < 2 s | p95 < 2 s |
| S3 | New score returned | p95 < 2 min | p95 < 2 min | p95 < 2 min |
| S4 | Full report available | < 5 min | ≤ 24 h | ≤ 24 h |
| S5 | Matching quality (F1 vs. ground truth) | ≥ 0.95 (large model) | ≥ 0.90 (small model) | ≥ 0.90 (small model) |
| S6 | Reconfiguration after a level change | ≤ 15 min (10 min hysteresis + 5 min scaling) | | |
 
p95 = 95 out of 100 requests meet the target. S3 is a starting value and will be adjusted after the first measurements.
 
## 3. Carbon metrics
 
- **CodeCarbon** measures the energy (kWh) and emissions (gCO₂e) of every analysis.
- Each measurement is stored with the level (GREEN/AMBER/RED) and the model tier, and shown in Grafana.
- **Carbon SLO:** over a simulated day, FairTag causes **at least 30 % less CO₂** than a baseline that always uses the large model and generates every full report immediately.
 
## 4. Carbon Controller and interfaces
 
The Carbon Controller runs as its **own service** (own container in Kubernetes) with a **REST interface**. All carbon rules (thresholds, hysteresis, fail-open, maximum waiting time) live only here; other components only ask and receive a ready decision.
 
![Carbon Controller component diagram](../diagrams/component/carbon_controller_component.png)
 
**Internal parts**
 
| Part | Responsibility |
|---|---|
| Signal Provider | Polls the carbon intensity every 5 min from Electricity Maps; falls back to the simulator |
| Policy Engine | Applies thresholds and hysteresis and decides the level (GREEN / AMBER / RED) |
| Scaler | Scales the `llm-large` deployment in Kubernetes (0 or 1 replica) when the level changes |
| Metrics Exporter | Exposes the values for Prometheus |
 
**Provided interfaces**
 
| Interface | Used by | Response (example) |
|---|---|---|
| `GET /carbon/tier` | Orchestrator | `{"tier": "small"}` |
| `GET /carbon/status` | Orchestrator, Web UI | `{"level": "AMBER", "intensity": 210, "source": "simulated", "since": "2026-11-18T13:05:00"}` |
| `GET /carbon/queue-allowed` | Cron Job (scheduler) | `{"allowed": false, "reason": "level RED"}` – `true` if GREEN or a report has waited 24 h |
| `GET /metrics` | Prometheus | `carbon_intensity_gco2_per_kwh`, `carbon_level` (0 = GREEN, 1 = AMBER, 2 = RED), `llm_large_replicas` |
 
**Required interfaces**
 
| Interface | Purpose |
|---|---|
| Electricity Maps API (`/carbon-intensity/latest`, zone AT) | Real carbon signal |
| Carbon Simulator | Fallback and demo signal (50–450 gCO₂/kWh) |
| Kubernetes API | Scale `llm-large`; requires permission (RBAC) to scale this deployment |
 
**Configuration** (environment variables, no hard-coded values): thresholds (150 / 300), polling interval (5 min), hysteresis readings (2), maximum waiting time (24 h), signal source (Electricity Maps or simulator), zone (AT).

## Sources
- [Electricity Maps – Grid Review 2025: Austria](https://www.electricitymaps.com/grid-in-review-2025/austria)
 
