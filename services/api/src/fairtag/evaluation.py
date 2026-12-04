"""Matching quality against hand-labelled pairs (owner: Irena, SLO S5, ADR-005).

    precision = correct pairs found / all pairs found
    recall    = correct pairs found / all correct pairs
    F1        = 2 x precision x recall / (precision + recall)

The AI evaluation suite (tests/ai_eval) runs this against the deployed models; CD starts
it only on a GREEN grid (ADR-012), because it makes many LLM calls. Normal CI tests the
arithmetic with fakes.
"""

import re
from dataclasses import dataclass

from fairtag.domain import ModelTier, Product
from fairtag.interfaces import Matcher

F1_TARGETS = {ModelTier.LARGE: 0.95, ModelTier.SMALL: 0.90}  # SLO S5 (README, non-functional targets)

PairIds = tuple[str, str]  # (women's product id, men's product id)
SAME_NAME_STEP = re.compile(r"same name: (\d+) pairs without the LLM")  # step text of the matching agent


@dataclass(frozen=True)
class MatchQuality:
    tier_requested: ModelTier
    tier_used: ModelTier
    model_name: str
    true_positives: int
    false_positives: int
    false_negatives: int
    duration_s: float
    same_name_pairs: int = 0  # pairs found by the same-name step, i.e. without any LLM call

    @property
    def precision(self) -> float:
        found = self.true_positives + self.false_positives
        return self.true_positives / found if found else 0.0

    @property
    def recall(self) -> float:
        existing = self.true_positives + self.false_negatives
        return self.true_positives / existing if existing else 0.0

    @property
    def f1(self) -> float:
        p, r = self.precision, self.recall
        return 2 * p * r / (p + r) if p + r else 0.0

    def meets_target(self) -> bool:
        """The requested model was used and reached its F1 target."""
        return self.tier_used is self.tier_requested and self.f1 >= F1_TARGETS[self.tier_requested]

    def summary(self) -> str:
        return (
            f"{self.model_name} ({self.tier_used.value}): F1 {self.f1:.3f} "
            f"(target {F1_TARGETS[self.tier_requested]:.2f}), precision {self.precision:.3f}, "
            f"recall {self.recall:.3f}, {self.true_positives} correct, {self.false_positives} wrong, "
            f"{self.false_negatives} missed, {self.duration_s:.1f} s; "
            f"{self.same_name_pairs} of {self.true_positives + self.false_positives} pairs by the same-name step "
            "(no LLM), the rest by the LLM or the name-rule fallback"
        )


def evaluate(matcher: Matcher, products: list[Product], truth: set[PairIds], tier: ModelTier) -> MatchQuality:
    """Run the matcher once and compare its pairs with the ground truth."""
    result = matcher.match(products, tier)
    found = {(p.women.product_id, p.men.product_id) for p in result.pairs}
    return MatchQuality(
        tier_requested=tier,
        tier_used=result.model_tier,
        model_name=result.model_name,
        true_positives=len(found & truth),
        false_positives=len(found - truth),
        false_negatives=len(truth - found),
        duration_s=result.duration_s,
        same_name_pairs=sum(int(m[1]) for s in result.steps if (m := SAME_NAME_STEP.match(s))),
    )
