"""Synthetic catalogues generated from the real collected data (owner: Irena, ADR-023, ADR-025).

The real data (data/raw/uniqlo, data/raw/bershka) is small and mostly fair. To test the
matching agent and the scoring on known answers, this module builds larger catalogues
from the real hand-labelled pairs, with planted pricing cases:

    fair            same materials, same price               -> pair score 100
    pink_tax        same materials, women's version dearer   -> women pay more
    cheaper_fabric  same price, women's version cheaper mix  -> women pay more per quality point
    men_pay_more    same materials, men's version dearer     -> men pay more

Each catalogue is written in the format of the shop it comes from (English Uniqlo-style or
German Bershka-style columns), so the normal ingestion reads it unchanged:

    data/synthetic/<brand>/catalogue.csv     products, shuffled
    data/synthetic/<brand>/format.yaml       how ingestion reads it
    data/synthetic/<brand>/ground_truth.csv  the correct pairs (F1 check, SLO S5)
    data/synthetic/<brand>/cases.csv         the planted case of each pair (score checks)

Commands:

    python -m fairtag.synthetic data/synthetic                    # the committed demo brands
    python -m fairtag.synthetic /tmp/load --pairs 4651               # exactly 10,000 products (N2)

Design notes:
  - Deterministic: the same seed always gives the same files (a test checks the committed
    ones), so results stay comparable between runs.
  - Women's and men's names are not identical (fit variant, colour, and synonyms such as
    "Tee" for "T-Shirt"), and every catalogue contains look-alike products of the same
    type and some products without a counterpart, so matching is not trivial.
  - Prices and compositions follow the real template; only the planted case changes them.
"""

import argparse
import csv
import io
import random
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

import yaml

from fairtag.domain import Gender, Product
from fairtag.ingestion import read_catalogue, read_ground_truth
from fairtag.materials import MaterialWeights, get_material_weights

REAL_DATA = Path(__file__).resolve().parents[4] / "data" / "raw"  # repo root / data / raw
DEFAULT_SEED = 42

# Planted price changes, as factors on the template price. Large enough that each case is
# clearly visible in the score, small enough to look like real shop prices.
PINK_TAX_RANGE = (1.10, 1.35)
MEN_PAY_MORE_RANGE = (1.10, 1.30)
CHEAP_SHARE = 0.5  # share of the women's fabric replaced by a cheaper fibre (cheaper_fabric)
UNPAIRED_SHARE = 0.15  # extra products without a counterpart, relative to the paired ones

FIT_VARIANTS = ("Relaxed", "Slim", "Oversized", "Classic", "Cropped", "Heavyweight", "Ribbed", "Washed", "Soft")
COLOURS = ("Navy", "Black", "Off White", "Olive", "Grey", "Beige", "Brown", "Blue", "Green", "Red", "Pink", "Cream")
# Women's names sometimes use a synonym, as shops do; the format.yaml below knows them all.
SYNONYMS = {"T-Shirt": "Tee", "Jumper": "Sweater", "Trousers": "Pants", "Hoodie": "Hooded Sweatshirt"}
CATEGORIES = {  # first match wins: "t-shirt"/"tee" before "shirt", "hoodie"/"kapuze" before "jumper"
    "t-shirt": ["t-shirt", "tee"],
    "hoodie": ["hoodie", "hooded", "kapuze"],
    "jumper": ["jumper", "sweater", "pullover"],
    "jeans": ["jeans"],
    "trousers": ["trousers", "pants", "hose"],
    "leggings": ["leggings", "tights"],
    "shirt": ["shirt", "hemd", "bluse"],
    "parka": ["parka"],
    "coat": ["coat"],
    "jacket": ["jacket"],
}
GERMAN_MATERIALS = {  # material_weights.yaml name -> Bershka wording
    "cotton": "baumwolle",
    "organic_cotton": "bio-baumwolle",
    "recycled_polyester": "recyceltes polyester",
    "polyester": "polyester",
    "viscose": "viskose",
    "elastane": "elastan",
    "polyamide": "polyamid",
    "acrylic": "acryl",
    "wool": "wolle",
    "cashmere": "kaschmir",
    "linen": "leinen",
    "lyocell": "lyocell",
    "modal": "modal",
    "elastomultiester": "elastomultiester",
}


class SyntheticError(ValueError):
    """The synthetic catalogue cannot be generated as asked."""


class Case(StrEnum):
    FAIR = "fair"
    PINK_TAX = "pink_tax"
    CHEAPER_FABRIC = "cheaper_fabric"
    MEN_PAY_MORE = "men_pay_more"


class Style(StrEnum):
    """Shop format of the written file: Uniqlo-style English or Bershka-style German columns."""

    UNIQLO = "uniqlo"
    BERSHKA = "bershka"


@dataclass(frozen=True)
class Template:
    """One real hand-labelled pair: names, product type, men's materials and price."""

    women_name: str
    men_name: str
    category: str
    materials: dict[str, float]
    price: float


@dataclass(frozen=True)
class BrandPlan:
    """What to generate: brand id, file style, number of pairs and the mix of planted cases."""

    brand_id: str
    style: Style
    pairs: int
    cases: dict[Case, float]  # weights, need not add up to 1


@dataclass(frozen=True)
class Catalogue:
    products: tuple[Product, ...]
    truth: tuple[tuple[str, str, Case], ...]  # (women's id, men's id, planted case)


DEMO_BRANDS = (
    BrandPlan("fairline", Style.UNIQLO, pairs=20, cases={Case.FAIR: 1.0}),
    BrandPlan(
        "pinkprice",
        Style.UNIQLO,
        pairs=30,
        cases={Case.PINK_TAX: 0.6, Case.CHEAPER_FABRIC: 0.25, Case.FAIR: 0.15},
    ),
    BrandPlan(
        "modehaus",
        Style.BERSHKA,
        pairs=20,
        cases={Case.FAIR: 0.4, Case.PINK_TAX: 0.2, Case.CHEAPER_FABRIC: 0.2, Case.MEN_PAY_MORE: 0.2},
    ),
)


# ------------------------------------------------------------------ templates from the real data
def load_templates(folder: str | Path) -> list[Template]:
    """The real ground-truth pairs of one brand folder as templates."""
    products = {p.product_id: p for p in read_catalogue(folder)}
    templates = []
    for women_id, men_id in read_ground_truth(folder):
        women, men = products[women_id], products[men_id]
        templates.append(Template(women.name, men.name, men.category, dict(men.materials), men.price))
    return templates


# ------------------------------------------------------------------ generation
def generate(
    plan: BrandPlan,
    templates: Sequence[Template],
    weights: MaterialWeights | None = None,
    seed: int = DEFAULT_SEED,
) -> Catalogue:
    """Build one synthetic catalogue; the same plan, templates and seed always give the same result."""
    if plan.pairs < 1:
        raise SyntheticError(f"pairs must be at least 1, got {plan.pairs}")
    if not templates:
        raise SyntheticError("no templates: the real data has no labelled pairs")
    if not plan.cases or any(w < 0 for w in plan.cases.values()) or sum(plan.cases.values()) == 0:
        raise SyntheticError(f"invalid case mix {plan.cases!r}")
    weights = weights or get_material_weights()
    rng = random.Random(f"{seed}:{plan.brand_id}")
    names = _NameMaker(rng)
    ids = iter(range(1, 10**9))

    def new_id() -> str:
        return f"{plan.brand_id[:3].upper()}{next(ids):06d}"

    products: list[Product] = []
    truth: list[tuple[str, str, Case]] = []
    cases, case_weights = list(plan.cases), list(plan.cases.values())
    for _ in range(plan.pairs):
        template = rng.choice(templates)
        case = rng.choices(cases, case_weights)[0]
        women_name, men_name = names.pair(template)
        women_price, men_price, women_materials = _planted(case, template, weights, rng)
        women = _product(plan, new_id(), women_name, Gender.WOMEN, women_price, women_materials, template)
        men = _product(plan, new_id(), men_name, Gender.MEN, men_price, template.materials, template)
        products += [women, men]
        truth.append((women.product_id, men.product_id, case))

    for _ in range(round(plan.pairs * UNPAIRED_SHARE)):  # look-alikes without a counterpart
        template = rng.choice(templates)
        gender = rng.choice([Gender.WOMEN, Gender.MEN])
        women_name, men_name = names.pair(template)
        name = women_name if gender is Gender.WOMEN else men_name
        products.append(_product(plan, new_id(), name, gender, template.price, template.materials, template))

    rng.shuffle(products)
    return Catalogue(tuple(products), tuple(sorted(truth)))


def _planted(
    case: Case, t: Template, weights: MaterialWeights, rng: random.Random
) -> tuple[float, float, dict[str, float]]:
    """(women's price, men's price, women's materials) for one planted case."""
    base = t.price
    if case is Case.PINK_TAX:
        return _shop_price(base * rng.uniform(*PINK_TAX_RANGE)), base, t.materials
    if case is Case.MEN_PAY_MORE:
        return base, _shop_price(base * rng.uniform(*MEN_PAY_MORE_RANGE)), t.materials
    if case is Case.CHEAPER_FABRIC:
        return base, base, cheaper_mix(t.materials, weights)
    return base, base, t.materials


def cheaper_mix(materials: dict[str, float], weights: MaterialWeights) -> dict[str, float]:
    """Replace CHEAP_SHARE of the fabric with the cheapest fibre that lowers the material score."""
    current = sum(share * weights.value(m) for m, share in materials.items())
    for cheap in ("polyester", "acrylic"):
        mix = {m: share * (1 - CHEAP_SHARE) for m, share in materials.items()}
        mix[cheap] = mix.get(cheap, 0.0) + CHEAP_SHARE
        if sum(share * weights.value(m) for m, share in mix.items()) < current:
            return _whole_percents(mix)
    raise SyntheticError(f"no cheaper mix for {materials!r}")


def _whole_percents(materials: dict[str, float]) -> dict[str, float]:
    """Round shares to whole percents that still add up to 100 (largest remainder)."""
    exact = {m: share * 100 for m, share in materials.items()}
    whole = {m: int(v) for m, v in exact.items()}
    for m in sorted(exact, key=lambda m: whole[m] - exact[m])[: 100 - sum(whole.values())]:
        whole[m] += 1
    return {m: whole[m] / 100 for m in sorted(whole) if whole[m]}


def _shop_price(price: float) -> float:
    """Round to a shop-like price ending in .90 (29.90, 34.90)."""
    return max(int(price), 1) + 0.9


def _product(plan, pid, name, gender, price, materials, t: Template) -> Product:
    return Product(pid, plan.brand_id, name, t.category, gender, round(price, 2), dict(materials))


class _NameMaker:
    """Unique names: real name + fit variant + colour; women's names sometimes use a synonym."""

    def __init__(self, rng: random.Random) -> None:
        self._rng = rng
        self._used: set[str] = set()

    def pair(self, t: Template) -> tuple[str, str]:
        for _ in range(100):
            suffix = f"{self._rng.choice(FIT_VARIANTS)} {self._rng.choice(COLOURS)}"
            if f"{t.men_name}|{suffix}" not in self._used:
                break
        else:  # many products of one template (load test): add a series number
            suffix = f"{suffix} {len(self._used) + 1}"
        self._used.add(f"{t.men_name}|{suffix}")
        women = t.women_name
        if self._rng.random() < 0.5:
            for word, synonym in SYNONYMS.items():
                women = women.replace(word, synonym)
        return f"{women} - {suffix}", f"{t.men_name} - {suffix}"


# ------------------------------------------------------------------ writing
COLUMNS = {
    Style.UNIQLO: {
        "product_id": "product_code",
        "gender": "shop_section",
        "name": "title",
        "price": "price_eur",
        "materials": "fabric_details",
    },
    Style.BERSHKA: {
        "product_id": "ref",
        "gender": "abteilung",
        "name": "artikel",
        "price": "preis_eur",
        "materials": "zusammensetzung",
    },
}
GENDER_WORDS = {Style.UNIQLO: {"Women": "women", "Men": "men"}, Style.BERSHKA: {"Damen": "women", "Herren": "men"}}


def write(catalogue: Catalogue, plan: BrandPlan, folder: str | Path) -> Path:
    """Write the catalogue in its shop's format, plus format.yaml, ground_truth.csv and cases.csv."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in render(catalogue, plan).items():
        (folder / name).write_text(text, encoding="utf-8", newline="")
    return folder


def render(catalogue: Catalogue, plan: BrandPlan) -> dict[str, str]:
    """File name -> file content (kept separate from write() so the tests compare text)."""
    columns = COLUMNS[plan.style]
    gender_word = {v: k for k, v in GENDER_WORDS[plan.style].items()}
    rows = [
        {
            columns["product_id"]: p.product_id,
            columns["gender"]: gender_word[p.gender.value],
            columns["name"]: p.name,
            columns["price"]: f"{p.price:.2f}",
            columns["materials"]: _composition(p.materials, plan.style),
        }
        for p in catalogue.products
    ]
    return {
        "catalogue.csv": _csv(list(columns.values()), rows),
        "format.yaml": _format_yaml(plan),
        "ground_truth.csv": _csv(
            ["women_product_code", "men_product_code", "certainty"],
            [{"women_product_code": w, "men_product_code": m, "certainty": "planted"} for w, m, _ in catalogue.truth],
        ),
        "cases.csv": _csv(
            ["women_product_code", "men_product_code", "case"],
            [{"women_product_code": w, "men_product_code": m, "case": c.value} for w, m, c in catalogue.truth],
        ),
    }


def _composition(materials: dict[str, float], style: Style) -> str:
    items = sorted(materials.items(), key=lambda item: (-item[1], item[0]))
    if style is Style.BERSHKA:
        return "AUSSEN: " + ", ".join(f"{round(s * 100)}% {GERMAN_MATERIALS[m]}" for m, s in items)
    return ", ".join(f"{round(s * 100)}% {m.replace('_', ' ').title()}" for m, s in items)


def _csv(header: list[str], rows: list[dict[str, str]]) -> str:
    out = io.StringIO()
    writer = csv.DictWriter(out, header, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


def _format_yaml(plan: BrandPlan) -> str:
    content = {
        "brand_id": plan.brand_id,
        "file": "catalogue.csv",
        "ground_truth": "ground_truth.csv",
        "columns": COLUMNS[plan.style],
        "genders": GENDER_WORDS[plan.style],
        "main_parts": ["aussen"] if plan.style is Style.BERSHKA else [],
        "material_aliases": {v: k for k, v in GERMAN_MATERIALS.items()} if plan.style is Style.BERSHKA else {},
        "categories": CATEGORIES,
    }
    header = "# Generated by fairtag.synthetic (do not edit by hand): how ingestion reads this brand.\n"
    return header + yaml.safe_dump(content, sort_keys=False, allow_unicode=True)


# ------------------------------------------------------------------ command
def templates_for(style: Style, real_data: Path = REAL_DATA) -> list[Template]:
    return load_templates(real_data / style.value)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m fairtag.synthetic", description=__doc__.splitlines()[0])
    parser.add_argument("out", help="output folder, e.g. data/synthetic")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument(
        "--pairs", type=int, help="one brand with this many pairs (4651 gives 10,000 products for the load test)"
    )
    parser.add_argument("--brand", default="loadtest", help="brand id when --pairs is given")
    parser.add_argument("--style", type=Style, choices=list(Style), default=Style.UNIQLO)
    args = parser.parse_args(argv)

    if args.pairs is None:
        plans = DEMO_BRANDS
    else:
        mix = {Case.FAIR: 0.4, Case.PINK_TAX: 0.3, Case.CHEAPER_FABRIC: 0.2, Case.MEN_PAY_MORE: 0.1}
        plans = (BrandPlan(args.brand, args.style, args.pairs, mix),)
    for plan in plans:
        catalogue = generate(plan, templates_for(plan.style), seed=args.seed)
        folder = write(catalogue, plan, Path(args.out) / plan.brand_id)
        print(f"{plan.brand_id}: {len(catalogue.products)} products, {len(catalogue.truth)} pairs -> {folder}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
