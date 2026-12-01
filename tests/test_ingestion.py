from pathlib import Path

import pytest
import yaml
from helpers import build_stores

from fairtag import ingestion
from fairtag.domain import Gender, Pair
from fairtag.ingestion import IngestionError, load_format, parse_composition, read_catalogue, read_ground_truth
from fairtag.materials import load_material_weights
from fairtag.scoring import score_catalogue

UNIQLO = Path(__file__).parents[1] / "data" / "raw" / "uniqlo"
FMT = load_format(UNIQLO)
HEADER = "product_code,shop_section,title,price_eur,regular_price_eur,fabric_details,url,collected_on,note\n"


def brand_folder(tmp_path: Path, rows: str, **format_changes) -> Path:
    """A brand folder with the Uniqlo format and the given CSV rows."""
    fmt = yaml.safe_load((UNIQLO / "format.yaml").read_text(encoding="utf-8")) | format_changes
    (tmp_path / "format.yaml").write_text(yaml.safe_dump(fmt), encoding="utf-8")
    (tmp_path / fmt["file"]).write_text(HEADER + rows, encoding="utf-8")
    return tmp_path


def row(code="W1", section="Women", title="Women's Crew Neck T-Shirt", price="14.90", fabric="100% Cotton") -> str:
    return f'{code},{section},{title},{price},,"{fabric}",https://shop/{code},2026-11-25,\n'


# ---------------------------------------------------------------- compositions
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("100% Cashmere", {"cashmere": 1.0}),
        ("Body: 100% Cotton/ Pocket Lining: 65% Polyester, 35% Cotton", {"cotton": 1.0}),
        ("Shell: 72% Polyester, 28% Elastomultiester/ Filling: Body: 90% Down",
         {"elastomultiester": 0.28, "polyester": 0.72}),
        ("Body: Face: 54% Polyamide, 46% Polyamide - Recycled Fiber/ Lining: 100% Polyamide", {"polyamide": 1.0}),
        ("[08 DARK GRAY] 90% Polyester - Recycled Fiber, 10% Elastane [Other Colors] 95% Polyester",
         {"elastane": 0.1, "recycled_polyester": 0.9}),
        ("This item ships with one of the below options.\n479000: [62 BLUE] Body: 79% Cotton, 21% Lyocell/ Pocket: 1%",
         {"cotton": 0.79, "lyocell": 0.21}),
    ],
)  # fmt: skip
def test_parse_composition_keeps_only_the_outer_fabric(text, expected):
    assert parse_composition(text, FMT) == expected


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("Machine wash only", "no composition"),
        ("100 Cotton%", "no 'NN% material'"),
        ("60% Cotton, 20% Polyester", "80%"),
        ("Filling: 90% Down, 10% Feathers", "none of the parts"),
    ],
)
def test_parse_composition_rejects_unusable_text(text, message):
    with pytest.raises(IngestionError, match=message):
        parse_composition(text, FMT)


# ---------------------------------------------------------------- the real Uniqlo data
def test_real_uniqlo_catalogue_is_read_completely():
    products = read_catalogue(UNIQLO)
    assert len(products) == 44
    assert {p.brand_id for p in products} == {"uniqlo-at"}
    assert sum(p.gender is Gender.WOMEN for p in products) == 22


def test_every_ground_truth_pair_has_the_same_product_type():
    products = {p.product_id: p for p in read_catalogue(UNIQLO)}
    pairs = read_ground_truth(UNIQLO)
    assert len(pairs) == 20
    for women_id, men_id in pairs:
        assert products[women_id].gender is Gender.WOMEN and products[men_id].gender is Gender.MEN
        assert products[women_id].category == products[men_id].category, (women_id, men_id)


def test_real_uniqlo_pairs_can_be_scored():
    products = {p.product_id: p for p in read_catalogue(UNIQLO)}
    pairs = [Pair(products[w], products[m]) for w, m in read_ground_truth(UNIQLO)]
    result = score_catalogue("uniqlo-at", pairs, load_material_weights())
    assert result.pair_count == 20
    cashmere = next(p for p in result.pairs if p.women_product_id == "E465734-000")
    assert cashmere.gap_pct == pytest.approx(-10.01)  # men pay 99.90 instead of 89.90 for 100 % cashmere


# ---------------------------------------------------------------- invalid catalogues
@pytest.mark.parametrize(
    ("rows", "message"),
    [
        ("", "no products"),
        (row(section="Kids"), "line 2: unknown gender 'Kids'"),
        (row(price="free"), "not a number"),
        (row(price="0"), "must be positive"),
        (row(title="Women's Scarf"), "no product type matches"),
        (row(fabric="100% Kevlar"), "unknown material 'kevlar'"),
        (row() + row(), "line 3: duplicate product id 'W1'"),
    ],
)
def test_invalid_rows_stop_the_import(tmp_path, rows, message):
    with pytest.raises(IngestionError, match=message):
        read_catalogue(brand_folder(tmp_path, rows))


def test_comma_decimal_price_is_accepted(tmp_path):
    assert read_catalogue(brand_folder(tmp_path, row(price='"14,90"')))[0].price == 14.9


def test_missing_column_is_reported(tmp_path):
    folder = brand_folder(tmp_path, row(), columns=FMT.columns | {"name": "product_name"})
    with pytest.raises(IngestionError, match="product_name"):
        read_catalogue(folder)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"columns": {"name": "title"}}, "columns is missing"),
        ({"genders": {"Women": "women"}}, "women and one to men"),
        ({"surprise": 1}, "surprise"),
    ],
)
def test_invalid_format_file_is_rejected(tmp_path, changes, message):
    with pytest.raises(IngestionError, match=message):
        load_format(brand_folder(tmp_path, row(), **changes))


def test_missing_files_are_reported(tmp_path):
    with pytest.raises(IngestionError, match="format.yaml"):
        load_format(tmp_path)
    folder = brand_folder(tmp_path, row())
    (folder / FMT.file).unlink()
    with pytest.raises(IngestionError, match=FMT.file):
        read_catalogue(folder)


def test_ground_truth_problems_are_reported(tmp_path):
    with pytest.raises(IngestionError, match="no ground_truth"):
        read_ground_truth(brand_folder(tmp_path, row(), ground_truth=None))
    folder = brand_folder(tmp_path, row())
    (folder / "ground_truth.csv").write_text("women,men\nW1,M1\n", encoding="utf-8")
    with pytest.raises(IngestionError, match="women_product_code"):
        read_ground_truth(folder)


# ---------------------------------------------------------------- seed command
def test_seed_command_loads_the_catalogue_into_the_database(capsys):
    catalogues, _, _ = build_stores()
    assert ingestion.main([str(UNIQLO)], store=catalogues) == 0
    assert len(catalogues.load_products("uniqlo-at")) == 44
    assert capsys.readouterr().out.startswith("uniqlo-at: 44 products, catalogue version ")
