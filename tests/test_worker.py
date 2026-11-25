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


def test_main_processes_only_when_allowed(monkeypatch):
    calls = []
    monkeypatch.setattr(worker, "process_pending_reports", lambda s: calls.append(s) or 3)

    red = _client(lambda req: httpx.Response(200, json={"allowed": False}))
    assert worker.main(Settings(), red) == 0
    assert calls == []

    green = _client(lambda req: httpx.Response(200, json={"allowed": True}))
    assert worker.main(Settings(), green) == 0
    assert len(calls) == 1


def test_placeholder_processor_returns_zero():
    assert worker.process_pending_reports(Settings()) == 0
