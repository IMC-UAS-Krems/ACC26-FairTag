"""Orchestrator UC1 (analyse_brand) and UC3 (get_audit / get_report).

Every collaborator owned by someone else (catalogue store, Carbon Controller,
matching agent, report store, report generator) is a small in-memory fake.
The scorer is the real fairtag.scoring.score_catalogue: it is pure.
UC2 (the report queue) is tested in test_report_queue.py.
"""

import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from prometheus_client import REGISTRY

from fairtag.config import Settings
from fairtag.domain import AuditRecord, AuditStatus, Gender, MatchResult, ModelTier, Pair, Product
from fairtag.orchestrator import AuditNotFound, BrandNotFound, Orchestrator, OrchestratorError, ReportView
from fairtag.scoring import ScoringError, score_catalogue

NOW = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)
BRAND = "demo-basics"


# ------------------------------------------------------------------ helpers


def product(product_id: str, gender: Gender, price: float = 20.0, materials: dict | None = None) -> Product:
    return Product(
        product_id=product_id,
        brand_id=BRAND,
        name=f"{gender} t-shirt",
        category="t-shirt",
        gender=gender,
        price=price,
        materials=materials or {"cotton": 1.0},
    )


def catalogue() -> list[Product]:
    """One pair with a 10 % pink tax: score 90."""
    return [product("w1", Gender.WOMEN, price=22.0), product("m1", Gender.MEN, price=20.0)]


class FakeCatalogues:
    def __init__(self, products: dict[str, list[Product]] | None = None, version: str = "v1"):
        self.products = {BRAND: catalogue()} if products is None else products
        self.version = version

    def load_products(self, brand_id: str) -> list[Product]:
        return self.products[brand_id]

    def catalogue_version(self, brand_id: str) -> str:
        if brand_id not in self.products:
            raise KeyError(brand_id)
        return self.version


class FakeCarbon:
    def __init__(self, tier: ModelTier):
        self._tier = tier

    def tier(self) -> ModelTier:
        return self._tier


class FakeMatcher:
    """Pairs women's and men's products in order; can pretend the large model was off."""

    def __init__(self, used: ModelTier | None = None):
        self.used = used
        self.calls: list[ModelTier] = []

    def match(self, products: list[Product], tier: ModelTier) -> MatchResult:
        self.calls.append(tier)
        women = [p for p in products if p.gender == Gender.WOMEN]
        men = [p for p in products if p.gender == Gender.MEN]
        return MatchResult(
            pairs=tuple(Pair(w, m) for w, m in zip(women, men, strict=False)),
            model_tier=self.used or tier,
            model_name="fake",
            duration_s=0.1,
        )


class FakeStore:
    """In-memory Reports DB with the ReportStore methods that UC1 and UC3 use."""

    def __init__(self, audits: tuple[AuditRecord, ...] = ()):
        self.audits = {a.audit_id: a for a in audits}

    def find_complete(self, brand_id: str, catalogue_version: str) -> AuditRecord | None:
        for a in self.audits.values():
            if (a.brand_id, a.catalogue_version, a.status) == (brand_id, catalogue_version, AuditStatus.COMPLETE):
                return a
        return None

    def save_audit(
        self,
        brand_id: str,
        catalogue_version: str,
        result: dict,
        match: MatchResult,
        status: AuditStatus,
        report: dict | None = None,
    ) -> str:
        audit_id = f"a{len(self.audits) + 1}"
        self.audits[audit_id] = AuditRecord(
            audit_id, brand_id, catalogue_version, status, NOW, match.model_tier, result, report
        )
        return audit_id

    def get(self, audit_id: str) -> AuditRecord | None:
        return self.audits.get(audit_id)


class FakeGenerator:
    def __init__(self, fail: bool = False):
        self.fail = fail
        self.calls: list[ModelTier] = []

    def generate(self, result: dict, tier: ModelTier) -> dict:
        self.calls.append(tier)
        if self.fail:
            raise RuntimeError("LLM timeout")
        return {"summary": f"score {result['score']}"}


def build_orchestrator(
    tier: ModelTier = ModelTier.LARGE,
    store: FakeStore | None = None,
    catalogues: FakeCatalogues | None = None,
    matcher: FakeMatcher | None = None,
    generator: FakeGenerator | None = None,
) -> Orchestrator:
    return Orchestrator(
        settings=Settings(),
        reports=store or FakeStore(),
        catalogues=catalogues or FakeCatalogues(),
        carbon=FakeCarbon(tier),
        matcher=matcher or FakeMatcher(),
        scorer=score_catalogue,
        report_generator=generator or FakeGenerator(),
    )


def stored(audit_id: str, brand_id: str = BRAND, status: AuditStatus = AuditStatus.COMPLETE) -> AuditRecord:
    return AuditRecord(
        audit_id=audit_id,
        brand_id=brand_id,
        catalogue_version="v1",
        status=status,
        created_at=NOW - timedelta(hours=1, minutes=30),
        model_tier=ModelTier.SMALL,
        result={"score": 90.0},
        report={"summary": "cached"} if status == AuditStatus.COMPLETE else None,
    )


def audits_total(tier: str, cache_hit: str) -> float:
    return REGISTRY.get_sample_value("fairtag_audits_total", {"tier": tier, "cache_hit": cache_hit}) or 0.0


def equity_score_count() -> float:
    return REGISTRY.get_sample_value("fairtag_equity_score_count") or 0.0


# ------------------------------------------------------------------ UC1: cache


def test_cached_audit_is_returned_without_carbon_matching_or_report():
    store, matcher, gen = FakeStore((stored("old"),)), FakeMatcher(), FakeGenerator()
    audit = build_orchestrator(store=store, matcher=matcher, generator=gen).analyse_brand(BRAND)
    assert audit.audit_id == "old"
    assert matcher.calls == [] and gen.calls == []


def test_changed_catalogue_is_audited_again():
    store = FakeStore((stored("old"),))
    audit = build_orchestrator(store=store, catalogues=FakeCatalogues(version="v2")).analyse_brand(BRAND)
    assert audit.audit_id != "old"
    assert audit.catalogue_version == "v2"


def test_pending_audit_is_not_a_cache_hit():
    store = FakeStore((stored("old", status=AuditStatus.REPORT_PENDING),))
    audit = build_orchestrator(store=store).analyse_brand(BRAND)
    assert audit.audit_id != "old"


def test_cache_hit_is_counted_with_the_cached_tier():
    before = audits_total("small", "true")
    build_orchestrator(store=FakeStore((stored("old"),))).analyse_brand(BRAND)
    assert audits_total("small", "true") == before + 1


# ------------------------------------------------------------------ UC1: GREEN


def test_green_saves_a_complete_audit_with_score_and_report():
    audit = build_orchestrator(ModelTier.LARGE).analyse_brand(BRAND)
    assert audit.status == AuditStatus.COMPLETE
    assert audit.result["score"] == pytest.approx(90.0)
    assert audit.report == {"summary": "score 90.0"}


def test_green_matches_and_reports_with_the_large_model():
    matcher, gen = FakeMatcher(), FakeGenerator()
    build_orchestrator(ModelTier.LARGE, matcher=matcher, generator=gen).analyse_brand(BRAND)
    assert matcher.calls == [ModelTier.LARGE]
    assert gen.calls == [ModelTier.LARGE]


def test_green_with_failing_report_saves_score_and_queues_the_report(caplog):
    with caplog.at_level(logging.ERROR, logger="fairtag.orchestrator"):
        audit = build_orchestrator(ModelTier.LARGE, generator=FakeGenerator(fail=True)).analyse_brand(BRAND)
    assert audit.status == AuditStatus.REPORT_PENDING
    assert audit.result["score"] == pytest.approx(90.0)
    assert audit.report is None
    assert "queued" in caplog.text


def test_stored_tier_is_the_model_really_used():
    """The large model may be switched off; the matcher then falls back to small."""
    audit = build_orchestrator(ModelTier.LARGE, matcher=FakeMatcher(used=ModelTier.SMALL)).analyse_brand(BRAND)
    assert audit.model_tier == ModelTier.SMALL


# ------------------------------------------------------------------ UC1: AMBER / RED


def test_small_tier_saves_score_only_and_marks_report_pending():
    gen = FakeGenerator()
    audit = build_orchestrator(ModelTier.SMALL, generator=gen).analyse_brand(BRAND)
    assert audit.status == AuditStatus.REPORT_PENDING
    assert audit.result["score"] == pytest.approx(90.0)
    assert audit.report is None
    assert gen.calls == []  # no report work on a dirty grid


def test_small_tier_matches_with_the_small_model():
    matcher = FakeMatcher()
    build_orchestrator(ModelTier.SMALL, matcher=matcher).analyse_brand(BRAND)
    assert matcher.calls == [ModelTier.SMALL]


# ------------------------------------------------------------------ UC1: results and errors


def test_same_catalogue_gives_the_same_score():
    first = build_orchestrator(ModelTier.SMALL).analyse_brand(BRAND)
    second = build_orchestrator(ModelTier.SMALL).analyse_brand(BRAND)
    assert first.result == second.result


def test_new_audit_is_counted_and_its_score_observed():
    before_audits, before_scores = audits_total("large", "false"), equity_score_count()
    build_orchestrator(ModelTier.LARGE).analyse_brand(BRAND)
    assert audits_total("large", "false") == before_audits + 1
    assert equity_score_count() == before_scores + 1


def test_catalogue_without_pairs_is_saved_without_a_score_observation():
    women_only = FakeCatalogues({BRAND: [product("w1", Gender.WOMEN)]})
    before = equity_score_count()
    audit = build_orchestrator(catalogues=women_only).analyse_brand(BRAND)
    assert audit.result["score"] is None
    assert equity_score_count() == before


def test_unknown_brand_raises_brand_not_found():
    with pytest.raises(BrandNotFound, match="'nobody'"):
        build_orchestrator().analyse_brand("nobody")


def test_unscorable_catalogue_raises_scoring_error_and_saves_nothing():
    bad = FakeCatalogues({BRAND: [product("w1", Gender.WOMEN, price=0.0), product("m1", Gender.MEN)]})
    store = FakeStore()
    with pytest.raises(ScoringError):
        build_orchestrator(store=store, catalogues=bad).analyse_brand(BRAND)
    assert store.audits == {}


def test_audit_that_cannot_be_read_back_raises():
    store = FakeStore()
    store.get = lambda audit_id: None
    with pytest.raises(OrchestratorError, match="cannot be read back"):
        build_orchestrator(store=store).analyse_brand(BRAND)


# ------------------------------------------------------------------ UC3


def test_get_audit_returns_the_brands_own_audit():
    store = FakeStore((stored("a1"),))
    assert build_orchestrator(store=store).get_audit("a1", BRAND).audit_id == "a1"


@pytest.mark.parametrize(
    ("audit_id", "brand_id"),
    [("missing", BRAND), ("other", BRAND)],
    ids=["unknown id", "audit of another brand"],
)
def test_get_audit_hides_unknown_and_foreign_audits(audit_id, brand_id):
    store = FakeStore((stored("other", brand_id="someone-else"),))
    with pytest.raises(AuditNotFound):
        build_orchestrator(store=store).get_audit(audit_id, brand_id)


def test_get_report_returns_the_stored_report():
    view = build_orchestrator(store=FakeStore((stored("a1"),))).get_report("a1", BRAND, now=NOW)
    assert view == ReportView("a1", AuditStatus.COMPLETE, report={"summary": "cached"})


def test_get_report_of_pending_audit_says_how_long_it_has_waited():
    store, gen = FakeStore((stored("a1", status=AuditStatus.REPORT_PENDING),)), FakeGenerator()
    view = build_orchestrator(store=store, generator=gen).get_report("a1", BRAND, now=NOW)
    assert view == ReportView("a1", AuditStatus.REPORT_PENDING, waiting_s=5400)
    assert gen.calls == []  # never generated on request


def test_get_report_of_another_brand_raises_audit_not_found():
    with pytest.raises(AuditNotFound):
        build_orchestrator(store=FakeStore((stored("a1"),))).get_report("a1", "someone-else")


def test_complete_audit_without_report_raises():
    broken = replace(stored("a1"), report=None)
    with pytest.raises(OrchestratorError, match="has no report"):
        build_orchestrator(store=FakeStore((broken,))).get_report("a1", BRAND)


@pytest.mark.parametrize(
    ("view", "expected"),
    [
        (
            ReportView("a1", AuditStatus.COMPLETE, report={"x": 1}),
            {"audit_id": "a1", "status": "complete", "report": {"x": 1}},
        ),
        (
            ReportView("a1", AuditStatus.REPORT_PENDING, waiting_s=60),
            {"audit_id": "a1", "status": "report_pending", "waiting_s": 60},
        ),
    ],
    ids=["complete", "pending"],
)
def test_report_view_json_matches_api_spec(view, expected):
    assert view.to_dict() == expected
