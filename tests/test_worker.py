import logging
from datetime import UTC, datetime

import httpx
import pytest
from conftest import FakeGenerator, FakeStore, audit, hours_ago

from fairtag import worker
from fairtag.config import Settings
from fairtag.domain import ModelTier
from fairtag.matching import MatchingAgent
from fairtag.orchestrator import Orchestrator
from fairtag.report_generator import PlotlyReportGenerator
from fairtag.scoring import score_catalogue
from fairtag.worker import CarbonSignal


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def _status(level) -> httpx.Client:
    return _client(lambda req: httpx.Response(200, json={"level": level, "intensity": 100.0}))


# 14: one call to GET /carbon/status gives both answers
@pytest.mark.parametrize(
    ("level", "expected"),
    [
        ("GREEN", CarbonSignal(True, ModelTier.LARGE, 100.0)),
        ("AMBER", CarbonSignal(False, ModelTier.SMALL, 100.0)),
        ("RED", CarbonSignal(False, ModelTier.SMALL, 100.0)),
    ],
)
def test_carbon_signal_from_level(level, expected):
    assert worker.carbon_signal(Settings(), _status(level)) == expected


def test_carbon_signal_asks_only_carbon_status():
    paths = []

    def handler(req):
        paths.append(req.url.path)
        return httpx.Response(200, json={"level": "GREEN"})

    worker.carbon_signal(Settings(), _client(handler))
    assert paths == ["/carbon/status"]


def test_unreachable_controller_fails_open_to_amber_and_keeps_queue():
    def boom(req):
        raise httpx.ConnectError("down")

    assert worker.carbon_signal(Settings(), _client(boom)) == CarbonSignal(False, ModelTier.SMALL, None)


def test_server_error_is_amber():
    c = _client(lambda req: httpx.Response(500))
    assert worker.carbon_signal(Settings(), c) == CarbonSignal(False, ModelTier.SMALL, None)


def test_answer_that_is_not_json_is_amber():
    c = _client(lambda req: httpx.Response(200, text="<html>proxy error</html>"))
    assert worker.carbon_signal(Settings(), c) == CarbonSignal(False, ModelTier.SMALL, None)


@pytest.mark.parametrize("answer", [{"level": "PURPLE"}, {"tier": "large"}, ["GREEN"]])
def test_unexpected_answer_logs_raw_value_and_is_amber(answer, caplog):
    c = _client(lambda req: httpx.Response(200, json=answer))
    with caplog.at_level(logging.WARNING, logger="fairtag.worker"):
        assert worker.carbon_signal(Settings(), c) == CarbonSignal(False, ModelTier.SMALL, None)
    assert repr(answer) in caplog.text


class _FakeOrchestrator:
    def __init__(self):
        self.calls = []

    def process_pending_reports(self, queue_allowed, tier, intensity):
        self.calls.append((queue_allowed, tier, intensity))
        return 2


# 15: the 24 h rule needs the orchestrator to run in every level, not only GREEN
def test_main_passes_allowed_and_tier_to_orchestrator():
    orch = _FakeOrchestrator()
    assert worker.main(Settings(), _status("GREEN"), orch) == 0
    assert worker.main(Settings(), _status("RED"), orch) == 0
    assert orch.calls == [(True, ModelTier.LARGE, 100.0), (False, ModelTier.SMALL, 100.0)]


def test_main_does_not_close_a_client_it_was_given():
    client = _status("GREEN")
    worker.main(Settings(), client, _FakeOrchestrator())
    assert not client.is_closed


def test_main_opens_and_closes_its_own_client(monkeypatch):
    clients = []

    class _Client(httpx.Client):
        def __init__(self, **kwargs):
            super().__init__(transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"level": "GREEN"})))
            clients.append(self)

    monkeypatch.setattr(worker.httpx, "Client", _Client)
    orch = _FakeOrchestrator()
    assert worker.main(Settings(), orchestrator=orch) == 0
    assert orch.calls == [(True, ModelTier.LARGE, None)]
    assert len(clients) == 1 and clients[0].is_closed


# Intensity (ADR-019): read from the same answer, never a second call
@pytest.mark.parametrize("intensity", [None, "high", -5, True])
def test_missing_or_bad_intensity_is_none_but_level_still_counts(intensity, caplog):
    c = _client(lambda req: httpx.Response(200, json={"level": "GREEN", "intensity": intensity}))
    with caplog.at_level(logging.WARNING, logger="fairtag.worker"):
        assert worker.carbon_signal(Settings(), c) == CarbonSignal(True, ModelTier.LARGE, None)
    assert "intensity" in caplog.text


def test_integer_intensity_is_accepted():
    c = _client(lambda req: httpx.Response(200, json={"level": "RED", "intensity": 450}))
    assert worker.carbon_signal(Settings(), c).intensity == 450.0


# 16: the wiring
def test_build_orchestrator_wires_the_real_collaborators(monkeypatch):
    stores = (object(), object())
    monkeypatch.setattr(worker, "build_stores", lambda settings: stores)
    orch = worker.build_orchestrator(Settings())
    assert (orch.catalogues, orch.reports) == stores
    assert isinstance(orch.carbon, worker.HttpCarbonPolicy)
    assert isinstance(orch.matcher, MatchingAgent)
    assert isinstance(orch.report_generator, PlotlyReportGenerator)
    assert orch.scorer is score_catalogue


def test_build_orchestrator_raises_when_the_database_is_unreachable(monkeypatch):
    def unreachable(settings):
        raise OSError("connection refused")

    monkeypatch.setattr(worker, "build_stores", unreachable)
    with pytest.raises(OSError):
        worker.build_orchestrator(Settings())


def test_http_carbon_policy_asks_the_controller_on_every_call():
    calls = []

    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(200, json={"level": "GREEN", "intensity": 90})

    policy = worker.HttpCarbonPolicy(Settings(), _client(handler))
    assert policy.signal() == CarbonSignal(True, ModelTier.LARGE, 90.0)
    policy.signal()
    assert calls == ["/carbon/status", "/carbon/status"]


def test_main_runs_real_orchestrator_with_fakes():
    now = datetime.now(UTC)  # main() uses the real clock
    store = FakeStore([audit("new", hours_ago(1, now)), audit("oldest", hours_ago(30, now))])
    gen = FakeGenerator()
    orch = Orchestrator(Settings(), store, None, None, None, None, gen)
    assert worker.main(Settings(), _status("RED"), orch) == 0
    assert gen.calls == [("oldest", ModelTier.SMALL)]


# --- Pushgateway (ADR-019): the CronJob pushes its counters before it ends ---------------


def test_push_metrics_does_nothing_without_a_pushgateway():
    calls = []
    assert worker.push_metrics(Settings(), push=lambda *a, **k: calls.append(k)) is False
    assert calls == []


def test_push_metrics_pushes_the_report_counters_as_job_report_worker():
    calls = []
    settings = Settings(pushgateway_url="http://pushgateway:9091")
    assert worker.push_metrics(settings, push=lambda url, **k: calls.append((url, k))) is True
    url, kwargs = calls[0]
    assert (url, kwargs["job"]) == ("http://pushgateway:9091", "report-worker")
    names = {m.name for m in kwargs["registry"].collect()}
    assert {"fairtag_energy_wh", "fairtag_co2_grams", "fairtag_report_failures"} <= names


def test_push_metrics_pushes_every_report_series_even_without_reports():
    calls = []
    settings = Settings(pushgateway_url="http://pushgateway:9091")
    worker.push_metrics(settings, push=lambda url, **k: calls.append(k["registry"]))
    samples = {(s.name, tuple(sorted(s.labels.items()))) for m in calls[0].collect() for s in m.samples}
    for tier in ("small", "large"):
        assert ("fairtag_co2_grams_total", (("kind", "report"), ("tier", tier))) in samples
    assert ("fairtag_report_comment_fallbacks_total", (("kind", "price_filter"),)) in samples


def test_a_failed_push_only_logs_a_warning(caplog):
    def refuse(*args, **kwargs):
        raise OSError("connection refused")

    settings = Settings(pushgateway_url="http://pushgateway:9091")
    assert worker.push_metrics(settings, push=refuse) is False
    assert "could not push metrics" in caplog.text


def test_main_pushes_after_processing(monkeypatch):
    pushed = []
    monkeypatch.setattr(worker, "push_metrics", lambda s: pushed.append(s.pushgateway_url))
    settings = Settings(pushgateway_url="http://pushgateway:9091")
    assert worker.main(settings, _status("GREEN"), _FakeOrchestrator()) == 0
    assert pushed == ["http://pushgateway:9091"]
