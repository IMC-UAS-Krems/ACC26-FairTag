"""PostgreSQL store for catalogues, audits and reports: one database (owner: Irena, ADR-004, ADR-024).

All tables live in the one `fairtag` database that the Helm chart runs (DATABASE_URL):

    catalogues one row per brand: version, product count and time of the last import
    products   one row per product of a brand's current catalogue
    audits     one row per audit: score and pairs (result), and the full report once
               it exists; status 'report_pending' until then (ADR-003)

Cache (ADR-004, N5): the catalogue version is a SHA-256 hash of a brand's products, so
an unchanged catalogue has the same version. It is computed once at import and stored in
`catalogues`, so reading it does not load the catalogue. Before matching, the orchestrator
calls ReportStore.find_latest(brand, version): the newest complete audit, otherwise the
newest one whose report is still pending. Either way no LLM runs again; on an AMBER/RED
grid every audit is pending, so a complete-only lookup would never hit.

Metrics (AI dashboard, ai.json): fairtag_cache_lookups_total{result} for the cache-hit
ratio, fairtag_equity_score{tier} for the distribution of catalogue scores.

Design notes:
  - Implements CatalogueStore and ReportStore from fairtag.interfaces.
  - The SQL only uses what PostgreSQL and SQLite share (TEXT, DOUBLE PRECISION, named
    parameters), so the tests run on an in-memory SQLite database and CI needs no
    database server. JSON is stored as TEXT; timestamps as ISO 8601 UTC text, which
    sorts correctly.
  - Stateless: each call opens a connection, does its work in one transaction and
    returns, so 1-3 API replicas can share the database (N2). When the replicas start
    together, create_schema() takes a PostgreSQL advisory lock, so only one of them
    creates the tables at a time (CREATE ... IF NOT EXISTS is not safe in parallel).
"""

import hashlib
import json
import re
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from prometheus_client import Counter, Histogram

from fairtag.config import Settings
from fairtag.domain import AuditRecord, AuditStatus, BrandInfo, Gender, MatchResult, ModelTier, Product

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS catalogues (
        brand_id       TEXT PRIMARY KEY,
        version        TEXT NOT NULL,
        product_count  INTEGER NOT NULL,
        imported_at    TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS products (
        brand_id     TEXT NOT NULL,
        product_id   TEXT NOT NULL,
        name         TEXT NOT NULL,
        category     TEXT NOT NULL,
        gender       TEXT NOT NULL,
        price        DOUBLE PRECISION NOT NULL,
        materials    TEXT NOT NULL,
        description  TEXT NOT NULL,
        PRIMARY KEY (brand_id, product_id))""",
    """CREATE TABLE IF NOT EXISTS audits (
        audit_id           TEXT PRIMARY KEY,
        brand_id           TEXT NOT NULL,
        catalogue_version  TEXT NOT NULL,
        status             TEXT NOT NULL,
        created_at         TEXT NOT NULL,
        model_tier         TEXT NOT NULL,
        result             TEXT NOT NULL,
        report             TEXT,
        extra              TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS audits_cache ON audits (brand_id, catalogue_version, status)",
    "CREATE INDEX IF NOT EXISTS audits_queue ON audits (status, created_at)",
)
AUDIT_COLUMNS = "audit_id, brand_id, catalogue_version, status, created_at, model_tier, result, report, extra"
NAMED_PARAM = re.compile(r"(?<!:):(\w+)")  # ":brand_id" in the SQL below
# A report that fails this often will fail again (bad data, a bug): stop retrying it, so it
# does not block the front of the queue forever. 3 leaves room for a timeout or a restart.
MAX_REPORT_ATTEMPTS = 3
ERROR_TEXT_LIMIT = 500  # characters of the last error kept in `extra` for debugging
# Any fixed number works; all replicas must use the same one. The lock is released at commit.
SCHEMA_LOCK = "SELECT pg_advisory_xact_lock(4242)"

CACHE_LOOKUPS = Counter("fairtag_cache_lookups_total", "Audit cache lookups before matching", ["result"])
EQUITY_SCORE = Histogram(  # recorded once per computed audit (cache hits are not stored again)
    "fairtag_equity_score",
    "Catalogue equity score of each stored audit (0-100)",
    ["tier"],
    buckets=(20, 40, 60, 70, 80, 90, 95, 100),
)

Connect = Callable[[], Any]  # returns a DB-API connection usable as `with conn:` (commit or rollback)


class StorageError(ValueError):
    """Data cannot be stored as given (e.g. a complete audit without a report)."""


# ------------------------------------------------------------------ database
class Database:
    """Runs SQL written with :name parameters on PostgreSQL (psycopg) or SQLite (tests)."""

    def __init__(self, connect: Connect, paramstyle: str = "named") -> None:
        if paramstyle not in ("named", "pyformat"):
            raise StorageError(f"unsupported paramstyle {paramstyle!r}")
        self._connect = connect
        self._paramstyle = paramstyle

    def _sql(self, query: str) -> str:
        return NAMED_PARAM.sub(r"%(\1)s", query) if self._paramstyle == "pyformat" else query

    def create_schema(self) -> None:
        """Create the tables if missing; safe when several API replicas start at once."""
        with self._connect() as conn:
            if self._paramstyle == "pyformat":  # PostgreSQL only; SQLite (tests) has one connection
                conn.execute(SCHEMA_LOCK)
            for statement in SCHEMA:
                conn.execute(statement)

    def fetch(self, query: str, **params: Any) -> list[tuple]:
        with self._connect() as conn:
            return list(conn.execute(self._sql(query), params).fetchall())

    def run(self, query: str, **params: Any) -> int:
        """Execute one statement; returns the number of changed rows."""
        with self._connect() as conn:
            return conn.execute(self._sql(query), params).rowcount

    def run_many(self, statements: list[tuple[str, dict[str, Any]]]) -> None:
        """Execute several statements in one transaction (all or nothing)."""
        with self._connect() as conn:
            for query, params in statements:
                conn.execute(self._sql(query), params)


def connect_postgres(url: str) -> Connect:
    """Connection factory for psycopg 3 (imported here so the tests do not need it)."""
    import psycopg

    return lambda: psycopg.connect(url)


def build_stores(settings: Settings) -> tuple["SqlCatalogueStore", "SqlReportStore"]:
    """Composition root for the storage layer: one database for both stores."""
    db = Database(connect_postgres(settings.database_url), paramstyle="pyformat")
    db.create_schema()
    return SqlCatalogueStore(db), SqlReportStore(db)


# ------------------------------------------------------------------ catalogues
def catalogue_version(products: list[Product]) -> str:
    """SHA-256 of the products in id order: changes whenever any product changes."""
    rows = [_product_row(p) for p in sorted(products, key=lambda p: p.product_id)]
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()


def _product_row(p: Product) -> dict[str, Any]:
    return {
        "brand_id": p.brand_id,
        "product_id": p.product_id,
        "name": p.name,
        "category": p.category,
        "gender": p.gender.value,
        "price": p.price,
        "materials": json.dumps(p.materials, sort_keys=True),
        "description": p.description,
    }


class SqlCatalogueStore:
    """Implements fairtag.interfaces.CatalogueStore."""

    def __init__(self, db: Database, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._db = db
        self._clock = clock

    def replace_catalogue(self, brand_id: str, products: list[Product]) -> str:
        """Replace the brand's catalogue in one transaction; returns the new catalogue version."""
        if not products:
            raise StorageError(f"catalogue of {brand_id!r} is empty")
        others = sorted({p.brand_id for p in products} - {brand_id})
        if others:
            raise StorageError(f"products of {others} cannot be stored as {brand_id!r}")
        version = catalogue_version(products)
        info = {
            "brand_id": brand_id,
            "version": version,
            "product_count": len(products),
            "imported_at": self._clock().isoformat(),
        }
        statements = [
            ("DELETE FROM products WHERE brand_id = :brand_id", {"brand_id": brand_id}),
            ("DELETE FROM catalogues WHERE brand_id = :brand_id", {"brand_id": brand_id}),
            (
                "INSERT INTO catalogues (brand_id, version, product_count, imported_at) "
                "VALUES (:brand_id, :version, :product_count, :imported_at)",
                info,
            ),
        ]
        statements += [
            (
                "INSERT INTO products (brand_id, product_id, name, category, gender, price, materials, description) "
                "VALUES (:brand_id, :product_id, :name, :category, :gender, :price, :materials, :description)",
                _product_row(p),
            )
            for p in products
        ]
        self._db.run_many(statements)
        return version

    def load_products(self, brand_id: str) -> list[Product]:
        rows = self._db.fetch(
            "SELECT product_id, name, category, gender, price, materials, description "
            "FROM products WHERE brand_id = :brand_id ORDER BY product_id",
            brand_id=brand_id,
        )
        if not rows:
            raise KeyError(f"unknown brand {brand_id!r}")
        return [
            Product(pid, brand_id, name, category, Gender(gender), price, json.loads(materials), description)
            for pid, name, category, gender, price, materials, description in rows
        ]

    def catalogue_version(self, brand_id: str) -> str:
        """Stored at import, so the cache check does not load the whole catalogue."""
        rows = self._db.fetch("SELECT version FROM catalogues WHERE brand_id = :brand_id", brand_id=brand_id)
        if not rows:
            raise KeyError(f"unknown brand {brand_id!r} (import its catalogue with fairtag.ingestion)")
        return rows[0][0]

    def brand_info(self, brand_id: str) -> BrandInfo:
        """Version, product count and import time of the brand's catalogue (GET /brands)."""
        rows = self._db.fetch(
            "SELECT version, product_count, imported_at FROM catalogues WHERE brand_id = :brand_id",
            brand_id=brand_id,
        )
        if not rows:
            raise KeyError(f"unknown brand {brand_id!r} (import its catalogue with fairtag.ingestion)")
        version, count, imported_at = rows[0]
        return BrandInfo(brand_id, version, count, datetime.fromisoformat(imported_at))


# ------------------------------------------------------------------ audits
class SqlReportStore:
    """Implements fairtag.interfaces.ReportStore; the clock and ids are injectable for the tests."""

    def __init__(
        self,
        db: Database,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        new_id: Callable[[], str] = lambda: str(uuid.uuid4()),
    ) -> None:
        self._db = db
        self._clock = clock
        self._new_id = new_id

    def find_latest(self, brand_id: str, catalogue_version: str) -> AuditRecord | None:
        """Cache lookup before matching: newest complete audit, else newest pending one, else None."""
        rows = self._db.fetch(
            f"SELECT {AUDIT_COLUMNS} FROM audits WHERE brand_id = :brand_id AND catalogue_version = :version "
            "ORDER BY (status = :complete) DESC, created_at DESC LIMIT 1",
            brand_id=brand_id,
            version=catalogue_version,
            complete=AuditStatus.COMPLETE.value,
        )
        CACHE_LOOKUPS.labels("hit" if rows else "miss").inc()
        return _audit(rows[0]) if rows else None

    def find_complete(self, brand_id: str, catalogue_version: str) -> AuditRecord | None:
        """Newest COMPLETE audit of this catalogue version, or None (pending audits are ignored)."""
        rows = self._db.fetch(
            f"SELECT {AUDIT_COLUMNS} FROM audits WHERE brand_id = :brand_id "
            "AND catalogue_version = :version AND status = :status ORDER BY created_at DESC LIMIT 1",
            brand_id=brand_id,
            version=catalogue_version,
            status=AuditStatus.COMPLETE.value,
        )
        CACHE_LOOKUPS.labels("hit" if rows else "miss").inc()
        return _audit(rows[0]) if rows else None

    def save_audit(
        self,
        brand_id: str,
        catalogue_version: str,
        result: dict,
        match: MatchResult,
        status: AuditStatus,
        report: dict | None = None,
    ) -> str:
        if (status is AuditStatus.COMPLETE) != (report is not None):
            raise StorageError(f"status {status.value!r} does not fit report={'given' if report else None}")
        audit_id = self._new_id()
        extra = {"model_name": match.model_name, "match_duration_s": match.duration_s, "match_steps": match.steps}
        self._db.run(
            f"INSERT INTO audits ({AUDIT_COLUMNS}) VALUES (:audit_id, :brand_id, :version, :status, "
            ":created_at, :model_tier, :result, :report, :extra)",
            audit_id=audit_id,
            brand_id=brand_id,
            version=catalogue_version,
            status=status.value,
            created_at=self._clock().isoformat(),
            model_tier=match.model_tier.value,
            result=json.dumps(result),
            report=json.dumps(report) if report is not None else None,
            extra=json.dumps(extra),
        )
        if result.get("score") is not None:
            EQUITY_SCORE.labels(match.model_tier.value).observe(result["score"])
        return audit_id

    def get(self, audit_id: str) -> AuditRecord | None:
        rows = self._db.fetch(f"SELECT {AUDIT_COLUMNS} FROM audits WHERE audit_id = :audit_id", audit_id=audit_id)
        return _audit(rows[0]) if rows else None

    def list_pending(self, limit: int = 10) -> list[AuditRecord]:
        if limit < 1:
            raise StorageError(f"limit must be at least 1, got {limit!r}")
        rows = self._db.fetch(
            f"SELECT {AUDIT_COLUMNS} FROM audits WHERE status = :status ORDER BY created_at, audit_id LIMIT :limit",
            status=AuditStatus.REPORT_PENDING.value,
            limit=limit,
        )
        return [_audit(row) for row in rows]

    def list_for_brand(self, brand_id: str, limit: int = 50) -> list[AuditRecord]:
        """The brand's audits, newest first (GET /audits); an unknown brand simply has none."""
        if limit < 1:
            raise StorageError(f"limit must be at least 1, got {limit!r}")
        rows = self._db.fetch(
            f"SELECT {AUDIT_COLUMNS} FROM audits WHERE brand_id = :brand_id "
            "ORDER BY created_at DESC, audit_id DESC LIMIT :limit",
            brand_id=brand_id,
            limit=limit,
        )
        return [_audit(row) for row in rows]

    def save_report(self, audit_id: str, report: dict) -> None:
        changed = self._db.run(
            "UPDATE audits SET report = :report, status = :status WHERE audit_id = :audit_id",
            report=json.dumps(report),
            status=AuditStatus.COMPLETE.value,
            audit_id=audit_id,
        )
        if changed == 0:
            raise KeyError(f"unknown audit {audit_id!r}")

    def record_failure(self, audit_id: str, error: str) -> AuditStatus:
        """Count a failed report attempt; after MAX_REPORT_ATTEMPTS the audit becomes FAILED.

        Returns the new status. The attempt count and the last error are kept in `extra`
        (no schema change). A FAILED audit leaves list_pending() and pending_stats(); its
        score stays valid and is still returned.
        """
        audit = self.get(audit_id)
        if audit is None:
            raise KeyError(f"unknown audit {audit_id!r}")
        if audit.status is not AuditStatus.REPORT_PENDING:
            raise StorageError(f"audit {audit_id!r} is {audit.status.value}, not report_pending")
        attempts = int(audit.extra.get("report_attempts", 0)) + 1
        status = AuditStatus.FAILED if attempts >= MAX_REPORT_ATTEMPTS else AuditStatus.REPORT_PENDING
        extra = {**audit.extra, "report_attempts": attempts, "last_error": error[:ERROR_TEXT_LIMIT]}
        self._db.run(
            "UPDATE audits SET status = :status, extra = :extra WHERE audit_id = :audit_id AND status = :pending",
            status=status.value,
            extra=json.dumps(extra),
            audit_id=audit_id,
            pending=AuditStatus.REPORT_PENDING.value,
        )
        return status

    def pending_stats(self, now: datetime) -> tuple[int, float]:
        """Only REPORT_PENDING audits: FAILED ones must not keep the PendingReportTooOld alert firing."""
        [(count, oldest)] = self._db.fetch(
            "SELECT COUNT(*), MIN(created_at) FROM audits WHERE status = :status",
            status=AuditStatus.REPORT_PENDING.value,
        )
        age = (now - datetime.fromisoformat(oldest)).total_seconds() if oldest else 0.0
        return count, max(age, 0.0)


def _audit(row: tuple) -> AuditRecord:
    audit_id, brand_id, version, status, created_at, tier, result, report, extra = row
    return AuditRecord(
        audit_id=audit_id,
        brand_id=brand_id,
        catalogue_version=version,
        status=AuditStatus(status),
        created_at=datetime.fromisoformat(created_at),
        model_tier=ModelTier(tier),
        result=json.loads(result),
        report=json.loads(report) if report is not None else None,
        extra=json.loads(extra),
    )
