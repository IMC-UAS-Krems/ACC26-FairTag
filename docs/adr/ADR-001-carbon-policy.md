# ADR-001: Carbon policy with three levels

- **Status:** Accepted
- **Date:** 21.11.2026

## Context

LLMs need a lot of energy. How much CO₂ this causes depends on how clean the electricity is at that moment. FairTag should react to the carbon intensity of the grid, but it still has to meet its SLOs, so the analyst can keep working.

## Options

1. **Two levels (green and dirty) with one threshold.** Simple, but the large model would be switched on and off very often when the value is close to the threshold.
2. **Three levels (GREEN, AMBER, RED) with two thresholds.** There is a middle level where the system already saves energy, but the large model stays loaded.
3. **Only a relative rule**, for example "is it greener than one hour ago?". This reacts to changes, but it is hard to test, and "greener than before" can still be very dirty.

## Decision

We use option 2.

| Level | Carbon intensity (gCO₂/kWh) | Model used | Large model (llm-large) | Full report |
|---|---|---|---|---|
| GREEN | below 150 | large | running (1 replica) | created right away |
| AMBER | 150 to 300 | small | running, but not used (1 replica) | added to the queue |
| RED | above 300 | small | switched off (0 replicas) | added to the queue |

The level only changes if the new value is measured two times in a row, which takes 10 minutes. Values set by hand (`POST /carbon/simulate`, demo and SLO test) count as confirmed at once; real readings need 2 in a row. Every zone counts its own readings, so after llm-large moves to another zone the level is that zone's confirmed level; 
if the new zone has only one reading at its level, the level stays as it was (ADR-018). If there is no carbon value at all, the system uses AMBER. A report waits at most 24 hours in the queue; 
this is checked in the orchestrator, not in the Carbon Controller.

The thresholds are based on the Austrian grid in 2025: the average was 169 gCO₂/kWh and the worst daily average was about 348 gCO₂/kWh. All values can be changed in the config.

## Trade-offs

**Advantages**
- The large model is not switched on and off all the time, which would happen with option 1.
- The rules are easy to explain and to test, which is not the case with option 3.

**Disadvantages**
- There is more logic than with two levels.
- Because of the two readings, the system reacts up to 10 minutes later.

**Sustainability**

In AMBER and RED the small model is used, which needs less energy. In RED the large model is switched off completely, so it does not use energy while it is idle. We estimate the effect (power × time × carbon intensity, ADR-019) and compare it to a version that always uses the large model. Our goal is at least 30 % less CO₂.

## Consequences

- The level rules only live in the Carbon Controller. The orchestrator and the Report CronJob ask it once per audit or run (`GET /carbon/status`) and derive the model tier and the intensity from that one answer (#22); GREEN also means the queue may be processed with the large model.
- The 24 h rule is checked in the orchestrator (`process_pending_reports()`), not in the Carbon Controller, because only the orchestrator knows how old each report is.
- The small model may find slightly fewer correct pairs. Our target is an F1 of at least 0.90 instead of 0.95.
- The SLOs must hold in all three levels. We check this with the SLO test (`docs/carbon/slo-test-report.md`).
