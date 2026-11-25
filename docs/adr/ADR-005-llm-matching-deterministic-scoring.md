# ADR-005: LLM for matching, fixed formula for scoring

- **Status:** Accepted (Checkpoint 1)
- **Date:** 31.10.2026

## Context

Brand catalogues describe products in free text and in different formats, so finding the women's and men's version of the same basic item needs language understanding. The equity score, however, must be transparent and repeatable: the same input must always give the same score (N1), and a brand must be able to see how it was calculated.

## Options

1. **Let the LLM do everything**, including the score. Flexible, but the score could change between runs and is hard to explain.
2. **Rule-based matching only** (keywords, categories). Repeatable, but misses pairs when descriptions differ.
3. **LLM matching agent for the pairs, fixed formula for the score.**

## Decision

We use option 3. The matching agent (large or small model via Ollama) only finds comparable pairs. The score is plain code:

1. material score M = sum of (material share × material value)
2. price per quality point Q = P ÷ M
3. gap G = (Q_w − Q_m) ÷ Q_m × 100 %
4. score S = 100 − |G| (minimum 0)

The material values are configuration (ADR-015).

## Trade-offs

**Advantages**
- Same pairs always give the same score (N1); the calculation can be shown step by step.
- The LLM is only used where it is really needed.
- The model tier (large/small) only affects matching quality, not the formula.

**Disadvantages**
- Wrong pairs from the LLM still lead to a wrong score, so matching quality must be checked (F1, SLO S5).
- The material values are a simplification of real quality.

**Sustainability**

Keeping the LLM to one task keeps the number of tokens per audit small. Scoring itself needs almost no energy.

## Consequences

- Determinism tests for the scoring service (Irena).
- An AI evaluation suite compares the pairs with a ground truth (F1); CD runs it only on a GREEN grid (ADR-012).
