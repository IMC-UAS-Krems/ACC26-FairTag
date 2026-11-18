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

Sources: [Electricity Maps – Grid Review 2025: Austria](https://www.electricitymaps.com/grid-in-review-2025/austria)
 
