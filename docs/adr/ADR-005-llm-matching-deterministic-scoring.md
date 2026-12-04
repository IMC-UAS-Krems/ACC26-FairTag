# ADR-005: LLM for matching, fixed formula for scoring

- **Status:** Accepted (Checkpoint 1); reviewed 29–30.11.2026 against the implementation (Irena)
- **Date:** 31.10.2026

## Context

Brand catalogues describe products in free text and in different formats, so finding the women's and men's version of the same basic item needs language understanding. The equity score, however, must be transparent and repeatable: the same input must always give the same score (N1), and a brand must be able to see how it was calculated.

## Options

1. **Let the LLM do everything**, including the score. Flexible, but the score could change between runs and is hard to explain.
2. **Rule-based matching only** (product type and name words). Repeatable and cheap, but misses pairs when the names differ.
3. **LLM matching agent for the pairs, fixed formula for the score.**

## Decision

We use option 3.

**Matching** (`matching.py`, "FairTag Matchmaker", large or small model via Ollama) runs in visible steps: group by product type, pair items whose names are equal apart from the gender word without the LLM, shortlist the most similar men's items by name for the rest, let the LLM judge, validate its JSON answer, fall back if needed. Prices and materials are not sent to the LLM, so it judges only whether two items are the same garment. If the large model is switched off (RED), the small one is used; if the answer is invalid twice, or the model leaves a women's item unanswered, option 2 is used as a fallback for those items, but only above a minimum name similarity (0.6): a weak match gives no pair rather than a wrong one (review 01.12.2026).

**Scoring** (`scoring.py`) is plain code:

1. material score M = sum of (material share × material value)
2. price per quality point Q = P ÷ M
3. gap G = (Q_w − Q_m) ÷ Q_m × 100 %
4. score S = 100 − |G| (minimum 0); product type and catalogue score = mean of the pair scores

Each pair also gets the women's price at which the gap would be 0, as part of the analysis, not as a price recommendation (ADR-021). The material values are configuration (ADR-015).

**The LLM never calculates or changes a number.** If the report uses an LLM for text (ADR-021), it only explains numbers that are already in the score JSON.

## Trade-offs

**Advantages**
- Same pairs always give the same score (N1); the calculation can be shown step by step.
- The LLM is only used where it is really needed, and matching still works without it (fallback).
- The model tier (large/small) never changes the formula. It affects matching quality and, in the report, which model writes the short chart comments (ADR-021); those comments only explain numbers already in the score JSON.

**Disadvantages**
- Wrong pairs still lead to a wrong score, so matching quality must be measured (F1, SLO S5).
- The LLM answer is only nearly deterministic (temperature 0, fixed seed); the score is fully deterministic.
- The material values are a simplification of real quality.
- Rule-based matching alone (option 2) depends strongly on how a shop names its products. On the real Uniqlo data it finds all 20 hand-labelled pairs (F1 = 1.0), because Uniqlo names both versions almost identically. On the real Bershka data it finds only 1 of 7 with the minimum similarity of 0.6 (F1 = 0.25; 2 of 7 without it), because women's and men's items there have different names. This is the evidence that the LLM step is needed, and why the AI evaluation must not use Uniqlo alone.

**Sustainability**

Keeping the LLM to one task, with a shortlist and batches of 10, keeps the tokens per audit small; same-name pairs need no LLM call at all (on Uniqlo, 13 of 20 pairs). Scoring needs almost no energy, and cached audits need no LLM at all (ADR-004).

## Consequences

- Determinism tests: `tests/test_scoring.py` (100 runs and random order give identical output).
- AI evaluation: `tests/ai_eval` compares the pairs with the hand-labelled ground truth of Uniqlo, Bershka and the synthetic `modehaus` catalogue (F1 ≥ 0.95 large, ≥ 0.90 small) and reports how many pairs needed no LLM call; CD runs it only on a GREEN grid (ADR-012). Uniqlo alone is not enough, because the name rules already reach F1 1.0 there; Bershka and `modehaus` (`xfail`, not strict) show what the LLM adds.
- Matching metrics (duration, model used, confidence, fallbacks) are on the AI dashboard (`ai.json`).
