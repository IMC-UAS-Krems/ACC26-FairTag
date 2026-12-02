"""Estimate the energy and CO2 of one audit or report run (owner: Jessica, ADR-019).

CodeCarbon cannot run inside our services (it needs an older httpx than the
API, see .github/workflows/ci.yaml), so it only measures the CI test runs.
For the services we estimate ourselves:

    energy (Wh) = power of the model tier (W) x duration (s) / 3600
    CO2 (g)     = energy (Wh) / 1000 x carbon intensity (gCO2/kWh) of that moment

The power per tier comes from Settings (LLM_SMALL_POWER_W, LLM_LARGE_POWER_W).
These are rough laptop estimates, not measured values, so every footprint says
"method": "estimated".

Conventions:
  - Only a run that finishes is counted. A failing run raises as before and
    counts nothing (it is tried again later, so this slightly under-counts).
  - No intensity (Carbon Controller unreachable): the energy is counted, the
    CO2 stays None and is never guessed.
"""

import logging
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from prometheus_client import Counter, Histogram

from fairtag.config import Settings, get_settings
from fairtag.domain import ModelTier

log = logging.getLogger("fairtag.energy")

KINDS = {"audit", "report"}  # analyse_brand() and the report CronJob
METHOD = "estimated"  # shown in every footprint: power x time x intensity, not a measurement
SECONDS_PER_HOUR = 3600
WH_PER_KWH = 1000

ENERGY_WH = Counter(
    "fairtag_energy_wh",  # exported as fairtag_energy_wh_total
    "Estimated energy of finished runs (power of the tier x time), ADR-019",
    ["kind", "tier"],
)
CO2_GRAMS = Counter(
    "fairtag_co2_grams",  # exported as fairtag_co2_grams_total
    "Estimated CO2 of finished runs (energy x carbon intensity), ADR-019",
    ["kind", "tier"],
)
# One small-model report is about 0.01-0.1 g, one large-model report up to a few grams.
CO2_PER_RUN = Histogram(
    "fairtag_co2_grams_per_run",
    "Estimated CO2 of one finished run, ADR-019",
    ["kind", "tier"],
    buckets=(0.001, 0.005, 0.01, 0.05, 0.1, 0.5, 1.0, 5.0, 10.0),
)


class EnergyError(ValueError):
    """A run cannot be measured (unknown kind or tier, negative intensity)."""


@dataclass(frozen=True)
class Footprint:
    """Estimated energy and CO2 of one finished run."""

    tier: ModelTier
    duration_s: float
    energy_wh: float
    intensity: float | None  # gCO2/kWh at the start of the run; None if unknown
    co2_g: float | None  # None if the intensity is unknown

    def to_dict(self) -> dict:
        """JSON for the saved report; rounded here only."""
        return {
            "method": METHOD,
            "tier": self.tier.value,
            "duration_s": round(self.duration_s, 1),
            "energy_wh": round(self.energy_wh, 4),
            "intensity_gco2_per_kwh": self.intensity,
            "co2_g": None if self.co2_g is None else round(self.co2_g, 4),
        }


class Measurement:
    """What measure() yields: `footprint` is set when the run has finished.

    `tier` starts as the requested tier. If another model did the work (llm-large still
    loading right after RED -> GREEN, so the small model answered), the caller sets the
    tier that really ran before the block ends, so the energy uses the right power.
    """

    footprint: Footprint | None = None

    def __init__(self, tier: ModelTier) -> None:
        self.tier = tier


def power_w(tier: ModelTier, settings: Settings) -> float:
    """Estimated power of the machine while the model of this tier works."""
    return settings.llm_large_power_w if tier == ModelTier.LARGE else settings.llm_small_power_w


@contextmanager
def measure(
    kind: str,
    tier: ModelTier | str,
    intensity: float | None,
    settings: Settings | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> Iterator[Measurement]:
    """Time the work inside the `with` block and count its estimated energy and CO2.

    with measure("report", tier, intensity, settings) as m:
        report = generator.generate(result, tier)
        m.tier = ModelTier.SMALL  # optional: only if another model than the requested one ran
    m.footprint.to_dict()
    """
    if kind not in KINDS:
        raise EnergyError(f"kind must be one of {sorted(KINDS)}, got {kind!r}")
    try:
        tier = ModelTier(tier)
    except ValueError as exc:
        raise EnergyError(f"unknown model tier {tier!r}") from exc
    if intensity is not None and intensity < 0:
        raise EnergyError(f"carbon intensity must not be negative, got {intensity!r}")
    settings = settings or get_settings()

    measurement = Measurement(tier)
    started = clock()
    yield measurement  # an exception in the block leaves here: nothing is counted
    duration_s = clock() - started
    try:
        tier = ModelTier(measurement.tier)  # the tier that really ran, if the caller corrected it
    except ValueError as exc:
        raise EnergyError(f"unknown model tier {measurement.tier!r}") from exc

    energy_wh = power_w(tier, settings) * duration_s / SECONDS_PER_HOUR
    co2_g = None if intensity is None else energy_wh / WH_PER_KWH * intensity
    measurement.footprint = Footprint(tier, duration_s, energy_wh, intensity, co2_g)

    ENERGY_WH.labels(kind, tier.value).inc(energy_wh)
    if co2_g is None:
        log.warning("no carbon intensity for this %s run; energy counted, CO2 not estimated", kind)
        return
    CO2_GRAMS.labels(kind, tier.value).inc(co2_g)
    CO2_PER_RUN.labels(kind, tier.value).observe(co2_g)
