"""Tests for scripts/carbon_demo.py with fake HTTP (no real services needed)."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import carbon_demo
import pytest
from carbon_demo import CLEAN_INTENSITY, DIRTY_INTENSITY, WORSE_INTENSITY, Demo, ServiceError, http_json
from fastapi.testclient import TestClient
from test_carbon_controller import FIVE_MIN, FakeClock, make_controller

from fairtag_carbon.app import create_app

CARBON = "http://localhost:8001"
SIMULATE = f"{CARBON}/carbon/simulate"
ZONES = ("AT", "NO")


class FakeServices:
    """Behaves like the Carbon Controller + Scaler for the calls the demo makes.

    Every GET /carbon/status counts as one controller check: when another zone is at least 50 better than
    the current one for more than `move_after` checks in a row, llm-large moves there (like ADR-018).
    """

    def __init__(self, zones=("AT",), zone="AT", scaler=True, move_after=1, carbon=True, scaler_status=None):
        self.zones, self.scaler, self.carbon, self.scaler_status = zones, scaler, carbon, scaler_status
        self.values = dict.fromkeys(zones, 200.0)  # simulatedIntensity in values.yaml: 200 for every zone
        self.zone, self.move_after, self.better_checks = zone, move_after, 0
        self.moves = []
        self._apply(self.values[zone])
        self.calls = []

    def __call__(self, method, url, body=None, headers=None):
        self.calls.append((method, url, body, headers))
        if ":8002" in url:
            if not self.scaler:
                raise ServiceError(f"{url!r} is not reachable (connection refused)")
            if self.scaler_status:
                raise ServiceError(f"GET {url!r} answered {self.scaler_status}", self.scaler_status)
            return {"deployment": "llm-large", "replicas": self.replicas, "ready_replicas": self.replicas, "zone": None}
        if not self.carbon:
            raise ServiceError(f"{url!r} is not reachable (connection refused)")
        path = url.removeprefix(CARBON)
        if path == "/carbon/simulate":
            zone = body.get("zone", self.zone)  # no zone -> the zone llm-large is in now (#10)
            if zone not in self.zones:
                raise ServiceError(f"POST answered 422: zone must be one of {', '.join(self.zones)}", 422)
            self.values[zone] = body["intensity"]
            if zone == self.zone:
                self._apply(body["intensity"])
            return self.status()
        if path == "/carbon/status":
            self._check()
            return self.status()
        if path == "/carbon/tier":
            return {"tier": "large" if self.level == "GREEN" else "small"}
        raise AssertionError(path)

    def _check(self):
        best = min(self.values, key=self.values.get)
        if self.values[self.zone] - self.values[best] < 50:
            self.better_checks = 0
            return
        self.better_checks += 1
        if self.better_checks > self.move_after:
            self.zone, self.better_checks = best, 0
            self.moves.append(best)
            self._apply(self.values[best])  # the new zone's level right after the move (#10)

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
    kw.setdefault("scaler_token", "dev-token")
    demo = Demo(f"{CARBON}/", "http://localhost:8002", request=fake, out=lines.append, clock=lambda: clock["t"], **kw)
    return demo, lines


def text(lines):
    return "\n".join(lines)


# ------------------------------------------------------------ story
def test_story_without_zones_shows_red_then_green():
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
    assert ("POST", SIMULATE, {"intensity": DIRTY_INTENSITY}, None) in fake.calls  # no zone without --zones
    assert out.endswith("Demo finished.")


def test_audience_sentences_use_the_simulated_values():
    demo, lines = make_demo(FakeServices(zones=ZONES), zones=ZONES)
    assert demo.run() == 0
    out = text(lines)
    for value in (DIRTY_INTENSITY, CLEAN_INTENSITY, WORSE_INTENSITY):
        assert f"({value:.0f} gCO2/kWh)" in out


def test_demo_waits_for_enter_between_steps():
    asked = []
    demo, _ = make_demo(FakeServices(), pause=True)
    demo.ask = asked.append
    assert demo.run() == 0
    assert len(asked) == 2  # after step 1 and 2, not after the last step
    asked.clear()
    demo, _ = make_demo(FakeServices(zones=ZONES), pause=True, zones=ZONES)
    demo.ask = asked.append
    assert demo.run() == 0
    assert len(asked) == 3


def test_simulate_without_zones_uses_the_current_zone():
    fake = FakeServices(zones=("NO",), zone="NO")
    demo, lines = make_demo(fake)
    assert demo.run() == 0
    step2, step3 = text(lines).split("Step 2")[1].split("Step 3")
    assert "RED  (400" in step2 and "zone NO" in step2
    assert "GREEN  (80" in step3 and "zone NO" in step3


# ------------------------------------------------------------ zones
def test_dirty_and_clean_steps_set_every_zone_so_nothing_moves_early():
    # Lucía's blocker: AT=400 while NO kept its start value 200 -> llm-large moved during step 2.
    fake = FakeServices(zones=ZONES, move_after=0)
    demo, lines = make_demo(fake, zones=ZONES)
    demo.ask = lambda _: [fake("GET", f"{CARBON}/carbon/status") for _ in range(3)]  # checks while we talk
    demo.pause = True
    assert demo.run() == 0
    assert "zone NO" not in text(lines).split("Step 4")[0]
    assert fake.moves == ["NO"]  # only in step 4
    for value in (DIRTY_INTENSITY, CLEAN_INTENSITY):
        for zone in ZONES:
            assert ("POST", SIMULATE, {"intensity": value, "zone": zone}, None) in fake.calls


def test_zone_step_waits_until_the_controller_moves_llm_large():
    fake = FakeServices(zones=ZONES, move_after=3)
    demo, lines = make_demo(fake, zones=ZONES, poll_s=30)
    assert demo.run() == 0
    out = text(lines)
    assert out.count("waiting for the controller's checks") == 3
    after = out.split("Moved to NO")[1]
    assert "GREEN  (80" in after and "zone NO" in after
    assert ("POST", SIMULATE, {"intensity": WORSE_INTENSITY, "zone": "AT"}, None) in fake.calls
    assert fake.calls.count(("POST", SIMULATE, {"intensity": CLEAN_INTENSITY, "zone": "NO"}, None)) == 2  # 3, 4
    assert not any(url.endswith("/carbon/queue-allowed") for _, url, _, _ in fake.calls)  # like the CronJob (#7)
    assert fake.moves == ["NO"]


def test_second_run_when_llm_large_is_already_in_no():
    # After a rehearsal llm-large stays in NO until the carbon-controller restarts.
    fake = FakeServices(zones=ZONES, zone="NO")
    demo, lines = make_demo(fake, zones=ZONES)
    assert demo.run() == 0
    out = text(lines)
    step2, step3 = out.split("Step 2")[1].split("Step 3")
    assert "RED  (400" in step2 and "zone NO" in step2
    assert "GREEN  (80" in step3 and "zone NO" in step3
    step4 = out.split("Step 4")[1]
    assert "already in NO" in step4 and "restart" in step4 and "Moved to NO" not in step4
    assert fake.moves == []


def test_zone_step_gives_up_with_a_hint_after_the_wait_time():
    demo, lines = make_demo(FakeServices(zones=ZONES, move_after=999), zones=ZONES, zone_wait_s=60, poll_s=25)
    assert demo.run() == 1
    assert "CARBON_POLL_INTERVAL_S" in text(lines)


def test_zone_step_stops_with_a_hint_when_zones_are_off():
    demo, lines = make_demo(FakeServices(zones=("AT",)), zones=ZONES)
    assert demo.run() == 1
    assert "zones.enabled=true" in text(lines)


def test_zone_switch_with_the_real_controller():
    """The whole story against the real CarbonController, so the fake above can't drift from it."""
    clock = FakeClock()
    controller, _, _ = make_controller(
        clock=clock, zones=ZONES, electricitymaps_api_key="", simulated_intensity=200, zone_cooldown_s=0
    )
    client = TestClient(create_app(controller))

    def request(method, url, body=None, headers=None):
        if url.startswith("http://localhost:8002"):
            return {"replicas": 1}
        resp = client.request(method, url.removeprefix(CARBON), json=body)
        if resp.status_code >= 400:
            raise ServiceError(resp.text, resp.status_code)
        return resp.json()

    def one_check(_seconds=0):  # one 5-minute check of the controller
        clock.advance(FIVE_MIN)
        controller.check()

    def talk(_prompt):  # 30 s poll: a few checks happen while the presenter talks before pressing Enter
        for _ in range(3):
            one_check()

    demo, lines = make_demo(request, zones=ZONES, sleep=one_check, pause=True)
    demo.ask = talk
    assert demo.run() == 0
    out = text(lines)
    assert out.split("Step 4")[0].count("zone NO") == 0  # nothing moved before step 4 (Lucía's blocker)
    assert out.count("waiting for the controller's checks") == 2  # NO has to be better at 2 checks in a row
    after = out.split("Moved to NO")[1]
    assert "GREEN  (80.0" in after and "zone NO" in after  # NO's level right after the move (#10)


# ------------------------------------------------------------ errors
def test_controller_error_answer_is_not_reported_as_unreachable():
    fake = FakeServices(zones=ZONES)
    demo, lines = make_demo(fake, zones=ZONES)

    def broken(*args):
        if args[1] == SIMULATE and args[2].get("intensity") == WORSE_INTENSITY:
            raise ServiceError("POST answered 500: boom", 500)
        return fake(*args)

    demo.request = broken
    assert demo.run() == 1
    out = text(lines)
    assert "did not give a usable answer" in out and "boom" in out and "did not answer" not in out


def test_unreachable_controller_stops_the_demo_with_a_hint():
    demo, lines = make_demo(FakeServices(carbon=False))
    assert demo.run() == 1
    assert "did not answer" in text(lines) and "scripts/open_ports.sh" in text(lines)


def test_scaler_hint_is_shown_only_once():
    demo, lines = make_demo(FakeServices(scaler=False))
    assert demo.run() == 0
    out = text(lines)
    assert out.count("(Scaler:") == 1
    assert out.count("llm-large:     not available") == 3


@pytest.mark.parametrize("status", [401, 403])
def test_wrong_scaler_token_gets_its_own_hint(status):
    demo, lines = make_demo(FakeServices(scaler_status=status), scaler_token="")
    assert demo.run() == 0
    assert "--scaler-token" in text(lines) and "dev-token" in text(lines)


def test_scaler_answer_shows_the_zone_and_sends_no_empty_token():
    calls = []

    def request(method, url, body=None, headers=None):
        calls.append(headers)
        return {"replicas": 1, "zone": "NO"}

    demo = Demo("http://c", "http://s", "", request=request)
    assert demo.llm_large() == "1 replica(s), zone NO"
    assert calls == [{}]


@pytest.mark.parametrize("exc", [KeyboardInterrupt, EOFError])
def test_ctrl_c_stops_the_demo(exc):
    demo, lines = make_demo(FakeServices(), pause=True)

    def ask(_):
        raise exc

    demo.ask = ask
    assert demo.run() == 1
    assert lines[-1].endswith("Demo stopped.")


def test_service_error_is_a_runtime_error():
    assert issubclass(ServiceError, RuntimeError)


# ------------------------------------------------------------ command line
def test_main_reads_urls_from_flags_and_env_vars(monkeypatch):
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


@pytest.mark.parametrize(
    ("argv", "zones"),
    [([], ()), (["--zones"], ("AT", "NO")), (["--zones", "at, no ,pl"], ("AT", "NO", "PL"))],
)
def test_main_reads_the_zone_list(monkeypatch, argv, zones):
    demos = record_demos(monkeypatch)
    assert carbon_demo.main(["--no-pause", *argv]) == 0
    assert demos[0].zones == zones


@pytest.mark.parametrize("value", ["AT,PL", "NO"])
def test_main_refuses_a_zone_list_without_no_and_another_zone(value, capsys):
    with pytest.raises(SystemExit):
        carbon_demo.main(["--zones", value])
    assert "--zones needs NO" in capsys.readouterr().err


def test_main_sends_no_scaler_token_by_default(monkeypatch):
    monkeypatch.delenv("SCALER_TOKEN", raising=False)
    demos = record_demos(monkeypatch)
    assert carbon_demo.main(["--no-pause"]) == 0
    assert demos[0].scaler_token == ""


def record_demos(monkeypatch):
    """Let main() build its Demo, but record it instead of running the story."""
    demos = []

    def run(self):
        demos.append(self)
        return 0

    monkeypatch.setattr(Demo, "run", run)
    return demos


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


def test_http_json_returns_the_json_answer(server):
    assert http_json("GET", f"{server}/ok", headers={"X-Scaler-Token": "t"}) == {"token": "t"}
    assert http_json("POST", f"{server}/post", {"intensity": 80}) == {"echo": {"intensity": 80}}


def test_http_json_turns_bad_answers_into_service_errors(server):
    with pytest.raises(ServiceError) as err:
        http_json("GET", f"{server}/missing")
    assert err.value.status == 404 and "nope" in str(err.value)
    with pytest.raises(ServiceError, match="JSON") as err:
        http_json("GET", f"{server}/text")
    assert err.value.status == 200  # it answered, just not with JSON


def test_http_json_reports_an_unreachable_service():
    with pytest.raises(ServiceError, match="not reachable") as err:
        http_json("GET", "http://127.0.0.1:1/x", timeout=1)
    assert err.value.status is None
