import pytest
from helpers import build_product

from fairtag.domain import Gender, MatchResult, ModelTier, Pair
from fairtag.evaluation import F1_TARGETS, MatchQuality, evaluate

W1, W2, W3 = (build_product(f"W{i}") for i in (1, 2, 3))
M1, M2, M3 = (build_product(f"M{i}", Gender.MEN) for i in (1, 2, 3))
TRUTH = {("W1", "M1"), ("W2", "M2"), ("W3", "M3")}


class FakeMatcher:
    """Returns fixed pairs and pretends to have used `tier_used`."""

    def __init__(self, pairs, tier_used=None):
        self.pairs, self.tier_used = pairs, tier_used

    def match(self, products, tier):
        steps = ("group 'tee': 2 women's / 2 men's items", "same name: 1 pairs without the LLM")
        return MatchResult(tuple(self.pairs), self.tier_used or tier, "fake", 2.0, steps)


def quality(tp=0, fp=0, fn=0, tier=ModelTier.SMALL, used=None) -> MatchQuality:
    return MatchQuality(tier, used or tier, "fake", tp, fp, fn, 1.0)


def test_counts_correct_wrong_and_missed_pairs():
    q = evaluate(FakeMatcher([Pair(W1, M1), Pair(W2, M3)]), [], TRUTH, ModelTier.LARGE)
    assert (q.true_positives, q.false_positives, q.false_negatives) == (1, 1, 2)
    assert (q.tier_used, q.model_name, q.duration_s) == (ModelTier.LARGE, "fake", 2.0)


def test_f1_formula():
    q = quality(tp=1, fp=1, fn=2)
    assert (q.precision, q.recall) == (0.5, pytest.approx(1 / 3))
    assert q.f1 == pytest.approx(0.4)


def test_nothing_found_gives_zero_instead_of_dividing_by_zero():
    q = quality(fn=3)
    assert (q.precision, q.recall, q.f1) == (0.0, 0.0, 0.0)
    assert quality().recall == 0.0


def test_target_depends_on_the_tier():
    nineteen_of_twenty = quality(tp=19, fn=1)  # F1 ~ 0.974
    assert nineteen_of_twenty.meets_target()
    assert quality(tp=18, fp=2, fn=2, tier=ModelTier.LARGE).f1 < F1_TARGETS[ModelTier.LARGE]
    assert not quality(tp=18, fp=2, fn=2, tier=ModelTier.LARGE).meets_target()


def test_fallback_to_the_small_model_does_not_count_for_the_large_target():
    q = evaluate(FakeMatcher([Pair(W1, M1)], tier_used=ModelTier.SMALL), [], {("W1", "M1")}, ModelTier.LARGE)
    assert q.f1 == 1.0
    assert not q.meets_target()
    assert "fake (small): F1 1.000 (target 0.95)" in q.summary()


def test_summary_shows_how_many_pairs_needed_no_llm():
    q = evaluate(FakeMatcher([Pair(W1, M1), Pair(W2, M2)]), [], TRUTH, ModelTier.SMALL)
    assert q.same_name_pairs == 1
    assert "1 of 2 pairs by the same-name step (no LLM)" in q.summary()
