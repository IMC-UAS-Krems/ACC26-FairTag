import sqlite3
import sys
import types
from datetime import timedelta

import pytest
from helpers import T0, build_db, build_match, build_product, build_stores

from fairtag import storage
from fairtag.config import Settings
from fairtag.domain import AuditStatus, Gender, ModelTier
from fairtag.storage import Database, StorageError, catalogue_version

RESULT = {"score": 80.0, "pairs": []}


# ---------------------------------------------------------------- catalogues
def test_catalogue_round_trip_keeps_every_field():
    catalogues, _, _ = build_stores()
    products = [build_product("W1", description="soft"), build_product("M1", Gender.MEN, materials={"wool": 1.0})]
    catalogues.replace_catalogue("b", products)
    assert catalogues.load_products("b") == sorted(products, key=lambda p: p.product_id)


def test_replace_catalogue_removes_old_products():
    catalogues, _, _ = build_stores()
    catalogues.replace_catalogue("b", [build_product("W1"), build_product("W2")])
    catalogues.replace_catalogue("b", [build_product("W3")])
    assert [p.product_id for p in catalogues.load_products("b")] == ["W3"]


def test_brands_are_kept_apart():
    catalogues, _, _ = build_stores()
    catalogues.replace_catalogue("b", [build_product("W1")])
    catalogues.replace_catalogue("c", [build_product("W1", brand_id="c", price=99.0)])
    assert catalogues.load_products("b")[0].price == 20.0


def test_unknown_brand_raises_key_error():
    catalogues, _, _ = build_stores()
    with pytest.raises(KeyError, match="nobody"):
        catalogues.load_products("nobody")


@pytest.mark.parametrize(
    ("products", "message"),
    [([], "empty"), ([build_product("W1", brand_id="other")], "other")],
)
def test_replace_catalogue_rejects_bad_input(products, message):
    catalogues, _, _ = build_stores()
    with pytest.raises(StorageError, match=message):
        catalogues.replace_catalogue("b", products)


def test_version_changes_only_when_the_catalogue_changes():
    catalogues, _, _ = build_stores()
    products = [build_product("W1"), build_product("M1", Gender.MEN)]
    version = catalogues.replace_catalogue("b", products)
    assert catalogues.catalogue_version("b") == version
    assert catalogue_version(list(reversed(products))) == version  # order does not matter
    assert catalogue_version([build_product("W1", price=21.0), products[1]]) != version


def test_version_is_read_without_loading_the_products(monkeypatch):
    catalogues, _, _ = build_stores()
    version = catalogues.replace_catalogue("b", [build_product("W1")])
    monkeypatch.setattr(catalogues, "load_products", lambda brand_id: pytest.fail("catalogue loaded"))
    assert catalogues.catalogue_version("b") == version


def test_version_follows_the_latest_import_and_unknown_brands_raise():
    catalogues, _, _ = build_stores()
    catalogues.replace_catalogue("b", [build_product("W1")])
    newer = catalogues.replace_catalogue("b", [build_product("W1", price=25.0)])
    assert catalogues.catalogue_version("b") == newer
    with pytest.raises(KeyError, match="nobody"):
        catalogues.catalogue_version("nobody")


def test_brand_info_describes_the_last_import():
    catalogues, _, _ = build_stores()
    catalogues.replace_catalogue("b", [build_product("W1")])
    version = catalogues.replace_catalogue("b", [build_product("W1"), build_product("M1", Gender.MEN)])
    info = catalogues.brand_info("b")
    assert (info.brand_id, info.catalogue_version, info.product_count) == ("b", version, 2)
    assert info.imported_at == T0 + timedelta(minutes=1)  # second import
    with pytest.raises(KeyError, match="nobody"):
        catalogues.brand_info("nobody")


# ---------------------------------------------------------------- audits and cache
def test_cache_returns_the_latest_complete_audit_for_the_same_version():
    _, reports, _ = build_stores()
    reports.save_audit("b", "v1", RESULT, build_match(), AuditStatus.COMPLETE, report={"n": 1})
    newest = reports.save_audit("b", "v1", RESULT, build_match(), AuditStatus.COMPLETE, report={"n": 2})
    hit = reports.find_complete("b", "v1")
    assert (hit.audit_id, hit.report) == (newest, {"n": 2})


def test_find_complete_ignores_pending_audits_and_other_versions():
    _, reports, _ = build_stores()
    reports.save_audit("b", "v1", RESULT, build_match(), AuditStatus.REPORT_PENDING)
    assert reports.find_complete("b", "v1") is None
    assert reports.find_complete("b", "v2") is None


def test_find_latest_prefers_a_complete_audit_over_a_newer_pending_one():
    _, reports, _ = build_stores()
    complete = reports.save_audit("b", "v1", RESULT, build_match(), AuditStatus.COMPLETE, report={"n": 1})
    reports.save_audit("b", "v1", RESULT, build_match(), AuditStatus.REPORT_PENDING)  # newer
    assert reports.find_latest("b", "v1").audit_id == complete


def test_find_latest_returns_the_newest_pending_audit_on_a_red_grid():
    _, reports, _ = build_stores()
    reports.save_audit("b", "v1", RESULT, build_match(), AuditStatus.REPORT_PENDING)
    newest = reports.save_audit("b", "v1", RESULT, build_match(), AuditStatus.REPORT_PENDING)
    hit = reports.find_latest("b", "v1")
    assert (hit.audit_id, hit.status) == (newest, AuditStatus.REPORT_PENDING)


def test_cache_lookups_count_hits_and_misses_for_the_dashboard(monkeypatch):
    counted = []
    monkeypatch.setattr(storage.CACHE_LOOKUPS, "labels", lambda result: _Counter(counted, result))
    _, reports, _ = build_stores()
    reports.save_audit("b", "v1", RESULT, build_match(), AuditStatus.REPORT_PENDING)
    assert reports.find_latest("b", "v2") is None
    reports.find_latest("b", "v1")
    reports.find_complete("b", "v1")  # pending only: a miss for the complete-only lookup
    assert counted == ["miss", "hit", "miss"]


class _Counter:
    def __init__(self, counted, result):
        self.counted, self.result = counted, result

    def inc(self):
        self.counted.append(self.result)


def test_score_of_each_stored_audit_is_recorded_for_the_dashboard(monkeypatch):
    observed = []
    monkeypatch.setattr(storage.EQUITY_SCORE, "labels", lambda tier: _Observer(observed, tier))
    _, reports, _ = build_stores()
    reports.save_audit("b", "v1", RESULT, build_match(), AuditStatus.REPORT_PENDING)
    reports.save_audit("b", "v2", {"score": None}, build_match(), AuditStatus.REPORT_PENDING)  # no pairs found
    assert observed == [("small", 80.0)]


class _Observer:
    def __init__(self, observed, tier):
        self.observed, self.tier = observed, tier

    def observe(self, value):
        self.observed.append((self.tier, value))


def test_saved_audit_has_every_field():
    _, reports, _ = build_stores()
    audit_id = reports.save_audit("b", "v1", RESULT, build_match(ModelTier.LARGE), AuditStatus.REPORT_PENDING)
    audit = reports.get(audit_id)
    assert (audit.brand_id, audit.catalogue_version, audit.status) == ("b", "v1", AuditStatus.REPORT_PENDING)
    assert (audit.created_at, audit.model_tier, audit.result, audit.report) == (T0, ModelTier.LARGE, RESULT, None)
    assert audit.extra == {"model_name": "qwen2.5:0.5b", "match_duration_s": 1.5, "match_steps": ["group", "judge"]}


def test_get_unknown_audit_returns_none():
    _, reports, _ = build_stores()
    assert reports.get("nope") is None


@pytest.mark.parametrize(("status", "report"), [(AuditStatus.COMPLETE, None), (AuditStatus.REPORT_PENDING, {"n": 1})])
def test_status_and_report_must_fit_together(status, report):
    _, reports, _ = build_stores()
    with pytest.raises(StorageError, match=status.value):
        reports.save_audit("b", "v1", RESULT, build_match(), status, report=report)


# ---------------------------------------------------------------- report queue (CronJob, ADR-003)
def test_pending_reports_come_oldest_first_and_respect_the_limit():
    _, reports, _ = build_stores()
    ids = [reports.save_audit("b", f"v{i}", RESULT, build_match(), AuditStatus.REPORT_PENDING) for i in range(3)]
    reports.save_audit("b", "v9", RESULT, build_match(), AuditStatus.COMPLETE, report={})
    assert [a.audit_id for a in reports.list_pending()] == ids
    assert [a.audit_id for a in reports.list_pending(limit=2)] == ids[:2]


def test_list_for_brand_returns_only_that_brand_newest_first():
    _, reports, _ = build_stores()
    old = reports.save_audit("b", "v1", RESULT, build_match(), AuditStatus.COMPLETE, report={})
    reports.save_audit("c", "v1", RESULT, build_match(), AuditStatus.REPORT_PENDING)
    new = reports.save_audit("b", "v2", RESULT, build_match(), AuditStatus.REPORT_PENDING)
    assert [a.audit_id for a in reports.list_for_brand("b")] == [new, old]
    assert [a.audit_id for a in reports.list_for_brand("b", limit=1)] == [new]
    assert reports.list_for_brand("nobody") == []
    with pytest.raises(StorageError, match="limit"):
        reports.list_for_brand("b", limit=0)


def test_list_pending_rejects_a_limit_below_one():
    _, reports, _ = build_stores()
    with pytest.raises(StorageError, match="limit"):
        reports.list_pending(limit=0)


def test_save_report_completes_the_audit_and_fills_the_cache():
    _, reports, _ = build_stores()
    audit_id = reports.save_audit("b", "v1", RESULT, build_match(), AuditStatus.REPORT_PENDING)
    reports.save_report(audit_id, {"charts": 3})
    assert reports.get(audit_id).status is AuditStatus.COMPLETE
    assert reports.find_complete("b", "v1").report == {"charts": 3}
    assert reports.list_pending() == []


def test_save_report_for_unknown_audit_raises_key_error():
    _, reports, _ = build_stores()
    with pytest.raises(KeyError, match="nope"):
        reports.save_report("nope", {})


def test_a_report_that_keeps_failing_becomes_failed_and_leaves_the_queue():
    _, reports, _ = build_stores()
    stuck = reports.save_audit("b", "v1", RESULT, build_match(), AuditStatus.REPORT_PENDING)
    later = reports.save_audit("b", "v2", RESULT, build_match(), AuditStatus.REPORT_PENDING)
    for attempt in range(1, storage.MAX_REPORT_ATTEMPTS):
        assert reports.record_failure(stuck, f"timeout {attempt}") is AuditStatus.REPORT_PENDING
        assert reports.list_pending()[0].audit_id == stuck  # still first in line while retries are left
    assert reports.record_failure(stuck, "x" * 1000) is AuditStatus.FAILED
    assert [a.audit_id for a in reports.list_pending()] == [later]
    failed = reports.get(stuck)
    assert failed.extra["report_attempts"] == storage.MAX_REPORT_ATTEMPTS
    assert failed.extra["last_error"] == "x" * storage.ERROR_TEXT_LIMIT
    assert failed.extra["model_name"]  # the matching details are kept
    assert failed.result == RESULT  # the score is still valid


def test_failed_audits_do_not_count_as_pending_for_the_alert():
    _, reports, _ = build_stores()
    old = reports.save_audit("b", "v1", RESULT, build_match(), AuditStatus.REPORT_PENDING)  # at T0
    for _ in range(storage.MAX_REPORT_ATTEMPTS):
        reports.record_failure(old, "boom")
    reports.save_audit("b", "v2", RESULT, build_match(), AuditStatus.REPORT_PENDING)  # at T0 + 1 min
    now = T0 + timedelta(hours=30)
    # only the newer audit counts; the failed one (30 h old) would trigger PendingReportTooOld
    assert reports.pending_stats(now) == (1, (timedelta(hours=30) - timedelta(minutes=1)).total_seconds())


def test_record_failure_needs_a_pending_audit():
    _, reports, _ = build_stores()
    done = reports.save_audit("b", "v1", RESULT, build_match(), AuditStatus.COMPLETE, report={})
    with pytest.raises(KeyError, match="nope"):
        reports.record_failure("nope", "boom")
    with pytest.raises(StorageError, match="complete"):
        reports.record_failure(done, "boom")


def test_pending_stats_count_and_age_of_the_oldest():
    _, reports, _ = build_stores()
    assert reports.pending_stats(T0) == (0, 0.0)
    reports.save_audit("b", "v1", RESULT, build_match(), AuditStatus.REPORT_PENDING)  # created at T0
    reports.save_audit("b", "v2", RESULT, build_match(), AuditStatus.REPORT_PENDING)  # T0 + 1 min
    assert reports.pending_stats(T0 + timedelta(minutes=10)) == (2, 600.0)


# ---------------------------------------------------------------- database layer
def test_pyformat_turns_named_parameters_into_psycopg_style():
    db = Database(lambda: None, paramstyle="pyformat")
    assert db._sql("WHERE a = :a AND b = :b_2") == "WHERE a = %(a)s AND b = %(b_2)s"


def test_unknown_paramstyle_is_rejected():
    with pytest.raises(StorageError, match="qmark"):
        Database(lambda: None, paramstyle="qmark")


def test_sqlite_schema_is_created_without_the_postgres_lock():
    executed = []

    class RecordingConnection:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, query, params=None):
            executed.append(query)

    Database(RecordingConnection).create_schema()
    assert executed == list(storage.SCHEMA)


def test_failed_transaction_changes_nothing():
    db = build_db()
    catalogues = storage.SqlCatalogueStore(db)
    catalogues.replace_catalogue("b", [build_product("W1")])
    with pytest.raises(sqlite3.IntegrityError):  # duplicate primary key
        catalogues.replace_catalogue("b", [build_product("W2"), build_product("W2")])
    assert [p.product_id for p in catalogues.load_products("b")] == ["W1"]
    assert catalogues.catalogue_version("b") == catalogue_version([build_product("W1")])  # version rolled back too


def test_build_stores_connects_with_psycopg_and_creates_the_schema(monkeypatch):
    executed, urls = [], []

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, query, params=None):
            executed.append(query)

    fake_psycopg = types.SimpleNamespace(connect=lambda url: urls.append(url) or FakeConnection())
    monkeypatch.setitem(sys.modules, "psycopg", fake_psycopg)
    catalogues, reports = storage.build_stores(Settings(database_url="postgresql://db/fairtag"))
    assert urls == ["postgresql://db/fairtag"]
    assert executed == [storage.SCHEMA_LOCK, *storage.SCHEMA]  # lock first: replicas may start together
    assert isinstance(catalogues, storage.SqlCatalogueStore) and isinstance(reports, storage.SqlReportStore)
