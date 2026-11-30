"""API routes: health, metrics, API-key auth and the audit routes.

The orchestrator is a small fake: these tests check auth, status codes and
JSON only. The real orchestrator logic is tested in test_orchestrator.py.
"""

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from fairtag.api import ApiKeyError, app, get_api_keys, get_orchestrator, parse_api_keys
from fairtag.config import get_settings
from fairtag.domain import AuditRecord, AuditStatus, ModelTier
from fairtag.orchestrator import AuditNotFound, BrandNotFound, ReportView
from fairtag.scoring import ScoringError

client = TestClient(app)

BRAND = "demo-basics"
KEY = "test-key"
AUTH = {"X-API-Key": KEY}


# ------------------------------------------------------------------ helpers


def audit(status: AuditStatus = AuditStatus.COMPLETE, brand_id: str = BRAND) -> AuditRecord:
    return AuditRecord(
        audit_id="a1",
        brand_id=brand_id,
        catalogue_version="v1",
        status=status,
        created_at=datetime(2026, 11, 25, 16, 0, tzinfo=UTC),
        model_tier=ModelTier.LARGE if status == AuditStatus.COMPLETE else ModelTier.SMALL,
        result={"score": 82.39},
        report={"summary": "ok"} if status == AuditStatus.COMPLETE else None,
    )


class FakeOrchestrator:
    """Answers with one stored audit, or raises the given error; records the brand it was asked for."""

    def __init__(self, record: AuditRecord | None = None, error: Exception | None = None):
        self.record = record or audit()
        self.error = error
        self.brands: list[str] = []

    def _answer(self, brand_id: str) -> AuditRecord:
        self.brands.append(brand_id)
        if self.error is not None:
            raise self.error
        return self.record

    def analyse_brand(self, brand_id: str) -> AuditRecord:
        return self._answer(brand_id)

    def get_audit(self, audit_id: str, brand_id: str) -> AuditRecord:
        return self._answer(brand_id)

    def get_report(self, audit_id: str, brand_id: str) -> ReportView:
        a = self._answer(brand_id)
        if a.status == AuditStatus.REPORT_PENDING:
            return ReportView(a.audit_id, a.status, waiting_s=5400)
        return ReportView(a.audit_id, a.status, report=a.report)


@pytest.fixture
def orchestrator():
    """Installs a fake orchestrator and one API key for BRAND; tests may replace the fake's record or error."""
    fake = FakeOrchestrator()
    app.dependency_overrides[get_orchestrator] = lambda: fake
    app.dependency_overrides[get_api_keys] = lambda: {KEY: BRAND}
    yield fake
    app.dependency_overrides.clear()


# ------------------------------------------------------------------ health, metrics, settings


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


def test_metrics_label_audit_routes_by_template_not_by_id(orchestrator):
    client.get("/audits/some-id-123", headers=AUTH)
    client.get("/no/such/page")
    text = client.get("/metrics").text
    assert 'path="/audits/{audit_id}"' in text
    assert 'path="unmatched"' in text
    assert "some-id-123" not in text and "/no/such/page" not in text


def test_settings_read_from_environment(monkeypatch):
    monkeypatch.setenv("APP_VERSION", "9.9.9")
    monkeypatch.setenv("CARBON_URL", "http://carbon:8000")
    monkeypatch.setenv("HTTP_TIMEOUT_S", "2.5")
    s = get_settings()
    assert s.app_version == "9.9.9"
    assert s.carbon_url == "http://carbon:8000"
    assert s.http_timeout_s == 2.5


# ------------------------------------------------------------------ auth


def test_api_keys_are_parsed_into_key_to_brand():
    assert parse_api_keys(" k1:brand-a , k2:brand-b,") == {"k1": "brand-a", "k2": "brand-b"}


def test_no_api_keys_configured_means_no_keys():
    assert parse_api_keys("") == {}


@pytest.mark.parametrize(
    "raw", ["secret", "secret:", ":brand", "k1:a,k1:b"], ids=["no brand", "empty brand", "empty key", "repeated key"]
)
def test_invalid_api_keys_raise_without_showing_the_key(raw):
    with pytest.raises(ApiKeyError) as exc:
        parse_api_keys(raw)
    assert "secret" not in str(exc.value) and "k1" not in str(exc.value)


@pytest.mark.parametrize(
    "headers", [{}, {"X-API-Key": "wrong"}, {"X-API-Key": "tëst".encode()}], ids=["missing", "unknown", "non-ascii"]
)
@pytest.mark.parametrize(("method", "path"), [("post", "/audits"), ("get", "/audits/a1"), ("get", "/audits/a1/report")])
def test_audit_routes_need_a_known_api_key(orchestrator, headers, method, path):
    resp = client.request(method, path, headers=headers)
    assert resp.status_code == 401
    assert orchestrator.brands == []


def test_brand_comes_from_the_api_key(orchestrator):
    client.post("/audits", headers=AUTH)
    assert orchestrator.brands == [BRAND]


def test_audit_routes_answer_503_until_the_reports_db_is_connected():
    app.dependency_overrides[get_api_keys] = lambda: {KEY: BRAND}
    try:
        resp = client.post("/audits", headers=AUTH)  # the real build_orchestrator() still returns None
    finally:
        app.dependency_overrides.clear()
    assert resp.status_code == 503


# ------------------------------------------------------------------ POST /audits


def test_post_audit_on_green_answers_200_with_the_full_report(orchestrator):
    resp = client.post("/audits", headers=AUTH)
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "complete"
    assert body["result"]["score"] == pytest.approx(82.39)
    assert body["report"] == {"summary": "ok"}
    assert body["created_at"] == "2026-11-25T16:00:00+00:00"


def test_post_audit_on_amber_answers_202_with_report_null(orchestrator):
    orchestrator.record = audit(AuditStatus.REPORT_PENDING)
    resp = client.post("/audits", headers=AUTH)
    assert resp.status_code == 202
    assert resp.json()["status"] == "report_pending"
    assert resp.json()["report"] is None


@pytest.mark.parametrize(
    ("error", "code"),
    [(BrandNotFound("no catalogue"), 404), (ScoringError("price must be positive"), 422)],
    ids=["no catalogue", "cannot be scored"],
)
def test_post_audit_maps_orchestrator_errors(orchestrator, error, code):
    orchestrator.error = error
    resp = client.post("/audits", headers=AUTH)
    assert resp.status_code == code
    assert str(error) in resp.json()["detail"]


# ------------------------------------------------------------------ GET /audits/{id} and /report


def test_get_audit_answers_without_the_full_report(orchestrator):
    resp = client.get("/audits/a1", headers=AUTH)
    assert resp.status_code == 200
    assert resp.json()["audit_id"] == "a1"
    assert "report" not in resp.json()


@pytest.mark.parametrize("path", ["/audits/a1", "/audits/a1/report"])
def test_unknown_or_foreign_audit_answers_404(orchestrator, path):
    orchestrator.error = AuditNotFound("no audit 'a1' for brand 'demo-basics'")
    assert client.get(path, headers=AUTH).status_code == 404


def test_get_report_answers_200_with_the_report(orchestrator):
    resp = client.get("/audits/a1/report", headers=AUTH)
    assert resp.status_code == 200
    assert resp.json() == {"audit_id": "a1", "status": "complete", "report": {"summary": "ok"}}


def test_get_report_of_pending_audit_answers_202_with_the_waiting_time(orchestrator):
    orchestrator.record = audit(AuditStatus.REPORT_PENDING)
    resp = client.get("/audits/a1/report", headers=AUTH)
    assert resp.status_code == 202
    assert resp.json() == {"audit_id": "a1", "status": "report_pending", "waiting_s": 5400}
