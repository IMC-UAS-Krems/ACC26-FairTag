"""Tests for fairtag.energy: our own estimate of energy and CO2 per run (ADR-019)."""

import logging

import pytest
from prometheus_client import REGISTRY

from fairtag.config import Settings, get_settings
from fairtag.domain import ModelTier
from fairtag.energy import EnergyError, Footprint, measure

SETTINGS = Settings(llm_small_power_w=10.0, llm_large_power_w=30.0)


class FakeClock:
    """Returns the given times one after the other (start, end)."""

    def __init__(self, *times: float):
        self.times = list(times)

    def __call__(self) -> float:
        return self.times.pop(0)


def sample(name: str, kind: str = "report", tier: str = "large") -> float:
    return REGISTRY.get_sample_value(name, {"kind": kind, "tier": tier}) or 0.0


def run(kind="report", tier=ModelTier.LARGE, intensity=200.0, seconds=360.0) -> Footprint:
    with measure(kind, tier, intensity, SETTINGS, clock=FakeClock(0.0, seconds)) as m:
        pass
    return m.footprint


# ------------------------------------------------------------------ formula
def test_energy_is_power_times_time():
    assert run(tier=ModelTier.LARGE, seconds=360).energy_wh == pytest.approx(3.0)  # 30 W x 0.1 h


def test_small_model_uses_the_small_power():
    assert run(tier=ModelTier.SMALL, seconds=360).energy_wh == pytest.approx(1.0)  # 10 W x 0.1 h


def test_co2_is_energy_times_intensity():
    assert run(intensity=200.0, seconds=360).co2_g == pytest.approx(0.6)  # 3 Wh = 0.003 kWh x 200 g/kWh


def test_footprint_keeps_duration_tier_and_intensity():
    footprint = run(tier="small", intensity=150.0, seconds=12.0)
    assert (footprint.duration_s, footprint.tier, footprint.intensity) == (12.0, ModelTier.SMALL, 150.0)


def test_power_comes_from_settings(monkeypatch):
    monkeypatch.setenv("LLM_LARGE_POWER_W", "60")
    assert get_settings().llm_large_power_w == 60.0


# ------------------------------------------------------------------ report JSON
def test_footprint_json_says_it_is_estimated():
    assert run(intensity=200.0, seconds=360).to_dict() == {
        "method": "estimated",
        "tier": "large",
        "duration_s": 360.0,
        "energy_wh": 3.0,
        "intensity_gco2_per_kwh": 200.0,
        "co2_g": 0.6,
    }


def test_footprint_json_rounds_only_the_output():
    footprint = run(seconds=1.0)  # 30 W x 1 s = 0.008333 Wh
    assert footprint.energy_wh == pytest.approx(30 / 3600)
    assert footprint.to_dict()["energy_wh"] == 0.0083


# ------------------------------------------------------------------ metrics
def test_finished_run_is_counted_with_kind_and_tier():
    energy, co2 = sample("fairtag_energy_wh_total"), sample("fairtag_co2_grams_total")
    runs = sample("fairtag_co2_grams_per_run_count")
    run(intensity=200.0, seconds=360)
    assert sample("fairtag_energy_wh_total") - energy == pytest.approx(3.0)
    assert sample("fairtag_co2_grams_total") - co2 == pytest.approx(0.6)
    assert sample("fairtag_co2_grams_per_run_count") - runs == 1


def test_caller_can_correct_the_tier_that_really_ran():
    """Review 01.12., Jessica 4: right after RED -> GREEN llm-large is still loading and the small model
    answers. Counting the run at 30 W would be about 3x too much."""
    small = sample("fairtag_energy_wh_total", "audit", "small")
    large = sample("fairtag_energy_wh_total", "audit", "large")
    with measure("audit", ModelTier.LARGE, 200.0, SETTINGS, clock=FakeClock(0.0, 360.0)) as m:
        m.tier = ModelTier.SMALL
    assert (m.footprint.tier, m.footprint.energy_wh) == (ModelTier.SMALL, pytest.approx(1.0))
    assert sample("fairtag_energy_wh_total", "audit", "small") - small == pytest.approx(1.0)
    assert sample("fairtag_energy_wh_total", "audit", "large") == large


def test_a_wrong_corrected_tier_raises():
    with pytest.raises(EnergyError, match="unknown model tier"):
        with measure("audit", ModelTier.LARGE, 200.0, SETTINGS, clock=FakeClock(0.0, 1.0)) as m:
            m.tier = "huge"


def test_audit_and_report_are_counted_apart():
    audits, reports = sample("fairtag_energy_wh_total", "audit", "small"), sample("fairtag_energy_wh_total")
    run(kind="audit", tier=ModelTier.SMALL, seconds=360)
    assert sample("fairtag_energy_wh_total", "audit", "small") - audits == pytest.approx(1.0)
    assert sample("fairtag_energy_wh_total") == reports


def test_failing_run_counts_nothing_and_still_raises():
    energy = sample("fairtag_energy_wh_total")
    with pytest.raises(RuntimeError, match="LLM timeout"):
        with measure("report", ModelTier.LARGE, 200.0, SETTINGS, clock=FakeClock(0.0, 360.0)) as m:
            raise RuntimeError("LLM timeout")
    assert m.footprint is None
    assert sample("fairtag_energy_wh_total") == energy


# ------------------------------------------------------------------ missing or bad input
def test_without_intensity_energy_is_counted_but_co2_is_not_guessed(caplog):
    co2, runs = sample("fairtag_co2_grams_total"), sample("fairtag_co2_grams_per_run_count")
    with caplog.at_level(logging.WARNING, logger="fairtag.energy"):
        footprint = run(intensity=None, seconds=360)
    assert footprint.energy_wh == pytest.approx(3.0)
    assert footprint.co2_g is None and footprint.to_dict()["co2_g"] is None
    assert sample("fairtag_co2_grams_total") == co2
    assert sample("fairtag_co2_grams_per_run_count") == runs
    assert "no carbon intensity" in caplog.text


@pytest.mark.parametrize(
    ("kind", "tier", "intensity", "message"),
    [
        ("lunch", ModelTier.LARGE, 200.0, "kind"),
        ("report", "medium", 200.0, "tier"),
        ("report", ModelTier.LARGE, -1.0, "intensity"),
    ],
)
def test_bad_input_raises_before_the_work_starts(kind, tier, intensity, message):
    with pytest.raises(EnergyError, match=message):
        with measure(kind, tier, intensity, SETTINGS, clock=FakeClock(0.0, 1.0)):
            pytest.fail("the work must not start")
