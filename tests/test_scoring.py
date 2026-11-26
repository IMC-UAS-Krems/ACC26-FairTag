import json
import random
from dataclasses import replace
from pathlib import Path

import pytest

from fairtag import sample
from fairtag.domain import Gender, Pair, Product
from fairtag.materials import load_material_weights
from fairtag.scoring import (
    SCORING_VERSION,
    ScoringError,
    material_score,
    score_catalogue,
    score_pair,
)

WEIGHTS = load_material_weights()
SAMPLE_FILE = Path(__file__).parents[1] / "docs" / "data-ai" / "sample_audit.json"


def product(pid="W1", gender=Gender.WOMEN, price=20.0, materials=None, category="t-shirt"):
    return Product(pid, "b", pid, category, gender, price, materials or {"cotton": 1.0})


def pair(price_w=20.0, mat_w=None, price_m=20.0, mat_m=None, category="t-shirt", wid="W1", mid="M1"):
    return Pair(
        product(wid, Gender.WOMEN, price_w, mat_w, category),
        product(mid, Gender.MEN, price_m, mat_m, category),
    )


# ---------------------------------------------------------------- material score
def test_material_score_blend():
    assert material_score({"cotton": 0.6, "polyester": 0.4}, WEIGHTS) == pytest.approx(4.8)


def test_material_score_accepts_rounding_in_shares():
    assert material_score({"cotton": 0.333, "linen": 0.333, "wool": 0.333}, WEIGHTS) == pytest.approx(7.659)


@pytest.mark.parametrize(
    ("materials", "message"),
    [
        ({}, "no material"),
        ({"cotton": 0.5}, "add up to 1"),
        ({"cotton": 0.7, "polyester": 0.7}, "add up to 1"),
        ({"cotton": 0.0, "polyester": 1.0}, "between 0 and 1"),
        ({"cotton": 60, "polyester": 40}, "between 0 and 1"),
        ({"kevlar": 1.0}, "kevlar"),
    ],
)
def test_material_score_rejects_bad_input(materials, message):
    with pytest.raises(ScoringError, match=message):
        material_score(materials, WEIGHTS)


def test_material_score_zero_value_material(tmp_path):
    f = tmp_path / "w.yaml"
    f.write_text("materials:\n  paper: 0\n")
    with pytest.raises(ScoringError, match="material score is 0"):
        material_score({"paper": 1.0}, load_material_weights(f))


# ---------------------------------------------------------------- pair score
def test_readme_example_pink_tax_with_cheaper_material():
    # docs/README.md: women's tee EUR 25, 100 % polyester vs men's tee EUR 20, 100 % cotton
    s = score_pair(pair(25, {"polyester": 1.0}, 20, {"cotton": 1.0}), WEIGHTS)
    assert (s.material_score_w, s.material_score_m) == (3.0, 6.0)
    assert (s.price_per_quality_w, s.price_per_quality_m) == (8.33, 3.33)
    assert s.gap_pct == 150.0
    assert s.score == 0.0
    assert s.fair_price_w == 10.0


def test_identical_products_are_perfectly_fair():
    s = score_pair(pair(), WEIGHTS)
    assert (s.gap_pct, s.score, s.fair_price_w) == (0.0, 100.0, 20.0)


def test_men_paying_more_also_lowers_the_score():
    s = score_pair(pair(40, None, 45, None), WEIGHTS)
    assert s.gap_pct == pytest.approx(-11.11)
    assert s.score == pytest.approx(88.89)


def test_same_price_cheaper_material_is_detected():
    s = score_pair(pair(40, {"cotton": 0.5, "polyester": 0.5}, 40, {"cotton": 0.8, "polyester": 0.2}), WEIGHTS)
    assert s.gap_pct == 20.0
    assert s.score == 80.0


def test_score_never_below_zero():
    assert score_pair(pair(100, {"acrylic": 1.0}, 10, {"linen": 1.0}), WEIGHTS).score == 0.0


@pytest.mark.parametrize("price", [0, -5])
def test_non_positive_price_rejected(price):
    with pytest.raises(ScoringError, match="price"):
        score_pair(pair(price_w=price), WEIGHTS)


def test_match_details_are_kept():
    p = replace(pair(), confidence=0.876, reason="same cut")
    s = score_pair(p, WEIGHTS)
    assert (s.match_confidence, s.match_reason) == (0.88, "same cut")


# ---------------------------------------------------------------- catalogue score
def test_catalogue_aggregates_per_category_and_overall():
    result = score_catalogue(
        "b",
        [
            pair(20, None, 20, None, "t-shirt", "W1", "M1"),  # 100
            pair(24, None, 20, None, "t-shirt", "W2", "M2"),  # G = 20 -> 80
            pair(45, None, 50, None, "jeans", "W3", "M3"),  # G = -10 -> 90
        ],
        WEIGHTS,
    )
    assert result.pair_count == 3
    assert result.score == 90.0
    assert [c.category for c in result.categories] == ["jeans", "t-shirt"]
    jeans, tees = result.categories
    assert (jeans.score, jeans.men_pay_more, jeans.women_pay_more) == (90.0, 1, 0)
    assert (tees.score, tees.mean_gap_pct, tees.mean_abs_gap_pct, tees.women_pay_more) == (90.0, 10.0, 10.0, 1)


def test_empty_catalogue_has_no_score():
    result = score_catalogue("b", [], WEIGHTS)
    assert (result.score, result.pair_count, result.categories, result.pairs) == (None, 0, (), ())


def test_uses_config_weights_by_default():
    assert score_catalogue("b", [pair()]).score == 100.0


def test_to_dict_is_json_ready():
    data = score_catalogue("b", [pair()], WEIGHTS).to_dict()
    assert data["scoring_version"] == SCORING_VERSION
    assert data["pairs"][0]["women_product_id"] == "W1"
    assert isinstance(data["categories"], list)
    json.dumps(data)


# ---------------------------------------------------------------- determinism (N1)
def test_same_input_gives_identical_output_100_times():
    pairs = sample.sample_pairs()
    first = score_catalogue("b", pairs, WEIGHTS).to_dict()
    for _ in range(100):
        assert score_catalogue("b", pairs, WEIGHTS).to_dict() == first


def test_order_of_pairs_and_materials_does_not_matter():
    pairs = sample.sample_pairs()
    expected = score_catalogue("b", pairs, WEIGHTS).to_dict()
    rng = random.Random(42)
    for _ in range(20):
        shuffled = []
        for p in rng.sample(pairs, len(pairs)):
            items = list(p.women.materials.items())
            materials = dict(rng.sample(items, len(items)))
            shuffled.append(replace(p, women=replace(p.women, materials=materials)))
        assert score_catalogue("b", shuffled, WEIGHTS).to_dict() == expected


# ---------------------------------------------------------------- sample JSON for the report/frontend
def test_committed_sample_json_is_up_to_date():
    # If this fails after a scoring change: python -m fairtag.sample docs/data-ai/sample_audit.json
    assert SAMPLE_FILE.read_text(encoding="utf-8") == sample.to_json(sample.sample_audit())


def test_sample_main_prints_and_writes(tmp_path, capsys):
    assert sample.main([]) == 0
    assert json.loads(capsys.readouterr().out)["brand_id"] == sample.BRAND
    out = tmp_path / "s.json"
    assert sample.main([str(out)]) == 0
    assert json.loads(out.read_text())["result"]["pair_count"] == 5
