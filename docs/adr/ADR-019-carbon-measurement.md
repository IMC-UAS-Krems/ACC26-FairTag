# ADR-019: Measuring energy and CO₂: CodeCarbon in CI, our own estimate in the services

- **Status:** Accepted
- **Date:** 25.11.2026
- **Implementation (02.12.2026):** Done: `fairtag/energy.py` (#20), wired into the report CronJob (#20) and into `analyse_brand()` (#22), shown in the carbon dashboard; the CronJob pushes its counters to the Pushgateway (#37).

## Context

ADR-001, ADR-002 and ADR-018 change the behaviour of FairTag to save CO₂. To show that this really works, we have to measure it, and the SLOs must still hold at the same time.

Our first plan was to run CodeCarbon in every service that uses an LLM. This does not work: CodeCarbon needs an older version of httpx than our API, so pip cannot install both in one environment. In CI it already has its own virtual environment for this reason (`.github/workflows/ci.yaml`). Inside the services it cannot run.

CodeCarbon also only sees the container where it runs. It does not see idle pods (for example llm-large in AMBER), Kubernetes itself, the database or the network.

## Options

1. **Only CodeCarbon.** Not possible inside the services (httpx conflict, see above).
2. **Only an estimate** (power of the hardware multiplied by time). Covers the whole system, but it is rough and does not show the difference per audit.
3. **Kepler** (estimates the energy per container in Kubernetes). Measures all pods, but it is harder to set up and does not work well on every minikube setup.
4. **CodeCarbon for the work we do, plus a simple estimate for what CodeCarbon does not see.** Our first choice, but it fails because of the httpx conflict.
5. **CodeCarbon only in CI, and our own estimate in the services.** Every run is timed and turned into energy and CO₂ with power × time × intensity. Idle and switching time are estimated from metrics.

## Decision

We use option 5 (after Ivan's feedback).

- **CodeCarbon** only measures the CI test runs, in its own virtual environment (ADR-009). These are real measurements (or CodeCarbon's own estimate if there is no power sensor).
- **Per audit and per report** we estimate ourselves (`fairtag.energy`):
  - energy (Wh) = power of the model tier (W) × time (s) / 3600
  - CO₂ (g) = energy (kWh) × carbon intensity (gCO₂/kWh) at that moment
  - The power per tier is a setting (`LLM_SMALL_POWER_W` = 10 W, `LLM_LARGE_POWER_W` = 30 W). These are rough laptop estimates, not measured values.
  - The intensity comes from the Carbon Controller (`GET /carbon/status`). If it is unknown, we count the energy but not the CO₂. We never guess it.
  - Metrics: `fairtag_energy_wh_total` and `fairtag_co2_grams_total` (labels `kind` = audit/report and `tier`), and the histogram `fairtag_co2_grams_per_run`.
  - The report CronJob pod lives too short to be scraped by Prometheus. So every report also saves its own footprint (energy, CO₂, tier, intensity, `"method": "estimated"`).
- **Idle and zone switch:** for llm-large while it runs but is not used (AMBER), and for the overlap during a zone switch, we calculate power × time (`scripts/estimate_idle_co2.py`). The time comes from the metrics `fairtag_scaler_desired_replicas{deployment="llm-large"}` and `carbon_zone_switches_total`.
- **Baseline:** we compare FairTag over a simulated day with a version that always uses llm-large in Austria and creates every report right away. Our goal is at least 30 % less CO₂. Result of the SLO run on 02.12.2026: 56 % less if only working time counts, 11 % less if a loaded model uses as much power as a working one; we did not measure the idle power (SLO test report, T8).
- Measured values (CodeCarbon, CI) and estimated values (services, idle, switch) are always shown separately. The CodeCarbon result of every CI test run is pushed to the Prometheus Pushgateway (`scripts/push_emissions.py`) and shown in the system-health dashboard, row "CI pipeline footprint (CodeCarbon, measured)" (`fairtag_ci_co2_grams`); the SLO test report lists it next to the estimated values. The report CronJob pod ends before Prometheus could scrape it, so at the end of every run it pushes its estimated energy and CO₂ counters, report failures and comment fallbacks to the same Pushgateway (job `report-worker`, `fairtag.worker.push_metrics`); the Pushgateway keeps the values of the last run. CI test run (CodeCarbon, measured): 641 tests, 27 s, 0.22 Wh, 0.024 g CO₂e (03.12.2026).

## Trade-offs

**Advantages**
- No dependency conflict: the services stay as they are.
- Every audit and every report has a CO₂ value, and it uses the real intensity of that moment and zone.
- Idle and switching energy is not forgotten.
- The formula is simple, so everyone in the team can explain and check it.

**Disadvantages**
- The CO₂ per audit is an estimate, not a measurement. The power values are guesses for one laptop. If they are wrong, all values are wrong by the same factor, so comparisons (GREEN vs RED, small vs large) still hold, but the absolute numbers do not.
- A failing run is not counted (it is tried again later), so we count slightly too little.
- The tier is the one asked for at the start of the run. Right after RED → GREEN, llm-large may still be loading, so the small model answers but the run would be counted at the large model's power (about 3× too much). `measure()` lets the caller set the tier that really ran (`m.tier`); the orchestrator sets it from `match.model_tier`, so an audit is counted with the model that really matched. On a GREEN grid the full report is written in the same run, so if the small model answered, the report is counted at the small model's power too (rare: only right after RED → GREEN). A report from the CronJob is still counted with the tier it was asked for.
- Kubernetes itself, the database and the network are still not included.
- Everything runs on one laptop, so the numbers are not the same as on real servers.

**Sustainability**

Without numbers, we could only claim that the system saves CO₂. With this approach we can show it and see which part saves the most (small model, switching off llm-large, or the zone switch). The estimate itself uses almost no energy.

## Consequences

- `fairtag.energy.measure()` wraps every report in the report CronJob (the saved report keeps its footprint, because the CronJob pod is not scraped) and every new audit in `analyse_brand()` (#22; the API pod is scraped, so the metrics are enough). A cache hit runs no LLM and is not measured.
- The carbon Grafana dashboard shows the estimate in the row "CO2 per audit and report (estimated, ADR-019)".
- The Carbon Controller provides the intensity and the metrics for the idle estimate.
- The SLO test report has a table with the CO₂ results, clearly marked as estimated, and a section with the limits of the estimate.
- An infrastructure-level estimate with Kepler (stretch goal in the infrastructure part) could later be compared with our numbers.
