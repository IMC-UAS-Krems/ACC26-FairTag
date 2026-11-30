"""Shared test helpers: factories with defaults and fakes, so each test only states what matters."""

import sqlite3
from datetime import UTC, datetime, timedelta
from itertools import count

from fairtag.domain import Gender, MatchResult, ModelTier, Product
from fairtag.storage import Database, SqlCatalogueStore, SqlReportStore

T0 = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)


def build_product(pid: str = "W1", gender: Gender = Gender.WOMEN, **fields) -> Product:
    values = {
        "brand_id": "b",
        "name": f"Tee {pid}",
        "category": "t-shirt",
        "price": 20.0,
        "materials": {"cotton": 1.0},
    } | fields
    return Product(product_id=pid, gender=gender, **values)


def build_match(tier: ModelTier = ModelTier.SMALL) -> MatchResult:
    return MatchResult(pairs=(), model_tier=tier, model_name="qwen2.5:0.5b", duration_s=1.5, steps=("group", "judge"))


class FakeClock:
    """Starts at T0 and moves one minute per call, so audits get distinct, ordered times."""

    def __init__(self) -> None:
        self.now = T0 - timedelta(minutes=1)

    def __call__(self) -> datetime:
        self.now += timedelta(minutes=1)
        return self.now


def build_db() -> Database:
    """An in-memory SQLite database with the FairTag schema (same SQL as PostgreSQL)."""
    conn = sqlite3.connect(":memory:")
    db = Database(lambda: conn)
    db.create_schema()
    return db


def build_stores() -> tuple[SqlCatalogueStore, SqlReportStore, FakeClock]:
    db, clock, ids = build_db(), FakeClock(), count(1)
    catalogues = SqlCatalogueStore(db, clock=FakeClock())  # own clock: imports do not shift audit times
    return catalogues, SqlReportStore(db, clock=clock, new_id=lambda: f"a{next(ids)}"), clock
