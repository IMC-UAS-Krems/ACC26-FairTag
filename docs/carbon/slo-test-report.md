# SLO test report

Owner: Jessica Iozo
Status: planned, results will be added after the test run

## Why we test this

Saving CO₂ should not make FairTag unusable. So we check if the SLOs from the carbon design still hold when the system is in GREEN, AMBER and RED, and we measure how much CO₂ we save.

## Setup

- all services run in minikube (API with orchestrator, matching, Carbon Controller, Scaler, Report CronJob, database), with one node per zone for T6
- we set the carbon value by hand with `POST /carbon/simulate`, so we can force GREEN, AMBER or RED
- for the test the carbon controller checks every 10 s instead of 5 min, otherwise the test would take hours (the rules stay the same, only faster)
- test data: our synthetic catalogues, brand_b has a ground truth file for the F1 check
- script: `scripts/slo_test.py` (runs T1–T6b, prints the rows for the results table below and writes them as JSON with `--out`; its own unit tests with a fake cluster are in `tests/test_slo_script.py`). Example call in the script's docstring; the Carbon Controller's check interval is lowered with `--set carbon.pollIntervalS=10`
- CO₂: our own estimate (power × time × carbon intensity) for every audit and report, results in Grafana and in each saved report; CodeCarbon only for the CI test runs

Date of the test run: _tbd_
Laptop / hardware: _tbd_
Models used (large / small): _tbd_

## Tests

| ID | What we test | How | Target |
|---|---|---|---|
| T1 | S2 saved report | 50 requests for a brand with a saved report, in each level | p95 under 2 s |
| T2 | S3 new score | new analysis for 3 brands, in each level | p95 under 2 min |
| T3 | S5 matching quality | compare the pairs of brand_b with the ground truth | F1 ≥ 0.95 (GREEN), ≥ 0.90 (AMBER, RED) |
| T4 | S1 availability | count failed requests during the whole test | ≥ 99 % |
| T5 | S6 reaction to RED | the simulated value jumps from 100 to 400, measure until level is RED and llm-large is off | max. 15 min |
| T6 | S6 zone switch | NO gets 100 better than AT, measure until llm-large runs in NO | max. 15 min |
| T6b | S1 during the switch | while T5 and T6 run, send a request every 2 s and count the failed ones | ≥ 99 % successful |
| T7 | S4 full report | in AMBER/RED the report is queued, then switch to GREEN and check if it gets created | under 5 min in GREEN, max. 24 h otherwise |
| T8 | CO₂ saving | simulated day once with carbon-aware behaviour and once with the baseline (always large model, everything right away), compare the estimated gCO₂e | at least 30 % less |

T1 to T6b are done by the script. T7 and T8 we do by hand with Grafana, the saved report footprints and `scripts/estimate_idle_co2.py`.

## Results

| Test | Level | Result | Target | OK |
|---|---|---|---|---|
| T1 S2 saved report p95 | GREEN | | < 2 s | |
| T1 S2 saved report p95 | AMBER | | < 2 s | |
| T1 S2 saved report p95 | RED | | < 2 s | |
| T2 S3 new score p95 | GREEN | | < 2 min | |
| T2 S3 new score p95 | AMBER | | < 2 min | |
| T2 S3 new score p95 | RED | | < 2 min | |
| T3 S5 matching F1 | GREEN | | ≥ 0.95 | |
| T3 S5 matching F1 | AMBER | | ≥ 0.90 | |
| T3 S5 matching F1 | RED | | ≥ 0.90 | |
| T4 S1 availability | all | | ≥ 99 % | |
| T5 S6 reaction to RED | – | | ≤ 15 min | |
| T6 S6 zone switch | – | | ≤ 15 min | |
| T6b S1 during the switch | – | | ≥ 99 % | |
| T7 S4 full report | GREEN | | < 5 min | |
| T7 S4 full report | AMBER/RED | | ≤ 24 h | |

## CO₂ results (T8)

| | gCO₂e per analysis | gCO₂e per simulated day |
|---|---|---|
| Baseline (always large model) | | |
| FairTag GREEN | | |
| FairTag AMBER | | |
| FairTag RED | | |
| FairTag total (carbon-aware) | | |
| **Saving** | | |

## Limits of the measurement

- The CO₂ values are estimates, not measurements: the power per model is a rough laptop value. They do not include Kubernetes itself, the database or the network. For llm-large we estimate the idle energy with power × time (time from the `fairtag_scaler_desired_replicas{deployment="llm-large"}` metric).
- Everything runs on one laptop, so the numbers are not the same as on real servers.
- The carbon values in the test are simulated, not from the real grid.

## What we changed after the test

_tbd: e.g. "S3 was changed to 5 min because the large model is slower on a laptop CPU than expected."_
