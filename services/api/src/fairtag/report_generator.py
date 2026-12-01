"""Full report for one audit: scores, three Plotly charts and a short comment per chart (owner: Jessica, ADR-021).

Implements fairtag.reports.ReportGenerator. Input is a saved audit result
(scoring.CatalogueScore.to_dict(), example in docs/data-ai/sample_audit.json).

    1. check     the result has the fields we need, else ReportError (a ValueError)
    2. analyse   cause of each gap: price, material, both or none
    3. charts    score per product type, biggest gaps, cause of each gap (fig.to_dict())
    4. comment   the LLM explains each chart; large model not ready -> small model
                 (ADR-018); no model at all -> fixed fallback text
    5. filter    a comment that names a price or gives price advice is replaced
                 by the fallback text: FairTag analyses, it does not suggest prices

Design notes:
- The report is never lost because of the LLM: charts are built first and the
  comments fall back to a fixed text. `comment_model` says who wrote each comment.
- The LLM sees only scores, gaps and causes, never prices: this keeps prompts
  small and makes price suggestions less likely.
- Determinism (N1): temperature 0 and a fixed seed (OllamaClient), pairs in a fixed order.
"""

import json
import logging
import re

import httpx
import plotly.graph_objects as go
from prometheus_client import Counter

from fairtag.config import Settings
from fairtag.domain import ModelTier
from fairtag.matching import LLMError, OllamaClient

log = logging.getLogger("fairtag.report_generator")

REPORT_VERSION = 1  # stored with every report, like scoring_version
MAX_GAPS_SHOWN = 10  # the gaps chart shows only the biggest gaps, so it stays readable
SAME_PRICE = 0.01  # prices closer than 1 cent count as equal
SAME_MATERIAL = 0.01  # material scores are rounded to 2 decimals
NO_GAP = 0.5  # |gap| below 0.5 % counts as no gap
CHART_TEMPLATE = "none"  # no Plotly theme in the JSON: much smaller, Streamlit adds its own look
# Grey for "none" (no gap is not bad news); three clearly different colours for the real causes.
CAUSE_COLOURS = {"price": "#1f77b4", "material": "#ff7f0e", "both": "#9467bd", "none": "#b0b0b0"}
# Gaps chart: room for the pair names on the left and one row per pair, so long names stay readable.
GAPS_LEFT_MARGIN_PX = 260
GAPS_ROW_HEIGHT_PX = 50
GAPS_BASE_HEIGHT_PX = 160

FAIR_PRICE_LABEL = "price at which the gap would be 0"
FALLBACK_MODEL = "none (fallback)"
FALLBACK_COMMENT = "No written comment is available for this chart. FairTag analyses prices; it does not suggest them."

SYSTEM_PROMPT = (
    "You write short comments for a FairTag report about price gaps between women's and men's products. "
    "Explain in at most 3 short sentences what the chart data shows. Only describe the findings. "
    "Never suggest a price, never name a price or amount of money, and never say a price should change. "
    'Answer only with JSON: {"comment": "..."}'
)

# A price: a number next to a currency sign or code (€34.99, 34,99 EUR, $20).
PRICE_PATTERN = re.compile(r"[€$£]\s?\d|\d\s?(€|\$|£|eur\b|euro|usd\b|dollar)", re.IGNORECASE)
# Price advice: an advice word followed by "price" in the same sentence ("they should lower the price").
ADVICE_PATTERN = re.compile(
    r"\b(should|recommend|suggest|advise|lower|raise|reduce|increase|cut|adjust)\w*\b[^.]*\bpric", re.IGNORECASE
)

REQUIRED_RESULT_FIELDS = ("brand_id", "score", "categories", "pairs")
REQUIRED_CATEGORY_FIELDS = ("category", "score")
REQUIRED_PAIR_FIELDS = (
    "category", "women_product_id", "women_name", "men_name", "price_w", "price_m",
    "material_score_w", "material_score_m", "gap_pct", "fair_price_w",
)  # fmt: skip

COMMENT_FALLBACKS = Counter(
    "fairtag_report_comment_fallbacks",  # exported as fairtag_report_comment_fallbacks_total
    "Report comments not written by the requested model: large_to_small, no_model, invalid_answer or price_filter",
    ["kind"],
)


class ReportError(ValueError):
    """The saved audit result is missing fields the report needs."""


# ------------------------------------------------------------------ 1-2 check and analyse
def check_result(result: dict) -> None:
    """Fail loudly if the saved result lacks a field; never guess a default."""
    _require(result, REQUIRED_RESULT_FIELDS, "result")
    for category in result["categories"]:
        _require(category, REQUIRED_CATEGORY_FIELDS, "category")
    for pair in result["pairs"]:
        _require(pair, REQUIRED_PAIR_FIELDS, "pair")


def _require(item: object, names: tuple[str, ...], what: str) -> None:
    missing = [n for n in names if n not in item] if isinstance(item, dict) else list(names)
    if missing:
        raise ReportError(f"{what} is missing the fields {missing!r}")


def gap_cause(pair: dict) -> str:
    """'price', 'material', 'both' or 'none': which of the two differs between the women's and men's item."""
    if abs(pair["gap_pct"]) < NO_GAP:
        return "none"
    price = abs(pair["price_w"] - pair["price_m"]) >= SAME_PRICE
    material = abs(pair["material_score_w"] - pair["material_score_m"]) >= SAME_MATERIAL
    if price and material:
        return "both"
    return "price" if price else "material"


def biggest_gaps(pairs: list[dict]) -> list[dict]:
    """The MAX_GAPS_SHOWN pairs with the largest gap, whichever side pays more; ties by product id."""
    return sorted(pairs, key=lambda p: (-abs(p["gap_pct"]), p["women_product_id"]))[:MAX_GAPS_SHOWN]


def cause_counts(pairs: list[dict], causes: list[str]) -> dict[str, dict[str, int]]:
    """Pairs per product type and cause, e.g. {"jeans": {"material": 1, "price": 1}}: what the cause chart shows."""
    counts: dict[str, dict[str, int]] = {}
    for pair, cause in sorted(zip(pairs, causes, strict=True), key=lambda pc: (pc[0]["category"], pc[1])):
        per_type = counts.setdefault(pair["category"], {})
        per_type[cause] = per_type.get(cause, 0) + 1
    return counts


def mentions_price(comment: str) -> bool:
    """True if the comment names a price or gives price advice (ADR-021)."""
    return bool(PRICE_PATTERN.search(comment) or ADVICE_PATTERN.search(comment))


# ------------------------------------------------------------------ 3 charts
def _pair_label(pair: dict) -> str:
    return f"{pair['women_name']} / {pair['men_name']}"


def score_chart(scores: dict[str, float]) -> go.Figure:
    fig = go.Figure(go.Bar(x=list(scores), y=list(scores.values())))
    fig.update_layout(title="Score per product type (100 = no gap)", yaxis_range=[0, 100], template=CHART_TEMPLATE)
    return fig


def gaps_chart(gaps: list[dict]) -> go.Figure:
    names = [f"{p['women_name']}<br>vs {p['men_name']}" for p in gaps]  # two lines: shorter labels
    fig = go.Figure(go.Bar(x=[p["gap_pct"] for p in gaps], y=names, orientation="h"))
    fig.update_layout(
        title="Biggest gaps (> 0 % = women pay more for the same quality)",
        xaxis={"title": "gap in %", "tickangle": 0},
        yaxis={"autorange": "reversed", "automargin": True},  # biggest gap on top, names never cut off
        margin={"l": GAPS_LEFT_MARGIN_PX},
        height=GAPS_BASE_HEIGHT_PX + GAPS_ROW_HEIGHT_PX * len(gaps),
        template=CHART_TEMPLATE,
    )
    return fig


def cause_chart(counts: dict[str, dict[str, int]]) -> go.Figure:
    categories = list(counts)
    fig = go.Figure()
    for cause, colour in CAUSE_COLOURS.items():
        y = [counts[cat].get(cause, 0) for cat in categories]
        fig.add_trace(go.Bar(name=cause, x=categories, y=y, marker_color=colour))
    fig.update_layout(title="Cause of each gap", barmode="stack", yaxis_title="pairs", template=CHART_TEMPLATE)
    return fig


# ------------------------------------------------------------------ generator
class PlotlyReportGenerator:
    """Implements fairtag.reports.ReportGenerator."""

    def __init__(self, large: OllamaClient, small: OllamaClient):
        self.models = {ModelTier.LARGE: large, ModelTier.SMALL: small}

    @classmethod
    def from_settings(cls, settings: Settings, client: httpx.Client | None = None) -> "PlotlyReportGenerator":
        return cls(
            OllamaClient(settings.ollama_large_url, settings.ollama_large_model, client),
            OllamaClient(settings.ollama_small_url, settings.ollama_small_model, client),
        )

    def generate(self, result: dict, tier: ModelTier) -> dict:
        check_result(result)
        pairs = sorted(result["pairs"], key=lambda p: p["women_product_id"])
        causes = [gap_cause(p) for p in pairs]
        gaps = biggest_gaps(pairs)
        counts = cause_counts(pairs, causes)
        scores = {c["category"]: c["score"] for c in sorted(result["categories"], key=lambda c: c["category"])}

        charts = [
            ("score_by_type", score_chart(scores), scores),
            ("biggest_gaps", gaps_chart(gaps), {_pair_label(p): p["gap_pct"] for p in gaps}),
            ("gap_causes", cause_chart(counts), counts),  # counts, not pairs: prompt size stays the same
        ]

        sections = []
        current: ModelTier | None = tier  # None once no model answers any more
        for chart_id, fig, facts in charts:
            comment, model, current = self._comment(fig.layout.title.text, facts, current)
            sections.append({"id": chart_id, "chart": fig.to_dict(), "comment": comment, "comment_model": model})

        return {
            "report_version": REPORT_VERSION,
            "brand_id": result["brand_id"],
            "score": result["score"],
            "score_by_type": scores,
            "pairs": [
                {
                    "category": p["category"],
                    "women_name": p["women_name"],
                    "men_name": p["men_name"],
                    "gap_pct": p["gap_pct"],
                    "cause": cause,
                    "fair_price_w": {"label": FAIR_PRICE_LABEL, "value": p["fair_price_w"]},
                }
                for p, cause in zip(pairs, causes, strict=True)
            ],
            "sections": sections,
            "requested_tier": tier.value,
            "comment_model": ", ".join(sorted({s["comment_model"] for s in sections})),
        }

    # -------------------------------------------------------------- step 4-5
    def _comment(self, title: str, facts: dict, tier: ModelTier | None) -> tuple[str, str, ModelTier | None]:
        """Returns (comment, model that wrote it, tier to use for the next comment)."""
        prompt = f"Chart: {title}\nData: {json.dumps(facts, sort_keys=True)}"
        while tier is not None:
            client = self.models[tier]
            try:
                answer = client.chat(SYSTEM_PROMPT, prompt)
            except LLMError as exc:
                if tier is ModelTier.LARGE:
                    log.warning("large model not ready (%s); comments by the small model", exc)
                    COMMENT_FALLBACKS.labels("large_to_small").inc()
                    tier = ModelTier.SMALL
                    continue
                log.warning("no model answers (%s); comments use the fallback text", exc)
                COMMENT_FALLBACKS.labels("no_model").inc()
                tier = None
                break
            comment = _parse_comment(answer)
            if comment is None:
                COMMENT_FALLBACKS.labels("invalid_answer").inc()
                return FALLBACK_COMMENT, FALLBACK_MODEL, tier
            if mentions_price(comment):
                log.warning("comment from %s mentions a price; replaced by the fallback text", client.model)
                COMMENT_FALLBACKS.labels("price_filter").inc()
                return FALLBACK_COMMENT, FALLBACK_MODEL, tier
            return comment, client.model, tier
        return FALLBACK_COMMENT, FALLBACK_MODEL, None


def _parse_comment(answer: str) -> str | None:
    """The 'comment' text from the model's JSON answer, or None if the answer is not in the agreed format."""
    try:
        comment = json.loads(answer)["comment"]
    except (ValueError, KeyError, TypeError):
        return None
    if not isinstance(comment, str) or not comment.strip():
        return None
    return comment.strip()
