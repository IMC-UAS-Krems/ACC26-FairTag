# ADR-017: Electricity Maps as carbon signal with a simulated signal as fallback

- **Status:** Accepted
- **Date:** 25.11.2026

## Context

All carbon-aware decisions in FairTag (ADR-001, ADR-002, ADR-018) need the current carbon intensity of the grid. This value has to come from somewhere. A real API can be down or limited, and in the demo we need to show GREEN, AMBER and RED within a few minutes, which the real grid does not do.

## Options

1. **Only Electricity Maps.** Real data, but if the API is down the system has no signal, and in the demo we cannot control which level we get.
2. **Only a simulated signal.** Easy to control, but the values are not real, so the system never reacts to the actual grid.
3. **Electricity Maps, with a simulated signal as fallback and for demos.** Real data when it is available, controlled values for tests and the demo.
4. **Another data source** (for example ENTSO-E). Free and official, but it gives the electricity mix, not a ready carbon intensity, so we would have to calculate the CO₂ value ourselves.

## Decision

We use option 3.

- The Signal Provider in the Carbon Controller asks Electricity Maps every 5 minutes for the carbon intensity of each configured zone (`/carbon-intensity/latest`).
- If Electricity Maps does not answer, or a zone is not included in our free access, the simulated value for that zone is used.
- For the demo and the SLO test we can set values by hand: `POST /carbon/simulate {"zone": "NO", "intensity": 80}`. The simulated signal is part of the Carbon Controller, so there is no extra service.
- `/carbon/status` always shows where the value comes from (`"source": "electricitymaps"` or `"simulated"`).
- If there is no value at all, the system uses AMBER (ADR-001).

## Trade-offs

**Advantages**
- The system keeps working even if Electricity Maps is down.
- In the demo and in the SLO test we can show every level and the zone switch on purpose.
- Electricity Maps already gives the carbon intensity in gCO₂/kWh, so we do not have to calculate it.

**Disadvantages**
- Simulated values are not real, so a simulated run only shows how the system behaves, not how much CO₂ it would save in reality.
- The free access of Electricity Maps may not include all zones, so some zones may always be simulated.

**Sustainability**

Asking the API every 5 minutes costs almost no energy compared to an LLM audit. Without a reliable signal the system could not save CO₂ at all, so the fallback makes the carbon-aware behaviour dependable. Marking simulated values clearly keeps our CO₂ results honest.

## Consequences

- The Electricity Maps API key is stored as a Kubernetes Secret, not in the code.
- `POST /carbon/simulate` is only for demos and tests. In the report and the demo we always say if values were real or simulated.
- The SLO test uses the simulated signal, so the test results can be repeated.
