# ADR-008: Separate scaling hook with least-privilege RBAC

- **Status:** Accepted
- **Date:** 23.11.2026
- **Implementation (28.11.2026):** Done. `services/scaler`, RBAC in `charts/fairtag/templates/scaler.yaml`, tests in `tests/test_scaler.py`. The Carbon Controller calls it (`services/carbon`, ADR-002).

## Context

On a RED grid the large model must be switched off (0 replicas) and switched on again later (ADR-001, ADR-002). Changing replicas means calling the Kubernetes API, which needs a ServiceAccount with RBAC permissions. A pod with these permissions is a security risk if it is compromised or has a bug: it could change other deployments.

## Options

1. **The Carbon Controller calls the Kubernetes API itself.** Fewest components, but the service that also talks to an external API (Electricity Maps) and holds the carbon logic gets cluster permissions.
2. **The FairTag API scales the model.** It is already central, but it is public-facing and runs 1–3 replicas, so several copies could scale at once.
3. **A small separate "scaler" service** with a REST endpoint, called by the Carbon Controller. Only this service gets Kubernetes permissions, and only for `llm-large`.

## Decision

We use option 3.

- `POST /scale` with `{"deployment": "llm-large", "replicas": 0 | 1, "reason": "level RED"}`; `GET /scale/llm-large` returns desired and ready replicas (used to measure switch time, N8).
- An allow-list (`llm-large`) and a maximum of 1 replica are checked in the code. RBAC enforces the same allow-list again: a Role with `get` on that deployment and `get/patch/update` on `deployments/scale`, nothing else.
- Callers must send a shared token (`X-Scaler-Token`), stored in a Kubernetes Secret that is generated on install.
- The service is only reachable inside the cluster (ClusterIP). Every other pod runs with `automountServiceAccountToken: false`, except Prometheus: it needs a read-only Role (pods, services, endpoints) to find its scrape targets (ADR-013).
- Requests are idempotent: if the replica count is already right, no Kubernetes call is made.

## Trade-offs

**Advantages**
- Least privilege: a bug in the Carbon Controller or the API can't change any Kubernetes object.
- The scaling logic can be tested on its own (dry-run backend for Docker Compose and unit tests).
- The scaler exports metrics (`fairtag_scale_requests_total`, `fairtag_scaler_desired_replicas`) and has an alert (`ScalerErrors`).

**Disadvantages**
- One more service and one more network call.
- If the scaler is down, the model is not switched at once; the Carbon Controller logs it and asks again at every check (every 5 minutes) until the scaler has accepted the replicas for the current level (ADR-002). `/scale` is idempotent, so a repeated call is cheap.

**Sustainability**

Switching the large model off on RED removes its idle energy completely. The scaler itself is tiny (50m CPU, 96 MiB memory requested).

## Consequences

- The Carbon Controller needs no Kubernetes permissions: it calls `POST /scale` (ADR-002 was updated accordingly).
- **Zone switch (carbon-design.md, section 5):** the same hook also moves `llm-large` between zones with `POST /move` (permission to `patch` that one deployment, only when zones are enabled). The infrastructure for this (multi-node minikube, per-zone model cache) is described in ADR-016.
