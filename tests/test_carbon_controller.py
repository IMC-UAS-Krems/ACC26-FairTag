"""Tests for the Carbon Controller, written BEFORE the code (tests first).

Based on docs/carbon/carbon-design.md, ADR-001, ADR-017 and ADR-018, and on the
interface of Lucía's placeholder (same endpoints, env vars and metric names).

Electricity Maps and the Scaler are always faked with httpx.MockTransport:
no real API calls, and the API key below is a dummy value.

The code these tests expect (services/carbon/src/fairtag_carbon/):
  config.py      Settings (all values from env vars, Settings.from_env)
  controller.py  classify(), CarbonController (check() = one 5-minute reading)
  app.py         create_app(controller) -> FastAPI, and the module-level `app`
"""

import json

import httpx
import pytest
from fastapi.testclient import TestClient
from prometheus_client import CollectorRegistry

from fairtag_carbon.app import app as default_app
from fairtag_carbon.app import create_app
from fairtag_carbon.config import Settings
from fairtag_carbon.controller import CarbonController, classify

DUMMY_KEY = "dummy-key-for-tests"  # never a real Electricity Maps key
FIVE_MIN = 300
ZONES = {"zones": ("AT", "NO", "PL"), "zone_prices": {"AT": 0.20, "NO": 0.15, "PL": 0.10}}


# --------------------------------------------------------------------- fakes
class FakeClock:
    """Monotonic clock in seconds that only moves when the test says so."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeElectricityMaps:
    """Answers like GET /carbon-intensity/latest?zone=XX.

    Values per zone can be changed between checks. A zone with no value
    answers 500, like the API being down for that zone.
    """

    def __init__(self, values: dict | None = None) -> None:
        self.values = dict(values or {})
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        zone = request.url.params.get("zone")
        value = self.values.get(zone)
        if value is None:
            return httpx.Response(500, json={"error": "unavailable"})
        return httpx.Response(200, json={"zone": zone, "carbonIntensity": value})


class FakeScaler:
    """Records POST /scale and POST /move. Can be down, or answer 409 to /move."""

    def __init__(self, move_status: int = 200, down: bool = False) -> None:
        self.move_status = move_status
        self.down = down
        self.calls: list[tuple[str, dict, str | None]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("scaler down")
        body = json.loads(request.content)
        self.calls.append((request.url.path, body, request.headers.get("X-Scaler-Token")))
        if request.url.path == "/move":
            if self.move_status == 409:
                return httpx.Response(409, json={"detail": "previous rollout still in progress"})
            return httpx.Response(200, json={"deployment": body["deployment"], "zone": body["zone"], "changed": True})
        replicas = body["replicas"]
        return httpx.Response(200, json={"deployment": body["deployment"], "replicas": replicas, "changed": True})

    @property
    def scale_calls(self) -> list[int]:
        return [body["replicas"] for path, body, _ in self.calls if path == "/scale"]

    @property
    def move_calls(self) -> list[str]:
        return [body["zone"] for path, body, _ in self.calls if path == "/move"]


def make_controller(em=None, scaler=None, clock=None, **overrides):
    """A controller wired to fakes. Defaults: no start value, dummy key, scaler on."""
    values = {
        "scaler_url": "http://scaler:8000",
        "scaler_token": "tok",
        "simulated_intensity": None,
        "electricitymaps_api_key": DUMMY_KEY,
    }
    values.update(overrides)
    em = em or FakeElectricityMaps()
    scaler = scaler or FakeScaler()
    clock = clock or FakeClock()
    controller = CarbonController(
        Settings(**values),
        em_client=httpx.Client(transport=httpx.MockTransport(em.handler)),
        scaler_client=httpx.Client(transport=httpx.MockTransport(scaler.handler)),
        clock=clock,
        registry=CollectorRegistry(),
    )
    return controller, em, scaler


def run_checks(controller, clock, times: int) -> None:
    """Simulate `times` 5-minute readings."""
    for _ in range(times):
        clock.advance(FIVE_MIN)
        controller.check()


# ------------------------------------------------------------- 1. levels
@pytest.mark.parametrize(
    ("intensity", "level"),
    [(0, "GREEN"), (149.9, "GREEN"), (150, "AMBER"), (210, "AMBER"), (300, "AMBER"), (300.1, "RED"), (650, "RED")],
)
def test_levels_from_carbon_design(intensity, level):
    assert classify(intensity, green_below=150, red_above=300) == level


@pytest.mark.parametrize(("intensity", "level"), [(149, "GREEN"), (150, "AMBER"), (300, "AMBER"), (301, "RED")])
def test_boundary_readings_give_the_right_level_after_two_checks(intensity, level):
    clock = FakeClock()
    controller, _, _ = make_controller(em=FakeElectricityMaps({"AT": intensity}), clock=clock)
    run_checks(controller, clock, 2)
    assert controller.status()["level"] == level


def test_thresholds_come_from_env_vars():
    settings = Settings.from_env({"CARBON_GREEN_BELOW": "100", "CARBON_RED_ABOVE": "200"})
    assert (settings.green_below, settings.red_above) == (100.0, 200.0)

    clock = FakeClock()
    controller, _, _ = make_controller(em=FakeElectricityMaps({"AT": 250}), clock=clock, green_below=100, red_above=200)
    run_checks(controller, clock, 2)
    assert controller.status()["level"] == "RED"  # would be AMBER with 150/300


# ------------------------------------------------ 2. two readings in a row
def test_controller_starts_in_amber():
    controller, _, _ = make_controller()
    assert controller.status()["level"] == "AMBER"


def test_level_changes_only_after_two_readings_in_a_row():
    clock = FakeClock()
    controller, _, _ = make_controller(em=FakeElectricityMaps({"AT": 400}), clock=clock)
    run_checks(controller, clock, 1)
    assert controller.status()["level"] == "AMBER"
    run_checks(controller, clock, 1)
    assert controller.status()["level"] == "RED"


def test_readings_must_be_in_a_row():
    clock = FakeClock()
    em = FakeElectricityMaps({"AT": 400})
    controller, _, _ = make_controller(em=em, clock=clock)
    for value in (400, 200, 400):  # RED, AMBER, RED: never twice in a row
        em.values["AT"] = value
        run_checks(controller, clock, 1)
    assert controller.status()["level"] == "AMBER"


def test_green_after_two_green_readings():
    clock = FakeClock()
    controller, _, _ = make_controller(em=FakeElectricityMaps({"AT": 80}), clock=clock)
    run_checks(controller, clock, 2)
    assert controller.status()["level"] == "GREEN"


def test_number_of_readings_comes_from_config():
    clock = FakeClock()
    controller, _, _ = make_controller(em=FakeElectricityMaps({"AT": 400}), clock=clock, confirmations=3)
    run_checks(controller, clock, 2)
    assert controller.status()["level"] == "AMBER"
    run_checks(controller, clock, 1)
    assert controller.status()["level"] == "RED"


# ------------------------------------------- 3. signal source and fail-open
def test_reading_comes_from_electricity_maps():
    clock = FakeClock()
    em = FakeElectricityMaps({"AT": 120})
    controller, _, _ = make_controller(em=em, clock=clock)
    run_checks(controller, clock, 1)

    request = em.requests[0]
    assert request.url.path.endswith("/carbon-intensity/latest")
    assert request.url.params["zone"] == "AT"
    assert request.headers["auth-token"] == DUMMY_KEY
    status = controller.status()
    assert (status["intensity"], status["source"]) == (120, "electricitymaps")


def test_electricity_maps_down_uses_simulated_value():
    # ADR-017: Electricity Maps fails, but a simulated value is set -> use it.
    clock = FakeClock()
    controller, _, _ = make_controller(em=FakeElectricityMaps({}), clock=clock, simulated_intensity=400)
    run_checks(controller, clock, 2)
    status = controller.status()
    assert (status["level"], status["intensity"], status["source"]) == ("RED", 400, "simulated")


def test_without_api_key_electricity_maps_is_never_called():
    clock = FakeClock()
    em = FakeElectricityMaps({"AT": 80})
    controller, _, _ = make_controller(em=em, clock=clock, electricitymaps_api_key="", simulated_intensity=210)
    run_checks(controller, clock, 2)
    assert em.requests == []
    assert controller.status()["source"] == "simulated"


def test_no_value_at_all_means_amber_right_away():
    clock = FakeClock()
    em = FakeElectricityMaps({"AT": 80})
    controller, _, _ = make_controller(em=em, clock=clock)
    run_checks(controller, clock, 2)
    assert controller.status()["level"] == "GREEN"

    em.values["AT"] = None  # Electricity Maps down, and no simulated value
    run_checks(controller, clock, 1)
    status = controller.status()
    assert (status["level"], status["intensity"], status["source"]) == ("AMBER", None, "none")


# ------------------------------------------------------------ 4. endpoints
def client_for(controller) -> TestClient:
    return TestClient(create_app(controller))


@pytest.mark.parametrize(("intensity", "tier"), [(80, "large"), (210, "small"), (400, "small")])
def test_tier(intensity, tier):
    controller, _, _ = make_controller()
    client = client_for(controller)
    client.post("/carbon/simulate", json={"intensity": intensity})
    assert client.get("/carbon/tier").json() == {"tier": tier}


@pytest.mark.parametrize(("intensity", "allowed"), [(80, True), (210, False), (400, False)])
def test_queue_allowed_only_in_green(intensity, allowed):
    # The 24 h rule is checked by the Report CronJob, not here.
    controller, _, _ = make_controller()
    client = client_for(controller)
    client.post("/carbon/simulate", json={"intensity": intensity})
    body = client.get("/carbon/queue-allowed").json()
    assert body["allowed"] is allowed
    assert "level" in body["reason"]


def test_status_fields():
    controller, _, _ = make_controller()
    body = client_for(controller).get("/carbon/status").json()
    assert set(body) >= {"level", "intensity", "zone", "source", "since"}
    assert body["zone"] == "AT"


def test_health():
    controller, _, _ = make_controller()
    assert client_for(controller).get("/health").json()["status"] == "ok"


def test_module_level_app_starts_from_env():
    # The Dockerfile runs `uvicorn fairtag_carbon.app:app`.
    assert TestClient(default_app).get("/health").status_code == 200


def test_metrics_keep_placeholder_names_and_count_zone_switches():
    controller, _, _ = make_controller()
    client = client_for(controller)
    client.post("/carbon/simulate", json={"intensity": 210})
    text = client.get("/metrics").text
    assert "carbon_intensity_gco2_per_kwh 210.0" in text
    assert "carbon_level 1.0" in text  # 0 = GREEN, 1 = AMBER, 2 = RED
    assert "carbon_zone_switches_total 0.0" in text


# ------------------------------------------------------------ 5. simulate
def test_simulate_without_zone_uses_at():
    controller, _, _ = make_controller()
    body = client_for(controller).post("/carbon/simulate", json={"intensity": 250}).json()
    assert (body["zone"], body["intensity"], body["source"]) == ("AT", 250, "simulated")


def test_simulate_without_zone_uses_the_zone_llm_large_is_in():
    controller, em, _, clock = zone_controller()
    em.values.update({"AT": 300, "NO": 100, "PL": 600})
    run_checks(controller, clock, 2)  # llm-large moves to NO
    body = controller.simulate(400)
    assert (body["zone"], body["intensity"], body["level"]) == ("NO", 400, "RED")


def test_simulated_value_applies_right_away():
    controller, _, scaler = make_controller()
    body = client_for(controller).post("/carbon/simulate", json={"intensity": 400}).json()
    assert body["level"] == "RED"  # no waiting for a second reading
    assert scaler.scale_calls == [0]


def test_simulate_with_zone_sets_that_zone():
    clock = FakeClock()
    controller, _, scaler = make_controller(clock=clock, electricitymaps_api_key="", simulated_intensity=200, **ZONES)
    client = client_for(controller)
    resp = client.post("/carbon/simulate", json={"zone": "NO", "intensity": 80})
    assert resp.status_code == 200
    assert client.get("/carbon/status").json()["zone"] == "AT"  # llm-large has not moved yet

    run_checks(controller, clock, 2)  # NO is now 120 better, two checks in a row
    assert scaler.move_calls == ["NO"]


@pytest.mark.parametrize(
    "payload",
    [{"intensity": -1}, {"zone": "XX", "intensity": 80}, {"zone": "NO", "intensity": 80}],
)
def test_simulate_rejects_bad_input(payload):
    # Zone switching is off here, so only AT is allowed (NO is refused too).
    controller, _, _ = make_controller()
    assert client_for(controller).post("/carbon/simulate", json=payload).status_code == 422


# ---------------------------------------------------- 6. scaler on / off
def test_scale_to_0_on_red_and_1_otherwise_only_on_change():
    clock = FakeClock()
    em = FakeElectricityMaps({"AT": 400})
    controller, _, scaler = make_controller(em=em, clock=clock)
    run_checks(controller, clock, 3)  # first check: replicas not known yet (start); then RED once, stays RED
    assert scaler.scale_calls == [1, 0]

    em.values["AT"] = 210
    run_checks(controller, clock, 2)  # RED -> AMBER
    em.values["AT"] = 80
    run_checks(controller, clock, 2)  # AMBER -> GREEN
    assert scaler.scale_calls == [1, 0, 1, 1]


def test_failed_scale_call_is_repeated_at_the_next_check():
    """Review 01.12., Jessica 1: the scaler pod restarts just when the grid turns RED."""
    clock = FakeClock()
    scaler = FakeScaler(down=True)
    controller, _, _ = make_controller(em=FakeElectricityMaps({"AT": 400}), scaler=scaler, clock=clock)
    run_checks(controller, clock, 2)  # RED, but the scaler is down
    assert controller.level == "RED" and scaler.scale_calls == []

    scaler.down = False
    run_checks(controller, clock, 1)  # still RED, no level change: asked again anyway
    assert scaler.scale_calls == [0]
    run_checks(controller, clock, 2)  # accepted: no more calls while nothing changes
    assert scaler.scale_calls == [0]


def test_restarted_controller_switches_llm_large_back_on():
    """Review 01.12., Jessica 1: llm-large is at 0 after RED, the controller restarts at AMBER and the
    grid stays AMBER, so there is no level change. The first check still asks for 1 replica."""
    clock = FakeClock()
    controller, _, scaler = make_controller(em=FakeElectricityMaps({"AT": 210}), clock=clock)
    run_checks(controller, clock, 3)
    assert controller.level == "AMBER"
    assert scaler.scale_calls == [1]


def test_refused_scale_call_is_repeated():
    class RefusingScaler(FakeScaler):
        def handler(self, request):
            response = super().handler(request)
            return httpx.Response(503, json={"detail": "kubernetes not reachable"}) if self.refuse else response

    clock = FakeClock()
    scaler = RefusingScaler()
    scaler.refuse = True
    controller, _, _ = make_controller(em=FakeElectricityMaps({"AT": 210}), scaler=scaler, clock=clock)
    run_checks(controller, clock, 2)
    assert scaler.scale_calls == [1, 1]
    scaler.refuse = False
    run_checks(controller, clock, 2)
    assert scaler.scale_calls == [1, 1, 1]


def test_scale_request_format():
    controller, _, scaler = make_controller()
    controller.simulate(400)
    path, body, token = scaler.calls[0]
    assert path == "/scale"
    assert (body["deployment"], body["replicas"]) == ("llm-large", 0)
    assert token == "tok"


def test_scaler_down_controller_keeps_working():
    clock = FakeClock()
    controller, _, _ = make_controller(em=FakeElectricityMaps({"AT": 400}), scaler=FakeScaler(down=True), clock=clock)
    run_checks(controller, clock, 2)  # must not raise
    client = client_for(controller)
    assert client.get("/carbon/status").json()["level"] == "RED"
    assert client.post("/carbon/simulate", json={"intensity": 80}).status_code == 200


def test_no_scaler_url_means_no_scaler_calls():
    controller, _, scaler = make_controller(scaler_url="")
    controller.simulate(400)
    assert scaler.calls == []


# ---------------------------------------------------------- 7. zone switch
def zone_controller(scaler=None, **overrides):
    clock = FakeClock()
    em = FakeElectricityMaps()
    controller, em, scaler = make_controller(em=em, scaler=scaler, clock=clock, **{**ZONES, **overrides})
    return controller, em, scaler, clock


def test_example_table_from_carbon_design():
    controller, em, scaler, clock = zone_controller()
    rows = [  # AT, NO, PL, expected zone after this check
        (180, 220, 650, "AT"),  # AT is the greenest
        (190, 90, 640, "AT"),  # NO is 100 better, first check
        (185, 85, 630, "NO"),  # second check -> switch to NO
        (120, 95, 600, "NO"),  # AT is 25 worse than NO, so we stay
    ]
    for at, no, pl, expected in rows:
        em.values.update({"AT": at, "NO": no, "PL": pl})
        run_checks(controller, clock, 1)
        assert controller.status()["zone"] == expected
    assert scaler.move_calls == ["NO"]


def test_lowest_co2_wins():
    controller, em, scaler, clock = zone_controller()
    em.values.update({"AT": 300, "NO": 100, "PL": 200})
    run_checks(controller, clock, 2)
    assert scaler.move_calls == ["NO"]


def test_price_breaks_the_tie_when_less_than_50_apart():
    controller, em, scaler, clock = zone_controller()
    em.values.update({"AT": 300, "NO": 100, "PL": 130})  # PL only 30 worse, but cheaper
    run_checks(controller, clock, 2)
    assert scaler.move_calls == ["PL"]


def test_no_move_if_less_than_50_better():
    controller, em, scaler, clock = zone_controller()
    em.values.update({"AT": 160, "NO": 120, "PL": 600})  # NO only 40 better
    run_checks(controller, clock, 3)
    assert scaler.move_calls == []


def test_move_if_exactly_50_better():
    controller, em, scaler, clock = zone_controller()
    em.values.update({"AT": 170, "NO": 120, "PL": 600})
    run_checks(controller, clock, 2)
    assert scaler.move_calls == ["NO"]


def test_move_needs_two_checks_in_a_row():
    controller, em, scaler, clock = zone_controller()
    for no in (90, 220, 90):  # better, not better, better
        em.values.update({"AT": 190, "NO": no, "PL": 600})
        run_checks(controller, clock, 1)
    assert scaler.move_calls == []


def test_at_most_one_move_per_15_minutes():
    controller, em, scaler, clock = zone_controller()
    em.values.update({"AT": 300, "NO": 100, "PL": 600})
    run_checks(controller, clock, 2)  # move to NO at minute 10
    assert scaler.move_calls == ["NO"]

    em.values.update({"AT": 20, "NO": 300})
    run_checks(controller, clock, 2)  # AT confirmed at minute 20, but only 10 min since the move
    assert scaler.move_calls == ["NO"]
    run_checks(controller, clock, 1)  # minute 25: 15 min have passed
    assert scaler.move_calls == ["NO", "AT"]


def test_move_request_format_and_counter():
    controller, em, scaler, clock = zone_controller()
    em.values.update({"AT": 300, "NO": 100, "PL": 600})
    run_checks(controller, clock, 2)

    # The move is followed by /scale, because NO's GREEN level is used right away.
    path, body, token = next(call for call in scaler.calls if call[0] == "/move")
    assert (body["deployment"], body["zone"]) == ("llm-large", "NO")
    assert token == "tok"
    assert "carbon_zone_switches_total 1.0" in client_for(controller).get("/metrics").text


def test_scaler_busy_409_retries_at_next_check():
    busy = FakeScaler(move_status=409)
    controller, em, scaler, clock = zone_controller(scaler=busy)
    em.values.update({"AT": 300, "NO": 100, "PL": 600})
    run_checks(controller, clock, 2)
    assert scaler.move_calls == ["NO"]  # tried once ...
    assert controller.status()["zone"] == "AT"  # ... but refused, so not moved

    scaler.move_status = 200
    run_checks(controller, clock, 1)  # tries again right away, no new 2-check wait
    assert scaler.move_calls == ["NO", "NO"]
    assert controller.status()["zone"] == "NO"


def test_level_follows_the_zone_llm_large_runs_in():
    controller, em, _, clock = zone_controller()
    em.values.update({"AT": 300, "NO": 85, "PL": 600})
    run_checks(controller, clock, 3)  # move to NO, then read NO
    assert controller.status()["intensity"] == 85


def test_level_uses_new_zones_confirmed_level_right_after_the_move():
    controller, em, _, clock = zone_controller()
    em.values.update({"AT": 300, "NO": 85, "PL": 600})  # AT is AMBER, NO is GREEN
    run_checks(controller, clock, 2)  # second check -> move to NO
    status = controller.status()
    assert status["zone"] == "NO"
    assert (status["level"], status["intensity"]) == ("GREEN", 85)


def test_level_does_not_jump_after_a_move_on_one_reading_of_the_new_zone():
    controller, em, _, clock = zone_controller()
    em.values.update({"AT": 300, "NO": 200, "PL": 600})  # NO is AMBER
    run_checks(controller, clock, 1)
    em.values["NO"] = 140  # NO turns GREEN in the move check: only one GREEN reading
    run_checks(controller, clock, 1)
    status = controller.status()
    assert (status["zone"], status["intensity"], status["level"]) == ("NO", 140, "AMBER")

    run_checks(controller, clock, 1)  # second GREEN reading in NO
    assert controller.status()["level"] == "GREEN"


def test_red_on_old_zone_and_move_in_the_same_check_make_one_scale_call():
    controller, em, scaler, clock = zone_controller()
    em.values.update({"AT": 400, "NO": 100, "PL": 600})  # AT RED, NO GREEN, both twice
    run_checks(controller, clock, 2)
    assert [(path, body.get("zone", body.get("replicas"))) for path, body, _ in scaler.calls] == [
        ("/scale", 1),  # first check: replicas not known yet
        ("/move", "NO"),
        ("/scale", 1),
    ]
    assert controller.status()["level"] == "GREEN"


def test_move_to_a_zone_with_the_same_level_makes_no_scale_call():
    controller, em, scaler, clock = zone_controller()
    em.values.update({"AT": 400, "NO": 400, "PL": 600})
    run_checks(controller, clock, 2)  # RED in AT, no move (same value)
    em.values["AT"] = 460  # NO is now 60 better, still RED
    run_checks(controller, clock, 2)
    assert [path for path, _, _ in scaler.calls] == ["/scale", "/scale", "/move"]  # start, RED, move
    assert (controller.status()["zone"], controller.level) == ("NO", "RED")


def test_refused_move_keeps_level_and_intensity_of_the_old_zone():
    controller, em, scaler, clock = zone_controller(scaler=FakeScaler(move_status=409))
    em.values.update({"AT": 300, "NO": 85, "PL": 600})
    run_checks(controller, clock, 2)
    status = controller.status()
    assert scaler.move_calls == ["NO"]
    assert (status["zone"], status["intensity"], status["level"]) == ("AT", 300, "AMBER")
    assert scaler.scale_calls == [1]  # only the first check (replicas not known yet), no level change


def test_electricity_maps_down_for_one_zone_uses_its_simulated_value():
    controller, em, scaler, clock = zone_controller(simulated_intensity=80)
    em.values.update({"AT": 300, "NO": None, "PL": 600})  # NO fails -> simulated 80
    run_checks(controller, clock, 2)
    assert scaler.move_calls == ["NO"]


def test_only_configured_zones_are_asked():
    controller, em, _, clock = zone_controller(zones=("AT", "NO"))
    em.values.update({"AT": 200, "NO": 200, "PL": 10})
    run_checks(controller, clock, 2)
    assert {r.url.params["zone"] for r in em.requests} == {"AT", "NO"}


def test_metrics_show_the_intensity_of_every_zone_at_each_check():
    controller, em, _, clock = zone_controller()
    em.values.update({"AT": 180, "NO": 90, "PL": None})  # PL down, no simulated value
    run_checks(controller, clock, 1)
    text = client_for(controller).get("/metrics").text
    assert 'carbon_zone_intensity_gco2_per_kwh{zone="AT"} 180.0' in text
    assert 'carbon_zone_intensity_gco2_per_kwh{zone="NO"} 90.0' in text
    assert 'carbon_zone_intensity_gco2_per_kwh{zone="PL"} NaN' in text
    assert "carbon_intensity_gco2_per_kwh 180.0" in text  # still the zone llm-large is in


def test_simulate_shows_the_zone_intensity_right_away():
    controller, _, _, _ = zone_controller()
    client = client_for(controller)
    client.post("/carbon/simulate", json={"zone": "NO", "intensity": 80})
    assert 'carbon_zone_intensity_gco2_per_kwh{zone="NO"} 80.0' in client.get("/metrics").text


def test_no_zone_switch_when_zones_are_off():
    clock = FakeClock()
    em = FakeElectricityMaps({"AT": 400, "NO": 10})
    controller, _, scaler = make_controller(em=em, clock=clock)
    run_checks(controller, clock, 3)
    assert scaler.move_calls == []


# -------------------------------------------------------------- 8. config
def test_settings_defaults():
    s = Settings.from_env({})
    assert (s.green_below, s.red_above, s.confirmations) == (150.0, 300.0, 2)
    assert (s.poll_interval_s, s.zone_min_advantage, s.zone_cooldown_s) == (300, 50.0, 900)
    assert (s.initial_zone, s.zones, s.electricitymaps_api_key) == ("AT", (), "")
    assert s.simulated_intensity == 200.0  # same default as the placeholder


def test_settings_zones_and_prices_from_config():
    s = Settings.from_env(
        {
            "FAIRTAG_ZONES": "AT,NO,PL",
            "FAIRTAG_INITIAL_ZONE": "NO",
            "CARBON_ZONE_PRICES": "AT:0.20,NO:0.15,PL:0.10",
            "CARBON_ZONE_MIN_ADVANTAGE": "60",
            "CARBON_ZONE_COOLDOWN_S": "600",
            "CARBON_CONFIRMATIONS": "3",
            "CARBON_POLL_INTERVAL_S": "30",
            "CARBON_SIMULATED_INTENSITY": "",
            "ELECTRICITYMAPS_API_KEY": DUMMY_KEY,
            "SCALER_URL": "http://scaler:8000",
            "SCALER_TOKEN": "tok",
        }
    )
    assert s.zones == ("AT", "NO", "PL")
    assert s.initial_zone == "NO"
    assert s.zone_prices == {"AT": 0.20, "NO": 0.15, "PL": 0.10}
    assert (s.zone_min_advantage, s.zone_cooldown_s, s.confirmations, s.poll_interval_s) == (60.0, 600, 3, 30)
    assert s.simulated_intensity is None  # empty = no start value
    assert (s.electricitymaps_api_key, s.scaler_url, s.scaler_token) == (DUMMY_KEY, "http://scaler:8000", "tok")
