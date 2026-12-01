from datetime import UTC, datetime

from fairtag import interfaces
from fairtag.domain import AuditRecord, AuditStatus, Gender, MatchResult, ModelTier, Pair, Product


def test_enum_values_match_the_api():
    assert [s.value for s in AuditStatus] == ["complete", "report_pending", "failed"]
    assert [t.value for t in ModelTier] == ["large", "small"]
    assert [g.value for g in Gender] == ["women", "men"]


def test_records_have_safe_defaults():
    w = Product("W1", "b", "Tee", "t-shirt", Gender.WOMEN, 20.0, {"cotton": 1.0})
    m = Product("M1", "b", "Tee", "t-shirt", Gender.MEN, 20.0, {"cotton": 1.0})
    pair = Pair(w, m)
    assert (pair.confidence, pair.reason, w.description) == (1.0, "", "")
    match = MatchResult((pair,), ModelTier.SMALL, "qwen2.5:0.5b", 1.5)
    assert match.steps == ()
    record = AuditRecord("a1", "b", "v1", AuditStatus.REPORT_PENDING, datetime.now(UTC), ModelTier.SMALL, {})
    assert (record.report, record.extra) == (None, {})


def test_interfaces_define_the_agreed_methods():
    assert {"load_products", "catalogue_version", "brand_info"} <= set(dir(interfaces.CatalogueStore))
    assert "match" in dir(interfaces.Matcher)
    assert {
        "find_latest",
        "find_complete",
        "save_audit",
        "get",
        "list_pending",
        "list_for_brand",
        "save_report",
        "record_failure",
        "pending_stats",
    } <= set(dir(interfaces.ReportStore))
