"""Report queue (UC2): 24 h rule, per-report error handling, time budget and queue metrics.

The fakes (Reports DB, report generator) are in conftest.py.
"""

import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from conftest import NOW, FakeGenerator, FakeStore, audit, hours_ago
from prometheus_client import REGISTRY

from fairtag.config import Settings, get_settings
from fairtag.domain import AuditRecord, AuditStatus, ModelTier
from fairtag.orchestrator import Orchestrator
from fairtag.reports import update_queue_metrics

LARGE, SMALL = ModelTier.LARGE, ModelTier.SMALL


class FakeClock:
    """Seconds like time.monotonic(); every call moves `step` seconds forward."""

    def __init__(self, step: float = 0.0):
        self.t = -step
        self.step = step

    def __call__(self) -> float:
        self.t += self.step
        return self.t


def make(store, generator, settings: Settings | None = None) -> Orchestrator:
    return Orchestrator(
        settings=settings or Settings(),
        reports=store,
        catalogues=None,
        carbon=None,
        matcher=None,
        scorer=None,
        report_generator=generator,
    )


def gauge(name: str) -> float:
    return REGISTRY.get_sample_value(name)


def failures() -> float:
    return REGISTRY.get_sample_value("fairtag_report_failures_total")


def three_reports() -> list[AuditRecord]:
    return [audit("new", hours_ago(1)), audit("oldest", hours_ago(30)), audit("middle", hours_ago(5))]


# ------------------------------------------------ GREEN: the whole queue, oldest first
def test_green_processes_all_oldest_first_with_controller_tier():
    store, gen = FakeStore(three_reports()), FakeGenerator()
    make(store, gen).process_pending_reports(queue_allowed=True, tier=LARGE, now=NOW)
    assert gen.calls == [("oldest", LARGE), ("middle", LARGE), ("new", LARGE)]


def test_green_uses_small_model_when_controller_says_small():
    store, gen = FakeStore(three_reports()), FakeGenerator()
    make(store, gen).process_pending_reports(queue_allowed=True, tier=SMALL, now=NOW)
    assert {tier for _, tier in gen.calls} == {SMALL}


# ------------------------------------------------ AMBER and RED: only reports that waited 24 h, with the small model
def test_not_green_only_reports_older_than_24h_with_small_model():
    store, gen = FakeStore(three_reports()), FakeGenerator()
    done = make(store, gen).process_pending_reports(queue_allowed=False, tier=LARGE, now=NOW)
    assert gen.calls == [("oldest", SMALL)]  # even if the tier says "large"
    assert done == 1
    assert store.pending == {"new", "middle"}  # still PENDING


def test_exactly_24h_counts_as_waited_long_enough():
    store, gen = FakeStore([audit("a", hours_ago(24)), audit("b", hours_ago(23.99))]), FakeGenerator()
    make(store, gen).process_pending_reports(queue_allowed=False, tier=SMALL, now=NOW)
    assert gen.calls == [("a", SMALL)]


def test_max_wait_comes_from_settings():
    store, gen = FakeStore(three_reports()), FakeGenerator()
    settings = replace(Settings(), max_report_wait_h=4)
    make(store, gen, settings).process_pending_reports(queue_allowed=False, tier=SMALL, now=NOW)
    assert [a for a, _ in gen.calls] == ["oldest", "middle"]


def test_max_wait_default_is_24h_and_can_be_set_by_environment(monkeypatch):
    assert Settings().max_report_wait_h == 24
    monkeypatch.setenv("MAX_REPORT_WAIT_H", "12")
    assert get_settings().max_report_wait_h == 12


# ------------------------------------------------ success: saved as complete and counted
def test_reports_are_saved_completed_and_counted():
    store, gen = FakeStore(three_reports()), FakeGenerator()
    done = make(store, gen).process_pending_reports(queue_allowed=True, tier=LARGE, now=NOW)
    assert done == 3
    assert store.pending == set()
    saved = store.get("oldest")
    assert saved.status == AuditStatus.COMPLETE
    assert {k: v for k, v in saved.report.items() if k != "footprint"} == {"audit_id": "oldest", "tier": LARGE}


# ------------------------------------------------ failures: logged, counted, stay pending, the next report continues
def test_failing_generation_is_logged_counted_stays_pending_and_next_continues(caplog):
    store, gen = FakeStore(three_reports()), FakeGenerator(fail_for={"middle"})
    before = failures()
    with caplog.at_level(logging.ERROR, logger="fairtag.orchestrator"):
        done = make(store, gen).process_pending_reports(queue_allowed=True, tier=LARGE, now=NOW)
    assert done == 2
    assert store.pending == {"middle"}
    assert [a for a, _ in gen.calls] == ["oldest", "middle", "new"]
    assert "middle" in caplog.text
    assert failures() == before + 1


def test_failing_save_is_logged_counted_stays_pending_and_next_continues(caplog):
    store, gen = FakeStore(three_reports(), fail_save={"oldest"}), FakeGenerator()
    before = failures()
    with caplog.at_level(logging.ERROR, logger="fairtag.orchestrator"):
        done = make(store, gen).process_pending_reports(queue_allowed=True, tier=LARGE, now=NOW)
    assert done == 2
    assert store.pending == {"oldest"}
    assert "oldest" in caplog.text
    assert failures() == before + 1


def test_failed_reports_are_tried_only_once_per_run():
    """Failed reports stay pending, so list_pending() returns them again: the run must still end.

    The fake store never skips failed reports, so 10 failing reports at the front of the queue
    block the ones behind them for this run. The real store sets a report FAILED after 3 failed
    runs (record_failure(), #21), so it leaves the queue.
    """
    pending = [audit(f"r{i:02d}", hours_ago(30 - i)) for i in range(12)]
    store, gen = FakeStore(pending), FakeGenerator(fail_for={a.audit_id for a in pending})
    done = make(store, gen).process_pending_reports(queue_allowed=True, tier=LARGE, now=NOW)
    assert done == 0
    assert len(gen.calls) == 10  # one page of list_pending(), each one tried once
    assert len({a for a, _ in gen.calls}) == 10


# ------------------------------------------------ paging: empty queue and more than one page
def test_empty_queue_does_nothing():
    store, gen = FakeStore([]), FakeGenerator()
    done = make(store, gen).process_pending_reports(queue_allowed=True, tier=LARGE, now=NOW)
    assert done == 0
    assert gen.calls == []


def test_more_than_one_page_of_pending_reports_is_processed():
    pending = [audit(f"r{i:02d}", hours_ago(30 - i)) for i in range(25)]
    store, gen = FakeStore(pending), FakeGenerator()
    done = make(store, gen).process_pending_reports(queue_allowed=True, tier=LARGE, now=NOW)
    assert done == 25
    assert [a for a, _ in gen.calls] == [a.audit_id for a in pending]  # oldest first


# ------------------------------------------------ time budget: no new report after report_time_budget_s
def test_time_budget_stops_starting_new_reports_rest_waits(caplog):
    pending = [audit(f"r{i}", hours_ago(i)) for i in range(1, 6)]  # r5 is the oldest
    store, gen = FakeStore(pending), FakeGenerator()
    settings = replace(Settings(), report_time_budget_s=1200)
    # 250 s per clock reading. Each report reads it 3 times (budget check, energy start and end):
    # start 0; r5 at 250 (ends 750); r4 at 1000 (ends 1500); r3 at 1750 > 1200 -> stop
    clock = FakeClock(step=250)
    with caplog.at_level(logging.INFO, logger="fairtag.orchestrator"):
        done = make(store, gen, settings).process_pending_reports(queue_allowed=True, tier=LARGE, now=NOW, clock=clock)
    assert done == 2
    assert [a for a, _ in gen.calls] == ["r5", "r4"]
    assert store.pending == {"r1", "r2", "r3"}
    assert "time budget" in caplog.text


def test_time_budget_default_is_20_min_and_can_be_set_by_environment(monkeypatch):
    assert Settings().report_time_budget_s == 20 * 60
    monkeypatch.setenv("REPORT_TIME_BUDGET_S", "300")
    assert get_settings().report_time_budget_s == 300


# ------------------------------------------------ tier: checked once, before the loop
def test_tier_string_from_controller_is_turned_into_model_tier():
    store, gen = FakeStore([audit("a", hours_ago(2))]), FakeGenerator()
    make(store, gen).process_pending_reports(queue_allowed=True, tier="large", now=NOW)
    assert gen.calls == [("a", LARGE)]
    assert isinstance(gen.calls[0][1], ModelTier)


def test_unexpected_tier_logs_raw_value_and_uses_small(caplog):
    store, gen = FakeStore(three_reports()), FakeGenerator()
    with caplog.at_level(logging.WARNING, logger="fairtag.orchestrator"):
        done = make(store, gen).process_pending_reports(queue_allowed=True, tier="huge", now=NOW)
    assert done == 3  # one bad value does not make every report fail
    assert {tier for _, tier in gen.calls} == {SMALL}
    assert "'huge'" in caplog.text


# ------------------------------------------------ queue metrics: updated by the API's /metrics, not by the CronJob
def test_process_pending_reports_does_not_update_queue_metrics():
    store, gen = FakeStore(three_reports()), FakeGenerator()
    make(store, gen).process_pending_reports(queue_allowed=True, tier=LARGE, now=NOW)
    assert store.stats_calls == 0


def test_update_queue_metrics_shows_what_is_pending():
    update_queue_metrics(FakeStore(three_reports()), NOW)
    assert gauge("fairtag_pending_reports") == 3
    assert gauge("fairtag_oldest_pending_report_age_seconds") == 30 * 3600


def test_update_queue_metrics_empty_queue_is_zero():
    update_queue_metrics(FakeStore([]), NOW)
    assert gauge("fairtag_pending_reports") == 0
    assert gauge("fairtag_oldest_pending_report_age_seconds") == 0


def test_update_queue_metrics_default_time_is_now():
    store = FakeStore([audit("x", datetime.now(UTC) - timedelta(seconds=60))])
    update_queue_metrics(store)
    assert 59 <= gauge("fairtag_oldest_pending_report_age_seconds") < 120


# ------------------------------------------------ audit changed between list_pending() and get()
def test_report_no_longer_pending_is_skipped():
    """list_pending() and get() are two reads: the audit may be complete in between."""
    store, gen = FakeStore([audit("a", hours_ago(2))]), FakeGenerator()

    def get_already_complete(audit_id):
        return replace(store.audits[audit_id], status=AuditStatus.COMPLETE)

    store.get = get_already_complete
    done = make(store, gen).process_pending_reports(queue_allowed=True, tier=LARGE, now=NOW)
    assert done == 0
    assert gen.calls == []


def test_unknown_audit_is_skipped():
    store, gen = FakeStore([audit("a", hours_ago(2))]), FakeGenerator()
    store.get = lambda audit_id: None
    assert make(store, gen).process_pending_reports(queue_allowed=True, tier=LARGE, now=NOW) == 0
    assert gen.calls == []


def test_generator_gets_saved_result_and_model_tier():
    store, gen = FakeStore([audit("a", hours_ago(2))]), FakeGenerator()
    make(store, gen).process_pending_reports(queue_allowed=True, tier=LARGE, now=NOW)
    assert gen.calls == [("a", LARGE)]


# Footprint (ADR-019): our own estimate of energy and CO2, saved in every report
def test_report_contains_the_estimated_footprint():
    store, gen = FakeStore([audit("a", hours_ago(2))]), FakeGenerator()
    settings = replace(Settings(), llm_large_power_w=30.0)
    clock = FakeClock(step=360)  # budget check 360, energy from 720 to 1080 -> 360 s
    make(store, gen, settings).process_pending_reports(
        queue_allowed=True, tier=LARGE, intensity=200.0, now=NOW, clock=clock
    )
    assert store.get("a").report["footprint"] == {
        "method": "estimated",
        "tier": "large",
        "duration_s": 360.0,
        "energy_wh": 3.0,
        "intensity_gco2_per_kwh": 200.0,
        "co2_g": 0.6,
    }


def test_footprint_uses_the_tier_really_used_outside_green():
    store, gen = FakeStore([audit("old", hours_ago(30))]), FakeGenerator()
    make(store, gen).process_pending_reports(queue_allowed=False, tier=LARGE, intensity=400.0, now=NOW)
    assert store.get("old").report["footprint"]["tier"] == "small"


def test_without_intensity_the_report_is_still_made_without_co2():
    store, gen = FakeStore([audit("a", hours_ago(2))]), FakeGenerator()
    done = make(store, gen).process_pending_reports(queue_allowed=True, tier=LARGE, now=NOW)
    assert done == 1
    assert store.get("a").report["footprint"]["co2_g"] is None


def test_report_energy_is_counted_in_prometheus():
    def energy() -> float:
        return REGISTRY.get_sample_value("fairtag_energy_wh_total", {"kind": "report", "tier": "small"}) or 0.0

    before = energy()
    store, gen = FakeStore([audit("a", hours_ago(2))]), FakeGenerator()
    make(store, gen).process_pending_reports(queue_allowed=True, tier=SMALL, intensity=100.0, now=NOW)
    assert energy() > before


def test_failed_report_has_no_footprint_saved():
    store, gen = FakeStore([audit("a", hours_ago(2))]), FakeGenerator(fail_for={"a"})
    make(store, gen).process_pending_reports(queue_allowed=True, tier=LARGE, intensity=200.0, now=NOW)
    assert store.get("a").report is None
