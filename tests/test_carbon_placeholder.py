import json

import httpx
import pytest
from fastapi.testclient import TestClient

from fairtag_carbon import app as carbon
from fairtag_carbon.app import app, classify

client = TestClient(app)


@pytest.mark.parametrize(
    ("intensity", "level"),
    [(50, "GREEN"), (149.9, "GREEN"), (150, "AMBER"), (300, "AMBER"), (300.1, "RED"), (450, "RED")],
)
def test_classify_thresholds_from_carbon_design(intensity, level):
    assert classify(intensity) == level


def test_simulate_red_then_green_changes_tier_and_queue():
    client.post("/carbon/simulate", json={"intensity": 400})
    assert client.get("/carbon/status").json()["level"] == "RED"
    assert client.get("/carbon/tier").json() == {"tier": "small"}
    assert client.get("/carbon/queue-allowed").json()["allowed"] is False

    client.post("/carbon/simulate", json={"intensity": 80})
    assert client.get("/carbon/tier").json() == {"tier": "large"}
    assert client.get("/carbon/queue-allowed").json()["allowed"] is True


def test_simulate_rejects_negative_intensity():
    assert client.post("/carbon/simulate", json={"intensity": -1}).status_code == 422


def _mock_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


@pytest.mark.parametrize(("level", "replicas"), [("RED", 0), ("AMBER", 1), ("GREEN", 1)])
def test_request_scaling_sends_replicas_for_level(level, replicas, monkeypatch):
    monkeypatch.setattr(carbon, "SCALER_TOKEN", "tok")
    seen = {}

    def handler(req):
        seen["body"] = json.loads(req.content)
        seen["token"] = req.headers.get("X-Scaler-Token")
        return httpx.Response(200, json={"changed": True})

    assert carbon.request_scaling(level, "http://scaler:8000", _mock_client(handler)) == {"changed": True}
    assert seen["body"] == {"deployment": "llm-large", "replicas": replicas, "reason": f"level {level}"}
    assert seen["token"] == "tok"


def test_request_scaling_disabled_without_url():
    assert carbon.request_scaling("RED", "") is None


def test_request_scaling_never_raises_when_scaler_down():
    def boom(req):
        raise httpx.ConnectError("down")

    result = carbon.request_scaling("RED", "http://scaler:8000", _mock_client(boom))
    assert "error" in result


def test_simulate_reports_scaling_result():
    # SCALER_URL is empty in tests -> no scaling call, but the field is present
    assert client.post("/carbon/simulate", json={"intensity": 400}).json()["scaling"] is None


def test_health_and_metrics():
    assert client.get("/health").json()["status"] == "ok"
    client.post("/carbon/simulate", json={"intensity": 210})
    text = client.get("/metrics").text
    assert "carbon_intensity_gco2_per_kwh 210.0" in text
    assert "carbon_level 1.0" in text
