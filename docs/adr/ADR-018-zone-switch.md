# ADR-018: Zone switch – move the large model to the greenest zone

- **Status:** Proposed
- **Date:** XX.XX.2026

## Context

With ADR-001 and ADR-002 the system changes *when* and *with which model* it works. But the carbon intensity is very different between countries: in 2025 Austria had an average of about 169 gCO₂/kWh and Poland about 677 gCO₂/kWh. So it also matters *where* the large model runs.

Choosing a green region once at the start is not enough, because the values change during the day. The system should move llm-large again and again to the zone with the cleanest electricity, and the SLOs must still hold while it moves.

This ADR covers the decision rules in the Carbon Controller. How the infrastructure makes the move possible (one node per zone, model cache per zone, rolling update) is in ADR-016.

## Options

1. **No zone switch.** llm-large always runs in Austria. Simple, but we miss the biggest possible saving.
2. **Choose the greenest zone once at deployment.** Easy, but not dynamic: if the values change later, the model stays in a zone that may now be dirty.
3. **Run a copy of llm-large in every zone and send requests to the greenest one.** Fast, but several large models run at the same time and use energy while idle.
4. **Move one llm-large to the greenest zone, checked again and again with clear rules.** Only one large model runs, and it follows the clean electricity.

## Decision

We use option 4.

The Zone Selector in the Carbon Controller checks all zones every 5 minutes. Only EU/EEA zones are allowed, so the data stays under European law.

| Rule | Value | Why |
|---|---|---|
| Main criterion | lowest carbon intensity | sustainability comes first; cheap electricity can still come from coal |
| Tie-breaker | if two possible zones are less than 50 gCO₂/kWh apart, the cheaper one is chosen | combines sustainability and cost |
| Minimum advantage | the new zone must be at least 50 gCO₂/kWh better than the current one | starting the model again also costs energy |
| Confirmation | the new zone must be better in 2 checks in a row (10 minutes) | no switch because of short spikes |
| Cooldown | at most one switch every 15 minutes | no jumping back and forth |

When a switch is needed, the Zone Selector calls the Scaler: `POST /move {"deployment": "llm-large", "zone": "NO"}`. The Carbon Controller itself has no rights in Kubernetes (ADR-008). If the Scaler refuses the move because the previous one is still running, the Zone Selector tries again at the next check, and the level stays on the old zone.

In every check the zone is decided first, then the level is decided once, for the zone llm-large is in now. After a move the level is the new zone's confirmed level (2 readings in a row at that level, ADR-001), so a single reading never changes the level. If the new zone has the same level as the old one, the Scaler gets no `/scale` call.

During the switch the old pod keeps answering until the new one is ready (ADR-016). If llm-large is not ready, the orchestrator uses llm-small, which always runs. So the analyst can keep working during the switch.

## Trade-offs

**Advantages**
- llm-large always runs where the electricity is cleanest, also when the values change during the day.
- Only one llm-large runs, so no energy is wasted on idle copies (option 3).
- The rules prevent switching too often.

**Disadvantages**
- For a short time two llm-large pods run at the same time, which uses extra energy and memory.
- The decision depends on the signal per zone; if a zone is only simulated, the switch is only a demo of the behaviour.
- In minikube the zones are only simulated. In a real cloud, latency and data transfer between countries would also matter.

**Sustainability**

The difference between zones is often several hundred gCO₂/kWh, so moving the model can save more CO₂ than switching to the small model. The 50 gCO₂/kWh minimum advantage makes sure the energy for moving the model is worth it. We count the switches (`carbon_zone_switches_total`) and estimate the energy of the short overlap (ADR-019).

## Consequences

- The zone list is read from the shared config, not hard-coded.
- The SLO test checks how long a switch takes (S6, max. 15 minutes) and if requests still work during the switch (S1).
- The frontend shows the current zone and when the model moved.
