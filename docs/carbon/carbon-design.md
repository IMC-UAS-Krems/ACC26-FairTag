# Carbon-aware behaviour – design

This file describes how FairTag reacts to the carbon intensity of the electricity grid. The decisions behind it are in the ADRs listed at the end.

## 1. Carbon policy

We check the carbon intensity of the grid (gCO₂/kWh) every 5 minutes. The real values come from Electricity Maps (home zone AT). For the demo and the tests we use a simulated signal that we can set by hand.

Depending on the value the system is in one of three levels:

| Level | Carbon intensity | Model | llm-large | Full report |
|---|---|---|---|---|
| GREEN | below 150 | large | running (1 replica) | created right away |
| AMBER | 150 to 300 | small | running, but not used (1 replica) | added to the queue |
| RED | above 300 | small | switched off (0 replicas) | added to the queue |

In GREEN the Report CronJob also works through the queue. Brands that were already audited are always served from the database, in every level.

Some extra rules:

- The level only changes if we get the new value 2 times in a row (10 min). Otherwise the system would switch all the time when the value is around 150 or 300.
- A simulated value (`POST /carbon/simulate`) is used right away, so the demo does not have to wait. Real readings from Electricity Maps still need 2 in a row.
- If we get no value at all (Electricity Maps down and no simulated value), we use AMBER. That way the system keeps running but uses less energy.
- A report waits max. 24 hours in the queue. After that it is created with the small model. The Report CronJob checks this, because it knows how old each report is.

Why 150 and 300? In Austria the average in 2025 was 169 gCO₂/kWh, the hourly values were between about 20 and 424, and the worst daily average was about 348 (Electricity Maps). So GREEN means "better than average" and RED means "really bad". All numbers can be changed in the config.

Decisions: [ADR-001](../adr/ADR-001-carbon-policy.md), [ADR-002](../adr/ADR-002-model-tiering-and-scaling.md)

## 2. SLOs

Saving CO₂ should not make the system unusable, so these targets have to hold in every level:

| | What | GREEN | AMBER | RED |
|---|---|---|---|---|
| S1 | API available | 99 % | 99 % | 99 % |
| S2 | Saved report returned | under 2 s | under 2 s | under 2 s |
| S3 | New score returned | under 2 min | under 2 min | under 2 min |
| S4 | Full report ready | under 5 min | max. 24 h | max. 24 h |
| S5 | Matching quality (F1) | 0.95 | 0.90 | 0.90 |
| S6 | Time until the system reacts to a new level or zone | max. 15 min | | |

S2 and S3 are measured as p95 (95 of 100 requests). S3 is a first guess, we will adjust it after we measured how fast the models really are. S1 also has to hold while llm-large is switched on, off or moved to another zone. How we test this is in [slo-test-report.md](slo-test-report.md).

## 3. Measuring CO₂

- CodeCarbon only runs in CI and measures the test runs. It cannot run inside our services, because it needs an older httpx than the API.
- For every audit and report we estimate the energy and CO₂ ourselves: energy = power of the model × time, CO₂ = energy × carbon intensity at that moment. The power per model is a setting (rough laptop estimates: small 10 W, large 30 W).
- The values go to Prometheus (`fairtag_energy_wh_total`, `fairtag_co2_grams_total`, `fairtag_co2_grams_per_run`) and every report also saves its own footprint, marked as "estimated".
- For llm-large running idle (AMBER) and for the short time when two llm-large pods run during a zone switch, we also estimate the energy: power multiplied by time.
- Measured values (CodeCarbon in CI) and estimated values are always shown separately.
- Goal: over a simulated day, FairTag should produce at least 30 % less CO₂ than a version that always uses the large model in Austria and creates every report right away.

Decision: [ADR-019](../adr/ADR-019-carbon-measurement.md)

## 4. Carbon Controller

The Carbon Controller is its own small service (`services/carbon/`) with a REST API. All the carbon rules are only in here. The other parts just ask it and get an answer.

The Carbon Controller only **decides**. It does not change Kubernetes itself. To switch llm-large on/off or to move it, it calls the **Scaler**, the only service that is allowed to change llm-large. This way only one service has rights in Kubernetes (ADR-008).

![Carbon Controller component diagram](../diagrams/component/carbon_controller_component.png)

It has four parts:

- **Signal Provider:** gets the carbon intensity per zone every 5 min (Electricity Maps, or the simulated value)
- **Policy Engine:** decides GREEN, AMBER or RED and tells the Scaler when llm-large has to be on or off
- **Zone Selector:** finds the greenest zone and asks the Scaler to move llm-large there (see section 5)
- **Metrics Exporter:** gives the values to Prometheus

What other components can ask:

| Endpoint | Who asks | Example answer |
|---|---|---|
| `GET /carbon/tier` | Main Orchestrator | `{"tier": "small"}` |
| `GET /carbon/status` | Main Orchestrator, frontend | `{"level": "AMBER", "intensity": 210, "zone": "AT", "source": "simulated", "since": "..."}` |
| `GET /carbon/queue-allowed` | Report CronJob | `{"allowed": false, "reason": "level RED"}` (true only in GREEN, the 24 h rule is checked by the Report CronJob) |
| `POST /carbon/simulate` | demo, SLO test | set a value by hand, e.g. `{"zone": "NO", "intensity": 80}`. `zone` is optional (default AT), so `{"intensity": 250}` also works |
| `GET /metrics` | Prometheus | carbon intensity, level, llm-large replicas, number of zone switches |
| `GET /health` | Kubernetes | is the service running |

What the Carbon Controller needs itself:

- Electricity Maps API (carbon intensity for the configured zones)
- electricity price per zone (simulated for the demo)
- the Scaler: `POST /scale` (llm-large on/off) and `POST /move` (other zone), see ADR-008 and ADR-016
- if the Scaler does not answer, the Carbon Controller keeps working and tries again at the next level change

Thresholds, intervals, zones etc. are set with environment variables, nothing is hard-coded.

Decision: [ADR-017](../adr/ADR-017-carbon-signal-source.md)

## 5. Switching the zone

The Carbon Controller does not only change *when* and *with which model* something runs, but also *where*. It moves llm-large to the country with the cleanest electricity at the moment. This is checked again and again, not just once at the start.

In minikube every extra node stands for one country (label `zone=AT`, `zone=NO`, `zone=PL` ...). The default setup has AT and NO, PL can be added. Every zone gets its own carbon value. We only use EU/EEA countries so the data stays under European law.

Rules:

- check every 5 min
- the main criterion is the lowest CO₂, not the price (cheap electricity can still come from coal)
- if two possible zones are less than 50 gCO₂/kWh apart, we take the cheaper one
- we only switch if the other zone is at least 50 gCO₂/kWh better than the current one, because starting the model again also costs energy
- the other zone has to be better 2 times in a row (10 min)
- after a switch, the level comes from the new zone, but only once it is confirmed there (2 readings in a row at the same level); until then the level stays as it was (ADR-001, ADR-018)
- max. one switch every 15 min

To switch, the Zone Selector calls `POST /move` on the Scaler. The Scaler changes the node selector of llm-large. Kubernetes then starts the new pod in the other zone and only stops the old one when the new one is ready, so llm-large keeps answering. If llm-large is not ready, the orchestrator uses the small model. How the infrastructure does this is in ADR-016.

Example:

| Time | AT | NO | PL | llm-large runs in | |
|---|---|---|---|---|---|
| 10:00 | 180 | 220 | 650 | AT | AT is the greenest |
| 10:05 | 190 | 90 | 640 | AT | NO is 100 better, first check |
| 10:10 | 185 | 85 | 630 | NO | second check, switch to NO |
| 10:15 | 120 | 95 | 600 | NO | AT is only 25 worse, so we stay |

Decision: [ADR-018](../adr/ADR-018-zone-switch.md)

## Decisions (ADRs)

| ADR | Decision |
|---|---|
| [ADR-001](../adr/ADR-001-carbon-policy.md) | Carbon policy with three levels |
| [ADR-002](../adr/ADR-002-model-tiering-and-scaling.md) | Model tiering and scaling of the large model |
| [ADR-017](../adr/ADR-017-carbon-signal-source.md) | Electricity Maps with a simulated signal as fallback |
| [ADR-018](../adr/ADR-018-zone-switch.md) | Zone switch: move llm-large to the greenest zone |
| [ADR-019](../adr/ADR-019-carbon-measurement.md) | Measuring energy and CO₂: CodeCarbon in CI, our own estimate in the services |
| [ADR-020](../adr/ADR-020-frontend-streamlit.md) | Frontend with Streamlit |
| [ADR-021](../adr/ADR-021-report-generation.md) | Report generation with Plotly |

Related ADRs from the infrastructure part: ADR-008 (Scaler with least privilege), ADR-012 (carbon-aware deployment), ADR-016 (infrastructure for the zone switch).

## Sources

- Electricity Maps, Grid Review 2025: Austria. https://www.electricitymaps.com/grid-in-review-2025/austria
