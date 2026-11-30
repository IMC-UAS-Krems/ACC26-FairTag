"""Tests for scripts/carbon_demo.py with fake HTTP (no real services needed)."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import carbon_demo
import pytest
from carbon_demo import Demo, ServiceError, http_json
from fastapi.testclient import TestClient
from test_carbon_controller import FIVE_MIN, FakeClock, make_controller

from fairtag_carbon.app import create_app


class FakeServices:
    """Behaves like the Carbon Controller + Scaler for the calls the demo makes."""

    def __init__(self, zones=("AT", "NO"), scaler=True, move_after=2, carbon=True):
        self.zones, self.scaler, self.carbon = zones, scaler, carbon
        self.level, self.intensity, self.zone = "AMBER", 200.0, "AT"
        self.replicas = 1
        self.values = {}
        self.move_after = move_after  # status calls in step 4 until the "checks" move llm-large
        self.status_calls_after_no = 0
        self.calls = []

    def __call__(self, method, url, body=None, headers=None):
        self.calls.append((method, url, body, headers))
        if ":8002" in url:
            if not self.scaler:
                raise ServiceError(f"{url} is not reachable (connection refused)")
            assert headers == {"X-Scaler-Token": "dev-token"}
            return {"deployment": "llm-large", "replicas": self.replicas, "ready_replicas": self.replicas, "zone": None}
        if not self.carbon:
            raise ServiceError(f"{url} is not reachable (connection refused)")
        path = url.split(":8001", 1)[1]
        if path == "/carbon/simulate":
            zone = body.get("zone", self.zone)  # no zone -> the zone llm-large is in now (#10)
            if zone not in self.zones:
                raise ServiceError("POST answered 422: zone must be one of AT", 422)
            self.values[zone] = body["intensity"]
            if zone == self.zone:
                self._apply(body["intensity"])
            return self.status()
        if path == "/carbon/status":
            if "NO" in self.values and self.zone != "NO":
                self.status_calls_after_no += 1
                if self.status_calls_after_no > self.move_after:
                    self.zone = "NO"  # like the real controller: the level follows NO's confirmed value at once
                    self._apply(self.values["NO"])
            return self.status()
        if path == "/carbon/tier":
            return {"tier": "large" if self.level == "GREEN" else "small"}
        raise AssertionError(path)

    def _apply(self, value):
        self.intensity = value
        self.level = "GREEN" if value < 150 else "RED" if value > 300 else "AMBER"
        self.replicas = 0 if self.level == "RED" else 1

    def status(self):
        return {"level": self.level, "intensity": self.intensity, "zone": self.zone, "source": "simulated"}


def make_demo(fake, **kw):
    lines, clock = [], {"t": 0.0}

    def sleep(s):
        clock["t"] += s

    kw.setdefault("pause", False)
    kw.setdefault("sleep", sleep)
    demo = Demo(
        "http://localhost:8001/",
        "http://localhost:8002",
        "dev-token",
        request=fake,
        out=lines.append,
        clock=lambda: clock["t"],
        **kw,
    )
    return demo, lines


def text(lines):
    return "\n".join(lines)


def test_story_without_zones():
    fake = FakeServices()
    demo, lines = make_demo(fake)
    assert demo.run() == 0
    out = text(lines)
    assert "Step 1: Start" in out and "Step 4" not in out
    step2, step3 = out.split("Step 2")[1].split("Step 3")
    assert "RED" in step2 and "model tier:    small" in step2 and "not allowed" in step2
    assert "llm-large:     0 replica(s)" in step2
    assert "GREEN" in step3 and "model tier:    large" in step3 and "reports now:   allowed" in step3
    assert "llm-large:     1 replica(s), 1 ready" in step3
    assert ("POST", "http://localhost:8001/carbon/simulate", {"intensity": 400}, None) in fake.calls
    assert out.endswith("Demo finished.")


def test_pauses_for_enter_between_steps():
    asked = []
    demo, _ = make_demo(FakeServices(), pause=True)
    demo.ask = asked.append
    assert demo.run() == 0
    assert len(asked) == 2  # after step 1 and 2, not after the last step
    asked.clear()
    assert demo.run(zones=True) == 0
    assert len(asked) == 3


def test_zone_switch_waits_for_the_move():
    fake = FakeServices(move_after=3)
    demo, lines = make_demo(fake, poll_s=30)
    assert demo.run(zones=True) == 0
    out = text(lines)
    assert out.count("waiting for the controller's checks") == 3
    assert "Moved to NO" in out
    after = out.split("Moved to NO")[1]
    assert "GREEN  (80" in after and "zone NO" in after
    sim = "http://localhost:8001/carbon/simulate"
    assert ("POST", sim, {"intensity": 250, "zone": "AT"}, None) in fake.calls
    assert fake.calls.count(("POST", sim, {"intensity": 80, "zone": "NO"}, None)) == 1  # no second send after the move
    assert not any(url.endswith("/carbon/queue-allowed") for _, url, _, _ in fake.calls)  # like the CronJob (#7)


def test_simulate_without_zone_uses_the_current_zone():
    fake = FakeServices()
    fake.zone = "NO"  # llm-large already moved, e.g. in an earlier run of the demo
    demo, lines = make_demo(fake)
    assert demo.run() == 0
    step2, step3 = text(lines).split("Step 2")[1].split("Step 3")
    assert "RED  (400" in step2 and "zone NO" in step2
    assert "GREEN  (80" in step3 and "zone NO" in step3
    assert fake.values == {"NO": 80}


def test_zone_switch_with_the_real_controller():
    """The whole story against the real CarbonController, so the fake above can't drift from it."""
    clock = FakeClock()
    controller, _, _ = make_controller(clock=clock, zones=("AT", "NO"), electricitymaps_api_key="")
    client = TestClient(create_app(controller))

    def request(method, url, body=None, headers=None):
        if url.startswith("http://localhost:8002"):
            return {"replicas": 1}
        resp = client.request(method, url.removeprefix("http://localhost:8001"), json=body)
        if resp.status_code >= 400:
            raise ServiceError(resp.text, resp.status_code)
        return resp.json()

    def one_check(_seconds):  # each wait of the demo = one 5-minute check of the controller
        clock.advance(FIVE_MIN)
        controller.check()

    demo, lines = make_demo(request, sleep=one_check)
    assert demo.run(zones=True) == 0
    out = text(lines)
    assert out.count("waiting for the controller's checks") == 2  # NO has to be better at 2 checks in a row
    after = out.split("Moved to NO")[1]
    assert "GREEN  (80.0" in after and "zone NO" in after  # NO's level right after the move (#10)


def test_zone_switch_gives_up_with_a_hint():
    demo, lines = make_demo(FakeServices(move_after=999), zone_wait_s=60, poll_s=25)
    assert demo.run(zones=True) == 1
    assert "CARBON_POLL_INTERVAL_S" in text(lines)


def test_zones_not_enabled():
    demo, lines = make_demo(FakeServices(zones=("AT",)))
    assert demo.run(zones=True) == 1
    assert "zones.enabled=true" in text(lines)


def test_other_simulate_error_is_reported():
    fake = FakeServices()
    demo, lines = make_demo(fake)

    def broken(*args):
        if args[1].endswith("/carbon/simulate") and args[2].get("zone") == "AT":
            raise ServiceError("POST answered 500: boom", 500)
        return fake(*args)

    demo.request = broken
    assert demo.run(zones=True) == 1
    assert "boom" in text(lines) and "docker compose up" in text(lines)


def test_scaler_not_reachable_shows_hint_once():
    demo, lines = make_demo(FakeServices(scaler=False))
    assert demo.run() == 0
    out = text(lines)
    assert out.count("(Scaler:") == 1
    assert out.count("llm-large:     not available") == 3


def test_scaler_without_token_and_with_zone():
    calls = []

    def request(method, url, body=None, headers=None):
        calls.append(headers)
        return {"replicas": 1, "zone": "NO"}

    demo = Demo("http://c", "http://s", "", request=request)
    assert demo.llm_large() == "1 replica(s), zone NO"
    assert calls == [{}]


def test_carbon_not_reachable_gives_hint():
    demo, lines = make_demo(FakeServices(carbon=False))
    assert demo.run() == 1
    assert "did not answer" in text(lines) and "scripts/open_ports.sh" in text(lines)


@pytest.mark.parametrize("exc", [KeyboardInterrupt, EOFError])
def test_stop_with_ctrl_c(exc):
    demo, lines = make_demo(FakeServices(), pause=True)

    def ask(_):
        raise exc

    demo.ask = ask
    assert demo.run() == 1
    assert lines[-1].endswith("Demo stopped.")


def test_main_uses_flags_and_env(monkeypatch):
    monkeypatch.setenv("CARBON_URL", "http://carbon.example:8001")
    seen = []

    def request(method, url, body=None, headers=None):
        seen.append(url)
        raise ServiceError("not reachable")

    assert carbon_demo.main(["--no-pause"], request=request) == 1
    assert seen[0] == "http://carbon.example:8001/carbon/status"
    seen.clear()
    assert carbon_demo.main(["--no-pause", "--carbon-url", "http://x:1/"], request=request) == 1
    assert seen[0] == "http://x:1/carbon/status"


# --- http_json against a small local fake server -------------------------------


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, code, payload):
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/ok":
            self._send(200, {"token": self.headers.get("X-Scaler-Token")})
        elif self.path == "/text":
            self._send(200, b"not json")
        else:
            self._send(404, {"detail": "nope"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self._send(200, {"echo": body})


@pytest.fixture
def server():
    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def test_http_json_ok(server):
    assert http_json("GET", f"{server}/ok", headers={"X-Scaler-Token": "t"}) == {"token": "t"}
    assert http_json("POST", f"{server}/post", {"intensity": 80}) == {"echo": {"intensity": 80}}


def test_http_json_errors(server):
    with pytest.raises(ServiceError) as err:
        http_json("GET", f"{server}/missing")
    assert err.value.status == 404 and "nope" in str(err.value)
    with pytest.raises(ServiceError, match="JSON"):
        http_json("GET", f"{server}/text")


def test_http_json_not_reachable():
    with pytest.raises(ServiceError, match="not reachable") as err:
        http_json("GET", "http://127.0.0.1:1/x", timeout=1)
    assert err.value.status is None
