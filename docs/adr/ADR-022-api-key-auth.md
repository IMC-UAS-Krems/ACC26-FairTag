# ADR-022: One API key per brand for the audit routes

- **Status:** Accepted (owner: Lucía)
- **Date:** 30.11.2026
- **Implementation (30.11.2026):** Done in `services/api/src/fairtag/api.py` (`caller_brand`, `parse_api_keys`) with tests in `tests/test_api.py`; keys in the `fairtag-secrets` Secret (`secrets.apiKeys` in the Helm chart). In review (`feat/api`).

## Context

N3: a brand may only see its own audits. The frontend (ADR-020) and API clients call the same routes. We need a simple way to know which brand is calling, for a demo with a few brands, without a user database.

## Options

1. **No auth, brand in the request.** Simple, but any caller can read any brand's audits (breaks N3).
2. **Users with passwords and tokens (OAuth 2 / JWT).** Standard, but needs a user store, login flow and token handling: too much for 2–3 demo brands.
3. **One static API key per brand**, sent in the header `X-API-Key`, keys in a Kubernetes Secret.

## Decision

We use option 3.

- Every audit route needs `X-API-Key`; `/health` and `/metrics` don't (probes and Prometheus).
- `API_KEYS="key1:brand1,key2:brand2"`, from the Secret `fairtag-secrets`. The brand always comes from the key, never from the request.
- Missing or unknown key → `401`. An audit of another brand → `404`, the same as an unknown id, so audit ids of other brands cannot be probed.
- Keys are compared in constant time (`hmac.compare_digest`), so the answer time gives no hint about a key.
- `API_KEYS` is parsed at startup: a broken entry stops the pod instead of failing requests. The error names the entry's position, never the key.

## Trade-offs

**Advantages**
- No user store and no login flow; one dependency (`caller_brand`) protects every route.
- Keys never live in the repository; the Helm chart keeps them on upgrades, like the Electricity Maps key.

**Disadvantages**
- No expiry and no rotation without a restart: a new key needs a `helm upgrade`.
- One key per brand: every person of a brand shares the same key, and there are no roles.
- Keys are sent in plain HTTP inside the cluster and on the demo laptop (no TLS).

**Sustainability**

Checking a key is a dictionary lookup in memory: no database query and no extra service per request.

## Consequences

- The demo keys go into the git-ignored `charts/fairtag/values.local.yaml` (`secrets.apiKeys`). Not with `--set`: Helm splits its value at commas.
- Without keys every audit route answers `401`.
- If FairTag got real users, we would replace this with option 2 (e.g. an identity provider in front of the API).
