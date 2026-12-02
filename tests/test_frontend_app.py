"""Tests for the frontend's page logic (views.py) and the Streamlit page itself (AppTest, no network).

The page gets its backend from `make_backend` in the session state, so the tests
pass a fake instead of the real API client.
"""

import json
from dataclasses import replace
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from fairtag_frontend.api_client import (
    FAILED,
    UNREACHABLE,
    ApiError,
    AuditRunning,
    AuthError,
    CarbonStatus,
    DemoClient,
    NotAvailable,
    PastAudit,
)
from fairtag_frontend.views import (
    FAILED_MESSAGE,
    FAIR_PRICE_COLUMN,
    FALLBACK_MODEL,
    NO_SCORE_MESSAGE,
    banner,
    comment_author,
    format_waiting,
    pair_rows,
    past_audit_label,
    pending_message,
    report_figure,
    running_message,
    score_rows,
)

APP_TIMEOUT_S = 90  # Streamlit's first start on a cold CI runner took 49 s once (review 01.12., nit 7)
APP = Path(__file__).parents[1] / "services" / "frontend" / "src" / "fairtag_frontend" / "app.py"
SAMPLE_RESULT = DemoClient().start_audit().result


def carbon(level: str = "AMBER", intensity: float | None = 210.0, zone: str | None = "AT", source: str = "sim"):
    return CarbonStatus(level=level, intensity=intensity, zone=zone, source=source)


# ---------------------------------------------------------------- views: banner and pending text
@pytest.mark.parametrize(("level", "kind"), [("GREEN", "success"), ("AMBER", "warning"), ("RED", "error")])
def test_banner_colour_follows_the_level(level, kind):
    assert banner(carbon(level))[0] == kind


def test_banner_shows_level_intensity_and_zone():
    assert banner(carbon())[1] == "Grid AMBER · 210 gCO2/kWh · zone AT"


def test_banner_says_when_the_carbon_controller_is_not_reachable():
    kind, text = banner(carbon(intensity=None, zone=None, source=UNREACHABLE))
    assert kind == "warning"
    assert "not reachable" in text


def test_pending_message_gives_the_level_as_reason():
    text = pending_message("RED", 5400)
    assert text.startswith("Report scheduled for greener energy.")
    assert "RED" in text
    assert "1 h 30 min" in text


def test_pending_message_on_a_green_grid_says_the_report_comes_soon():
    text = pending_message("GREEN", None)
    assert text.startswith("Report scheduled for greener energy.")
    assert "within minutes" in text


def test_pending_message_without_waiting_time():
    assert "waiting" not in pending_message("AMBER", None).lower()


@pytest.mark.parametrize(("seconds", "text"), [(0, "0 min"), (59, "0 min"), (600, "10 min"), (7260, "2 h 1 min")])
def test_format_waiting(seconds, text):
    assert format_waiting(seconds) == text


# ---------------------------------------------------------------- views: tables and comments
def test_score_rows_list_every_product_type_in_order():
    assert score_rows(SAMPLE_RESULT) == [
        {"product type": "hoodie", "score": 80.0},
        {"product type": "jeans", "score": 94.1},
        {"product type": "t-shirt", "score": 71.86},
    ]


def test_fair_price_is_only_shown_as_the_price_at_which_the_gap_would_be_0():
    rows = pair_rows(SAMPLE_RESULT)
    assert FAIR_PRICE_COLUMN == "price at which the gap would be 0"
    assert rows[0][FAIR_PRICE_COLUMN] == 33.32
    assert not any("fair" in column or "recommend" in column for column in rows[0])


def test_report_figure_moves_the_title_out_of_the_chart():
    chart = DemoClient().sample["report"]["sections"][1]["chart"]
    title, fig = report_figure(chart)
    assert title.startswith("Biggest gaps")
    assert not fig.layout.title.text
    assert len(fig.data) == 1


def test_comment_author_names_the_model():
    assert comment_author("llama3.2:3b") == "Comment written by llama3.2:3b"


def test_comment_author_says_when_no_model_wrote_the_comment():
    assert comment_author(FALLBACK_MODEL) == "No model was available: fixed text"


# ---------------------------------------------------------------- page (AppTest)
class FakeBackend(DemoClient):
    """The demo backend, with switches to make single calls fail like the real API can,
    and to change the audit result (e.g. no score)."""

    def __init__(self, fail: dict[str, Exception] | None = None, result: dict | None = None, running: int = 0):
        super().__init__()
        self.fail = fail or {}
        self.running = running  # the first `running` audit starts answer "running", like the real API
        self.start_calls = 0
        if result is not None:
            self.sample = {**self.sample, "result": result}

    def _maybe_fail(self, name: str) -> None:
        if name in self.fail:
            raise self.fail[name]

    def brands(self):
        self._maybe_fail("brands")
        return super().brands()

    def start_audit(self):
        self.start_calls += 1
        if self.start_calls <= self.running:
            raise AuditRunning("an audit of brand 'demo-basics' is running", retry_after_s=30)
        self._maybe_fail("start_audit")
        return super().start_audit()

    def past_audits(self):
        self._maybe_fail("past_audits")
        return super().past_audits()


class RealLikeBackend(FakeBackend):
    """Like the API client, not the demo: the page must not show the demo grid switch."""

    demo = False


def page(backend: DemoClient | None = None, key: str = "secret-key", max_wait_s: int | None = None) -> AppTest:
    """The page after logging in with `key`; every key gets `backend` (a fresh FakeBackend by default).
    Waiting for a running audit takes no time (`sleep` does nothing)."""
    backend = backend or FakeBackend()
    at = AppTest.from_file(str(APP), default_timeout=APP_TIMEOUT_S)
    at.session_state["make_backend"] = lambda api_key: backend
    at.session_state["sleep"] = lambda seconds: None
    if max_wait_s is not None:
        at.session_state["max_wait_s"] = max_wait_s
    at.run()
    at.sidebar.text_input(key="api_key").input(key)
    at.sidebar.button(key="login").click()
    return at.run()


def texts(at: AppTest) -> str:
    """All text on the page, to search in."""
    parts = [*at.markdown, *at.caption, *at.info, *at.success, *at.warning, *at.error, *at.subheader, *at.metric]
    return "\n".join(str(getattr(p, "value", "")) + str(getattr(p, "label", "")) for p in parts)


def table(at: AppTest, column: str):
    """The first table on the page that has `column`."""
    return next(t.value for t in at.dataframe if column in t.value.columns)


def test_page_asks_for_an_api_key_before_login():
    at = AppTest.from_file(str(APP), default_timeout=APP_TIMEOUT_S).run()
    assert "Enter your API key" in at.info[0].value
    assert "start_audit" not in [b.key for b in at.button]


def test_login_with_an_empty_key_is_refused():
    at = page(key="")
    assert "Enter your API key" in at.sidebar.error[0].value


def test_login_with_an_unknown_key_shows_an_error():
    at = page(FakeBackend({"brands": AuthError("missing or unknown API key")}))
    assert "Unknown API key" in at.sidebar.error[0].value


def test_api_down_at_login_shows_the_reason():
    at = page(FakeBackend({"brands": ApiError("API not reachable")}))
    assert "API not reachable" in at.sidebar.error[0].value


def test_login_works_while_the_api_has_no_brand_list_yet():
    at = page(FakeBackend({"brands": NotAvailable("GET /brands")}))
    assert "brand list is not available from the API yet" in texts(at)
    assert at.button(key="start_audit")


def test_after_login_the_carbon_banner_and_the_brand_are_shown():
    at = page()
    assert at.warning[0].value == "Grid AMBER · 210 gCO2/kWh · zone demo"
    assert at.selectbox(key="brand").value == "Demo Basics (10 products)"


def test_pending_audit_shows_the_score_and_the_greener_energy_message():
    at = page()
    at.button(key="start_audit").click().run()
    assert at.metric[0].value == "82.39"
    assert "Report scheduled for greener energy" in texts(at)
    assert "AMBER" in at.info[0].value
    assert not at.get("plotly_chart")


def test_complete_audit_shows_three_charts_with_comment_and_model():
    backend = FakeBackend()
    backend.set_level("GREEN")
    at = page(backend)
    at.button(key="start_audit").click().run()
    assert len(at.get("plotly_chart")) == 3
    assert texts(at).count("Comment written by demo (fake LLM)") == 3


def test_check_again_shows_the_report_once_the_grid_is_green():
    at = page()
    at.button(key="start_audit").click().run()
    at.sidebar.radio(key="demo_level").set_value("GREEN").run()
    at.button(key="check_report").click().run()
    assert len(at.get("plotly_chart")) == 3
    assert at.success[0].value.startswith("Grid GREEN")


def test_fair_price_column_shows_fair_price_w_for_every_pair():
    at = page()
    at.button(key="start_audit").click().run()
    shown = table(at, FAIR_PRICE_COLUMN)[FAIR_PRICE_COLUMN].tolist()
    assert shown == [p["fair_price_w"] for p in SAMPLE_RESULT["pairs"]]
    assert shown[0] == 33.32  # zip hoodie


def test_fair_price_column_fits_in_the_table_without_scrolling():
    """The column was off-screen to the right in demo mode, so it looked empty."""
    at = page()
    at.button(key="start_audit").click().run()
    pairs_table = next(t for t in at.dataframe if FAIR_PRICE_COLUMN in t.value.columns)
    config = json.loads(pairs_table.proto.columns)
    assert config[FAIR_PRICE_COLUMN]["width"] == "medium"
    assert all(config[c]["width"] == "small" for c in ("product type", "women's price", "men's price", "gap %"))


def test_audit_without_a_score_shows_a_clear_message():
    """score is None when no comparable pairs were found (Lucía's review): no crash."""
    no_pairs = {**SAMPLE_RESULT, "score": None, "pair_count": 0, "categories": [], "pairs": []}
    at = page(FakeBackend(result=no_pairs))
    at.button(key="start_audit").click().run()
    assert not at.exception
    assert NO_SCORE_MESSAGE in [w.value for w in at.warning]
    assert not at.metric


def test_pairs_table_uses_the_neutral_fair_price_label():
    at = page()
    at.button(key="start_audit").click().run()
    assert table(at, FAIR_PRICE_COLUMN)[FAIR_PRICE_COLUMN].tolist()[0] == 33.32
    assert "does not suggest prices" in texts(at)


def test_past_audits_are_listed():
    at = page()
    at.button(key="start_audit").click().run()
    assert table(at, "audit_id")["status"].tolist() == ["report_pending"]


def test_past_audits_not_built_in_the_api_yet():
    at = page(FakeBackend({"past_audits": NotAvailable("GET /audits")}))
    assert "not available from the API yet" in texts(at)


def test_failed_audit_shows_the_api_message():
    at = page(FakeBackend({"start_audit": ApiError("catalogue cannot be scored")}))
    at.button(key="start_audit").click().run()
    assert "catalogue cannot be scored" in at.error[0].value


def test_running_audit_is_asked_again_until_the_result_comes():
    """202 "running" twice, then the audit: the page waits by itself, no error, no second click."""
    backend = FakeBackend(running=2)
    at = page(backend)
    at.button(key="start_audit").click().run()
    assert backend.start_calls == 3
    assert not at.error
    assert at.metric[0].value == "82.39"


def test_page_stops_asking_after_the_maximum_wait():
    backend = FakeBackend(running=1000)
    at = page(backend, max_wait_s=60)
    at.button(key="start_audit").click().run()
    assert backend.start_calls == 3  # at 0, 30 and 60 s
    assert not at.error
    assert "No result after 1 min" in texts(at)
    assert "audit" not in at.session_state


def test_open_a_past_audit_shows_it_again():
    backend = FakeBackend()
    backend.set_level("GREEN")
    at = page(backend)
    at.button(key="start_audit").click().run()
    at.session_state["audit"] = None  # forget it, like after a new login
    del at.session_state["audit"]
    at.run()
    assert not at.get("plotly_chart")
    at.button(key="open_audit").click().run()
    assert len(at.get("plotly_chart")) == 3
    assert at.metric[0].value == "82.39"


def test_opening_a_past_audit_that_is_gone_shows_the_reason():
    class GoneBackend(FakeBackend):
        def open_audit(self, audit_id):
            raise ApiError("GET /audits/x failed (404): audit not found")

    at = page(GoneBackend())
    at.button(key="start_audit").click().run()
    at.button(key="open_audit").click().run()
    assert "audit not found" in at.error[0].value


class FailedReportBackend(FakeBackend):
    """The report CronJob gave up on the audit's report (status failed, #21)."""

    def start_audit(self):
        return replace(super().start_audit(), status=FAILED, report=None)


def test_failed_report_keeps_the_score_and_says_why_there_is_no_report():
    at = page(FailedReportBackend())
    at.button(key="start_audit").click().run()
    assert at.metric[0].value == "82.39"
    assert FAILED_MESSAGE in [w.value for w in at.warning]
    assert "check_report" not in [b.key for b in at.button]
    assert not at.get("plotly_chart")


def test_running_message_says_how_often_and_how_long():
    assert "every 45 s" in running_message(45)
    assert "Waiting" not in running_message(45)
    assert "Waiting for 1 min so far" in running_message(30, waited_s=60)


def test_past_audit_label_shows_date_status_score_and_short_id():
    past = PastAudit("82b36a00-488b", "2026-12-01T22:30:35.89+00:00", "complete", 90.06, "small")
    assert past_audit_label(past) == "2026-12-01 22:30 · complete · score 90.06 · 82b36a00"
    assert "no score" in past_audit_label(PastAudit("a", "2026-12-01T22:30", "complete", None, "small"))


def test_real_backend_has_no_demo_grid_switch():
    at = page(RealLikeBackend())
    assert "demo_level" not in [r.key for r in at.sidebar.radio]


def test_logout_forgets_the_key():
    at = page()
    at.sidebar.button(key="logout").click().run()
    assert "Enter your API key" in at.info[0].value
    assert "backend" not in at.session_state
