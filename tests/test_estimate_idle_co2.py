"""Tests for scripts/estimate_idle_co2.py: idle and zone-switch estimate for the SLO report (ADR-019)."""

import json

import pytest

import estimate_idle_co2 as est


def test_idle_energy_is_power_times_hours_not_working():
    result = est.estimate(replica_hours=10, busy_hours=4, switches=0, power_w=30, intensity=200)
    assert result.idle_wh == pytest.approx(180.0)  # (10 - 4) h x 30 W
    assert result.idle_co2_g == pytest.approx(36.0)  # 0.18 kWh x 200 g/kWh


def test_each_zone_switch_adds_one_overlap():
    result = est.estimate(replica_hours=0, busy_hours=0, switches=3, power_w=30, intensity=100, overlap_s=120)
    assert result.switch_wh == pytest.approx(3.0)  # 3 x 120 s x 30 W
    assert result.switch_co2_g == pytest.approx(0.3)


def test_busy_time_longer_than_replica_time_gives_no_negative_idle():
    """The two metrics are scraped at different moments, so they can disagree a little."""
    assert est.estimate(replica_hours=1, busy_hours=1.2, switches=0, power_w=30, intensity=100).idle_wh == 0.0


def test_result_json_says_it_is_estimated_and_has_totals():
    result = est.estimate(replica_hours=2, busy_hours=1, switches=1, power_w=36, intensity=100, overlap_s=100)
    assert result.to_dict() == {
        "method": "estimated",
        "idle_wh": 36.0,
        "switch_wh": 1.0,
        "total_wh": 37.0,
        "idle_co2_g": 3.6,
        "switch_co2_g": 0.1,
        "total_co2_g": 3.7,
    }


@pytest.mark.parametrize(
    "bad",
    [
        {"replica_hours": -1},
        {"busy_hours": -1},
        {"switches": -1},
        {"power_w": 0},
        {"intensity": -1},
        {"overlap_s": -1},
    ],
)
def test_negative_or_zero_input_raises(bad):
    args = {"replica_hours": 1, "busy_hours": 0, "switches": 0, "power_w": 30, "intensity": 100} | bad
    with pytest.raises(ValueError, match=next(iter(bad))):
        est.estimate(**args)


def test_command_line_prints_the_estimate_as_json(capsys):
    argv = ["--replica-hours", "10", "--busy-hours", "4", "--switches", "2", "--intensity", "200"]
    assert est.main(argv) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["method"] == "estimated"
    assert out["idle_wh"] == 180.0  # default power 30 W
    assert out["switch_wh"] == 1.0  # default overlap 60 s: 2 x 60 s x 30 W
