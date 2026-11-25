"""Deterministic pricing-equity scoring (owner: Irena, ADR-005).

The LLM only finds the pairs; the score is this fixed formula, so the same
pairs always give the same result (N1) and every step can be shown:

    1. material score        M = sum(material share x material value)
    2. price per quality pt  Q = P / M
    3. gap                   G = (Q_w - Q_m) / Q_m x 100 %
    4. equity score          S = max(0, 100 - |G|)      (100 = perfectly fair)

G > 0: the women's product costs more per quality point (the "pink tax").
G < 0: the men's product costs more. Both lower the score.

Price at which the gap would be 0: Q_m x M_w for the women's product
(field fair_price_w). It is part of the analysis, not a price recommendation:
FairTag only analyses pricing and does not suggest prices (ADR-021).

Aggregation: a product type's score is the mean of its pair scores; the
catalogue score is the mean of all pair scores (every pair counts the same).

Material values come only from the config file (fairtag.materials, ADR-015).
Values are rounded only in the output; all steps use full precision.
"""

from collections import defaultdict
from dataclasses import asdict, dataclass
from statistics import fmean

from fairtag.domain import Pair
from fairtag.materials import MaterialWeights, get_material_weights

SCORING_VERSION = 1  # increase when the formula changes (old cached audits stay explainable)
SHARE_TOLERANCE = 0.01  # shares may add up to 0.99-1.01 (rounding in catalogues)
DECIMALS = 2


class ScoringError(ValueError):
    """A product cannot be scored (bad price or material composition)."""


def material_score(materials: dict[str, float], weights: MaterialWeights) -> float:
    """M = sum(share x value). Shares are fractions that must add up to 1."""
    if not materials:
        raise ScoringError("product has no material composition")
    for name, share in materials.items():
        if not 0 < share <= 1:
            raise ScoringError(f"share of {name!r} must be between 0 and 1, got {share!r}")
    total = sum(materials[name] for name in sorted(materials))
    if abs(total - 1) > SHARE_TOLERANCE:
        raise ScoringError(f"material shares must add up to 1, got {total:.3f}")
    try:
        m = sum(materials[name] * weights.value(name) for name in sorted(materials))
    except KeyError as exc:
        raise ScoringError(exc.args[0]) from exc
    if m <= 0:
        raise ScoringError("material score is 0, cannot compute a price per quality point")
    return m


@dataclass(frozen=True)
class PairScore:
    category: str
    women_product_id: str
    men_product_id: str
    women_name: str
    men_name: str
    price_w: float
    price_m: float
    material_score_w: float
    material_score_m: float
    price_per_quality_w: float
    price_per_quality_m: float
    gap_pct: float
    score: float
    fair_price_w: float
    match_confidence: float
    match_reason: str


@dataclass(frozen=True)
class CategoryScore:
    category: str
    pair_count: int
    score: float
    mean_gap_pct: float  # signed: > 0 means women pay more on average
    mean_abs_gap_pct: float  # size of the gaps, whichever side pays more
    women_pay_more: int  # pairs with G > 0
    men_pay_more: int  # pairs with G < 0


@dataclass(frozen=True)
class CatalogueScore:
    brand_id: str
    score: float | None  # None when no comparable pairs were found
    pair_count: int
    categories: tuple[CategoryScore, ...]
    pairs: tuple[PairScore, ...]
    scoring_version: int = SCORING_VERSION

    def to_dict(self) -> dict:
        """JSON-ready form, stored in the DB and read by the report and frontend."""
        data = asdict(self)
        data["categories"] = list(data["categories"])
        data["pairs"] = list(data["pairs"])
        return data


def _r(x: float) -> float:
    return round(x, DECIMALS)


def score_pair(pair: Pair, weights: MaterialWeights) -> PairScore:
    w, m = pair.women, pair.men
    for product in (w, m):
        if product.price <= 0:
            raise ScoringError(f"price of {product.product_id!r} must be positive, got {product.price!r}")
    m_w = material_score(w.materials, weights)
    m_m = material_score(m.materials, weights)
    q_w, q_m = w.price / m_w, m.price / m_m
    gap = (q_w - q_m) / q_m * 100
    return PairScore(
        category=w.category,
        women_product_id=w.product_id,
        men_product_id=m.product_id,
        women_name=w.name,
        men_name=m.name,
        price_w=_r(w.price),
        price_m=_r(m.price),
        material_score_w=_r(m_w),
        material_score_m=_r(m_m),
        price_per_quality_w=_r(q_w),
        price_per_quality_m=_r(q_m),
        gap_pct=_r(gap),
        score=_r(max(0.0, 100 - abs(gap))),
        fair_price_w=_r(q_m * m_w),
        match_confidence=_r(pair.confidence),
        match_reason=pair.reason,
    )


def score_catalogue(brand_id: str, pairs: list[Pair], weights: MaterialWeights | None = None) -> CatalogueScore:
    """Score every pair, each product type and the whole catalogue.

    The output order is fixed (by category, then product ids), so the same
    pairs in any order give an identical result.
    """
    weights = weights or get_material_weights()
    scored = sorted(
        (score_pair(p, weights) for p in pairs),
        key=lambda s: (s.category, s.women_product_id, s.men_product_id),
    )
    by_category: dict[str, list[PairScore]] = defaultdict(list)
    for s in scored:
        by_category[s.category].append(s)
    categories = tuple(
        CategoryScore(
            category=cat,
            pair_count=len(items),
            score=_r(fmean(s.score for s in items)),
            mean_gap_pct=_r(fmean(s.gap_pct for s in items)),
            mean_abs_gap_pct=_r(fmean(abs(s.gap_pct) for s in items)),
            women_pay_more=sum(s.gap_pct > 0 for s in items),
            men_pay_more=sum(s.gap_pct < 0 for s in items),
        )
        for cat, items in sorted(by_category.items())
    )
    return CatalogueScore(
        brand_id=brand_id,
        score=_r(fmean(s.score for s in scored)) if scored else None,
        pair_count=len(scored),
        categories=categories,
        pairs=tuple(scored),
    )
