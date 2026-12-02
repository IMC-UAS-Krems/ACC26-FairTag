"""Orchestrator UC1 (analyse_brand), UC3 (get_audit / get_report) and UC2's failure recording.

Every collaborator owned by someone else (catalogue store, Carbon Controller,
matching agent, report store, report generator) is a small in-memory fake.
The scorer is the real fairtag.scoring.score_catalogue: it is pure.
The rest of UC2 (the report queue) is tested in test_report_queue.py, with the fakes in conftest.py.
"""

import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from conftest import NOW as QUEUE_NOW
from conftest import FakeGenerator as QueueGenerator
from conftest import FakeStore as QueueStore
from conftest import audit as queued
from conftest import hours_ago
from prometheus_client import REGISTRY

from fairtag.config import Settings
from fairtag.domain import AuditRecord, AuditStatus, BrandInfo, Gender, MatchResult, ModelTier, Pair, Product
from fairtag.energy import Footprint
from fairtag.orchestrator import (
    AuditNotFound,
    AuditRunning,
    BrandNotFound,
    Orchestrator,
    OrchestratorError,
    ReportFailed,
    ReportView,
    _footprint_text,
)
from fairtag.scoring import ScoringError, score_catalogue
from fairtag.worker import CarbonSignal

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

    def brand_info(self, brand_id: str) -> BrandInfo:
        return BrandInfo(brand_id, self.catalogue_version(brand_id), len(self.products[brand_id]), NOW)


class FakeCarbon:
    def __init__(self, tier: ModelTier, intensity: float | None = 200.0):
        self._signal = CarbonSignal(tier == ModelTier.LARGE, tier, intensity)

    def signal(self) -> CarbonSignal:
        return self._signal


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

    def find_latest(self, brand_id: str, catalogue_version: str) -> AuditRecord | None:
        """Like SqlReportStore: the complete audit first, otherwise the newest one."""
        same = [a for a in self.audits.values() if (a.brand_id, a.catalogue_version) == (brand_id, catalogue_version)]
        return max(same, key=lambda a: (a.status == AuditStatus.COMPLETE, a.created_at), default=None)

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

    def list_for_brand(self, brand_id: str, limit: int = 50) -> list[AuditRecord]:
        mine = [a for a in self.audits.values() if a.brand_id == brand_id]
        return sorted(mine, key=lambda a: a.created_at, reverse=True)[:limit]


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


def audit_co2_runs(tier: str) -> float:
    labels = {"kind": "audit", "tier": tier}
    return REGISTRY.get_sample_value("fairtag_co2_grams_per_run_count", labels) or 0.0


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


@pytest.mark.parametrize("status", [AuditStatus.REPORT_PENDING, AuditStatus.FAILED])
def test_pending_or_failed_audit_is_a_cache_hit_so_the_llm_does_not_run_again(status):
    store, matcher = FakeStore((stored("old", status=status),)), FakeMatcher()
    audit = build_orchestrator(store=store, matcher=matcher).analyse_brand(BRAND)
    assert audit.audit_id == "old"
    assert matcher.calls == []


@pytest.mark.parametrize("tier", [ModelTier.LARGE, ModelTier.SMALL])
def test_new_audit_counts_its_energy_and_co2_with_the_carbon_tier(tier):
    before = audit_co2_runs(tier.value)
    build_orchestrator(tier=tier).analyse_brand(BRAND)
    assert audit_co2_runs(tier.value) == before + 1


def test_audit_energy_is_counted_with_the_model_that_really_matched():
    """Review 01.12., Jessica 4: right after RED -> GREEN llm-large may still be loading, so the
    matcher falls back to small; counting the run at the large model's power would be ~3x too much."""
    small, large = audit_co2_runs("small"), audit_co2_runs("large")
    build_orchestrator(ModelTier.LARGE, matcher=FakeMatcher(used=ModelTier.SMALL)).analyse_brand(BRAND)
    assert (audit_co2_runs("small"), audit_co2_runs("large")) == (small + 1, large)


def test_cache_hit_counts_no_energy():
    before = audit_co2_runs("large")
    build_orchestrator(store=FakeStore((stored("old"),))).analyse_brand(BRAND)
    assert audit_co2_runs("large") == before


class ReentrantMatcher(FakeMatcher):
    """Asks for the same audit again while matching: like a user clicking again after a timeout."""

    def __init__(self, fail: bool = False):
        super().__init__()
        self.orchestrator: Orchestrator | None = None
        self.second: Exception | None = None
        self.fail = fail

    def match(self, products: list[Product], tier: ModelTier) -> MatchResult:
        try:
            self.orchestrator.analyse_brand(BRAND)
        except AuditRunning as exc:
            self.second = exc
        if self.fail:
            raise RuntimeError("LLM gone")
        return super().match(products, tier)


def test_second_request_while_matching_raises_audit_running_and_does_not_match_again():
    matcher = ReentrantMatcher()
    orch = matcher.orchestrator = build_orchestrator(matcher=matcher)
    audit = orch.analyse_brand(BRAND)
    assert isinstance(matcher.second, AuditRunning)
    assert len(matcher.calls) == 1
    assert orch.analyse_brand(BRAND).audit_id == audit.audit_id  # done: now a cache hit


def test_failed_matching_does_not_leave_the_catalogue_marked_as_running():
    matcher = ReentrantMatcher(fail=True)
    orch = matcher.orchestrator = build_orchestrator(matcher=matcher)
    with pytest.raises(RuntimeError):
        orch.analyse_brand(BRAND)
    matcher.fail = False
    assert orch.analyse_brand(BRAND).status == AuditStatus.COMPLETE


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


def test_new_audit_is_counted():
    before = audits_total("large", "false")
    build_orchestrator(ModelTier.LARGE).analyse_brand(BRAND)
    assert audits_total("large", "false") == before + 1


def test_catalogue_without_pairs_is_saved_without_a_score():
    women_only = FakeCatalogues({BRAND: [product("w1", Gender.WOMEN)]})
    audit = build_orchestrator(catalogues=women_only).analyse_brand(BRAND)
    assert audit.result["score"] is None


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


def test_brands_gives_the_callers_catalogue():
    assert build_orchestrator().brands(BRAND) == [BrandInfo(BRAND, "v1", 2, NOW)]


def test_brands_is_empty_while_no_catalogue_is_imported():
    assert build_orchestrator(catalogues=FakeCatalogues(products={})).brands(BRAND) == []


def test_list_audits_shows_only_the_brands_own():
    store = FakeStore((stored("mine"), stored("theirs", brand_id="someone-else")))
    assert [a.audit_id for a in build_orchestrator(store=store).list_audits(BRAND)] == ["mine"]


def test_get_report_returns_the_stored_report():
    view = build_orchestrator(store=FakeStore((stored("a1"),))).get_report("a1", BRAND, now=NOW)
    assert view == ReportView("a1", AuditStatus.COMPLETE, report={"summary": "cached"})


def test_get_report_of_pending_audit_says_how_long_it_has_waited():
    store, gen = FakeStore((stored("a1", status=AuditStatus.REPORT_PENDING),)), FakeGenerator()
    view = build_orchestrator(store=store, generator=gen).get_report("a1", BRAND, now=NOW)
    assert view == ReportView("a1", AuditStatus.REPORT_PENDING, waiting_s=5400)
    assert gen.calls == []  # never generated on request


def test_get_report_of_failed_audit_raises_report_failed():
    store, gen = FakeStore((stored("a1", status=AuditStatus.FAILED),)), FakeGenerator()
    with pytest.raises(ReportFailed, match="not retried"):
        build_orchestrator(store=store, generator=gen).get_report("a1", BRAND)
    assert gen.calls == []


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


# ------------------------------------------------------------------ UC2: failed reports (#21)


class CountingStore(QueueStore):
    """The queue fake plus record_failure(), like SqlReportStore: FAILED after 3 attempts."""

    def __init__(self, audits: list[AuditRecord], fail_record: bool = False):
        super().__init__(audits)
        self.fail_record = fail_record
        self.failures: list[tuple[str, str]] = []

    def record_failure(self, audit_id: str, error: str) -> AuditStatus:
        if self.fail_record:
            raise OSError("connection refused")
        self.failures.append((audit_id, error))
        if sum(1 for a, _ in self.failures if a == audit_id) < 3:
            return AuditStatus.REPORT_PENDING
        self.audits[audit_id] = replace(self.audits[audit_id], status=AuditStatus.FAILED)
        return AuditStatus.FAILED


def run_queue(store: CountingStore, generator: QueueGenerator) -> int:
    orchestrator = Orchestrator(Settings(), store, None, None, None, None, generator)
    return orchestrator.process_pending_reports(queue_allowed=True, tier=ModelTier.LARGE, now=QUEUE_NOW)


def test_failed_report_is_recorded_and_leaves_the_queue_after_three_runs():
    store = CountingStore([queued("broken", hours_ago(30)), queued("ok", hours_ago(1))])
    generator = QueueGenerator(fail_for={"broken"})
    for _ in range(3):
        run_queue(store, generator)
    assert store.failures == [("broken", "RuntimeError: LLM timeout")] * 3
    assert store.get("broken").status == AuditStatus.FAILED
    assert store.pending == set()
    calls = [a for a, _ in generator.calls]
    assert calls.count("broken") == 3  # never a 4th time


def test_run_goes_on_when_the_failure_cannot_be_recorded(caplog):
    store = CountingStore([queued("broken", hours_ago(30)), queued("ok", hours_ago(1))], fail_record=True)
    with caplog.at_level(logging.ERROR, logger="fairtag.orchestrator"):
        done = run_queue(store, QueueGenerator(fail_for={"broken"}))
    assert done == 1
    assert store.pending == {"broken"}
    assert "failed attempt of report broken not recorded" in caplog.text


# ------------------------------------------------------------------ live view


def in_progress() -> float:
    return REGISTRY.get_sample_value("fairtag_audits_in_progress") or 0.0


class WatchingMatcher(FakeMatcher):
    """Reads the in-progress gauge while it matches; can fail like an LLM that went away."""

    def __init__(self, fail: bool = False):
        super().__init__()
        self.seen: float | None = None
        self.fail = fail

    def match(self, products: list[Product], tier: ModelTier) -> MatchResult:
        self.seen = in_progress()
        if self.fail:
            raise RuntimeError("LLM gone")
        return super().match(products, tier)


def test_in_progress_gauge_counts_an_audit_only_while_it_runs():
    matcher = WatchingMatcher()
    before = in_progress()
    build_orchestrator(matcher=matcher).analyse_brand(BRAND)
    assert matcher.seen == before + 1
    assert in_progress() == before


def test_in_progress_gauge_goes_back_down_when_matching_fails():
    before = in_progress()
    with pytest.raises(RuntimeError):
        build_orchestrator(matcher=WatchingMatcher(fail=True)).analyse_brand(BRAND)
    assert in_progress() == before


def test_new_audit_logs_every_step_with_tier_score_and_footprint(caplog):
    with caplog.at_level(logging.INFO, logger="fairtag.orchestrator"):
        build_orchestrator(ModelTier.SMALL).analyse_brand(BRAND)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "tier small, carbon intensity 200.0 gCO2/kWh" in text
    assert "matched 1 pair(s)" in text
    assert "equity score" in text
    assert "saved: report_pending (tier small)" in text
    assert "g CO2 (estimated, ADR-019)" in text


@pytest.mark.parametrize(
    ("footprint", "expected"),
    [
        (None, "not measured"),
        (Footprint(ModelTier.SMALL, 2.0, 0.05, None, None), "0.0500 Wh, unknown (estimated, ADR-019)"),
        (Footprint(ModelTier.LARGE, 2.0, 0.05, 400.0, 0.02), "0.0500 Wh, 0.0200 g CO2 (estimated, ADR-019)"),
    ],
)
def test_footprint_text_never_guesses_a_missing_co2(footprint, expected):
    assert _footprint_text(footprint) == expected
