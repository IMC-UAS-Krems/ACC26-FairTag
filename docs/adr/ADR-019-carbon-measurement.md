# ADR-019: Measuring energy and CO₂ with CodeCarbon plus estimation

- **Status:** Accepted
- **Date:** 25.11.2026

## Context

ADR-001, ADR-002 and ADR-018 change the behaviour of FairTag to save CO₂. To show that this really works, we have to measure it, and the SLOs must still hold at the same time.

CodeCarbon can measure the energy of a program, but only inside the container where it runs. It does not see idle pods (for example llm-large in AMBER), Kubernetes itself, the database or the network. So CodeCarbon alone would show a saving that is too optimistic.

## Options

1. **Only CodeCarbon.** Easy to add to our Python services, but it misses everything outside the containers.
2. **Only an estimate** (power of the hardware multiplied by time). Covers the whole system, but it is rough and does not show the difference per audit.
3. **Kepler** (estimates the energy per container in Kubernetes). Measures all pods, but it is harder to set up and does not work well on every minikube setup.
4. **CodeCarbon for the work we do, plus a simple estimate for what CodeCarbon does not see.** Measured values where possible, estimated values for the rest, both clearly marked.

## Decision

We use option 4.

- **CodeCarbon** runs in every service that uses an LLM. For each audit we save energy (kWh), CO₂ (gCO₂e), level, model and zone.
- **Estimate for idle time:** for llm-large while it runs but is not used (AMBER), and for the overlap during a zone switch, we calculate the energy as power multiplied by time. The time comes from the metrics `llm_large_replicas` and `carbon_zone_switches_total`.
- **CO₂ per zone:** the energy is multiplied by the carbon intensity of the zone where it was used.
- **Baseline:** we compare FairTag over a simulated day with a version that always uses llm-large in Austria and creates every report right away. Our goal is at least 30 % less CO₂.
- All values are shown in the carbon Grafana dashboard. Measured and estimated values are shown separately.

## Trade-offs

**Advantages**
- The main part (the LLM work) is measured per audit.
- Idle and switching energy is not forgotten, even if it is only estimated.
- The baseline shows clearly how much the carbon-aware behaviour saves.

**Disadvantages**
- The estimates are less exact than real measurements.
- Kubernetes itself, the database and the network are still not included.
- Everything runs on one laptop, so the numbers are not the same as on real servers.

**Sustainability**

Without measuring, we could only claim that the system saves CO₂. With this approach we can show it and see which part saves the most (small model, switching off llm-large, or the zone switch). CodeCarbon itself uses very little energy.

## Consequences

- Every service that uses an LLM starts a CodeCarbon tracker for each audit.
- The Carbon Controller provides the metrics for the estimate.
- The SLO test report has a table with the CO₂ results and a section with the limits of the measurement.
- An infrastructure-level estimate with Kepler (stretch goal in the infrastructure part) could later be compared with our numbers.
