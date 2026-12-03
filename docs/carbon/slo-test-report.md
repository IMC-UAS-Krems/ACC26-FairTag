# SLO test report

Owner: Jessica Iozo
Status: run on 02.12.2026

## Why we test this

Saving CO₂ should not make FairTag unusable. So we check if the SLOs from the carbon design still hold when the system is in GREEN, AMBER and RED, and we measure how much CO₂ we save.

## Setup

- all services run in minikube (API with orchestrator, matching, Carbon Controller, Scaler, Report CronJob, database), with one node per zone for T6
- we set the carbon value by hand with `POST /carbon/simulate`, so we can force GREEN, AMBER or RED
- for the test the carbon controller checks every 10 s instead of 5 min, otherwise the test would take hours (the rules stay the same, only faster)
- test data: the synthetic catalogues `pinkprice` (GREEN), `fairline` (AMBER) and `modehaus` (RED, German names), each with a ground truth file for the F1 check, and the real Bershka catalogue for T1
- script: `scripts/slo_test.py` (runs T1–T6b, prints the rows for the results table below and writes them as JSON with `--out`; its own unit tests with a fake cluster are in `tests/test_slo_script.py`). Example call in the script's docstring; the Carbon Controller's check interval is lowered with `--set carbon.pollIntervalS=10`
- CO₂: our own estimate (power × time × carbon intensity) for every audit and report, results in Grafana and in each saved report; CodeCarbon only for the CI test runs

Date of the test run: 02.12.2026 (Jessica)
Laptop / hardware: MacBook Air (Apple Silicon, CPU only, no GPU), Docker Desktop
Models used (large / small): `llama3.2:3b` / `qwen2.5:0.5b` (Ollama)

**Deviation from the setup above:** Lucía's minikube cluster could not run on the day, so the run used `docker compose` on one laptop. The Scaler runs in `dry-run` there: it records the replicas and the zone instead of changing pods. T5 and T6 therefore show the controller's decisions and timing, not a real pod start; the real start of llm-large from its cache took about 10 s in the manual minikube run of 23.11.2026. Raw output: `scripts/slo_test.py --out` (JSON), not committed. The zone move itself was also run on a real 3-node minikube on 02.12.2026 (Lucía: core node, `minikube-m02` = AT, `minikube-m03` = NO): RED → llm-large off, GREEN → on, then AT → NO with a rolling update, availability 100 % (ADR-016).

**Note on T5:** `POST /carbon/simulate` sets the level at once and marks it confirmed, so the two-readings rule of ADR-001 does not run. T5 therefore measures the path from the level change to the Scaler, not the full reaction time. With real readings the rule adds two checks, i.e. up to 10 minutes with the 5-minute interval, which is still within S6 (≤ 15 min).

## Tests

| ID | What we test | How | Target |
|---|---|---|---|
| T1 | S2 saved report | 50 requests for a brand with a saved report, in each level | p95 under 2 s |
| T2 | S3 new score | new analysis for 3 brands, in each level | p95 under 2 min |
| T3 | S5 matching quality | compare the pairs of `pinkprice` (GREEN), `fairline` (AMBER) and `modehaus` (RED) with their ground truth | F1 ≥ 0.95 (GREEN), ≥ 0.90 (AMBER, RED) |
| T4 | S1 availability | count failed requests during the whole test | ≥ 99 % |
| T5 | S6 reaction to RED | the simulated value jumps from 100 to 400, measure until level is RED and llm-large is off | max. 15 min |
| T6 | S6 zone switch | one zone gets clearly cleaner than the zone of llm-large, measure until llm-large has moved (in the run: NO → AT) | max. 15 min |
| T6b | S1 during the switch | while T5 and T6 run, send a request every 2 s and count the failed ones | ≥ 99 % successful |
| T7 | S4 full report | in AMBER/RED the report is queued, then switch to GREEN and check if it gets created | under 5 min in GREEN, max. 24 h otherwise |
| T8 | CO₂ saving | simulated day once with carbon-aware behaviour and once with the baseline (always large model, everything right away), compare the estimated gCO₂e | at least 30 % less |

T1 to T6b are done by the script. T7 and T8 we do by hand with Grafana, the saved report footprints and `scripts/estimate_idle_co2.py`.

## Results

| Test | Level | Result | Target | OK |
|---|---|---|---|---|
| T1 S2 saved report p95 | GREEN | 0.02 s | < 2 s | yes |
| T1 S2 saved report p95 | AMBER | 0.01 s | < 2 s | yes |
| T1 S2 saved report p95 | RED | 0.02 s | < 2 s | yes |
| T2 S3 new score p95 | GREEN | 446 s | < 2 min | **no** |
| T2 S3 new score p95 | AMBER | 62 s | < 2 min | yes |
| T2 S3 new score p95 | RED | 144 s | < 2 min | **no** |
| T3 S5 matching F1 | GREEN | 1.00 | ≥ 0.95 | yes (but answered by llm-small, see below) |
| T3 S5 matching F1 | AMBER | 0.97 | ≥ 0.90 | yes |
| T3 S5 matching F1 | RED | 0.32 | ≥ 0.90 | **no** |
| T4 S1 availability | all | 100.0 % of 266 requests | ≥ 99 % | yes |
| T5 S6 reaction to RED | – | 0.0 min (simulated value, scaler dry-run; see note) | ≤ 15 min | yes |
| T6 S6 zone switch | – | 3.8 min (NO → AT, scaler dry-run) | ≤ 15 min | yes |
| T6b S1 during the switch | – | 100.0 % of 111 requests | ≥ 99 % | yes |
| T7 S4 full report | GREEN | not run (the report CronJob is not part of the compose run) | < 5 min | – |
| T7 S4 full report | AMBER/RED | not run; the 24 h rule is covered by `test_report_queue.py` | ≤ 24 h | – |

10 of 13 measured targets are met. What the three misses show:

- **llm-large never answered.** On a laptop CPU, llama3.2:3b needs longer than the 120 s per LLM call, so the matching agent fell back to llm-small (`fairtag_matching_fallbacks_total{kind="large_to_small"} 1`, also the GREEN report comments). The fallback did its job: the GREEN audit still finished, and its energy was counted with the small model that really answered (#32). But on this hardware GREEN and AMBER run the same model, and S3 fails in GREEN because of the 120 s wait before the fallback.
- **S3 in RED (144 s)** is just above the target; `modehaus` needed many rule-based fallbacks (`fairtag_matching_fallbacks_total{kind="rule_based"} 18` over the whole run).
- **F1 0.32 in RED:** `modehaus` has German product names. The small model gives few valid answers for them, and the rule-based fallback finds only about a third of the pairs (the same as without an LLM, ADR-023). The score is still computed, but from fewer pairs. This is the real trade-off of the RED level: less energy, less matching quality on hard catalogues.

## CO₂ results (T8)

| | gCO₂e per analysis | gCO₂e per simulated day, only working time (b) | gCO₂e per simulated day, idle counted like work (a) |
|---|---|---|---|
| Baseline (always llm-large in AT, every report at once) | 0.34 | 8.1 | 162 |
| FairTag GREEN (8 h) | 0.15 | 1.2 | |
| FairTag AMBER (10 h) | 0.13 | 1.3 | |
| FairTag RED (6 h) | 0.17 | 1.0 | |
| FairTag total (carbon-aware) | 0.15 | 3.5 | 144 |
| **Saving** | **56 %** | **56 %** | **11 %** |

How we calculated it (estimate, ADR-019: energy = power × time, CO₂ = energy × intensity):

- **Measured in the run:** an analysis (audit + report) took 179 s on average (4 audits, 717 s in `fairtag_energy_wh_total`); the four audits together: 1.99 Wh and 0.33 g CO₂.
- **Assumed day:** 8 h GREEN at 100 g/kWh, 10 h AMBER at 220 g/kWh, 6 h RED at 400 g/kWh (average 225 g/kWh), one analysis per hour, split half audit and half report. Power from ADR-019: llm-large 30 W, llm-small 10 W. One zone (AT) for both, so the zone switch is not counted in the saving.
- **Baseline:** every analysis with llm-large at once. **FairTag:** GREEN audit and report with llm-large; AMBER/RED audit with llm-small, report later in a GREEN hour with llm-large.
- **(b) only working time counts:** Ollama unloads a model after 5 minutes without requests, so a waiting model uses little power. Saving 56 %.
- **(a) a loaded model uses as much power as a working one** (upper bound, `scripts/estimate_idle_co2.py`): baseline llm-large 24 h on; FairTag llm-large on 18 h (off in RED) plus llm-small 24 h. Saving 11 %.

- **Measured, not estimated:** CI test run (CodeCarbon, measured): 641 tests, 27 s, 0.22 Wh, 0.024 g CO₂e (03.12.2026), from CodeCarbon in CI (ADR-019), shown in the system-health dashboard.

**Result:** between 11 % and 56 % less CO₂, depending on the idle power, which we did not measure. The ≥ 30 % target holds if a waiting model uses clearly less power than a working one, which is what Ollama is built for; we could not prove it without a power meter.

## Limits of the measurement

- The CO₂ values are estimates, not measurements: the power per model is a rough laptop value. They do not include Kubernetes itself, the database or the network. For llm-large we estimate the idle energy with power × time (time from the `fairtag_scaler_desired_replicas{deployment="llm-large"}` metric).
- Everything runs on one laptop, so the numbers are not the same as on real servers.
- The carbon values in the test are simulated, not from the real grid.

## What we changed after the test

- Nothing in the code before the deadline (04.12.2026); the results are documented as they are.
- What we learned for a next version:
  - Run llm-large on a GPU, or raise the LLM timeout only on GREEN. On a laptop CPU the "large in GREEN" path falls back to small every time.
  - Use a multilingual small model, or queue German catalogues in RED instead of matching them with llm-small at once.
  - Measure the idle power of a loaded model, so the CO₂ saving is one number instead of a range.
