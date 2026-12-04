# ADR-002: Model tiering and scaling of the large model

- **Status:** Accepted
- **Date:** 21.11.2026

## Context

FairTag uses an LLM to find matching women's and men's products and to write the short comments next to the report charts (ADR-021). A large model finds the pairs more reliably, but it needs much more energy than a small model. Even when it is not used, a loaded model takes memory and uses some energy. We want to use the large model only when the electricity is clean (see ADR-001).

## Options

1. **Always use the large model.** Best quality, but it also runs when the electricity is dirty, so this saves no CO₂.
2. **Always use the small model.** Uses the least energy, but the matching quality is lower all the time, also when the electricity is clean.
3. **Switch between a large and a small model, and scale the large model in Kubernetes.** The large model is only used and only running when it makes sense.

## Decision

We use option 3.

- **GREEN:** the orchestrator uses the large model. The large model runs with 1 replica.
- **AMBER:** the orchestrator uses the small model. The large model keeps running with 1 replica, so it is ready when the electricity gets clean again.
- **RED:** the orchestrator uses the small model. The Carbon Controller asks the Scaler (`POST /scale`, ADR-008) to scale the large model down to 0 replicas, so it is switched off completely.

The small model always runs with 1 replica, because the system has to keep working in every level.

The orchestrator asks the Carbon Controller for the level (`GET /carbon/status`) and derives the model from it: large on GREEN, small otherwise. When llm-large has to be switched on or off, the Carbon Controller calls the Scaler (`POST /scale`), which changes the replicas in Kubernetes (ADR-008). Until the Scaler has accepted the call, the Carbon Controller asks again at every check, so a scaler or controller restart cannot leave llm-large in the wrong state. Both models run locally with Ollama, so their energy use can be measured.

## Trade-offs

**Advantages**
- The system saves energy when the electricity is dirty, but still uses the better model when it is clean.
- In RED the large model does not use any energy, not even while idle.
- The analyst always gets a result, because the small model is always running.

**Disadvantages**
- The small model finds fewer correct pairs, and much fewer on German product names: F1 0.97 on `fairline` (AMBER) but 0.32 on `modehaus` (RED, German names) in the SLO run of 02.12.2026.
- Starting the large model again after RED takes time: about 10 s when the model is already on its volume (first manual run, 23.11.2026), a few minutes only the first time, when it is downloaded.
- We have to run and test two models instead of one.

**Sustainability**

Less energy per analysis in AMBER and RED, and no idle energy for the large model in RED. We estimate the energy per analysis for both models with power × time (ADR-019), and the energy of the idle large model in AMBER the same way.

## Consequences

- The small model must reach an F1 of at least 0.90, the large model at least 0.95 (SLO S5).
- After the level changes, the system must be reconfigured within 15 minutes (SLO S6).
- The Carbon Controller does not need rights in Kubernetes itself. Only the Scaler may change llm-large (ADR-008).
- The score itself is always calculated with the same fixed formula. Only the matching and the chart comments in the report depend on the model (ADR-021).
