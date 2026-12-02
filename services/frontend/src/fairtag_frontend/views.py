"""What the frontend page shows, as small plain functions without Streamlit (owner: Jessica, ADR-020).

app.py only lays out the page; every decision about text, colour and table
columns is made here, so it can be tested and explained on its own.

Conventions:
- fair_price_w is only ever shown as "price at which the gap would be 0".
  FairTag analyses prices; it does not suggest them (ADR-021).
- The colour of the carbon banner follows the level: GREEN green, AMBER amber, RED red.
"""

import plotly.graph_objects as go

from fairtag_frontend.api_client import UNREACHABLE, CarbonStatus

BANNER_KIND = {"GREEN": "success", "AMBER": "warning", "RED": "error"}  # Streamlit's green, amber and red boxes
FAIR_PRICE_COLUMN = "price at which the gap would be 0"
FAIR_PRICE_NOTE = (
    "The last column is the women's price at which the gap would be 0. "
    "It is a measure of the gap: FairTag analyses prices, it does not suggest prices."
)
NO_SCORE_MESSAGE = (
    "No comparable women's and men's products were found in this catalogue, so there is no score. "
    "FairTag can only compare products of the same type and quality."
)
FAILED_MESSAGE = (
    "The full report could not be made: it failed 3 times, so FairTag stopped trying. "
    "The score and the pairs below are still valid. A new catalogue import gets a new report."
)
NUMBER_COLUMNS = ("women's price", "men's price", "gap %")  # short numbers: narrow columns
FALLBACK_MODEL = "none (fallback)"  # report_generator.FALLBACK_MODEL; a test keeps the two equal


def banner(status: CarbonStatus) -> tuple[str, str]:
    """(Streamlit box kind, text) for the carbon banner at the top of the page."""
    if status.source == UNREACHABLE:
        return BANNER_KIND[status.level], f"Carbon Controller not reachable: treated as {status.level}"
    intensity = "no reading yet" if status.intensity is None else f"{status.intensity:.0f} gCO2/kWh"
    return BANNER_KIND[status.level], f"Grid {status.level} · {intensity} · zone {status.zone}"


def format_waiting(seconds: int) -> str:
    """5400 -> '1 h 30 min'."""
    hours, minutes = divmod(seconds // 60, 60)
    return f"{hours} h {minutes} min" if hours else f"{minutes} min"


def pending_message(level: str, waiting_s: int | None) -> str:
    """Why the full report is not there yet: it waits for a greener grid (ADR-001, report CronJob)."""
    if level == "GREEN":  # the grid just turned green: the report CronJob writes it on its next run
        text = "Report scheduled for greener energy. The grid is GREEN now, so the report is written within minutes."
    else:
        text = (
            f"Report scheduled for greener energy. Reason: the grid is {level} right now, so the full report "
            "is written later, when the grid is GREEN (at the latest after 24 h)."
        )
    return text if waiting_s is None else f"{text} Waiting for {format_waiting(waiting_s)}."


def running_message(retry_after_s: int, waited_s: int = 0) -> str:
    """The audit is still matching on the server: the page waits and asks again by itself."""
    text = (
        "Audit running: matching the women's and men's products takes a few minutes. "
        f"This page asks again every {retry_after_s} s and shows the result when it is ready."
    )
    return f"{text} Waiting for {format_waiting(waited_s)} so far." if waited_s else text


def gave_up_message(waited_s: int) -> str:
    """The page stopped asking; the audit itself may still finish on the server."""
    return (
        f"No result after {format_waiting(waited_s)}. The audit may still finish on the server: "
        'click "Start audit" again later, a finished audit comes from the cache at once.'
    )


def past_audit_label(audit) -> str:
    """One line per past audit in the "Open audit" list: date, status and score."""
    score = "no score" if audit.score is None else f"score {audit.score:.2f}"
    return f"{audit.created_at[:16].replace('T', ' ')} · {audit.status} · {score} · {audit.audit_id[:8]}"


def comment_author(model: str) -> str:
    """Who wrote a chart comment: a model, or nobody (the report generator's fixed fallback text)."""
    return "No model was available: fixed text" if model == FALLBACK_MODEL else f"Comment written by {model}"


def report_figure(chart: dict) -> tuple[str, go.Figure]:
    """(title, figure) of a report chart. The title is shown above the chart by Streamlit,
    because Plotly cuts long titles and long product names in a narrow column."""
    fig = go.Figure(chart)
    title = fig.layout.title.text or ""
    fig.update_layout(title_text="", margin_t=20)  # no empty space where the title was
    fig.update_yaxes(automargin=True)  # room for the product names in the gaps chart
    return title, fig


def score_rows(result: dict) -> list[dict]:
    """One row per product type, in the order of the result."""
    return [{"product type": c["category"], "score": c["score"]} for c in result["categories"]]


def pair_rows(result: dict) -> list[dict]:
    """One row per women's/men's pair; gap > 0 % means women pay more for the same quality."""
    return [
        {
            "product type": p["category"],
            "women's product": p["women_name"],
            "men's product": p["men_name"],
            "women's price": p["price_w"],
            "men's price": p["price_m"],
            "gap %": p["gap_pct"],
            FAIR_PRICE_COLUMN: p["fair_price_w"],
        }
        for p in result["pairs"]
    ]
