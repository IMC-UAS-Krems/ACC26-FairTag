# ADR-003: Central orchestrator with an energy policy

- **Status:** Accepted (Checkpoint 1)
- **Date:** 31.10.2026
- **Implementation (01.12.2026):** Done in `services/api/src/fairtag/orchestrator.py`: UC1 `analyse_brand()` (cache → tier → matching → scoring → report now or queued, #14), UC2 `process_pending_reports()` for the report CronJob (#7) and UC3 `get_audit()` / `get_report()` / `list_audits()` / `brands()`, served by the routes in `api.py` (#16, ADR-022). `build_orchestrator()` in `worker.py` wires the real database, Carbon Controller, LLMs and report generator for both the API and the CronJob.

## Context

An audit request can take different paths. If a finished report exists, it is returned directly. Otherwise the result depends on the grid carbon level: full report now, or score now and report later. These decisions must be the same for every request, also when several API replicas run.

## Options

1. **Each component decides on its own.** The matching agent, report generator and cron job each check the carbon level. Simple to start, but the rules end up in several places and can disagree.
2. **One central orchestrator decides the path.** It checks the cache, asks for the carbon tier and calls the other components in the right order.
3. **A workflow engine** (e.g. Airflow, Temporal). Powerful, but one more system to run and learn for a small project.

## Decision

We use option 2. The Main Orchestrator inside the FairTag API handles every audit request:

1. look for a stored audit of this catalogue version in the database: the complete one, otherwise the newest pending or failed one (cache, see ADR-004)
2. ask the Carbon Controller for the tier and the carbon intensity (`GET /carbon/status`, one call)
3. run matching with the large or small model, then the deterministic scoring
4. GREEN: generate the full report now; otherwise save the score and mark the report PENDING

While one request matches a catalogue (minutes on a laptop), a second request for the same catalogue does not start another matching: the API answers `202` "running" and the client asks again later.

The carbon rules themselves stay in the Carbon Controller (ADR-001); the orchestrator only acts on its answer.

## Trade-offs

**Advantages**
- One place to read and test the request flow (sequence diagram 1).
- Every request follows the same carbon policy.
- The orchestrator keeps no request data between calls (it is all in the database), so the API can run 1–3 replicas.

**Disadvantages**
- The orchestrator depends on the Carbon Controller and the database being reachable.
- More logic in one component, which must stay well tested.
- The "audit running" check is kept in memory per API pod. With 2–3 replicas, a retry that lands on another pod can still start a second matching; a shared marker in the database would close that gap.

**Sustainability**

The orchestrator is the point that avoids unnecessary work: cached audits never reach the LLM, and heavy report generation is postponed on a dirty grid.

## Consequences

- If the Carbon Controller is down, the orchestrator treats the level as AMBER (fail-open, small model, report queued).
- Queued reports are processed by the report CronJob: it asks the Carbon Controller once for the level (`GET /carbon/status`) and then calls `process_pending_reports()` (sequence diagram 2).
