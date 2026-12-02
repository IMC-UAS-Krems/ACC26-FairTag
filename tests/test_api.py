"""API routes: health, metrics, API-key auth and the audit routes.

The orchestrator is a small fake: these tests check auth, status codes and
JSON only. The real orchestrator logic is tested in test_orchestrator.py.
"""

import logging
from datetime import UTC, datetime
from types import SimpleNamespace

import psycopg
import pytest
from conftest import FakeStore, hours_ago
from conftest import audit as queued
from fastapi import HTTPException
from fastapi.testclient import TestClient

from fairtag import api
from fairtag.api import ApiKeyError, app, get_api_keys, get_orchestrator, parse_api_keys
from fairtag.config import get_settings
from fairtag.domain import AuditRecord, AuditStatus, BrandInfo, ModelTier
from fairtag.orchestrator import AuditNotFound, AuditRunning, BrandNotFound, ReportFailed, ReportView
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
    """Answers with one stored audit, or raises the given error; records the brands it was asked for."""

    def __init__(self, record: AuditRecord | None = None, error: Exception | None = None):
        self.record = record or audit()
        self.error = error
        self.asked: list[str] = []

    def _answer(self, brand_id: str) -> AuditRecord:
        self.asked.append(brand_id)
        if self.error is not None:
            raise self.error
        return self.record

    def analyse_brand(self, brand_id: str) -> AuditRecord:
        return self._answer(brand_id)

    def get_audit(self, audit_id: str, brand_id: str) -> AuditRecord:
        return self._answer(brand_id)

    def brands(self, brand_id: str) -> list[BrandInfo]:
        self.asked.append(brand_id)
        return [BrandInfo(brand_id, "v1", 10, datetime(2026, 11, 25, 9, 0, tzinfo=UTC))]

    def list_audits(self, brand_id: str) -> list[AuditRecord]:
        return [self._answer(brand_id)]

    def get_report(self, audit_id: str, brand_id: str) -> ReportView:
        a = self._answer(brand_id)
        if a.status == AuditStatus.FAILED:
            raise ReportFailed("the report of audit 'a1' failed several times and is not retried")
        if a.status == AuditStatus.REPORT_PENDING:
            return ReportView(a.audit_id, a.status, waiting_s=5400)
        return ReportView(a.audit_id, a.status, report=a.report)


@pytest.fixture(autouse=True)
def no_database(monkeypatch):
    """No test may reach a real database: one may be port-forwarded on the developer's laptop."""

    def unreachable():
        raise OSError("no database in the unit tests")

    monkeypatch.setattr(api, "_orchestrator", unreachable)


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


def test_metrics_sets_the_report_queue_gauges_from_the_reports_db(monkeypatch):
    store = FakeStore([queued("q1", created_at=hours_ago(30)), queued("q2", created_at=hours_ago(1))])
    monkeypatch.setattr(api, "_orchestrator", lambda: SimpleNamespace(reports=store))
    text = client.get("/metrics").text
    assert "fairtag_pending_reports 2.0" in text
    assert store.stats_calls == 1


class UnreachableStore(FakeStore):
    def pending_stats(self, now: datetime) -> tuple[int, float]:
        raise OSError("connection refused")


def test_metrics_still_answer_when_the_reports_db_fails(monkeypatch, caplog):
    monkeypatch.setattr(api, "_orchestrator", lambda: SimpleNamespace(reports=UnreachableStore([])))
    with caplog.at_level(logging.ERROR, logger="fairtag.api"):
        resp = client.get("/metrics")
    assert resp.status_code == 200
    assert "fairtag_http_requests_total" in resp.text
    assert "report-queue metrics not updated" in caplog.text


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
@pytest.mark.parametrize(
    ("method", "path"),
    [("get", "/brands"), ("post", "/audits"), ("get", "/audits"), ("get", "/audits/a1"), ("get", "/audits/a1/report")],
)
def test_audit_routes_need_a_known_api_key(orchestrator, headers, method, path):
    resp = client.request(method, path, headers=headers)
    assert resp.status_code == 401
    assert orchestrator.asked == []


def test_brand_comes_from_the_api_key(orchestrator):
    client.post("/audits", headers=AUTH)
    assert orchestrator.asked == [BRAND]


def test_audit_routes_answer_503_while_the_database_is_unreachable(caplog):
    app.dependency_overrides[get_api_keys] = lambda: {KEY: BRAND}
    try:
        with caplog.at_level(logging.ERROR, logger="fairtag.api"):
            resp = client.post("/audits", headers=AUTH)  # no_database: building the orchestrator fails
    finally:
        app.dependency_overrides.clear()
    assert resp.status_code == 503
    assert "orchestrator not available" in caplog.text


@pytest.mark.parametrize(("method", "path"), [("post", "/audits"), ("get", "/audits/a1"), ("get", "/audits/a1/report")])
def test_database_lost_after_startup_answers_503_not_500(orchestrator, method, path):
    orchestrator.error = psycopg.OperationalError("server closed the connection unexpectedly")
    resp = client.request(method, path, headers=AUTH)
    assert resp.status_code == 503
    assert "try again" in resp.json()["detail"]


def test_orchestrator_is_built_once_and_retried_after_an_error(monkeypatch):
    built = []

    def build(settings):
        built.append(settings)
        if len(built) == 1:
            raise OSError("database starting")
        return "orchestrator"

    monkeypatch.undo()  # the real _orchestrator (with its cache), not no_database's stub
    monkeypatch.setattr(api, "build_orchestrator", build)
    api._orchestrator.cache_clear()
    try:
        with pytest.raises(HTTPException):
            api.get_orchestrator()
        assert api.get_orchestrator() == "orchestrator"
        assert api.get_orchestrator() == "orchestrator"
    finally:
        api._orchestrator.cache_clear()
    assert len(built) == 2


# ------------------------------------------------------------------ GET /brands and GET /audits


def test_get_brands_answers_the_keys_brand_in_the_frontends_format(orchestrator):
    resp = client.get("/brands", headers=AUTH)
    assert resp.status_code == 200
    assert resp.json() == [
        {
            "brand_id": BRAND,
            "name": BRAND,
            "product_count": 10,
            "catalogue_version": "v1",
            "imported_at": "2026-11-25T09:00:00+00:00",
        }
    ]


def test_get_audits_answers_short_entries_of_the_keys_brand(orchestrator):
    resp = client.get("/audits", headers=AUTH)
    assert resp.status_code == 200
    assert resp.json() == [
        {
            "audit_id": "a1",
            "created_at": "2026-11-25T16:00:00+00:00",
            "status": "complete",
            "score": 82.39,
            "model_tier": "large",
        }
    ]
    assert orchestrator.asked == [BRAND]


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


def test_post_audit_while_the_same_catalogue_is_matched_answers_202_running(orchestrator):
    orchestrator.error = AuditRunning("an audit of brand 'demo-basics' is running, try again shortly")
    resp = client.post("/audits", headers=AUTH)
    assert resp.status_code == 202
    assert resp.json()["status"] == "running"
    assert resp.headers["Retry-After"] == "30"


def test_post_audit_of_failed_report_answers_200_with_the_score(orchestrator):
    orchestrator.record = audit(AuditStatus.FAILED)
    resp = client.post("/audits", headers=AUTH)
    assert resp.status_code == 200  # not 202: nothing is pending any more
    assert resp.json()["status"] == "failed"
    assert resp.json()["result"]["score"] == pytest.approx(82.39)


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


def test_get_report_of_failed_audit_answers_409_with_a_message(orchestrator):
    orchestrator.record = audit(AuditStatus.FAILED)
    resp = client.get("/audits/a1/report", headers=AUTH)
    assert resp.status_code == 409
    assert "not retried" in resp.json()["detail"]


def test_get_report_of_pending_audit_answers_202_with_the_waiting_time(orchestrator):
    orchestrator.record = audit(AuditStatus.REPORT_PENDING)
    resp = client.get("/audits/a1/report", headers=AUTH)
    assert resp.status_code == 202
    assert resp.json() == {"audit_id": "a1", "status": "report_pending", "waiting_s": 5400}


# ------------------------------------------------------------------ live logs


def test_every_response_carries_a_request_id():
    assert client.get("/health").headers["X-Request-ID"]


def test_the_callers_request_id_is_sent_back(orchestrator):
    resp = client.post("/audits", headers={**AUTH, "X-Request-ID": "demo-42"})
    assert resp.headers["X-Request-ID"] == "demo-42"


def test_audit_requests_log_a_start_and_an_end_line_with_status_and_brand(orchestrator, caplog):
    with caplog.at_level(logging.INFO, logger="fairtag.api"):
        client.post("/audits", headers=AUTH)
    messages = [r.getMessage() for r in caplog.records if r.name == "fairtag.api"]
    assert "POST /audits started" in messages
    assert any(m.startswith("POST /audits 200 in ") and f"(brand {BRAND!r})" in m for m in messages)


def test_a_rejected_key_is_logged_without_a_brand(orchestrator, caplog):
    with caplog.at_level(logging.INFO, logger="fairtag.api"):
        client.get("/audits", headers={"X-API-Key": "wrong"})
    assert any("GET /audits 401" in r.getMessage() and "(brand None)" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("path", ["/health", "/metrics"])
def test_probes_and_scrapes_are_not_logged(path, caplog):
    with caplog.at_level(logging.INFO, logger="fairtag.api"):
        client.get(path)
    assert not [r for r in caplog.records if r.name == "fairtag.api" and path in r.getMessage()]


def test_an_audit_already_running_is_logged(orchestrator, caplog):
    orchestrator.error = AuditRunning("an audit of brand 'demo-basics' is running")
    with caplog.at_level(logging.INFO, logger="fairtag.api"):
        client.post("/audits", headers=AUTH)
    assert any("answered 202 running" in r.getMessage() for r in caplog.records)
