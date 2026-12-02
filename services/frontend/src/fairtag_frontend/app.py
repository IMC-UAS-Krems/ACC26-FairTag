"""FairTag frontend: one Streamlit page where a brand audits its catalogue (owner: Jessica, ADR-020).

    streamlit run src/fairtag_frontend/app.py              real API (FAIRTAG_API_URL, CARBON_URL)
    streamlit run src/fairtag_frontend/app.py -- --demo    demo, no API needed (or FRONTEND_DEMO=1)

The page, top to bottom:
    sidebar           log in with the API key, log out (demo: switch for the grid level)
    1. carbon banner  GET /carbon/status, green / amber / red
    2. catalogue      GET /brands, button "Start audit" -> POST /audits; while the audit is
                      still running (202 "running" or a timeout) the page asks again by itself
    3. result         overall score and score per product type, then either the 3 report
                      charts with their comments, "Report scheduled for greener energy",
                      or that the report failed (the score stays valid)
    4. pairs          fair_price_w only as "price at which the gap would be 0"
    5. past audits    GET /audits, "Open audit" shows a stored audit again (GET /audits/{id})

Design notes:
- No logic of its own: texts come from views.py, data from api_client.py.
- Streamlit runs this file again on every click. What must survive a click (the
  client holding the key, the current audit) is kept in st.session_state, in memory only.
- The client is made by `make_backend(api_key)` from the session state, so tests
  can pass a fake. Default: api_client.build_client. Tests can also set `sleep`
  and `max_wait_s` there, so waiting for a running audit takes no time.
"""

import time
from dataclasses import asdict

import streamlit as st

from fairtag_frontend import views
from fairtag_frontend.api_client import (
    FAILED,
    LEVELS,
    Audit,
    AuditRunning,
    AuthError,
    FrontendError,
    NotAvailable,
    build_client,
)

SESSION_KEYS = ("backend", "brands", "audit")  # forgotten on log out
MAX_WAIT_S = 30 * 60  # the page stops asking after this; the audit itself can still finish on the server
# Narrow number columns, so the last one ("price at which the gap would be 0") is visible without scrolling.
PAIR_COLUMNS = {
    "product type": st.column_config.TextColumn(width="small"),
    **{name: st.column_config.NumberColumn(width="small", format="%.2f") for name in views.NUMBER_COLUMNS},
    views.FAIR_PRICE_COLUMN: st.column_config.NumberColumn(width="medium", format="%.2f"),
}


# ------------------------------------------------------------------ sidebar
def login_sidebar():
    """The logged-in client, or None. The key itself is only held by the client, in memory."""
    state = st.session_state
    if "backend" in state:
        if st.sidebar.button("Log out", key="logout"):
            for name in SESSION_KEYS:
                state.pop(name, None)
            st.rerun()
        return state.backend

    key = st.sidebar.text_input("API key", type="password", key="api_key")
    if st.sidebar.button("Log in", key="login"):
        if not key:
            st.sidebar.error("Enter your API key first.")
            return None
        backend = state.get("make_backend", build_client)(key)
        try:
            brands = backend.brands()
        except AuthError:
            st.sidebar.error("Unknown API key.")
            return None
        except NotAvailable:
            brands = []  # GET /brands not built yet: the key is checked on the first audit
        except FrontendError as exc:
            st.sidebar.error(str(exc))
            return None
        state.backend, state.brands = backend, brands
        st.rerun()
    return None


def demo_switch(backend) -> None:
    """Demo only: set the grid level by hand, to show both the pending and the complete report."""
    level = st.sidebar.radio("Demo: grid level", LEVELS, index=LEVELS.index(backend.level), key="demo_level")
    backend.set_level(level)


# ------------------------------------------------------------------ main parts
def catalogue_part(backend) -> None:
    st.subheader("Your catalogue")
    brands = st.session_state.brands
    if brands:
        st.selectbox("Catalogue", [f"{b.name} ({b.product_count} products)" for b in brands], key="brand")
    else:
        st.caption("The brand list is not available from the API yet.")
    st.caption("Your API key belongs to one brand, so you only see your own data.")
    if st.button("Start audit", key="start_audit", type="primary"):
        st.session_state.pop("audit", None)
        run_audit(backend)


def run_audit(backend) -> None:
    """POST /audits until the audit comes back. "Running" (202 or a timeout) is not an error:
    the server keeps matching, so the page waits Retry-After and asks again (review 01.12., point 2)."""
    state = st.session_state
    sleep, max_wait_s = state.get("sleep", time.sleep), state.get("max_wait_s", MAX_WAIT_S)
    note, waited_s = st.empty(), 0
    with st.spinner("Matching women's and men's products. This can take a few minutes."):
        while True:
            try:
                state.audit = backend.start_audit()
                break
            except AuditRunning as exc:
                if waited_s >= max_wait_s:
                    note.warning(views.gave_up_message(waited_s))
                    return
                note.info(views.running_message(exc.retry_after_s, waited_s))
                sleep(exc.retry_after_s)
                waited_s += exc.retry_after_s
            except FrontendError as exc:
                note.error(f"The audit failed: {exc}")
                return
    note.empty()


def result_part(backend, audit: Audit, level: str) -> None:
    st.subheader("Result")
    score = audit.result["score"]
    if score is None:  # no comparable pairs found
        st.warning(views.NO_SCORE_MESSAGE)
    else:
        st.metric("Overall score (100 = no gap)", f"{score:.2f}")
    st.dataframe(views.score_rows(audit.result), hide_index=True)

    if audit.report:
        report_part(audit.report)
    elif audit.status == FAILED:  # the report CronJob gave up; no "Check again", it would not change
        st.warning(views.FAILED_MESSAGE)
    else:
        st.info(views.pending_message(level, audit.waiting_s))
        if st.button("Check again", key="check_report"):
            try:
                st.session_state.audit = backend.check_report(audit)
            except FrontendError as exc:
                st.error(str(exc))
            else:
                st.rerun()

    st.subheader("Product pairs")
    st.dataframe(views.pair_rows(audit.result), hide_index=True, column_config=PAIR_COLUMNS)
    st.caption(views.FAIR_PRICE_NOTE)


def report_part(report: dict) -> None:
    """The report generator's 3 charts, each with its comment and the model that wrote it."""
    for section in report["sections"]:
        chart, comment = st.columns([3, 2])
        title, fig = views.report_figure(section["chart"])
        chart.markdown(f"**{title}**")
        chart.plotly_chart(fig, key=section["id"])
        comment.markdown(section["comment"])
        comment.caption(views.comment_author(section["comment_model"]))


def past_audits_part(backend) -> None:
    st.subheader("Past audits")
    try:
        past = backend.past_audits()
    except NotAvailable:
        st.caption("Past audits are not available from the API yet.")
    except FrontendError as exc:
        st.error(str(exc))
    else:
        if past:
            st.dataframe([asdict(p) for p in past], hide_index=True)
            open_past_audit(backend, past)
        else:
            st.caption("No audits yet.")


def open_past_audit(backend, past) -> None:
    """Show a stored audit again, with its report if it has one (no new matching)."""
    labels = {views.past_audit_label(p): p.audit_id for p in past}
    choice = st.selectbox("Open a past audit", list(labels), key="past_audit")
    if st.button("Open audit", key="open_audit"):
        try:
            st.session_state.audit = backend.open_audit(labels[choice])
        except FrontendError as exc:
            st.error(str(exc))
        else:
            st.rerun()


# ------------------------------------------------------------------ page
st.set_page_config(page_title="FairTag", layout="wide")
st.title("FairTag")
backend = login_sidebar()
if backend is None:
    st.info("Enter your API key in the sidebar to log in. You will only see your own brand's data.")
    st.stop()
if backend.demo:
    demo_switch(backend)

carbon = backend.carbon_status()
kind, text = views.banner(carbon)
getattr(st, kind)(text)  # st.success, st.warning or st.error: green, amber, red

catalogue_part(backend)
if "audit" in st.session_state:
    result_part(backend, st.session_state.audit, carbon.level)
past_audits_part(backend)
