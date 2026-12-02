"""Tests for the frontend's API client with a fake API and Carbon Controller (no network).

The fake answers like docs/api/api-spec.md (Lucía) and the Carbon Controller's GET /carbon/status.
"""

import json

import httpx
import pytest

from build_demo_report import DEMO_MODEL, build_demo_audit, main
from fairtag.report_generator import FALLBACK_MODEL as GENERATOR_FALLBACK_MODEL
from fairtag_frontend.api_client import (
    AUDIT_TIMEOUT_S,
    DEMO_AUDIT_FILE,
    RETRY_AFTER_S,
    TIMEOUT_S,
    UNREACHABLE,
    ApiError,
    AuditRunning,
    AuthError,
    DemoClient,
    FairTagClient,
    NotAvailable,
    build_client,
)
from fairtag_frontend.views import FALLBACK_MODEL

API, CARBON, KEY = "http://api", "http://carbon", "secret-key"
SAMPLE = build_demo_audit()  # sample_audit.json + a report built by the report generator
REPORT = SAMPLE["report"]


def pending_audit() -> dict:
    return {**SAMPLE, "status": "report_pending", "report": None}


def complete_audit() -> dict:
    return {**SAMPLE, "status": "complete"}


def ok(body, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=body)


ROUTES = {
    ("GET", "/brands"): lambda: ok([{"brand_id": "demo-basics", "name": "Demo Basics", "product_count": 10}]),
    ("POST", "/audits"): lambda: ok(pending_audit(), 202),
    ("GET", "/audits"): lambda: ok(
        [
            {
                "audit_id": "a1",
                "created_at": "2026-11-25T16:00:00Z",
                "status": "complete",
                "score": 82.39,
                "model_tier": "large",
            }
        ]
    ),  # fmt: skip
    ("GET", "/carbon/status"): lambda: ok({"level": "AMBER", "intensity": 210.0, "zone": "AT", "source": "sim"}),
}


def client(routes: dict | None = None) -> tuple[FairTagClient, list[httpx.Request]]:
    """A FairTagClient whose API and Carbon Controller are the fake ROUTES (replace single routes with `routes`)."""
    table = {**ROUTES, **(routes or {})}
    calls: list[httpx.Request] = []

    def route(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        handler = table.get((request.method, request.url.path))
        return handler() if handler else ok({"detail": "Not Found"}, 404)

    http = httpx.Client(transport=httpx.MockTransport(route))
    return FairTagClient(API, CARBON, KEY, http), calls


# ---------------------------------------------------------------- API key
def test_every_api_request_sends_the_api_key_as_header():
    api, calls = client()
    api.brands()
    api.start_audit()
    api.past_audits()
    assert [c.headers["X-API-Key"] for c in calls] == [KEY] * 3


def test_carbon_status_is_asked_without_the_api_key():
    api, calls = client()
    api.carbon_status()
    assert "X-API-Key" not in calls[0].headers
    assert str(calls[0].url) == f"{CARBON}/carbon/status"


def test_start_audit_waits_longer_than_the_other_calls():
    """POST /audits runs the whole matching synchronously (Lucía's review), so it gets its own timeout."""
    api, calls = client()
    api.start_audit()
    api.brands()
    assert [c.extensions["timeout"]["read"] for c in calls] == [AUDIT_TIMEOUT_S, TIMEOUT_S]


def test_unknown_key_raises_auth_error():
    api, _ = client({("GET", "/brands"): lambda: ok({"detail": "missing or unknown API key"}, 401)})
    with pytest.raises(AuthError):
        api.brands()


# ---------------------------------------------------------------- routes
def test_brands_come_from_get_brands():
    api, _ = client()
    [brand] = api.brands()
    assert (brand.brand_id, brand.name, brand.product_count) == ("demo-basics", "Demo Basics", 10)


def test_start_audit_on_a_green_grid_returns_the_full_report():
    api, _ = client({("POST", "/audits"): lambda: ok(complete_audit())})
    audit = api.start_audit()
    assert audit.status == "complete"
    assert audit.report == REPORT


def test_start_audit_on_an_amber_grid_returns_the_score_without_report():
    api, _ = client()
    audit = api.start_audit()
    assert audit.status == "report_pending"
    assert audit.report is None
    assert audit.result["score"] == 82.39


def test_check_report_returns_the_waiting_time_while_pending():
    audit_id = SAMPLE["audit_id"]
    pending = {("GET", f"/audits/{audit_id}/report"): lambda: ok(
        {"audit_id": audit_id, "status": "report_pending", "waiting_s": 5400}, 202)}  # fmt: skip
    api, _ = client(pending)
    audit = api.check_report(api.start_audit())
    assert (audit.status, audit.waiting_s, audit.report) == ("report_pending", 5400, None)


def test_check_report_adds_the_report_once_it_is_ready():
    audit_id = SAMPLE["audit_id"]
    ready = {("GET", f"/audits/{audit_id}/report"): lambda: ok(
        {"audit_id": audit_id, "status": "complete", "report": REPORT})}  # fmt: skip
    api, _ = client(ready)
    audit = api.check_report(api.start_audit())
    assert (audit.status, audit.report) == ("complete", REPORT)
    assert audit.result["score"] == 82.39  # the score is kept


def test_check_report_marks_the_audit_failed_on_409():
    """The report CronJob gave up after 3 tries (#21): the API answers 409, the score stays."""
    audit_id = SAMPLE["audit_id"]
    failed = {("GET", f"/audits/{audit_id}/report"): lambda: ok(
        {"detail": "the report failed several times and is not retried"}, 409)}  # fmt: skip
    api, _ = client(failed)
    audit = api.check_report(api.start_audit())
    assert (audit.status, audit.report, audit.waiting_s) == ("failed", None, None)
    assert audit.result["score"] == 82.39


def test_a_409_on_another_route_is_still_an_error():
    api, _ = client({("POST", "/audits"): lambda: ok({"detail": "conflict"}, 409)})
    with pytest.raises(ApiError, match="409"):
        api.start_audit()


def test_start_audit_returns_a_cached_failed_audit_without_report():
    api, _ = client({("POST", "/audits"): lambda: ok({**SAMPLE, "status": "failed", "report": None})})
    audit = api.start_audit()
    assert (audit.status, audit.report) == ("failed", None)


def test_start_audit_while_the_same_audit_is_running_raises_audit_running():
    """202 {"status": "running"} has no audit_id: it must not look like a broken answer."""
    running = {("POST", "/audits"): lambda: httpx.Response(
        202, json={"status": "running", "detail": "an audit of brand 'demo-basics' is running"},
        headers={"Retry-After": "45"})}  # fmt: skip
    api, _ = client(running)
    with pytest.raises(AuditRunning, match="is running") as caught:
        api.start_audit()
    assert caught.value.retry_after_s == 45


def test_audit_running_without_retry_after_uses_the_default():
    api, _ = client({("POST", "/audits"): lambda: ok({"status": "running", "detail": "running"}, 202)})
    with pytest.raises(AuditRunning) as caught:
        api.start_audit()
    assert caught.value.retry_after_s == RETRY_AFTER_S


def test_audit_running_with_a_broken_retry_after_uses_the_default():
    broken = {("POST", "/audits"): lambda: httpx.Response(
        202, json={"status": "running"}, headers={"Retry-After": "soon"})}  # fmt: skip
    api, _ = client(broken)
    with pytest.raises(AuditRunning) as caught:
        api.start_audit()
    assert caught.value.retry_after_s == RETRY_AFTER_S


def test_a_timeout_of_start_audit_counts_as_running():
    """The server keeps matching after the page stopped waiting (Uniqlo took 544 s): not an error."""

    def slow() -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    api, _ = client({("POST", "/audits"): slow})
    with pytest.raises(AuditRunning, match="still running") as caught:
        api.start_audit()
    assert caught.value.retry_after_s == RETRY_AFTER_S


def test_a_timeout_of_another_call_is_an_api_error():
    def slow() -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    api, _ = client({("GET", "/audits"): slow})
    with pytest.raises(ApiError, match="no answer"):
        api.past_audits()


def test_open_audit_reads_the_audit_and_its_report():
    audit_id = SAMPLE["audit_id"]
    stored = {
        ("GET", f"/audits/{audit_id}"): lambda: ok({k: v for k, v in complete_audit().items() if k != "report"}),
        ("GET", f"/audits/{audit_id}/report"): lambda: ok(
            {"audit_id": audit_id, "status": "complete", "report": REPORT}),
    }  # fmt: skip
    api, calls = client(stored)
    audit = api.open_audit(audit_id)
    assert (audit.audit_id, audit.status, audit.report) == (audit_id, "complete", REPORT)
    assert [c.url.path for c in calls] == [f"/audits/{audit_id}", f"/audits/{audit_id}/report"]


def test_demo_open_audit_finds_a_started_audit_and_rejects_an_unknown_one():
    demo = DemoClient()
    started = demo.start_audit()
    assert demo.open_audit(started.audit_id).audit_id == started.audit_id
    with pytest.raises(ApiError, match="not found"):
        demo.open_audit("nope")


def test_past_audits_come_from_get_audits():
    api, _ = client()
    [past] = api.past_audits()
    assert (past.audit_id, past.status, past.score, past.model_tier) == ("a1", "complete", 82.39, "large")


def test_a_route_the_api_does_not_have_yet_raises_not_available():
    api, _ = client({("GET", "/audits"): lambda: ok({"detail": "Not Found"}, 404)})
    with pytest.raises(NotAvailable):
        api.past_audits()


def test_api_error_shows_the_api_message():
    api, _ = client({("POST", "/audits"): lambda: ok({"detail": "no catalogue for 'demo-basics'"}, 404)})
    with pytest.raises(ApiError, match="no catalogue for 'demo-basics'"):
        api.start_audit()


def test_api_not_reachable_raises_api_error():
    def broken() -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    api, _ = client({("GET", "/brands"): broken})
    with pytest.raises(ApiError, match="not reachable"):
        api.brands()


@pytest.mark.parametrize(
    "body",
    [
        [{"brand_id": "demo-basics"}],  # name and product_count missing
        {"brand_id": "demo-basics"},  # not a list
        "oops",
    ],
)
def test_an_answer_without_the_agreed_fields_raises_api_error(body):
    api, _ = client({("GET", "/brands"): lambda: ok(body)})
    with pytest.raises(ApiError, match="answer"):
        api.brands()


def test_an_audit_without_a_score_raises_api_error():
    api, _ = client({("POST", "/audits"): lambda: ok({"audit_id": "x", "status": "complete", "result": {}})})
    with pytest.raises(ApiError, match="score"):
        api.start_audit()


# ---------------------------------------------------------------- Carbon Controller
def test_carbon_status_has_level_intensity_and_zone():
    api, _ = client()
    status = api.carbon_status()
    assert (status.level, status.intensity, status.zone) == ("AMBER", 210.0, "AT")


@pytest.mark.parametrize(
    "answer",
    [
        lambda: ok({"detail": "boom"}, 500),
        lambda: ok({"zone": "AT"}),  # no level
        lambda: (_ for _ in ()).throw(httpx.ConnectTimeout("timeout")),
    ],
)
def test_carbon_controller_down_counts_as_amber(answer):
    api, _ = client({("GET", "/carbon/status"): answer})
    status = api.carbon_status()
    assert (status.level, status.source) == ("AMBER", UNREACHABLE)


# ---------------------------------------------------------------- demo mode
def test_demo_starts_with_an_amber_grid_and_a_pending_report():
    demo = DemoClient()
    assert demo.carbon_status().level == "AMBER"
    audit = demo.start_audit()
    assert (audit.status, audit.report) == ("report_pending", None)


def test_demo_on_a_green_grid_returns_the_full_report():
    demo = DemoClient()
    demo.set_level("GREEN")
    assert demo.start_audit().report == REPORT


def test_demo_report_arrives_when_the_grid_turns_green():
    demo = DemoClient()
    audit = demo.start_audit()
    assert demo.check_report(audit).status == "report_pending"
    demo.set_level("GREEN")
    assert demo.check_report(audit).report == REPORT


def test_demo_past_audits_list_the_audits_started_newest_first():
    demo = DemoClient()
    assert demo.past_audits() == []
    demo.start_audit()
    demo.set_level("GREEN")
    demo.start_audit()
    assert [p.status for p in demo.past_audits()] == ["complete", "report_pending"]


def test_demo_rejects_an_unknown_level():
    with pytest.raises(ValueError, match="'BLUE'"):
        DemoClient().set_level("BLUE")


def test_demo_brand_is_the_sample_brand():
    assert [b.brand_id for b in DemoClient().brands()] == ["demo-basics"]


# ---------------------------------------------------------------- composition and contracts
@pytest.mark.parametrize(
    ("argv", "env", "demo"),
    [
        ([], {}, False),
        (["--demo"], {}, True),
        ([], {"FRONTEND_DEMO": "1"}, True),
        ([], {"FRONTEND_DEMO": "0"}, False),
    ],
)
def test_build_client_chooses_demo_mode_from_flag_or_env(argv, env, demo):
    assert isinstance(build_client(KEY, argv=argv, env=env), DemoClient) is demo


def test_build_client_reads_the_urls_and_the_audit_timeout_from_the_environment():
    env = {"FAIRTAG_API_URL": "http://a:1/", "CARBON_URL": "http://c:2", "FRONTEND_AUDIT_TIMEOUT_S": "600"}
    api = build_client(KEY, argv=[], env=env)
    assert (api.api_url, api.carbon_url, api.audit_timeout_s) == ("http://a:1", "http://c:2", 600.0)


def test_build_client_uses_the_default_audit_timeout():
    assert build_client(KEY, argv=[], env={}).audit_timeout_s == AUDIT_TIMEOUT_S


def test_demo_audit_file_is_up_to_date_with_the_report_generator():
    """If this fails, run: python scripts/build_demo_report.py"""
    assert json.loads(DEMO_AUDIT_FILE.read_text()) == SAMPLE


def test_build_script_writes_the_demo_audit_file(tmp_path):
    main(tmp_path / "demo_audit.json")
    assert json.loads((tmp_path / "demo_audit.json").read_text()) == SAMPLE


def test_demo_report_comments_are_marked_as_written_by_the_fake_llm():
    assert {s["comment_model"] for s in REPORT["sections"]} == {DEMO_MODEL}


def test_fallback_model_name_matches_the_report_generator():
    assert FALLBACK_MODEL == GENERATOR_FALLBACK_MODEL
