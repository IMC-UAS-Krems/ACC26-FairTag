"""FairTag Matchmaker: the matching agent (owner: Irena, ADR-005).

Finds the men's product that is the same basic item as each women's product.
The agent works in visible steps (they are returned in MatchResult.steps and
shown in the report):

    1. group     split the catalogue by product type; types with only women's
                 or only men's items cannot be matched
    1b. same name pair items whose names are equal apart from the gender word
                 ("Women's Straight Jeans" / "Men's Straight Jeans") without the
                 LLM; only the rest goes to the model (faster, less energy)
    2. shortlist for every women's item, pick the most similar men's items of
                 the same type by name (cheap, no LLM); this keeps the prompts
                 small even for catalogues with 10,000 products (N2)
    3. judge     ask the LLM (large or small, from the carbon tier) which
                 shortlisted men's item is the same garment
    4. validate  keep only answers in the agreed JSON format that point to
                 real, shortlisted products; one men's item per women's item
    5. fallback  large model off (RED grid) -> small model; invalid answer
                 twice, or a women's item the model did not answer validly ->
                 rule-based match on the names, only above MIN_NAME_SIMILARITY
                 (a weak match gives no pair rather than a wrong one)

Prices and materials are deliberately NOT shown to the LLM: the agent judges
only what the item is, so a women's tee in cheaper fabric is still paired
with the men's tee and the scoring can reveal the difference.

Determinism: temperature 0 and a fixed seed, and all products are processed
in a fixed order.
"""

import json
import re
import time
from collections import defaultdict
from dataclasses import dataclass, field

import httpx
from prometheus_client import Counter, Histogram

from fairtag.config import Settings
from fairtag.domain import Gender, MatchResult, ModelTier, Pair, Product

AGENT_NAME = "FairTag Matchmaker"
RULE_BASED = "rule-based"

SYSTEM_PROMPT = (
    "You are the FairTag Matchmaker. For each women's product, decide which of its candidate men's products "
    "is the same basic item: same garment type, cut and style. Colour and size do not matter. Prices and "
    "materials are hidden on purpose; judge only what the item is. If no candidate is the same item, use null. "
    'Answer only with JSON: {"pairs": [{"women_id": "...", "men_id": "... or null", '
    '"confidence": 0.0-1.0, "reason": "one short sentence"}]}'
)

# Below this name similarity the rule-based fallback gives no pair: on the real data, correct
# rule-based pairs score 0.6 or more, wrong ones 0.5 or less ("Merino Ribbed Turtleneck" vs
# "Merino Crew Neck"), and a wrong pair puts a false gap into the score.
MIN_NAME_SIMILARITY = 0.6

GENDER_WORDS = {"women", "womens", "woman", "ladies", "lady", "men", "mens", "man", "damen", "herren", "unisex"}

MATCHING_DURATION = Histogram(
    "fairtag_matching_duration_seconds", "Time the matching agent needs for one catalogue", ["tier"]
)
MATCHED_PAIRS = Histogram(
    "fairtag_matched_pairs",
    "Number of women's/men's pairs found in one catalogue",
    ["tier"],
    buckets=(0, 5, 10, 25, 50, 100, 250, 500, 1000, 5000),
)
MATCH_CONFIDENCE = Histogram(
    "fairtag_match_confidence",
    "Confidence of each accepted pair",
    ["tier"],
    buckets=(0.5, 0.6, 0.7, 0.8, 0.9, 0.95, 1.0),
)
MATCHING_FALLBACKS = Counter(
    "fairtag_matching_fallbacks_total", "Matching fallbacks: large_to_small or rule_based", ["kind"]
)


class LLMError(Exception):
    """The model could not be reached or gave no usable answer."""


class InvalidAnswer(LLMError):
    """The model answered, but not in the agreed JSON format."""


class OllamaClient:
    """Minimal client for Ollama's /api/chat (non-streaming, JSON output)."""

    def __init__(self, url: str, model: str, client: httpx.Client | None = None, timeout_s: float = 120.0):
        self.url = url.rstrip("/")
        self.model = model
        self.client = client or httpx.Client(timeout=timeout_s)

    def chat(self, system: str, user: str) -> str:
        payload = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "stream": False,
            "format": "json",
            "options": {"temperature": 0, "seed": 42},
        }
        try:
            resp = self.client.post(f"{self.url}/api/chat", json=payload)
            resp.raise_for_status()
            return resp.json()["message"]["content"]
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
            raise LLMError(f"{self.model} at {self.url}: {exc}") from exc


# ------------------------------------------------------------------ helpers
def name_tokens(product: Product) -> frozenset[str]:
    """Words of the product name without gender words ("Women's Crew Tee" -> {'crew', 'tee'})."""
    name = re.sub(r"['\u2019]s\b", "", product.name.lower())  # "women's" -> "women", no stray "s"
    return frozenset(re.findall(r"[^\W_]+", name)) - GENDER_WORDS  # letters incl. umlauts ("ärmel")


def similarity(a: Product, b: Product) -> float:
    """Jaccard similarity of the name words, 0..1."""
    ta, tb = name_tokens(a), name_tokens(b)
    return len(ta & tb) / len(ta | tb) if ta | tb else 0.0


def category_key(product: Product) -> str:
    return re.sub(r"[\s_]+", "-", product.category.strip().lower())


def _describe(p: Product) -> str:
    text = f"{p.product_id}: {p.name}"
    return f"{text} ({p.description})" if p.description else text


@dataclass(frozen=True)
class Proposal:
    women_id: str
    men_id: str
    confidence: float
    reason: str


@dataclass
class _Run:
    """State of one match() call."""

    tier: ModelTier
    used_rules: bool = False
    steps: list[str] = field(default_factory=list)


# ------------------------------------------------------------------ agent
class MatchingAgent:
    """Implements fairtag.interfaces.Matcher."""

    name = AGENT_NAME

    def __init__(
        self,
        large: OllamaClient,
        small: OllamaClient,
        shortlist_size: int = 5,
        batch_size: int = 10,
        min_confidence: float = 0.5,
        pair_same_names: bool = True,
    ):
        self.models = {ModelTier.LARGE: large, ModelTier.SMALL: small}
        self.shortlist_size = shortlist_size
        self.batch_size = batch_size
        self.min_confidence = min_confidence
        self.pair_same_names = pair_same_names  # step 1b; off in tests that exercise the LLM path

    @classmethod
    def from_settings(cls, settings: Settings, client: httpx.Client | None = None) -> "MatchingAgent":
        return cls(
            OllamaClient(settings.ollama_large_url, settings.ollama_large_model, client),
            OllamaClient(settings.ollama_small_url, settings.ollama_small_model, client),
        )

    def match(self, products: list[Product], tier: ModelTier) -> MatchResult:
        start = time.perf_counter()
        run = _Run(tier=tier)
        run.steps.append(f"{AGENT_NAME}: {len(products)} products, requested model tier '{tier.value}'")

        by_category: dict[str, dict[Gender, list[Product]]] = defaultdict(lambda: {Gender.WOMEN: [], Gender.MEN: []})
        for p in sorted(products, key=lambda p: p.product_id):
            by_category[category_key(p)][p.gender].append(p)

        pairs: list[Pair] = []
        for category, groups in sorted(by_category.items()):
            women, men = groups[Gender.WOMEN], groups[Gender.MEN]
            if not women or not men:
                run.steps.append(f"group '{category}': {len(women)} women's / {len(men)} men's items, nothing to match")
                continue
            run.steps.append(f"group '{category}': {len(women)} women's / {len(men)} men's items")
            pairs += self._match_category(women, men, run)

        model = self.models[run.tier].model
        model_name = f"{model} + {RULE_BASED} fallback" if run.used_rules else model
        duration = time.perf_counter() - start
        run.steps.append(f"result: {len(pairs)} pairs with {model_name} in {duration:.2f} s")

        MATCHING_DURATION.labels(run.tier.value).observe(duration)
        MATCHED_PAIRS.labels(run.tier.value).observe(len(pairs))
        for pair in pairs:
            MATCH_CONFIDENCE.labels(run.tier.value).observe(pair.confidence)
        return MatchResult(tuple(pairs), run.tier, model_name, duration, tuple(run.steps))

    # -------------------------------------------------------------- steps 2-4
    def _match_category(self, women: list[Product], men: list[Product], run: _Run) -> list[Pair]:
        same = self._same_name(women, men) if self.pair_same_names else []
        if same:
            run.steps.append(f"same name: {len(same)} pairs without the LLM")
            done_w = {p.women.product_id for p in same}
            done_m = {p.men.product_id for p in same}
            women = [w for w in women if w.product_id not in done_w]
            men = [m for m in men if m.product_id not in done_m]
        if not women or not men:
            return sorted(same, key=lambda p: p.women.product_id)
        shortlists = {
            w.product_id: sorted(men, key=lambda m: (-similarity(w, m), m.product_id))[: self.shortlist_size]
            for w in women
        }
        proposals: list[Proposal] = []
        for i in range(0, len(women), self.batch_size):
            proposals += self._judge(women[i : i + self.batch_size], shortlists, run)

        # one-to-one: the most confident proposals win, ties broken by id
        products = {p.product_id: p for p in women + men}
        taken_w: set[str] = set()
        taken_m: set[str] = set()
        pairs = []
        for prop in sorted(proposals, key=lambda p: (-p.confidence, p.women_id, p.men_id)):
            if prop.confidence < self.min_confidence or prop.women_id in taken_w or prop.men_id in taken_m:
                continue
            taken_w.add(prop.women_id)
            taken_m.add(prop.men_id)
            pairs.append(Pair(products[prop.women_id], products[prop.men_id], prop.confidence, prop.reason))
        return sorted(same + pairs, key=lambda p: p.women.product_id)

    @staticmethod
    def _same_name(women: list[Product], men: list[Product]) -> list[Pair]:
        """Pairs whose names are equal apart from the gender word, when that match is unique on both sides."""
        by_name: dict[frozenset[str], list[Product]] = defaultdict(list)
        for m in men:
            by_name[name_tokens(m)].append(m)
        women_names = [name_tokens(w) for w in women]
        pairs = []
        for w, tokens in zip(women, women_names, strict=True):
            candidates = by_name.get(tokens, [])
            if tokens and len(candidates) == 1 and women_names.count(tokens) == 1:
                pairs.append(Pair(w, candidates[0], 1.0, "Same name apart from the gender word."))
        return pairs

    def _judge(self, batch: list[Product], shortlists: dict[str, list[Product]], run: _Run) -> list[Proposal]:
        prompt = "\n".join(
            f"Women's {_describe(w)}\n  candidates: " + "; ".join(_describe(m) for m in shortlists[w.product_id])
            for w in batch
        )
        for attempt in (1, 2):
            try:
                answer = self.models[run.tier].chat(SYSTEM_PROMPT, prompt)
                proposals, declined = self._validate(answer, batch, shortlists, run)
                answered = {p.women_id for p in proposals} | declined
                missing = [w for w in batch if w.product_id not in answered]
                if missing:  # dropped or left out by the model: do not lose these items
                    run.steps.append(f"fallback: rule-based matching for {len(missing)} unanswered women's items")
                    MATCHING_FALLBACKS.labels("rule_based").inc()
                    run.used_rules = True
                    proposals += self._rule_based(missing, shortlists)
                return proposals
            except InvalidAnswer as exc:
                run.steps.append(f"validate: invalid answer from {run.tier.value} model (attempt {attempt}): {exc}")
            except LLMError as exc:
                if run.tier is ModelTier.LARGE:
                    run.steps.append(f"fallback: large model unavailable ({exc}); switching to the small model")
                    MATCHING_FALLBACKS.labels("large_to_small").inc()
                    run.tier = ModelTier.SMALL
                    return self._judge(batch, shortlists, run)
                run.steps.append(f"judge: small model unavailable ({exc})")
                break
        run.steps.append(f"fallback: rule-based matching for {len(batch)} women's items")
        MATCHING_FALLBACKS.labels("rule_based").inc()
        run.used_rules = True
        return self._rule_based(batch, shortlists)

    def _validate(
        self, answer: str, batch: list[Product], shortlists: dict[str, list[Product]], run: _Run
    ) -> tuple[list[Proposal], set[str]]:
        """Valid proposals, and the women's ids the model explicitly answered with men_id null."""
        try:
            items = json.loads(answer)["pairs"]
        except (ValueError, KeyError, TypeError) as exc:
            raise InvalidAnswer(f"not the agreed JSON ({exc.__class__.__name__})") from exc
        if not isinstance(items, list):
            raise InvalidAnswer("'pairs' is not a list")

        batch_ids = {w.product_id for w in batch}
        proposals, dropped, declined = [], 0, set()
        for item in items:
            if not isinstance(item, dict):
                dropped += 1
                continue
            if item.get("men_id") is None:  # the model says: no matching men's item
                if str(item.get("women_id")) in batch_ids:
                    declined.add(str(item.get("women_id")))
                continue
            w_id, m_id = str(item.get("women_id")), str(item["men_id"])
            if w_id not in batch_ids or m_id not in {m.product_id for m in shortlists[w_id]}:
                dropped += 1
                continue
            try:
                confidence = min(1.0, max(0.0, float(item.get("confidence", 0.5))))
            except (TypeError, ValueError):
                confidence = 0.5
            proposals.append(Proposal(w_id, m_id, confidence, str(item.get("reason", ""))[:200]))
        run.steps.append(
            f"judge + validate: {len(proposals)} suggestions from the {run.tier.value} model, {dropped} dropped"
        )
        return proposals, declined

    @staticmethod
    def _rule_based(batch: list[Product], shortlists: dict[str, list[Product]]) -> list[Proposal]:
        proposals = []
        for w in batch:
            best = shortlists[w.product_id][0]
            score = similarity(w, best)
            if score >= MIN_NAME_SIMILARITY:  # a weak match gives no pair, not a wrong one
                proposals.append(
                    Proposal(w.product_id, best.product_id, round(score, 2), "Rule-based: same name words.")
                )
        return proposals
