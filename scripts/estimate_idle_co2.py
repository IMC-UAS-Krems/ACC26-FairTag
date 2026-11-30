"""Estimate the energy and CO2 that the per-run footprint does not see (owner: Jessica, ADR-019).

fairtag.energy only counts the time an audit or report really works. Two more
costs come from the carbon-aware behaviour itself:

    idle   (Wh) = large power (W) x (llm-large replica hours - hours it really worked)
    switch (Wh) = zone switches x overlap (s) / 3600 x large power (W)
    CO2    (g)  = energy (Wh) / 1000 x average carbon intensity (gCO2/kWh)

During a zone switch the new llm-large pod starts before the old one stops
(ADR-018), so both run for about `overlap_s` seconds.

The inputs come from Prometheus, for example over one simulated day:

    replica hours  avg_over_time(fairtag_scaler_desired_replicas{deployment="llm-large"}[24h]) * 24
    busy hours     sum(increase(fairtag_energy_wh_total{tier="large"}[24h])) / LLM_LARGE_POWER_W
    switches       increase(carbon_zone_switches_total[24h])
    intensity      avg_over_time(carbon_intensity_gco2_per_kwh[24h])

Busy hours from Prometheus only include audits (the API pod): the report CronJob
lives too short to be scraped, so add the report durations from the saved
footprints for the SLO report.

  python scripts/estimate_idle_co2.py --replica-hours 10 --busy-hours 4 --switches 2 --intensity 200

Only the standard library, so it runs in every venv.
"""

import argparse
import json
import sys
from dataclasses import dataclass

DEFAULT_POWER_W = 30.0  # same laptop estimate as LLM_LARGE_POWER_W in fairtag.config
DEFAULT_OVERLAP_S = 60.0  # about how long the new llm-large pod needs to load the model
SECONDS_PER_HOUR = 3600
WH_PER_KWH = 1000


@dataclass(frozen=True)
class IdleEstimate:
    idle_wh: float
    switch_wh: float
    idle_co2_g: float
    switch_co2_g: float

    def to_dict(self) -> dict:
        """JSON for the SLO report; rounded here only."""
        return {
            "method": "estimated",
            "idle_wh": round(self.idle_wh, 3),
            "switch_wh": round(self.switch_wh, 3),
            "total_wh": round(self.idle_wh + self.switch_wh, 3),
            "idle_co2_g": round(self.idle_co2_g, 3),
            "switch_co2_g": round(self.switch_co2_g, 3),
            "total_co2_g": round(self.idle_co2_g + self.switch_co2_g, 3),
        }


def estimate(
    replica_hours: float,
    busy_hours: float,
    switches: float,
    power_w: float,
    intensity: float,
    overlap_s: float = DEFAULT_OVERLAP_S,
) -> IdleEstimate:
    """Idle and switch energy of llm-large (power x time) and their CO2 (energy x intensity)."""
    for name, value in {
        "replica_hours": replica_hours,
        "busy_hours": busy_hours,
        "switches": switches,
        "intensity": intensity,
        "overlap_s": overlap_s,
    }.items():
        if value < 0:
            raise ValueError(f"{name} must not be negative, got {value!r}")
    if power_w <= 0:
        raise ValueError(f"power_w must be positive, got {power_w!r}")

    # The metrics are scraped at different moments, so busy can be a little larger than replica time.
    idle_wh = max(replica_hours - busy_hours, 0.0) * power_w
    switch_wh = switches * overlap_s / SECONDS_PER_HOUR * power_w
    return IdleEstimate(
        idle_wh=idle_wh,
        switch_wh=switch_wh,
        idle_co2_g=idle_wh / WH_PER_KWH * intensity,
        switch_co2_g=switch_wh / WH_PER_KWH * intensity,
    )


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Idle and zone-switch energy/CO2 of llm-large (estimated)")
    p.add_argument("--replica-hours", type=float, required=True, help="llm-large replica hours")
    p.add_argument("--busy-hours", type=float, required=True, help="hours llm-large really worked")
    p.add_argument("--switches", type=float, required=True, help="zone switches in the same time")
    p.add_argument("--intensity", type=float, required=True, help="average gCO2/kWh in the same time")
    p.add_argument("--power-w", type=float, default=DEFAULT_POWER_W)
    p.add_argument("--overlap-s", type=float, default=DEFAULT_OVERLAP_S)
    args = p.parse_args(argv)
    result = estimate(args.replica_hours, args.busy_hours, args.switches, args.power_w, args.intensity, args.overlap_s)
    print(json.dumps(result.to_dict(), indent=2))
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
