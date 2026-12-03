# ADR-012: Carbon-aware gate in the deployment pipeline

- **Status:** Accepted
- **Date:** 23.11.2026
- **Implementation (28.11.2026):** Done. Carbon gate in `cd.yaml` and `scripts/carbon_gate.py`, tests in `tests/test_pipeline_scripts.py`. It reads the level from the running Carbon Controller (`GET /carbon/status`).

## Context

FairTag adapts its own work to the carbon intensity of the grid (ADR-001). The pipeline also uses energy: building images, restarting pods and loading models, and running the AI evaluation with the large model. It would be inconsistent if the system saved CO₂ at runtime but deployed and evaluated at any time.

## Options

1. **Deploy always, immediately.** Simplest, but ignores the grid.
2. **Deploy only in fixed time windows** (e.g. at night). Predictable, but night is not always the cleanest time.
3. **Ask the Carbon Controller before deploying and before heavy jobs.**

## Decision

We use option 3. The first CD job runs `scripts/carbon_gate.py`, which calls `GET /carbon/status`:

| Level | Deploy | Heavy jobs (AI evaluation with the large model) |
|---|---|---|
| GREEN | yes | yes |
| AMBER | yes | no |
| RED | deferred | no |

- If the Carbon Controller can't be reached, the level is AMBER (the same fail-open rule as ADR-001). This also allows the very first deploy, before any controller exists.
- A deferred deploy is retried by an hourly scheduled run. It deploys the latest release only if the cluster is not already running it.
- A manual run with `force: true` ignores the level, for urgent fixes.
- The decision and the level are written to the job summary.

## Trade-offs

**Advantages**
- The pipeline follows the same carbon policy as the application.
- Heavy evaluation runs only on clean electricity.
- Urgent fixes are still possible.

**Disadvantages**
- On a RED grid, a new version can wait up to several hours.
- The hourly check needs the self-hosted runner to be online.
- For the demo the carbon signal is simulated, so the saving is illustrative.

**Sustainability**

Rebuilding images, restarting pods and reloading models are moved out of high-carbon periods. The AI evaluation, the most energy-heavy pipeline step, runs only on GREEN.

## Consequences

- The gate reaches the Carbon Controller through `kubectl proxy` (`scripts/with_proxy.sh`), not through its NodePort: on macOS the minikube IP is not reachable from the host, and the proxy needs no open port.
- The thresholds are not repeated in the pipeline; the gate only reads the level the controller decided.
