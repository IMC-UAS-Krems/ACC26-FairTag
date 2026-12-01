"""Catalogue ingestion: reads a brand's file in its own format into the database (owner: Irena, F1, ADR-023).

    data/raw/<brand>/format.yaml   how to read this brand (columns, wording, product types)
    data/raw/<brand>/<file>.csv    the catalogue as collected
            |
    read_catalogue()   one Product per row; anything invalid stops the import (fail loudly)
            |
    CatalogueStore.replace_catalogue()   one transaction per brand (fairtag.storage)

Seed command (before the demo, or after collecting new data):

    python -m fairtag.ingestion data/raw/uniqlo [more brand folders]   # uses DATABASE_URL

Design notes:
  - Brands write compositions differently. Everything brand-specific is in format.yaml
    (policy); this module only applies it (mechanism).
  - Only the outer fabric is scored: "Body: 100% Cotton/ Pocket Lining: 65% Polyester"
    gives {"cotton": 1.0}. When the page lists one composition per colour or product
    number, the first one is used.
  - Every material must exist in material_weights.yaml, so bad data never reaches the
    database or the scoring.
"""

import argparse
import csv
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from fairtag.domain import Gender, Product
from fairtag.materials import MaterialWeights, get_material_weights, normalise
from fairtag.scoring import SHARE_TOLERANCE

if TYPE_CHECKING:  # pragma: no cover - only for the type hint; the real store is built in main()
    from fairtag.storage import SqlCatalogueStore

FORMAT_FILE = "format.yaml"
REQUIRED_COLUMNS = frozenset({"product_id", "name", "price", "gender", "materials"})  # every Product needs them

PERCENT_ITEM = re.compile(r"(\d+(?:[.,]\d+)?)\s*%\s*([^,%]+?)\s*(?=,|$)")  # "35% Acrylic"
PART_LABEL = re.compile(r"([A-Za-z][A-Za-z ]*):")  # "Body:", "Pocket Lining:"
PRODUCT_NUMBERS = re.compile(r"^\s*\d[\d,\s]*:\s*")  # "479000: " before one of several options
COLOUR_LABEL = re.compile(r"^\s*\[[^\]]*\]\s*")  # "[08 DARK GRAY] "


class IngestionError(ValueError):
    """A catalogue or its format file is invalid; nothing is imported."""


class CatalogueFormat(BaseModel):
    """Contents of a brand's format.yaml, validated when it is read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    brand_id: str = Field(min_length=1)
    file: str = Field(min_length=1)
    ground_truth: str | None = None
    columns: dict[str, str]
    genders: dict[str, Gender]
    main_parts: list[str] = []
    material_aliases: dict[str, str] = {}
    categories: dict[str, list[str]] = Field(min_length=1)

    @field_validator("main_parts")
    @classmethod
    def _lower_parts(cls, parts: list[str]) -> list[str]:
        return [p.strip().lower() for p in parts]

    @field_validator("material_aliases")
    @classmethod
    def _lower_aliases(cls, aliases: dict[str, str]) -> dict[str, str]:
        return {k.strip().lower(): v for k, v in aliases.items()}

    @model_validator(mode="after")
    def _complete(self) -> "CatalogueFormat":
        missing = sorted(REQUIRED_COLUMNS - self.columns.keys())
        if missing:
            raise ValueError(f"columns is missing {missing}")
        if set(self.genders.values()) != {Gender.WOMEN, Gender.MEN}:
            raise ValueError("genders must map at least one value to women and one to men")
        return self


# ------------------------------------------------------------------ reading
def load_format(directory: str | Path) -> CatalogueFormat:
    path = Path(directory) / FORMAT_FILE
    try:
        return CatalogueFormat.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (OSError, yaml.YAMLError, ValidationError) as exc:
        raise IngestionError(f"cannot read {path}: {exc}") from exc


def _read_rows(path: Path) -> list[dict[str, str]]:
    try:
        with path.open(encoding="utf-8", newline="") as f:
            return list(csv.DictReader(f))
    except OSError as exc:
        raise IngestionError(f"cannot read {path}: {exc}") from exc


def read_catalogue(directory: str | Path, weights: MaterialWeights | None = None) -> list[Product]:
    """All products of a brand folder, sorted by product id. Raises IngestionError on the first bad row."""
    fmt = load_format(directory)
    weights = weights or get_material_weights()
    path = Path(directory) / fmt.file
    rows = _read_rows(path)
    if not rows:
        raise IngestionError(f"{path}: no products")
    missing = sorted(set(fmt.columns.values()) - rows[0].keys())
    if missing:
        raise IngestionError(f"{path}: columns {missing} not found")

    products: dict[str, Product] = {}
    for line, row in enumerate(rows, start=2):  # line 1 is the header
        try:
            product = _product(row, fmt, weights)
        except (IngestionError, KeyError) as exc:
            raise IngestionError(f"{path}, line {line}: {exc.args[0]}") from exc
        if product.product_id in products:
            raise IngestionError(f"{path}, line {line}: duplicate product id {product.product_id!r}")
        products[product.product_id] = product
    return [products[pid] for pid in sorted(products)]


def read_ground_truth(directory: str | Path) -> list[tuple[str, str]]:
    """The correct (women's id, men's id) pairs of a brand folder, for the AI evaluation (SLO S5)."""
    fmt = load_format(directory)
    if fmt.ground_truth is None:
        raise IngestionError(f"{directory}: format.yaml names no ground_truth file")
    rows = _read_rows(Path(directory) / fmt.ground_truth)
    try:
        return sorted((row["women_product_code"], row["men_product_code"]) for row in rows)
    except KeyError as exc:
        raise IngestionError(f"{fmt.ground_truth}: missing column {exc.args[0]!r}") from exc


# ------------------------------------------------------------------ one row
def _product(row: dict[str, str], fmt: CatalogueFormat, weights: MaterialWeights) -> Product:
    col = fmt.columns
    gender_text = row[col["gender"]].strip()
    if gender_text not in fmt.genders:
        raise IngestionError(f"unknown gender {gender_text!r}")
    name = row[col["name"]].strip()
    materials = parse_composition(row[col["materials"]], fmt)
    for material in materials:
        weights.value(material)  # raises KeyError for a material missing from the config
    return Product(
        product_id=row[col["product_id"]].strip(),
        brand_id=fmt.brand_id,
        name=name,
        category=category_of(name, fmt),
        gender=fmt.genders[gender_text],
        price=_price(row[col["price"]]),
        materials=materials,
    )


def _price(text: str) -> float:
    try:
        price = float(text.strip().replace(",", "."))
    except ValueError as exc:
        raise IngestionError(f"price {text!r} is not a number") from exc
    if price <= 0:
        raise IngestionError(f"price must be positive, got {text!r}")
    return price


def category_of(name: str, fmt: CatalogueFormat) -> str:
    """Product type from the name: the first category in format.yaml with a matching keyword."""
    lower = name.lower()
    for category, keywords in fmt.categories.items():
        if any(keyword.lower() in lower for keyword in keywords):
            return category
    raise IngestionError(f"no product type matches {name!r}; add a keyword to format.yaml")


def parse_composition(text: str, fmt: CatalogueFormat) -> dict[str, float]:
    """'Body: 79% Cotton, 21% Lyocell/ Pocket Lining: ...' -> {'cotton': 0.79, 'lyocell': 0.21}."""
    part = _main_part(_first_option(text), fmt.main_parts)
    shares: dict[str, float] = {}
    for percent, material in PERCENT_ITEM.findall(part):
        key = normalise(fmt.material_aliases.get(material.strip().lower(), material))
        shares[key] = shares.get(key, 0.0) + float(percent.replace(",", ".")) / 100
    if not shares:
        raise IngestionError(f"no 'NN% material' in {text!r}")
    if abs(sum(shares.values()) - 1) > SHARE_TOLERANCE:
        raise IngestionError(f"shares add up to {sum(shares.values()):.0%}, not 100%, in {text!r}")
    return {key: round(shares[key], 4) for key in sorted(shares)}


def _first_option(text: str) -> str:
    lines = [line for line in text.splitlines() if "%" in line]
    if not lines:
        raise IngestionError(f"no composition in {text!r}")
    option = COLOUR_LABEL.sub("", PRODUCT_NUMBERS.sub("", lines[0]))
    return option.split("[")[0]  # a second "[colour]" starts the next variant


def _main_part(option: str, main_parts: list[str]) -> str:
    parts = [p for p in option.split("/") if p.strip()]
    if not any(PART_LABEL.search(p) for p in parts):
        return option  # "57% Acrylic, 28% Viscose": no parts named
    for part in parts:
        if any(label.strip().lower() in main_parts for label in PART_LABEL.findall(part)):
            return part
    raise IngestionError(f"none of the parts {main_parts} found in {option!r}")


# ------------------------------------------------------------------ seed command
def main(argv: list[str] | None = None, store: "SqlCatalogueStore | None" = None) -> int:
    """Load brand folders into the database; `store` is a fake in the tests."""
    parser = argparse.ArgumentParser(prog="python -m fairtag.ingestion", description=__doc__.splitlines()[0])
    parser.add_argument("folders", nargs="+", help="brand folders, e.g. data/raw/uniqlo")
    args = parser.parse_args(argv)
    if store is None:  # pragma: no cover - real database, used by the seed command only
        from fairtag.config import get_settings
        from fairtag.storage import build_stores

        store, _ = build_stores(get_settings())
    for folder in args.folders:
        products = read_catalogue(folder)
        version = store.replace_catalogue(products[0].brand_id, products)
        print(f"{products[0].brand_id}: {len(products)} products, catalogue version {version[:12]}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
