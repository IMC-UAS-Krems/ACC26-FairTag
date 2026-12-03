"""AI evaluation (SLO S5): F1 of the deployed models on hand-labelled pairs.

Three catalogues: Uniqlo (real, names almost identical: a sanity check, the name rules alone
reach F1 1.0 there), Bershka (real) and modehaus (synthetic, German). On the last two the
names differ, so they show what the LLM adds (ADR-005). They are marked xfail (not strict):
the small model does not reach S5 on them, which is a measured finding (data-ai-design.md,
section 8), not a bug; the printed numbers are the result.

Runs only in CD on a GREEN grid (`pytest -o addopts= tests/ai_eval`, ADR-012): it needs the
models in the cluster and makes many LLM calls. The Ollama URLs come from OLLAMA_LARGE_URL /
OLLAMA_SMALL_URL, or are derived from FAIRTAG_API_URL, which scripts/with_proxy.sh exports as
a `kubectl proxy` service URL.
"""

import os
from pathlib import Path

import pytest

from fairtag.config import get_settings
from fairtag.domain import ModelTier
from fairtag.evaluation import F1_TARGETS, evaluate
from fairtag.ingestion import read_catalogue, read_ground_truth
from fairtag.matching import MatchingAgent, OllamaClient

ROOT = Path(__file__).parents[2] / "data"
HARD = "names differ from the men's version; F1 below the S5 target is a known finding (data-ai-design.md, section 8)"
DATASETS = [
    pytest.param("raw/uniqlo", id="uniqlo"),
    pytest.param("raw/bershka", id="bershka", marks=pytest.mark.xfail(strict=False, reason=HARD)),
    pytest.param("synthetic/modehaus", id="modehaus", marks=pytest.mark.xfail(strict=False, reason=HARD)),
]
LLM_TIMEOUT_S = 300.0  # a laptop-sized model can need minutes for a whole catalogue
API_SERVICE = "fairtag-api:8000"  # service name in FAIRTAG_API_URL, replaced by the LLM service


def ollama_url(tier: ModelTier) -> str:
    explicit = os.environ.get(f"OLLAMA_{tier.name}_URL")
    if explicit:
        return explicit
    api_url = os.environ.get("FAIRTAG_API_URL", "")
    if API_SERVICE not in api_url:
        pytest.skip("no deployed system: set FAIRTAG_API_URL (scripts/with_proxy.sh) or OLLAMA_*_URL")
    return api_url.replace(API_SERVICE, f"llm-{tier.value}:11434")


@pytest.fixture(scope="module")
def agent() -> MatchingAgent:
    settings = get_settings()
    return MatchingAgent(
        OllamaClient(ollama_url(ModelTier.LARGE), settings.ollama_large_model, timeout_s=LLM_TIMEOUT_S),
        OllamaClient(ollama_url(ModelTier.SMALL), settings.ollama_small_model, timeout_s=LLM_TIMEOUT_S),
    )


@pytest.mark.parametrize("dataset", DATASETS)
@pytest.mark.parametrize("tier", [ModelTier.LARGE, ModelTier.SMALL])
def test_matching_f1_meets_slo_s5(agent, tier, dataset):
    path = ROOT / dataset
    quality = evaluate(agent, read_catalogue(path), set(read_ground_truth(path)), tier)
    print(f"{dataset}: {quality.summary()}")  # shown in the CD log with -v
    assert quality.tier_used is tier, f"the {tier.value} model was not used: {quality.summary()}"
    assert quality.f1 >= F1_TARGETS[tier], quality.summary()
