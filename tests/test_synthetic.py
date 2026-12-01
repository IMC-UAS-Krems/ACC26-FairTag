from pathlib import Path

import pytest

from fairtag import synthetic
from fairtag.domain import Gender, Pair
from fairtag.ingestion import read_catalogue, read_ground_truth
from fairtag.materials import load_material_weights
from fairtag.scoring import material_score, score_pair
from fairtag.synthetic import BrandPlan, Case, Style, SyntheticError, Template

WEIGHTS = load_material_weights()
COMMITTED = Path(__file__).parents[1] / "data" / "synthetic"
ALL_CASES = {case: 1.0 for case in Case}


def build_plan(style=Style.UNIQLO, pairs=40, cases=None, brand_id="testbrand") -> BrandPlan:
    return BrandPlan(brand_id, style, pairs, cases or ALL_CASES)


def generated(tmp_path, plan=None):
    """Generate from the real templates, write, and read back with the normal ingestion."""
    plan = plan or build_plan()
    catalogue = synthetic.generate(plan, synthetic.templates_for(plan.style))
    folder = synthetic.write(catalogue, plan, tmp_path / plan.brand_id)
    products = {p.product_id: p for p in read_catalogue(folder)}
    return catalogue, products, folder


# ---------------------------------------------------------------- readable by the normal ingestion
@pytest.mark.parametrize("style", list(Style))
def test_both_shop_formats_are_read_back_unchanged(tmp_path, style):
    catalogue, products, folder = generated(tmp_path, build_plan(style))
    assert sorted(products.values(), key=lambda p: p.product_id) == sorted(
        catalogue.products, key=lambda p: p.product_id
    )
    assert read_ground_truth(folder) == [(w, m) for w, m, _ in catalogue.truth]


def test_each_pair_is_one_women_and_one_men_product_of_the_same_type(tmp_path):
    catalogue, products, _ = generated(tmp_path)
    for women_id, men_id, _ in catalogue.truth:
        women, men = products[women_id], products[men_id]
        assert (women.gender, men.gender) == (Gender.WOMEN, Gender.MEN)
        assert women.category == men.category


def test_matching_is_not_trivial(tmp_path):
    catalogue, products, _ = generated(tmp_path, build_plan(pairs=60))
    paired = {pid for w, m, _ in catalogue.truth for pid in (w, m)}
    assert set(products) - paired, "products without a counterpart"
    assert any(products[w].name.split(" - ")[0] != products[m].name.split(" - ")[0] for w, m, _ in catalogue.truth)
    assert len({p.name for p in products.values()}) == len(products), "names are unique"


# ---------------------------------------------------------------- planted cases show up in the score
def test_planted_cases_move_the_score_in_the_planned_direction(tmp_path):
    catalogue, products, _ = generated(tmp_path, build_plan(pairs=80))
    seen = set()
    for women_id, men_id, case in catalogue.truth:
        women, men = products[women_id], products[men_id]
        gap = score_pair(Pair(women, men), WEIGHTS).gap_pct
        seen.add(case)
        if case is Case.FAIR:
            assert gap == 0
        elif case is Case.PINK_TAX:
            assert women.price > men.price and women.materials == men.materials and gap > 0
        elif case is Case.CHEAPER_FABRIC:
            assert women.price == men.price and gap > 0
            assert material_score(women.materials, WEIGHTS) < material_score(men.materials, WEIGHTS)
        else:
            assert men.price > women.price and gap < 0
    assert seen == set(Case)


@pytest.mark.parametrize(
    ("materials", "cheap"),
    [({"cotton": 1.0}, "polyester"), ({"polyester": 1.0}, "acrylic"), ({"cotton": 0.79, "lyocell": 0.21}, "polyester")],
)
def test_cheaper_mix_is_whole_percents_and_lower_quality(materials, cheap):
    mix = synthetic.cheaper_mix(materials, WEIGHTS)
    assert cheap in mix and sum(mix.values()) == pytest.approx(1.0)
    assert all(round(share * 100) == share * 100 for share in mix.values())
    assert material_score(mix, WEIGHTS) < material_score(materials, WEIGHTS)


def test_no_cheaper_mix_for_the_cheapest_fibre():
    with pytest.raises(SyntheticError, match="acrylic"):
        synthetic.cheaper_mix({"acrylic": 1.0}, WEIGHTS)


# ---------------------------------------------------------------- determinism and size
def test_same_seed_same_catalogue_other_seed_other_catalogue():
    plan, templates = build_plan(), synthetic.templates_for(Style.UNIQLO)
    assert synthetic.generate(plan, templates) == synthetic.generate(plan, templates)
    assert synthetic.generate(plan, templates, seed=7) != synthetic.generate(plan, templates)


def test_load_test_catalogue_has_ten_thousand_unique_products():
    plan = build_plan(pairs=4651, cases={Case.FAIR: 1.0}, brand_id="loadtest")
    catalogue = synthetic.generate(plan, synthetic.templates_for(Style.UNIQLO))
    assert len(catalogue.products) == 10_000
    assert len({p.product_id for p in catalogue.products}) == len({p.name for p in catalogue.products}) == 10_000


def test_many_products_of_one_template_still_get_unique_names():
    template = Template("Women's Tee", "Men's T-Shirt", "t-shirt", {"cotton": 1.0}, 19.9)
    catalogue = synthetic.generate(build_plan(pairs=300), [template])
    assert len({p.name for p in catalogue.products}) == len(catalogue.products)


@pytest.mark.parametrize(
    ("plan", "templates", "message"),
    [
        (build_plan(pairs=0), None, "at least 1"),
        (build_plan(), [], "no templates"),
        (build_plan(cases={Case.FAIR: 0.0}), None, "case mix"),
        (build_plan(cases={Case.FAIR: -1.0}), None, "case mix"),
    ],
)
def test_invalid_plans_are_rejected(plan, templates, message):
    templates = synthetic.templates_for(Style.UNIQLO) if templates is None else templates
    with pytest.raises(SyntheticError, match=message):
        synthetic.generate(plan, templates)


# ---------------------------------------------------------------- committed demo data and command
@pytest.mark.parametrize("plan", synthetic.DEMO_BRANDS, ids=lambda plan: plan.brand_id)
def test_committed_synthetic_data_is_up_to_date(plan):
    # If this fails after a generator change: python -m fairtag.synthetic data/synthetic
    catalogue = synthetic.generate(plan, synthetic.templates_for(plan.style))
    for name, text in synthetic.render(catalogue, plan).items():
        assert (COMMITTED / plan.brand_id / name).read_text(encoding="utf-8") == text, name


def test_command_writes_the_demo_brands_or_one_large_brand(tmp_path, capsys):
    assert synthetic.main([str(tmp_path / "demo")]) == 0
    assert sorted(p.name for p in (tmp_path / "demo").iterdir()) == sorted(b.brand_id for b in synthetic.DEMO_BRANDS)
    assert synthetic.main([str(tmp_path / "big"), "--pairs", "10", "--brand", "big", "--style", "bershka"]) == 0
    assert len(read_catalogue(tmp_path / "big" / "big")) == 10 * 2 + 2
    assert "big: 22 products" in capsys.readouterr().out
