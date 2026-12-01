"""Domain model of FairTag's data and AI part (owner: Irena).

These dataclasses are the shared language between the components:

    catalogue store --Product--> matching agent --MatchResult (Pairs)--> scoring
    scoring --CatalogueScore--> report store / report generator / frontend

The orchestrator (Lucía) passes them between the components; the report
generator and the frontend (Jessica) read `CatalogueScore.to_dict()`, whose
format is shown in docs/data-ai/sample_audit.json.

Conventions:
  - prices are in EUR
  - material shares are fractions from 0 to 1 that add up to 1
    (60 % cotton / 40 % polyester -> {"cotton": 0.6, "polyester": 0.4});
    material names are the keys of material_weights.yaml
  - `category` is a lower-case product type, e.g. "t-shirt", "jeans", "hoodie"
"""

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum


class Gender(StrEnum):
    WOMEN = "women"
    MEN = "men"


class ModelTier(StrEnum):
    """Which LLM the matching agent uses (decided by the Carbon Controller tier)."""

    LARGE = "large"
    SMALL = "small"


class AuditStatus(StrEnum):
    """Same values as the `status` field of GET /audits/{id}."""

    COMPLETE = "complete"  # score and full report are stored
    REPORT_PENDING = "report_pending"  # score stored, full report waits for a greener grid
    FAILED = "failed"  # score stored, the report failed MAX_REPORT_ATTEMPTS times: no more retries


@dataclass(frozen=True)
class Product:
    product_id: str
    brand_id: str
    name: str
    category: str
    gender: Gender
    price: float
    materials: dict[str, float]
    description: str = ""


@dataclass(frozen=True)
class Pair:
    """A women's product and the men's product it is compared with."""

    women: Product
    men: Product
    confidence: float = 1.0  # 0..1, how sure the matching agent is
    reason: str = ""  # the agent's short explanation (shown in the report)


@dataclass(frozen=True)
class MatchResult:
    """Output of the matching agent for one catalogue."""

    pairs: tuple[Pair, ...]
    model_tier: ModelTier  # the tier actually used (small if large was switched off)
    model_name: str  # e.g. "llama3.2:3b"
    duration_s: float
    steps: tuple[str, ...] = ()  # visible internal steps of the agent


@dataclass(frozen=True)
class BrandInfo:
    """A brand's current catalogue, as stored at its last import (GET /brands)."""

    brand_id: str
    catalogue_version: str
    product_count: int
    imported_at: datetime


@dataclass(frozen=True)
class AuditRecord:
    """One stored audit, as the report store returns it."""

    audit_id: str
    brand_id: str
    catalogue_version: str  # cache key: hash of the catalogue content
    status: AuditStatus
    created_at: datetime
    model_tier: ModelTier
    result: dict  # CatalogueScore.to_dict()
    report: dict | None = None  # full report (Jessica's generator); None while pending
    extra: dict = field(default_factory=dict)
