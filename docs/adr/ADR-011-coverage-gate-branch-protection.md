# ADR-011: 90 % test coverage required to merge into main

- **Status:** Accepted
- **Date:** 23.11.2026
- **Implementation (28.11.2026):** Coverage gate done: `fail_under = 90` in `pyproject.toml`, checked by CI on every pull request. Branch protection is a repository setting and still has to be switched on.

## Context

Three people write code for the same system. Every merge to `main` is released and deployed automatically (ADR-009, ADR-010), so untested code would go straight to the cluster. N1 (same input, same score) also needs tests to be guaranteed.

## Options

1. **No rule, just "please write tests".** Easy, but coverage drops under time pressure.
2. **Measure coverage but don't block.** Visible, but not enforced.
3. **Block the merge if total coverage is below 90 %, enforced by branch protection.**

## Decision

We use option 3.

- CI runs `pytest --cov` over all services and the pipeline scripts; `fail_under = 90` is set in `pyproject.toml`.
- Branch protection on `main` requires a pull request and the status checks "CI passed" and "PR title"; direct pushes are not possible.
- Tests that need the running cluster and models (`tests/ai_eval`) are excluded from CI and run in CD on a GREEN grid (ADR-012).
- The coverage report (`coverage.xml`) and a summary are attached to every CI run.

## Trade-offs

**Advantages**
- Every change that reaches `main` is tested; the automatic deploy is safer.
- One threshold for the whole team, checked by a machine, not in review.

**Disadvantages**
- Coverage counts executed lines, not whether the tests check the right thing.
- Code that talks to external systems (Kubernetes, Ollama) needs mocks to be covered.
- 90 % can slow down a team close to the deadline.

**Sustainability**

Bugs found in CI cost one short test run. Bugs found after deploy cost a rebuild, a redeploy and maybe a rollback. The test run's own energy is measured with CodeCarbon (ADR-009).

## Consequences

- Each person writes tests for their own code in `tests/`.
- Coverage today: 100 % (98 tests) for the API skeleton, carbon placeholder, scaler and pipeline scripts.
