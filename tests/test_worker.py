import httpx

from fairtag import worker
from fairtag.config import Settings


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_queue_allowed_when_controller_says_green():
    c = _client(lambda req: httpx.Response(200, json={"allowed": True, "reason": "level GREEN"}))
    assert worker.queue_allowed(Settings(), c) is True


def test_queue_not_allowed_when_controller_says_red():
    c = _client(lambda req: httpx.Response(200, json={"allowed": False, "reason": "level RED"}))
    assert worker.queue_allowed(Settings(), c) is False


def test_unreachable_controller_fails_open_to_amber_and_keeps_queue():
    def boom(req):
        raise httpx.ConnectError("down")

    assert worker.queue_allowed(Settings(), _client(boom)) is False


def test_server_error_keeps_queue():
    c = _client(lambda req: httpx.Response(500))
    assert worker.queue_allowed(Settings(), c) is False


# 14
def test_tier_comes_from_controller():
    c = _client(lambda req: httpx.Response(200, json={"tier": "large"}))
    assert worker.get_tier(Settings(), c) == "large"


def test_tier_falls_back_to_small_when_controller_unreachable():
    def boom(req):
        raise httpx.ConnectError("down")

    assert worker.get_tier(Settings(), _client(boom)) == "small"


def test_tier_falls_back_to_small_on_server_error():
    assert worker.get_tier(Settings(), _client(lambda req: httpx.Response(500))) == "small"


class _FakeOrchestrator:
    def __init__(self):
        self.calls = []

    def process_pending_reports(self, queue_allowed, tier):
        self.calls.append((queue_allowed, tier))
        return 2


def _controller(level_green: bool):
    def handler(req):
        if req.url.path == "/carbon/queue-allowed":
            return httpx.Response(200, json={"allowed": level_green})
        return httpx.Response(200, json={"tier": "large" if level_green else "small"})

    return _client(handler)


# 15: the 24 h rule needs the orchestrator to run in every level, not only GREEN
def test_main_passes_allowed_and_tier_to_orchestrator():
    orch = _FakeOrchestrator()
    assert worker.main(Settings(), _controller(True), orch) == 0
    assert worker.main(Settings(), _controller(False), orch) == 0
    assert orch.calls == [(True, "large"), (False, "small")]


# 16
def test_main_without_reports_db_exits_cleanly(caplog):
    assert worker.build_orchestrator(Settings()) is None
    with caplog.at_level("INFO", logger="fairtag.worker"):
        assert worker.main(Settings(), _controller(True)) == 0
    assert "Reports DB" in caplog.text


def test_main_runs_real_orchestrator_with_fakes():
    from datetime import UTC, datetime, timedelta

    from test_report_queue import FakeGenerator, FakeStore, audit

    from fairtag.orchestrator import Orchestrator

    now = datetime.now(UTC)  # main() uses the real clock
    store = FakeStore([audit("new", now - timedelta(hours=1)), audit("oldest", now - timedelta(hours=30))])
    gen = FakeGenerator()
    orch = Orchestrator(Settings(), store, None, None, None, None, gen)
    assert worker.main(Settings(), _controller(False), orch) == 0
    assert gen.calls == [("oldest", "small")]
