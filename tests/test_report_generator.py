"""Tests for the report generator with a fake Ollama server (no real model needed).

Input is the saved audit result from docs/data-ai/sample_audit.json.
"""

import json
from pathlib import Path

import httpx
import pytest

from fairtag.config import Settings
from fairtag.domain import ModelTier
from fairtag.matching import OllamaClient
from fairtag.report_generator import (
    CAUSE_COLOURS,
    FAIR_PRICE_LABEL,
    FALLBACK_COMMENT,
    FALLBACK_MODEL,
    PlotlyReportGenerator,
    ReportError,
    gap_cause,
    mentions_price,
)

SAMPLE = Path(__file__).parents[1] / "docs" / "data-ai" / "sample_audit.json"
LARGE, SMALL = "http://large:11434", "http://small:11434"
GOOD_COMMENT = "Women's t-shirts show the biggest gap; jeans are close to fair."


def sample_result() -> dict:
    """The saved CatalogueScore.to_dict() of the sample audit."""
    return json.loads(SAMPLE.read_text())["result"]


def answer(comment: str) -> httpx.Response:
    return httpx.Response(200, json={"message": {"role": "assistant", "content": json.dumps({"comment": comment})}})


def down(request: httpx.Request) -> httpx.Response:
    return httpx.Response(503)


def generator(large=None, small=None) -> tuple[PlotlyReportGenerator, list[httpx.Request]]:
    """A generator whose two models are fake handlers; both answer GOOD_COMMENT unless replaced."""
    handlers = {"large": large or (lambda r: answer(GOOD_COMMENT)), "small": small or (lambda r: answer(GOOD_COMMENT))}
    calls: list[httpx.Request] = []

    def route(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return handlers[request.url.host](request)

    client = httpx.Client(transport=httpx.MockTransport(route))
    return PlotlyReportGenerator(OllamaClient(LARGE, "big", client), OllamaClient(SMALL, "tiny", client)), calls


def section(report: dict, chart_id: str) -> dict:
    return next(s for s in report["sections"] if s["id"] == chart_id)


# ---------------------------------------------------------------- content
def test_report_has_overall_score_and_score_per_product_type():
    report = generator()[0].generate(sample_result(), ModelTier.SMALL)
    assert report["score"] == 82.39
    assert report["score_by_type"] == {"hoodie": 80.0, "jeans": 94.1, "t-shirt": 71.86}


def test_report_has_three_charts_that_can_be_stored_as_json():
    report = generator()[0].generate(sample_result(), ModelTier.SMALL)
    assert [s["id"] for s in report["sections"]] == ["score_by_type", "biggest_gaps", "gap_causes"]
    assert all(s["chart"]["data"] for s in report["sections"])
    assert json.loads(json.dumps(report)) == report


def test_biggest_gaps_chart_shows_the_largest_gap_first():
    chart = section(generator()[0].generate(sample_result(), ModelTier.SMALL), "biggest_gaps")["chart"]
    gaps = chart["data"][0]["x"]
    assert gaps[0] == 56.27  # the polyester t-shirt
    assert [abs(g) for g in gaps] == sorted((abs(g) for g in gaps), reverse=True)


def test_each_pair_gets_the_right_cause():
    causes = {p["women_name"]: p["cause"] for p in generator()[0].generate(sample_result(), ModelTier.SMALL)["pairs"]}
    assert causes["Zip Hoodie Women"] == "material"  # same price, less cotton
    assert causes["Slim Jeans Women"] == "price"  # same material, different price
    assert causes["Essential Crew T-Shirt Women"] == "none"  # gap 0
    assert "both" in causes.values()  # the other t-shirt: higher price and cheaper fabric


def test_cause_chart_shows_no_gap_in_grey_and_each_cause_in_its_own_colour():
    chart = section(generator()[0].generate(sample_result(), ModelTier.SMALL), "gap_causes")["chart"]
    colours = {trace["name"]: trace["marker"]["color"] for trace in chart["data"]}
    assert colours == CAUSE_COLOURS
    assert colours["none"] == "#b0b0b0"  # grey: no gap is not bad news
    assert len(set(colours.values())) == 4


def test_gaps_chart_keeps_the_pair_names_readable():
    report = generator()[0].generate(sample_result(), ModelTier.SMALL)
    layout = section(report, "biggest_gaps")["chart"]["layout"]
    assert layout["xaxis"]["tickangle"] == 0
    assert layout["yaxis"]["automargin"] is True
    assert layout["height"] > 300  # one row per pair, not squeezed


def test_cause_is_none_when_the_gap_is_tiny():
    assert (
        gap_cause({"gap_pct": 0.2, "price_w": 10, "price_m": 12, "material_score_w": 5, "material_score_m": 6})
        == "none"
    )


def test_fair_price_is_labelled_as_analysis_not_a_recommendation():
    pair = generator()[0].generate(sample_result(), ModelTier.SMALL)["pairs"][0]
    assert pair["fair_price_w"] == {"label": FAIR_PRICE_LABEL, "value": 33.32}
    assert FAIR_PRICE_LABEL == "price at which the gap would be 0"


# ---------------------------------------------------------------- LLM comments
def test_each_chart_gets_a_comment_and_the_prompt_forbids_price_suggestions():
    gen, calls = generator()
    report = gen.generate(sample_result(), ModelTier.SMALL)
    assert [s["comment"] for s in report["sections"]] == [GOOD_COMMENT] * 3
    body = json.loads(calls[0].content)
    assert "Never suggest a price" in body["messages"][0]["content"]
    assert body["options"] == {"temperature": 0, "seed": 42}


@pytest.mark.parametrize(
    "comment",
    ["The hoodie would be fair at €33.32.", "Women pay 5 EUR more.", "The brand should lower the price of the tee."],
)
def test_a_comment_with_a_price_or_price_advice_is_replaced_by_the_fallback(comment):
    assert mentions_price(comment)
    report = generator(small=lambda r: answer(comment))[0].generate(sample_result(), ModelTier.SMALL)
    assert all(s["comment"] == FALLBACK_COMMENT for s in report["sections"])
    assert all(s["comment_model"] == FALLBACK_MODEL for s in report["sections"])


def test_a_normal_comment_with_a_gap_percentage_is_kept():
    assert not mentions_price("Women pay 28.14 % more for t-shirts of the same quality.")


@pytest.mark.parametrize("content", ["not json", '{"text": "hi"}', '{"comment": "  "}'])
def test_an_answer_in_the_wrong_format_gets_the_fallback(content):
    bad = lambda r: httpx.Response(200, json={"message": {"content": content}})  # noqa: E731
    report = generator(small=bad)[0].generate(sample_result(), ModelTier.SMALL)
    assert report["comment_model"] == FALLBACK_MODEL


def many_pairs(n: int) -> dict:
    """The sample result with its pairs copied until there are n (new product ids)."""
    result = sample_result()
    pairs = result["pairs"]
    result["pairs"] = [dict(pairs[i % len(pairs)], women_product_id=f"W-{i:04d}") for i in range(n)]
    return result


def cause_prompt(result: dict) -> str:
    gen, calls = generator()
    gen.generate(result, ModelTier.SMALL)
    return json.loads(calls[2].content)["messages"][1]["content"]  # third comment = gap_causes


def test_cause_comment_gets_the_counts_per_product_type_not_every_pair():
    prompt = cause_prompt(sample_result())
    counts = json.loads(prompt.split("Data: ", 1)[1])
    assert counts == {
        "hoodie": {"material": 1},
        "jeans": {"material": 1, "price": 1},
        "t-shirt": {"both": 1, "none": 1},
    }


def test_prompt_size_does_not_grow_with_the_number_of_pairs():
    small, large = cause_prompt(many_pairs(5)), cause_prompt(many_pairs(2000))
    assert len(large) <= len(small) + 20  # only the counts get more digits


# ---------------------------------------------------------------- model choice
def test_large_tier_with_a_ready_large_model_names_the_large_model():
    gen, calls = generator()
    report = gen.generate(sample_result(), ModelTier.LARGE)
    assert report["comment_model"] == "big"
    assert {c.url.host for c in calls} == {"large"}


def test_large_tier_with_large_model_down_falls_back_to_the_small_model():
    gen, calls = generator(large=down)
    report = gen.generate(sample_result(), ModelTier.LARGE)
    assert report["comment_model"] == "tiny"
    assert report["requested_tier"] == "large"
    assert [c.url.host for c in calls] == ["large", "small", "small", "small"]  # large is tried once only


def test_no_model_answering_still_gives_a_full_report_with_fallback_comments():
    gen, calls = generator(large=down, small=down)
    report = gen.generate(sample_result(), ModelTier.LARGE)
    assert len(report["sections"]) == 3
    assert all(s["chart"]["data"] and s["comment"] == FALLBACK_COMMENT for s in report["sections"])
    assert report["comment_model"] == FALLBACK_MODEL
    assert len(calls) == 2  # gives up after one try per model, not once per chart


# ---------------------------------------------------------------- determinism and bad input
def test_same_input_gives_the_same_report():
    gen, _ = generator()
    assert gen.generate(sample_result(), ModelTier.SMALL) == gen.generate(sample_result(), ModelTier.SMALL)


def _without(field: str, where: str) -> dict:
    result = sample_result()
    target = result if where == "result" else result[where][0]
    del target[field]
    return result


@pytest.mark.parametrize(
    ("field", "where"), [("pairs", "result"), ("score", "result"), ("score", "categories"), ("fair_price_w", "pairs")]
)
def test_missing_fields_raise_a_value_error(field, where):
    with pytest.raises(ValueError, match=field):
        generator()[0].generate(_without(field, where), ModelTier.SMALL)


def test_a_pair_that_is_not_an_object_raises_a_report_error():
    result = sample_result()
    result["pairs"] = ["oops"]
    with pytest.raises(ReportError):
        generator()[0].generate(result, ModelTier.SMALL)


def test_from_settings_uses_the_configured_models():
    gen = PlotlyReportGenerator.from_settings(Settings())
    assert (gen.models[ModelTier.LARGE].model, gen.models[ModelTier.SMALL].model) == ("llama3.2:3b", "qwen2.5:0.5b")
