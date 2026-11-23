from fastapi.testclient import TestClient

from fairtag.api import app
from fairtag.config import get_settings

client = TestClient(app)


def test_health_reports_status_and_version():
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["version"] == get_settings().app_version


def test_metrics_exposes_request_counter_and_latency():
    client.get("/health")
    resp = client.get("/metrics")
    assert resp.status_code == 200
    assert "fairtag_http_requests_total" in resp.text
    assert "fairtag_http_request_duration_seconds" in resp.text


def test_settings_read_from_environment(monkeypatch):
    monkeypatch.setenv("APP_VERSION", "9.9.9")
    monkeypatch.setenv("CARBON_URL", "http://carbon:8000")
    monkeypatch.setenv("HTTP_TIMEOUT_S", "2.5")
    s = get_settings()
    assert s.app_version == "9.9.9"
    assert s.carbon_url == "http://carbon:8000"
    assert s.http_timeout_s == 2.5
