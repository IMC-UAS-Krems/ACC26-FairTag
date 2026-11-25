"""Report queue (UC2): 24 h rule, per-report error handling, per-run limit and queue metrics.

The Reports DB (Irena) and the report generator (Jessica, task 9) don't exist
yet, so both are replaced by small in-memory fakes that follow the interfaces
in fairtag.reports.
"""

import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from prometheus_client import REGISTRY

from fairtag.config import Settings
from fairtag.orchestrator import Orchestrator
from fairtag.reports import PendingReport, update_queue_metrics

NOW = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)


def hours_ago(h: float) -> datetime:
    return NOW - timedelta(hours=h)


class FakeStore:
    """In-memory Reports DB: PENDING reports, saved results, saved reports."""

    def __init__(self, pending: list[PendingReport], fail_save: set[str] | None = None):
        self.pending = {p.audit_id: p for p in pending}
        self.saved: dict[str, object] = {}
        self.fail_save = fail_save or set()

    def list_pending(self) -> list[PendingReport]:
        return list(self.pending.values())  # deliberately not sorted

    def load_results(self, audit_id: str) -> dict:
        return {"audit_id": audit_id, "score": 0.8}

    def save_report(self, audit_id: str, report: object) -> None:
        if audit_id in self.fail_save:
            raise OSError("disk full")
        self.saved[audit_id] = report
        del self.pending[audit_id]  # status COMPLETED


class FakeGenerator:
    def __init__(self, fail_for: set[str] | None = None):
        self.calls: list[tuple[str, str]] = []
        self.fail_for = fail_for or set()

    def generate(self, results: dict, tier: str) -> dict:
        audit_id = results["audit_id"]
        self.calls.append((audit_id, tier))
        if audit_id in self.fail_for:
            raise RuntimeError("LLM timeout")
        return {"audit_id": audit_id, "tier": tier}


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


def three_reports() -> list[PendingReport]:
    return [
        PendingReport("new", hours_ago(1)),
        PendingReport("oldest", hours_ago(30)),
        PendingReport("middle", hours_ago(5)),
    ]


# 1
def test_green_processes_all_oldest_first_with_controller_tier():
    store, gen = FakeStore(three_reports()), FakeGenerator()
    make(store, gen).process_pending_reports(queue_allowed=True, tier="large", now=NOW)
    assert gen.calls == [("oldest", "large"), ("middle", "large"), ("new", "large")]


# 2
def test_green_uses_small_model_when_controller_says_small():
    store, gen = FakeStore(three_reports()), FakeGenerator()
    make(store, gen).process_pending_reports(queue_allowed=True, tier="small", now=NOW)
    assert {tier for _, tier in gen.calls} == {"small"}


# 3 + 4
def test_not_green_only_reports_older_than_24h_with_small_model():
    store, gen = FakeStore(three_reports()), FakeGenerator()
    done = make(store, gen).process_pending_reports(queue_allowed=False, tier="large", now=NOW)
    assert gen.calls == [("oldest", "small")]  # even if the tier says "large"
    assert done == 1
    assert set(store.pending) == {"new", "middle"}  # still PENDING


# 5
def test_exactly_24h_counts_as_waited_long_enough():
    store, gen = FakeStore([PendingReport("a", hours_ago(24)), PendingReport("b", hours_ago(23.99))]), FakeGenerator()
    make(store, gen).process_pending_reports(queue_allowed=False, tier="small", now=NOW)
    assert gen.calls == [("a", "small")]


# 6 + 9
def test_reports_are_saved_completed_and_counted():
    store, gen = FakeStore(three_reports()), FakeGenerator()
    done = make(store, gen).process_pending_reports(queue_allowed=True, tier="large", now=NOW)
    assert done == 3
    assert store.pending == {}
    assert store.saved["oldest"] == {"audit_id": "oldest", "tier": "large"}


# 7
def test_failing_generation_is_logged_stays_pending_and_next_continues(caplog):
    store, gen = FakeStore(three_reports()), FakeGenerator(fail_for={"middle"})
    with caplog.at_level(logging.ERROR, logger="fairtag.orchestrator"):
        done = make(store, gen).process_pending_reports(queue_allowed=True, tier="large", now=NOW)
    assert done == 2
    assert set(store.pending) == {"middle"}
    assert [a for a, _ in gen.calls] == ["oldest", "middle", "new"]
    assert "middle" in caplog.text


# 8
def test_failing_save_is_logged_stays_pending_and_next_continues(caplog):
    store, gen = FakeStore(three_reports(), fail_save={"oldest"}), FakeGenerator()
    with caplog.at_level(logging.ERROR, logger="fairtag.orchestrator"):
        done = make(store, gen).process_pending_reports(queue_allowed=True, tier="large", now=NOW)
    assert done == 2
    assert set(store.pending) == {"oldest"}
    assert "oldest" in caplog.text


# 10
def test_empty_queue_does_nothing_and_metrics_are_zero():
    store, gen = FakeStore([]), FakeGenerator()
    done = make(store, gen).process_pending_reports(queue_allowed=True, tier="large", now=NOW)
    assert done == 0
    assert gen.calls == []
    assert gauge("fairtag_pending_reports") == 0
    assert gauge("fairtag_oldest_pending_report_age_seconds") == 0


# 11 + 12
def test_metrics_show_what_is_still_pending_after_the_run():
    store, gen = FakeStore(three_reports()), FakeGenerator(fail_for={"middle"})
    make(store, gen).process_pending_reports(queue_allowed=True, tier="large", now=NOW)
    assert gauge("fairtag_pending_reports") == 1
    assert gauge("fairtag_oldest_pending_report_age_seconds") == 5 * 3600


# 13
def test_metrics_are_updated_even_when_nothing_may_run():
    store, gen = FakeStore(three_reports()), FakeGenerator()
    make(store, gen).process_pending_reports(queue_allowed=False, tier="small", now=NOW)
    assert gauge("fairtag_pending_reports") == 2
    assert gauge("fairtag_oldest_pending_report_age_seconds") == 5 * 3600


# 17 (Jessica's addition): max. reports per run, oldest first, rest waits
def test_max_reports_per_run_takes_oldest_and_rest_waits():
    pending = [PendingReport(f"r{i}", hours_ago(i)) for i in range(1, 6)]  # r5 is the oldest
    store, gen = FakeStore(pending), FakeGenerator()
    settings = replace(Settings(), max_reports_per_run=2)
    done = make(store, gen, settings).process_pending_reports(queue_allowed=True, tier="large", now=NOW)
    assert done == 2
    assert [a for a, _ in gen.calls] == ["r5", "r4"]
    assert set(store.pending) == {"r1", "r2", "r3"}


def test_max_reports_per_run_default_is_10():
    assert Settings().max_reports_per_run == 10


def test_max_reports_per_run_can_be_set_by_environment(monkeypatch):
    from fairtag.config import get_settings

    monkeypatch.setenv("MAX_REPORTS_PER_RUN", "3")
    assert get_settings().max_reports_per_run == 3


def test_update_queue_metrics_default_time_is_now():
    store = FakeStore([PendingReport("x", datetime.now(UTC) - timedelta(seconds=60))])
    update_queue_metrics(store)
    assert 59 <= gauge("fairtag_oldest_pending_report_age_seconds") < 120
