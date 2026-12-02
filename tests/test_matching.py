"""Tests for the matching agent with a fake Ollama server (no real model needed).

The real models are checked against the ground truth in tests/ai_eval (CD, GREEN grid only).
"""

import json
import re

import httpx
import pytest

from fairtag import matching, sample
from fairtag.config import Settings
from fairtag.domain import Gender, ModelTier, Product
from fairtag.matching import LLMError, MatchingAgent, OllamaClient, similarity

LARGE, SMALL = "http://large:11434", "http://small:11434"


def products() -> list[Product]:
    """The 10 products of the sample brand plus one women's dress without a partner."""
    items = [p for pair in sample.sample_pairs() for p in (pair.women, pair.men)]
    return items + [Product("W-DR-01", "demo-basics", "Midi Dress", "dress", Gender.WOMEN, 49.99, {"viscose": 1.0})]


def chat_answer(content) -> httpx.Response:
    text = content if isinstance(content, str) else json.dumps(content)
    return httpx.Response(200, json={"message": {"role": "assistant", "content": text}})


def good_llm(request: httpx.Request) -> httpx.Response:
    """Behaves like a good model: picks the first candidate (the most similar name)."""
    prompt = json.loads(request.content)["messages"][1]["content"]
    pairs = [
        {"women_id": w_id, "men_id": first, "confidence": 0.9, "reason": "same item"}
        for w_id, first in re.findall(r"Women's (\S+):.*\n  candidates: ([^:]+):", prompt)
    ]
    return chat_answer({"pairs": pairs})


def agent(handler, **kwargs) -> tuple[MatchingAgent, list[httpx.Request]]:
    calls: list[httpx.Request] = []

    def record(request):
        calls.append(request)
        return handler(request)

    client = httpx.Client(transport=httpx.MockTransport(record))
    kwargs.setdefault("pair_same_names", False)  # the sample names are identical: test the LLM path itself
    return MatchingAgent(OllamaClient(LARGE, "big", client), OllamaClient(SMALL, "tiny", client), **kwargs), calls


def ids(result) -> list[tuple[str, str]]:
    return [(p.women.product_id, p.men.product_id) for p in result.pairs]


EXPECTED = [("W-HO-01", "M-HO-01"), ("W-JE-01", "M-JE-01"), ("W-JE-02", "M-JE-02"), ("W-TS-01", "M-TS-01"),
            ("W-TS-02", "M-TS-02")]  # fmt: skip


# ---------------------------------------------------------------- happy path
def test_large_model_finds_all_sample_pairs():
    a, calls = agent(good_llm)
    result = a.match(products(), ModelTier.LARGE)
    assert ids(result) == EXPECTED
    assert (result.model_tier, result.model_name) == (ModelTier.LARGE, "big")
    assert {str(c.url) for c in calls} == {f"{LARGE}/api/chat"}
    assert all(p.confidence == 0.9 and p.reason == "same item" for p in result.pairs)


def test_steps_are_visible():
    result = agent(good_llm)[0].match(products(), ModelTier.LARGE)
    text = "\n".join(result.steps)
    assert "FairTag Matchmaker: 11 products" in text
    assert "group 'dress': 1 women's / 0 men's items, nothing to match" in text
    assert "group 't-shirt': 2 women's / 2 men's items" in text
    assert "result: 5 pairs with big" in text


def test_small_tier_uses_small_model():
    a, calls = agent(good_llm)
    result = a.match(products(), ModelTier.SMALL)
    assert ids(result) == EXPECTED
    assert result.model_name == "tiny"
    assert {str(c.url) for c in calls} == {f"{SMALL}/api/chat"}


def test_prompt_hides_prices_and_materials_and_is_deterministic():
    a, calls = agent(good_llm)
    a.match(products(), ModelTier.LARGE)
    body = json.loads(calls[0].content)
    prompt = body["messages"][1]["content"]
    assert "19.99" not in prompt and "cotton" not in prompt.lower()
    assert body["options"] == {"temperature": 0, "seed": 42}
    assert (body["format"], body["stream"]) == ("json", False)


def test_same_input_same_result():
    a, _ = agent(good_llm)
    first = a.match(products(), ModelTier.LARGE)
    shuffled = list(reversed(products()))
    again = a.match(shuffled, ModelTier.LARGE)
    assert (ids(first), first.pairs) == (ids(again), again.pairs)


def test_empty_catalogue():
    result = agent(good_llm)[0].match([], ModelTier.LARGE)
    assert result.pairs == ()


def test_batches_keep_prompts_small():
    a, calls = agent(good_llm, batch_size=1)
    assert ids(a.match(products(), ModelTier.LARGE)) == EXPECTED
    assert len(calls) == 5  # one call per women's item that has candidates


def test_category_names_are_normalised():
    w = Product("W1", "b", "Crew Tee Women", "T Shirt", Gender.WOMEN, 10, {"cotton": 1.0}, "short sleeves")
    m = Product("M1", "b", "Crew Tee Men", "t_shirt", Gender.MEN, 10, {"cotton": 1.0})
    a, calls = agent(good_llm)
    assert ids(a.match([w, m], ModelTier.LARGE)) == [("W1", "M1")]
    assert "W1: Crew Tee Women (short sleeves)" in json.loads(calls[0].content)["messages"][1]["content"]


# ---------------------------------------------------------------- validation
def test_invalid_suggestions_are_dropped():
    def llm(request):
        return chat_answer(
            {
                "pairs": [
                    {"women_id": "W-TS-01", "men_id": "M-TS-01", "confidence": 7, "reason": "x" * 500},
                    {"women_id": "W-TS-02", "men_id": "M-JE-01"},  # not on the shortlist (other type)
                    {"women_id": "W-XX-99", "men_id": "M-TS-02"},  # unknown product
                    {"women_id": "W-TS-02", "men_id": None},  # model says: no match
                    "nonsense",
                ]
            }
        )

    result = agent(llm)[0].match(products(), ModelTier.LARGE)
    tees = [p for p in result.pairs if p.women.category == "t-shirt"]
    assert [(p.women.product_id, p.men.product_id) for p in tees] == [("W-TS-01", "M-TS-01")]  # W-TS-02: declined
    assert tees[0].confidence == 1.0  # clamped to 0..1
    assert len(tees[0].reason) == 200
    assert any("3 dropped" in s for s in result.steps)


def test_bad_confidence_defaults_to_half_and_low_confidence_is_rejected():
    def llm(request):
        prompt = json.loads(request.content)["messages"][1]["content"]
        if "W-TS-01" in prompt:
            return chat_answer({"pairs": [{"women_id": "W-TS-01", "men_id": "M-TS-01", "confidence": "high"}]})
        return chat_answer({"pairs": [{"women_id": "W-TS-02", "men_id": "M-TS-02", "confidence": 0.2}]})

    result = agent(llm, batch_size=1)[0].match(products(), ModelTier.LARGE)
    tees = {p.women.product_id: p for p in result.pairs if p.women.category == "t-shirt"}
    assert list(tees) == ["W-TS-01"]  # W-TS-02 was answered with 0.2: rejected, not rescued
    assert tees["W-TS-01"].confidence == 0.5


def test_one_mens_item_per_womens_item():
    def llm(request):
        return chat_answer(
            {
                "pairs": [
                    {"women_id": "W-TS-01", "men_id": "M-TS-01", "confidence": 0.8},
                    {"women_id": "W-TS-02", "men_id": "M-TS-01", "confidence": 0.95},
                    {"women_id": "W-TS-01", "men_id": "M-TS-02", "confidence": 0.7},
                ]
            }
        )

    result = agent(llm, shortlist_size=2)[0].match(products(), ModelTier.LARGE)
    tees = [pair for pair in ids(result) if pair[0].startswith("W-TS")]
    assert tees == [("W-TS-01", "M-TS-02"), ("W-TS-02", "M-TS-01")]


# ---------------------------------------------------------------- fallbacks
def test_large_model_off_falls_back_to_small(monkeypatch):
    fallbacks = []
    monkeypatch.setattr(matching.MATCHING_FALLBACKS, "labels", lambda kind: fallbacks.append(kind) or _Inc())

    def llm(request):
        if request.url.host == "large":
            raise httpx.ConnectError("llm-large scaled to 0")
        return good_llm(request)

    result = agent(llm)[0].match(products(), ModelTier.LARGE)
    assert ids(result) == EXPECTED
    assert (result.model_tier, result.model_name) == (ModelTier.SMALL, "tiny")
    assert any("switching to the small model" in s for s in result.steps)
    assert fallbacks == ["large_to_small"]


def test_invalid_answer_twice_uses_rule_based_matching():
    a, calls = agent(lambda request: chat_answer("I think the tee matches!"))
    result = a.match(products(), ModelTier.SMALL)
    assert ids(result) == EXPECTED
    assert result.model_name == "tiny + rule-based fallback"
    assert sum("invalid answer" in s for s in result.steps) == 2 * 3  # 3 groups have both genders
    assert all(p.reason.startswith("Rule-based") for p in result.pairs)


def test_pairs_not_a_list_is_invalid():
    result = agent(lambda r: chat_answer({"pairs": "W-TS-01"}))[0].match(products(), ModelTier.SMALL)
    assert any("'pairs' is not a list" in s for s in result.steps)
    assert result.model_name.endswith("rule-based fallback")


def test_both_models_down_uses_rules_and_skips_weak_matches():
    def down(request):
        raise httpx.ConnectError("down")

    w = Product("W1", "b", "Linen Shirt Women", "shirt", Gender.WOMEN, 30, {"linen": 1.0})
    m = Product("M1", "b", "Oxford Shirt Men", "shirt", Gender.MEN, 30, {"cotton": 1.0})
    result = agent(down)[0].match(products() + [w, m], ModelTier.LARGE)
    assert ids(result) == EXPECTED  # "linen shirt" vs "oxford shirt" (0.33) is below 0.5
    assert result.model_tier is ModelTier.SMALL
    assert any("small model unavailable" in s for s in result.steps)


# ---------------------------------------------------------------- client and helpers
@pytest.mark.parametrize(
    "response",
    [httpx.Response(500), httpx.Response(200, json={"no": "message"}), httpx.Response(200, text="not json")],
)
def test_ollama_client_errors(response):
    client = httpx.Client(transport=httpx.MockTransport(lambda r: response))
    with pytest.raises(LLMError, match="tiny"):
        OllamaClient(SMALL, "tiny", client).chat("s", "u")


def test_from_settings_uses_configured_models():
    a = MatchingAgent.from_settings(Settings(ollama_large_model="L", ollama_small_url="http://s:1/"))
    assert a.models[ModelTier.LARGE].model == "L"
    assert a.models[ModelTier.SMALL].url == "http://s:1"


def test_similarity_ignores_gender_words():
    w = Product("W", "b", "Supima Cotton Crew Neck T-Shirt Women", "t-shirt", Gender.WOMEN, 1, {})
    m = Product("M", "b", "Supima Cotton Crew Neck T-Shirt (Men)", "t-shirt", Gender.MEN, 1, {})
    empty = Product("E", "b", "Women", "t-shirt", Gender.WOMEN, 1, {})
    assert similarity(w, m) == 1.0
    assert similarity(empty, empty) == 0.0


class _Inc:
    def inc(self):
        pass


# ---------------------------------------------------------------- same name, rescue, weak matches (review 01.12.)
def build(pid: str, name: str, gender: Gender, category: str = "t-shirt") -> Product:
    return Product(pid, "b", name, category, gender, 20.0, {"cotton": 1.0})


def test_same_name_pairs_need_no_llm_call():
    a, calls = agent(good_llm, pair_same_names=True)
    result = a.match(products(), ModelTier.LARGE)
    assert ids(result) == EXPECTED
    assert calls == []  # every sample pair has the same name apart from the gender word
    assert all(p.confidence == 1.0 for p in result.pairs)
    assert any("same name: 2 pairs without the LLM" in s for s in result.steps)


def test_only_the_rest_goes_to_the_model():
    items = [
        build("W1", "Women's Crew Neck T-Shirt", Gender.WOMEN),
        build("M1", "Unisex Crew Neck T-Shirt", Gender.MEN),  # same name: paired without the LLM
        build("W2", "Women's Boxy Tee", Gender.WOMEN),
        build("M2", "Men's Relaxed Tee", Gender.MEN),
    ]
    a, calls = agent(good_llm, pair_same_names=True)
    result = a.match(items, ModelTier.LARGE)
    assert ids(result) == [("W1", "M1"), ("W2", "M2")]
    prompt = json.loads(calls[0].content)["messages"][1]["content"]
    assert len(calls) == 1 and "W1" not in prompt and "W2" in prompt


def test_an_ambiguous_same_name_is_left_to_the_model():
    items = [
        build("W1", "Women's Tee", Gender.WOMEN),
        build("M1", "Men's Tee", Gender.MEN),
        build("M2", "Unisex Tee", Gender.MEN),
    ]
    a, calls = agent(good_llm, pair_same_names=True)
    a.match(items, ModelTier.LARGE)
    assert len(calls) == 1


def test_items_the_model_leaves_out_are_matched_by_name_rules():
    a, _ = agent(lambda request: chat_answer({"pairs": []}))
    result = a.match(products(), ModelTier.LARGE)
    assert ids(result) == EXPECTED  # nothing lost: the sample names match well
    assert result.model_name == "big + rule-based fallback"
    assert any("rule-based matching for" in s and "unanswered" in s for s in result.steps)


def test_a_weak_name_match_gives_no_pair_instead_of_a_wrong_one():
    items = [
        build("W1", "Women's Crew Neck T-Shirt", Gender.WOMEN),
        build("M1", "Men's HEATTECH Crew Neck T-Shirt (Long Sleeve)", Gender.MEN),
    ]
    assert similarity(*items) < matching.MIN_NAME_SIMILARITY
    a, _ = agent(lambda request: chat_answer({"pairs": []}))
    assert a.match(items, ModelTier.LARGE).pairs == ()


def test_the_possessive_s_is_not_a_name_word():
    women = build("W1", "Women\u2019s Crew Neck T-Shirt", Gender.WOMEN)
    assert similarity(women, build("M1", "Unisex Crew Neck T-Shirt", Gender.MEN)) == 1.0
    assert matching.name_tokens(build("M2", "Men's Straight Jeans", Gender.MEN)) == {"straight", "jeans"}


def test_umlauts_stay_in_the_name_words():
    words = matching.name_tokens(build("W1", "Damen T-Shirt mit kurzen \u00c4rmeln", Gender.WOMEN))
    assert words == {"t", "shirt", "mit", "kurzen", "\u00e4rmeln"}
